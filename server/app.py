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
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import lyric_search as lookup
from . import mac_provider
from .pairing import COOKIE, REMEMBER, Pairing
from .engine import CHUNK_SEC, PROFILES, SR, STEMS, Engine, Song, pipeline_of, profile_of

ROOT = Path(__file__).resolve().parent.parent
LIBRARY = ROOT / "library"
STATIC = ROOT / "static"
LIBRARY.mkdir(exist_ok=True)
pairs = Pairing(LIBRARY / 'paired-devices.json')
FFMPEG = shutil.which("ffmpeg") or "ffmpeg"

app = FastAPI(title="Lamai Karaoke")
try:  # โมเดลที่ผู้ใช้เลือกไว้ครั้งก่อน (ไม่เคยเลือก = KARAOKE_PROFILE หรือ RoFormer + แยกคอรัส)
    _saved_model = json.loads((LIBRARY / "settings.json").read_text("utf-8")).get("model")
except Exception:  # noqa: BLE001
    _saved_model = None
engine = Engine(_saved_model)

# เครื่องนี้เท่านั้น ยกเว้นเมื่อเปิดให้จับคู่ผ่าน Wi-Fi บ้าน
LOOPBACK = [ip_network("127.0.0.0/8"), ip_network("::1/128")]
LAN = [ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]
try:
    _remote = json.loads((LIBRARY / "settings.json").read_text("utf-8")).get("remote")
except Exception:  # noqa: BLE001
    _remote = None
remote_state = {"lan": _remote == "wifi" or (_remote is None and os.environ.get("KARAOKE_ALLOW_LAN") == "1")}


def in_nets(ip, nets) -> bool:
    return any(ip in n for n in nets)


async def is_trusted(scope) -> bool:
    try:
        client = ip_address(scope["client"][0] if scope.get("client") else "")
    except ValueError:
        return False
    return in_nets(client, LOOPBACK) or (remote_state["lan"] and in_nets(client, LAN))


def local_admin(conn: Request | WebSocket) -> bool:
    return bool(conn.client and ip_address(conn.client.host).is_loopback
                and conn.url.hostname in {'localhost', '127.0.0.1', '::1'})


def same_origin(conn: Request | WebSocket) -> bool:
    origin = conn.headers.get('origin')
    if not origin:
        return isinstance(conn, Request) and conn.method in ('GET', 'HEAD')
    scheme = 'https' if conn.url.scheme in ('https', 'wss') else 'http'
    return origin == f"{scheme}://{conn.headers.get('host')}"


@app.middleware("http")
async def only_trusted_clients(request: Request, call_next):
    if not await is_trusted(request.scope) or not same_origin(request):
        return PlainTextResponse("Access denied", status_code=403)
    path = request.url.path
    local = local_admin(request)
    if not local and path not in ('/api/pair', '/pair.html', '/pair.js', '/logo.svg', '/apple-touch-icon.png'):
        if not pairs.lookup(request.cookies.get(COOKIE)):
            if path not in ('/', '/index.html'):
                return JSONResponse({'detail': 'Pairing required'}, 401)
            path = '/pair.html'
        elif request.method == 'DELETE' or path.startswith(('/api/remote', '/api/devices', '/api/settings')):
            return JSONResponse({'detail': 'Mac only'}, 403)

    if path == '/pair.html':
        response = FileResponse(STATIC / 'pair.html')
        response.headers['Referrer-Policy'] = 'same-origin'
        response.headers['Content-Security-Policy'] = ("default-src 'none'; script-src 'self'; style-src 'unsafe-inline'; "
                                                       "img-src 'self'; connect-src 'self'; form-action 'none'; base-uri 'none'")
    elif path in ('/', '/index.html'):
        page = (STATIC / 'index.html').read_text('utf-8')
        helper = ' data-shazam-helper' if local and mac_provider.shazam_enabled() else ''
        response = HTMLResponse(page.replace('<html lang="th">', f'<html lang="th" data-local{helper}>', 1) if local else page)
    else:
        response = await call_next(request)
    response.headers['X-Frame-Options'] = 'DENY'
    if path in ('/', '/index.html', '/pair.html') or path.startswith('/api/'):
        response.headers['Cache-Control'] = 'no-store'
    return response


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
        ticket = pairs.current()
        if ticket and ticket.get('owner') and ticket['owner'] is not self.main:
            pairs.ticket = None  # A guest invitation belongs to one live main screen.
        info = {"type": "presence", "players": len(self.players), "remotes": len(self.remotes),
                "has_main": self.main is not None}
        for ws in list(self.players):
            await self.send(ws, {**info, "is_main": ws is self.main,
                                 "can_invite": ws is self.main and ws in device_sockets})
        for ws in list(self.remotes):
            await self.send(ws, info)


hub = Hub()
device_sockets: dict[WebSocket, str] = {}


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    if not await is_trusted(ws.scope) or not same_origin(ws):
        await ws.close(code=4403)
        return
    device = None
    if not local_admin(ws):
        device = pairs.lookup(ws.cookies.get(COOKIE))
        if not device:
            await ws.close(code=4401)
            return
        device_sockets[ws] = device['id']
    role = None
    try:
        await ws.accept()
        while True:
            if device:
                try:
                    async with asyncio.timeout(max(0, device['expires'] - time.time())):
                        msg = await ws.receive_json()
                except TimeoutError:
                    await ws.close(code=4401)
                    break
                if not pairs.lookup(ws.cookies.get(COOKIE)):
                    await ws.close(code=4401)
                    break
            else:
                msg = await ws.receive_json()
            kind = msg.get("type")
            if kind == "hello" and role is None:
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
            elif kind == 'invite' and device and ws is hub.main and remote_state['lan']:
                data = make_invitation(ws, owner=ws)
                await hub.send(ws, {'type': 'invitation', 'data': data})
            elif kind == 'cancel-invite' and pairs.ticket and pairs.ticket.get('owner') is ws:
                pairs.ticket = None
            elif kind == "state" and role == "player" and ws is hub.main:
                hub.state = msg.get("state")
                for r in list(hub.remotes):
                    await hub.send(r, {"type": "state", "state": hub.state})
            elif kind == "cmd" and role == "remote":
                if msg.get('cmd') == 'guide':
                    continue  # Microphone activation is a local player action only.
                if hub.main:
                    await hub.send(hub.main, {"type": "cmd", "cmd": msg.get("cmd"), "args": msg.get("args") or {}})
                else:
                    await hub.send(ws, {"type": "error", "message": "ยังไม่มีจอหลักเปิดอยู่"})
    except WebSocketDisconnect:
        pass
    except Exception:  # noqa: BLE001  (ข้อความเสีย ฯลฯ)
        pass
    finally:
        device_sockets.pop(ws, None)
        was_main = ws is hub.main
        if pairs.ticket and pairs.ticket.get('owner') is ws:
            pairs.ticket = None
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
    via: Literal["off", "wifi"]


@app.put("/api/remote")
async def set_remote(body: RemoteVia):
    """เลือกใช้เฉพาะ Mac หรือเปิดให้จับคู่ผ่าน Wi-Fi บ้าน"""
    settings = read_settings()
    settings["remote"] = body.via
    SETTINGS_F.write_text(json.dumps(settings), "utf-8")
    remote_state["lan"] = body.via == "wifi"
    pairs.ticket = None
    if not remote_state["lan"]:  # ตัดรีโมตที่ต่อผ่าน Wi-Fi อยู่ทันที ไม่ต้องรอให้หลุดเอง
        for ws in list(device_sockets):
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
            host = sk.getsockname()[0]
            return host if in_nets(ip_address(host), LAN) else None
    except OSError:
        return None


@app.post('/api/remote-link')
async def remote_link(request: Request, remember: bool = False):
    previous = pairs.current()
    data = make_invitation(request, remember)
    await notify_invitation_end(previous)
    return data


async def notify_invitation_end(ticket):
    if ticket and ticket.get('owner') and pairs.ticket is not ticket:
        await hub.send(ticket['owner'], {'type': 'invitation-ended', 'id': ticket['id']})


def make_invitation(conn: Request | WebSocket, remember: bool = False, owner: WebSocket | None = None):
    """Return the secret only to the requesting screen, never in shared player state."""
    import segno

    pairs.ticket = None
    if not remote_state['lan']:
        return {'via': 'off'}
    host = lan_ip()
    if not host:
        return {'via': 'wifi', 'wifi': None}
    ticket = pairs.issue()
    if owner is not None:
        ticket['owner'] = owner
    scheme = 'https' if conn.url.scheme in ('https', 'wss') else 'http'
    port = conn.url.port or (443 if scheme == 'https' else 80)
    base = f"{scheme}://{host}:{port}/"
    qr = f"{base}pair.html#pair={ticket['qr']}&remember={int(remember)}"
    svg = segno.make(qr, error='m').svg_data_uri(scale=6, border=4, dark='#111', light='#fff')
    return {'via': 'wifi', 'wifi': {'url': base, 'svg': svg},
            'pin': ticket['pin'], 'id': ticket['id'], 'expires': ticket['expires']}


class PairRequest(BaseModel):
    code: str = Field(max_length=64)
    name: str = Field(max_length=48)
    remember: bool = Field(default=False, strict=True)


@app.post('/api/pair')
async def pair(body: PairRequest, request: Request):
    ticket = pairs.current()
    owner = ticket.get('owner') if ticket else None
    inviter = pairs.lookup(owner.cookies.get(COOKIE)) if owner is not None else None
    if owner is not None and (owner is not hub.main or not inviter or not remote_state['lan']):
        pairs.ticket = None
    remember = body.remember and owner is None
    token = pairs.exchange(body.code, body.name, remember, guest_until=inviter['expires'] if inviter else None)
    await notify_invitation_end(ticket)
    if not token:
        raise HTTPException(401, 'Invalid or expired invitation')
    response = JSONResponse({'ok': True})
    response.set_cookie(COOKIE, token, httponly=True, samesite='strict', secure=request.url.scheme == 'https',
                        max_age=REMEMBER if remember else None)
    return response


@app.get('/api/session')
async def session():
    return {'ok': True}


@app.get('/api/devices')
async def devices():
    ticket = pairs.current()
    return {'devices': pairs.devices(), 'invitation': ticket['id'] if ticket else None}


@app.delete('/api/devices/{device_id}')
async def revoke(device_id: str):
    pairs.revoke(device_id)
    for ws, owner in list(device_sockets.items()):
        if owner == device_id:
            with contextlib.suppress(Exception):
                await ws.close(code=4401)
    return {'ok': True}


@app.delete('/api/remote-link/{invitation_id}')
async def cancel_invitation(invitation_id: str):
    if pairs.ticket and pairs.ticket['id'] == invitation_id:
        pairs.ticket = None
    return {'ok': True}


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


def learned_aliases() -> dict[str, str] | None:
    try:
        data = json.loads((LIBRARY / "artist-aliases.json").read_text("utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        return None  # Ignore a damaged dictionary without replacing it.
    if isinstance(data, dict) and all(isinstance(v, str) and 1 < len(v) <= 60 for v in data.values()):
        return data
    return None


def remember_artist(meta, row):
    alias = lookup.selected_alias(meta, row)
    if not alias:
        return
    key, name = alias
    with user_lock:
        data = learned_aliases()
        if data is not None and key not in data:
            data[key] = name
            with contextlib.suppress(OSError):  # Optional learning must not break a successful selection.
                save_lyrics(LIBRARY / "artist-aliases.json", data)


@app.get("/api/songs/{vid}/lyrics/candidates")
def lyrics_candidates(vid: str, q: str | None = None):
    d = LIBRARY / check_vid(vid)
    meta = read_meta(d)
    if not meta:
        raise HTTPException(404)
    ranked, errors = lookup.search(meta, q or "", transcript(d), learned=learned_aliases())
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
            "items": items, "errors": errors, "hasMatch": any(confident for _, confident in ranked)}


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


class ShazamLookup(BaseModel):
    query: str | None = Field(default=None, min_length=1, max_length=120)
    id: str | None = Field(default=None, pattern=r'^[0-9]{1,16}$')
    url: str | None = Field(default=None, min_length=1, max_length=4096)


@app.post('/api/songs/{vid}/lyrics/shazam')
def shazam_request(vid: str, body: ShazamLookup, request: Request):
    if not (local_admin(request) and same_origin(request) and request.headers.get('sec-fetch-site') == 'same-origin'
            and mac_provider.shazam_enabled()):
        raise HTTPException(403, 'Local player only')
    if not read_meta(LIBRARY / check_vid(vid)):
        raise HTTPException(404)
    if body.url is not None:
        # Direct authorized retrieval for one verified discovery row: its public
        # Shazam lyrics page, through the built LamaiSearch helper.
        reply = mac_provider.shazam_lyrics(ROOT, body.url, body.id or '')
        if reply is None:
            return {'ok': False, 'error': 'missing'}
        return {'ok': True, 'id': body.id, 'text': reply['text'],
                'title': reply['title'], 'artist': reply['artist']}
    if (body.query is None) == (body.id is None):
        raise HTTPException(400, 'Supply a query, a recording ID, or a verified song URL')
    if body.id:
        # Connected-library file through the built LamaiSearch helper when it
        # exists; the Python file reader is the fallback when it does not.
        text = mac_provider.shazam_id_file(ROOT, body.id)
        if text is None:
            text = mac_provider.recording_file(LIBRARY, body.id)
        return {'ok': True, 'id': body.id, 'text': text} if text else {'ok': False, 'error': 'missing'}
    query = (body.query or '').strip()
    if not query or not query.isprintable():
        raise HTTPException(400, 'Invalid search')
    return mac_provider.shazam_search(ROOT, query)


class PastedLyrics(BaseModel):
    text: str = Field(min_length=1, max_length=30000)
    # Only the main player may label imports from the desktop or local helper.
    source: Literal["Manual", "Shazam", "Local"] = "Manual"
    automatic: bool = False  # playback may fill a miss, never replace a choice


@app.put("/api/songs/{vid}/lyrics/import")
def import_request(vid: str, body: PastedLyrics, request: Request):
    if body.source != "Manual" and not local_admin(request):
        raise HTTPException(403, "Mac only")
    return import_lyrics(vid, body)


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
    data = {"found": True, "source": body.source, "imported": True,
            "title": meta.get("track") or meta.get("title", ""), "artist": meta.get("artist", ""),
            "lrc": text if timed else "", "offset": 0, "shift": None}
    if not timed:
        data["plain"] = text
    if text != original:
        data["originalPaste"] = original
    with engine.cv:
        cache = d / "lyrics.json"
        if body.automatic and cache.exists():
            latest = json.loads(cache.read_text("utf-8"))
            if latest.get("plain") or latest.get("lrc"):
                raise HTTPException(409, "Lyrics already selected")
        save_lyrics(cache, data)
        engine.refresh_lyrics_language(vid, d, text, meta.get("n_chunks", 0) if meta.get("complete") else 0)
    return data


@app.get("/api/songs/{vid}/lyrics")
def lyrics_request(vid: str, request: Request, q: str | None = None, id: str | None = None):
    local = local_admin(request) and request.headers.get('sec-fetch-site') == 'same-origin'
    return lyrics(vid, q, id, allow_helper=local)


def lyrics(vid: str, q: str | None = None, id: str | None = None, *, allow_helper=False):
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
        ranked, errors = lookup.search(meta, q or "", words, learned=learned_aliases())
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
        if allow_helper and not q and id is None:
            extra = mac_provider.fallback(ROOT, vid, meta, offline=bool(errors))
            if extra:
                text = extra.pop('text').strip()
                if text and not re.match(r'https?://', text, re.I) and re.sub(r'\[.*?\]', '', text).strip():
                    result = dict(extra, found=True, lrc='', offset=0, shift=None)
                    result['lrc' if parse_lrc(text) else 'plain'] = text
                    with engine.cv:
                        latest = json.loads(cache.read_text('utf-8')) if cache.exists() else {}
                        if latest.get('lrc') or latest.get('plain'):
                            return latest
                        if read_meta(d) == meta:
                            save_lyrics(cache, result)
                            return result
        # Do not cache a miss or a network outage. The UI can still request local transcription.
        return {"found": False, "errors": errors, "retryWithVocals": not words and not q and id is None}
    result = {"found": True, "source": lookup.source(best), "id": best["id"],
              "title": best.get("trackName", ""), "artist": best.get("artistName", ""),
              "lrc": best.get("syncedLyrics") or "", "offset": 0, "shift": None}
    if not result["lrc"]:
        result["plain"] = best["plainLyrics"]
    with engine.cv:
        if not q and id is None and cache.exists():
            latest = json.loads(cache.read_text("utf-8"))
            if latest != old and (latest.get("lrc") or latest.get("plain")):
                return latest
        save_lyrics(cache, result)
    if id is not None:
        remember_artist(meta, best)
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
                with engine.cv:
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
