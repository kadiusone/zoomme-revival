#!/usr/bin/env python3
import argparse
import getpass
import json
import os
import secrets
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument('--config', type=Path, default=Path(__file__).with_name('config.json'))
args = parser.parse_args()
path = args.config
path.parent.mkdir(parents=True, exist_ok=True)
if path.exists() and input('Configuration exists. Replace it? [y/N] ').lower() != 'y':
    raise SystemExit(0)
url = input('Immich URL: ').strip()
album = input('Exact album name or UUID: ').strip()
key = getpass.getpass('Immich API key (album.read, asset.view; Immich 4 also needs asset.read): ').strip()
if not url or not album or not key:
    raise SystemExit('URL, album and API key are required.')
config = {'immich_url': url, 'album': album, 'immich_api_key': key, 'frame_token': secrets.token_hex(16)}
fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, 'w') as f:
    os.fchmod(f.fileno(), 0o600)
    json.dump(config, f, indent=2)
print('Configuration saved. Frame token:', config['frame_token'])
