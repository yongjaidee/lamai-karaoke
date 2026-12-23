"""One-use invitations and browser sessions. Access only on the server event loop."""
import hashlib
import json
import os
import secrets
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import time as now

COOKIE = 'lamai_device'
GUEST = 12 * 3600
REMEMBER = 30 * 86400


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Pairing:
    def __init__(self, path: Path):
        self.path = path
        self.ticket: dict | None = None
        try:
            saved = json.loads(path.read_text('utf-8'))
            self.sessions = {k: d for k, d in saved.items() if d['expires'] > now() and d['remember']}
        except (OSError, ValueError, AttributeError, KeyError, TypeError):
            self.sessions = {}

    def issue(self):
        self.ticket = dict(id=secrets.token_hex(12), pin=f'{secrets.randbelow(1_000_000):06}',
                           qr=secrets.token_urlsafe(32), expires=int(now()) + 300, attempts=5)
        return self.ticket

    def current(self):
        if self.ticket and self.ticket['expires'] <= now():
            self.ticket = None
        return self.ticket

    def exchange(self, code: str, name: str, remember: bool, *, guest_until: float | None = None) -> str | None:
        ticket = self.current()
        if not ticket:
            return None
        if not code.isascii() or not (secrets.compare_digest(code, ticket['pin']) or
                                      secrets.compare_digest(code, ticket['qr'])):
            ticket['attempts'] -= 1
            if not ticket['attempts']:
                self.ticket = None
            return None
        self.ticket = None
        token = secrets.token_urlsafe(32)
        expires = int(now()) + (REMEMBER if remember else GUEST)
        if guest_until is not None:
            expires = min(expires, guest_until)
        row = dict(id=secrets.token_hex(12), name=name.strip()[:48] or 'Browser', remember=remember, expires=expires)
        self._replace({**self.sessions, digest(token): row})
        return token

    def lookup(self, token):
        row = self.sessions.get(digest(token)) if token else None
        return row if row and row['expires'] > now() else None

    def devices(self):
        return [d for d in self.sessions.values() if d['expires'] > now()]

    def revoke(self, device_id):
        self._replace({k: d for k, d in self.sessions.items() if d['id'] != device_id})

    def _replace(self, sessions):
        live = {k: d for k, d in sessions.items() if d['expires'] > now()}
        saved = {k: d for k, d in live.items() if d['remember']}
        if saved or self.path.exists():
            with NamedTemporaryFile(dir=self.path.parent, mode='w', encoding='utf-8', delete=False) as f:
                json.dump(saved, f)
            os.replace(f.name, self.path)
        self.sessions = live
