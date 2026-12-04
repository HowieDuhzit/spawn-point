"""Native controller mode, broker side: every controller's controls turned
into actions for Spawn's pages.

gamepad.py reads the pads; in native mode it hands their events here, and
this sends one line per action to spawn-pad/main.js (over the broker's
socket), which passes it to the page script (spawn-pad/preload.js):
  nav up|down|left|right     move the focus (held: repeats)
  nav press|back|search      press it, close or go back, open search
  nav page -1|1              a screen up or down
  nav scroll DX DY           scroll by pixels
  nav point X Y              point at X,Y (fractions of the window)
  nav point end              stop pointing (what it pointed at keeps the focus)
The page answers a move it made with "buzz": a short rumble on that pad.

Per controller (event codes from the kernel drivers xpad, hid-playstation,
hid-nintendo and hid-steam, checked against their sources, 2026-12-03):
  every pad    d-pad / left stick move, A press, B back, Y search, LB / RB
               page, right stick scrolls, RT scrolls down, LT scrolls up (or
               points, below), Start presses
  Xbox         Elite paddles (BTN_GRIP*) back / search / page up / page down
  PlayStation  ✕ press, ○ back, △ search; the touchpad (its own input
               device): one finger swipes the focus, two fingers scroll, a
               click presses; hold L2 and move the controller to point (gyro,
               the "Motion Sensors" device); DualSense Edge paddles back /
               search
  Switch       Nintendo's way round: A (the right button) presses, B (the
               bottom one) goes back, X searches. hid-nintendo reports
               positions, so on a Switch 1 pad A is BTN_EAST; the Switch 2
               driver reports labels, so there A is BTN_SOUTH. ZL / ZR are
               digital; hold ZL and move the controller to point (the
               "(IMU)" device). A Joy-Con on its own: (L) d-pad and stick
               move, SR presses, SL goes back; (R) its stick moves and its
               buttons work as on a Pro Controller. Switch 2 Pro grips back /
               search.
  Steam (2015) left pad clicks move (as a d-pad), right pad scrolls like a
               trackball (flick it), grips back / search, hold LT and move
               the controller to point
  Steam (2026), Steam Deck
               left pad swipes the focus, right pad trackball scroll, four
               grips back / search / page up / page down, the quick access
               button opens quick settings, LT + motion points
Guide (Home, PS, Steam), Select + Start and L3 + R3 stay the console's
(gamepad.py); Select alone also reaches Spawn's own in-world menu through
Chromium.

Gyro axes come from each driver's frame (hid-nintendo documents its own:
X toward the triggers, Y left, Z up, so turning is about Z); the PlayStation
and Steam choice (pitch RX, yaw RY), the signs and the scale have not been
tried on hardware yet.
"""
import math
from evdev import ecodes as E

# Families, by USB/Bluetooth vendor id (the kernel's input_id.vendor).
VENDORS = {0x045e: 'xbox', 0x054c: 'playstation', 0x057e: 'switch', 0x28de: 'steam'}
STEAM_2015 = {0x1102, 0x1142}           # one stick; the right pad on ABS_RX/RY
SWITCH2 = {0x2066, 0x2067, 0x2069, 0x2073}  # buttons by label, not position
JOYCON_L = {0x2006, 0x2067}
JOYCON_R1 = 0x2007                      # Switch 1 Joy-Con (R): its stick is ABS_RX/RY
DRIVERS = {'playstation', 'sony', 'steam', 'nintendo'}
# Gyro (pitch code, yaw code) per family, from each driver's axis frame.
GYRO_AXES = {'switch': (E.ABS_RY, E.ABS_RZ)}
GYRO_DEFAULT = (E.ABS_RX, E.ABS_RY)

NAV_KEYS = {E.BTN_DPAD_UP: 'up', E.BTN_DPAD_DOWN: 'down', E.BTN_DPAD_LEFT: 'left', E.BTN_DPAD_RIGHT: 'right'}
ACTION_KEYS = {
    E.BTN_SOUTH: 'press', E.BTN_EAST: 'back', E.BTN_NORTH: 'search', E.BTN_START: 'press',
    E.BTN_TL: 'page -1', E.BTN_TR: 'page 1',
    E.BTN_GRIPL: 'back', E.BTN_GRIPR: 'search',           # Steam grips, Elite / Switch 2 Pro paddles
    E.BTN_GRIPL2: 'page -1', E.BTN_GRIPR2: 'page 1',
    E.BTN_TRIGGER_HAPPY3: 'back', E.BTN_TRIGGER_HAPPY4: 'search',  # DualSense Edge paddles
    E.BTN_BASE: 'quick',                                   # Steam quick access
}
# Switch 1 reports positions: A (labelled) is east, B is south, X north, Y west.
SWITCH1_KEYS = {E.BTN_EAST: 'press', E.BTN_SOUTH: 'back', E.BTN_NORTH: 'search', E.BTN_WEST: None}
# A Joy-Con (L) alone has no face buttons: SR presses, SL goes back.
JOYCON_L_KEYS = {
    0x2006: {E.BTN_TR2: 'press', E.BTN_TR: 'back'},          # Switch 1: SR, SL
    0x2067: {E.BTN_GRIPR2: 'press', E.BTN_GRIPR: 'back'},    # Switch 2: SR, SL
}
FIRST_REPEAT, REPEAT = 0.40, 0.13   # seconds, holding a direction
SEND_EVERY = 1 / 30                 # scroll and point lines, at most
STICK_SCROLL = 1600                 # px/s, right stick or trigger fully over
SWIPE_STEP = 0.22                   # of a pad's width: one focus step
PAD_SCROLL = 1.6                    # px per 1/1000 of a pad's height
TRACKBALL_FRICTION = 4.0            # 1/s: a flick's momentum fades
GYRO_SPAN = (40.0, 25.0)            # degrees of turn across the window, x / y


def family(vendor, product=0, name=''):
    return VENDORS.get(vendor, 'generic')


class Range:
    """An evdev axis as -1..1 (centred) or 0..1 (trigger)."""
    def __init__(self, dev, code, trigger=False):
        self.lo = self.hi = None
        self.res = 0
        self.trigger = trigger
        try:
            info = dev.absinfo(code)
            if info.max > info.min:
                self.lo, self.hi = info.min, info.max
            self.res = getattr(info, 'resolution', 0) or 0
        except (OSError, KeyError, AttributeError):
            pass

    def __call__(self, raw):
        if self.lo is None:
            return 0.0
        unit = (raw - self.lo) / (self.hi - self.lo)
        return unit if self.trigger else unit * 2 - 1


class Swipe:
    """A finger on a pad as focus steps: every SWIPE_STEP of travel is one."""
    def __init__(self):
        self.at = None
        self.acc = [0.0, 0.0]

    def move(self, x, y, touching):
        """x, y in pad widths; the steps this movement makes."""
        if not touching:
            self.at = None
            self.acc = [0.0, 0.0]
            return []
        if self.at is None:
            self.at = (x, y)
            return []
        self.acc[0] += x - self.at[0]
        self.acc[1] += y - self.at[1]
        self.at = (x, y)
        steps = []
        for i, (minus, plus) in enumerate((('left', 'right'), ('up', 'down'))):
            while abs(self.acc[i]) >= SWIPE_STEP:
                steps.append(plus if self.acc[i] > 0 else minus)
                self.acc[i] -= math.copysign(SWIPE_STEP, self.acc[i])
                self.acc[1 - i] = 0.0  # one axis at a time, like a d-pad
        return steps


class Trackball:
    """A finger on a pad scrolls with it, and a flick keeps rolling."""
    def __init__(self):
        self.at = None
        self.velocity = [0.0, 0.0]  # px/s, after the finger lifts

    def move(self, x, y, touching, dt):
        """x, y in pad heights; pixels to scroll now."""
        if not touching:
            self.at = None
            return 0.0, 0.0
        if self.at is None:
            self.at, self.velocity = (x, y), [0.0, 0.0]
            return 0.0, 0.0
        dx = -(x - self.at[0]) * 1000 * PAD_SCROLL
        dy = -(y - self.at[1]) * 1000 * PAD_SCROLL
        self.at = (x, y)
        if dt > 0:
            self.velocity = [0.6 * v + 0.4 * d / dt for v, d in zip(self.velocity, (dx, dy))]
        return dx, dy

    def coast(self, dt):
        if self.at is not None or not any(abs(v) > 20 for v in self.velocity):
            if self.at is None:
                self.velocity = [0.0, 0.0]
            return 0.0, 0.0
        fade = math.exp(-TRACKBALL_FRICTION * dt)
        out = (self.velocity[0] * dt, self.velocity[1] * dt)
        self.velocity = [v * fade for v in self.velocity]
        return out


class Source:
    """One input device's native-mode state: a pad, or one of a pad's other
    parts (a PlayStation touchpad, motion sensors), told apart by what it
    reports."""
    def __init__(self, dev, kind, fam, product=0):
        self.dev, self.kind, self.family, self.product = dev, kind, fam, product
        self.ranges = {}
        self.raw = {}
        self.slots = {}         # touchpad: slot -> [tracking id, x, y]
        self.slot = 0
        self.swipe = Swipe()
        self.ball = Trackball()

    def range(self, code, trigger=False):
        if code not in self.ranges:
            self.ranges[code] = Range(self.dev, code, trigger)
        return self.ranges[code]


def classify(name, caps, props, driver):
    """'pad', 'touchpad', 'motion' or None (not ours)."""
    keys, absolute = set(caps.get(E.EV_KEY, [])), set(caps.get(E.EV_ABS, []))
    if E.BTN_GAMEPAD in keys:
        return 'pad'
    if driver not in DRIVERS:
        return None  # a laptop touchpad or anything else: never read
    if E.INPUT_PROP_BUTTONPAD in props and E.ABS_MT_POSITION_X in absolute:
        return 'touchpad'
    if E.INPUT_PROP_ACCELEROMETER in props and E.ABS_RX in absolute:
        return 'motion'
    return None


def key_action(source, code):
    """What a button does in native mode, for this controller."""
    if source.family == 'switch':
        joycon = JOYCON_L_KEYS.get(source.product, {})
        if code in joycon:
            return joycon[code]
        if source.product not in SWITCH2 and code in SWITCH1_KEYS:
            return SWITCH1_KEYS[code]
        if source.product in SWITCH2 and code == E.BTN_SOUTH:
            return 'press'
    return ACTION_KEYS.get(code)


class Native:
    """The native-mode translator. send(line) reaches the page; quick() opens
    the quick panel; clock() is the broker's."""
    def __init__(self, send, quick, clock):
        self.send, self.quick, self.clock = send, quick, clock
        self.held = {}          # (source id, key) -> direction: d-pad and nav keys
        self.sticks = {}        # source id -> direction held by its stick
        self.repeat = None      # (direction, next time)
        self.pending = [0.0, 0.0]    # px not yet sent
        self.point = None            # (x, y) to send
        self.pointing = False
        self.sent_point = None
        self.next_send = 0.0
        self.last = None             # the source that last did something (for buzz)
        self.gyro_by = None          # the motion source pointing
        self.moving = False          # analog input live at the last tick

    # -- output ---------------------------------------------------------------
    def act(self, source, action):
        self.last = source
        if action == 'quick':
            self.quick()
        else:
            self.send('nav ' + action)

    def direction(self, source, key, direction):
        """A direction held (key or stick); None lets it go."""
        if direction is None:
            self.held.pop(key, None)
        else:
            self.held[key] = direction
            self.last = source
            self.send('nav ' + direction)
            self.repeat = (direction, self.clock() + FIRST_REPEAT)
        if self.repeat and self.repeat[0] not in self.held.values():
            self.repeat = None

    def reset(self):
        """Leaving native mode, or pausing it: let go of everything."""
        self.held.clear()
        self.sticks.clear()
        self.repeat = None
        self.pending = [0.0, 0.0]
        self.moving = False
        if self.sent_point is not None:
            self.send('nav point end')
        self.point = self.sent_point = self.gyro_by = None
        self.pointing = False

    # -- input ----------------------------------------------------------------
    def key(self, source, code, value):
        if value == 2:
            return
        if code in NAV_KEYS:
            self.direction(source, (id(source), code), NAV_KEYS[code] if value else None)
        elif code == E.BTN_LEFT and source.kind == 'touchpad':
            if value:
                self.act(source, 'press')
        elif code == E.BTN_THUMB2 and source.family == 'steam' and source.product in STEAM_2015:
            source.raw['rtouch'] = value  # the 2015 right pad: touched
        elif value and (action := key_action(source, code)):
            self.act(source, action)

    def axis(self, source, code, raw):
        source.raw[code] = raw
        if source.kind == 'touchpad':
            self.touch_axis(source, code, raw)
        elif source.kind == 'pad':
            self.pad_axis(source, code, raw)
        # motion: read in tick()

    def stick_dir(self, x, y):
        if math.hypot(x, y) < 0.5:
            return None
        return ('left' if x < 0 else 'right') if abs(x) > abs(y) else ('up' if y < 0 else 'down')

    def move_stick(self, source):
        """The stick that moves the focus: the left one, except on a lone
        Switch 1 Joy-Con (R), whose only stick is the right one."""
        if source.family == 'switch' and source.product == JOYCON_R1:
            return E.ABS_RX, E.ABS_RY
        return E.ABS_X, E.ABS_Y

    def pad_axis(self, source, code, raw):
        if code in (E.ABS_HAT0X, E.ABS_HAT0Y) and source.range(E.ABS_HAT0X).hi == 1:
            x = source.raw.get(E.ABS_HAT0X, 0)
            y = source.raw.get(E.ABS_HAT0Y, 0)
            self.direction(source, (id(source), 'hat'), self.stick_dir(x, y) if (x or y) else None)
            return
        move = self.move_stick(source)
        if code in move:
            x = source.range(move[0])(source.raw.get(move[0], self.centre(source, move[0])))
            y = source.range(move[1])(source.raw.get(move[1], self.centre(source, move[1])))
            # Hysteresis: a held direction lets go below 0.35, changes above 0.5.
            current, magnitude = self.sticks.get(id(source)), math.hypot(x, y)
            want = None if magnitude < 0.35 else current if magnitude < 0.5 else self.stick_dir(x, y)
            if want != current:
                self.sticks[id(source)] = want
                self.direction(source, (id(source), 'stick'), want)
        # Everything else (the right stick, triggers, Steam trackpads) is read in tick().

    def centre(self, source, code):
        r = source.range(code)
        return 0 if r.lo is None else (r.lo + r.hi) / 2

    def touch_axis(self, source, code, raw):
        if code == E.ABS_MT_SLOT:
            source.slot = raw
            return
        slot = source.slots.setdefault(source.slot, [-1, 0, 0])
        if code == E.ABS_MT_TRACKING_ID:
            slot[0] = raw
        elif code == E.ABS_MT_POSITION_X:
            slot[1] = raw
        elif code == E.ABS_MT_POSITION_Y:
            slot[2] = raw

    def syn(self, source):
        """End of one report from a source: touchpad frames."""
        if source.kind == 'touchpad':
            self.touch_frame(source)

    def touch_frame(self, source):
        fingers = [s for s in source.slots.values() if s[0] >= 0]
        width = source.range(E.ABS_MT_POSITION_X).hi or 1920
        if len(fingers) >= 2:
            source.swipe.move(0, 0, False)
            first = source.slots[0] if source.slots.get(0, [-1])[0] >= 0 else fingers[0]
            dx, dy = source.ball.move(first[1] / width, first[2] / width, True, 0)
            self.pending[0] += dx
            self.pending[1] += dy
            return
        source.ball.move(0, 0, False, 0)
        if fingers:
            for step in source.swipe.move(fingers[0][1] / width, fingers[0][2] / width, True):
                self.last = source
                self.send('nav ' + step)
        else:
            source.swipe.move(0, 0, False)

    # -- every broker loop ----------------------------------------------------
    def tick(self, now, dt, pads, motions):
        """pads: [(source, pad)] for the pads; motions: pad id -> its motion source."""
        if self.repeat and now >= self.repeat[1]:
            self.send('nav ' + self.repeat[0])
            self.repeat = (self.repeat[0], now + REPEAT)
        vx = vy = 0.0
        held = None
        for source, pad in pads:
            rx, ry, rt, lt = self.scroll_inputs(source, pad)
            vx += rx * STICK_SCROLL
            vy += (ry + rt) * STICK_SCROLL
            motion = motions.get(id(pad))
            if lt > 0.5 and motion is not None:
                held = (source, motion)
            else:
                vy -= lt * STICK_SCROLL
            if source.family == 'steam':
                self.steam_pads(source, dt)
            dx, dy = source.ball.coast(dt)
            self.pending[0] += dx
            self.pending[1] += dy
        self.pending[0] += vx * dt
        self.pending[1] += vy * dt
        self.gyro(held, dt)
        self.moving = bool(vx or vy or held or any(
            s.ball.at or s.swipe.at or any(abs(v) > 20 for v in s.ball.velocity) for s, _ in pads))
        if not self.moving:
            self.pending = [p if abs(p) >= 1 else 0.0 for p in self.pending]  # no sub-pixel leftovers
        if now >= self.next_send:
            self.flush(now)

    def scroll_inputs(self, source, pad):
        """Right stick x / y and the two triggers: -1..1 and 0..1."""
        shape = lambda v: 0.0 if abs(v) < 0.15 else math.copysign(((abs(v) - 0.15) / 0.85) ** 2, v)
        if source.family == 'steam':
            rx = ry = 0.0
            if source.product not in STEAM_2015:
                rx, ry = pad.axes[E.ABS_RX].value, pad.axes[E.ABS_RY].value
            rt = source.range(E.ABS_HAT2X, trigger=True)(source.raw.get(E.ABS_HAT2X, 0))
            lt = source.range(E.ABS_HAT2Y, trigger=True)(source.raw.get(E.ABS_HAT2Y, 0))
        else:
            rx, ry = pad.axes[E.ABS_RX].value, pad.axes[E.ABS_RY].value
            if self.move_stick(source)[0] == E.ABS_RX:
                rx = ry = 0.0  # a lone Joy-Con (R): that stick moves the focus
            rt = pad.trigger(E.ABS_RZ, E.BTN_TR2)
            lt = pad.trigger(E.ABS_Z, E.BTN_TL2)
            if source.family == 'switch' and source.product in JOYCON_L_KEYS:
                rt = lt = 0.0  # a lone Joy-Con (L): no triggers to scroll with
        rt = 0.0 if rt < 0.1 else rt ** 2
        lt = 0.0 if lt < 0.1 else lt ** 2
        return shape(rx), shape(ry), rt, lt

    def steam_pads(self, source, dt):
        """The trackpads: 2026 and Deck on HAT0 (left) and HAT1 (right), the
        2015 right pad on RX / RY while BTN_THUMB2 says it's touched."""
        unit = lambda v: v / 65534 + 0.5
        if source.product in STEAM_2015:
            x, y = source.raw.get(E.ABS_RX, 0), source.raw.get(E.ABS_RY, 0)
            dx, dy = source.ball.move(unit(x), -unit(y), bool(source.raw.get('rtouch')), dt)
        else:
            lx, ly = source.raw.get(E.ABS_HAT0X, 0), source.raw.get(E.ABS_HAT0Y, 0)
            for step in source.swipe.move(unit(lx), unit(ly), bool(lx or ly)):
                self.last = source
                self.send('nav ' + step)
            x, y = source.raw.get(E.ABS_HAT1X, 0), source.raw.get(E.ABS_HAT1Y, 0)
            dx, dy = source.ball.move(unit(x), unit(y), bool(x or y), dt)
        self.pending[0] += dx
        self.pending[1] += dy

    def gyro(self, held, dt):
        """Hold LT (L2, ZL) and turn the controller: the point follows."""
        if held is None:
            self.pointing, self.gyro_by = False, None
            return
        source, motion = held
        if self.gyro_by is not motion:
            self.gyro_by, self.pointing, self.last = motion, True, source
            self.point = self.point if self.sent_point else (0.5, 0.5)
            return
        pitch_code, yaw_code = GYRO_AXES.get(source.family, GYRO_DEFAULT)
        per_degree = lambda code: motion.range(code).res or 1
        pitch = motion.raw.get(pitch_code, 0) / per_degree(pitch_code)
        yaw = motion.raw.get(yaw_code, 0) / per_degree(yaw_code)
        x, y = self.point or (0.5, 0.5)
        x = min(1.0, max(0.0, x - yaw * dt / GYRO_SPAN[0]))
        y = min(1.0, max(0.0, y - pitch * dt / GYRO_SPAN[1]))
        self.point = (x, y)

    def flush(self, now):
        self.next_send = now + SEND_EVERY
        dx, dy = int(self.pending[0]), int(self.pending[1])
        if dx or dy:
            self.pending[0] -= dx
            self.pending[1] -= dy
            self.send(f'nav scroll {dx} {dy}')
        if self.pointing and self.point and self.point != self.sent_point:
            self.sent_point = self.point
            self.send(f'nav point {self.point[0]:.4f} {self.point[1]:.4f}')
        elif not self.pointing and self.sent_point is not None:
            self.sent_point = self.point = None
            self.send('nav point end')

    def busy(self):
        """True while something moves on its own: the loop then runs fast."""
        return bool(self.repeat or self.pointing or self.moving or any(abs(p) >= 1 for p in self.pending)
                    or any(self.sticks.values()))
