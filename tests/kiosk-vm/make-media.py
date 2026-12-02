#!/usr/bin/env python3
"""Edit recorded VM frames into social videos.

  make-media.py RUN_DIR OUT_DIR

Reads RUN_DIR/frames-{install,usage}/ (index: "epoch file", marks: "epoch name")
and writes OUT_DIR/{install,usage}-{landscape,vertical}.mp4. Real timing is
kept, except the stretches named in SPEED, which are sped up; each beat gets a
caption. Landscape is 1920x1080; vertical is 1080x1920 with the Spawn Point
banner above the footage and the caption below it.
"""
import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
FONT = ROOT / 'overlay/usr/local/share/spawn-kiosk/fonts/InstrumentSans.ttf'
BANNER = ROOT / 'docs/assets/banner.png'
run_dir, out = pathlib.Path(sys.argv[1]).resolve(), pathlib.Path(sys.argv[2]).resolve()
out.mkdir(parents=True, exist_ok=True)

# Per video: beats in order as (recording, from mark, to mark, caption, speed).
# A caption of None shows none. Speed is a factor, 'lead' (keep the last
# LEAD_IN seconds), 'notice', or ('fit', seconds).
CUTS = {
    'install': [
        ('install', 'boot', 'welcome', None, 'lead'),
        ('install', 'welcome', 'language', 'Boot the Spawn Point USB stick', 1),
        ('install', 'language', 'confirm', 'Pick your language', 1),
        ('install', 'confirm', 'installing', 'Confirm the drive. That\'s the last question.', 1),
        ('install', 'installing', 'finished', 'Installing  (sped up)', 12),
        ('install', 'finished', 'end', 'Done. Press A to restart.', 1),
        ('usage', 'poweron', 'spawn', 'Restart  (sped up)', 4),
        ('usage', 'spawn', 'idle', 'Straight into Spawn', 1),
    ],
    'usage': [
        ('usage', 'home', 'pointer', 'Your PC is now a Spawn console', ('fit', 4)),
        ('usage', 'pointer', 'checkwait', 'Your controller is the mouse', ('fit', 10)),
        ('usage', 'checkwait', 'notice', None, 'lead'),
        ('usage', 'notice', 'menu', 'Updates arrive by themselves', 'notice'),
        ('usage', 'menu', 'settings', 'Guide opens the console menu', ('fit', 5)),
        ('usage', 'settings', 'back', 'Wi-Fi, audio, controller, updates and more', ('fit', 16)),
        ('usage', 'back', 'end', 'Back to the game', ('fit', 4)),
    ],
}
# Vertical cut: while these beats play, zoom from the letterboxed frame onto
# the console menu panel (1080p x 1200..1808 is a 9:16 strip that holds it).
# The installer console is 4:3 (1024x768) with its text in the top 16:9 band;
# NORMALIZE crops any 4:3 frame to that band so nothing is stretched, then every
# frame is scaled to 1920x1080. In the vertical cut the installer is cropped to
# its text.
NORMALIZE = "crop=w=iw:h='if(lt(iw/ih,1.7),iw*9/16,ih)':x=0:y=0,scale=1920:1080:flags=lanczos"
MENU_STRIP = ('crop=608:1080:1200:0,scale=1080:1920:flags=lanczos', 0)
INSTALLER = ('crop=1200:1080:360:0,scale=1080:972:flags=lanczos', 590)  # the logo spans x 380..1540
ZOOM = {'menu': MENU_STRIP, 'settings': MENU_STRIP, 'boot': INSTALLER, 'welcome': INSTALLER,
        'language': INSTALLER, 'confirm': INSTALLER, 'installing': INSTALLER, 'finished': INSTALLER}
LEAD_IN = 2.5  # seconds kept of a 'lead' beat (the end of firmware boot)


def load(path):
    rows = []
    for line in path.read_text().splitlines():
        at, name = line.split(' ', 1)
        rows.append((float(at), name))
    return rows


def esc(text):
    return text.replace('\\', '\\\\').replace("'", "’").replace(':', '\\:').replace('%', '\\%')


def build(name):
    recordings = {}
    for source, *_ in CUTS[name]:
        if source not in recordings:
            d = run_dir / f'frames-{source}'
            recordings[source] = (d, load(d / 'index'), {n: t for t, n in load(d / 'marks')})
    lines, captions, zooms, clock = [], [], [], 0.0
    for source, first, last, caption, speed in CUTS[name]:
        frames_dir, frames, marks = recordings[source]
        start, end = marks[first], marks[last]
        if isinstance(speed, tuple):  # ('fit', seconds): the VM is slow to act; play the beat in that long
            speed = max((end - start) / speed[1], 1)
        if speed == 'lead':
            start, speed = max(start, end - LEAD_IN), 1
        segments = [(start, end, speed)]
        if speed == 'notice':  # the notice in real time; the wait for the unit to exit is cut
            segments = [(start, min(start + 5.0, marks['aftercheck']), 1), (marks['aftercheck'], end, 1)]
        seg_start = clock
        for start, end, speed in segments:
            inside = [(t, f) for t, f in frames if start <= t < end]
            for j, (t, f) in enumerate(inside):
                nxt = inside[j + 1][0] if j + 1 < len(inside) else end
                dur = max(nxt - t, 0.001) / speed
                lines += [f"file '{frames_dir / f}'", f'duration {dur:.4f}']
                clock += dur
        if caption:
            captions.append((seg_start, clock, caption))
        if first in ZOOM:  # the menu opens a moment into its beat
            zooms.append((ZOOM[first], seg_start + (1.2 if first == 'menu' else 0), clock))
    lines.append(lines[-2])  # concat demuxer: repeat the last file so its duration counts
    with tempfile.NamedTemporaryFile('w', suffix='.txt', delete=False) as listing:
        listing.write('\n'.join(lines) + '\n')

    def drawtext(size, y, box=True, width=None):
        parts = []
        for a, b, text in captions:
            fit = size if width is None else min(size, int(width / (0.52 * len(text))))  # keep long captions on one line
            parts.append(
                f"drawtext=fontfile='{FONT}':text='{esc(text)}':fontsize={fit}:fontcolor=0xfafafa:"
                f"x=(w-text_w)/2:y={y}:enable='between(t,{a:.2f},{b:.2f})'"
                + (":box=1:boxcolor=0x070708@0.78:boxborderw=26" if box else ''))
        return ','.join(parts) or 'null'

    base = ['ffmpeg', '-y', '-loglevel', 'error', '-f', 'concat', '-safe', '0', '-i', listing.name]
    enc = ['-c:v', 'libx264', '-preset', 'slow', '-crf', '18', '-pix_fmt', 'yuv420p', '-movflags', '+faststart', '-r', '30']
    subprocess.run(base + ['-vf', f"{NORMALIZE},fps=30,{drawtext(54, 'h-150')}"]
                   + enc + [str(out / f'{name}-landscape.mp4')], check=True)
    # Vertical: banner on top, footage in the middle, caption underneath. During
    # the menu beats the footage fills the frame with the menu panel; during the
    # installer it is cropped to the installer's text.
    views = sorted({view for view, _, _ in zooms})
    graph = [
        "color=c=0x070708:s=1080x1920:r=30[bg]",
        "[1:v]scale=900:-1[banner]",
        f"[0:v]{NORMALIZE},fps=30,split={len(views) + 1}[full]" + ''.join(f'[z{i}]' for i in range(len(views))),
        "[full]scale=1080:608:flags=lanczos[video]",
        "[bg][banner]overlay=x=(W-w)/2:y=230[top]",
        "[top][video]overlay=x=0:y=(H-h)/2:shortest=1[l0]",
    ]
    for i, view in enumerate(views):
        crop, y = view
        on = '+'.join(f'between(t,{a:.2f},{b:.2f})' for v, a, b in zooms if v == view)
        graph += [f"[z{i}]{crop}[c{i}]", f"[l{i}][c{i}]overlay=x=0:y={y}:enable='{on}'[l{i + 1}]"]
    graph.append(f"[l{len(views)}]{drawtext(62, 'h-330', width=980)}[v]")
    vertical = ';'.join(graph)
    subprocess.run(base + ['-loop', '1', '-i', str(BANNER), '-filter_complex', vertical, '-map', '[v]']
                   + enc + [str(out / f'{name}-vertical.mp4')], check=True)
    pathlib.Path(listing.name).unlink()
    print(f'make-media: {name}: {clock:.1f} s, {len(captions)} captions')


for name in CUTS:
    if all((run_dir / f'frames-{source}' / 'index').exists() for source, *_ in CUTS[name]):
        build(name)
