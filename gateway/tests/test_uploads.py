import hashlib
import io
import multiprocessing
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import unittest
import uuid
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def picture(format='PNG', size=(160, 90), color='blue', **kw):
    with io.BytesIO() as data:
        Image.new('RGB', size, color).save(data, format=format, **kw)
        return data.getvalue()


def item(data, name='test.png', kind='image/png'):
    return {'size': len(data), 'name': name, 'type': kind}


def pause_at_db_sync(path, root, ready):
    import uploads
    original = uploads.sync_path

    def sync(target):
        if target == root / 'catalog.sqlite3':
            ready.send(True)
            ready.recv()
        original(target)

    with patch.object(uploads, 'sync_path', sync):
        data = picture(color='red')
        path.upload([item(data), item(data)], io.BytesIO(data + data))


class UploadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_preview_publication_and_identical_input(self):
        from uploads import UploadCatalog
        catalog = UploadCatalog(self.root)
        original = picture(size=(2000, 1000))
        files = [{'name': 'oryginał.png', 'size': len(original), 'type': 'image/png'}]
        results = catalog.upload(files, io.BytesIO(original))
        self.assertEqual(results[0]['status'], 'published')
        entry, = catalog.entries()
        self.assertEqual(entry['sha256'], hashlib.sha256(original).hexdigest())
        self.assertEqual(str(uuid.UUID(entry['id'])), entry['id'])
        preview = catalog.read(entry['id'])
        self.assertIn(b'\xff\xc0', preview)  # SOF0, baseline DCT
        with Image.open(io.BytesIO(preview)) as img:
            self.assertEqual((img.format, img.mode, img.size), ('JPEG', 'RGB', (1920, 960)))
            img.load()
        files[0]['name'] = 'inna nazwa.png'
        self.assertEqual(catalog.upload(files, io.BytesIO(original)), [{'status': 'duplicate', 'id': entry['id']}])
        self.assertEqual(UploadCatalog(self.root).entries(), [entry])
        self.assertEqual(list((self.root / 'staging').iterdir()), [])

    def test_unix_admin_requires_exact_origin_and_marker(self):
        from upload_panel import UploadServer, upload_handler
        from uploads import UploadCatalog
        from test_settings_panel import UnixClient, exchange
        catalog = UploadCatalog(self.root)
        sock = self.root / 'tests.sock'
        host = 'panel.example.test:8443'
        with UploadServer(str(sock), upload_handler(catalog, host)) as server:
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            self.addCleanup(thread.join)
            try:
                def get(headers):
                    return exchange(UnixClient(sock), 'GET', '/api/uploads', headers)[0]
                base = {'Host': host, 'X-Zoomme-Photos': '1'}
                self.assertEqual(get(base), 200)
                self.assertEqual(get({'Host': host}), 403)
                self.assertEqual(get({**base, 'Origin': 'https://other.example.test'}), 403)
                self.assertEqual(get({**base, 'Host': 'other.example.test'}), 403)
                original = picture(size=(1024, 600))
                photo, = catalog.upload([item(original)], io.BytesIO(original))
                photo_id = photo['id']
                route = '/api/uploads/' + photo_id
                code, jpeg, headers = exchange(UnixClient(sock), 'GET', route, base)
                self.assertEqual(code, 200)
                self.assertEqual(jpeg, catalog.read(photo_id))
                self.assertEqual(headers['Content-Type'], 'image/jpeg')
                self.assertEqual(headers['Cache-Control'], 'no-store')
                self.assertEqual(headers['X-Content-Type-Options'], 'nosniff')
                thumb_route = route + '?size=thumbnail'
                status, small, thumb_headers = exchange(UnixClient(sock), 'GET', thumb_route, base)
                self.assertEqual((status, thumb_headers['Content-Type']), (200, 'image/jpeg'))
                self.assertLess(len(small), len(jpeg))
                with Image.open(io.BytesIO(small)) as decoded:
                    self.assertEqual(decoded.size, (192, 113))
                self.assertEqual(exchange(UnixClient(sock), 'GET', thumb_route, {'Host': host})[0], 403)
                self.assertEqual(exchange(UnixClient(sock), 'GET', route + '?other=yes', base)[0], 404)
                self.assertEqual(exchange(UnixClient(sock), 'DELETE', thumb_route, {**base, 'Origin': 'https://' + host})[0], 405)
                self.assertEqual(exchange(UnixClient(sock), 'GET', route, {'Host': host})[0], 403)
                self.assertEqual(exchange(UnixClient(sock), 'GET', route, {**base, 'Sec-Fetch-Site': 'cross-site'})[0], 403)
                self.assertEqual(exchange(UnixClient(sock), 'GET', route, {**base, 'Origin': 'https://other.example.test'})[0], 403)
                self.assertEqual(exchange(UnixClient(sock), 'DELETE', route, {**base, 'Origin': 'https://' + host})[0], 200)
                self.assertEqual(exchange(UnixClient(sock), 'GET', route, base)[0], 404)
            finally:
                server.shutdown()

    def test_bad_format_crc_truncation_and_pixels_do_not_publish(self):
        from uploads import UploadCatalog
        catalog = UploadCatalog(self.root)
        oversized = picture(size=(6001, 4000))
        corrupt = bytearray(picture())
        start = corrupt.index(b'IDAT')
        length = int.from_bytes(corrupt[start - 4:start], 'big')
        corrupt[start + 4 + length] ^= 1  # Valid pixels but an invalid PNG checksum.
        files = [picture('GIF'), picture('JPEG')[:-8], oversized, bytes(corrupt), picture()]
        kinds = ['image/png', 'image/jpeg', 'image/png', 'image/png', 'image/png']
        results = catalog.upload([item(f, kind=k) for f, k in zip(files, kinds)], io.BytesIO(b''.join(files)))
        self.assertEqual([r.get('error', r['status']) for r in results],
                         ['invalid_image', 'invalid_image', 'too_many_pixels', 'invalid_image', 'published'])
        self.assertEqual(len(catalog.entries()), 1)

    def test_animated_png_is_rejected_without_publication(self):
        from uploads import UploadCatalog
        catalog = UploadCatalog(self.root)
        with Image.new('RGB', (16, 16), 'red') as first, Image.new('RGB', (16, 16), 'blue') as second:
            with io.BytesIO() as data:
                first.save(data, format='PNG', save_all=True, append_images=[second], duration=100)
                animated = data.getvalue()
        with Image.open(io.BytesIO(animated)) as image:
            self.assertEqual(image.n_frames, 2)
        results = catalog.upload([item(animated)], io.BytesIO(animated))
        self.assertEqual(results, [{'status': 'rejected', 'error': 'multiple_frames'}])
        self.assertEqual(catalog.entries(), [])

    def test_exif_rotation_alpha_and_preview_bounds(self):
        from uploads import UploadCatalog, PREVIEW_MAX
        catalog = UploadCatalog(self.root)
        exif = Image.Exif()
        exif[274], exif[270] = 6, 'private input metadata'
        original = picture('JPEG', size=(2200, 1000), exif=exif)
        with io.BytesIO() as data:
            Image.new('RGBA', (120, 80), (255, 0, 0, 0)).save(data, 'PNG', exif=exif)
            alpha = data.getvalue()
        results = catalog.upload([item(original, 'a.jpg', 'image/jpeg'), item(alpha)], io.BytesIO(original + alpha))
        for result, size in zip(results, [(491, 1080), (80, 120)]):
            data = catalog.read(result['id'])
            self.assertLessEqual(len(data), PREVIEW_MAX)
            self.assertIn(b'\xff\xc0', data)
            self.assertNotIn(b'private input metadata', data)
            with Image.open(io.BytesIO(data)) as decoded:
                self.assertEqual(decoded.size, size)
                self.assertFalse(decoded.getexif())
                if size == (80, 120):
                    self.assertEqual(decoded.getpixel((0, 0)), (255, 255, 255))

    def test_batch_byte_count_staging_and_free_space_gates(self):
        from uploads import BATCH_MAX, FILE_MAX, FREE_MIN, UploadCatalog, UploadError
        catalog = UploadCatalog(self.root)
        original = picture()
        for files in [[item(original)] * 21, [dict(item(original), size=BATCH_MAX + 1)]]:
            with self.assertRaisesRegex(UploadError, 'batch_too_large'):
                catalog.upload(files, io.BytesIO())
        with patch('uploads.STAGING_MAX', len(original) - 1), self.assertRaisesRegex(UploadError, 'staging_full'):
            catalog.upload([item(original)], io.BytesIO(original))
        with patch('uploads.shutil.disk_usage', return_value=shutil._ntuple_diskusage(0, 0, FREE_MIN)):
            with self.assertRaisesRegex(UploadError, 'disk_full'):
                catalog.upload([item(original)], io.BytesIO(original))
        self.assertEqual(catalog.entries(), [])
        full = original.ljust(FILE_MAX + 1, b'\0')
        results = catalog.upload([item(full), item(original)], io.BytesIO(full + original))
        self.assertEqual(results[0], {'status': 'rejected', 'error': 'file_too_large'})
        self.assertEqual(results[1]['status'], 'published')

    def test_concurrent_writer_cannot_overbook_last_slot_or_stage(self):
        from uploads import UploadCatalog, UploadError
        catalog = UploadCatalog(self.root)
        staged = threading.Event()
        resume = threading.Event()
        data = picture()
        other = picture(color='red')
        result = []

        class HeldBody:
            def read(self, length):
                staged.set()
                if not resume.wait(4):
                    raise TimeoutError()
                return data

        with patch('uploads.COUNT_MAX', 1):
            t = threading.Thread(target=lambda: result.extend(catalog.upload([item(data)], HeldBody())))
            t.start()
            try:
                self.assertTrue(staged.wait(4))
                self.assertEqual(catalog.entries(), [])
                with self.assertRaisesRegex(UploadError, 'busy'):
                    catalog.upload([item(other)], io.BytesIO(other))
                self.assertEqual(len(list(catalog.staging.iterdir())), 1)
            finally:
                resume.set()
                t.join(4)
            self.assertEqual(result[0]['status'], 'published')
            self.assertEqual(catalog.upload([item(other)], io.BytesIO(other)), [{'status': 'rejected', 'error': 'library_full'}])
        self.assertEqual(len(catalog.entries()), 1)

    def test_library_bytes_delete_backup_restore_and_reupload(self):
        from uploads import UploadCatalog
        root = self.root / 'live'
        root.mkdir()
        catalog = UploadCatalog(root)
        data = picture()
        self.assertEqual(catalog.upload([item(data)], io.BytesIO(data))[0]['status'], 'published')
        entry, = catalog.entries()
        with patch('uploads.LIBRARY_MAX', entry['size']):
            red = picture(color='red')
            self.assertEqual(catalog.upload([item(red)], io.BytesIO(red)), [{'status': 'rejected', 'error': 'library_full'}])
        restored = UploadCatalog(shutil.copytree(root, self.root / 'restore'))
        self.assertEqual(restored.entries(), [entry])
        self.assertEqual(restored.read(entry['id']), catalog.read(entry['id']))
        self.assertFalse(catalog.delete(str(uuid.uuid4())))
        self.assertTrue(catalog.delete(entry['id']))
        self.assertIsNone(catalog.read(entry['id']))
        self.assertNotEqual(catalog.upload([item(data)], io.BytesIO(data))[0]['id'], entry['id'])

    def test_interrupted_body_and_io_error_gate_visibility_until_recovery(self):
        from uploads import UploadCatalog, UploadError, UploadReader, sync_path
        catalog = UploadCatalog(self.root)
        blue, red = picture(), picture(color='red')
        with self.assertRaisesRegex(UploadError, 'incomplete_body'):
            catalog.upload([item(blue), item(red)], io.BytesIO(blue + red[:-1]))
        self.assertEqual(catalog.entries(), [])
        self.assertEqual(list(catalog.staging.iterdir()), [])

        def fail_db_sync(path):
            if path == catalog.database:
                raise OSError('synthetic I/O failure')
            sync_path(path)

        with patch('uploads.sync_path', side_effect=fail_db_sync):
            with self.assertRaises(OSError):
                catalog.upload([item(blue)], io.BytesIO(blue))
            with self.assertRaises(OSError):
                UploadReader(self.root).entries()
        catalog.recover_if_needed()
        self.assertEqual(catalog.upload([item(blue)], io.BytesIO(blue))[0]['status'], 'duplicate')
        self.assertEqual(list(catalog.staging.iterdir()), [])

    @unittest.skipUnless(os.name == 'posix', 'Unix catalog and worker restart')
    def test_killed_writer_leaves_only_complete_rows_after_restart(self):
        from uploads import UploadCatalog, UploadReader
        catalog = UploadCatalog(self.root)
        context = multiprocessing.get_context('fork')
        parent, child = context.Pipe()
        proc = context.Process(target=pause_at_db_sync, args=(catalog, self.root, child))
        proc.start()
        try:
            self.assertTrue(parent.poll(6))
            self.assertTrue(parent.recv())
        finally:
            proc.kill()
            proc.join(5)
            parent.close()
            child.close()
        self.assertTrue(list(catalog.staging.iterdir()))
        with self.assertRaises(OSError):
            UploadReader(self.root).entries()
        restarted = UploadCatalog(self.root)
        self.assertEqual(len(restarted.entries()), 1)
        self.assertEqual(list(restarted.staging.iterdir()), [])
