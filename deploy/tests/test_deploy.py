from contextlib import closing, contextmanager
import hashlib
import importlib.machinery
import importlib.util
import io
import json
from pathlib import Path
import os
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / 'zoomme-deploy'


@contextmanager
def connection(path):
    with closing(sqlite3.connect(path)) as conn, conn:
        yield conn


def load():
    if not SCRIPT.is_file():
        raise AssertionError('missing operator entry point deploy/zoomme-deploy')
    loader = importlib.machinery.SourceFileLoader('zoomme_deploy', str(SCRIPT))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def bundle(entries):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode='w:gz') as archive:
        for name, body in entries:
            info = tarfile.TarInfo(name)
            if body is None:
                info.type = tarfile.SYMTYPE
                info.linkname = '/etc/shadow'
                archive.addfile(info)
            else:
                info.size = len(body)
                archive.addfile(info, io.BytesIO(body))
    return buf.getvalue()


class ReleaseTest(unittest.TestCase):
    def test_exact_release_allowlist_and_digest(self):
        deploy = load()
        entries = [(name, b'# fixture\n') for name in deploy.FILES]
        good = bundle(entries)
        checked = deploy.release(good, hashlib.sha256(good).hexdigest())
        self.assertEqual(checked, dict(entries))
        with self.assertRaises(deploy.Refused):
            deploy.release(good, '0' * 64)
        for bad in [entries[:-1], entries + entries[:1], entries + [('../bad', b'x')],
                    entries + [('gateway/config.json', b'secret')], [(entries[0][0], None)] + entries[1:]]:
            raw = bundle(bad)
            with self.subTest(bad=bad[-1][0]), self.assertRaises(deploy.Refused):
                deploy.release(raw, hashlib.sha256(raw).hexdigest())

    def test_ct_hostname_mismatch_prevents_transfer(self):
        d = load()
        opts = SimpleNamespace(node='test-node', ct_hostname='zoomme-gateway-test', ctid='109',
                               ip='192.168.10.109', machine_id='a' * 32, sha256='b' * 64)
        results = [SimpleNamespace(stdout=b'pve-manager/fixture\n'),
                   SimpleNamespace(stdout=b'hostname: zoomme-gateway\nostype: debian\nunprivileged: 1\n')]
        with patch.object(d.os, 'geteuid', return_value=0), patch.object(d.socket, 'gethostname', return_value=opts.node), \
             patch.object(d, 'run', side_effect=results) as run, patch.object(d.subprocess, 'run') as transfer:
            with self.assertRaisesRegex(d.Refused, 'expected a dedicated'):
                d.host(opts)
        run.assert_called_with('pct', 'config', '109', '--current', '1')
        transfer.assert_not_called()

    def test_bootstrap_refuses_wrong_tls_san(self):
        d = load()
        with tempfile.TemporaryDirectory() as tmp:
            d.SEED = Path(tmp)
            self.exercise_bootstrap(d)

    def exercise_bootstrap(self, d):
        seed = d.SEED
        (seed / 'panel.json').write_text('{"authority":"panel.test","allow":["192.168.10.109/32"]}')
        config = seed / 'config.json'
        config.write_text(json.dumps(dict(immich_url='http://immich.test', album='fixture',
                                         immich_api_key='example', frame_token='x' * 32)))
        config.chmod(0o600)
        # Fresh provisioning validates both private keys; the synthetic TLS cert has its own key.
        for key in ('tls-key.pem', 'signer-key.pem'):
            subprocess.run(['openssl', 'genpkey', '-algorithm', 'RSA', '-pkeyopt', 'rsa_keygen_bits:2048',
                            '-out', key], cwd=seed, check=True, capture_output=True)
            (seed / key).chmod(0o600)
        subprocess.run(['openssl', 'pkey', '-in', 'signer-key.pem', '-pubout', '-out', 'trusted.pem'],
                       cwd=seed, check=True, capture_output=True)
        opts = SimpleNamespace(ip='192.168.10.109')
        files = {d.TEMPLATE: (SCRIPT.parents[1] / d.TEMPLATE).read_bytes()}
        for name in ('panel.test', 'wrong.test'):
            subprocess.run(['openssl', 'req', '-new', '-x509', '-days', '1', '-subj', '/CN=panel.test',
                            '-addext', f'subjectAltName=DNS:{name}', '-key', 'tls-key.pem',
                            '-out', 'fullchain.pem'], cwd=seed, check=True, capture_output=True)
            (seed / 'ca.pem').write_bytes((seed / 'fullchain.pem').read_bytes())
            if name == 'panel.test':
                config_bytes, authority = d.fresh_inputs(opts, files)
                self.assertEqual(authority, 'panel.test')
                self.assertIn(b'allow 192.168.10.109/32;', config_bytes)
            else:
                with self.assertRaisesRegex(d.Refused, 'openssl verify'):
                    d.fresh_inputs(opts, files)


class RolloutTest(unittest.TestCase):
    def setUp(self):
        self.deploy = load()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        d = self.deploy
        d.VAR = self.root
        d.DEPLOY = self.root / 'rollout'
        d.DEPLOY.mkdir()
        d.UPLOADS = self.root / 'uploads'
        d.UPLOADS.mkdir()
        self.code = self.root / 'server.py'
        self.code.write_bytes(b'old code')
        self.settings = self.root / 'settings.json'
        self.settings.write_bytes(b'revision 10')
        self.visibility = d.UPLOADS / '.visibility'
        self.visibility.touch()
        self.db = d.UPLOADS / 'catalog.sqlite3'
        with connection(self.db) as conn:
            conn.execute('CREATE TABLE photos (id TEXT)')
            conn.execute("INSERT INTO photos VALUES ('old-uuid')")
        d.FILES = {'server.py': self.code}
        self.paths = [self.code, self.settings, self.db, self.visibility]
        self.opts = SimpleNamespace(operation='upgrade', sha256='candidate')

    def state(self):
        return json.loads((self.deploy.DEPLOY / 'state.json').read_text())

    def test_failed_upgrade_restores_only_code_and_retains_newer_writes(self):
        d = self.deploy
        d.SYSTEMD = self.root / 'systemd'
        d.CHECKING = self.root / 'checking-in-run'
        unit = d.SYSTEMD / 'zoomme-gateway.service'
        unit.parent.mkdir()
        original = (SCRIPT.parent / unit.name).read_bytes()
        unit.write_bytes(original)
        d.FILES[unit.name] = unit
        files = {'server.py': b'new code', unit.name: original.replace(b'--port 8787', b'--port 8877')}
        loaded = running = None
        starts = []

        def system(*args):
            nonlocal loaded, running
            if args == ('daemon-reload',):
                loaded = unit.read_bytes()
            elif args[0] == 'start' and unit.name in args[1:]:
                running = loaded
                starts.append(running)
                self.assertTrue(d.CHECKING.exists())
                guard = unit.parent / (unit.name + '.d') / '99-zoomme-deploy-guard.conf'
                self.assertIn(str(d.CHECKING), guard.read_text())

        def check_runtime(*args, **kwargs):
            if b'--port 8787' not in running:
                self.settings.write_bytes(b'revision 11')
                with connection(self.db) as conn:
                    conn.execute("INSERT INTO photos VALUES ('new-uuid')")
                raise d.Refused('frame API unreachable on port 8787')

        real = d.run
        def run(*args, **kw):
            return None if args[0] == 'nginx' else real(*args, **kw)
        with patch.object(d, 'system', system), patch.object(d, 'run', run), \
             patch.object(d, 'check_runtime', check_runtime), patch.object(d, 'wait_for', lambda probe, _: probe()):
            with self.assertRaisesRegex(d.Refused, 'frame API unreachable on port 8787'):
                d.transaction(self.opts, files, {'current': 'prior'}, 'panel.test', [*self.paths, unit], None)
        self.assertEqual(starts, [files[unit.name], original])
        self.assertEqual(self.state()['current'], 'prior')
        self.assertEqual(self.state()['phase'], 'ready')
        self.assertEqual(unit.read_bytes(), original)
        self.assertEqual(self.code.read_bytes(), b'old code')
        self.assertEqual(self.settings.read_bytes(), b'revision 11')
        saved = d.DEPLOY / self.state()['backup'] / 'previous' / self.db.relative_to('/')
        with connection(saved) as conn:
            self.assertEqual(conn.execute('SELECT id FROM photos').fetchall(), [('old-uuid',)])
        with connection(self.db) as conn:
            self.assertEqual(conn.execute('SELECT id FROM photos').fetchall(), [('old-uuid',), ('new-uuid',)])

    def test_restart_after_hard_interruption_uses_durable_journal(self):
        d = self.deploy
        with patch.object(d, 'start', side_effect=SystemExit), patch.object(d, 'stop'), patch.object(d, 'guard'):
            with self.assertRaises(SystemExit):
                d.transaction(self.opts, {'server.py': b'new code'}, {'current': 'prior'}, 'panel.test', self.paths, None)
        self.assertEqual(self.state()['phase'], 'checking')
        self.assertEqual(self.code.read_bytes(), b'new code')
        d = self.deploy
        with patch.object(d, 'start'), patch.object(d, 'stop'), patch.object(d, 'guard'):
            d.recover(self.opts, self.state())
        self.assertEqual(self.code.read_bytes(), b'old code')
        self.assertEqual(self.state()['phase'], 'ready')

    def test_insufficient_space_and_dirty_catalog_refuse_backup(self):
        d = self.deploy
        with patch.object(d, 'available', return_value=0), self.assertRaisesRegex(d.Refused, 'insufficient backup'):
            d.backup(self.root / 'backup', self.paths)
        self.visibility.write_bytes(b'dirty')
        with self.assertRaisesRegex(d.Refused, 'needs recovery'):
            d.backup(self.root / 'backup', self.paths)
        self.assertFalse((self.root / 'backup').exists())

    def test_target_lock_requires_no_file_creation(self):
        d = self.deploy
        before = set(self.root.iterdir())
        with d.target_lock(), self.assertRaisesRegex(d.Refused, 'holds the container lock'):
            with d.target_lock():
                self.fail('accepted parallel rollout')
        self.assertEqual(set(self.root.iterdir()), before)

    def test_adopt_dry_run_never_touches_files_services_or_http(self):
        d = self.deploy
        d.DEPLOY.rmdir()
        opts = SimpleNamespace(operation='adopt', sha256='candidate', ctid='109', ip='192.168.10.109', dry_run=True)
        result = SimpleNamespace(stdout=b'fixture\n', stderr=b'fixture\n')
        with patch.dict(sys.modules, PIL=SimpleNamespace(__version__='fixture')), patch.object(d, 'identity'), \
             patch.object(d.shutil, 'which', return_value='/fixture'), patch.object(d, 'run', return_value=result) as run, \
             patch.object(d, 'existing', return_value=('panel.test', [])), patch.object(d, 'system') as system, \
             patch.object(d, 'check_runtime') as http, patch.object(d, 'transaction') as apply:
            before = {p: p.read_bytes() for p in self.root.iterdir() if p.is_file()}
            original_umask = os.umask(0o077)
            try:
                d.container(opts, {'server.py': b'candidate'})
            finally:
                os.umask(original_umask)
        self.assertFalse(d.DEPLOY.exists())
        self.assertEqual({p: p.read_bytes() for p in before}, before)
        self.assertTrue(all(call.args[0] == 'is-enabled' for call in system.call_args_list))
        self.assertEqual([call.args for call in run.call_args_list], [('systemctl', '--version'), ('nginx', '-v')])
        http.assert_not_called()
        apply.assert_not_called()

    def test_checking_keeps_boot_guards_until_success_is_durable(self):
        d = self.deploy
        d.SYSTEMD = self.root / 'systemd'
        d.CHECKING = self.root / 'checking-in-run'
        guard = d.SYSTEMD / 'nginx.service.d' / '99-zoomme-deploy-guard.conf'

        def guarded_runtime(*args, **kwargs):
            self.assertTrue(d.CHECKING.exists(), 'allow manual service starts only for the current boot')
            self.assertIn(str(d.CHECKING), guard.read_text(), 'persistent reboot guard must still exist')
            self.assertEqual(self.state()['phase'], 'checking')

        def system(*args):
            if args == ('daemon-reload',) and not guard.exists():
                self.assertEqual(self.state()['phase'], 'verified')

        real = d.run
        def run(*args, **kw):
            return None if args[0] == 'nginx' else real(*args, **kw)
        with patch.object(d, 'system', system), patch.object(d, 'stop'), patch.object(d, 'run', run), \
             patch.object(d, 'check_runtime', guarded_runtime):
            d.transaction(self.opts, {'server.py': b'new code'}, {'current': 'prior'}, 'panel.test', self.paths, None)
        self.assertFalse(guard.exists())
        self.assertFalse(d.CHECKING.exists())
        self.assertEqual(self.state()['phase'], 'ready')
