#!/usr/bin/env python3
"""Read-only, album-scoped Immich gateway for the legacy photo frame."""
import argparse
from contextlib import nullcontext
import hashlib
import hmac
from http.client import HTTPException
import json
import logging
import os
import re
import sqlite3
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from settings_store import publication_lock
from uploads import UploadReader, sync_path

UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
PHOTO_VISIBILITY = ('timeline', 'archive')
MAX_IMAGE = 8 * 1024 * 1024
MAX_JSON = 12 * 1024 * 1024
MAX_MANIFEST = 2 * 1024 * 1024  # GatewayClient limit on API17
MAX_IDS = (MAX_MANIFEST - len(b'{"ids":[]}')) // 39
UPSTREAM_FAILURES = (OSError, HTTPException, ValueError, TypeError, KeyError, AttributeError, RecursionError)
MANAGEMENT_FILES = {
    '/v1/manage/settings': 'settings.json',
    '/v1/manage/release': 'release.json',
}
APK_ROUTE = re.compile(r'/v1/manage/apk/([0-9a-f]{64}\.apk)')


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class AlbumChanged(ValueError):
    pass


class ImmichGateway:
    def __init__(self, cfg, opener=None, home=None, *, snapshot=None, uploads=None):
        address = cfg['immich_url'].rstrip('/')
        parsed = urlsplit(address)
        if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError('Invalid Immich URL')
        self.api = address if address.endswith('/api') else address + '/api'
        self.api_key = cfg['immich_api_key']
        self.token = cfg['frame_token']
        self.album = cfg['album']
        if not self.api_key or not self.album or len(self.token) < 24:
            raise ValueError('API key, album and a frame token of at least 24 characters are required')
        self.opener = opener or build_opener(NoRedirect())
        self.lock = threading.Lock()
        self.expires = 0
        self.ids = None
        self.snapshot = snapshot
        self.source = hashlib.sha256(json.dumps([self.api, self.album, self.api_key]).encode()).hexdigest()
        self.album_id = self.album if UUID.fullmatch(self.album) else None
        self.uploads = uploads
        self.home = home
        self.load_snapshot()

    def authorized(self, value):
        return hmac.compare_digest(value or '', 'Bearer ' + self.token)

    def request(self, path, limit, accept):
        req = Request(self.api + path, headers={'x-api-key': self.api_key, 'Accept': accept})
        with self.opener.open(req, timeout=12) as res:
            data = res.read(limit + 1)
            if len(data) > limit:
                raise ValueError('Upstream response too large')
            length = res.headers.get('Content-Length')
            if length is not None and (not length.isdecimal() or int(length) != len(data)):
                raise ValueError('Incomplete upstream response')
            return data, res.headers.get_content_type()

    def json(self, path):
        return json.loads(self.request(path, MAX_JSON, 'application/json')[0])

    def load_snapshot(self):
        if self.snapshot is None:
            return
        try:
            with self.snapshot.open('rb') as file:
                saved = json.loads(file.read(MAX_MANIFEST + 512))
            if saved['source'] == self.source and UUID.fullmatch(saved['album_id']):
                ids = saved['ids']
                if ids is None or (isinstance(ids, list) and len(ids) <= MAX_IDS and all(UUID.fullmatch(i) for i in ids)):
                    self.album_id, self.ids = saved['album_id'], ids
        except FileNotFoundError:
            pass
        except UPSTREAM_FAILURES:
            logging.warning('Cannot read the Immich snapshot')

    def remember(self, album_id, ids):
        if self.snapshot is not None:
            with tempfile.NamedTemporaryFile(dir=self.snapshot.parent, prefix='.immich-', delete=False) as file:
                temp = Path(file.name)
                try:
                    file.write(json.dumps({'source': self.source, 'album_id': album_id, 'ids': ids},
                                          separators=(',', ':')).encode())
                    file.flush()
                    os.fsync(file.fileno())
                    os.replace(temp, self.snapshot)
                    sync_path(self.snapshot.parent)
                finally:
                    temp.unlink(missing_ok=True)
        self.album_id, self.ids = album_id, ids

    def resolve_album(self):
        if UUID.fullmatch(self.album):
            return self.album
        albums = self.json('/albums')
        if not isinstance(albums, list):
            raise ValueError('Invalid Immich album list')
        matches = [a['id'] for a in albums if a.get('albumName') == self.album and UUID.fullmatch(a['id'])]
        if len(matches) != 1:
            raise AlbumChanged('Album name must match exactly one accessible album')
        return matches[0]

    def timeline_assets(self, album_id):
        query = {'albumId': album_id, 'isTrashed': 'false'}
        buckets = self.json('/timeline/buckets?' + urlencode(query))
        if not isinstance(buckets, list):
            raise ValueError('Invalid Immich timeline buckets')
        seen_buckets = set()
        for bucket in buckets:
            key = bucket['timeBucket']
            count = bucket.get('count')
            if not isinstance(key, str) or not key or key in seen_buckets or type(count) is not int or count < 0:
                raise ValueError('Invalid Immich timeline bucket')
            seen_buckets.add(key)
            params = {**query, 'timeBucket': key}
            assets = self.json('/timeline/bucket?' + urlencode(params))
            columns = [assets.get(name) for name in ('id', 'isImage', 'visibility', 'isTrashed')]
            if not all(isinstance(column, list) and len(column) == count for column in columns):
                raise ValueError('Incomplete Immich timeline bucket')
            yield from zip(*columns)

    def inline_assets(self, assets):
        if not isinstance(assets, list):
            raise ValueError('Invalid Immich album assets')
        for asset in assets:
            kind = asset['type']
            if kind not in ('IMAGE', 'VIDEO', 'AUDIO', 'OTHER'):
                raise ValueError('Invalid Immich album asset type')
            yield asset['id'], kind == 'IMAGE', asset.get('visibility', 'timeline'), asset.get('isTrashed', False)

    def fetch_ids(self, album_id):
        info = self.json('/albums/' + album_id)
        if not isinstance(info, dict):
            raise ValueError('Invalid Immich album')
        count = info.get('assetCount')
        if type(count) is not int or count < 0:
            raise ValueError('Invalid Immich album asset count')
        if 'assets' in info:
            rows = self.inline_assets(info['assets'])
        elif count == 0:
            return []  # Immich 4 reports an empty album without a timeline request.
        else:
            rows = self.timeline_assets(album_id)
        # A partial HTTP 200 would make the legacy frame prune valid cached photos.
        assets = {}
        for value, is_image, visibility, is_trashed in rows:
            if (not UUID.fullmatch(value) or type(is_image) is not bool or type(is_trashed) is not bool
                    or visibility not in (*PHOTO_VISIBILITY, 'hidden', 'locked')):
                raise ValueError('Invalid Immich album asset')
            key = value.lower()
            if key in assets or len(assets) >= count:
                raise ValueError('Inconsistent Immich album assets')
            assets[key] = (value, is_image, visibility, is_trashed)
        if len(assets) != count:
            raise ValueError('Incomplete Immich album assets')
        ids = [value for value, is_image, visibility, is_trashed in assets.values()
               if is_image and not is_trashed and visibility in PHOTO_VISIBILITY]
        if len(ids) > MAX_IDS:
            raise ValueError('Immich album exceeds frame manifest limit')
        return ids

    def photo_ids(self):
        with self.lock:
            now = time.monotonic()
            if now < self.expires:
                return list(self.ids)
            try:
                album_id = self.resolve_album()
            except AlbumChanged:
                if self.album_id:
                    self.ids = None
                    self.remember(self.album_id, None)
                raise
            except UPSTREAM_FAILURES as exc:
                return self.stale(exc, now)
            if self.album_id != album_id and self.ids is not None:
                self.ids = None
                self.remember(album_id, None)
            try:
                current = self.fetch_ids(album_id)
            except UPSTREAM_FAILURES as exc:
                return self.stale(exc, now)
            if (self.album_id, self.ids) != (album_id, current):
                self.remember(album_id, current)
            self.expires = time.monotonic() + 30
            return list(self.ids)

    def stale(self, exc, now):
        if isinstance(exc, HTTPError) and 400 <= exc.code < 500 and exc.code not in (408, 429):
            if self.album_id and self.ids is not None:
                self.ids = None
                self.remember(self.album_id, None)
            raise OSError('Immich rejected the album request') from exc
        if self.ids is None:
            if isinstance(exc, ValueError):
                raise exc
            raise OSError('No complete Immich snapshot') from exc
        logging.warning('Immich unavailable; using the last complete album snapshot')
        self.expires = now + 5
        return list(self.ids)

    def manifest(self):
        ids = self.photo_ids()
        if self.uploads is not None:
            local = [row['id'] for row in self.uploads.entries()]
            if not set(local).isdisjoint(i.lower() for i in ids):
                raise ValueError('Photo ID collision between sources')
            ids.extend(local)
        data = json.dumps({'ids': ids}, separators=(',', ':')).encode()
        if len(data) > MAX_MANIFEST:
            raise ValueError('Frame manifest too large')
        return data

    def photo(self, value):
        if not UUID.fullmatch(value):
            raise KeyError('Photo not in selected album')
        if self.uploads is not None:
            jpeg = self.uploads.read(value)
            if jpeg is not None:
                return jpeg, 'image/jpeg'
        if value not in self.photo_ids():
            raise KeyError('Photo not in selected album')
        data, content_type = self.request('/assets/' + value + '/thumbnail?size=preview', MAX_IMAGE, 'image/jpeg,image/webp,image/png')
        if content_type not in ('image/jpeg', 'image/png', 'image/webp'):
            raise ValueError('Unsupported image format')
        return data, content_type

    def home_panel(self):
        address = self.home['url'].rstrip('/')
        url = urlsplit(address)
        if url.scheme != 'https' or not url.hostname or url.username or url.password or url.query or url.fragment:
            raise ValueError('Invalid Home Assistant URL')
        # The configured sensors are the only Home Assistant data returned to the frame.
        rows = []
        for room in self.home['rooms']:
            label = json.dumps(room['label'], ensure_ascii=False)
            temperature = json.dumps(room['temperature'])
            humidity = json.dumps(room['humidity'])
            rows.append(
                '{"label":' + label + ','
                '"temperature":states(' + temperature + ')|float(none),'
                '"humidity":states(' + humidity + ')|float(none)}'
            )
        template = '{{ [' + ','.join(rows) + '] | to_json }}'
        req = Request(address + '/api/template', json.dumps({'template': template}).encode(), {
            'Authorization': 'Bearer ' + self.home['token'],
            'Content-Type': 'application/json',
            'User-Agent': 'Zoom.me Gateway',
        })
        with self.opener.open(req, timeout=5) as response:
            data = response.read(32769)
        if len(data) > 32768:
            raise ValueError('Home Assistant response too large')
        return json.loads(data)


def handler(gateway, management=None, *, settings_signer=False):
    class Handler(BaseHTTPRequestHandler):
        def management_file(self):
            name = MANAGEMENT_FILES.get(self.path)
            apk = APK_ROUTE.fullmatch(self.path)
            if name is None and apk is None:
                return False
            kind = 'application/json' if name else 'application/vnd.android.package-archive'
            try:
                path = management / (name or apk[1])
                lock = publication_lock(management) if settings_signer and name == 'settings.json' else nullcontext()
                with lock:
                    try:
                        with path.open('rb') as file:
                            limit = 32768 if name else 4194304
                            data = file.read(limit + 1)
                    except FileNotFoundError:
                        data = None
            except OSError:
                if not settings_signer or name != 'settings.json':
                    raise
                logging.warning('Cannot read signed settings under the publication lock')
                self.respond(502, b'{"error":"upstream_unavailable"}')
                return True
            if data is None:
                self.respond(404, b'{"error":"not_found"}')
                return True
            if len(data) > limit:
                raise ValueError('Management file too large')
            self.respond(200, data, kind)
            return True

        def respond(self, code, data, kind='application/json'):
            self.send_response(code)
            self.send_header('Content-Type', kind)
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            try:
                if self.path == '/health':
                    self.respond(200, b'{"status":"ok"}')
                    return
                if not gateway.authorized(self.headers.get('Authorization')):
                    self.respond(401, b'{"error":"unauthorized"}')
                    return
                if self.path == '/v1/photos':
                    self.respond(200, gateway.manifest())
                elif self.path == '/v1/home' and gateway.home:
                    self.respond(200, json.dumps(gateway.home_panel()).encode())
                elif self.path.startswith('/v1/photo/'):
                    data, kind = gateway.photo(self.path[len('/v1/photo/'):])
                    self.respond(200, data, kind)
                elif management is not None and self.management_file():
                    return
                else:
                    self.respond(404, b'{"error":"not_found"}')
            except KeyError:
                self.respond(404, b'{"error":"not_found"}')
            except (HTTPException, OSError, ValueError, TypeError, sqlite3.Error) as exc:
                logging.warning('Gateway upstream failure: %s', type(exc).__name__)
                self.respond(502, b'{"error":"upstream_unavailable"}')

        def log_message(self, fmt, *args):
            # Never log Authorization headers or album/asset identifiers.
            logging.info('request from %s', self.client_address[0])
    return Handler


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', type=Path, default=Path(__file__).with_name('config.json'))
    parser.add_argument('--bind', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8787)
    parser.add_argument('--management', type=Path, default=Path('/etc/zoomme-gateway/management'))
    parser.add_argument('--snapshot', type=Path, default=Path(os.environ['ZOOMME_IMMICH_SNAPSHOT'])
                        if 'ZOOMME_IMMICH_SNAPSHOT' in os.environ else None)
    parser.add_argument('--uploads', type=Path, default=Path(os.environ['ZOOMME_UPLOADS'])
                        if 'ZOOMME_UPLOADS' in os.environ else None)
    opts = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s')
    home_config = opts.config.with_name('home.json')
    home = None
    if home_config.is_file():
        try:
            home = json.loads(home_config.read_text())
        except (OSError, ValueError):
            logging.warning('Cannot read Home Assistant configuration')
    gw = ImmichGateway(json.loads(opts.config.read_text()), home=home, snapshot=opts.snapshot,
                       uploads=UploadReader(opts.uploads.resolve()) if opts.uploads else None)
    settings_signer = os.environ.get('ZOOMME_SETTINGS_SIGNER') == '1'
    with ThreadingHTTPServer((opts.bind, opts.port), handler(gw, opts.management, settings_signer=settings_signer)) as server:
        logging.info('Listening on %s:%d', opts.bind, opts.port)
        server.serve_forever()


if __name__ == '__main__':
    main()
