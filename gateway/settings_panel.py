#!/usr/bin/env python3
"""Serve the LAN settings panel on a private Unix socket, or publish from SSH."""

import argparse
from http.server import BaseHTTPRequestHandler
import json
import logging
import os
from pathlib import Path
import re
import socketserver
import subprocess
import sys

from settings_store import Conflict, DurabilityUnknown, InvalidSettings, PublicationRolledBack, SettingsStore, strict_json

BODY_LIMIT = 4096
API = '/api/settings'
ASSETS = {'/': ('index.html', 'text/html; charset=utf-8'),
          '/panel.css': ('panel.css', 'text/css; charset=utf-8'),
          '/photos.js': ('photos.js', 'text/javascript; charset=utf-8'),
          '/panel.js': ('panel.js', 'text/javascript; charset=utf-8')}
FAILURES = (OSError, ValueError, RecursionError, subprocess.SubprocessError)


def handler(store, authority):
    class PanelHandler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(8)
            super().setup()

        def log_message(self, fmt, *args):
            pass

        def one(self, key):
            values = self.headers.get_all(key, [])
            return values[0] if len(values) == 1 else None

        def respond(self, code, data=None, kind='application/json'):
            if kind == 'application/json':
                data = json.dumps(data).encode()
            self.send_response(code)
            self.send_header('Content-Type', kind)
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header('Content-Security-Policy', "default-src 'self'; img-src 'self' blob:; base-uri 'none'; "
                             "frame-ancestors 'none'; form-action 'none'; object-src 'none'")
            if code == 405:
                self.send_header('Allow', 'GET, POST' if self.path == API else 'GET')
            self.end_headers()
            if self.command != 'HEAD':
                try:
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    pass  # The client must reconcile an interrupted response by reading.

        def send_error(self, code, message=None, explain=None):
            if code == 501:
                self.respond(405, {'error': 'method_not_allowed'})
            else:
                super().send_error(code, message, explain)

        def allowed_host(self):
            if self.one('Host') == authority:
                return True
            self.respond(403, {'error': 'access_denied'})
            return False

        def do_GET(self):
            if not self.allowed_host():
                return
            try:
                if self.path == API:
                    self.respond(200, store.read())
                elif self.path in ASSETS:
                    name, mime = ASSETS[self.path]
                    self.respond(200, Path(__file__).with_name('panel').joinpath(name).read_bytes(), mime)
                else:
                    self.respond(404, {'error': 'not_found'})
            except FAILURES as exc:
                logging.warning('Settings read failed: %s', type(exc).__name__)
                self.respond(503, {'error': 'read_unavailable'})

        def do_POST(self):
            if not self.allowed_host():
                return
            if self.path != API:
                self.respond(404, {'error': 'not_found'})
                return
            sites = self.headers.get_all('Sec-Fetch-Site', [])
            if (self.one('Origin') != 'https://' + authority or self.one('X-Zoomme-Settings') != '1'
                    or (sites and sites != ['same-origin'])):
                self.respond(403, {'error': 'access_denied'})
                return
            content_type = self.one('Content-Type') or ''
            if content_type.lower() not in ('application/json', 'application/json; charset=utf-8'):
                self.respond(415, {'error': 'unsupported_media_type'})
                return
            length = self.one('Content-Length') or ''
            if (not re.fullmatch(r'[0-9]{1,10}', length) or self.headers.get_all('Transfer-Encoding')
                    or self.headers.get_all('Content-Encoding')):
                self.respond(400, {'error': 'invalid_request'})
                return
            if int(length) > BODY_LIMIT:
                self.respond(413, {'error': 'body_too_large'})
                return
            try:
                raw = self.rfile.read(int(length))
                if len(raw) != int(length):
                    raise ValueError('Incomplete body')
                body = strict_json(raw)
            except (OSError, ValueError, RecursionError):
                self.respond(400, {'error': 'invalid_request'})
                return
            try:
                current = store.publish(body)
            except Conflict as exc:
                self.respond(409, {'error': 'conflict', 'current': exc.current})
            except InvalidSettings as exc:
                # Invalid data on disk must not look like form validation; read() normalizes it.
                self.respond(422, {'error': 'invalid_settings', 'field': exc.field})
            except DurabilityUnknown as exc:
                logging.error('Settings revision %s publication directory sync failed; %s: %s',
                              exc.revision, exc, type(exc.__cause__).__name__)
                self.respond(500, {'error': 'publication_unknown'})
            except PublicationRolledBack:
                logging.warning('Settings publication directory sync failed; previous state restored and synced')
                self.respond(503, {'error': 'not_published'})
            except FAILURES as exc:
                logging.warning('Settings publication failed before rename: %s', type(exc).__name__)
                self.respond(503, {'error': 'not_published'})
            else:
                self.respond(200, current)

    return PanelHandler


class PanelServer(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--management', type=Path, default=Path('/etc/zoomme-gateway/management'))
    parser.add_argument('--key', type=Path, default=Path('/etc/zoomme-settings/private/key.pem'))
    parser.add_argument('--public-key', type=Path, default=Path('/etc/zoomme-settings/trusted.pem'))
    commands = parser.add_subparsers(dest='operation', required=True)
    commands.add_parser('publish')
    serve = commands.add_parser('serve')
    serve.add_argument('--authority', required=True, help='Exact DNS name, with :port for non-default HTTPS')
    serve.add_argument('--socket', type=Path, default=Path('/run/zoomme-settings/panel.sock'))
    opts = parser.parse_args()
    store = SettingsStore(opts.management, opts.key, opts.public_key)
    if opts.operation == 'publish':
        try:
            raw = sys.stdin.buffer.read(BODY_LIMIT + 1)
            if len(raw) > BODY_LIMIT:
                raise ValueError('Body too large')
            print(json.dumps(store.publish(strict_json(raw))))
        except Conflict:
            print('Settings have changed. Read the current revision before retrying.', file=sys.stderr)
            return 3
        except DurabilityUnknown as exc:
            print(f'Publication outcome uncertain for attempted revision {exc.revision} ({exc}). '
                  'Check storage and read the current revision '
                  'with status before retrying; see docs/remote-management.md.', file=sys.stderr)
            return 4
        except PublicationRolledBack:
            print('Settings not published: directory sync failed; previous state restored and synced.', file=sys.stderr)
            return 1
        except FAILURES:
            print('Settings not published. Check configuration and signer.', file=sys.stderr)
            return 1
    else:
        if not re.fullmatch(r'[a-z0-9][a-z0-9.-]*(?::[0-9]{1,5})?', opts.authority):
            serve.error('Use a lowercase DNS name and optional non-default HTTPS port.')
        with PanelServer(str(opts.socket), handler(store, opts.authority)) as server:
            try:
                os.chmod(opts.socket, 0o660)
                server.serve_forever()
            finally:
                opts.socket.unlink()
    return 0


if __name__ == '__main__':
    sys.exit(main())
