"""Lamai Karaoke: เซิร์ฟเวอร์บน Mac

ค้นหาเพลงจาก YouTube -> ดึงเสียง -> แยกเป็น 6 ส่วนล่วงหน้าทีละช่วง -> หน้าเว็บเล่นและผสมเสียงเอง
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Literal

from ipaddress import ip_address, ip_network

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import lyric_search as lookup
from .engine import CHUNK_SEC, PROFILES, SR, STEMS, Engine, Song, pipeline_of, profile_of

ROOT = Path(__file__).resolve().parent.parent
LIBRARY = ROOT / "library"
STATIC = ROOT / "static"
LIBRARY.mkdir(exist_ok=True)
FFMPEG = shutil.which("ffmpeg") or "ffmpeg"

app = FastAPI(title="Lamai Karaoke")
try:  # โมเดลที่ผู้ใช้เลือกไว้ครั้งก่อน (ไม่เคยเลือก = KARAOKE_PROFILE หรือ RoFormer + แยกคอรัส)
    _saved_model = json.loads((LIBRARY / "settings.json").read_text("utf-8")).get("model")
except Exception:  # noqa: BLE001
    _saved_model = None
engine = Engine(_saved_model)

# เปิดรับทุก interface (เพื่อใช้จากมือถือผ่าน Tailscale) แต่ตอบเฉพาะ:
#   - เครื่องนี้เอง (loopback)
#   - การเชื่อมต่อที่เข้ามาทาง IP Tailscale ของเครื่องนี้ จากอุปกรณ์ที่มี IP ใน tailnet
#     (เช็กทั้งสองฝั่ง: ช่วง 100.64.0.0/10 อย่างเดียวไม่พอ เพราะ Wi-Fi โรงแรม/ผู้ให้บริการบางที่ก็แจก IP ช่วงนี้)
#   - Wi-Fi บ้าน ถ้าเลือกรีโมตแบบ Wi-Fi ในหน้า QR (หรือตั้ง KARAOKE_ALLOW_LAN=1 ให้เปิดตลอด)
LOOPBACK = [ip_network("127.0.0.0/8"), ip_network("::1/128")]
TAILNET = [ip_network("100.64.0.0/10"), ip_network("fd7a:115c:a1e0::/48")]
LAN = [ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fe80::/10")]
LAN_FORCED = os.environ.get("KARAOKE_ALLOW_LAN") == "1"
try:
    _lan_saved = json.loads((LIBRARY / "settings.json").read_text("utf-8")).get("remote") == "wifi"
except Exception:  # noqa: BLE001
    _lan_saved = False
remote_state = {"lan": LAN_FORCED or _lan_saved}  # เปลี่ยนได้จาก PUT /api/settings {remote}
TS_BIN = shutil.which("tailscale") or "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
_ts_cache: dict = {"ips": frozenset(), "at": 0.0}


def tailscale_ips() -> frozenset:
    """IP Tailscale ของเครื่องนี้ (เก็บไว้ 60 วิ)"""
    if time.time() - _ts_cache["at"] < (60 if _ts_cache["ips"] else 5):  # ยังไม่เจอ: ลองใหม่เร็ว ๆ เผื่อเพิ่งเปิด Tailscale
        return _ts_cache["ips"]
    ips = set()
    try:
        # TAILSCALE_BE_CLI: ตัวแอป Tailscale จาก App Store จะทำตัวเป็นคำสั่งเฉพาะตอนรันจาก Terminal
        # ถ้าโปรแกรมเปิดจาก Dock (ไม่มีตัวแปร Terminal) มันจะพยายามเปิดหน้าต่างแอปแทนและไม่คืน IP
        out = subprocess.run([TS_BIN, "ip"], capture_output=True, text=True, timeout=3,
                             env={**os.environ, "TAILSCALE_BE_CLI": "1"}).stdout
        for line in out.split():
            try:
                ips.add(ip_address(line.strip()))
            except ValueError:
                pass
    except Exception:  # noqa: BLE001  (ไม่มี Tailscale / ปิดอยู่)
        pass
    _ts_cache.update(ips=frozenset(ips), at=time.time())
    return _ts_cache["ips"]


def in_nets(ip, nets) -> bool:
    return any(ip in n for n in nets)


async def is_trusted(scope) -> bool:
    try:
        client = ip_address(scope["client"][0] if scope.get("client") else "")
        server = scope.get("server")
        local = ip_address(server[0]) if server else None
    except ValueError:
        return False
    if in_nets(client, LOOPBACK):
        return True
    if remote_state["lan"] and in_nets(client, LAN):
        return True
    if local is not None and in_nets(client, TAILNET):
        return local in await asyncio.to_thread(tailscale_ips)
    return False


@app.middleware("http")
async def only_trusted_clients(request: Request, call_next):
    if not await is_trusted(request.scope):
        return PlainTextResponse("ใช้ได้เฉพาะเครื่องนี้และอุปกรณ์ใน Tailscale\nNur für dieses Gerät und Geräte im Tailscale-Netz", status_code=403)
    return await call_next(request)


# ---------------------------------------------------------------- remote control
# จอหลัก (player) = เครื่องที่ต่อลำโพง เล่นเสียงจริง
# รีโมต (remote) = มือถือ สั่งเลือกเพลง เล่น/หยุด เลื่อน ปรับมิกเซอร์ และเห็นสถานะของจอหลัก
# เซิร์ฟเวอร์แค่ส่งต่อ: คำสั่งจากรีโมต -> จอหลัก, สถานะจากจอหลัก -> รีโมตทุกเครื่อง


class Hub:
    def __init__(self) -> None:
        self.players: list[WebSocket] = []  # ตัวท้ายสุด = จอหลัก
        self.remotes: set[WebSocket] = set()
        self.state: dict | None = None

    @property
    def main(self) -> WebSocket | None:
        return self.players[-1] if self.players else None

    async def send(self, ws: WebSocket, msg: dict) -> None:
        try:
            await ws.send_json(msg)
        except Exception:  # noqa: BLE001  (หลุดไปแล้ว จะถูกลบตอน disconnect)
            pass

    async def presence(self) -> None:
        info = {"type": "presence", "players": len(self.players), "remotes": len(self.remotes),
                "has_main": self.main is not None}
        for ws in list(self.players):
            await self.send(ws, {**info, "is_main": ws is self.main})
        for ws in list(self.remotes):
            await self.send(ws, info)


hub = Hub()


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    if not await is_trusted(ws.scope):  # middleware ข้างบนไม่ครอบ websocket ต้องเช็กเอง
        await ws.close(code=4403)
        return
    await ws.accept()
    role = None
    try:
        while True:
            msg = await ws.receive_json()
            kind = msg.get("type")
            if kind == "hello":
                role = "player" if msg.get("role") == "player" else "remote"
                if role == "player":
                    hub.players.append(ws)  # เครื่องที่เปิดล่าสุดเป็นจอหลัก
                else:
                    hub.remotes.add(ws)
                    if hub.state:
                        await hub.send(ws, {"type": "state", "state": hub.state})
                await hub.presence()
            elif kind == "claim" and role == "player":
                if ws in hub.players:
                    hub.players.remove(ws)
                hub.players.append(ws)
                await hub.presence()
            elif kind == "state" and role == "player" and ws is hub.main:
                hub.state = msg.get("state")
                for r in list(hub.remotes):
                    await hub.send(r, {"type": "state", "state": hub.state})
            elif kind == "cmd" and role == "remote":
                if hub.main:
                    await hub.send(hub.main, {"type": "cmd", "cmd": msg.get("cmd"), "args": msg.get("args") or {}})
                else:
                    await hub.send(ws, {"type": "error", "message": "ยังไม่มีจอหลักเปิดอยู่"})
    except WebSocketDisconnect:
        pass
    except Exception:  # noqa: BLE001  (ข้อความเสีย ฯลฯ)
        pass
    finally:
        was_main = ws is hub.main
        if ws in hub.players:
            hub.players.remove(ws)
        hub.remotes.discard(ws)
        if was_main:
            hub.state = None
            for r in list(hub.remotes):
                await hub.send(r, {"type": "state", "state": None})
        await hub.presence()
VID_RE = re.compile(r"[A-Za-z0-9_-]{11}")


def check_vid(vid: str) -> str:
    if not VID_RE.fullmatch(vid):
        raise HTTPException(400, "รหัสวิดีโอไม่ถูกต้อง")
    return vid


def read_meta(d: Path) -> dict | None:
    try:
        return json.loads((d / "meta.json").read_text("utf-8"))
    except Exception:  # noqa: BLE001
        return None


def write_meta(d: Path, meta: dict) -> None:
    (d / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), "utf-8")


def dir_size(d: Path) -> int:
    total = 0
    for f in d.rglob("*"):
        try:
            if f.is_file():
                total += f.stat().st_size
        except FileNotFoundError:  # ถูกลบระหว่างนับ
            pass
    return total


# ---------------------------------------------------------------- search


def ydl_options(**options):
    return {"quiet": True, "no_warnings": True, "color": "never",
            "js_runtimes": {"deno": {}, "node": {}}, **options}


def download_error(exc: Exception) -> str:
    return re.sub(r"(?:\x1b)?\[[0-9;]*m", "", str(exc)).removeprefix("ERROR: ").strip()


@app.get("/api/search")
def search(q: str, limit: int = 15):
    import yt_dlp

    q = q.strip()
    if not q:
        return []
    m = re.search(r"(?:v=|youtu\.be/|shorts/|embed/|live/)([A-Za-z0-9_-]{11})", q)
    query = f"https://www.youtube.com/watch?v={m.group(1)}" if m else f"ytsearch{max(1, min(limit, 30))}:{q}"
    opts = ydl_options(extract_flat="in_playlist", skip_download=True)
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(query, download=False)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"ค้นหาไม่สำเร็จ: {download_error(e)[-200:]}") from e
    entries = info.get("entries") if "entries" in info else [info]
    out = []
    for it in entries or []:
        vid = it.get("id")
        if not vid or not VID_RE.fullmatch(vid):
            continue
        out.append({
            "id": vid,
            "title": it.get("title") or vid,
            "channel": it.get("channel") or it.get("uploader") or "",
            "duration": it.get("duration") or 0,
            "thumbnail": f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg",
            "cached": bool((meta := read_meta(LIBRARY / vid)) and meta.get("complete")),
        })
    return out


_related_cache: dict[str, tuple[float, list]] = {}


@app.get("/api/related/{vid}")
def related(vid: str):
    """เพลงแนวเดียวกันจาก YouTube Mix ของเพลงนี้ (ใช้สุ่มเพลงต่อเมื่อคิวหมด) เก็บไว้ 1 ชั่วโมง"""
    import yt_dlp

    check_vid(vid)
    hit = _related_cache.get(vid)
    if hit and time.time() - hit[0] < 3600:
        items = hit[1]
    else:
        opts = ydl_options(extract_flat="in_playlist", skip_download=True, playlistend=40)
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(f"https://www.youtube.com/watch?v={vid}&list=RD{vid}", download=False)
        except Exception as e:  # noqa: BLE001
            raise HTTPException(502, f"หาเพลงแนวเดียวกันไม่สำเร็จ: {download_error(e)[-200:]}") from e
        items = []
        for it in info.get("entries") or []:
            v, dur = it.get("id"), it.get("duration") or 0
            # ตัดคลิปสั้น/ยาวผิดปกติ (ไลฟ์ รวมเพลง) ออก
            if not v or not VID_RE.fullmatch(v) or v == vid or not 90 <= dur <= 480:
                continue
            items.append({"id": v, "title": it.get("title") or v,
                          "channel": it.get("channel") or it.get("uploader") or "", "duration": dur,
                          "thumbnail": f"https://i.ytimg.com/vi/{v}/mqdefault.jpg"})
        _related_cache[vid] = (time.time(), items)
    return [{**it, "cached": bool((m := read_meta(LIBRARY / it["id"])) and m.get("complete"))} for it in items]


@app.get("/api/suggest")
def suggest(q: str, hl: str = "th"):
    """คำแนะนำระหว่างพิมพ์: เพลงในคลังที่ชื่อตรงก่อน แล้วตามด้วยคำค้นยอดนิยมจาก YouTube"""
    q = q.strip()
    if not q or len(q) > 120:
        return {"library": [], "queries": []}
    ql = q.lower()
    lib = []
    if LIBRARY.exists():
        for d in LIBRARY.iterdir():
            meta = read_meta(d)
            if meta and not meta.get("media_evicted") and ql in (meta.get("title", "") + " " + meta.get("channel", "")).lower():
                lib.append({"id": d.name, "title": meta.get("title") or d.name, "channel": meta.get("channel", ""),
                            "duration": meta.get("duration", 0), "thumbnail": meta.get("thumbnail") or f"https://i.ytimg.com/vi/{d.name}/mqdefault.jpg",
                            "cached": bool(meta.get("complete"))})
    queries = []
    url = "https://suggestqueries.google.com/complete/search?" + urllib.parse.urlencode(
        {"client": "firefox", "ds": "yt", "ie": "utf8", "oe": "utf8", "hl": hl if hl in ("th", "de") else "th", "q": q})
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=4) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
        queries = [x for x in data[1] if isinstance(x, str)][:8]
    except Exception:  # noqa: BLE001  ออฟไลน์/ถูกบล็อก ก็แค่ไม่มีคำแนะนำ
        pass
    return {"library": lib[:4], "queries": queries}


# ---------------------------------------------------------------- prepare


AUDIO_ATTEMPTS = 3


def download_audio(song: Song, workspace: Path):
    import yt_dlp

    for attempt in range(1, AUDIO_ATTEMPTS + 1):
        song.download_attempt = attempt
        if attempt > 1:
            time.sleep(attempt - 1)
        # A new extraction gets a fresh media URL. Never resume a partial file
        # from a previous attempt, which may have selected another format.
        opts = {"format": "bestaudio/best", "outtmpl": str(workspace / f"dl-{attempt}.%(ext)s"),
                "noplaylist": True, "noprogress": True}
        try:
            with yt_dlp.YoutubeDL(ydl_options(**opts)) as ydl:
                info = ydl.extract_info(f"https://www.youtube.com/watch?v={song.vid}", download=True)
                return info, Path(ydl.prepare_filename(info))
        except yt_dlp.utils.DownloadError as exc:
            if "HTTP Error 403" not in str(exc):
                raise
            if attempt == AUDIO_ATTEMPTS:
                raise RuntimeError("YouTube ปฏิเสธการดาวน์โหลด (403) ลองอีกครั้งภายหลัง") from exc


def download_and_attach(song: Song) -> None:
    d = song.dir
    try:
        src = d / "source.wav"
        if not src.exists():
            song.stage = "downloading"
            with tempfile.TemporaryDirectory(dir=d) as workspace:
                info, dl = download_audio(song, Path(workspace))
                tmp = Path(workspace) / "source.wav"
                p = subprocess.run([FFMPEG, "-y", "-loglevel", "error", "-i", str(dl),
                                    "-ac", "2", "-ar", str(SR), str(tmp)], capture_output=True, text=True)
                if p.returncode != 0:
                    raise RuntimeError(p.stderr[-400:])
                meta = read_meta(d) or {}
                meta.pop("media_evicted", None)
                meta.update({
                    "id": song.vid,
                    "title": info.get("title") or song.vid,
                    "channel": info.get("channel") or info.get("uploader") or "",
                    "artist": info.get("artist") or "",
                    "track": info.get("track") or "",
                    "duration": info.get("duration") or 0,
                    "thumbnail": f"https://i.ytimg.com/vi/{song.vid}/mqdefault.jpg",
                    "added": time.time(),
                    "complete": False,
                })
                write_meta(d, meta)
                tmp.replace(src)
        engine.attach_audio(song, src)
    except Exception as e:  # noqa: BLE001
        song.error = download_error(e)[-500:]
        song.stage = "error"


# ---------------------------------------------------------------- video (สำรอง)
# บางวิดีโอ (ส่วนใหญ่ Vevo/ค่ายเพลง) เจ้าของปิดการเล่นนอก YouTube ตัวเล่นของ YouTube ในหน้าเราจึงขึ้น error
# กรณีนั้นดึงเฉพาะภาพ (ไม่เอาเสียง ≤480p ~15–30 MB) มาเก็บในโฟลเดอร์เพลง แล้วหน้าเว็บเล่นเองตามเวลาเสียง
VIDEO_FMT = ("bestvideo[height<=480][vcodec^=avc1]/bestvideo[height<=480][ext=mp4]"
             "/bestvideo[height<=480]/best[height<=480]")
VIDEO_TYPES = {".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime"}
video_jobs: dict[str, dict] = {}  # vid -> {"state": "downloading"|"error", "error": str}
video_lock = threading.Lock()


def video_file(vid: str) -> Path | None:
    for ext in VIDEO_TYPES:
        f = LIBRARY / vid / f"video{ext}"
        if f.exists():
            return f
    return None


def video_info(vid: str) -> dict:
    if video_file(vid):
        return {"state": "ready"}
    job = video_jobs.get(vid)
    return dict(job) if job else {"state": "none"}


def fetch_video(vid: str) -> None:
    import yt_dlp

    d = LIBRARY / vid
    try:
        d.mkdir(parents=True, exist_ok=True)
        opts = ydl_options(format=VIDEO_FMT, outtmpl=str(d / "video.part.%(ext)s"), noplaylist=True,
                           noprogress=True, retries=5, fragment_retries=5)
        for attempt in range(3):  # YouTube ตอบ 403 แบบสุ่มเป็นบางครั้ง ขอลิงก์ใหม่แล้วลองอีกทีมักได้
            try:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(f"https://www.youtube.com/watch?v={vid}", download=True)
                    got = Path(ydl.prepare_filename(info))
                break
            except Exception:  # noqa: BLE001
                for f in d.glob("video.part.*"):
                    f.unlink(missing_ok=True)
                if attempt == 2:
                    raise
                time.sleep(1 + attempt)
        ext = got.suffix.lower() if got.suffix.lower() in VIDEO_TYPES else ".mp4"
        got.replace(d / f"video{ext}")
        video_jobs.pop(vid, None)
    except Exception as e:  # noqa: BLE001
        for f in d.glob("video.part.*"):
            f.unlink(missing_ok=True)
        video_jobs[vid] = {"state": "error", "error": download_error(e)[-300:]}


@app.get("/api/songs/{vid}/video/state")
def get_video_state(vid: str):
    return video_info(check_vid(vid))


@app.post("/api/songs/{vid}/video")
def start_video(vid: str):
    """เริ่มดึงภาพวิดีโอมาเก็บในเครื่อง (เรียกซ้ำได้ ถ้ามีอยู่แล้ว/กำลังดึงอยู่ก็แค่บอกสถานะ)"""
    vid = check_vid(vid)
    with user_lock, video_lock:
        info = video_info(vid)
        if info["state"] in ("none", "error"):
            video_jobs[vid] = {"state": "downloading"}
            threading.Thread(target=fetch_video, args=(vid,), daemon=True).start()
            info = {"state": "downloading"}
    return info


@app.get("/api/songs/{vid}/video")
def get_video(vid: str):
    f = video_file(check_vid(vid))
    if not f:
        raise HTTPException(404, "ยังไม่มีภาพวิดีโอของเพลงนี้")
    in_use[vid] = time.time()
    return FileResponse(f, media_type=VIDEO_TYPES[f.suffix])  # รองรับ Range (เลื่อนตำแหน่งได้)


def song_state(vid: str, *, prefetch=False) -> Song:
    """คืนสถานะเพลง สร้างงานใหม่ถ้ายังไม่มี"""
    s = engine.get(vid)
    d = LIBRARY / vid
    meta = read_meta(d)
    stale = bool(meta and meta.get("complete") and meta.get("pipeline") != engine.pipeline)
    if s and s.stage != "error" and not (s.stage == "done" and stale):
        return s
    d.mkdir(exist_ok=True)
    s = Song(vid=vid, dir=d)
    if stale:
        # แยกด้วยโมเดลอื่น (หรือวิธีเก่า): ลบช่วงเสียงเดิมแล้วแยกใหม่ด้วยโมเดลที่เลือกอยู่
        shutil.rmtree(d / "chunks", ignore_errors=True)
        (d / "vocal_activity.json").unlink(missing_ok=True)
        meta["complete"] = False
        write_meta(d, meta)
    if meta and meta.get("complete"):
        s.stage = "done"
        s.n_chunks = meta["n_chunks"]
        s.duration = meta["duration"]
        s.done = set(range(s.n_chunks))
        engine.register(s, activate=not prefetch)
        return s
    engine.register(s, activate=not prefetch)
    threading.Thread(target=download_and_attach, args=(s,), daemon=True).start()
    return s


def status_dict(s: Song) -> dict:
    meta = read_meta(s.dir) or {}
    # เพลงที่แยกเสร็จแล้วใช้วิธีที่บันทึกไว้ เพลงที่กำลังแยกใช้โมเดลที่เลือกอยู่
    pipeline = meta.get("pipeline") if s.stage == "done" and meta.get("pipeline") else engine.pipeline
    return {
        "id": s.vid,
        "stage": s.stage,
        "download_attempt": s.download_attempt,
        "download_limit": AUDIO_ATTEMPTS,
        "error": s.error,
        "duration": s.duration,
        "chunk_sec": CHUNK_SEC,
        "n_chunks": s.n_chunks,
        "ready": engine.ready_list(s),
        "stems": STEMS,
        "meta": meta,
        "pipeline": pipeline,
        "has_chorus": bool(PROFILES.get(profile_of(pipeline) or "", {}).get("chorus")),
        "speed": engine.speed(),
        "device": engine.device,
        "model_error": engine.model_error,
        "model": model_info(),
    }


def model_info() -> dict:
    return {"current": engine.target, "pipeline": engine.pipeline, "loading": engine.loading, "error": engine.model_error,
            "profiles": [{"id": k, "name": p["name"], "desc": p["desc"], "speed": p["speed"], "pipeline": pipeline_of(k),
                          "chorus": bool(p["chorus"])} for k, p in PROFILES.items()]}


@app.post("/api/songs/{vid}/prepare")
def prepare(vid: str, prefetch: bool = False):
    with user_lock:
        s = song_state(check_vid(vid), prefetch=prefetch)
        if not prefetch:
            engine.touch(vid)
            mark_played(s.dir)
        in_use[vid] = time.time()
    threading.Thread(target=enforce_limit, daemon=True).start()
    return status_dict(s)


@app.get("/api/songs/{vid}/status")
def status(vid: str, want: int | None = None):
    s = engine.get(check_vid(vid))
    if not s:
        raise HTTPException(404, "ยังไม่ได้เริ่มเตรียมเพลงนี้")
    engine.touch(vid, want)
    return status_dict(s)


@app.get("/api/songs/{vid}/chunks/{i}/{stem}.flac")
def chunk(vid: str, i: int, stem: str):
    if stem not in STEMS:
        raise HTTPException(404)
    p = LIBRARY / check_vid(vid) / "chunks" / f"{i:03d}_{stem}.flac"
    in_use[vid] = time.time()  # มีอุปกรณ์กำลังเล่นเพลงนี้อยู่ (โหลดช่วงถัดไปทุก ~10 วิ)
    if not p.exists():
        raise HTTPException(404, "ช่วงนี้ยังแยกไม่เสร็จ")
    return FileResponse(p, media_type="audio/flac", headers={"Cache-Control": "max-age=31536000"})


# ---------------------------------------------------------------- library


SETTINGS_F = LIBRARY / "settings.json"
DEFAULT_MAX_GB = float(os.environ.get("KARAOKE_MAX_GB", "5"))
# เพลงที่อุปกรณ์ใดก็ตามเพิ่งเปิด/โหลดเสียง: vid -> เวลา; ห้ามลบระหว่างนี้
in_use: dict[str, float] = {}
IN_USE_SEC = 15 * 60


def read_settings() -> dict:
    try:
        return json.loads(SETTINGS_F.read_text("utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def get_max_gb() -> float:
    """เพดานขนาดคลัง (GB), 0 = ไม่จำกัด"""
    try:
        return float(read_settings()["max_gb"])
    except Exception:  # noqa: BLE001
        return DEFAULT_MAX_GB



def mark_played(d: Path) -> None:
    # เก็บเวลาที่เปิดล่าสุดเป็นไฟล์แยก ไม่ต้องเขียนทับ meta.json ที่ thread อื่นเขียนอยู่
    if d.exists():
        (d / ".played").touch()


def last_played(d: Path) -> float:
    p = d / ".played"
    return p.stat().st_mtime if p.exists() else d.stat().st_mtime


# ---------------------------------------------------------------- เพลงโปรด + ประวัติการร้อง
# เก็บแยกจากโฟลเดอร์เพลง: {"fav": {vid: เวลาที่กด}, "plays": {vid: {"n": ครั้ง, "last": เวลา}}}
USER_F = LIBRARY / "user.json"
# Serialize favorite changes, media cleanup, preparation and deletion.
user_lock = threading.Lock()


def song_dirs():
    return (d for d in LIBRARY.iterdir() if VID_RE.fullmatch(d.name) and not d.is_symlink() and d.is_dir())


def read_user() -> dict:
    # Call under user_lock. Either copy protects a song, even after a failed write.
    try:
        u = json.loads(USER_F.read_text("utf-8"))
    except (FileNotFoundError, ValueError):
        u = {}
    if not isinstance(u, dict):
        u = {}
    for key in ("fav", "plays"):
        if not isinstance(u.get(key), dict):
            u[key] = {}
    for d in song_dirs():
        marker = d / ".favorite"
        if marker.exists():
            u["fav"].setdefault(d.name, marker.stat().st_mtime)
        elif d.name in u["fav"]:
            marker.touch()  # backfill favorites saved before per-song markers
    return u


def write_user(u: dict) -> None:
    tmp = USER_F.with_suffix(".tmp")
    tmp.write_text(json.dumps(u, ensure_ascii=False), "utf-8")
    tmp.replace(USER_F)


def media_files(d: Path):
    # Only generated media counts toward the cache limit. Keep small song records in place.
    for f in d.iterdir():
        if f.is_symlink():
            continue
        if f.name == "chunks" and f.is_dir():
            yield from (p for p in f.iterdir() if p.is_file() and not p.is_symlink()
                        and (p.suffix == ".flac" or p.name == "pipeline.txt"))
        elif f.is_file() and (f.name in ("source.wav", "source.tmp.wav")
                              or f.name.startswith(("dl.", "video.part."))
                              or (f.stem == "video" and f.suffix in VIDEO_TYPES)):
            yield f


def media_size(d: Path) -> int:
    size = 0
    for f in media_files(d):
        with contextlib.suppress(FileNotFoundError):
            size += f.stat().st_size
    return size


def processing(vid: str) -> bool:
    song = engine.get(vid)
    job = engine.tx.get(vid)
    return bool((song and song.stage not in ("done", "error"))
                or (job and job.state in ("queued", "running"))
                or video_jobs.get(vid, {}).get("state") == "downloading")


def enforce_limit() -> list[str]:
    """Evict least recently played regular media. Never charge favorites or saved lyrics."""
    with user_lock:
        max_gb = get_max_gb()
        if max_gb <= 0:
            return []
        favs = read_user()["fav"]
        entries = [(last_played(d), media_size(d), d) for d in song_dirs() if d.name not in favs]
        total = sum(size for _, size, _ in entries)
        removed = []
        for _, size, d in sorted(entries, key=lambda e: e[0]):
            if total <= max_gb * 1e9:
                break
            recent = time.time() - in_use.get(d.name, 0) < IN_USE_SEC
            if not size or d.name == engine.active or processing(d.name) or recent:
                continue
            meta = read_meta(d)
            if meta is None and (d / "meta.json").exists():
                continue
            if meta is not None:
                # Invalidate the ready flag before removing any chunks, even on interruption.
                meta.update(complete=False, media_evicted=True)
                write_meta(d, meta)
            engine.songs.pop(d.name, None)
            for f in media_files(d):
                f.unlink(missing_ok=True)
            total -= size
            removed.append(d.name)
        return removed


# เพลงแยกเสร็จแล้วขนาดโตขึ้น เช็กเพดานอีกครั้ง
engine.on_finish = lambda song: threading.Thread(target=enforce_limit, daemon=True).start()


@app.get("/api/library")
def library():
    songs = []
    total = favorite = regular = 0
    with user_lock:
        u = read_user()
        for d in song_dirs():
            size = dir_size(d)
            total += size
            fav = d.name in u["fav"]
            if fav:
                favorite += size
            else:
                regular += media_size(d)
            m = read_meta(d)
            if not m or m.get("media_evicted"):
                continue
            m["fav"] = fav
            pl = u["plays"].get(d.name) or {}
            m["plays"], m["sung_at"] = pl.get("n", 0), pl.get("last", 0)
            m["size_mb"] = round(size / 1e6, 1)
            m["played"] = last_played(d)
            m["model_name"] = PROFILES.get(profile_of(m.get("pipeline")) or "", {}).get("name", "วิธีเก่า")
            songs.append(m)
    songs.sort(key=lambda m: m["played"], reverse=True)
    return {"songs": songs, "total_mb": round(total / 1e6, 1), "favorite_mb": round(favorite / 1e6, 1),
            "cache_mb": round(regular / 1e6, 1), "max_gb": get_max_gb(), "model": model_info()}


class Fav(BaseModel):
    on: bool


@app.put("/api/songs/{vid}/fav")
def set_fav(vid: str, body: Fav):
    check_vid(vid)
    with user_lock:
        u = read_user()
        d = LIBRARY / vid
        if not d.is_dir() or d.is_symlink() or (read_meta(d) or {}).get("media_evicted"):
            raise HTTPException(404, "ไม่พบเพลงในคลัง")
        marker = d / ".favorite"
        if body.on:
            marker.touch()
            u["fav"][vid] = time.time()
        else:
            u["fav"].pop(vid, None)
        write_user(u)
        if not body.on:
            marker.unlink(missing_ok=True)
    if not body.on:
        enforce_limit()
    return {"fav": body.on}


@app.post("/api/songs/{vid}/sung")
def mark_sung(vid: str):
    """จอหลักเรียกเมื่อเพลงเล่นไปแล้วพอสมควร (นับเป็นร้องหนึ่งครั้ง)"""
    check_vid(vid)
    with user_lock:
        u = read_user()
        pl = u["plays"].setdefault(vid, {"n": 0, "last": 0})
        pl["n"] += 1
        pl["last"] = time.time()
        write_user(u)
    return pl


class Settings(BaseModel):
    max_gb: float | None = None
    model: str | None = None


@app.put("/api/settings")
def save_settings(body: Settings):
    settings = read_settings()
    if body.model is not None:
        if body.model not in PROFILES:
            raise HTTPException(400, "ไม่รู้จักโมเดลนี้")
        engine.set_profile(body.model)
        settings["model"] = body.model
    if body.max_gb is not None:
        settings["max_gb"] = max(0.0, min(1000.0, body.max_gb))
    SETTINGS_F.write_text(json.dumps(settings), "utf-8")
    removed = enforce_limit() if body.max_gb is not None else []
    return {"max_gb": get_max_gb(), "removed": removed, "model": model_info()}


class RemoteVia(BaseModel):
    via: Literal["tailscale", "wifi"]


@app.put("/api/remote")
async def set_remote(body: RemoteVia):
    """เลือกวิธีต่อรีโมต: tailscale (ใช้ได้ทุกที่ เฉพาะเครื่องในบัญชี) หรือ wifi (ทุกเครื่องใน Wi-Fi เดียวกัน)"""
    settings = read_settings()
    settings["remote"] = body.via
    SETTINGS_F.write_text(json.dumps(settings), "utf-8")
    remote_state["lan"] = LAN_FORCED or body.via == "wifi"
    if not remote_state["lan"]:  # ตัดรีโมตที่ต่อผ่าน Wi-Fi อยู่ทันที ไม่ต้องรอให้หลุดเอง
        for ws in [*hub.players, *hub.remotes]:
            if not await is_trusted(ws.scope):
                with contextlib.suppress(Exception):
                    await ws.close(code=1008)
    return {"via": body.via, "lan": remote_state["lan"]}


def lan_ip() -> str | None:
    """IP ของเครื่องนี้ใน Wi-Fi บ้าน (เชื่อมต่อแบบ UDP ไม่ได้ส่งข้อมูลออกไปจริง)"""
    import socket

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sk:
            sk.connect(("10.255.255.255", 1))
            return sk.getsockname()[0]
    except OSError:
        return None


@app.get("/api/remote-link")
def remote_link(request: Request):
    """ลิงก์รีโมตสำหรับมือถือ + QR (SVG) ให้สแกนจากจอหลัก"""
    import segno

    port = request.url.port or 80

    def link(host: str | None):
        if not host:
            return None
        url = f"http://{host}:{port}/#remote"
        svg = segno.make(url, error="m").svg_data_uri(scale=6, border=2, dark="#111", light="#fff")
        return {"url": url, "svg": svg}

    ts = next((str(ip) for ip in tailscale_ips() if ip.version == 4), None)
    via = read_settings().get("remote") or ("wifi" if LAN_FORCED else "tailscale")
    return {"via": via, "forced": LAN_FORCED, "tailscale": link(ts), "wifi": link(lan_ip())}


@app.get("/api/model")
def get_model_info():
    return model_info()


@app.delete("/api/songs/{vid}")
def delete_song(vid: str):
    check_vid(vid)
    with user_lock:
        if vid in read_user()["fav"]:
            raise HTTPException(409, "เอาออกจากเพลงโปรดก่อนลบ")
        if processing(vid):
            raise HTTPException(409, "เพลงนี้กำลังเตรียมอยู่ ลบไม่ได้ตอนนี้")
        engine.songs.pop(vid, None)
        engine.tx.pop(vid, None)
        in_use.pop(vid, None)
        d = LIBRARY / vid
        if d.is_dir() and not d.is_symlink():
            shutil.rmtree(d)
    return {"ok": True}


# ---------------------------------------------------------------- lyrics


def transcript(d: Path):
    path = d / "transcript.json"
    return json.loads(path.read_text("utf-8")).get("words", []) if path.exists() else []


def save_lyrics(cache: Path, data: dict):
    tmp = cache.with_suffix(f".{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
    tmp.replace(cache)


@app.get("/api/songs/{vid}/lyrics/candidates")
def lyrics_candidates(vid: str, q: str | None = None):
    d = LIBRARY / check_vid(vid)
    meta = read_meta(d)
    if not meta:
        raise HTTPException(404)
    ranked, errors = lookup.search(meta, q or "", transcript(d))
    rows = [r for r, _ in ranked]
    selected = rows[:10]
    # Reserve one slot for the second catalog even when there are many releases.
    if len(selected) == 10 and len({lookup.source(r) for r in selected}) == 1:
        alternate = next((r for r in rows[10:] if lookup.source(r) != lookup.source(selected[0])), None)
        if alternate:
            selected[-1] = alternate
    items = []
    for row in selected:
        text = row.get("syncedLyrics") or row.get("plainLyrics") or ""
        first = next((line.strip() for line in re.sub(r"\[.*?\]", "", text).splitlines() if line.strip()), "")
        items.append({"id": row["id"], "track": row["trackName"], "artist": row.get("artistName", ""),
                      "duration": row.get("duration") or 0, "first": first[:60],
                      "source": lookup.source(row), "timed": bool(row.get("syncedLyrics"))})
    return {"query": q or next(iter(lookup.queries(meta)), ""), "duration": meta.get("duration") or 0,
            "items": items, "errors": errors}


def clean_pasted_lyrics(text: str) -> str:
    """Remove a three-song recommendation list only at a clear section boundary."""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if line.strip().casefold() != "you might also like":
            continue
        j = i + 1
        entries = []
        while j < len(lines) and not lines[j].strip().startswith("["):
            if lines[j].strip():
                entries.append(lines[j])
            j += 1
        if len(entries) == 6 and (j == len(lines) or re.fullmatch(
                r"\[(?:pre[- ]?chorus|chorus|verse|bridge|outro|hook|refrain)\b[^]]*\]",
                lines[j].strip(), re.I)):
            return "\n".join(lines[:i] + lines[j:]).strip()
    return text


class PastedLyrics(BaseModel):
    text: str = Field(min_length=1, max_length=30000)


@app.put("/api/songs/{vid}/lyrics/import")
def import_lyrics(vid: str, body: PastedLyrics):
    """Save user-supplied lyrics."""
    d = LIBRARY / check_vid(vid)
    meta = read_meta(d)
    if not meta:
        raise HTTPException(404)
    original = body.text.strip()
    text = clean_pasted_lyrics(original)
    if not text or re.match(r"https?://", text, re.I) or not re.sub(r"\[.*?\]", "", text).strip():
        raise HTTPException(400, "กรุณาวางเนื้อเพลง")
    timed = bool(parse_lrc(text))
    data = {"found": True, "source": "Manual", "imported": True,
            "title": meta.get("track") or meta.get("title", ""), "artist": meta.get("artist", ""),
            "lrc": text if timed else "", "offset": 0, "shift": None}
    if not timed:
        data["plain"] = text
    if text != original:
        data["originalPaste"] = original
    with engine.cv:
        save_lyrics(d / "lyrics.json", data)
        engine.refresh_lyrics_language(vid, d, text, meta.get("n_chunks", 0) if meta.get("complete") else 0)
    return data


@app.get("/api/songs/{vid}/lyrics")
def lyrics(vid: str, q: str | None = None, id: str | None = None):
    d = LIBRARY / check_vid(vid)
    meta = read_meta(d)
    if not meta:
        raise HTTPException(404)
    cache = d / "lyrics.json"
    old = json.loads(cache.read_text("utf-8")) if cache.exists() else {}
    if not q and id is None and (old.get("lrc") or old.get("plain")):
        return old
    errors = []
    words = transcript(d)
    if id is not None:
        try:
            best = lookup.fetch(id)
        except lookup.PROVIDER_ERRORS as exc:
            raise HTTPException(502, "โหลดเนื้อเพลงไม่สำเร็จ") from exc
    else:
        ranked, errors = lookup.search(meta, q or "", words)
        best = None
        for row, confident in ranked:
            if not confident and not q:
                continue
            if lookup.source(row) == "Siamzone" and not row.get("plainLyrics"):
                try:
                    row = lookup.fetch(row["id"])
                except lookup.PROVIDER_ERRORS:
                    errors.append("Siamzone")
                    continue
            best = row
            break
    if not best or not (best.get("syncedLyrics") or best.get("plainLyrics")):
        # Do not cache a miss or a network outage. The UI can still request local transcription.
        return {"found": False, "errors": errors, "retryWithVocals": not words and not q and id is None}
    result = {"found": True, "source": lookup.source(best), "id": best["id"],
              "title": best.get("trackName", ""), "artist": best.get("artistName", ""),
              "lrc": best.get("syncedLyrics") or "", "offset": 0, "shift": None}
    if not result["lrc"]:
        result["plain"] = best["plainLyrics"]
    if not q and id is None and cache.exists():
        latest = json.loads(cache.read_text("utf-8"))
        if latest != old and (latest.get("lrc") or latest.get("plain")):
            return latest
    save_lyrics(cache, result)
    return result


ACT_FPS = 20


@app.get("/api/songs/{vid}/vocal-activity")
def vocal_activity(vid: str):
    """ความดังของเสียงร้อง (จากช่องเสียงร้องที่แยกแล้ว) 20 ค่าต่อวินาที, 0 = เงียบ, 1 = ร้องเต็มเสียง
    ใช้ย้อมสีเนื้อเพลงตามจังหวะที่ร้องจริง และจับเวลาเนื้อเพลงให้ตรงอัตโนมัติ
    ช่วงที่ยังแยกไม่เสร็จเป็น null"""
    import numpy as np
    import soundfile as sf

    d = LIBRARY / check_vid(vid)
    cache = d / "vocal_activity.json"
    if cache.exists():
        return json.loads(cache.read_text("utf-8"))
    meta = read_meta(d) or {}
    s = engine.get(vid)
    n = (s.n_chunks if s and s.n_chunks else 0) or meta.get("n_chunks") or 0
    if not n:
        raise HTTPException(404, "ยังไม่มีข้อมูลเสียงร้อง")
    hop = SR // ACT_FPS
    per_chunk = CHUNK_SEC * ACT_FPS
    db, missing = [], False
    for i in range(n):
        # นักร้องหลัก + คอรัส (ท่อนร้องหมู่ก็เป็นเนื้อเพลงเหมือนกัน)
        paths = [d / "chunks" / f"{i:03d}_{st}.flac" for st in ("vocals", "chorus") if st in STEMS]
        if not all(p.exists() for p in paths):
            db += [None] * per_chunk
            missing = True
            continue
        x = sum(sf.read(str(p), dtype="float32", always_2d=True)[0].mean(axis=1) for p in paths)
        frames = len(x) // hop
        rms = np.sqrt((x[: frames * hop].reshape(frames, hop) ** 2).mean(axis=1) + 1e-12)
        db += list(20 * np.log10(rms))
    known = np.array([v for v in db if v is not None])
    if not len(known):
        raise HTTPException(404, "ยังไม่มีข้อมูลเสียงร้อง")
    # เทียบกับช่วงที่ร้องดังของเพลงนี้เอง: ต่ำกว่าระดับดัง 24 dB ถือว่าไม่ได้ร้อง
    loud = float(np.percentile(known, 95))
    act = [None if v is None else round(float(np.clip((v - (loud - 24)) / 12, 0, 1)), 2) for v in db]
    result = {"fps": ACT_FPS, "activity": act, "complete": not missing}
    if not missing:
        cache.write_text(json.dumps(result), "utf-8")
    return result


# ---------------------------------------------------------------- lyric sync (Whisper)
# จับคู่ข้อความที่ Whisper ได้ยินจากเสียงร้อง กับเนื้อเพลงทีละตัวอักษร (semi-global alignment)
# ได้เวลาเริ่ม-จบจริงของแต่ละบรรทัด ทนต่อการได้ยินผิดบางคำ บทพูดในต้น MV และท่อนที่ร้องไม่ตรงเนื้อ

_TH_DROP = set("่้๊๋์ํ็ฺ") | set(".,!?-'\"()[]{}:;…“”‘’~♪")


def _chars(s: str) -> list[str]:
    return [c for c in s.lower() if c not in _TH_DROP and not c.isspace()]


def parse_lrc(lrc: str) -> list[tuple[float, str]]:
    out = []
    for raw in lrc.splitlines():
        text = re.sub(r"\[[^\]]*\]", "", raw).strip()
        for m, sec in re.findall(r"\[(\d+):(\d+(?:\.\d+)?)\]", raw):
            if text:
                out.append((int(m) * 60 + float(sec), text))
    return sorted(out, key=lambda row: row[0])


def sync_lines(lines: list[tuple[float, str]], words: list[dict], *, untimed=False, partial=False) -> dict | None:
    import numpy as np

    # Associate each normalized character with its interval within a Whisper
    # token. Thai tokens often cover only part of a displayed word.
    T, intervals = [], []
    for idx, w in enumerate(words):
        cs = _chars(w["w"])
        step = (w["e"] - w["s"]) / max(1, len(cs))
        for k, c in enumerate(cs):
            T.append(ord(c))
            intervals.append((idx, w["s"] + step*k, w["s"] + step*(k+1)))
    L, LI, lengths = [], [], []
    for i, (_, txt) in enumerate(lines):
        cs = _chars(txt)
        lengths.append(len(cs))
        for pos, c in enumerate(cs):
            L.append(ord(c))
            LI.append((i, pos))
    n, m = len(L), len(T)
    if n < 6 or m < 6 or n * m > 25_000_000:
        return None
    # Scale scores by five to represent the 0.4 transcript gap exactly.
    # For a horizontal run ending at j, maximize best[k] + (j-k)*GAP_T
    # over k <= j with a single NumPy prefix maximum per row.
    MATCH, MIS, GAP_L, GAP_T = 10, -5, -5, -2
    Tarr = np.array(T, dtype=np.int32)
    B = np.zeros((n + 1, m + 1), np.int8)
    prev = np.zeros(m + 1, np.int32)
    gap = np.arange(m + 1, dtype=np.int32) * GAP_T
    peak, endpoint = 0, (0, 0)
    for i in range(1, n + 1):
        diag = prev[:-1] + np.where(Tarr == L[i - 1], np.int32(MATCH), np.int32(MIS))
        up = prev[1:] + GAP_L
        row = np.empty_like(prev)
        row[0] = prev[0] + GAP_L
        row[1:] = np.maximum(diag, up)
        prev = np.maximum.accumulate(row - gap) + gap
        B[i, 1:] = np.where(prev[1:] > row[1:], 3, np.where(diag >= up, 1, 2))
        if partial and (score := prev.max()) > peak:
            peak, endpoint = score, (i, int(prev.argmax()))
    # While Whisper is running, leave the unheard lyric suffix unpenalized.
    i, j = endpoint if partial else (n, int(prev.argmax()))
    hits = [[] for _ in lines]
    while i > 0 and j > 0:
        b = B[i, j]
        if b == 1:
            if L[i - 1] == T[j - 1]:
                line, pos = LI[i - 1]
                hits[line].append((pos, *intervals[j - 1]))
            i -= 1; j -= 1
        elif b == 2:
            i -= 1
        else:
            j -= 1
    # เวลาเริ่ม-จบของบรรทัดที่จับคู่ได้มากพอ
    raw, curves = [], []
    retained = 0
    for matches, size in zip(hits, lengths):
        # Repeated choruses can pull stray matches across an instrumental break.
        # Keep the largest contiguous run for this line.
        runs = [[]]
        for match in reversed(matches):
            if runs[-1] and match[2] - runs[-1][-1][3] > 5:
                runs.append([])
            runs[-1].append(match)
        matches = max(runs, key=len)
        if len(matches) < max(2, 0.4 * size):
            raw.append(None)
            curves.append([])
            continue
        # Each segment is [start seconds, end seconds, first character,
        # exclusive end character]. Equal positions across a pause hold color.
        segments = []
        previous = None
        for pos, token, start, end in matches:
            if end <= start:
                continue
            if segments and token == previous:
                segments[-1][1] = round(end, 3)
                segments[-1][3] = pos + 1
            else:
                start = max(start, segments[-1][1]) if segments else start
                if end <= start:
                    continue
                segments.append([round(start, 3), round(end, 3), pos, pos + 1])
            previous = token
        if segments:
            retained += len(matches)
        raw.append((segments[0][0], segments[-1][1]) if segments else None)
        curves.append(segments if len(matches) >= .55 * size else [])

    known = [i for i, anchor in enumerate(raw) if anchor]
    if partial:
        if not known:
            return None
        count = known[-1] + 1
        lines, raw, curves = lines[:count], raw[:count], curves[:count]
        n = sum(lengths[:count])
        if retained < max(6, .6 * n):
            return None
    strong = (len(known) >= max(2, .5 * len(lines)) and retained >= .55 * n) or (len(lines) == 1 and retained == n)
    if strong:
        # Trust the performance even if a provider timed a different edit.
        # Interpolate only the gaps between matched lines.
        anchors = [raw[i][0] for i in known]
        start = np.interp(range(len(lines)), [-1, *known, len(lines)], [0, *anchors, words[-1]["e"]])
        return {"starts": [round(float(t), 2) for t in np.maximum.accumulate(start)],
                "ends": [round(r[1], 2) if r else None for r in raw],
                "matched": len(known), "lines": len(lines), "wordTiming": curves}
    if untimed or partial:
        return None
    d = [r[0] - lines[k][0] if r else None for k, r in enumerate(raw)]
    good = [x for x in d if x is not None]
    if len(good) < max(4, 0.3 * len(lines)):
        return None
    # ตัดบรรทัดที่ระยะเลื่อนต่างจากบรรทัดรอบ ๆ มาก (จับคู่ผิดที่) แล้วเติมจากบรรทัดข้างเคียง
    out_d = []
    for k in range(len(lines)):
        near = [x for x in d[max(0, k - 4): k + 5] if x is not None]
        med = float(np.median(near)) if near else float(np.median(good))
        out_d.append(d[k] if d[k] is not None and abs(d[k] - med) <= 1.5 else None)
    known = [k for k, x in enumerate(out_d) if x is not None]
    if len(known) < max(3, .25 * len(lines)):
        return None
    starts, ends = [], []
    for k, (t, _) in enumerate(lines):
        if out_d[k] is None:  # ใช้ระยะเลื่อนของบรรทัดที่ใกล้ที่สุดสองฝั่ง
            lo = max((x for x in known if x < k), default=None)
            hi = min((x for x in known if x > k), default=None)
            dd = [out_d[x] for x in (lo, hi) if x is not None]
            starts.append(round(t + sum(dd) / len(dd), 2)); ends.append(None)
        else:
            starts.append(round(raw[k][0], 2)); ends.append(round(raw[k][1], 2))
    for k in range(1, len(starts)):  # ลำดับต้องไม่สลับ
        starts[k] = max(starts[k], starts[k - 1] + 0.1)
    return {"starts": starts, "ends": ends, "matched": len(known), "lines": len(lines),
            "wordTiming": [curve if delta is not None else [] for curve, delta in zip(curves, out_d)]}


def whisper_lyrics(words):
    # The transcript already carries exact token boundaries. Do not align it
    # against itself or persist it as an external lyric selection.
    lines, ends, curves = [], [], []
    for group, text in lookup.transcript_groups(words):
        pos, segments = 0, []
        for word in group:
            end = pos + len(_chars(word["w"]))
            if end > pos and word["e"] > word["s"]:
                segments.append([word["s"], word["e"], pos, end])
            pos = end
        lines.append((group[0]["s"], text))
        ends.append(group[-1]["e"])
        curves.append(segments)
    return {"found": True, "source": "Whisper", "lrc": lookup.timed_text(lines), "offset": 0,
            "aligned": {"starts": [t for t, _ in lines], "ends": ends, "wordTiming": curves}}


def plain_lines(text):
    return [(0, line.strip()) for line in text.splitlines()
            if line.strip() and not re.fullmatch(r"\[.*?\]", line.strip())]


def preview_sync(lyr, words):
    """Provisional timing never replaces saved lyrics or the full-song match."""
    if not words:
        return None
    if not (lyr.get("lrc") or lyr.get("plain")):
        return whisper_lyrics(words)
    timed = bool(lyr.get("lrc"))
    lines = parse_lrc(lyr["lrc"]) if timed else plain_lines(lyr["plain"])
    sync = sync_lines(lines, words, partial=True)
    if not sync:
        return None
    count = sync["lines"]
    if timed:
        # Keep provider spacing for the part Whisper has not heard yet.
        delta = sync["starts"][-1] - lines[count - 1][0]
        sync["starts"].extend(round(t + delta, 2) for t, _ in lines[count:])
        return {"aligned": sync}
    return {"aligned": sync, "source": lyr.get("source"),
            "lrc": lookup.timed_text(zip(sync["starts"], (text for _, text in lines))),
            "tail": [text for _, text in lines[count:]]}


@app.get("/api/songs/{vid}/lyrics/sync")
def lyrics_sync(vid: str, fallback: bool = False, since: int = 0):
    """เวลาจริงของแต่ละบรรทัดจากการฟังเสียงร้อง (Whisper) ถ้ายังไม่พร้อมบอกสถานะ"""
    d = LIBRARY / check_vid(vid)
    meta = read_meta(d) or {}
    cache = d / "lyrics.json"
    lyr = json.loads(cache.read_text("utf-8")) if cache.exists() else {}
    if not (lyr.get("lrc") or lyr.get("plain") or fallback):
        return {"state": "nolyrics"}
    tx_f = d / "transcript.json"
    if not tx_f.exists():
        if meta.get("complete"):
            job = engine.want_transcript(vid, d, meta.get("n_chunks") or 0)
        else:
            job = engine.tx.get(vid)
            if not job:
                return {"state": "waiting"}
        if not job:
            return {"state": "off"}
        with engine.cv:
            if job.state == "error":
                return {"state": "error", "error": job.error}
            pending = job.state != "done"
            result = {"state": job.state, "progress": round(job.progress, 2), "revision": len(job.words)}
            words = list(job.words) if pending and len(job.words) != since else []
        if pending:
            if words:
                result["preview"] = preview_sync(lyr, words)
            return result
        if not tx_f.exists():
            return {"state": "empty"}
    version = f"words-v1:{tx_f.stat().st_mtime_ns}"
    if not lyr.get("lrc"):
        words = transcript(d)
        if not words:
            return {"state": "empty"}
        if lyr.get("plain"):
            lines = plain_lines(lyr["plain"])
            aligned = sync_lines(lines, words, untimed=True)
            if aligned:
                lrc = lookup.timed_text(zip(aligned["starts"], (line for _, line in lines)))
                # A manual choice made while alignment was running takes precedence.
                if json.loads(cache.read_text("utf-8")) != lyr:
                    return {"state": "changed"}
                aligned["version"] = version
                lyr.update(lrc=lrc, aligned=aligned)
                save_lyrics(cache, lyr)
                return {"state": "done", "lyrics": lyr}
            if lyr.get("imported"):
                # Keep the chosen words visible even if Whisper cannot time them.
                return {"state": "unaligned"}
        return {"state": "done", "lyrics": whisper_lyrics(words)}
    if (lyr.get("aligned") or {}).get("version") == version:
        return {"state": "done", **lyr["aligned"]}
    key = f"{version}:{hashlib.md5(lyr['lrc'].encode()).hexdigest()[:10]}"
    if lyr.get("sync", {}).get("key") == key:
        return {"state": "done", **lyr["sync"]}
    words = json.loads(tx_f.read_text("utf-8")).get("words", [])
    res = sync_lines(parse_lrc(lyr["lrc"]), words)
    sync = {"key": key, **(res or {"starts": None})}
    latest = json.loads(cache.read_text("utf-8"))
    if latest.get("lrc") != lyr["lrc"]:
        return {"state": "changed"}
    latest.pop("aligned", None)
    latest["sync"] = sync
    save_lyrics(cache, latest)
    return {"state": "done", **sync}


class Offset(BaseModel):
    offset: float
    shift: float | None = None  # ระยะเลื่อนของผลจับจังหวะอัตโนมัติตอนที่ผู้ใช้ปรับ (0/ไม่มี = เลื่อนจากเวลาใน LRC ตรง ๆ)


@app.put("/api/songs/{vid}/lyrics/offset")
def lyrics_offset(vid: str, body: Offset):
    cache = LIBRARY / check_vid(vid) / "lyrics.json"
    if not cache.exists():
        raise HTTPException(404)
    data = json.loads(cache.read_text("utf-8"))
    data["offset"] = max(-60.0, min(60.0, round(body.offset, 2)))
    if body.shift is not None:
        data["shift"] = round(body.shift, 2)
    save_lyrics(cache, data)
    return data


app.mount("/", StaticFiles(directory=STATIC, html=True), name="static")
