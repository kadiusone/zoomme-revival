"""Loopback-wire contract used by the unchanged Android API17 client."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from PIL import Image
from test_gateway import ALBUM, PHOTO, OUTSIDE
from test_uploads import item, picture
from server import ImmichGateway, handler
from uploads import UploadCatalog, UploadReader

TOKEN = 'synthetic-frame-token-aa00bb11'
SECOND = '00000000-0000-0000-0000-000000000033'


@contextmanager
def running(implementation):
    with ThreadingHTTPServer(('127.0.0.1', 0), implementation) as server:
        t = threading.Thread(target=server.serve_forever)
        t.start()
        try:
            yield f'http://127.0.0.1:{server.server_port}'
        finally:
            server.shutdown()
            t.join()


def fetch(base, path, *, method='GET', authorized=True):
    headers = {'Authorization': 'Bearer ' + TOKEN} if authorized else {}
    req = Request(base + path, method=method, headers=headers)
    try:
        resp = urlopen(req, timeout=4)
    except HTTPError as exc:
        resp = exc
    with resp:
        return resp.status, resp.read(), resp.headers.get_content_type()


class MixedManifest(unittest.TestCase):
    def test_wire_contract_and_partial_upstream_failure(self):
        thumbnail = picture('JPEG')
        state = {'mode': 'full', 'resolved': ALBUM}

        class ImmichFixture(BaseHTTPRequestHandler):
            def do_GET(self):
                path = urlsplit(self.path).path
                code = 200
                mime = 'application/json'
                data = None
                if self.headers.get('x-api-key') != 'synthetic-key':
                    code = 401
                elif state['mode'] == 'down':
                    code = 503
                elif path == '/api/albums':
                    data = [{'albumName': 'Mixed', 'id': state['resolved']}]
                elif path == '/api/albums/' + state['resolved']:
                    mode = state['mode']
                    if mode == 'empty':
                        data = {'assetCount': 0, 'assets': []}
                    elif mode in ('partial', 'timeline_full'):
                        data = {'assetCount': 2}
                    elif mode == 'album_down':
                        code = 503
                    else:
                        data = {'assetCount': 2, 'assets': [{'id': SECOND, 'type': 'IMAGE'}, {'id': PHOTO, 'type': 'IMAGE'}]}
                elif path == '/api/timeline/buckets':
                    data = [{'timeBucket': '2026-11-01', 'count': 1}, {'timeBucket': '2026-10-01', 'count': 1}]
                elif path == '/api/timeline/bucket':
                    earlier = '2026-10-01' in self.path
                    if earlier and state['mode'] == 'partial':
                        code = 503
                    else:
                        photo = OUTSIDE if state['mode'] == 'partial' else PHOTO if earlier else SECOND
                        data = {'id': [photo], 'isImage': [True], 'visibility': ['archive' if earlier else 'timeline'],
                                'isTrashed': [False]}
                elif path in (f'/api/assets/{PHOTO}/thumbnail', f'/api/assets/{SECOND}/thumbnail'):
                    mime, data = 'image/jpeg', thumbnail
                else:
                    code = 404
                raw = data if isinstance(data, bytes) else json.dumps(data).encode()
                self.send_response(code)
                self.send_header('Content-Type', mime)
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *_):
                pass

        with tempfile.TemporaryDirectory() as name, running(ImmichFixture) as upstream:
            root = Path(name)
            (root / 'uploads').mkdir()
            catalog = UploadCatalog(root / 'uploads')
            red, blue = picture(color='red'), picture(color='blue')
            ids = [r['id'] for r in catalog.upload([item(red), item(blue)], io.BytesIO(red + blue))]
            snapshot = root / 'album.json'
            cfg = {'immich_url': upstream, 'album': 'Mixed', 'immich_api_key': 'synthetic-key', 'frame_token': TOKEN}
            view = UploadReader(root / 'uploads')
            gateway = ImmichGateway(cfg, snapshot=snapshot, uploads=view)
            with running(handler(gateway)) as frame:
                def legacy(mode, expected):
                    classpath = os.environ.get('ZM03_JAVA_CLASSPATH')
                    if classpath:
                        subprocess.run([os.environ.get('ZM03_JAVA', 'java'), '-cp', classpath,
                                        'io.kadius.zoomme.launcher.LegacyCacheCheck', frame, TOKEN,
                                        str(root / 'legacy-cache'), mode, *expected], check=True, timeout=15)

                def manifest():
                    result, raw, mime = fetch(frame, '/v1/photos')
                    self.assertLessEqual(len(raw), 2097152)
                    self.assertEqual(mime, 'application/json')
                    return result, json.loads(raw)

                self.assertEqual(fetch(frame, '/v1/photos', authorized=False)[0], 401)
                self.assertEqual(fetch(frame, '/api/uploads')[0], 404)
                for verb in ('POST', 'DELETE'):
                    self.assertNotEqual(fetch(frame, '/api/uploads', method=verb)[0] // 100, 2)
                self.assertEqual(manifest(), (200, {'ids': [SECOND, PHOTO] + ids}))
                self.assertEqual(fetch(frame, f'/v1/photo/{PHOTO}'), (200, thumbnail, 'image/jpeg'))
                self.assertEqual(fetch(frame, f'/v1/photo/{OUTSIDE}')[0], 404)
                status, raw, mime = fetch(frame, f'/v1/photo/{ids[0]}')
                self.assertEqual((status, mime), (200, 'image/jpeg'))
                self.assertLessEqual(len(raw), 2_000_000)
                with Image.open(io.BytesIO(raw)) as im:
                    im.load()
                    self.assertEqual((im.mode, im.format, im.size), ('RGB', 'JPEG', (160, 90)))
                legacy('refresh', [SECOND, PHOTO] + ids)
                legacy('offline', [SECOND, PHOTO] + ids)

                state['mode'] = 'timeline_full'
                gateway.expires = 0
                self.assertEqual(manifest(), (200, {'ids': [SECOND, PHOTO] + ids}))

                state['mode'] = 'partial'
                gateway.expires = 0
                self.assertTrue(catalog.delete(ids[0]))
                self.assertFalse(catalog.delete(PHOTO))
                self.assertEqual(manifest(), (200, {'ids': [SECOND, PHOTO, ids[1]]}))
                self.assertEqual(fetch(frame, f'/v1/photo/{ids[0]}')[0], 404)
                legacy('refresh', [SECOND, PHOTO, ids[1]])
                state['mode'] = 'down'
                gateway.expires = 0
                self.assertEqual(fetch(frame, f'/v1/photo/{ids[1]}')[0], 200)
                self.assertEqual(manifest(), (200, {'ids': [SECOND, PHOTO, ids[1]]}))
                state.update(mode='album_down', resolved=SECOND)
                gateway.expires = 0
                self.assertEqual(manifest(), (502, {'error': 'upstream_unavailable'}))
                legacy('outage', [SECOND, PHOTO, ids[1]])
                state['mode'] = 'empty'
                self.assertEqual(manifest(), (200, {'ids': [ids[1]]}))
                self.assertTrue(catalog.delete(ids[1]))
                self.assertEqual(manifest(), (200, {'ids': []}))
                legacy('refresh', [])

            state['mode'] = 'down'
            for mismatched in ({'album': OUTSIDE}, {'immich_api_key': 'different'}, {'immich_url': upstream + '/other'}):
                failed = ImmichGateway({**cfg, **mismatched}, snapshot=snapshot, uploads=view)
                with running(handler(failed)) as frame:
                    self.assertEqual(fetch(frame, '/v1/photos')[:2], (502, b'{"error":"upstream_unavailable"}'))
            restarted = ImmichGateway(cfg, snapshot=snapshot, uploads=view)
            with running(handler(restarted)) as frame:
                self.assertEqual(fetch(frame, '/v1/photos')[:2], (200, b'{"ids":[]}'))
