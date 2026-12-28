#!/usr/bin/env python3
"""Synthetic max-pixel decoder RSS probe; no network or production state."""
import argparse
import json
from pathlib import Path
import resource
import subprocess
import sys
import tempfile

from PIL import Image, features

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from uploads import FILE_MAX, MIB, PIXELS_MAX, PREVIEW_MAX, preview


def fixtures(root):
    with Image.new('RGBA', (6000, 4000), (10, 90, 200, 187)) as im:
        im.save(root / 'alpha.png')
    exif = Image.Exif()
    exif[274] = 6
    with Image.new('CMYK', (6000, 4000), (10, 90, 200, 187)) as im:
        im.save(root / 'progressive.jpg', progressive=True, exif=exif)


def run_decode(source):
    resource.setrlimit(resource.RLIMIT_AS, (384 * MIB, 384 * MIB))
    with Image.open(source) as image:
        assert image.width * image.height == PIXELS_MAX
    assert source.stat().st_size <= FILE_MAX
    kind = 'image/jpeg' if source.suffix == '.jpg' else 'image/png'
    data = preview(source, kind)
    assert len(data) <= PREVIEW_MAX
    return {'fixture': source.name, 'input_bytes': source.stat().st_size, 'output_bytes': len(data),
            'peak_rss_kib': resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
            'address_space_limit_mib': 384, 'pillow': Image.__version__,
            'jpeg_turbo': features.version_feature('libjpeg_turbo'), 'zlib': features.version_codec('zlib')}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--decode', type=Path)
    parser.add_argument('--fixtures', type=Path)
    args = parser.parse_args()
    if args.decode:
        print(json.dumps(run_decode(args.decode)))
        return
    if args.fixtures:
        fixtures(args.fixtures)
        return
    with tempfile.TemporaryDirectory(prefix='zm03-memory-') as name:
        root = Path(name)
        # A separate generator avoids inheriting its RSS high-water mark on exec.
        subprocess.run([sys.executable, __file__, '--fixtures', name], check=True)
        for entry in sorted(root.iterdir()):
            subprocess.run([sys.executable, __file__, '--decode', str(entry)], check=True)


if __name__ == '__main__':
    main()
