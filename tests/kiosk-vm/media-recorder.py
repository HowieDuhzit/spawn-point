#!/usr/bin/env python3
"""Record a QEMU VM's screen as timestamped PNG frames over a private QMP socket.

  media-recorder.py SOCKET OUTDIR [FPS]

Runs until OUTDIR/.stop exists; captures nothing while OUTDIR/.pause exists. Each frame is OUTDIR/NNNNNN.png; OUTDIR/index
lists "seconds filename" per frame so the video keeps real timing. Only talks
to the given QMP socket (one of the test VM's own monitors).
"""
import json
import os
import socket
import sys
import time

sock_path, out, fps = sys.argv[1], sys.argv[2], float(sys.argv[3]) if len(sys.argv) > 3 else 15.0
os.makedirs(out, exist_ok=True)
for _ in range(100):
    try:
        conn = socket.socket(socket.AF_UNIX)
        conn.connect(sock_path)
        break
    except OSError:
        time.sleep(0.2)
else:
    sys.exit(f'media-recorder: cannot connect to {sock_path}')
reader = conn.makefile('r')
reader.readline()  # greeting


def command(execute, arguments=None):
    message = {'execute': execute}
    if arguments:
        message['arguments'] = arguments
    conn.sendall(json.dumps(message).encode() + b'\n')
    while True:
        reply = json.loads(reader.readline())
        if 'return' in reply or 'error' in reply:
            return reply


command('qmp_capabilities')
start, n = time.monotonic(), 0
with open(os.path.join(out, 'index'), 'a') as index:
    while not os.path.exists(os.path.join(out, '.stop')):
        if os.path.exists(os.path.join(out, '.pause')):  # long waits are cut anyway
            time.sleep(0.2)
            start = time.monotonic() - n / fps
            continue
        due = start + n / fps
        delay = due - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        name = f'{n:06d}.png'
        at = time.time()
        reply = command('screendump', {'filename': os.path.join(out, name), 'format': 'png'})
        if 'return' in reply:
            index.write(f'{at:.3f} {name}\n')
            index.flush()
        n += 1
