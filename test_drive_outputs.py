import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import drive_outputs as drive

class DeliveryTests(unittest.TestCase):
    def test_pacific_filename(self):
        self.assertEqual(drive.filename(dict(strategy='Scanner', started_utc='2027-01-03T01:02:03+00:00')),
                         'Scanner, 02-Jan-2027 17-02-03 PST.csv')

    def test_retry_and_sent_are_durable(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(drive, 'configured', return_value=True):
            root = Path(tmp); folder = root / 'run'; folder.mkdir()
            (folder / 'meta.json').write_text(json.dumps(dict(strategy='Scanner', reason='scheduled', status='ok', started_utc='2027-01-03T01:02:03+00:00')))
            path = folder / 'drive_delivery.json'; drive.save(path, {'status': 'pending'})
            with patch.object(drive, 'deliver', side_effect=OSError('secret')), patch.object(drive, 'time') as clock:
                clock.time.return_value = 100
                logs=[]; drive.process(root, logs.append)
                self.assertNotIn('secret', str(logs))
                self.assertEqual(json.loads(path.read_text())['retry_at'], 400)
            with patch.object(drive, 'deliver') as send, patch.object(drive, 'time') as clock:
                clock.time.return_value = 399; drive.process(root, print); send.assert_not_called()
                clock.time.return_value = 400; drive.process(root, print); drive.process(root, print)
                send.assert_called_once()
                self.assertEqual(json.loads(path.read_text())['status'], 'sent')

    def test_existing_file_not_uploaded_twice(self):
        with patch.dict('os.environ', {k:'example' for k in drive.KEYS}), patch.object(drive, 'request') as api:
            api.side_effect = [{'access_token':'token'}, {'id':'saved-id'}]
            drive.deliver(Path('/unused'), {}, {'file_id':'saved-id'})
            self.assertEqual(api.call_count, 2)

    def test_upload_uses_persisted_id_folder_and_original_csv(self):
        from urllib.error import HTTPError
        with tempfile.TemporaryDirectory() as tmp, patch.dict('os.environ', {k:'example' for k in drive.KEYS}), patch.object(drive, 'request') as api:
            folder = Path(tmp)
            (folder / 'signals.csv').write_bytes(b'Ticker,Signal\nAAPL,Buy\n')
            api.side_effect = [{'access_token':'token'}, {'ids':['new-id']}, HTTPError('url',404,'missing',{},None), {'id':'new-id'}]
            meta = dict(strategy='Scanner', started_utc='2027-01-03T01:02:03+00:00')
            drive.deliver(folder, meta, {})
            self.assertEqual(json.loads((folder / 'drive_delivery.json').read_text())['file_id'], 'new-id')
            body = api.call_args.args[2]
            self.assertIn(b'AAPL,Buy', body)
            self.assertIn(b'02-Jan-2027 17-02-03 PST.csv', body)
            self.assertIn(b'"parents": ["example"]', body)

    def test_unconfigured_does_not_send(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict('os.environ', {}, clear=True), patch.object(drive, 'deliver') as send:
            drive.process(Path(tmp), print)
            send.assert_not_called()
