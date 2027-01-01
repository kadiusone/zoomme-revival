#!/usr/bin/env python3
"""Read-only, album-scoped Immich gateway for the legacy photo frame."""
import argparse
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
from http.client import HTTPException
import json
import logging
import math
import os
import re
import sqlite3
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit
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
SENSOR_ENTITY = re.compile(r'(?:sensor|binary_sensor)\.[a-z0-9_]{1,120}')
LIGHT_ENTITY = re.compile(r'light\.[a-z0-9_]{1,120}')
VIEW_PATH = re.compile(r'[a-zA-Z0-9_-]{1,64}')
LIGHT_ACTIONS = {'toggle', 'turn_on', 'turn_off'}
APK_ROUTE = re.compile(r'/v1/manage/apk/([0-9a-f]{64}\.apk)')


def bounded_int(value, default, minimum, maximum):
    return min(maximum, max(minimum, value)) if type(value) is int else default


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

    def home_address(self):
        address = self.home['url'].rstrip('/')
        url = urlsplit(address)
        if url.scheme != 'https' or not url.hostname or url.username or url.password or url.query or url.fragment:
            raise ValueError('Invalid Home Assistant URL')
        return address

    def home_websocket(self, command, timeout=1):
        # Optional dependency for deployments using the dashboard integration.
        try:
            from websockets.exceptions import WebSocketException
            from websockets.sync.client import connect
        except ImportError as exc:
            raise OSError('Dashboard support requires python3-websockets') from exc

        address = urlsplit(self.home_address())
        websocket_url = urlunsplit(('wss', address.netloc, address.path + '/api/websocket', '', ''))
        try:
            with connect(websocket_url, open_timeout=2, close_timeout=0.25, max_size=1048576,
                         proxy=None) as connection:
                if json.loads(connection.recv(timeout=1)).get('type') != 'auth_required':
                    raise ValueError('Unexpected Home Assistant greeting')
                connection.send(json.dumps({'type': 'auth', 'access_token': self.home['token']}))
                if json.loads(connection.recv(timeout=1)).get('type') != 'auth_ok':
                    raise ValueError('Home Assistant rejected the gateway credential')
                connection.send(json.dumps({'id': 1, **command}))
                reply = json.loads(connection.recv(timeout=timeout))
                if reply.get('id') != 1 or reply.get('success') is not True:
                    raise ValueError('Home Assistant request failed')
        except WebSocketException as exc:
            raise OSError('Unable to read the Home Assistant dashboard') from exc

        return reply['result']

    def dashboard_config(self):
        return self.home_websocket({'type': 'lovelace/config', 'url_path': self.home['dashboard']['path']})

    def home_dashboard(self):
        config = self.home['dashboard']
        view = next((view for view in self.dashboard_config()['views'] if view.get('path') == config['view']), None)
        if view is None:
            raise ValueError('Configured Home Assistant view unavailable')
        return self.home_tiles(view, config['entities'])

    def home_tiles(self, view, entities):
        allowed = {entity for entity in entities if re.fullmatch(r'(?:sensor|binary_sensor)\.[a-z0-9_]+', entity)}
        cards = list(view.get('cards', []))
        for section in view.get('sections', []):
            cards.extend(section.get('cards', []))
        selected = [(card['entity'], str(card.get('name') or '')[:80])
                    for card in cards if card.get('type') == 'tile' and card.get('entity') in allowed][:12]
        if not selected:
            return []
        rows = []
        for entity in dict.fromkeys(entity for entity, _ in selected):
            key = json.dumps(entity)
            rows.append(key + ':{"value":states(' + key + '),'
                        '"unit":state_attr(' + key + ',"unit_of_measurement"),'
                        '"label":state_attr(' + key + ',"friendly_name")}')
        states = self.home_template('{{ {' + ','.join(rows) + '} | to_json }}', timeout=2)
        return [{'label': (name or str(states[entity]['label'] or entity))[:80],
                 'value': str(states[entity]['value'])[:64],
                 'unit': str(states[entity]['unit'] or '')[:16]}
                for entity, name in selected]

    def dashboard_v2(self):
        dashboard = self.home['dashboard']
        sensors = {entity for entity in dashboard['entities'] if SENSOR_ENTITY.fullmatch(entity)}
        lights = {entity for entity in dashboard.get('lights', []) if LIGHT_ENTITY.fullmatch(entity)}
        definition = self.dashboard_config()
        views = []
        states_needed = set()

        def cards(items, depth=0):
            found = []
            for card in items[:32]:
                if not isinstance(card, dict):
                    continue
                kind, entity = card.get('type'), card.get('entity')
                name = str(card.get('name') or '')[:80]
                if entity is not None and not isinstance(entity, str):
                    continue
                if kind == 'grid' and depth == 0:
                    nested = cards(card.get('cards', []), depth + 1)
                    if nested:
                        found.append({'type': 'grid', 'cards': nested,
                                      'columns': bounded_int(card.get('columns'), 3, 1, 4),
                                      'square': card.get('square', True) is not False,
                                      'title': str(card.get('title') or '')[:80]})
                elif kind == 'tile' and entity in sensors:
                    states_needed.add(entity)
                    found.append({'type': kind, 'entity': entity, 'label': name})
                elif kind == 'history-graph':
                    entries = card.get('entities', [])
                    entry = entries[0] if isinstance(entries, list) and entries else None
                    sensor = entry.get('entity') if isinstance(entry, dict) else entry
                    if isinstance(sensor, str) and sensor in sensors and sensor.startswith('sensor.'):
                        states_needed.add(sensor)
                        found.append({'type': kind, 'entity': sensor,
                                      'label': str(card.get('title') or '')[:80],
                                      'hours': bounded_int(card.get('hours_to_show'), 24, 1, 168)})
                elif kind == 'button' and entity in lights:
                    states_needed.add(entity)
                    action = card.get('tap_action', {})
                    if not isinstance(action, dict):
                        action = {'action': 'none'}
                    mode = action.get('action', 'toggle')
                    service = action.get('perform_action')
                    if (mode == 'perform-action' and service in ('light.turn_on', 'light.turn_off')
                            and action.get('target', {'entity_id': entity}) == {'entity_id': entity}
                            and not action.get('data')):
                        mode = service.split('.')[1]
                    found.append({'type': kind, 'entity': entity, 'label': name,
                                  'icon': str(card.get('icon') or '')[:80],
                                  'show_icon': card.get('show_icon', True) is not False,
                                  'show_name': card.get('show_name', True) is not False,
                                  'action': mode if isinstance(mode, str) and mode in LIGHT_ACTIONS else ''})
            return found

        for view in definition['views'][:12]:
            path = view.get('path', '')
            if not isinstance(path, str) or not VIEW_PATH.fullmatch(path):
                continue
            content = list(view.get('cards', []))
            for section in view.get('sections', []):
                content.extend(section.get('cards', []))
            visible = cards(content)
            if visible:
                views.append({'path': path, 'title': str(view.get('title') or path)[:48], 'cards': visible})
        states = self.dashboard_states(states_needed)

        def populate(items):
            for card in items:
                if card['type'] == 'grid':
                    populate(card['cards'])
                    continue
                entity = card['entity']
                state = states[entity]
                card['label'] = (card['label'] or str(state['name'] or entity))[:80]
                card['value'] = str(state['value'])[:64]
                card['unit'] = str(state['unit'] or '')[:16]
                if card['type'] == 'button':
                    card['icon'] = (card['icon'] or str(state['icon'] or 'mdi:lightbulb'))[:80]
                if card['type'] == 'tile':
                    card['history'] = state['device_class'] in ('temperature', 'humidity') or card['unit'] in ('°C', '°F')

        for view in views:
            populate(view['cards'])
        return {'start': dashboard['view'], 'views': views}

    def dashboard_states(self, entities):
        if not entities:
            return {}
        rows = []
        for entity in sorted(entities):
            key = json.dumps(entity)
            fields = {'name': 'friendly_name', 'unit': 'unit_of_measurement',
                      'icon': 'icon', 'device_class': 'device_class'}
            parts = ['"value":states(' + key + ')']
            parts.extend(json.dumps(field) + ':state_attr(' + key + ',' + json.dumps(attr) + ')'
                         for field, attr in fields.items())
            rows.append(key + ':{' + ','.join(parts) + '}')
        return self.home_template('{{ {' + ','.join(rows) + '} | to_json }}', timeout=2)

    def dashboard_history(self, entity, hours):
        if not SENSOR_ENTITY.fullmatch(entity) or entity not in self.home['dashboard']['entities']:
            raise KeyError('Sensor not configured')
        end = datetime.now(timezone.utc)
        start = end - timedelta(hours=hours)
        rows = self.home_websocket({'type': 'history/history_during_period',
                                    'entity_ids': [entity], 'start_time': start.isoformat(),
                                    'end_time': end.isoformat(), 'minimal_response': True,
                                    'no_attributes': True, 'significant_changes_only': False}, timeout=3)
        start_seconds = int(start.timestamp())
        buckets = {}
        for reading in rows.get(entity, []):
            try:
                stamp = int(reading.get('lc', reading.get('lu')))
            except (ValueError, KeyError, TypeError):
                continue
            try:
                value = float(reading['s'])
                if not math.isfinite(value):
                    value = None
            except (ValueError, KeyError, TypeError):
                value = None
            if stamp <= int(end.timestamp()):
                stamp = max(start_seconds, stamp)
                buckets[(stamp - start_seconds) * 179 // (hours * 3600)] = [stamp, value]
        points = list(buckets.values())
        if points and points[-1][1] is not None and points[-1][0] < int(end.timestamp()):
            points.append([int(end.timestamp()), points[-1][1]])
        return {'start': start_seconds, 'end': int(end.timestamp()), 'points': points}

    def dashboard_light(self, entity, action):
        if (not LIGHT_ENTITY.fullmatch(entity) or entity not in self.home['dashboard'].get('lights', [])
                or action not in LIGHT_ACTIONS):
            raise KeyError('Light action not configured')
        self.home_websocket({'type': 'call_service', 'domain': 'light', 'service': action,
                             'target': {'entity_id': entity}}, timeout=4)
        return {'value': self.dashboard_states({entity})[entity]['value']}

    def home_panel(self):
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
        return self.home_template('{{ [' + ','.join(rows) + '] | to_json }}')

    def home_template(self, template, timeout=5):
        req = Request(self.home_address() + '/api/template', json.dumps({'template': template}).encode(), {
            'Authorization': 'Bearer ' + self.home['token'],
            'Content-Type': 'application/json',
            'User-Agent': 'Zoom.me Gateway',
        })
        with self.opener.open(req, timeout=timeout) as response:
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
                elif self.path == '/v1/home/dashboard' and gateway.home and gateway.home.get('dashboard'):
                    self.respond(200, json.dumps(gateway.home_dashboard()).encode())
                elif self.path == '/v2/home/dashboard' and gateway.home and gateway.home.get('dashboard'):
                    self.respond(200, json.dumps(gateway.dashboard_v2()).encode())
                elif self.path.startswith('/v2/home/history?') and gateway.home and gateway.home.get('dashboard'):
                    query = parse_qs(urlsplit(self.path).query)
                    entity = query['entity'][0]
                    hours = bounded_int(int(query['hours'][0]), 24, 1, 168)
                    self.respond(200, json.dumps(gateway.dashboard_history(entity, hours)).encode())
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

        def do_POST(self):
            if self.path != '/v2/home/light':
                self.send_error(501, "Unsupported method ('POST')")
                return
            if not gateway.home or not gateway.home.get('dashboard'):
                self.respond(404, b'{"error":"not_found"}')
                return
            if not gateway.authorized(self.headers.get('Authorization')):
                self.respond(401, b'{"error":"unauthorized"}')
                return
            length = self.headers.get('Content-Length', '')
            if self.headers.get_content_type() != 'application/json' or not length.isdecimal() or len(length) > 3:
                self.respond(400, b'{"error":"invalid_request"}')
                return
            try:
                self.connection.settimeout(4)
                data = json.loads(self.rfile.read(int(length)))
                entity, action = data['entity'], data['action']
                if not isinstance(entity, str) or not isinstance(action, str):
                    raise ValueError('Invalid light request')
            except (KeyError, ValueError, TypeError, OSError):
                self.respond(400, b'{"error":"invalid_request"}')
                return
            try:
                result = gateway.dashboard_light(entity, action)
                self.respond(200, json.dumps(result).encode())
            except KeyError:
                self.respond(404, b'{"error":"not_found"}')
            except (HTTPException, OSError, TypeError, ValueError) as exc:
                logging.warning('Light action failed: %s', type(exc).__name__)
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
