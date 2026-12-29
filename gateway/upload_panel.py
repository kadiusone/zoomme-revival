#!/usr/bin/env python3
"""Private Unix-socket admin service for the LAN photo panel (no signer)."""
import argparse
from http.server import BaseHTTPRequestHandler
import io
import json
import logging
import os
from pathlib import Path
import re
import socketserver
import sqlite3
import threading
import time

from PIL import Image

from uploads import (BATCH_MAX, CONTENT_TYPE, MANIFEST_MAX, UploadCatalog, UploadError,
                     batch_plan, chunks)

API = '/api/uploads'
ITEM = re.compile(API + r'/([0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12})')


def thumbnail(jpeg):
    size = (192, 144)
    with Image.open(io.BytesIO(jpeg), formats=['JPEG']) as image, io.BytesIO() as output:
        image.draft('RGB', size)
        image.thumbnail(size)
        image.save(output, 'JPEG', quality=82)
        return output.getvalue()


def upload_handler(catalog, authority):
    class UploadHandler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(8)
            super().setup()

        def log_message(self, fmt, *args):
            pass

        def header(self, name):
            values = self.headers.get_all(name, [])
            return values[0] if len(values) == 1 else None

        def respond(self, code, payload, allow=None, kind='application/json'):
            raw = json.dumps(payload).encode() if kind == 'application/json' else payload
            self.send_response(code)
            self.send_header('Content-Type', kind)
            self.send_header('Content-Length', str(len(raw)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            if allow:
                self.send_header('Allow', allow)
            self.end_headers()
            if self.command != 'HEAD':
                try:
                    self.wfile.write(raw)
                except OSError:
                    pass  # The client reconciles by reading, never automatically retries.

        def send_error(self, code, message=None, explain=None):
            if code == 501:
                self.route()
            else:
                super().send_error(code, message, explain)

        def route(self):
            origin = self.headers.get_all('Origin', [])
            sites = self.headers.get_all('Sec-Fetch-Site', [])
            if (self.header('Host') != authority or self.header('X-Zoomme-Photos') != '1'
                    or (sites and sites != ['same-origin'])
                    or (origin != ['https://' + authority] and (origin or self.command != 'GET'))):
                return self.respond(403, {'error': 'access_denied'})
            path, separator, query = self.path.partition('?')
            item = ITEM.fullmatch(path)
            small = bool(item and query == 'size=thumbnail')
            if separator and not small:
                return self.respond(404, {'error': 'not_found'})
            allow = 'GET' if small else 'GET, POST' if path == API else 'GET, DELETE' if item else None
            if allow is None:
                return self.respond(404, {'error': 'not_found'})
            if self.command not in allow.split(', '):
                return self.respond(405, {'error': 'method_not_allowed'}, allow)
            try:
                lengths = self.headers.get_all('Content-Length', [])
                if (self.headers.get_all('Transfer-Encoding') or self.headers.get_all('Content-Encoding')
                        or len(lengths) > 1 or (lengths and not re.fullmatch(r'[0-9]{1,10}', lengths[0]))):
                    raise UploadError(400, 'invalid_request')
                length = int(lengths[0]) if lengths else 0
                if self.command != 'POST' and length:
                    raise UploadError(400, 'invalid_request')
                if self.command == 'POST':
                    self.upload(length)
                elif self.command == 'DELETE':
                    catalog.recover_if_needed()
                    if not catalog.delete(item[1]):
                        raise UploadError(404, 'not_found')
                    self.respond(200, {'removed': item[1]})
                else:
                    catalog.recover_if_needed()
                    if item:
                        jpeg = catalog.read(item[1])
                        if jpeg is None:
                            raise UploadError(404, 'not_found')
                        self.respond(200, thumbnail(jpeg) if small else jpeg, kind='image/jpeg')
                    else:
                        self.respond(200, {'photos': catalog.entries()})
            except UploadError as exc:
                self.respond(exc.status, {'error': exc.code})
            except (OSError, sqlite3.Error) as exc:
                logging.warning('Upload storage or connection failed: %s', type(exc).__name__)
                self.respond(503, {'error': 'read_unavailable' if self.command == 'GET' else 'publication_unknown'})

        do_GET = do_POST = do_DELETE = route

        def upload(self, length):
            if self.header('Content-Type') != CONTENT_TYPE:
                raise UploadError(415, 'unsupported_media_type')
            if length > 4 + MANIFEST_MAX + BATCH_MAX:
                raise UploadError(413, 'batch_too_large')
            deadline = time.monotonic() + 10
            if length <= 4:
                raise UploadError(400, 'invalid_request')
            size = int.from_bytes(b''.join(chunks(self.rfile, 4, deadline)), 'big')
            if not 0 < size <= min(MANIFEST_MAX, length - 4):
                raise UploadError(400, 'invalid_request')
            try:
                files = json.loads(b''.join(chunks(self.rfile, size, deadline)).decode('utf-8'))
            except (ValueError, RecursionError) as exc:
                raise UploadError(400, 'invalid_request') from exc
            plan = batch_plan(files)
            if sum(entry['size'] for entry in plan) != length - 4 - size:
                raise UploadError(400, 'invalid_request')
            catalog.recover_if_needed()
            self.respond(200, {'results': catalog.upload(files, self.rfile)})
    return UploadHandler


class UploadServer(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True
    slots = threading.BoundedSemaphore(8)

    def process_request(self, request, address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--authority', required=True)
    parser.add_argument('--socket', type=Path, default=Path('/run/zoomme-uploads/panel.sock'))
    parser.add_argument('--root', type=Path, default=Path('/var/lib/zoomme-gateway/uploads'))
    opts = parser.parse_args()
    if not re.fullmatch(r'[a-z0-9][a-z0-9.-]*(?::[0-9]{1,5})?', opts.authority):
        parser.error('Use the exact lowercase HTTPS authority, with a non-default port if applicable')
    os.umask(0o027)
    with UploadServer(str(opts.socket), upload_handler(UploadCatalog(opts.root), opts.authority)) as server:
        try:
            opts.socket.chmod(0o660)
            server.serve_forever()
        finally:
            opts.socket.unlink()


if __name__ == '__main__':
    main()
