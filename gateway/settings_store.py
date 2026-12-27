"""Validated, signed settings publication shared by the LAN panel and CLI."""

import base64
import fcntl
import json
import os
import re
import subprocess
import tempfile
import time

PURPOSE = 'zoomme-settings-v1'
DEFAULTS = {'enabled': True, 'sleep': 1380, 'wake': 420, 'fit': True, 'slides': 20, 'panel': 30}
RANGES = {'sleep': (0, 1439), 'wake': (0, 1439), 'slides': (5, 120), 'panel': (10, 300)}
LIMIT = 32768
MAX_REVISION = 2**63 - 1


class InvalidSettings(ValueError):
    def __init__(self, field):
        self.field = field


class Conflict(Exception):
    def __init__(self, current):
        self.current = current


class DurabilityUnknown(Exception):
    """The rename completed but the directory could not be synced."""


def strict_json(raw):
    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError('Duplicate JSON member')
        return obj

    def reject_constant(value):
        raise ValueError('Invalid JSON constant')

    return json.loads(raw.decode('utf-8'), object_pairs_hook=unique, parse_constant=reject_constant)


def validate(settings):
    if not isinstance(settings, dict) or settings.keys() != DEFAULTS.keys():
        raise InvalidSettings('settings')
    for key in ('enabled', 'fit'):
        if type(settings[key]) is not bool:
            raise InvalidSettings(key)
    for key, (low, high) in RANGES.items():
        if type(settings[key]) is not int or not low <= settings[key] <= high:
            raise InvalidSettings(key)
    if settings['enabled'] and settings['sleep'] == settings['wake']:
        raise InvalidSettings('wake')


def parse_submission(body):
    if not isinstance(body, dict) or body.keys() != {'settings', 'previous_revision'}:
        raise InvalidSettings('settings')
    previous = body['previous_revision']
    if (not isinstance(previous, str) or not re.fullmatch(r'0|[1-9][0-9]{0,18}', previous)
            or int(previous) > MAX_REVISION):
        raise InvalidSettings('previous_revision')
    validate(body['settings'])
    return int(previous), body['settings']


def openssl(args, payload):
    return subprocess.run(['openssl', 'dgst', '-sha256', *args, '-sigopt', 'rsa_padding_mode:pkcs1'],
                          input=payload, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          check=True, timeout=5).stdout


class SettingsStore:
    def __init__(self, directory, key, public_key):
        self.directory = directory
        self.path = directory / 'settings.json'
        self.key = key
        self.public_key = public_key

    def verify(self, payload, signature):
        with tempfile.NamedTemporaryFile() as temp:
            temp.write(signature)
            temp.flush()
            openssl(['-verify', self.public_key, '-signature', temp.name], payload)

    def read(self):
        try:
            with self.path.open('rb') as stream:
                raw = stream.read(LIMIT + 1)
        except FileNotFoundError:
            # Missing directory or dangling symlink is an error, not a first publication.
            if not self.directory.is_dir() or self.path.is_symlink():
                raise
            return {'revision': '0', 'settings': DEFAULTS.copy()}
        if len(raw) > LIMIT:
            raise ValueError('Settings envelope too large')
        envelope = strict_json(raw)
        if not isinstance(envelope, dict) or envelope.keys() != {'payload', 'signature'}:
            raise ValueError('Invalid settings envelope')
        if not all(isinstance(value, str) for value in envelope.values()):
            raise ValueError('Invalid settings encoding')
        payload = base64.b64decode(envelope['payload'], validate=True)
        self.verify(payload, base64.b64decode(envelope['signature'], validate=True))
        manifest = strict_json(payload)
        if (not isinstance(manifest, dict) or manifest.keys() != DEFAULTS.keys() |
                {'purpose', 'revision', 'previous_revision'} or manifest['purpose'] != PURPOSE):
            raise ValueError('Invalid settings manifest')
        revision, previous = manifest['revision'], manifest['previous_revision']
        if type(revision) is not int or type(previous) is not int or not 0 <= previous < revision <= MAX_REVISION:
            raise ValueError('Invalid settings revision')
        settings = {key: manifest[key] for key in DEFAULTS}
        try:
            validate(settings)
        except InvalidSettings as exc:
            raise ValueError('Invalid published settings') from exc
        return {'revision': str(revision), 'settings': settings}

    def publish(self, body):
        previous, settings = parse_submission(body)
        fd = os.open(self.directory / '.publish.lock', os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'wb') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            current = self.read()
            if previous != int(current['revision']):
                raise Conflict(current)
            revision = max(time.time_ns() // 1000000, previous + 1)
            if revision > MAX_REVISION:
                raise ValueError('Settings revision exhausted')
            payload = json.dumps({**settings, 'purpose': PURPOSE, 'revision': revision,
                                  'previous_revision': previous}, separators=(',', ':'), sort_keys=True).encode()
            signature = openssl(['-sign', self.key, '-passin', 'pass:'], payload)
            self.verify(payload, signature)
            envelope = {name: base64.b64encode(value).decode() for name, value in
                        [('payload', payload), ('signature', signature)]}
            self.replace((json.dumps(envelope) + '\n').encode())
            return {'revision': str(revision), 'settings': settings}

    def replace(self, data):
        directory = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            with tempfile.NamedTemporaryFile(dir=self.directory, delete=False) as stream:
                temp = stream.name
                try:
                    os.fchmod(stream.fileno(), 0o640)
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
                    os.replace(temp, self.path)
                finally:
                    if os.path.exists(temp):
                        os.unlink(temp)
            try:
                os.fsync(directory)
            except OSError as exc:
                raise DurabilityUnknown from exc
        finally:
            os.close(directory)
