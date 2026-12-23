import asyncio
import json
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from server import app
from server.pairing import COOKIE, Pairing


class RemoteAccess(IsolatedAsyncioTestCase):
    def setUp(self):
        home = Path(self.enterContext(TemporaryDirectory()))
        self.pairs = Pairing(home / 'devices.json')
        self.enterContext(patch.object(app, 'pairs', self.pairs))
        self.enterContext(patch.object(app, 'remote_state', {'lan': True}))
        self.enterContext(patch.object(app, 'hub', app.Hub()))
        self.enterContext(patch.object(app, 'SETTINGS_F', home / 'settings.json'))
        self.enterContext(patch.object(app, 'device_sockets', {}))

    def scope(self, path, token='', local=False, origin=None):
        host = '127.0.0.1' if local else '192.168.1.10'
        headers = [(b'host', f'{host}:8765'.encode()), (b'content-type', b'application/json'),
                   (b'origin', (origin or f'http://{host}:8765').encode())]
        if token:
            headers.append((b'cookie', f'{COOKIE}={token}'.encode()))
        return dict(type='http', http_version='1.1', scheme='http', path=path, query_string=b'',
                    server=(host, 8765), client=('127.0.0.1' if local else '192.168.1.22', 5555),
                    headers=headers, asgi={'version': '3.0', 'spec_version': '2.4'})

    async def request(self, path, method='GET', body=None, **options):
        sent = []
        queue = asyncio.Queue()
        queue.put_nowait(dict(type='http.request', body=json.dumps(body).encode()))
        async def send(msg):
            sent.append(msg)
        await app.app(dict(self.scope(path, **options), method=method), queue.get, send)
        self.headers = dict(sent[0]['headers'])
        self.body = b''.join(m.get('body', b'') for m in sent)
        return sent[0]['status']

    async def test_camera_free_pair_and_revoke(self):
        self.assertEqual(await self.request('/api/model'), 401)
        self.assertEqual(await self.request('/api/model', local=True), 200)
        with patch.object(app, 'lan_ip', return_value='192.168.1.10'):
            self.assertEqual(await self.request('/api/remote-link', 'POST', local=True), 200)
        ticket = json.loads(self.body)
        self.assertEqual(ticket['wifi']['url'], 'http://192.168.1.10:8765/')
        self.assertNotIn(ticket['pin'], ticket['wifi']['url'])
        self.assertEqual(await self.request('/api/pair', 'POST', dict(code=ticket['pin'], name='Windows', remember=True)), 200)
        cookie = self.headers[b'set-cookie'].decode()
        self.assertIn('HttpOnly', cookie)
        self.assertFalse(cookie.startswith(('__Host-', '__Secure-')))
        self.assertIn('SameSite=strict', cookie)
        token = cookie.split(';')[0].split('=', 1)[1]
        self.assertEqual(await self.request('/api/model', token=token), 200)
        self.assertEqual(await self.request('/api/devices', token=token), 403)
        self.assertEqual(await self.request('/api/settings', 'PUT', token=token), 403)
        self.assertEqual(await self.request('/api/remote', 'PUT', token=token), 403)
        self.assertEqual(await self.request('/api/songs/abcdefghijk', 'DELETE', token=token), 403)
        self.assertEqual(await self.request('/api/devices', local=True), 200)
        device = json.loads(self.body)['devices'][0]
        self.assertEqual(device['name'], 'Windows')
        self.assertEqual(await self.request('/api/devices/' + device['id'], 'DELETE', local=True), 200)
        self.assertEqual(await self.request('/api/model', token=token), 401)

    async def test_mac_only_cancels_invitation_and_blocks_wifi(self):
        self.pairs.issue()
        self.assertEqual(await self.request('/api/remote', 'PUT', {'via': 'off'}, local=True), 200)
        self.assertEqual(await self.request('/'), 403)
        self.assertEqual(await self.request('/api/remote-link', 'POST', local=True), 200)
        self.assertNotIn('pin', json.loads(self.body))
        self.assertIsNone(self.pairs.current())
        self.assertEqual(await self.request('/api/remote', 'PUT', {'via': 'wifi'}, local=True), 200)
        self.assertEqual(await self.request('/'), 200)

    async def test_origin_and_lan_policy(self):
        self.assertEqual(await self.request('/api/devices', local=True, origin='https://example.org'), 403)
        with patch.object(app, 'remote_state', {'lan': False}):
            self.assertEqual(await self.request('/api/pair', 'POST', {}), 403)

    async def test_unpaired_page_and_cancellation(self):
        self.assertEqual(await self.request('/'), 200)
        self.assertIn(b'id="pin"', self.body)
        self.assertNotIn(b'iframe_api', self.body)
        self.assertEqual(self.headers[b'cache-control'], b'no-store')
        invite = self.pairs.issue()
        self.assertEqual(await self.request('/api/remote-link/' + invite['id'], 'DELETE', local=True), 200)
        body = {'code': invite['qr'], 'name': 'Phone'}
        self.assertEqual(await self.request('/api/pair', 'POST', body), 401)
        self.assertNotIn(b'set-cookie', self.headers)

    async def test_only_current_paired_screen_can_invite_guests(self):
        token = self.pairs.exchange(self.pairs.issue()['pin'], 'Windows', False)
        deadline = app.time.time() + 600
        self.pairs.lookup(token)['expires'] = deadline
        self.enterContext(patch.object(app, 'lan_ip', return_value='192.168.1.10'))
        scope = dict(self.scope('/ws', token=token), type='websocket', scheme='ws')
        events = asyncio.Queue()
        replies = asyncio.Queue()
        events.put_nowait({'type': 'websocket.connect'})
        task = asyncio.create_task(app.app(scope, events.get, replies.put))

        async def send(kind, **data):
            await events.put({'type': 'websocket.receive', 'text': json.dumps(dict(type=kind, **data))})

        async def receive():
            return json.loads((await asyncio.wait_for(replies.get(), 1))['text'])

        try:
            self.assertEqual((await replies.get())['type'], 'websocket.accept')
            await send('hello', role='player')
            presence = await receive()
            self.assertTrue(presence['is_main'] and presence['can_invite'])
            await send('invite')
            invitation = await receive()
            self.assertEqual(invitation['type'], 'invitation')
            self.assertEqual(invitation['data']['wifi']['url'], 'http://192.168.1.10:8765/')
            self.assertTrue(invitation['data']['wifi']['svg'].startswith('data:image/svg+xml'))
            code = self.pairs.current()['qr']
            self.assertEqual(await self.request('/api/pair', 'POST', dict(code=code, name='Phone', remember=True)), 200)
            self.assertFalse(b'max-age' in self.headers[b'set-cookie'].lower())
            self.assertFalse(self.pairs.devices()[-1]['remember'])
            self.assertEqual(self.pairs.devices()[-1]['expires'], deadline)
            self.assertEqual((await receive())['type'], 'invitation-ended')
            self.assertEqual(await self.request('/api/devices', token=token), 403)
            self.assertEqual(await self.request('/api/remote-link', 'POST', token=token), 403)
            await send('invite')
            await receive()
            other = AsyncMock(spec=app.WebSocket)
            app.hub.players.append(other)
            await app.hub.presence()
            self.assertFalse((await receive())['is_main'])
            self.assertIsNone(self.pairs.current())
            await send('invite')
            await send('claim')
            self.assertTrue((await receive())['is_main'])
            self.assertIsNone(self.pairs.current())
            await send('invite')
            await receive()
            self.assertIsNotNone(self.pairs.current())
        finally:
            await events.put({'type': 'websocket.disconnect', 'code': 1000})
            await asyncio.wait_for(task, 1)
        self.assertIsNone(self.pairs.current())

    async def test_idle_socket_expires(self):
        token = self.pairs.exchange(self.pairs.issue()['qr'], 'Phone', False)
        self.pairs.lookup(token)['expires'] = app.time.time() + 0.1
        events = asyncio.Queue()
        events.put_nowait({'type': 'websocket.connect'})
        sent = []

        async def send(msg):
            sent.append(msg)

        scope = dict(self.scope('/ws', token=token), type='websocket', scheme='ws')
        await asyncio.wait_for(app.app(scope, events.get, send), 2)
        self.assertEqual(sent[0]['type'], 'websocket.accept')
        self.assertEqual(sent[-1]['code'], 4401)
        self.assertFalse(app.device_sockets)

    async def test_ws_requires_access(self):
        sent = []
        async def send(msg):
            sent.append(msg)
        async def receive():
            return {'type': 'websocket.connect'} if not sent else {'type': 'websocket.disconnect', 'code': 1000}
        for options in [{}, dict(local=True, origin='https://example.org')]:
            sent.clear()
            await app.app(dict(self.scope('/ws', **options), type='websocket', scheme='ws'), receive, send)
            self.assertEqual(sent[0]['type'], 'websocket.close')
