"""One bounded, optional macOS fallback; no network-accessible helper endpoint."""
import json
import os
import re
import subprocess
import threading
import unicodedata
from urllib.parse import urlencode

from . import lyric_search as lookup

_slot = threading.BoundedSemaphore(1)


def _credit(text):
    # Use the player's narrow punctuation folding. Python \w drops combining vowel marks.
    return re.sub(r'''[\s\u200b\ufeff()[\]"'.,!?_|\-–—·]+''', '',
                  unicodedata.normalize('NFC', text or '').lower())


def recording(meta):
    """Return title, artist and whether only the two credits (not their order) are known."""
    track = (meta.get('track') or '').strip()
    artist = (meta.get('artist') or '').strip()
    title = re.sub(r'(?i)(?:[\[(【「]\s*|\s+[-–—]\s+)official\s+'
                   r'(?:m/?v|(?:music |lyric )?video|audio|visualizer)\s*[\])】」]?\s*$',
                   '', meta.get('title') or '').strip()
    parts = re.split(r'\s*[-–—:]\s+|\s+[-–—]\s*', title)
    version = re.compile(r'(?i)(?:[\[(【「][^\])】」]*?|\s+[-–—]\s+(?:\d{4}\s+)?)'
                         r'\b(live|cover|remix|acoustic|instrumental|karaoke|remaster(?:ed)?)\b')
    if version.search(title) and not (version.search(track) and _credit(track) in map(_credit, [title, *parts])):
        return '', '', False
    if track and artist:
        return track, artist, False
    channel = re.sub(r'(?i) - Topic$', '', meta.get('channel') or '').strip()
    if len(parts) == 1:
        return track or title, artist or channel, False
    if len(parts) == 2:
        for index, part in enumerate(parts):
            if track and _credit(part) == _credit(track):
                return track, parts[1-index], False
            if not track and _credit(part) == _credit(artist or channel):
                return parts[1-index], part, False
        if not track and not artist:
            return parts[0], parts[1], True
    return '', '', False


def exact_lyrics(rows, title, artist, duration, pin, *, reversible=False):
    # The catalog supplies a release signature, not words. Never guess between editions.
    key = _credit
    credits = {(key(title), key(artist))}
    if reversible:
        credits.add((key(artist), key(title)))
    candidates = [r for r in rows if isinstance(r, dict) and r.get('trackId') and r.get('collectionName')
                  and (not pin or str(r['trackId']) == pin)
                  and (key(r.get('trackName')), key(r.get('artistName'))) in credits
                  and r.get('trackTimeMillis', 0) > 0
                  and abs(r['trackTimeMillis'] / 1000 - duration) <= (30 if pin else 8)]
    if len(candidates) != 1:
        return None
    track = candidates[0]
    title, artist = track['trackName'], track['artistName']
    seconds = round(track['trackTimeMillis'] / 1000)
    query = urlencode(dict(track_name=track['trackName'], artist_name=track['artistName'],
                           album_name=track['collectionName'], duration=seconds))
    row = json.loads(lookup.get('https://lrclib.net/api/get?' + query))
    if (not isinstance(row, dict) or type(row.get('id')) is not int or row.get('instrumental')
            or key(row.get('trackName')) != key(title) or key(row.get('artistName')) != key(artist)
            or key(row.get('albumName')) != key(track['collectionName']) or abs(row['duration'] - seconds) > 2):
        return None
    text = row.get('syncedLyrics') or row.get('plainLyrics')
    if isinstance(text, str) and 0 < len(text) <= 30_000:
        return {'source': 'LRCLIB', 'id': row['id'], 'text': text,
                'title': row['trackName'], 'artist': row['artistName']}


def fallback(root, video, meta, *, offline=False):
    mode = os.environ.get('LAMAI_MAC_HELPER')
    if mode not in ('1', 'local') or not _slot.acquire(blocking=False):
        return None
    try:
        payload = {'video': video}
        title, artist, reversible = recording(meta)
        pinned = meta.get('shazam') or {}
        pin = str(pinned.get('id') or '')
        if pin and reversible and _credit(pinned.get('title')) == _credit(artist):
            title, artist = artist, title
        if pin:
            reversible = False
        if pin and (_credit(pinned.get('title')) != _credit(title)
                    or _credit(pinned.get('artist')) != _credit(artist)):
            offline = True
        if mode == '1' and not offline and lookup.compact(title) and lookup.compact(artist) and meta.get('duration'):
            term = f'{title} {artist}'
            payload.update(term=term, country='th' if lookup.THAI.search(term) else 'us')
            if pin:
                payload['pin'] = pin
        proc = subprocess.run([root / 'mac/build/LamaiProvider'], cwd=root / 'library',
                              input=json.dumps(payload).encode(), stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, timeout=9, check=True)
        reply = json.loads(proc.stdout)
        local = reply.get('local') if isinstance(reply, dict) else None
        if isinstance(local, str) and 0 < len(local) <= 30_000:
            return {'source': 'Local', 'text': local.lstrip('\ufeff'), 'imported': True,
                    'title': meta.get('track') or meta.get('title', ''), 'artist': meta.get('artist', '')}
        if 'term' in payload and isinstance(reply, dict) and isinstance(reply.get('results'), list):
            return exact_lyrics(reply['results'], title, artist, meta['duration'], pin, reversible=reversible)
    except (*lookup.PROVIDER_ERRORS, KeyError, TypeError, AttributeError, OverflowError, subprocess.SubprocessError):
        return None  # Offline, missing or crashed helper: keep the normal fallback.
    finally:
        _slot.release()
