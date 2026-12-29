#!/usr/bin/env python3
"""Install the full gateway on a dedicated, already provisioned Proxmox LXC."""

import argparse
import base64
from contextlib import closing, contextmanager
import fcntl
import glob
import gzip
import hashlib
import http.client
import io
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import sqlite3
import ssl
import stat
import subprocess
import sys
import tarfile
import tempfile
import time

APP = Path('/opt/zoomme-gateway')
CONFIG = Path('/etc/zoomme-gateway')
SETTINGS = Path('/etc/zoomme-settings')
MANAGEMENT = CONFIG / 'management'
UPLOADS = Path('/var/lib/zoomme-gateway/uploads')
SNAPSHOT = Path('/var/lib/zoomme-immich')
VAR = Path('/var/lib')
DEPLOY = VAR / 'zoomme-deploy'
CHECKING = Path('/run/zoomme-deploy-checking')
SEED = Path('/root/zoomme-bootstrap')
SYSTEMD = Path('/etc/systemd/system')
NGINX = Path('/etc/nginx')
SERVICE_NAMES = ('zoomme-settings', 'zoomme-uploads', 'zoomme-gateway', 'nginx')
UNITS = tuple(name + '.service' for name in SERVICE_NAMES)
TEMPLATE = 'deploy/zoomme-settings.nginx.example.conf'
FILES = {f'gateway/{name}': APP / name for name in (
    'server.py', 'configure.py', 'settings_store.py', 'settings_panel.py', 'uploads.py',
    'upload_panel.py', 'panel/index.html', 'panel/panel.css', 'panel/panel.js', 'panel/photos.js',
)}
FILES.update({f'deploy/{unit}': SYSTEMD / unit for unit in UNITS[:-1]})
FILES['deploy/configure-service.sh'] = Path('/usr/local/sbin/zoomme-configure')
FILES[TEMPLATE] = None  # Only used to render a fresh nginx configuration.
MAX_BUNDLE = 256 * 1024
MAX_RELEASE = 2 * 1024 * 1024
RESERVE = 512 * 1024 * 1024
HEX = re.compile(r'[0-9a-f]{64}')
PANEL = re.compile(r'([a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+)(?::([1-9][0-9]{0,4}))?')
LAN = tuple(map(ipaddress.ip_network, ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16')))


class Refused(Exception):
    pass


def require(ok, message):
    if not ok:
        raise Refused(message)


def release(raw, expected):
    require(len(raw) <= MAX_BUNDLE and hashlib.sha256(raw).hexdigest() == expected,
            'release exceeds size limit or SHA-256 does not match')
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
            plain = stream.read(MAX_RELEASE + 1)
        require(len(plain) <= MAX_RELEASE, 'expanded release exceeds size limit')
        files = {}
        with tarfile.open(fileobj=io.BytesIO(plain), mode='r:') as archive:
            for item in archive:
                require(item.name in FILES and item.name not in files and item.isreg()
                        and not item.issparse() and item.size > 0 and not item.pax_headers,
                        'release contains an unexpected, duplicate or unsafe entry')
                files[item.name] = archive.extractfile(item).read()
        require(files.keys() == FILES.keys(), 'release is incomplete')
        for name, data in files.items():
            if name.endswith('.py'):
                compile(data, name, 'exec')
        return files
    except (OSError, EOFError, ValueError, SyntaxError, tarfile.TarError):
        raise Refused('invalid release archive or Python source') from None


def run(*args, check=True, data=None, timeout=30):
    # Never echo command output or exceptions containing argv (e.g. configuration output).
    try:
        result = subprocess.run(args, input=b'' if data is None else data,
                                capture_output=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        raise Refused(f'{args[0]} unavailable or timed out') from None
    if check and result.returncode:
        raise Refused(f'{args[0]} {args[1]} failed (exit {result.returncode})')
    return result


def fields(text, separator):
    return dict(line.split(separator, 1) for line in text.splitlines() if separator in line)


def lan_ip(value):
    address = ipaddress.IPv4Address(value)
    require(any(address in net for net in LAN), 'expected an RFC1918 IPv4 address')
    return str(address)


def identity(opts):
    require(os.geteuid() == 0 and socket.gethostname().split('.')[0] == opts.ct_hostname,
            'expected root and matching gateway hostname inside the CT')
    os_info = fields(Path('/etc/os-release').read_text(), '=')
    require(os_info.get('ID', '').strip('"') == 'debian' and
            os_info.get('VERSION_ID', '').strip('"') in ('12', '13'), 'expected Debian 12 or 13')
    require(Path('/etc/machine-id').read_text().strip() == opts.machine_id,
            'container machine ID does not match')
    addresses = json.loads(run('ip', '-j', '-4', 'address', 'show', 'scope', 'global').stdout)
    require(opts.ip in {a['local'] for link in addresses for a in link['addr_info']},
            'expected LAN IP is not assigned to the container')


def sync(path):
    with lock_fd(path) as fd:
        os.fsync(fd)


@contextmanager
def lock_fd(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        yield fd
    finally:
        os.close(fd)


@contextmanager
def target_lock():
    # The existing directory inode also lets a dry run take the lock without writes.
    with lock_fd(VAR) as fd:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refused('another deployment holds the container lock') from None
        yield


def atomic(path, content, mode=0o644, owner=None):
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.zoomme-', delete=False) as out:
        temp = Path(out.name)
        try:
            out.write(content)
            if owner:
                shutil.chown(temp, *owner)
            os.fchmod(out.fileno(), mode)
            out.flush()
            os.fsync(out.fileno())
            os.replace(temp, path)
            sync(path.parent)
        finally:
            temp.unlink(missing_ok=True)


def phase(state, name):
    state['phase'] = name
    atomic(DEPLOY / 'state.json', json.dumps(state).encode(), 0o600)
    print(f'phase: {name}', flush=True)


def regular(path):
    return not path.is_symlink() and path.is_file()


def private(path):
    return regular(path) and not path.stat().st_mode & 0o077


def pem_identity(key, reference, certificate=False, uid=None):
    require(private(key) and key.stat().st_uid == (os.geteuid() if uid is None else uid) and regular(reference),
            'missing key/identity or unsafe private key mode or owner')
    public = run('openssl', 'pkey', '-in', str(key), '-passin', 'pass:', '-pubout', '-outform', 'DER').stdout
    if certificate:
        run('openssl', 'x509', '-in', str(reference), '-noout', '-checkend', '0')
        ref = run('openssl', 'x509', '-in', str(reference), '-pubkey', '-noout').stdout
        pinned = run('openssl', 'pkey', '-pubin', '-outform', 'DER', data=ref).stdout
    else:
        pinned = run('openssl', 'pkey', '-pubin', '-in', str(reference), '-outform', 'DER').stdout
    require(public and public == pinned, 'private key does not match its public identity')


def token(path):
    cfg = json.loads(path.read_text())
    require(isinstance(cfg, dict) and all(isinstance(cfg.get(k), str) and cfg[k] for k in
            ('immich_url', 'album', 'immich_api_key', 'frame_token')), 'incomplete gateway configuration')
    value = cfg['frame_token']
    require(len(value) >= 24 and re.fullmatch(r'[!-~]+', value) and not value.startswith('REPLACE_'),
            'invalid frame token in gateway configuration')
    return value


def authority(value):
    match = PANEL.fullmatch(value)
    require(match and len(match[1]) <= 253 and all(len(label) <= 63 for label in match[1].split('.'))
            and (not match[2] or int(match[2]) <= 65535) and match[2] != '443',
            'expected canonical DNS panel authority with optional non-default port')
    return match[1], int(match[2] or 443)


def fresh_inputs(opts, files):
    require(SEED.is_dir() and not SEED.is_symlink() and SEED.stat().st_uid == os.geteuid()
            and SEED.stat().st_mode & 0o777 == 0o700, 'expected protected bootstrap directory')
    metadata = json.loads((SEED / 'panel.json').read_text())
    name = metadata['authority']
    host, port = authority(name)
    cidrs = list(map(ipaddress.IPv4Network, metadata['allow']))
    require(cidrs and all(any(net.subnet_of(lan) for lan in LAN) for net in cidrs),
            'bootstrap allowlist must contain only explicit RFC1918 CIDRs')
    require(any(ipaddress.IPv4Address(opts.ip) in net for net in cidrs), 'allowlist must include CT probe IP')
    require(private(SEED / 'config.json') and (SEED / 'config.json').stat().st_uid == os.geteuid(),
            'bootstrap config.json must be root-only')
    token(SEED / 'config.json')
    pem_identity(SEED / 'signer-key.pem', SEED / 'trusted.pem')
    pem_identity(SEED / 'tls-key.pem', SEED / 'fullchain.pem', certificate=True)
    require(regular(SEED / 'ca.pem'), 'missing bootstrap HTTPS trust anchor')
    chain = str(SEED / 'fullchain.pem')
    run('openssl', 'verify', '-CAfile', str(SEED / 'ca.pem'), '-untrusted', chain,
        '-purpose', 'sslserver', '-verify_hostname', host, chain)
    san = run('openssl', 'x509', '-in', chain, '-noout', '-ext', 'subjectAltName').stdout.decode()
    require('DNS:' + host in re.findall(r'DNS:[^,\s]+', san), 'TLS leaf needs the exact panel DNS SAN')
    lead = 'allow 192.0.2.0/24;'
    nginx = files[TEMPLATE].decode()
    require(all(nginx.count(part) == 1 for part in ('192.0.2.10:443', 'settings.zoomme.home.arpa', lead)),
            'release does not use the supported nginx template placeholders')
    return (nginx.replace('192.0.2.10:443', f'{opts.ip}:{port}').replace('settings.zoomme.home.arpa', host)
            .replace(lead, '\n    '.join(f'allow {cidr};' for cidr in cidrs)).encode(), name)


def deploy_paths():
    return [p for p in FILES.values() if p is not None]


def validate_paths(paths):
    for path in paths:
        require(path.resolve() == path, 'unsupported symlink in a managed path')


def nginx_inputs():
    # Read-only inventory, also resolving static external includes and TLS paths.
    pending = [NGINX / 'nginx.conf']
    seen = set()
    while pending:
        path = pending.pop().resolve()
        if path in seen:
            continue
        require(regular(path) and len(seen) < 128, 'missing or excessive nginx configuration includes')
        seen.add(path)
        text = re.sub(r'#[^\n]*', '', path.read_text())
        for directive, raw in re.findall(r'(?<![\w-])(include|ssl_certificate(?:_key)?)\s+([^;]+);', text):
            name = raw.strip().strip('"\'')
            require(re.fullmatch(r'[/a-zA-Z0-9._*?+-]+', name), 'unsupported nginx include or TLS path')
            if directive == 'include':
                matches = glob.glob(str(NGINX / name))
                require(matches or '*' in name or '?' in name, 'missing nginx configuration include')
                pending.extend(map(Path, matches))
            else:
                require(name.startswith('/'), 'nginx TLS paths must be absolute')
                material = Path(name).resolve(strict=True)
                require(regular(material) and (directive != 'ssl_certificate_key'
                        or (private(material) and material.stat().st_uid == 0)), 'unsafe TLS private key')
                seen.add(material)
    return seen


def existing(opts):
    import pwd

    validate_paths([*deploy_paths(), MANAGEMENT, SETTINGS / 'private/key.pem', SETTINGS / 'trusted.pem'])
    for path in (CONFIG / 'config.json', CONFIG / 'service.env', SETTINGS / 'panel.env',
                 SETTINGS / 'deploy-ca.pem', MANAGEMENT / '.publish.lock', UPLOADS / 'catalog.sqlite3'):
        require(regular(path), 'existing full gateway configuration or state is incomplete')
    expected = fields((CONFIG / 'service.env').read_text(), '=')
    require(expected.get('BIND_ADDRESS') == opts.ip, 'configured gateway bind IP differs from target')
    pem_identity(SETTINGS / 'private/key.pem', SETTINGS / 'trusted.pem', uid=pwd.getpwnam('zoomme-settings').pw_uid)
    name = fields((SETTINGS / 'panel.env').read_text(), '=').get('SETTINGS_AUTHORITY', '')
    authority(name)
    token(CONFIG / 'config.json')
    return name, nginx_inputs()


def install_seed(opts, inputs):
    # Use the same non-login identities and directory modes as the manual setup.
    for group in ('zoomme', 'zoomme-photo-proxy'):
        if run('getent', 'group', group, check=False).returncode:
            run('groupadd', '--system', group)
    for user, group in zip(('zoomme', 'zoomme-settings', 'zoomme-uploads'),
                           ('zoomme', 'zoomme', 'zoomme-photo-proxy')):
        if run('id', '-u', user, check=False).returncode:
            run('useradd', '--system', '--gid', group, '--no-create-home', '--shell', '/usr/sbin/nologin', user)
    run('usermod', '-a', '-G', 'zoomme-photo-proxy', 'www-data')
    for path, mode, owner, group in (
        (APP, '0755', 'root', 'root'), (APP / 'panel', '0755', 'root', 'root'),
        (CONFIG, '0750', 'root', 'zoomme'), (SETTINGS, '0755', 'root', 'root'),
        (SETTINGS / 'private', '0700', 'zoomme-settings', 'zoomme'),
        (SETTINGS / 'tls', '0700', 'root', 'root'), (MANAGEMENT, '2750', 'zoomme-settings', 'zoomme'),
        (UPLOADS.parent, '0751', 'root', 'root'), (UPLOADS, '2750', 'zoomme-uploads', 'zoomme'),
    ):
        run('install', '-d', '-m', mode, '-o', owner, '-g', group, str(path))
    nginx, name = inputs
    for dest, data, mode, owner in (
        (CONFIG / 'config.json', (SEED / 'config.json').read_bytes(), 0o640, ('root', 'zoomme')),
        (CONFIG / 'service.env', f'BIND_ADDRESS={opts.ip}\n'.encode(), 0o644, None),
        (SETTINGS / 'panel.env', f'SETTINGS_AUTHORITY={name}\n'.encode(), 0o640, None),
        (SETTINGS / 'private/key.pem', (SEED / 'signer-key.pem').read_bytes(), 0o600, ('zoomme-settings', 'zoomme')),
        (SETTINGS / 'trusted.pem', (SEED / 'trusted.pem').read_bytes(), 0o644, None),
        (SETTINGS / 'tls/fullchain.pem', (SEED / 'fullchain.pem').read_bytes(), 0o644, None),
        (SETTINGS / 'tls/key.pem', (SEED / 'tls-key.pem').read_bytes(), 0o600, None),
        (SETTINGS / 'deploy-ca.pem', (SEED / 'ca.pem').read_bytes(), 0o644, None),
        (SYSTEMD / 'zoomme-gateway.service.d/deploy-env.conf',
         f'[Service]\nEnvironment=ZOOMME_SETTINGS_SIGNER=1 ZOOMME_UPLOADS={UPLOADS}\n'.encode(), 0o644, None),
        (SYSTEMD / 'nginx.service.d/zoomme-lan-start.conf',
         b'[Unit]\nWants=network-online.target\nAfter=network-online.target\n'
         b'[Service]\nRestart=on-failure\nRestartSec=5s\n', 0o644, None),
        (NGINX / 'conf.d/zoomme-settings.conf', nginx, 0o644, None),
    ):
        validate_paths([dest])
        dest.parent.mkdir(parents=True, exist_ok=True)
        # A fresh interrupted install may be retried, but never changes identities or config.
        if dest.exists():
            require(regular(dest) and dest.read_bytes() == data, 'bootstrap differs from existing installation; leave data intact')
        else:
            atomic(dest, data, mode, owner)
    lock = MANAGEMENT / '.publish.lock'
    if not lock.exists():
        atomic(lock, b'', 0o640, ('zoomme-settings', 'zoomme'))
    default = NGINX / 'sites-enabled/default'
    require(not default.exists() or (default.is_symlink() and default.resolve() == NGINX / 'sites-available/default'),
            'unexpected default nginx listener')
    default.unlink(missing_ok=True)


def system(*args):
    return run('systemctl', *args, timeout=120)


def guard(active):
    # Persistent across a reboot: do not auto-start from a partially switched install.
    CHECKING.unlink(missing_ok=True)
    for unit in UNITS:
        path = SYSTEMD / (unit + '.d') / '99-zoomme-deploy-guard.conf'
        validate_paths([path])
        if active:
            path.parent.mkdir(parents=True, exist_ok=True)
            atomic(path, f'[Unit]\nConditionPathExists={CHECKING}\n'.encode())
        elif path.exists():
            path.unlink()
            sync(path.parent)
    system('daemon-reload')


def stop(fresh=False):
    system('stop', UNITS[-1])
    units = [u for u in UNITS[:-1] if not fresh or (SYSTEMD / u).exists()]
    if units:
        system('stop', *units)


def available(path):
    disk = os.statvfs(path)
    return disk.f_bavail * disk.f_frsize


def disk_need(paths, size):
    def size_on_disk(path):
        meta = path.lstat()
        if stat.S_ISDIR(meta.st_mode):
            return 4096 + sum(size_on_disk(child) for child in path.iterdir())
        return max(4096, meta.st_size, meta.st_blocks * 512)

    db = UPLOADS / 'catalog.sqlite3'
    return (RESERVE + size + sum(size_on_disk(p) for p in paths if p.exists() or p.is_symlink())
            + (db.stat().st_size if db.exists() else 0))


def catalog_files(directory):
    db = directory / 'catalog.sqlite3'
    require(regular(db) and regular(directory / '.visibility') and not (directory / '.visibility').stat().st_size
            and not any((directory / (db.name + suffix)).exists() for suffix in ('-journal', '-wal', '-shm')),
            'upload catalog is missing or needs recovery; do not remove its journal or marker')
    return db


def catalog_check(directory):
    with closing(sqlite3.connect(catalog_files(directory).as_uri() + '?mode=ro', uri=True, timeout=2)) as conn:
        require(conn.execute('PRAGMA quick_check').fetchall() == [('ok',)], 'SQLite backup quick_check failed')


def backup(root, paths):
    require(available(VAR) >= disk_need(paths, 0), 'insufficient backup or recovery space after stopping services')
    catalog_check(UPLOADS)
    root.mkdir(mode=0o700)
    present = [str(p) for p in paths if p.exists() or p.is_symlink()]
    run('cp', '-a', '--parents', *present, str(root), timeout=600)
    for unit in UNITS:
        (root / SYSTEMD.relative_to('/') / (unit + '.d') / '99-zoomme-deploy-guard.conf').unlink(missing_ok=True)
    catalog_check(root / UPLOADS.relative_to('/'))
    run('sync', '-f', str(root), timeout=120)


def wait_for(probe, name, timeout=25):
    deadline = time.monotonic() + timeout
    while True:
        try:
            probe()
            return
        except (Refused, OSError, http.client.HTTPException, ValueError) as exc:
            if time.monotonic() >= deadline:
                detail = str(exc) if isinstance(exc, Refused) else type(exc).__name__
                raise Refused(f'{name} failed readiness checks: {detail}') from None
            time.sleep(0.25)


class LocalHTTP(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__('localhost', timeout=3)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(self.timeout)
        self.sock.connect(str(self.path))


def get(client, path, status, headers=None, method='GET'):
    with closing(client):
        client.request(method, path, headers=headers or {})
        response = client.getresponse()
        require(response.status == status, f'{path} returned {response.status}, expected {status}')
        body = response.read(512 * 1024 + 1)
        require(len(body) <= 512 * 1024, 'oversized health response')
        return body


def check_runtime(opts, name, https=True):
    import grp
    import pwd

    for unit, user, group in zip(UNITS[:-1], ('zoomme-settings', 'zoomme-uploads', 'zoomme'),
                                 ('www-data', 'zoomme-photo-proxy', 'zoomme')):
        system('is-active', '--quiet', unit)
        effective = fields(system('show', '-p', 'User,Group,Environment,ReadOnlyPaths', unit).stdout.decode(), '=')
        require(effective.get('User') == user and effective.get('Group') == group,
                'unexpected systemd runtime user or group')
        if user == 'zoomme':
            env = effective.get('Environment', '').split()
            require('ZOOMME_SETTINGS_SIGNER=1' in env and f'ZOOMME_UPLOADS={UPLOADS}' in env
                    and str(UPLOADS) in {p.lstrip('-') for p in effective.get('ReadOnlyPaths', '').split()},
                    'frame must use the shared settings lock and the live read-only upload catalog')
    if https:
        system('is-active', '--quiet', UNITS[-1])
    response = {}
    for service, group, route, header in (
        ('zoomme-settings', 'www-data', '/api/settings', {}),
        ('zoomme-uploads', 'zoomme-photo-proxy', '/api/uploads', {'X-Zoomme-Photos': '1'}),
    ):
        directory = Path('/run') / service
        sock = directory / 'panel.sock'
        for path, mode, is_type in ((directory, 0o750, stat.S_ISDIR), (sock, 0o660, stat.S_ISSOCK)):
            meta = path.lstat()
            require(is_type(meta.st_mode) and stat.S_IMODE(meta.st_mode) == mode
                    and meta.st_uid == pwd.getpwnam(service).pw_uid and meta.st_gid == grp.getgrnam(group).gr_gid,
                    'incorrect private socket ownership or mode')
        response[route] = json.loads(get(LocalHTTP(sock), route, 200, {'Host': name, **header}))
    def frame():
        return http.client.HTTPConnection(opts.ip, 8787, timeout=3)
    auth = {'Authorization': 'Bearer ' + token(CONFIG / 'config.json')}
    require(json.loads(get(frame(), '/health', 200)) == {'status': 'ok'}, 'invalid frame health response')
    get(frame(), '/v1/manage/settings', 401)
    # /v1/photos can refresh the on-disk Immich snapshot. Use the actual signed
    # management reads here, checking exact bytes or the expected absent response.
    for kind in ('settings', 'release'):
        item = MANAGEMENT / (kind + '.json')
        expected = 200 if item.exists() else 404
        body = get(frame(), '/v1/manage/' + kind, expected, auth)
        require(body == (item.read_bytes() if expected == 200 else b'{"error":"not_found"}'), 'incorrect frame read')
    get(frame(), '/api/uploads', 404, auth)
    if https:
        host, port = authority(name)
        context = ssl.create_default_context(cafile=str(SETTINGS / 'deploy-ca.pem'))
        context.hostname_checks_common_name = False
        def panel():
            client = http.client.HTTPSConnection(host, port, context=context, timeout=3)
            client._create_connection = lambda _address, *args: socket.create_connection((opts.ip, port), *args)
            return client
        for path, expected in response.items():
            headers = {'Host': name, **({'X-Zoomme-Photos': '1'} if path == '/api/uploads' else {})}
            require(json.loads(get(panel(), path, 200, headers)) == expected, 'HTTPS upstream differs from private socket')
        require(get(panel(), '/', 200, {'Host': name}), 'HTTPS panel is empty')
        get(panel(), '/api/uploads', 403, {'Host': name})
        get(panel(), '/api/settings', 403, {'Host': name, 'Origin': 'https://not-allowed.invalid'}, method='POST')


def start(opts, name, fresh=False):
    run('nginx', '-t')
    if fresh:
        system('enable', *UNITS)
    system('daemon-reload')
    atomic(CHECKING, b'', 0o600)
    try:
        system('start', *UNITS[:-1])
        wait_for(lambda: check_runtime(opts, name, https=False), 'private sockets and frame API')
        system('start', UNITS[-1])
        wait_for(lambda: check_runtime(opts, name), 'trusted LAN HTTPS and frame API')
    finally:
        CHECKING.unlink(missing_ok=True)


def finish(state):
    phase(state, 'verified')
    guard(False)
    phase(state, 'ready' if state.get('current') else 'unmanaged')


def restore_code(root):
    for dest in deploy_paths():
        validate_paths([dest])
        saved = root / dest.relative_to('/')
        if saved.exists():
            require(regular(saved), 'invalid rollback file in backup')
            atomic(dest, saved.read_bytes(), stat.S_IMODE(saved.stat().st_mode))
        elif dest.exists():
            dest.unlink()
            sync(dest.parent)


def recover(opts, state):
    print('recovering interrupted/failed deployment; live data will not be restored', flush=True)
    guard(True)
    stop()
    if state['restore_code']:
        saved = DEPLOY / state['backup'] / 'previous'
        catalog_check(saved / UPLOADS.relative_to('/'))
        restore_code(saved)
    start(opts, state['authority'])
    state['restore_code'] = False
    finish(state)


def transaction(opts, files, state, name, paths, inputs):
    fresh = opts.operation == 'install'
    work = Path(tempfile.mkdtemp(prefix='backup-', dir=DEPLOY))
    next_state = dict(current=state.get('current'), operation=opts.operation, backup=work.name,
                      candidate=opts.sha256, authority=name, restore_code=False)
    staged = work / 'release'
    for source, data in files.items():
        path = staged / source
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic(path, data, 0o600)
    run('sync', '-f', str(work), timeout=120)
    phase(next_state, 'stopping')
    try:
        guard(True)
        stop(fresh)
        if not fresh:
            backup(work / 'previous', paths)
        phase(next_state, 'backed-up')
        if opts.operation != 'adopt':
            next_state['restore_code'] = not fresh
            phase(next_state, 'switching')
            if fresh:
                install_seed(opts, inputs)
            for source, dest in FILES.items():
                if dest is not None:
                    validate_paths([dest])
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    atomic(dest, (staged / source).read_bytes(), 0o755 if dest.name == 'zoomme-configure' else 0o644)
        phase(next_state, 'checking')
        start(opts, name, fresh=fresh)
    except (Refused, OSError, sqlite3.Error, ValueError, KeyError, TypeError, KeyboardInterrupt) as cause:
        if fresh:
            guard(True)
            stop(fresh=True)
            detail = str(cause) if isinstance(cause, Refused) else type(cause).__name__
            raise Refused(f'fresh install incomplete ({detail}); keep ingress closed and retry after diagnosis') from None
        try:
            recover(opts, next_state)
        except (Refused, OSError, sqlite3.Error):
            raise Refused('rollback not verified; deployment journal retained, keep ingress closed') from None
        raise  # A verified rollback is still a failed deployment.
    equivalent = all(regular(p) and p.read_bytes() == files[n] for n, p in FILES.items() if p is not None)
    next_state['current'] = opts.sha256 if equivalent else 'adopted-manual'
    next_state['restore_code'] = False
    finish(next_state)


def container(opts, files):
    os.umask(0o077)
    identity(opts)
    import PIL
    require(all(shutil.which(x) for x in ('ip', 'systemctl', 'nginx', 'openssl', 'cp', 'getent',
                                          'groupadd', 'useradd', 'usermod', 'install', 'sync')),
            'missing a gateway/system provisioning dependency')
    versions = [('Debian', Path('/etc/debian_version').read_text().strip()),
                ('systemd', run('systemctl', '--version').stdout.decode().splitlines()[0]),
                ('nginx', run('nginx', '-v').stderr.decode().strip()),
                ('SQLite', sqlite3.sqlite_version), ('Python', sys.version.split()[0]), ('Pillow', PIL.__version__)]
    print(' | '.join(f'{label}: {value}' for label, value in versions), flush=True)
    with target_lock():
        validate_paths([DEPLOY, SYSTEMD, NGINX, APP, CONFIG, SETTINGS, UPLOADS, SNAPSHOT])
        marker = DEPLOY / 'state.json'
        if DEPLOY.exists():
            mode = DEPLOY.stat()
            require(stat.S_ISDIR(mode.st_mode) and mode.st_uid == 0 and stat.S_IMODE(mode.st_mode) == 0o700,
                    'deployment directory must be root-owned 0700')
            require(not marker.is_symlink() and (not marker.exists() or private(marker)), 'unsafe deployment journal')
        state = json.loads(marker.read_text()) if marker.exists() else {'phase': 'unmanaged'}
        pending = state['phase'] not in ('ready', 'unmanaged')
        print(f"CT {opts.ctid}, address {opts.ip}, release {opts.sha256}, phase {state['phase']}; "
              f"services: {', '.join(UNITS)}", flush=True)
        fresh = opts.operation == 'install'
        if pending:
            require(not opts.dry_run, 'deployment interrupted; dry-run does not perform recovery')
            require(state['operation'] == opts.operation and state['candidate'] == opts.sha256,
                    'repeat the exact interrupted operation and digest to recover')
            if state['phase'] == 'verified':
                guard(True)
                stop()
                start(opts, state['authority'])
                finish(state)
                return
            if not fresh:
                recover(opts, state)
                raise Refused('interrupted deployment rolled back; inspect before running again')
        fresh_paths = [APP, CONFIG, SETTINGS, UPLOADS.parent, SNAPSHOT, *deploy_paths(), NGINX / 'conf.d/zoomme-settings.conf']
        if fresh:
            require(pending or (not marker.exists() and not any(p.exists() or p.is_symlink() for p in fresh_paths)
                                and all(run('id', '-u', n, check=False).returncode == 1 for n in SERVICE_NAMES[:-1])),
                    'install requires an empty dedicated CT; use adopt for a manually configured full gateway')
            inputs = fresh_inputs(opts, files)
            name = inputs[1]
            paths = [NGINX, SEED]
        else:
            managed = state['phase'] == 'ready'
            require(managed == (opts.operation == 'upgrade'), 'adoption required: run adopt first' if not managed else 'already managed; use upgrade')
            name, extra = existing(opts)
            catalog_files(UPLOADS)
            paths = [APP, CONFIG, SETTINGS, NGINX, UPLOADS / 'catalog.sqlite3', UPLOADS / '.visibility', SNAPSHOT,
                     *deploy_paths(), *(SYSTEMD / (unit + '.d') for unit in UNITS), *extra]
            unique = set(paths)
            paths = sorted(p for p in unique if unique.isdisjoint(p.parents))
            for unit in UNITS:
                system('is-enabled', '--quiet', unit)
            if not opts.dry_run:
                run('nginx', '-t')
                wait_for(lambda: check_runtime(opts, name), 'existing gateway')
            inputs = None
        required = disk_need(paths, sum(map(len, files.values())) * 2)
        require(all(p.stat().st_dev == VAR.stat().st_dev for p in paths if p.exists()),
                'deployment requires a single local root filesystem for managed paths')
        print(f'adoption required: {not fresh and state["phase"] == "unmanaged"}; '
              f'free space required: {required} bytes; available: {available(VAR)} bytes', flush=True)
        if opts.operation == 'upgrade' and state.get('current') == opts.sha256 and all(
                regular(p) and p.read_bytes() == files[n] for n, p in FILES.items() if p is not None):
            print(('matching release; apply will check health' if opts.dry_run else
                   'healthy verified release already installed; no changes'), flush=True)
            return
        require(available(VAR) >= required, 'insufficient space for staging, backup and catalog recovery')
        if not opts.dry_run:
            DEPLOY.mkdir(mode=0o700, exist_ok=True)
            transaction(opts, files, state, name, paths, inputs)


def host(opts):
    require(os.geteuid() == 0 and socket.gethostname().split('.')[0] == opts.node, 'wrong Proxmox node or not root')
    opts.ip = lan_ip(opts.ip)
    require(re.fullmatch(r'[1-9][0-9]{2,8}', opts.ctid) and re.fullmatch(r'[0-9a-f]{32}', opts.machine_id)
            and HEX.fullmatch(opts.sha256), 'invalid CTID, machine ID or expected digest')
    print(run('pveversion', timeout=15).stdout.decode().strip(), flush=True)
    require(opts.ct_hostname in ('zoomme-gateway', 'zoomme-gateway-test'), 'unexpected gateway hostname')
    config = fields(run('pct', 'config', opts.ctid, '--current', '1').stdout.decode(), ': ')
    require(config.get('hostname') == opts.ct_hostname and config.get('ostype') == 'debian'
            and config.get('unprivileged') == '1' and not any(re.fullmatch(r'mp[0-9]+', k) for k in config),
            'expected a dedicated unprivileged Debian gateway without Proxmox mount points')
    require(run('pct', 'status', opts.ctid).stdout.strip() == b'status: running', 'target CT is not running')
    fd = os.open(opts.bundle, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as file:
        owner = os.fstat(file.fileno())
        require(stat.S_ISREG(owner.st_mode) and owner.st_uid == 0 and not owner.st_mode & 0o022,
                'bundle must be a root-owned regular file without group/other write permission')
        raw = file.read(MAX_BUNDLE + 1)
    release(raw, opts.sha256)
    print(f'target node: {opts.node}', flush=True)
    # pct exec forwards argv. The bounded, verified public bundle is split below
    # Linux's per-argument limit; no temporary transport files or shell expansion.
    encoded = base64.b64encode(raw).decode('ascii')
    args = [opts.operation, opts.ctid, opts.ct_hostname, opts.ip, opts.machine_id, opts.sha256, opts.dry_run]
    command = ['pct', 'exec', opts.ctid, '--', '/usr/bin/python3', '-B', '-c', Path(__file__).read_text(),
               '_ct', json.dumps(args), *(encoded[i:i+16384] for i in range(0, len(encoded), 16384))]
    return subprocess.run(command).returncode


def main():
    signal.signal(signal.SIGTERM, lambda *_: signal.raise_signal(signal.SIGINT))
    if sys.argv[1:2] == ['_ct']:
        operation, ctid, ct_hostname, ip, machine_id, sha256, dry_run = json.loads(sys.argv[2])
        opts = argparse.Namespace(operation=operation, ctid=ctid, ct_hostname=ct_hostname,
                                  ip=ip, machine_id=machine_id, sha256=sha256, dry_run=dry_run)
        container(opts, release(base64.b64decode(''.join(sys.argv[3:]), validate=True), sha256))
        return 0
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=('install', 'adopt', 'upgrade', 'files'))
    parser.add_argument('--node')
    parser.add_argument('--ctid')
    parser.add_argument('--ct-hostname', default='zoomme-gateway')
    parser.add_argument('--ip')
    parser.add_argument('--machine-id')
    parser.add_argument('--bundle', type=Path)
    parser.add_argument('--sha256')
    parser.add_argument('--dry-run', action='store_true')
    opts = parser.parse_args()
    if opts.operation == 'files':
        print('\n'.join(FILES))
        return 0
    if not all((opts.node, opts.ctid, opts.ip, opts.machine_id, opts.bundle, opts.sha256)):
        parser.error('specify --node, --ctid, --ip, --machine-id, --bundle and --sha256')
    return host(opts)


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Refused as exc:
        sys.exit(f'zoomme-deploy: {exc}')
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, ImportError, KeyboardInterrupt) as exc:
        sys.exit(f'zoomme-deploy: {type(exc).__name__}; inspect deployment phase and local service diagnostics')
