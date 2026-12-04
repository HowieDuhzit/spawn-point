"""Native controller mode, per controller: padnative.py fed the event codes
each kernel driver reports (xpad, hid-playstation, hid-nintendo, the Switch 2
driver, hid-steam; recorded from their sources in padnative.py's docstring).
Fake devices and a fake clock only: no /dev/input, no sockets, no host state.
Key codes come from the kernel header, so python-evdev need not be installed.
"""
import importlib.util
import pathlib
import re
import sys
import types

sys.dont_write_bytecode = True
root = pathlib.Path(__file__).resolve().parents[1]
header = pathlib.Path('/usr/include/linux/input-event-codes.h').read_text()
E = types.SimpleNamespace(**{m[1]: int(m[2], 0) for m in re.finditer(
    r'#define\s+((?:EV|BTN|KEY|ABS|SYN|INPUT_PROP)_[A-Z0-9_]+)\s+(0x[0-9a-fA-F]+|\d+)\b', header)})
fake = types.ModuleType('evdev')
fake.ecodes = E
sys.modules['evdev'] = fake
spec = importlib.util.spec_from_file_location('padnative', root / 'overlay/usr/local/lib/spawn-kiosk/padnative.py')
pn = importlib.util.module_from_spec(spec); spec.loader.exec_module(pn)


class Info:
    def __init__(s, lo, hi, res=0): s.min, s.max, s.resolution = lo, hi, res


class Dev:
    def __init__(s, ranges): s.ranges = ranges
    def absinfo(s, code):
        if code not in s.ranges:
            raise KeyError(code)
        return Info(*s.ranges[code])


class Axis:
    def __init__(s): s.value = 0.0


class Pad:
    """What padnative reads from gamepad.Pad: normalised axes and triggers."""
    def __init__(s):
        s.axes = {c: Axis() for c in (E.ABS_X, E.ABS_Y, E.ABS_RX, E.ABS_RY, E.ABS_Z, E.ABS_RZ)}
        s.held = set()
    def trigger(s, axis, button): return 1.0 if button in s.held else s.axes[axis].value


class Clock:
    def __init__(s): s.t = 100.0
    def __call__(s): return s.t


STICKS = {E.ABS_X: (-32768, 32767), E.ABS_Y: (-32768, 32767), E.ABS_RX: (-32768, 32767), E.ABS_RY: (-32768, 32767),
          E.ABS_Z: (0, 255), E.ABS_RZ: (0, 255), E.ABS_HAT0X: (-1, 1), E.ABS_HAT0Y: (-1, 1)}


def rig(fam, product=0, ranges=STICKS):
    clock, sent, quick = Clock(), [], []
    native = pn.Native(sent.append, lambda: quick.append(1), clock)
    source = pn.Source(Dev(ranges), 'pad', fam, product)
    return native, source, Pad(), clock, sent, quick


def run(native, clock, pads, motions=None, seconds=0.0, step=0.016):
    t = 0.0
    while True:
        native.tick(clock.t, step, pads, motions or {})
        if t >= seconds:
            return
        clock.t += step; t += step


def press(native, source, code):
    native.key(source, code, 1); native.key(source, code, 0)


# ---- families and what gets read ------------------------------------------------------
assert pn.family(0x045e) == 'xbox' and pn.family(0x054c) == 'playstation' and pn.family(0x057e) == 'switch'
assert pn.family(0x28de) == 'steam' and pn.family(0x1234) == 'generic'
pad_caps = {E.EV_KEY: [E.BTN_SOUTH, E.BTN_EAST]}
touch_caps = {E.EV_KEY: [E.BTN_LEFT], E.EV_ABS: [E.ABS_MT_SLOT, E.ABS_MT_POSITION_X, E.ABS_MT_POSITION_Y]}
motion_caps = {E.EV_ABS: [E.ABS_X, E.ABS_Y, E.ABS_Z, E.ABS_RX, E.ABS_RY, E.ABS_RZ]}
assert pn.classify('Xbox Wireless Controller', pad_caps, set(), 'microsoft') == 'pad'
assert pn.classify('Wireless Controller Touchpad', touch_caps, {E.INPUT_PROP_BUTTONPAD}, 'playstation') == 'touchpad'
assert pn.classify('SYNA Touchpad', touch_caps, {E.INPUT_PROP_BUTTONPAD}, 'i2c_hid_acpi') is None, 'never a laptop touchpad'
assert pn.classify('Pro Controller (IMU)', motion_caps, {E.INPUT_PROP_ACCELEROMETER}, 'nintendo') == 'motion'
assert pn.classify('Steam Controller Motion Sensors', motion_caps, {E.INPUT_PROP_ACCELEROMETER}, 'steam') == 'motion'
assert pn.classify('Some Accelerometer', motion_caps, {E.INPUT_PROP_ACCELEROMETER}, 'hid_sensor_hub') is None
assert pn.classify('Keyboard', {E.EV_KEY: [E.KEY_A]}, set(), 'playstation') is None

# ---- Xbox (xpad): d-pad hat and repeat, stick hysteresis, buttons, paddles, scroll ----------
native, xbox, pad, clock, sent, _ = rig('xbox', 0x0b12)
native.axis(xbox, E.ABS_HAT0Y, 1)
assert sent == ['nav down']
run(native, clock, [(xbox, pad)], seconds=0.37)
assert sent == ['nav down'], ('nothing more before the first repeat', sent[:6])
run(native, clock, [(xbox, pad)], seconds=0.4)
assert sent.count('nav down') in (3, 4), ('held: repeats every 0.13 s after 0.4 s', sent)
native.axis(xbox, E.ABS_HAT0Y, 0); sent.clear()
run(native, clock, [(xbox, pad)], seconds=0.5)
assert sent == [], 'let go: no more repeats'
native.axis(xbox, E.ABS_X, int(0.8 * 32767))
assert sent == ['nav right']
native.axis(xbox, E.ABS_X, int(0.45 * 32767)); native.axis(xbox, E.ABS_X, int(0.8 * 32767))
assert sent == ['nav right'], 'hysteresis: easing off to 0.45 and back is still one push'
native.axis(xbox, E.ABS_X, int(0.2 * 32767)); native.axis(xbox, E.ABS_X, int(0.8 * 32767))
assert sent == ['nav right', 'nav right'], 'let go below 0.35, pushed again'
native.axis(xbox, E.ABS_X, 0); sent.clear()
for code in (E.BTN_SOUTH, E.BTN_EAST, E.BTN_NORTH, E.BTN_TL, E.BTN_TR, E.BTN_START, E.BTN_WEST, E.BTN_SELECT, E.BTN_MODE):
    press(native, xbox, code)
assert sent == ['nav press', 'nav back', 'nav search', 'nav page -1', 'nav page 1', 'nav press'], \
    ('A, B, Y, LB, RB, Start; X does nothing; Select and Guide are not the page\'s', sent)
sent.clear()
for code in (E.BTN_GRIPL, E.BTN_GRIPR, E.BTN_GRIPL2, E.BTN_GRIPR2):
    press(native, xbox, code)
assert sent == ['nav back', 'nav search', 'nav page -1', 'nav page 1'], ('Elite paddles', sent)
sent.clear()
pad.axes[E.ABS_RY].value = 1.0
run(native, clock, [(xbox, pad)], seconds=0.5)
scrolls = [tuple(map(int, l.split()[2:])) for l in sent if l.startswith('nav scroll')]
assert scrolls and all(dx == 0 and dy > 0 for dx, dy in scrolls), ('right stick down scrolls down', sent)
assert 600 < sum(dy for _, dy in scrolls) < 1000, ('about 1600 px/s', sum(dy for _, dy in scrolls))
assert len(scrolls) <= 17, 'at most 30 scroll lines a second'
pad.axes[E.ABS_RY].value = 0.0; sent.clear()
pad.axes[E.ABS_RZ].value = 1.0
run(native, clock, [(xbox, pad)], seconds=0.2)
assert any(l.startswith('nav scroll 0 ') and int(l.split()[3]) > 0 for l in sent), 'RT scrolls down'
pad.axes[E.ABS_RZ].value = 0.0; sent.clear()
pad.axes[E.ABS_Z].value = 1.0
run(native, clock, [(xbox, pad)], seconds=0.2)
assert any(l.startswith('nav scroll 0 -') for l in sent), 'LT scrolls up (no motion sensors on an Xbox pad)'
pad.axes[E.ABS_Z].value = 0.0
run(native, clock, [(xbox, pad)], seconds=0.1); sent.clear()
run(native, clock, [(xbox, pad)], seconds=0.1)
assert sent == [] and not native.busy(), ('idle: nothing sent, the broker loop can slow down', sent, native.repeat, native.sticks, native.pending, native.moving)

# ---- PlayStation (hid-playstation): touchpad, gyro pointing --------------------------------
native, ds, pad, clock, sent, _ = rig('playstation', 0x0ce6)
touch = pn.Source(Dev({E.ABS_MT_POSITION_X: (0, 1919), E.ABS_MT_POSITION_Y: (0, 1079)}), 'touchpad', 'playstation')
def finger(slot, tracking, x=None, y=None):
    native.axis(touch, E.ABS_MT_SLOT, slot)
    native.axis(touch, E.ABS_MT_TRACKING_ID, tracking)
    if x is not None:
        native.axis(touch, E.ABS_MT_POSITION_X, x); native.axis(touch, E.ABS_MT_POSITION_Y, y)
finger(0, 7, 200, 500); native.syn(touch)
for x in range(200, 1200, 50):
    native.axis(touch, E.ABS_MT_SLOT, 0); native.axis(touch, E.ABS_MT_POSITION_X, x); native.syn(touch)
assert sent == ['nav right', 'nav right'], ('one finger across half the pad: two steps right', sent)
finger(0, -1); native.syn(touch); sent.clear()
finger(0, 8, 900, 800); finger(1, 9, 1100, 800); native.syn(touch)
for y in range(800, 400, -40):
    for slot in (0, 1):
        native.axis(touch, E.ABS_MT_SLOT, slot); native.axis(touch, E.ABS_MT_POSITION_Y, y)
    native.syn(touch)
run(native, clock, [(ds, pad)], seconds=0.1)
scrolls = [tuple(map(int, l.split()[2:])) for l in sent if l.startswith('nav scroll')]
assert scrolls and sum(dy for _, dy in scrolls) >= 250 and not any(l in ('nav up', 'nav down') for l in sent), \
    ('two fingers pushed up scroll the page (content follows the fingers), no focus steps', sent)
finger(0, -1); finger(1, -1); native.syn(touch); sent.clear()
native.key(touch, E.BTN_LEFT, 1); native.key(touch, E.BTN_LEFT, 0)
assert sent == ['nav press'], 'a touchpad click presses'
sent.clear()
gyro = pn.Source(Dev({E.ABS_RX: (-2097152, 2097152, 1024), E.ABS_RY: (-2097152, 2097152, 1024),
                      E.ABS_RZ: (-2097152, 2097152, 1024)}), 'motion', 'playstation')
motions = {id(pad): gyro}
pad.axes[E.ABS_Z].value = 1.0
run(native, clock, [(ds, pad)], motions, seconds=0.1)
assert sent[0] == 'nav point 0.5000 0.5000', ('L2 held: pointing starts in the middle', sent)
native.axis(gyro, E.ABS_RY, -20 * 1024)   # turning right at 20 deg/s
run(native, clock, [(ds, pad)], motions, seconds=1.0)
x = float([l for l in sent if l.startswith('nav point ')][-1].split()[2])
assert 0.9 < x < 1.0, ('20 degrees right: about half the window to the right', x)
assert not any(l.startswith('nav scroll') for l in sent), 'L2 points instead of scrolling while there are motion sensors'
pad.axes[E.ABS_Z].value = 0.0
run(native, clock, [(ds, pad)], motions, seconds=0.1)
assert sent[-1] == 'nav point end', 'let go of L2: pointing ends'
native.axis(gyro, E.ABS_RY, 0)
for code in (E.BTN_TRIGGER_HAPPY3, E.BTN_TRIGGER_HAPPY4):
    press(native, ds, code)
assert sent[-2:] == ['nav back', 'nav search'], 'DualSense Edge paddles'

# ---- Switch (hid-nintendo, positional; the Switch 2 driver, by label) -----------------------
native, pro, pad, clock, sent, _ = rig('switch', 0x2009)
for code in (E.BTN_EAST, E.BTN_SOUTH, E.BTN_NORTH, E.BTN_WEST):
    press(native, pro, code)
assert sent == ['nav press', 'nav back', 'nav search'], ('Switch 1: A (east) presses, B (south) goes back, X searches', sent)
sent.clear()
imu = pn.Source(Dev({E.ABS_RX: (-32767000, 32767000, 14247), E.ABS_RY: (-32767000, 32767000, 14247),
                     E.ABS_RZ: (-32767000, 32767000, 14247)}), 'motion', 'switch')
pad.held.add(E.BTN_TL2)  # ZL is digital
run(native, clock, [(pro, pad)], {id(pad): imu}, seconds=0.05)
native.axis(imu, E.ABS_RZ, 20 * 14247)   # turning left about Z (up), 20 deg/s
run(native, clock, [(pro, pad)], {id(pad): imu}, seconds=1.0)
x = float([l for l in sent if l.startswith('nav point ')][-1].split()[2])
assert 0.0 <= x < 0.1, ('Switch: yaw is about Z; turning left moves the point left', x)
pad.held.clear()
native, pro2, pad, clock, sent, _ = rig('switch', 0x2069)
for code in (E.BTN_SOUTH, E.BTN_EAST, E.BTN_GRIPL, E.BTN_GRIPR):
    press(native, pro2, code)
assert sent == ['nav press', 'nav back', 'nav back', 'nav search'], ('Switch 2: A is south, B east; GL / GR grips', sent)
native, jcl, pad, clock, sent, _ = rig('switch', 0x2006)
press(native, jcl, E.BTN_TR2); press(native, jcl, E.BTN_TR)
native.key(jcl, E.BTN_DPAD_LEFT, 1); native.key(jcl, E.BTN_DPAD_LEFT, 0)
assert sent == ['nav press', 'nav back', 'nav left'], ('Joy-Con (L) alone: SR press, SL back, d-pad', sent)
pad.held.add(E.BTN_TL2)
run(native, clock, [(jcl, pad)], seconds=0.2)
assert not any(l.startswith('nav scroll') for l in sent), 'a lone Joy-Con (L) has no triggers to scroll with'
native, jcl2, pad, clock, sent, _ = rig('switch', 0x2067)
press(native, jcl2, E.BTN_GRIPR2); press(native, jcl2, E.BTN_GRIPR)
assert sent == ['nav press', 'nav back'], ('Joy-Con 2 (L): SR press, SL back', sent)
native, jcr, pad, clock, sent, _ = rig('switch', 0x2007)
native.axis(jcr, E.ABS_RX, -32000)
pad.axes[E.ABS_RX].value = -1.0
run(native, clock, [(jcr, pad)], seconds=0.2)
assert sent[0] == 'nav left' and not any(l.startswith('nav scroll') for l in sent), \
    ('Joy-Con (R) alone: its stick moves the focus and does not scroll', sent)

# ---- Steam Controller (2015, hid-steam): left pad as d-pad, right pad trackball, grips ------
STEAM15 = {E.ABS_X: (-32767, 32767), E.ABS_Y: (-32767, 32767), E.ABS_RX: (-32767, 32767),
           E.ABS_RY: (-32767, 32767), E.ABS_HAT0X: (-32767, 32767), E.ABS_HAT0Y: (-32767, 32767),
           E.ABS_HAT2X: (0, 255), E.ABS_HAT2Y: (0, 255)}
native, sc, pad, clock, sent, _ = rig('steam', 0x1102, STEAM15)
native.key(sc, E.BTN_DPAD_UP, 1); native.key(sc, E.BTN_DPAD_UP, 0)
press(native, sc, E.BTN_GRIPL); press(native, sc, E.BTN_GRIPR)
assert sent == ['nav up', 'nav back', 'nav search'], ('left pad click up, grips', sent)
sent.clear()
native.key(sc, E.BTN_THUMB2, 1)
native.axis(sc, E.ABS_RY, 0); run(native, clock, [(sc, pad)], seconds=0.02)
for y in range(0, 20000, 2500):   # a quick flick up the right pad
    native.axis(sc, E.ABS_RY, y); run(native, clock, [(sc, pad)], seconds=0.0)
    clock.t += 0.016
native.key(sc, E.BTN_THUMB2, 0)
during = sum(int(l.split()[3]) for l in sent if l.startswith('nav scroll'))
sent.clear()
run(native, clock, [(sc, pad)], seconds=0.5)
coast = [int(l.split()[3]) for l in sent if l.startswith('nav scroll')]
assert during != 0 and coast and (coast[0] > 0) == (during > 0), ('a flick keeps rolling the same way', during, coast)
assert abs(coast[-1]) < abs(coast[0]), 'and slows down'
run(native, clock, [(sc, pad)], seconds=2.0); sent.clear()
run(native, clock, [(sc, pad)], seconds=0.2)
assert sent == [] and not native.busy(), 'then stops'
native.axis(sc, E.ABS_HAT2X, 255)
run(native, clock, [(sc, pad)], seconds=0.2)
assert any(l.startswith('nav scroll 0 ') and int(l.split()[3]) > 0 for l in sent), 'right trigger (HAT2X) scrolls down'
native.axis(sc, E.ABS_HAT2X, 0)

# ---- Steam Controller (2026) / Steam Deck: left pad swipe, quick access, four grips ---------
STEAM26 = {**STEAM15, E.ABS_HAT1X: (-32767, 32767), E.ABS_HAT1Y: (-32767, 32767),
           E.ABS_HAT2X: (0, 32767), E.ABS_HAT2Y: (0, 32767)}
native, sc2, pad, clock, sent, quick = rig('steam', 0x1302, STEAM26)
native.axis(sc2, E.ABS_HAT0X, -20000); run(native, clock, [(sc2, pad)], seconds=0.0)
for x in range(-20000, 20001, 2000):
    native.axis(sc2, E.ABS_HAT0X, x); run(native, clock, [(sc2, pad)], seconds=0.0)
native.axis(sc2, E.ABS_HAT0X, 0); run(native, clock, [(sc2, pad)], seconds=0.0)
assert sent.count('nav right') == 2 and 'nav left' not in sent, ('left pad swipe right: focus steps', sent)
sent.clear()
press(native, sc2, E.BTN_BASE)
assert quick == [1] and sent == [], 'quick access opens the console\'s quick settings'
for code in (E.BTN_GRIPL, E.BTN_GRIPR, E.BTN_GRIPL2, E.BTN_GRIPR2):
    press(native, sc2, code)
assert sent == ['nav back', 'nav search', 'nav page -1', 'nav page 1'], ('four grips', sent)

# ---- leaving native mode lets go of everything ----------------------------------------------
native, xbox, pad, clock, sent, _ = rig('xbox')
native.axis(xbox, E.ABS_HAT0X, 1)
native.point, native.sent_point, native.pointing = (0.2, 0.2), (0.2, 0.2), True
sent.clear(); native.reset()
assert sent == ['nav point end'] and not native.busy()
run(native, clock, [(xbox, pad)], seconds=0.6)
assert sent == ['nav point end'], 'no repeat after a reset'

print('PASS: native controls per controller: families and companion devices (never a laptop touchpad); Xbox d-pad '
      'repeat, stick hysteresis, buttons, Elite paddles, stick/trigger scroll; PlayStation touchpad swipe / two-finger '
      'scroll / click, L2 + gyro pointing, Edge paddles; Switch A/B Nintendo way round (Switch 1 positional, Switch 2 by '
      'label), ZL + gyro about Z, lone Joy-Cons; Steam 2015 pad d-pad, trackball flick with momentum, grips, HAT2 '
      'triggers; Steam 2026 / Deck pad swipe, quick access, four grips; reset')
