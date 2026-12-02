#!/usr/bin/env python3
"""Verify the deployed payload. Pass a mounted target root or default to /."""
import hashlib
import json
from pathlib import Path
import sys
root = Path(sys.argv[1] if len(sys.argv) > 1 else '/')
manifest = root / 'usr/local/share/spawn-kiosk/payload-sha256.json'
expected = json.loads(manifest.read_text())
failed = []
for relative, checksum in expected.items():
    try:
        with (root / relative).open('rb') as stream:
            actual = hashlib.file_digest(stream, 'sha256').hexdigest()
        if checksum != actual:
            failed.append(relative)
    except OSError:
        failed.append(relative)
if failed:
    print('FAILED:', *failed, sep='\n')
    sys.exit(1)
print(f'PASS: all {len(expected)} installed payload files match the ISO manifest')
