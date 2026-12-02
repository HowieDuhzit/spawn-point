#!/usr/bin/env python3
"""Find the first recorded frame showing a top-of-screen notice.

  find-notice.py FRAMES_DIR TEXT SINCE_EPOCH

Scans frames recorded after SINCE_EPOCH (every other one, top strip only, OCR)
and prints "EPOCH FILE" of the first frame whose notice contains TEXT.
"""
import pathlib
import subprocess
import sys

frames, text, since = pathlib.Path(sys.argv[1]), sys.argv[2].lower(), float(sys.argv[3])
rows = [line.split() for line in (frames / 'index').read_text().splitlines()]
rows = [(float(t), f) for t, f in rows if float(t) >= since][::2]
for t, f in rows:
    crop = subprocess.run(['magick', str(frames / f), '-crop', '1100x110+410+0', '-colorspace', 'gray', '-negate',
                           '-resize', '150%', 'png:-'], capture_output=True).stdout
    words = subprocess.run(['tesseract', '-', '-', '--psm', '6'], input=crop, capture_output=True).stdout
    if text in words.decode(errors='replace').lower():
        print(f'{t:.3f} {f}')
        break
