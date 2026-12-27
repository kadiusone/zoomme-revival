#!/usr/bin/env python3
"""Publish signed settings and launcher APKs to the Zoom.me LAN gateway."""

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import time

PROJECT = Path(__file__).resolve().parents[1]
PACKAGE = 'io.kadius.zoomme.launcher'
MAX_APK = 4 * 1024 * 1024
KEY = PROJECT / '.toolchain' / 'management-private.pem'
DEFAULTS = {'enabled': True, 'sleep': 23 * 60, 'wake': 7 * 60, 'fit': True, 'slides': 20, 'panel': 30}

REMOTE = """
import base64, fcntl, grp, hashlib, json, os, sys, tempfile
from contextlib import nullcontext
from pathlib import Path

root = Path('/etc/zoomme-gateway/management')
action = sys.argv[1]

def decode(envelope):
    return json.loads(base64.b64decode(envelope['payload'], validate=True))

if action == 'status':
    result = {}
    for kind in ('settings', 'release'):
        path = root / (kind + '.json')
        # A non-root owner identifies the signer store, as for the writer below.
        lock = nullcontext()
        if kind == 'settings' and root.is_dir() and root.stat().st_uid != 0:
            lock = os.fdopen(os.open(root / '.publish.lock', os.O_RDONLY | os.O_NOFOLLOW), 'rb')
        with lock as fd:
            if fd is not None:
                fcntl.flock(fd, fcntl.LOCK_SH)
            if path.is_file():
                result[kind] = decode(json.loads(path.read_bytes()))
    print(json.dumps(result))
    sys.exit(0)

group = grp.getgrnam('zoomme').gr_gid
try:
    root.mkdir(mode=0o750)
except FileExistsError:
    pass
else:
    os.chown(root, 0, group)
if action == 'settings' and root.stat().st_uid != 0:
    sys.exit('This gateway uses the settings signer. Pass --gateway-signer.')

def save(path, data):
    fd, temp = tempfile.mkstemp(dir=root)
    try:
        with os.fdopen(fd, 'wb') as stream:
            os.fchown(stream.fileno(), 0, group)
            os.fchmod(stream.fileno(), 0o640)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)

with (root / '.publish.lock').open('a') as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    raw = sys.stdin.buffer.readline(32769)
    if len(raw) > 32768:
        sys.exit('Manifest is too large')
    incoming = decode(json.loads(raw))
    path = root / (action + '.json')
    old = decode(json.loads(path.read_bytes())) if path.exists() else {}
    if action == 'settings':
        previous = old.get('revision', 0)
        if incoming['previous_revision'] != previous or incoming['revision'] <= previous:
            sys.exit('Settings have changed. Run the command again.')
    if action == 'release':
        data = sys.stdin.buffer.read(4194305)
        digest = hashlib.sha256(data).hexdigest()
        if len(data) > 4194304 or digest != incoming['sha256']:
            sys.exit('Unexpected APK size or digest')
        if incoming['version_code'] <= old.get('version_code', 0):
            if incoming['sha256'] == old.get('sha256'):
                sys.exit(0)
            sys.exit('Release version must increase')
        save(root / (digest + '.apk'), data)
    save(path, raw)
"""


def gateway(args, operation, data=None):
    cmd = ['pct', 'exec', str(args.ctid), '--']
    if operation == 'gateway-settings':
        cmd += ['/usr/sbin/runuser', '-u', 'zoomme-settings', '--', '/usr/bin/python3',
                '/opt/zoomme-gateway/settings_panel.py', 'publish']
    else:
        cmd += ['/usr/bin/python3', '-c', REMOTE, operation]
    return subprocess.run(
        ['ssh', '-T', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
         args.host, shlex.join(cmd)],
        input=data, stdout=subprocess.PIPE, check=True,
    ).stdout


def envelope(payload):
    data = json.dumps(payload, separators=(',', ':'), sort_keys=True).encode()
    signature = subprocess.run(
        ['openssl', 'dgst', '-sha256', '-sign', str(KEY)],
        input=data, stdout=subprocess.PIPE, check=True,
    ).stdout
    return json.dumps({
        'payload': base64.b64encode(data).decode(),
        'signature': base64.b64encode(signature).decode(),
    }).encode() + b'\n'


def minutes(text):
    if not re.fullmatch(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]', text):
        raise argparse.ArgumentTypeError('Podaj godzinę w formacie GG:MM.')
    hour, minute = map(int, text.split(':'))
    return 60 * hour + minute


def clock(value):
    return f'{value // 60:02}:{value % 60:02}'


def bounded(low, high):
    def parse(text):
        value = int(text)
        if not low <= value <= high:
            raise argparse.ArgumentTypeError(f'Wpisz liczbę od {low} do {high}.')
        return value
    return parse


def describe(data):
    settings = data.get('settings')
    release = data.get('release')
    if settings:
        if 'revision' in settings:
            print(f"Rewizja ustawień: {settings['revision']}")
        print(f"Harmonogram {'włączony' if settings['enabled'] else 'wyłączony'}, "
              f"{clock(settings['sleep'])}–{clock(settings['wake'])}")
        print(f"Kadrowanie {'całe zdjęcie' if settings['fit'] else 'wypełnij ekran'}")
        print(f"Zdjęcie co {settings['slides']} s, panel zamyka się po {settings['panel']} s")
    else:
        print('Ramka korzysta z ustawień lokalnych.')
    if release:
        print(f"APK dostępny do instalacji: {release['version_name']} ({release['version_code']})")


def get_release(apk):
    with apk.open('rb') as stream:
        data = stream.read(MAX_APK + 1)
    if len(data) > MAX_APK:
        raise ValueError('APK przekracza 4 MiB.')
    sdk = Path(os.environ.get('ANDROID_HOME', Path.home() / 'Library/Android/sdk'))
    tools = sdk / 'build-tools' / '33.0.2'
    java = Path(os.environ.get('JAVA_HOME', PROJECT / '.toolchain/jdk17/Contents/Home'))
    with tempfile.TemporaryDirectory() as directory:
        snapshot = Path(directory) / 'release.apk'
        snapshot.write_bytes(data)
        badging = subprocess.check_output([tools / 'aapt', 'dump', 'badging', snapshot], text=True)
        signing = subprocess.check_output(
            [tools / 'apksigner', 'verify', '--min-sdk-version', '17', '--print-certs', snapshot], text=True,
            env={**os.environ, 'JAVA_HOME': str(java)},
        )
    package = re.search(r"^package: name='([^']+)' versionCode='([0-9]+)' versionName='([^']+)'", badging, re.M)
    if package is None or package[1] != PACKAGE or not re.search(r"^sdkVersion:'(?:[0-9]|1[0-7])'$", badging, re.M):
        raise ValueError('APK musi należeć do Zoom.me Revival i obsługiwać Androida 4.2.')
    certificate = subprocess.check_output([
        java / 'bin/keytool', '-exportcert',
        '-keystore', PROJECT / '.toolchain/debug.keystore', '-alias', 'androiddebugkey', '-storepass', 'android',
    ])
    if re.findall(r'certificate SHA-256 digest: ([0-9a-f]+)', signing) != [hashlib.sha256(certificate).hexdigest()]:
        raise ValueError('APK musi mieć ten sam podpis co aktualnie zainstalowana aplikacja.')
    return {
        'purpose': 'zoomme-release-v1', 'version_code': int(package[2]), 'version_name': package[3],
        'sha256': hashlib.sha256(data).hexdigest(), 'size': len(data),
    }, data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', required=True, help='Proxmox SSH destination, e.g. root@pve.lan')
    parser.add_argument('--ctid', type=int, required=True)
    parser.add_argument('--gateway-signer', action='store_true', help='Use the LAN panel signer for settings')
    sub = parser.add_subparsers(dest='operation', required=True)
    sub.add_parser('status', help='pokaż ostatnio opublikowane ustawienia i APK')
    settings = sub.add_parser('settings', help='opublikuj wybrane ustawienia ramki')
    settings.add_argument('--schedule', choices=('on', 'off'))
    settings.add_argument('--sleep', type=minutes, metavar='GG:MM')
    settings.add_argument('--wake', type=minutes, metavar='GG:MM')
    settings.add_argument('--fit', choices=('whole', 'crop'))
    settings.add_argument('--slides', type=bounded(5, 120), metavar='SEKUNDY')
    settings.add_argument('--panel', type=bounded(10, 300), metavar='SEKUNDY')
    release = sub.add_parser('publish', help='zweryfikuj i udostępnij nowe APK')
    release.add_argument('apk', type=Path, nargs='?', default=PROJECT / 'app/build/launcher/zoomme-launcher.apk')
    args = parser.parse_args()
    if (args.operation == 'publish' or (args.operation == 'settings' and not args.gateway_signer)) and not KEY.is_file():
        parser.error('Generate a management key and build the launcher first. See docs/remote-management.md.')
    if args.operation == 'publish':
        payload, apk = get_release(args.apk)
        gateway(args, 'release', envelope(payload) + apk)
        print(f"APK {payload['version_name']} jest dostępny na ramce w menu Aktualizacje.")
        return
    status = json.loads(gateway(args, 'status'))
    if args.operation == 'settings':
        current = status.get('settings', {})
        changes = {key: getattr(args, key) for key in ('sleep', 'wake', 'slides', 'panel') if getattr(args, key) is not None}
        if args.schedule is not None:
            changes['enabled'] = args.schedule == 'on'
        if args.fit is not None:
            changes['fit'] = args.fit == 'whole'
        if not changes:
            settings.error('Podaj co najmniej jedno ustawienie do zmiany.')
        previous = current.get('revision', 0)
        payload = {**DEFAULTS, **current, **changes}
        if payload['enabled'] and payload['sleep'] == payload['wake']:
            settings.error('Godziny wygaszenia i pobudki muszą się różnić.')
        if args.gateway_signer:
            body = {'previous_revision': str(previous), 'settings': {key: payload[key] for key in DEFAULTS}}
            published = json.loads(gateway(args, 'gateway-settings', json.dumps(body).encode()))
            payload = {**published['settings'], 'revision': published['revision']}
        else:
            payload.update(purpose='zoomme-settings-v1', previous_revision=previous,
                           revision=max(time.time_ns() // 1000000, previous + 1))
            gateway(args, 'settings', envelope(payload))
        status['settings'] = payload
        print('Ustawienia opublikowane.')
    describe(status)


if __name__ == '__main__':
    try:
        main()
    except subprocess.CalledProcessError as error:
        sys.exit(f'Polecenie {Path(error.cmd[0]).name} zakończyło się błędem ({error.returncode}).')
    except (OSError, ValueError) as error:
        sys.exit(f'Błąd: {error}')
