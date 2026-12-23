import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from server import pairing


class TestPairing(TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'devices.json'
        self.clock = self.enterContext(patch.object(pairing, 'now', return_value=1000))
        self.store = pairing.Pairing(self.path)

    def test_pin_and_qr_share_one_use(self):
        for key, other in [('pin', 'qr'), ('qr', 'pin')]:
            ticket = self.store.issue()
            self.assertRegex(ticket['pin'], r'^[0-9]{6}$')
            token = self.store.exchange(ticket[key], 'Browser', False)
            self.assertEqual(self.store.lookup(token)['name'], 'Browser')
            self.assertIsNone(self.store.exchange(ticket[other], 'Other', False))
            self.assertIsNone(self.store.exchange(ticket[key], 'Other', False))

    def test_remember_and_revoke(self):
        session = self.store.exchange(self.store.issue()['qr'], 'Guest', False)
        token = self.store.exchange(self.store.issue()['pin'], 'Windows', True)
        self.assertNotIn(token, self.path.read_text())
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        fresh = pairing.Pairing(self.path)
        self.assertIsNone(fresh.lookup(session))
        self.assertEqual(fresh.lookup(token)['name'], 'Windows')
        self.assertNotIn(token, str(fresh.devices()))
        fresh.revoke(fresh.lookup(token)['id'])
        self.assertIsNone(fresh.lookup(token))
        self.assertIsNone(pairing.Pairing(self.path).lookup(token))

    def test_expiry_and_budget(self):
        ticket = self.store.issue()
        for _ in range(5):
            self.assertIsNone(self.store.exchange('invalid', 'Test', False))
        self.assertIsNone(self.store.exchange(ticket['pin'], 'Test', False))
        old = self.store.issue()
        new = self.store.issue()
        self.assertIsNone(self.store.exchange(old['qr'], 'Test', False))
        self.clock.return_value += 300
        self.assertIsNone(self.store.exchange(new['qr'], 'Test', False))
        guest = self.store.exchange(self.store.issue()['pin'], 'Guest', False)
        saved = self.store.exchange(self.store.issue()['pin'], 'Saved', True)
        self.clock.return_value += 12 * 3600
        self.assertIsNone(self.store.lookup(guest))
        self.assertIsNotNone(self.store.lookup(saved))
        self.clock.return_value += 30 * 86400
        self.assertIsNone(self.store.lookup(saved))
        self.assertEqual(self.store.devices(), [])
