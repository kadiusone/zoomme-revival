import base64
import http.client
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

GATEWAY = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(GATEWAY))
HOST = 'settings.example.test'
BODY = {'enabled': True, 'sleep': 1380, 'wake': 420, 'fit': False, 'slides': 42, 'panel': 30}
HEADERS = {'Host': HOST, 'Origin': 'https://' + HOST, 'Content-Type': 'application/json',
           'X-Zoomme-Settings': '1', 'Sec-Fetch-Site': 'same-origin'}


class UnixClient(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__('localhost', timeout=4)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(self.timeout)
        self.sock.connect(str(self.path))


class PanelTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.keys = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.keys.cleanup)
        cls.key = Path(cls.keys.name) / 'key.pem'
        cls.pub = Path(cls.keys.name) / 'public.pem'
        cls.other = Path(cls.keys.name) / 'other.pem'
        for path in (cls.key, cls.other):
            subprocess.run(['openssl', 'genpkey', '-algorithm', 'RSA', '-pkeyopt', 'rsa_keygen_bits:2048',
                            '-out', path], check=True, stderr=subprocess.DEVNULL)
        subprocess.run(['openssl', 'pkey', '-in', cls.key, '-pubout', '-out', cls.pub], check=True)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='zm02-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / 'management'
        self.root.mkdir()
        self.state = self.root / 'settings.json'
        self.sock = Path(tmp.name) / 'panel.sock'
        self.live_key = Path(tmp.name) / 'key.pem'
        self.live_key.write_bytes(self.key.read_bytes())
        self.args = [sys.executable, str(GATEWAY / 'settings_panel.py'), '--management', str(self.root),
                     '--key', str(self.live_key), '--public-key', str(self.pub)]
        self.assertTrue(Path(self.args[1]).exists(), 'Dedicated settings backend is not implemented')
        process = subprocess.Popen(self.args + ['serve', '--socket', str(self.sock), '--authority', HOST])
        self.addCleanup(self.stop, process)
        for _ in range(100):
            if self.sock.exists() or process.poll() is not None:
                break
            time.sleep(.02)
        self.assertTrue(self.sock.is_socket())

    @staticmethod
    def stop(process):
        if process.poll() is None:
            process.terminate()
            process.wait(5)

    def request(self, method='GET', path='/api/settings', headers=HEADERS, body=None):
        conn = UnixClient(self.sock)
        try:
            conn.request(method, path, body, headers)
            response = conn.getresponse()
            data = response.read()
            self.assertIsNone(response.getheader('Access-Control-Allow-Origin'))
            return response.status, json.loads(data) if data and response.getheader('Content-Type') == 'application/json' else data
        finally:
            conn.close()

    def save(self, previous, settings=BODY):
        return self.request('POST', body=json.dumps({'previous_revision': previous, 'settings': settings}))

    def test_signed_save_and_read_without_writes(self):
        self.assertEqual(self.request()[1]['revision'], '0')
        self.assertFalse(self.state.exists())
        status, current = self.save('0')
        self.assertEqual(status, 200)
        self.assertEqual(current['settings'], BODY)
        envelope = json.loads(self.state.read_bytes())
        payload = base64.b64decode(envelope['payload'])
        manifest = json.loads(payload)
        self.assertEqual(manifest, {**BODY, 'purpose': 'zoomme-settings-v1',
                                    'previous_revision': 0, 'revision': int(current['revision'])})
        signature = self.root / 'test.sig'
        signature.write_bytes(base64.b64decode(envelope['signature']))
        verify = ['openssl', 'dgst', '-sha256', '-verify', str(self.pub), '-signature', str(signature)]
        self.assertEqual(subprocess.run(verify, input=payload, capture_output=True).returncode, 0)
        self.assertNotEqual(subprocess.run(verify, input=payload + b' ', capture_output=True).returncode, 0)
        before = self.state.stat().st_ino
        self.assertEqual(self.request(), (200, current))
        self.assertEqual(self.state.stat().st_ino, before)

    def test_rejected_requests_leave_signed_state_unchanged(self):
        _, current = self.save('0')
        before = self.state.read_bytes()
        body = json.dumps({'previous_revision': current['revision'], 'settings': BODY})
        for method in ('PUT', 'DELETE', 'OPTIONS', 'PATCH', 'HEAD'):
            with self.subTest(method=method):
                self.assertEqual(self.request(method, body=body)[0], 405)
        for field, value, code in [('Host', 'other.test', 403), ('Origin', 'http://' + HOST, 403),
                                   ('Origin', 'https://other.test', 403), ('Origin', None, 403),
                                   ('X-Zoomme-Settings', None, 403), ('Sec-Fetch-Site', 'same-site', 403),
                                   ('Content-Type', 'text/plain', 415)]:
            with self.subTest(field=field, value=value):
                headers = {**HEADERS, 'X-Forwarded-Host': HOST, 'X-Forwarded-Proto': 'https',
                           'Forwarded': 'proto=https;host=' + HOST}
                if value is None:
                    del headers[field]
                else:
                    headers[field] = value
                self.assertEqual(self.request('POST', headers=headers, body=body)[0], code)
        for changes in ({'enabled': 1}, {'slides': 4}, {'slides': 121}, {'slides': 20.0},
                        {'panel': 9}, {'panel': 301}, {'sleep': -1}, {'wake': 1440},
                        {'wake': BODY['sleep']}, {'random': True}):
            self.assertEqual(self.save(current['revision'], {**BODY, **changes})[0], 422, changes)
        self.assertEqual(self.request('POST', body=body.replace('"enabled": true', '"enabled": true, "enabled": false'))[0], 400)
        self.assertEqual(self.request('GET', body=body)[0], 200)
        self.assertEqual(self.request('POST', '/v1/manage/release', body=body)[0], 404)
        self.assertEqual(self.state.read_bytes(), before)

    def test_signing_failure_and_corrupt_state_fail_closed(self):
        _, current = self.save('0')
        before = self.state.read_bytes()
        self.live_key.unlink()
        self.assertEqual(self.save(current['revision'])[0], 503)
        self.live_key.write_bytes(self.other.read_bytes())
        self.assertEqual(self.save(current['revision'])[0], 503)
        self.assertEqual(self.state.read_bytes(), before)
        self.state.write_bytes(b'{}')
        self.assertEqual(self.request()[0], 503)
        self.assertEqual(self.save(current['revision'])[0], 503)
        self.assertEqual(self.state.read_bytes(), b'{}')

    def test_failed_replace_preserves_previous_envelope(self):
        from settings_store import SettingsStore
        _, current = self.save('0')
        before = self.state.read_bytes()
        store = SettingsStore(self.root, self.live_key, self.pub)
        with patch('settings_store.os.replace', side_effect=OSError('synthetic write failure')):
            with self.assertRaises(OSError):
                store.publish({'previous_revision': current['revision'], 'settings': {**BODY, 'slides': 66}})
        self.assertEqual(self.state.read_bytes(), before)
        self.assertEqual({p.name for p in self.root.iterdir()}, {'settings.json', '.publish.lock'})

    def test_existing_frame_http_serves_signed_envelope_without_admin_routes(self):
        from server import ImmichGateway, handler
        self.assertEqual(self.save('0')[0], 200)
        gateway = ImmichGateway({'immich_url': 'http://example.test', 'immich_api_key': 'synthetic',
                                 'album': 'Synthetic', 'frame_token': 'x' * 32})
        with ThreadingHTTPServer(('127.0.0.1', 0), handler(gateway, self.root)) as legacy:
            thread = threading.Thread(target=legacy.serve_forever)
            thread.start()
            try:
                for method, route, token, expected in (
                    ('GET', '/v1/manage/settings', '', 401),
                    ('GET', '/v1/manage/settings', 'Bearer ' + 'x' * 32, 200),
                    ('GET', '/', 'Bearer ' + 'x' * 32, 404),
                    ('GET', '/api/settings', 'Bearer ' + 'x' * 32, 404),
                    ('POST', '/api/settings', 'Bearer ' + 'x' * 32, 501),
                ):
                    client = http.client.HTTPConnection('127.0.0.1', legacy.server_port, timeout=4)
                    try:
                        client.request(method, route, headers={**HEADERS, 'Authorization': token})
                        response = client.getresponse()
                        self.assertEqual(response.status, expected)
                        if expected == 200:
                            self.assertEqual(response.read(), self.state.read_bytes())
                    finally:
                        client.close()
            finally:
                legacy.shutdown()
                thread.join()

    def test_cli_and_panel_race_on_one_revision(self):
        from importlib.util import module_from_spec, spec_from_file_location
        spec = spec_from_file_location('manage_frame', GATEWAY.parent / 'tools/manage-frame.py')
        cli = module_from_spec(spec)
        spec.loader.exec_module(cli)
        self.assertEqual(self.save('0')[0], 200)
        current = self.request()[1]
        results = []
        def local_gateway(args, operation, data=None):
            if operation == 'status':
                payload = json.loads(base64.b64decode(json.loads(self.state.read_bytes())['payload']))
                return json.dumps({'settings': payload}).encode()
            race.wait(5)
            return subprocess.run(self.args + ['publish'], input=data, capture_output=True, check=True).stdout

        race = threading.Barrier(2)
        def panel():
            race.wait(5)
            results.append(self.save(current['revision'], {**BODY, 'slides': 60})[0])
        competitor = threading.Thread(target=panel)
        competitor.start()
        argv = ['manage-frame.py', '--host', 'test', '--ctid', '123', '--gateway-signer', 'settings', '--panel', '50']
        with patch.object(cli, 'gateway', local_gateway), patch.object(sys, 'argv', argv):
            try:
                cli.main()
                results.append(200)
            except subprocess.CalledProcessError as error:
                self.assertEqual(error.returncode, 3)
                results.append(409)
        competitor.join(8)
        self.assertEqual(sorted(results), [200, 409])
        latest = self.request()[1]
        self.assertIn(latest['settings'], ({**BODY, 'panel': 50}, {**BODY, 'slides': 60}))
        self.assertEqual(self.save(current['revision']), (409, {'error': 'conflict', 'current': latest}))
