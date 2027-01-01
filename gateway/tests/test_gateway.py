import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from server import ImmichGateway

ALBUM='00000000-0000-0000-0000-000000000001'
PHOTO='00000000-0000-0000-0000-000000000002'
VIDEO='00000000-0000-0000-0000-000000000003'
OUTSIDE='00000000-0000-0000-0000-000000000004'

class GatewayTests(unittest.TestCase):
    def setUp(self):
        self.gw=ImmichGateway({'immich_url':'http://example.test:2283','album':'Zoom.me','immich_api_key':'test-key','frame_token':'a'*32})
    def fake_json(self,path):
        if path=='/albums': return [{'albumName':'Zoom.me','id':ALBUM}]
        if path=='/albums/'+ALBUM: return {'assetCount':3,'assets':[{'id':PHOTO,'type':'IMAGE'},{'id':VIDEO,'type':'VIDEO'},{'id':OUTSIDE,'type':'IMAGE','visibility':'locked'}]}
        raise AssertionError(path)
    def test_scope_and_cache(self):
        with patch.object(self.gw,'json',side_effect=self.fake_json) as mock:
            self.assertEqual(self.gw.photo_ids(),[PHOTO])
            self.assertEqual(self.gw.photo_ids(),[PHOTO])
            self.assertEqual(mock.call_count,2)
            with self.assertRaises(KeyError): self.gw.photo(OUTSIDE)
            with self.assertRaises(KeyError): self.gw.photo('../albums')
    def test_photo_and_authorization(self):
        self.assertTrue(self.gw.authorized('Bearer '+'a'*32))
        self.assertFalse(self.gw.authorized('Bearer wrong'))
        with patch.object(self.gw,'json',side_effect=self.fake_json), patch.object(self.gw,'request',return_value=(b'preview','image/jpeg')) as mock:
            self.assertEqual(self.gw.photo(PHOTO),(b'preview','image/jpeg'))
            self.assertTrue(mock.call_args.args[0].endswith('/thumbnail?size=preview'))
    def test_duplicate_album_names_fail_closed(self):
        with patch.object(self.gw,'json',return_value=[{'albumName':'Zoom.me','id':ALBUM},{'albumName':'Zoom.me','id':PHOTO}]):
            with self.assertRaises(ValueError): self.gw.photo_ids()

    def test_outage_and_empty_snapshot_are_not_interchangeable(self):
        import tempfile
        config = {'immich_url': 'http://example.test', 'album': ALBUM,
                  'immich_api_key': 'test-key', 'frame_token': 'a' * 32}
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / 'immich.json'
            first = ImmichGateway(config, snapshot=path)
            with patch.object(first, 'json', return_value={'assetCount': 1, 'assets': [{'id': PHOTO, 'type': 'IMAGE'}]}):
                self.assertEqual(first.photo_ids(), [PHOTO])
            second = ImmichGateway(config, snapshot=path)
            with patch.object(second, 'json', side_effect=OSError):
                self.assertEqual(second.photo_ids(), [PHOTO])
            second.expires = 0
            with patch.object(second, 'json', side_effect=[{'assetCount': 0}, OSError]) as upstream:
                self.assertEqual(second.photo_ids(), [])
                upstream.assert_called_once_with('/albums/' + ALBUM)
            third = ImmichGateway(config, snapshot=path)
            with patch.object(third, 'json', side_effect=OSError):
                self.assertEqual(third.photo_ids(), [])
            changed = ImmichGateway({**config, 'album': PHOTO}, snapshot=path)
            with patch.object(changed, 'json', side_effect=OSError), self.assertRaises(OSError):
                changed.photo_ids()

    def test_immich_four_reads_only_visible_images_in_the_album(self):
        bucket_query = 'albumId=' + ALBUM + '&isTrashed=false'
        responses = {
            '/albums': [{'albumName': 'Zoom.me', 'id': ALBUM}],
            '/albums/' + ALBUM: {'assetCount': 3},
            '/timeline/buckets?' + bucket_query: [{'timeBucket': '2026-12-01', 'count': 3}],
            '/timeline/bucket?' + bucket_query + '&timeBucket=2026-12-01': {
                'id': [PHOTO, VIDEO, OUTSIDE],
                'isImage': [True, False, True],
                'visibility': ['timeline', 'timeline', 'locked'],
                'isTrashed': [False, False, False],
            },
        }
        with patch.object(self.gw, 'json', side_effect=responses.__getitem__):
            self.assertEqual(self.gw.photo_ids(), [PHOTO])
            with self.assertRaises(KeyError):
                self.gw.photo(OUTSIDE)

    def test_home_panel_requests_only_configured_sensors(self):
        self.gw.home = {
            'url': 'https://home.example.test',
            'token': 'home-token',
            'rooms': [{'label': 'Salon', 'temperature': 'sensor.salon_temp', 'humidity': 'sensor.salon_humidity'}],
        }
        data = b'[{"label":"Salon","temperature":23.6,"humidity":null}]'
        with patch.object(self.gw.opener, 'open') as request:
            request.return_value.__enter__.return_value.read.return_value = data
            self.assertEqual(self.gw.home_panel(), [{'label': 'Salon', 'temperature': 23.6, 'humidity': None}])
            sent = request.call_args.args[0]
            self.assertEqual(sent.full_url, 'https://home.example.test/api/template')
            self.assertEqual(sent.get_header('Authorization'), 'Bearer home-token')
            self.assertIn(b'sensor.salon_temp', sent.data)
            self.assertIn(b'sensor.salon_humidity', sent.data)

    def test_dashboard_tiles_follow_editor_order_and_gateway_entity_allowlist(self):
        view = {'sections': [{'type': 'grid', 'cards': [
            {'type': 'tile', 'entity': 'sensor.humidity', 'name': 'Wilgotność'},
            {'type': 'tile', 'entity': 'sensor.private'},
            {'type': 'entity', 'entity': 'sensor.temperature'},
            {'type': 'tile', 'entity': 'sensor.temperature'},
        ]}]}
        states = {
            'sensor.temperature': {'label': 'Temperatura', 'value': '22.4', 'unit': '°C'},
            'sensor.humidity': {'label': 'Czujnik', 'value': '45', 'unit': '%'},
        }
        with patch.object(self.gw, 'home_template', return_value=states) as query:
            self.assertEqual(self.gw.home_tiles(view, list(states)), [
                {'label': 'Wilgotność', 'value': '45', 'unit': '%'},
                {'label': 'Temperatura', 'value': '22.4', 'unit': '°C'},
            ])
            template = query.call_args.args[0]
            self.assertNotIn('sensor.private', template)
            self.assertNotIn('Wilgotność', template)


    def test_dashboard_views_grid_and_light_appearance(self):
        self.gw.home = {'dashboard': {'view': 'panel', 'entities': ['sensor.room'],
                                      'lights': ['light.allowed']}}
        definition = {'views': [
            {'path': 'panel', 'title': 'Sterowanie', 'cards': [{'type': 'grid', 'columns': 2, 'square': False,
                'cards': [{'type': 'tile', 'entity': 'sensor.room'},
                          {'type': 'button', 'entity': 'light.allowed', 'show_name': False,
                           'show_icon': True, 'icon': 'mdi:ceiling-light',
                           'tap_action': {'action': 'toggle'}},
                          {'type': 'button', 'entity': 'light.other'}]}]},
            {'path': 'historia', 'title': 'Historia', 'cards': [
                {'type': 'history-graph', 'entities': ['sensor.room'], 'hours_to_show': 12}]}
        ]}
        states = {
            'sensor.room': {'name': 'Room', 'value': '20', 'unit': '°C', 'device_class': 'temperature', 'icon': None},
            'light.allowed': {'name': 'Lamp', 'value': 'off', 'unit': None, 'icon': None, 'device_class': None},
        }
        with patch.object(self.gw, 'dashboard_config', return_value=definition),                 patch.object(self.gw, 'dashboard_states', return_value=states):
            result = self.gw.dashboard_v2()
        self.assertEqual([view['path'] for view in result['views']], ['panel', 'historia'])
        grid = result['views'][0]['cards'][0]
        self.assertEqual(grid['columns'], 2)
        self.assertEqual(len(grid['cards']), 2)
        self.assertTrue(grid['cards'][0]['history'])
        self.assertFalse(grid['cards'][1]['show_name'])
        self.assertEqual(grid['cards'][1]['icon'], 'mdi:ceiling-light')
        self.assertEqual(result['views'][1]['cards'][0]['hours'], 12)

    def test_dashboard_light_only_calls_allowlisted_lights_and_supported_actions(self):
        self.gw.home = {'dashboard': {'lights': ['light.allowed']}}
        with patch.object(self.gw, 'home_websocket') as api, \
                patch.object(self.gw, 'dashboard_states', return_value={'light.allowed': {'value': 'on'}}):
            with self.assertRaises(KeyError):
                self.gw.dashboard_light('light.other', 'toggle')
            with self.assertRaises(KeyError):
                self.gw.dashboard_light('light.allowed', 'set_brightness')
            api.assert_not_called()
            self.assertEqual(self.gw.dashboard_light('light.allowed', 'turn_on'), {'value': 'on'})
            self.assertEqual(api.call_args.args[0],
                             {'type': 'call_service', 'domain': 'light', 'service': 'turn_on',
                              'target': {'entity_id': 'light.allowed'}})


if __name__=='__main__': unittest.main()

class HTTPGatewayTests(unittest.TestCase):
    def test_management_endpoints_require_frame_token_and_fixed_paths(self):
        import tempfile
        import threading
        from http.server import ThreadingHTTPServer
        from urllib.error import HTTPError
        from urllib.request import Request, urlopen
        from server import handler

        gw = ImmichGateway({'immich_url': 'http://example.test', 'album': ALBUM,
                            'immich_api_key': 'test-key', 'frame_token': 'a' * 32})
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'settings.json').write_bytes(b'{"payload":"example"}')
            name = '1' * 64 + '.apk'
            (root / name).write_bytes(b'package')
            with ThreadingHTTPServer(('127.0.0.1', 0), handler(gw, root)) as server:
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                base = 'http://127.0.0.1:' + str(server.server_port) + '/v1/manage'
                headers = {'Authorization': 'Bearer ' + 'a' * 32}
                try:
                    with self.assertRaises(HTTPError) as error:
                        urlopen(base + '/settings', timeout=3)
                    self.assertEqual(error.exception.code, 401)
                    for path, content in (('/settings', b'{"payload":"example"}'), ('/apk/' + name, b'package')):
                        with urlopen(Request(base + path, headers=headers), timeout=3) as response:
                            self.assertEqual(response.read(), content)
                    for path in ('/release', '/apk/%2e%2e/config.json', '/settings?anything'):
                        with self.assertRaises(HTTPError) as error:
                            urlopen(Request(base + path, headers=headers), timeout=3)
                        self.assertEqual(error.exception.code, 404)
                finally:
                    server.shutdown()
                    thread.join()

    def test_http_routes(self):
        import threading
        from http.server import ThreadingHTTPServer
        from urllib.request import Request, urlopen
        from urllib.error import HTTPError
        from server import handler
        gw=ImmichGateway({'immich_url':'http://example.test','album':ALBUM,'immich_api_key':'test-key','frame_token':'a'*32})
        with patch.object(gw,'photo_ids',return_value=[PHOTO]),patch.object(gw,'photo',return_value=(b'fake-image','image/jpeg')):
            with ThreadingHTTPServer(('127.0.0.1',0),handler(gw)) as server:
                th=threading.Thread(target=server.serve_forever,daemon=True);th.start()
                base='http://127.0.0.1:'+str(server.server_port)
                try:
                    with self.assertRaises(HTTPError) as err: urlopen(base+'/v1/photos',timeout=3)
                    self.assertEqual(err.exception.code,401)
                    with self.assertRaises(HTTPError) as err: urlopen(base+'/v1/home',timeout=3)
                    self.assertEqual(err.exception.code,401)
                    req=Request(base+'/v1/photos',headers={'Authorization':'Bearer '+'a'*32})
                    with urlopen(req,timeout=3) as res: self.assertEqual(res.status,200);self.assertIn(PHOTO.encode(),res.read())
                    req=Request(base+'/v1/photo/'+PHOTO,headers={'Authorization':'Bearer '+'a'*32})
                    with urlopen(req,timeout=3) as res: self.assertEqual(res.read(),b'fake-image')
                finally: server.shutdown();th.join()
