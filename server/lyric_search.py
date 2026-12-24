"""Metadata and vocal matching for LRCLIB and Siamzone's Thai artist catalog."""
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher
from functools import lru_cache
from http.client import HTTPException
import html
import json
import re
import time
import unicodedata
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

PROVIDER_ERRORS = (OSError, ValueError, HTTPException)
POOL = ThreadPoolExecutor(max_workers=6, thread_name_prefix="lyrics")
SIAM = "https://www.siamzone.com/music/thailyric/"
DIRECT = re.compile(r"https?://(?:www\.)?siamzone\.com/music/thailyric/(\d{1,10})/?(?:[?#].*)?", re.I)
THAI = re.compile("[ก-๛]")
ALIASES = {"earthpatravee": "เอิ๊ต ภัทรวี", "zommarie": "ส้ม มารี", "jetseter": "เจ็ทเซ็ตเตอร์",
           "caloriesblahblah": "แคลอรี่ส์ บลาห์ บลาห์", "bodyslam": "บอดี้สแลม", "bigass": "บิ๊กแอส", "potato": "โปเตโต้",
           "tattoocolour": "แทททู คัลเลอร์", "getsunova": "เก็ตสึโนวา", "palmy": "ปาล์มมี่",
           "loso": "โลโซ", "carabao": "คาราบาว", "cocktail": "ค็อกเทล", "sillyfools": "ซิลลี่ ฟูลส์",
           "lipta": "ลิปตา"}


def compact(text):
    folded = unicodedata.normalize("NFKC", text or "").casefold()
    return re.sub(r"[^\wก-๛]", "", folded).replace("ํา", "ำ")


def artist_name(text, aliases=ALIASES):
    return aliases.get(compact(text), text)


def normalize_query(text):
    # Correct whole words, not every ฎ/ฏ. Never change the stored video or provider title.
    text = re.sub(r"[\u200b\u2060\ufeff]", "", unicodedata.normalize("NFC", text))
    for typo, spelling in (("ปฎิเสธ", "ปฏิเสธ"), ("อนุญาติ", "อนุญาต"),
                           ("ปาฎิหาริย์", "ปาฏิหาริย์"), ("โอกาศ", "โอกาส")):
        text = text.replace(typo, spelling)
    return " ".join(text.split())


def clean(text):
    text = normalize_query(text)
    text = re.sub(r"[\[【(「][^\]】)」]*[\]】)」]", " ", text).strip() or text
    text = re.sub(r"(?i)\b(?:official|music video|m/?v|lyrics?|audio|video|karaoke|hd|4k|visualizer)\b|เนื้อเพลง|คาราโอเกะ", " ", text)
    return " ".join(text.split()).strip(" -|·")


def parts(meta):
    title = clean(meta.get("title") or "")
    fields = re.split(r"\s+[-:]\s*|\s*-\s+|\s*[–—|]\s*|(?<=[ก-๛])-(?=[ก-๛a-zA-Z])"
                      r"|(?<=[a-zA-Z0-9])-(?=[ก-๛])|(?<=[ก-๛])\s+l\s+(?=[a-zA-Z])", title)
    return [re.split(r"(?i)\s+(?:feat(?:uring)?|ft)\.?\s+", x)[0].strip() for x in fields if x.strip()]


def selected_alias(meta, row):
    """Infer a Latin → Thai artist pair only from an unambiguous matching title."""
    title = compact(clean(row.get("trackName") or ""))
    if not title or re.search(r"(?i)\bcover\b|คัฟเวอร์|ต้นฉบับ|original by", meta.get("title") or ""):
        return None
    artist = meta.get("artist")
    track = meta.get("track")
    fields = parts(meta)
    if track and compact(clean(track)) != title:
        return None
    if not track and not any(compact(field) == title for field in fields):
        return None
    if not artist:
        others = [field for field in fields if compact(field) != title]
        if len(fields) != 2 or len(others) != 1:
            return None
        artist = others[0]
    other = row.get("artistName") or ""
    if not isinstance(other, str):
        return None
    latin, thai = (other, artist) if THAI.search(artist) else (artist, other)
    key = compact(latin)
    if (key in ALIASES or not re.fullmatch(r"[a-z0-9]{3,60}", key) or not re.search("[a-z]", key)
            or not re.fullmatch(r"[a-zA-Z0-9 .’'-]{3,60}", latin)
            or not re.fullmatch(r"[ก-๛][ก-๛ .0-9-]{1,59}", thai)):
        return None
    return key, thai.strip()


def queries(meta):
    artist, track = meta.get("artist") or "", normalize_query(meta.get("track") or "")
    names = parts(meta)
    options = [f"{artist} {track}" if artist and track else "", track, " ".join(names), *names,
               clean(meta.get("title") or ""), meta.get("title")]
    return list(dict.fromkeys(x for x in options if x))[:4]


def get(url):
    agent = 'lamai-karaoke/0.1 (https://github.com/yongjaidee/lamai-karaoke)' if url.startswith('https://lrclib.net/') else 'lamai-karaoke/0.1'
    with urlopen(Request(url, headers={"User-Agent": agent}), timeout=6) as r:
        return r.read(3_000_000).decode("utf-8")


@lru_cache(maxsize=48)
def lrclib(q, bucket):
    rows = json.loads(get("https://lrclib.net/api/search?" + urlencode({"q": q})))
    if not isinstance(rows, list):
        raise ValueError("Invalid LRCLIB result")
    return rows


def siam_track(number):
    page = get(SIAM + number)
    title = re.search(r'<meta property="og:title" content="เนื้อเพลง (.*?) - (.*?)">', page)
    body = re.search(r'id="cf_async_1"[^>]*>\s*</ins>\s*<div[^>]*>(.*?)</div>', page, re.S)
    if not title or not body or not body[1].strip():
        raise ValueError("Siamzone markup changed")
    text = re.sub(r"<br\s*/?>", "\n", body[1], flags=re.I)
    text = html.unescape(re.sub(r"<[^>]+>", "", text))
    return {"id": "sz:" + number, "trackName": html.unescape(title[1]), "artistName": html.unescape(title[2]),
            "plainLyrics": "\n".join(x.strip() for x in text.splitlines() if x.strip())}


@lru_cache(maxsize=64)
def catalog(artist, bucket):
    try:
        page = get(SIAM + quote("เนื้อเพลง-" + artist, safe=""))
    except HTTPError as exc:
        if exc.code == 404:
            return []
        raise
    if 'property="og:title" content="เนื้อเพลง ' not in page:
        return []
    return [{"id": "sz:" + number, "trackName": html.unescape(title), "artistName": artist}
            for number, title in re.findall(r'href="/music/thailyric/(\d+)" title="เนื้อเพลง ([^"]+)"', page)]


def fetch(key):
    key = str(key)
    if re.fullmatch(r"sz:\d{1,10}", key):
        return siam_track(key[3:])
    if re.fullmatch(r"\d{1,12}", key):
        row = json.loads(get("https://lrclib.net/api/get/" + key))
        if not isinstance(row, dict) or str(row.get("id")) != key:
            raise ValueError("Invalid LRCLIB track")
        return row
    raise ValueError("Unknown lyric ID")


def similarity(a, b):
    return SequenceMatcher(None, a[:200], b[:200]).ratio() if a and b else 0


def grams(text):
    s = compact(text)[:10000]
    return {s[i:i+4] for i in range(len(s)-3)}


def rank(row, meta, q, vocals, aliases=ALIASES):
    title = compact(clean(row["trackName"]) or row["trackName"])
    primary = re.split(r"(?i)\s+(?:feat|ft)\.?\s+|, ", row.get("artistName") or "")[0]
    artist = compact(artist_name(primary, aliases))
    names = parts(meta)
    track = meta.get("track")
    titles = [normalize_query(track)] if track else names
    artists = [meta["artist"]] if meta.get("artist") else [n for n in names if compact(n) != title]
    t = max((similarity(title, compact(x)) for x in titles), default=0)
    a = max((similarity(artist, compact(artist_name(x, aliases))) for x in artists), default=0)
    if len(names) == 1 and title and title in compact(names[0]):
        remaining = compact(names[0]).replace(title, "", 1)
        if artist and artist == compact(artist_name(remaining, aliases)):
            t = a = 1
    dur, length = meta.get("duration"), row.get("duration")
    delta = abs(dur - length) if dur and length else None
    duration = max(0, 1 - delta / 60) if delta is not None else 0
    match = 0
    if vocals:
        text = row.get("plainLyrics") or re.sub(r"\[.*?\]", "", row.get("syncedLyrics") or "")
        tokens = grams(text)
        if min(len(tokens), len(vocals)) >= 20:
            match = len(tokens & vocals) / min(len(tokens), len(vocals))
    score = 55*t + 26*a + 10*duration + 6*bool(row.get("syncedLyrics")) + 45*match
    if q:
        query = compact(q)
        score += 100 * max(similarity(title, query), similarity(title+artist, query), similarity(artist+title, query))
    title_only = not artists and delta is not None and delta < 8
    confident = (t >= .84 and (a >= .75 or title_only or match >= .25)) or match >= .48
    return score, confident


def search(meta, q="", words=(), *, learned=None):
    """Bound fan-out and keep provider failures distinct from an empty search."""
    q = q.strip()
    direct = DIRECT.fullmatch(q)
    if direct:
        try:
            return [(siam_track(direct[1]), True)], []
        except PROVIDER_ERRORS:
            return [], ["Siamzone"]
    aliases = {**(learned or {}), **ALIASES}
    bucket = int(time.time() // 180)
    original = q
    q = normalize_query(q)
    terms = list(dict.fromkeys((q, original))) if q else queries(meta)
    tasks = [(POOL.submit(lrclib, x, bucket), "LRCLIB") for x in terms]
    names = parts(meta)
    artists = [meta.get("artist")]
    if len(names) > 1:
        artists.extend(names[:2])
    elif not meta.get("artist"):
        # Siamzone catalogs are indexed by artist, including Latin-script names.
        artists.append(re.sub(r"(?i)\s+- Topic$", "", meta.get("channel") or "") or next(iter(names), ""))
    artists.extend(name for name in ALIASES if name in compact(meta.get("title")) and len(name) >= 5)
    if q:
        artists = [q, *q.split()[:1], *q.split()[-1:], *artists]
        artists.sort(key=lambda x: not x or compact(x) not in compact(q))
    candidates = []
    for name in artists:
        if not name:
            continue
        name = artist_name(re.split(r"(?i)\s+(?:ft|feat)\.?\s+|,| & ", name)[0], aliases)
        if 1 < len(name) <= 60 and name not in candidates:
            candidates.append(name)
    candidates.sort(key=lambda x: x not in aliases.values())
    for name in candidates[:3]:
        tasks.append((POOL.submit(catalog, name, bucket), "Siamzone"))
    vocals = grams("".join(w["w"] for w in words))
    ranked, errors = {}, set()
    for future, source in tasks:
        try:
            rows = future.result()
        except PROVIDER_ERRORS:
            errors.add(source)
            continue
        for row in rows:
            if not isinstance(row, dict) or not row.get("trackName") or not row.get("id") or row["id"] in ranked:
                continue
            if source == "LRCLIB" and not (row.get("syncedLyrics") or row.get("plainLyrics")):
                continue
            score, confident = rank(row, meta, q, vocals, aliases)
            if source == "Siamzone" and q:
                query, title = compact(q), compact(normalize_query(row["trackName"]))
                if (title not in query and query not in title and similarity(title, query) < .6
                        and compact(row["artistName"]) != compact(artist_name(q, aliases))):
                    continue
            if source == "Siamzone" and not q and score < 48:
                continue
            ranked[row["id"]] = (score, row, confident)
    return [(r, ok) for _, r, ok in sorted(ranked.values(), key=lambda x: -x[0])], sorted(errors)


def source(row):
    return "Siamzone" if str(row["id"]).startswith("sz:") else "LRCLIB"


def transcript_groups(words):
    lines, group = [], []
    for w in words:
        if group and (w["s"] - group[-1]["e"] > .8 or w["s"] - group[0]["s"] >= 4 or len(group) >= 10):
            lines.append(group)
            group = []
        group.append(w)
    if group:
        lines.append(group)
    for group in lines:
        text = " ".join(w["w"] for w in group)
        yield group, re.sub(r"(?<=[ก-๛]) (?=[ก-๛])", "", text)


def timed_text(lines):
    output = []
    for start, text in lines:
        minutes, ticks = divmod(round(max(start, 0)*100), 6000)
        output.append(f"[{minutes:02d}:{ticks/100:05.2f}]{text}")
    return "\n".join(output)
