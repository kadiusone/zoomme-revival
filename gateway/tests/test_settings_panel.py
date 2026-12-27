import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, redirect_stdout
import fcntl
import http.client
from http.server import ThreadingHTTPServer
from io import StringIO
import json
import os
from pathlib import Path
from queue import Queue
import socket
import stat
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


def exchange(conn, method, path, headers, body=None):
    # Send the complete small request together: the server can reject and close
    # immediately after parsing headers, before a second send() would start.
    data = b'' if body is None else body.encode()
    if body is not None:
        headers = {**headers, 'Content-Length': str(len(data))}
    request = f'{method} {path} HTTP/1.1\r\n' + ''.join(f'{k}: {v}\r\n' for k, v in headers.items())
    try:
        conn.connect()
        conn.sock.sendall(request.encode('ascii') + b'\r\n' + data)
        with http.client.HTTPResponse(conn.sock, method=method) as response:
            response.begin()
            return response.status, response.read(), response.headers
    finally:
        conn.close()


@contextmanager
def serve(handler):
    with ThreadingHTTPServer(('127.0.0.1', 0), handler) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            yield lambda: http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=6)
        finally:
            server.shutdown()
            thread.join()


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
        (self.root / '.publish.lock').touch(mode=0o640)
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

    def request(self, method='GET', path='/api/settings', headers=HEADERS, body=None, client=None):
        status, data, response_headers = exchange(client or UnixClient(self.sock), method, path, headers, body)
        self.assertIsNone(response_headers.get('Access-Control-Allow-Origin'))
        return status, json.loads(data) if data and response_headers.get('Content-Type') == 'application/json' else data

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

    def test_directory_sync_failure_restores_exact_previous_state(self):
        from settings_store import DurabilityUnknown, SettingsStore
        store = SettingsStore(self.root, self.live_key, self.pub)
        sync = os.fsync
        for existing in (False, True):
            with self.subTest(existing=existing):
                self.state.unlink(missing_ok=True)
                previous = '0'
                before = None
                if existing:
                    status, current = self.save('0')
                    self.assertEqual(status, 200)
                    previous = current['revision']
                    # Preserve even valid noncanonical envelope whitespace verbatim.
                    before = b' ' + self.state.read_bytes()
                    self.state.write_bytes(before)
                directory_syncs = []

                def fail_first_directory_sync(fd):
                    if stat.S_ISDIR(os.fstat(fd).st_mode):
                        directory_syncs.append(self.state.read_bytes() if self.state.exists() else None)
                        if len(directory_syncs) == 1:
                            raise OSError('synthetic publication directory sync failure')
                    return sync(fd)

                with patch('settings_store.os.fsync', side_effect=fail_first_directory_sync):
                    try:
                        store.publish({'previous_revision': previous, 'settings': {**BODY, 'slides': 66}})
                    except (OSError, DurabilityUnknown) as exc:
                        outcome = exc
                    else:
                        self.fail('publication did not report the injected failure')
                self.assertNotEqual(directory_syncs[0], before)
                self.assertEqual(self.state.read_bytes() if self.state.exists() else None, before)
                self.assertEqual(directory_syncs[1:], [before])
                self.assertNotIsInstance(outcome, DurabilityUnknown)
                self.assertEqual(store.read()['revision'], previous)
                self.assertEqual({p.name for p in self.root.iterdir()},
                                 {'.publish.lock', 'settings.json'} if existing else {'.publish.lock'})

    def test_http_distinguishes_confirmed_and_uncertain_rollback(self):
        from settings_panel import handler
        from settings_store import SettingsStore
        store = SettingsStore(self.root, self.live_key, self.pub)
        sync, replace = os.fsync, os.replace
        with serve(handler(store, HOST)) as client:
            for failure in ('publish sync', 'rollback replace', 'rollback sync'):
                with self.subTest(failure=failure):
                    self.state.unlink(missing_ok=True)
                    self.assertEqual(self.save('0')[0], 200)
                    current, before = store.read(), self.state.read_bytes()
                    sync_attempts, replacements = [], []

                    def fail_sync(fd):
                        if stat.S_ISDIR(os.fstat(fd).st_mode):
                            sync_attempts.append(True)
                            if len(sync_attempts) == 1 or failure == 'rollback sync':
                                raise OSError('synthetic directory sync failure')
                        return sync(fd)

                    def fail_replace(source, dest):
                        replacements.append(True)
                        if len(replacements) == 2 and failure == 'rollback replace':
                            raise OSError('synthetic rollback replace failure')
                        return replace(source, dest)

                    with patch('settings_store.os.fsync', side_effect=fail_sync), \
                            patch('settings_store.os.replace', side_effect=fail_replace), \
                            self.assertLogs(level='WARNING') as logs:
                        result = self.request('POST', body=json.dumps({'previous_revision': current['revision'],
                                              'settings': {**BODY, 'slides': 66}}), client=client())
                    self.assertEqual(result, (503, {'error': 'not_published'}) if failure == 'publish sync'
                                     else (500, {'error': 'publication_unknown'}))
                    phase = {'publish sync': 'restored and synced', 'rollback replace': 'rollback operation failed',
                             'rollback sync': 'rollback directory sync failed'}[failure]
                    self.assertIn(phase, '\n'.join(logs.output))
                    self.assertEqual(self.state.read_bytes() == before, failure != 'rollback replace')
                    read_status, snapshot = self.request(client=client())
                    self.assertEqual(read_status, 200)
                    self.assertEqual(snapshot['revision'] == current['revision'], failure != 'rollback replace')
                    self.assertEqual({p.name for p in self.root.iterdir()}, {'.publish.lock', 'settings.json'})

    def test_settings_gets_wait_during_rollback(self):
        from server import ImmichGateway, handler as legacy_handler
        from settings_panel import handler as panel_handler
        from settings_store import SettingsStore
        from threading import Event
        store = SettingsStore(self.root, self.live_key, self.pub)
        gateway = ImmichGateway({'immich_url': 'http://example.test', 'immich_api_key': 'synthetic',
                                 'album': 'Synthetic', 'frame_token': 'x' * 32})
        legacy_headers = {'Host': HOST, 'Authorization': 'Bearer ' + 'x' * 32}
        self.assertEqual(self.save('0')[0], 200)
        current, before = store.read(), self.state.read_bytes()
        paused, resume, readers = Event(), Event(), Queue()
        sync, flock = os.fsync, fcntl.flock

        def pause_then_fail(fd):
            if stat.S_ISDIR(os.fstat(fd).st_mode) and not paused.is_set():
                paused.set()
                if not resume.wait(6):
                    raise TimeoutError('test did not release the writer')
                raise OSError('synthetic publication directory sync failure')
            return sync(fd)

        def probe_lock(file, operation):
            if operation == fcntl.LOCK_SH:
                try:
                    flock(file, operation | fcntl.LOCK_NB)
                except BlockingIOError:
                    readers.put('blocked')
                else:
                    readers.put('not blocked')
                    return
            flock(file, operation)

        publish_body = json.dumps({'previous_revision': current['revision'], 'settings': {**BODY, 'slides': 66}})
        with serve(panel_handler(store, HOST)) as panel, \
                serve(legacy_handler(gateway, self.root, settings_signer=True)) as legacy, \
                ThreadPoolExecutor(max_workers=3) as pool, \
                patch('settings_store.os.fsync', side_effect=pause_then_fail), \
                patch('settings_store.fcntl.flock', side_effect=probe_lock):
            post = pool.submit(self.request, 'POST', body=publish_body, client=panel())
            try:
                self.assertTrue(paused.wait(4))
                self.assertNotEqual(self.state.read_bytes(), before)
                panel_get = pool.submit(self.request, client=panel())
                frame_get = pool.submit(exchange, legacy(), 'GET', '/v1/manage/settings', legacy_headers)
                self.assertEqual([readers.get(timeout=4) for _ in range(2)], ['blocked', 'blocked'])
                self.assertFalse(panel_get.done() or frame_get.done())
                self.assertEqual(exchange(legacy(), 'GET', '/v1/manage/settings', {'Host': HOST})[0], 401)
                self.assertEqual(exchange(legacy(), 'GET', '/v1/manage/release', legacy_headers)[0], 404)
            finally:
                resume.set()
            self.assertEqual(post.result(timeout=4), (503, {'error': 'not_published'}))
            self.assertEqual(panel_get.result(timeout=4), (200, current))
            self.assertEqual(frame_get.result(timeout=4)[:2], (200, before))

        (self.root / '.publish.lock').unlink()
        self.assertEqual(self.request()[0], 503)
        self.assertEqual(self.save(current['revision'])[0], 503)
        with serve(legacy_handler(gateway, self.root, settings_signer=True)) as legacy:
            self.assertEqual(exchange(legacy(), 'GET', '/v1/manage/settings', legacy_headers)[0], 502)
        self.assertEqual(self.state.read_bytes(), before)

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

    def test_cli_status_prints_the_current_settings_revision(self):
        from importlib.util import module_from_spec, spec_from_file_location
        spec = spec_from_file_location('manage_frame', GATEWAY.parent / 'tools/manage-frame.py')
        cli = module_from_spec(spec)
        spec.loader.exec_module(cli)
        status, published = self.save('0')
        self.assertEqual(status, 200)
        remote = cli.REMOTE.replace("Path('/etc/zoomme-gateway/management')", f'Path({str(self.root)!r})')

        def local_gateway(args, operation, data=None):
            self.assertEqual(operation, 'status')
            return subprocess.check_output([sys.executable, '-c', remote, 'status'])

        output = StringIO()
        argv = ['manage-frame.py', '--host', 'test', '--ctid', '123', '--gateway-signer', 'status']
        with patch.object(cli, 'gateway', local_gateway), patch.object(sys, 'argv', argv), redirect_stdout(output):
            cli.main()
        self.assertIn(f"Rewizja ustawień: {published['revision']}", output.getvalue().splitlines())

    def test_cli_and_panel_race_on_one_revision(self):
        from importlib.util import module_from_spec, spec_from_file_location
        spec = spec_from_file_location('manage_frame', GATEWAY.parent / 'tools/manage-frame.py')
        cli = module_from_spec(spec)
        spec.loader.exec_module(cli)
        self.assertEqual(self.save('0')[0], 200)
        current = self.request()[1]
        results = []
        remote = cli.REMOTE.replace("Path('/etc/zoomme-gateway/management')", f'Path({str(self.root)!r})')

        def local_gateway(args, operation, data=None):
            if operation == 'status':
                return subprocess.check_output([sys.executable, '-c', remote, 'status'])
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
