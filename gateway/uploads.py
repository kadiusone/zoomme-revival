"""Upload storage and a dependency-free, read-only view for the frame server."""
from contextlib import closing, contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import time
import uuid

MIB = 1024 * 1024
FILE_MAX = 12 * MIB
BATCH_MAX = STAGING_MAX = 64 * MIB
FILES_MAX = 20
COUNT_MAX = 500
LIBRARY_MAX = 1024 * MIB
FREE_MIN = 512 * MIB
PIXELS_MAX = 24_000_000
PREVIEW_MAX = 2_000_000
PREVIEW_SIZE = (1920, 1080)
# Covers the transaction's B-tree/index pages, filesystem allocation and small journals.
TRANSACTION_PAD = 4 * MIB
MANIFEST_MAX = 24 * 1024
CONTENT_TYPE = 'application/vnd.zoomme.photo-batch'
SOURCE_TYPES = {'image/jpeg': 'JPEG', 'image/png': 'PNG'}


class UploadError(ValueError):
    def __init__(self, status, code):
        super().__init__(code)
        self.status, self.code = status, code


def sync_path(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class UploadReader:
    def __init__(self, root):
        self.root = root
        self.database = root / 'catalog.sqlite3'
        self.visibility = root / '.visibility'

    def connect(self, readonly):
        if readonly:
            return sqlite3.connect(self.database.as_uri() + '?mode=ro', uri=True, timeout=2)
        db = sqlite3.connect(self.database, timeout=2)
        db.execute('PRAGMA journal_mode=DELETE')
        db.execute('PRAGMA synchronous=EXTRA')
        db.execute('PRAGMA secure_delete=ON')
        return db

    @contextmanager
    def readable(self):
        with self.visibility.open('rb') as guard:
            fcntl.flock(guard, fcntl.LOCK_SH)
            if guard.read(1):
                raise OSError('Upload catalog needs storage recovery')
            with closing(self.connect(True)) as db:
                yield db

    def entries(self):
        with self.readable() as db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute('SELECT id, sha256, name, size FROM photos ORDER BY seq')]

    def read(self, photo_id):
        with self.readable() as db:
            row = db.execute('SELECT jpeg FROM photos WHERE id = ?', (photo_id,)).fetchone()
            return row[0] if row is not None else None


class UploadCatalog(UploadReader):
    def __init__(self, root):
        super().__init__(root.resolve())
        self.staging = self.root / 'staging'
        self.staging.mkdir(mode=0o700, exist_ok=True)
        if self.staging.stat().st_dev != self.root.stat().st_dev:
            raise OSError('Staging and catalog must be on the same filesystem')
        with self.writer():
            if not self.database.exists():
                self.require_space(TRANSACTION_PAD)
            self.visibility.touch(exist_ok=True)
            sync_path(self.root)
            with self.change() as db:
                db.execute('''CREATE TABLE IF NOT EXISTS photos (
                    seq INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE,
                    sha256 TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
                    size INTEGER NOT NULL, jpeg BLOB NOT NULL)''')
            self.clean_staging()

    def clean_staging(self):
        # Also sweep before reserving a new batch, in case the previous cleanup failed.
        for path in self.staging.glob('batch-*'):
            shutil.rmtree(path)
        sync_path(self.staging)

    @contextmanager
    def reserve_staging(self, total, files):
        with self.writer():
            self.clean_staging()
            self.require_space(total + 4096 * (2 + files))
            with tempfile.TemporaryDirectory(prefix='batch-', dir=self.staging) as stage:
                yield Path(stage)

    @contextmanager
    def writer(self):
        with (self.root / '.writer').open('ab') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise UploadError(409, 'busy') from exc
            yield

    @contextmanager
    def change(self):
        # SQLite's journal recovers a crash. The marker additionally gates readers
        # across failures where commit/directory sync returned an uncertain outcome.
        with self.visibility.open('r+b', buffering=0) as guard:
            fcntl.flock(guard, fcntl.LOCK_EX)
            guard.write(b'!')
            os.fsync(guard.fileno())
            with closing(self.connect(False)) as db, db:
                db.execute('BEGIN IMMEDIATE')
                yield db
            sync_path(self.database)
            sync_path(self.root)
            guard.truncate(0)
            os.fsync(guard.fileno())

    def recover_if_needed(self):
        if self.visibility.stat().st_size:
            with self.writer(), self.change() as db:
                db.execute('SELECT seq FROM photos LIMIT 1').fetchone()

    def require_space(self, extra):
        if shutil.disk_usage(self.root).free < FREE_MIN + extra:
            raise UploadError(507, 'disk_full')

    def delete(self, photo_id):
        with self.writer():
            with self.readable() as db:
                row = db.execute('SELECT size FROM photos WHERE id = ?', (photo_id,)).fetchone()
            if row is None:
                return False
            self.require_space(row[0] + TRANSACTION_PAD)
            with self.change() as db:
                return db.execute('DELETE FROM photos WHERE id = ?', (photo_id,)).rowcount == 1

    def upload(self, files, stream):
        plan = batch_plan(files)
        total = sum(entry['size'] for entry in plan if entry['error'] is None)
        if total > STAGING_MAX:
            raise UploadError(507, 'staging_full')
        deadline = time.monotonic() + 120
        with self.reserve_staging(total, len(plan)) as stage:
            pending = []
            # Receive the complete, bounded request before any file can be published.
            for i, entry in enumerate(plan):
                if entry['error']:
                    discard(stream, entry['size'], deadline)
                    pending.append((entry, None, None))
                    continue
                path = stage / str(i)
                digest = hashlib.sha256()
                with path.open('xb') as out:
                    for block in chunks(stream, entry['size'], deadline):
                        out.write(block)
                        digest.update(block)
                pending.append((entry, path, digest.hexdigest()))
            results = []
            for entry, path, digest in pending:
                if entry['error']:
                    results.append(rejected(entry['error']))
                    continue
                try:
                    results.append(self.publish(entry, path, digest))
                except UploadError as exc:
                    results.append(rejected(exc.code))
                finally:
                    path.unlink(missing_ok=True)
            return results

    def publish(self, entry, path, digest):
        with self.readable() as db:
            identical = db.execute('SELECT id FROM photos WHERE sha256 = ?', (digest,)).fetchone()
            if identical:
                return {'status': 'duplicate', 'id': identical[0]}
            count, used = db.execute('SELECT count(*), coalesce(sum(size), 0) FROM photos').fetchone()
        if count >= COUNT_MAX:
            raise UploadError(507, 'library_full')
        jpeg = preview(path, entry['type'])
        path.unlink()  # No original is part of the durable transaction or backup.
        if used + len(jpeg) > LIBRARY_MAX:
            raise UploadError(507, 'library_full')
        self.require_space(2 * len(jpeg) + TRANSACTION_PAD)
        photo_id = str(uuid.uuid4())
        with self.change() as db:
            db.execute('INSERT INTO photos (id, sha256, name, size, jpeg) VALUES (?, ?, ?, ?, ?)',
                       (photo_id, digest, entry['name'], len(jpeg), jpeg))
        return {'status': 'published', 'id': photo_id}


def rejected(code):
    return {'status': 'rejected', 'error': code}


def batch_plan(files):
    if not isinstance(files, list) or not files:
        raise UploadError(400, 'invalid_request')
    if len(files) > FILES_MAX:
        raise UploadError(413, 'batch_too_large')
    plan = []
    for entry in files:
        if not isinstance(entry, dict) or set(entry) != {'name', 'size', 'type'} or type(entry['size']) is not int:
            raise UploadError(400, 'invalid_request')
        name, size, kind = entry['name'], entry['size'], entry['type']
        if (not isinstance(name, str) or not 1 <= len(name) <= 255 or any(ord(c) < 32 or ord(c) == 127 for c in name)
                or size < 0 or not isinstance(kind, str) or len(kind) > 40):
            raise UploadError(400, 'invalid_request')
        try:
            name.encode('utf-8')
        except UnicodeError as exc:
            raise UploadError(400, 'invalid_request') from exc
        error = ('file_too_large' if size > FILE_MAX else
                 'invalid_image' if not size or kind not in SOURCE_TYPES else None)
        plan.append({**entry, 'error': error})
    if sum(entry['size'] for entry in plan) > BATCH_MAX:
        raise UploadError(413, 'batch_too_large')
    return plan


def chunks(stream, length, deadline):
    read = getattr(stream, 'read1', stream.read)
    while length:
        if time.monotonic() >= deadline:
            raise UploadError(408, 'incomplete_body')
        block = read(min(length, 128 * 1024))
        if not block:
            raise UploadError(400, 'incomplete_body')
        length -= len(block)
        yield block


def discard(stream, length, deadline):
    for _ in chunks(stream, length, deadline):
        pass


def preview(path, kind):
    import io
    import warnings
    from PIL import Image, ImageOps, PngImagePlugin

    # Pillow's defaults allow 64 MiB of PNG text; previews never need that metadata.
    PngImagePlugin.MAX_TEXT_CHUNK = MIB
    PngImagePlugin.MAX_TEXT_MEMORY = 4 * MIB

    try:
        with warnings.catch_warnings():
            warnings.simplefilter('ignore', Image.DecompressionBombWarning)
            with Image.open(path, formats=[SOURCE_TYPES[kind]]) as header:
                if getattr(header, 'n_frames', 1) != 1:
                    raise UploadError(422, 'multiple_frames')
                if header.width * header.height > PIXELS_MAX:
                    raise UploadError(422, 'too_many_pixels')
                header.verify()  # PNG pixel streams can otherwise decode despite bad CRCs.
            with Image.open(path, formats=[SOURCE_TYPES[kind]]) as image:
                image.load()
                orientation = image.getexif().get(274, 1)
                target = PREVIEW_SIZE[::-1] if orientation in (5, 6, 7, 8) else PREVIEW_SIZE
                image.thumbnail(target, Image.Resampling.BOX, reducing_gap=None)
                rotated = ImageOps.exif_transpose(image)
                if 'A' in rotated.getbands() or 'transparency' in rotated.info:
                    with rotated.convert('RGBA') as rgba:
                        rgb = Image.new('RGB', rotated.size, 'white')
                        rgb.paste(rgba, mask=rgba.getchannel('A'))
                else:
                    rgb = rotated.convert('RGB')
                rotated.close()
            with rgb:
                rgb.info.clear()
                for quality in (88, 75, 60, 42):
                    result = io.BytesIO()
                    rgb.save(result, 'JPEG', quality=quality, progressive=False, optimize=False)
                    if result.tell() <= PREVIEW_MAX:
                        with Image.open(result, formats=['JPEG']) as check:
                            check.load()
                            if (check.mode != 'RGB' or check.size != rgb.size or check.info.get('progressive')
                                    or check.getexif() or check.info.get('icc_profile')):
                                raise OSError('Preview verification failed')
                        return result.getvalue()
    except Image.DecompressionBombError as exc:
        raise UploadError(422, 'too_many_pixels') from exc
    except (OSError, ValueError, SyntaxError, OverflowError) as exc:
        if isinstance(exc, UploadError):
            raise
        if isinstance(exc, OSError) and exc.errno is not None:
            raise  # Disk errors are not malformed images or known rejections.
        raise UploadError(422, 'invalid_image') from exc
    raise UploadError(422, 'preview_too_large')
