#!/usr/bin/env python3
"""Smooth pointer input for the test VM over one QMP connection (its USB tablet).

  media-input.py SOCKET W H glide X0 Y0 X1 Y1 [SECONDS]
  media-input.py SOCKET W H button left|wheel-down|wheel-up [COUNT]

Coordinates are screen pixels of a W x H display; QMP's tablet axis is 0..32767.
Only talks to the given QMP socket (one of the test VM's own monitors).
"""
import json
import math
import socket
import sys
import time

path, width, height, verb, *args = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), sys.argv[4], *sys.argv[5:]
conn = socket.socket(socket.AF_UNIX)
conn.connect(path)
reader = conn.makefile('r')
reader.readline()


def command(execute, arguments=None):
    conn.sendall(json.dumps({'execute': execute, **({'arguments': arguments} if arguments else {})}).encode() + b'\n')
    while True:
        reply = json.loads(reader.readline())
        if 'return' in reply or 'error' in reply:
            return reply


def events(*items):
    command('input-send-event', {'events': list(items)})


def move(x, y):
    events({'type': 'abs', 'data': {'axis': 'x', 'value': round(x * 32767 / width)}},
           {'type': 'abs', 'data': {'axis': 'y', 'value': round(y * 32767 / height)}})


command('qmp_capabilities')
if verb == 'glide':
    x0, y0, x1, y1 = map(float, args[:4])
    seconds = float(args[4]) if len(args) > 4 else 0.7
    steps = max(int(seconds * 60), 1)
    for i in range(steps + 1):
        k = 0.5 - math.cos(math.pi * i / steps) / 2  # ease in and out
        move(x0 + (x1 - x0) * k, y0 + (y1 - y0) * k)
        time.sleep(seconds / steps)
elif verb == 'button':
    for _ in range(int(args[1]) if len(args) > 1 else 1):
        events({'type': 'btn', 'data': {'down': True, 'button': args[0]}})
        time.sleep(0.06)
        events({'type': 'btn', 'data': {'down': False, 'button': args[0]}})
        time.sleep(0.18)
