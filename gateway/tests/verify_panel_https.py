#!/usr/bin/env python3
"""Opt-in nginx/Chromium integration test; no network beyond loopback.

Use a directory accessible only to the test user. Requires nginx, OpenSSL,
certutil, and Chromium via the Playwright Node package (NODE_PATH if needed).
"""

from contextlib import ExitStack
import http.client
import json
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import time

from test_settings_panel import BODY, HOST, HEADERS, PanelTest, exchange

ROOT = Path(__file__).resolve().parents[2]


def run(args, **kw):
    return subprocess.run(args, check=True, **kw)


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def keys(tmp):
    run(['openssl', 'req', '-new', '-newkey', 'rsa:2048', '-nodes', '-x509', '-days', '2',
         '-subj', '/CN=ZM02 synthetic CA', '-addext', 'basicConstraints=critical,CA:TRUE',
         '-addext', 'keyUsage=critical,keyCertSign,cRLSign',
         '-keyout', 'ca.key', '-out', 'ca.pem'], cwd=tmp, stderr=subprocess.DEVNULL)
    run(['openssl', 'req', '-new', '-newkey', 'rsa:2048', '-nodes', '-subj', '/CN=' + HOST,
         '-keyout', 'tls.key', '-out', 'tls.csr'], cwd=tmp, stderr=subprocess.DEVNULL)
    (tmp / 'ext').write_text(f'subjectAltName=DNS:{HOST}\nextendedKeyUsage=serverAuth\n')
    run(['openssl', 'x509', '-req', '-in', 'tls.csr', '-CA', 'ca.pem', '-CAkey', 'ca.key',
         '-CAcreateserial', '-days', '2', '-extfile', 'ext', '-out', 'tls.pem'], cwd=tmp)
    run(['openssl', 'genpkey', '-algorithm', 'RSA', '-pkeyopt', 'rsa_keygen_bits:2048',
         '-out', 'settings.key'], cwd=tmp, stderr=subprocess.DEVNULL)
    run(['openssl', 'pkey', '-in', 'settings.key', '-pubout', '-out', 'settings.pub'], cwd=tmp)


class LocalTLS(http.client.HTTPSConnection):
    def connect(self):
        raw = socket.create_connection(('127.0.0.1', self.port), self.timeout, self.source_address)
        self.sock = self._context.wrap_socket(raw, server_hostname=self.host)


def main(output):
    os.umask(0o077)
    output.mkdir(parents=True, exist_ok=True)
    nginx = shutil.which(os.environ.get('ZM02_NGINX', 'nginx'))
    certutil = shutil.which(os.environ.get('CERTUTIL', 'certutil'))
    with tempfile.TemporaryDirectory(prefix='zm02-https-') as name, ExitStack() as stack:
        tmp = Path(name)
        keys(tmp)
        management = tmp / 'management'
        management.mkdir()
        lock = management / '.publish.lock'
        lock.touch()
        lock.chmod(0o640)
        sock = tmp / 'panel.sock'
        upload_sock = tmp / 'uploads.sock'
        upload_root = tmp / 'uploads'
        port = free_port()
        authority = f'{HOST}:{port}'
        command = [sys.executable, str(ROOT / 'gateway/settings_panel.py'), '--management', str(management),
                   '--key', str(tmp / 'settings.key'), '--public-key', str(tmp / 'settings.pub')]
        panel = subprocess.Popen(command + ['serve', '--socket', str(sock), '--authority', authority])
        stack.callback(PanelTest.stop, panel)
        photos = os.environ.get('ZM03_VERIFY') == '1'
        if photos:
            from test_uploads import picture
            upload_root.mkdir()
            (tmp / 'blue.png').write_bytes(picture(color='blue'))
            (tmp / 'red.png').write_bytes(picture(color='red'))
            (tmp / 'green.png').write_bytes(picture(color='green'))
            uploader = subprocess.Popen([sys.executable, str(ROOT / 'gateway/upload_panel.py'),
                                         '--root', str(upload_root), '--socket', str(upload_sock), '--authority', authority])
            stack.callback(PanelTest.stop, uploader)
        for _ in range(100):
            if sock.is_socket() and (not photos or upload_sock.is_socket()):
                break
            time.sleep(.025)
        assert sock.is_socket() and sock.stat().st_mode & 0o777 == 0o660
        # All panel IPC is Unix-only. Inspect the actual process descriptors, not just its config.
        unix = {line.split()[6] for line in Path('/proc/net/unix').read_text().splitlines()[1:]}
        for process in [panel, uploader] if photos else [panel]:
            sockets = {p.readlink().as_posix().removeprefix('socket:[').removesuffix(']')
                       for p in Path(f'/proc/{process.pid}/fd').iterdir() if p.readlink().as_posix().startswith('socket:[')}
            assert sockets and sockets <= unix
        if photos:
            assert upload_sock.stat().st_mode & 0o777 == 0o660
        print('PASS: backend owns only a private Unix listener (mode 0660), no direct TCP listener', flush=True)
        sample = (ROOT / 'deploy/zoomme-settings.nginx.example.conf').read_text()
        for old, new in {'192.0.2.10:443': f'127.0.0.1:{port}', '192.0.2.0/24': '127.0.0.1/32',
                         'settings.zoomme.home.arpa': HOST, '/etc/zoomme-settings/tls/fullchain.pem': str(tmp/'tls.pem'),
                         '/etc/zoomme-settings/tls/key.pem': str(tmp/'tls.key'),
                         '/run/zoomme-settings/panel.sock': str(sock),
                         '/run/zoomme-uploads/panel.sock': str(upload_sock)}.items():
            sample = sample.replace(old, new)
        config = tmp / 'nginx.conf'
        config.write_text('pid nginx.pid; error_log stderr; events {}\nhttp {\n'
                          'access_log off; client_body_temp_path body; proxy_temp_path proxy;\n'
                          'fastcgi_temp_path fastcgi; uwsgi_temp_path uwsgi; scgi_temp_path scgi;\n' + sample + '}')
        args = [nginx, '-p', str(tmp) + '/', '-c', str(config), '-e', 'stderr']
        run(args + ['-t'])
        proxy = subprocess.Popen(args + ['-g', 'daemon off;'])
        stack.callback(PanelTest.stop, proxy)
        for _ in range(100):
            try:
                with socket.create_connection(('127.0.0.1', port), timeout=.2):
                    break
            except ConnectionRefusedError:
                time.sleep(.025)
        tls = ssl.create_default_context(cafile=str(tmp / 'ca.pem'))

        def probe(method='GET', path='/api/settings', source='127.0.0.1', headers=None, body=None):
            connection = LocalTLS(HOST, port, context=tls, timeout=3, source_address=(source, 0))
            return exchange(connection, method, path, headers or {'Host': authority}, body)

        base = {**HEADERS, 'Host': authority, 'Origin': 'https://' + authority}
        body = json.dumps({'previous_revision': '0', 'settings': BODY})
        assert probe()[0] == 200
        assert probe(source='127.0.0.2')[0] == 403
        assert probe('POST', source='127.0.0.2', headers={**base, 'X-Forwarded-For': '127.0.0.1',
                     'X-Real-IP': '127.0.0.1', 'Forwarded': 'for=127.0.0.1'}, body=body)[0] == 403
        assert probe('POST', headers={**base, 'Host': 'other.test', 'X-Forwarded-Host': authority}, body=body)[0] == 403
        assert probe('POST', headers={**base, 'Origin': 'https://other.test'}, body=body)[0] == 403
        assert probe('OPTIONS', headers=base)[0] == 405
        assert probe(path='/v1/manage/settings')[0] == 404
        assert not (management / 'settings.json').exists()
        print('PASS: hostname-verified TLS with test CA, allowed source read, denied source read/write, '
              'client forwarding headers ignored, wrong Host and Origin rejected, no state change', flush=True)
        if photos:
            photo_headers = {'Host': authority, 'Origin': 'https://' + authority, 'X-Zoomme-Photos': '1'}
            assert probe(path='/api/uploads', headers=photo_headers)[:2] == (200, b'{"photos": []}')
            assert probe(path='/api/uploads', source='127.0.0.2', headers={**photo_headers, 'X-Forwarded-For': '127.0.0.1'})[0] == 403
            assert probe('POST', '/api/uploads', source='127.0.0.2', headers=photo_headers)[0] == 403
            assert probe(path='/api/uploads', headers={**photo_headers, 'Host': 'other.test'})[0] == 403
            assert probe(path='/api/uploads', headers={**photo_headers, 'Origin': 'https://other.test'})[0] == 403
            assert probe('OPTIONS', '/api/uploads', headers=photo_headers)[0] == 405
            assert probe('POST', '/api/uploads', headers=photo_headers)[0] == 415
            assert probe('POST', '/api/uploads', headers={**photo_headers, 'Content-Length': '67133445'})[0] == 413
            assert probe('POST', '/api/settings', headers={**base, 'Content-Length': '4097'})[0] == 413
            assert probe(path='/uploads/catalog.sqlite3', headers=photo_headers)[0] == 404
            print('PASS: upload host/origin/method/content/LAN guards and separate nginx limits; no state file route', flush=True)
        home = tmp / 'home'
        db = home / '.pki/nssdb'
        db.mkdir(parents=True)
        run([certutil, '-N', '-d', f'sql:{db}', '--empty-password'])
        run([certutil, '-A', '-d', f'sql:{db}', '-n', 'ZM02 synthetic CA', '-t', 'C,,', '-i', str(tmp / 'ca.pem')])
        (tmp / 'publisher.json').write_text(json.dumps(command + ['publish']))
        run(['node', str(Path(__file__).with_name('verify_panel_browser.cjs')),
             'https://' + authority, str(output), str(tmp)], env={**os.environ, 'HOME': str(home)})
        if photos:
            run(['node', str(Path(__file__).with_name('verify_upload_browser.cjs')),
                 'https://' + authority, str(output), str(tmp)], env={**os.environ, 'HOME': str(home)})


if __name__ == '__main__':
    main(Path(sys.argv[1]).resolve())
