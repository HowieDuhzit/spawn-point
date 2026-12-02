"""Drive the Spawn input method against a fake compositor on a socketpair.

Host-safe: no Wayland compositor, no input-method or virtual-keyboard object
on the host, no broker, no overlay. Sockets live in a temporary directory.
Fail closed: the module's only compositor seam is replaced and checked, and
the Wayland environment is removed before anything runs.
"""
import contextlib
import importlib.util
import io
import os
import pathlib
import pwd
import shutil
import socket
import struct
import sys
import tempfile

sys.dont_write_bytecode = True
root = pathlib.Path(__file__).resolve().parents[1]
source = root / 'overlay/usr/local/lib/spawn-kiosk/ime'

runtime = tempfile.mkdtemp(prefix='spawn-ime-test-')
for name in ('WAYLAND_DISPLAY', 'WAYLAND_SOCKET', 'SPAWN_IME_ANY_USER'):
    os.environ.pop(name, None)
os.environ['XDG_RUNTIME_DIR'] = runtime

spec = importlib.util.spec_from_file_location('spawn_ime', source / 'spawn_ime.py')
ime = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ime)
wlwire = ime.wlwire


def refuse(*_):
    raise AssertionError('ime_test tried to connect to a compositor')


ime.connect_wayland = refuse
if ime.connect_wayland is not refuse or 'WAYLAND_DISPLAY' in os.environ:
    raise SystemExit('ime_test: compositor seam not stubbed; refusing to run')
# The real entry point refuses anyone but the kiosk user before connecting.
if pwd.getpwuid(os.getuid()).pw_name != 'spawn':
    with contextlib.redirect_stderr(io.StringIO()):
        assert ime.main() == 2


# -- an independent encoder for the fake compositor ----------------------------
def u32(*values):
    return b''.join(struct.pack('=I', v) for v in values)


def string(text):
    raw = (text.encode() if isinstance(text, str) else text) + b'\0'
    return u32(len(raw)) + raw + b'\0' * (-len(raw) % 4)


def message(obj, opcode, payload=b''):
    return struct.pack('=II', obj, ((8 + len(payload)) << 16) | opcode) + payload


class Fake:
    def __init__(self):
        self.client, self.server = socket.socketpair()
        self.server.setblocking(False)
        self.buffer = b''

    def send(self, *messages):
        self.server.sendall(b''.join(messages))

    def requests(self):
        try:
            while True:
                data = self.server.recv(65536)
                if not data:
                    break
                self.buffer += data
        except BlockingIOError:
            pass
        out = []
        while len(self.buffer) >= 8:
            obj, word = struct.unpack_from('=II', self.buffer)
            size = word >> 16
            out.append((obj, word & 0xffff, self.buffer[8:size]))
            self.buffer = self.buffer[size:]
        return out


# -- wire codec ---------------------------------------------------------------
assert wlwire.encode(3, 1, 's', 'ab') == message(3, 1, u32(3) + b'ab\0\0')
assert wlwire.encode(3, 1, 's', '') == message(3, 1, u32(1) + b'\0\0\0\0')
assert wlwire.encode(3, 1, 's', None) == message(3, 1, u32(0))
assert wlwire.encode(2, 0, 'usun', 5, 'wl_seat', 1, 4) == message(2, 0, u32(5) + string('wl_seat') + u32(1, 4))
assert wlwire.decode('suu', string('héllo') + u32(6, 6)) == ['héllo'.encode(), 6, 6]
assert wlwire.decode('is', struct.pack('=i', -2) + u32(0)) == [-2, None]
whole = message(9, 2, u32(7)) + message(9, 5)
for cut in range(len(whole) + 1):
    first, rest = wlwire.split(whole[:cut])
    second, tail = wlwire.split(rest + whole[cut:])
    assert first + second == [(9, 2, u32(7)), (9, 5, b'')] and tail == b''
try:
    wlwire.encode(1, 0, 's', 'x' * 5000)
    raise AssertionError('oversized message accepted')
except ValueError:
    pass
pieces = list(ime.chunks('é' * 3000 + 'z'))
assert ''.join(pieces) == 'é' * 3000 + 'z' and all(len(p.encode()) <= ime.COMMIT_LIMIT for p in pieces)
assert ime.prev_char_bytes('aé'.encode(), 3) == 2 and ime.prev_char_bytes('a日'.encode(), 4) == 3
assert ime.hint_name(0, 0) == 'text' and ime.hint_name(0x80, 0) == 'password'
assert ime.hint_name(0xC0, 9) == 'pin' and ime.hint_name(0, 6) == 'email' and ime.hint_name(0, 99) == 'text'

# -- handshake ----------------------------------------------------------------
fake = Fake()
shown, keys = [], []
client = ime.Client(wlwire.Connection(fake.client), shown.append, keys.append)
assert fake.requests() == [(1, 1, u32(2)), (1, 0, u32(3))]  # get_registry, sync
fake.send(message(2, 0, u32(1) + string('wl_compositor') + u32(6)),
          message(2, 0, u32(5) + string('wl_seat') + u32(9)),
          message(2, 0, u32(7) + string('zwp_input_method_manager_v2') + u32(1)),
          message(3, 0, u32(0)), message(1, 1, u32(3)))
client.dispatch()
assert fake.requests() == [
    (2, 0, u32(5) + string('wl_seat') + u32(1, 4)),
    (2, 0, u32(7) + string('zwp_input_method_manager_v2') + u32(1, 5)),
    (5, 0, u32(4, 6)),  # get_input_method(seat 4, new input method 6)
]
assert shown == ['ime ready 1']
IM = 6
fake.send(message(4, 0, u32(3)))  # wl_seat.capabilities: ignored
client.dispatch()


def events(*items):
    fake.send(*items)
    client.dispatch()


def commit_string(text, serial):
    return [(IM, 0, string(text)), (IM, 3, u32(serial))]


# A password field gains focus.
shown.clear()
events(message(IM, 0), message(IM, 4, u32(0xC0, 8)), message(IM, 5))
assert shown == ['ime show password'] and client.ime.serial == 1
events(message(IM, 2, string('héllo') + u32(6, 6)), message(IM, 3, u32(1)), message(IM, 5))
assert shown == ['ime show password'] and client.ime.serial == 2

# Text, including non-US characters, goes through commit_string with the serial.
client.ime.on_line('ime commit ö')
assert fake.requests() == commit_string('ö', 2)
client.ime.on_line('ime key backspace')  # ö is two bytes
assert fake.requests() == [(IM, 2, u32(2, 0)), (IM, 3, u32(2))]
client.ime.on_line('ime key backspace')  # then the o of héllo
assert fake.requests() == [(IM, 2, u32(1, 0)), (IM, 3, u32(2))]
client.ime.on_line('ime commit 日本 語')
client.ime.on_line('ime key space')
assert fake.requests() == commit_string('日本 語', 2) + commit_string(' ', 2)
assert client.ime.surrounding == ('héll日本 語 '.encode(), 16, 16)

# Enter is a real key, sent only after the compositor has seen earlier commits.
client.ime.on_line('ime commit x')
client.ime.on_line('ime key enter')
requests = fake.requests()
assert requests[:2] == commit_string('x', 2) and requests[2][:2] == (1, 0) and len(requests) == 3
callback = struct.unpack('=I', requests[2][2])[0]
assert keys == []
events(message(callback, 0, u32(0)))
assert keys == ['key enter']

# With a selection, Backspace is a real key too.
keys.clear()
events(message(IM, 2, string('abc') + u32(1, 3)), message(IM, 5))
client.ime.on_line('ime key backspace')
(sync,) = fake.requests()
events(message(struct.unpack('=I', sync[2])[0], 0, u32(0)))
assert keys == ['key backspace']

# The field changes kind; then focus leaves.
shown.clear()
events(message(IM, 4, u32(0, 6)), message(IM, 5))
events(message(IM, 1), message(IM, 5))
assert shown == ['ime show email', 'ime hide'] and client.ime.surrounding is None

# Inactive: commits and keys fall back to the broker's uinput keyboard.
keys.clear()
client.ime.on_line('ime commit a b')
client.ime.on_line('ime key backspace')
client.ime.on_line('ime key bogus')
client.ime.on_line('nonsense')
assert keys == ['key a', 'key space', 'key b', 'key backspace'] and fake.requests() == []
shown.clear()
client.ime.on_line('ime hello')
assert shown == ['ime ready 1', 'ime hide']

# A new field: state from the old one is gone, so Backspace is a real key.
shown.clear()
events(message(IM, 0), message(IM, 5))
assert shown == ['ime show text'] and client.ime.surrounding is None
client.ime.on_line('ime key backspace')
assert [r[:2] for r in fake.requests()] == [(1, 0)]
# Leaving and entering a field in one done shows again (field to field).
shown.clear()
events(message(IM, 1), message(IM, 0), message(IM, 4, u32(0x200, 0)), message(IM, 5))
assert shown == ['ime show text']

# Another input method owns the seat.
shown.clear()
events(message(IM, 6))
assert shown == ['ime hide', 'ime ready 0'] and not client.ime.available

# Protocol errors end the daemon (systemd restarts it).
try:
    events(message(1, 0, u32(IM, 4) + string('bad serial')))
    raise AssertionError('protocol error ignored')
except RuntimeError as error:
    assert 'bad serial' in str(error)

# A compositor without input-method support is a clean, permanent stop.
bare = Fake()
plain = ime.Client(wlwire.Connection(bare.client), shown.append, keys.append)
bare.requests()
bare.send(message(2, 0, u32(5) + string('wl_seat') + u32(9)), message(3, 0, u32(0)))
try:
    plain.dispatch()
    raise AssertionError('missing manager accepted')
except LookupError:
    pass
bare.server.close()
try:
    plain.dispatch()
    raise AssertionError('closed connection ignored')
except ConnectionError:
    pass

# -- overlay and broker sockets (temporary directory only) ---------------------
directory = ime.runtime_dir()
assert directory.startswith(runtime) and (os.stat(directory).st_mode & 0o777) == 0o700
server = ime.OverlayServer(directory)
assert (os.stat(server.path).st_mode & 0o777) == 0o600
viewer = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
viewer.connect(server.path)
server.accept()
server.send('ime show url')
assert viewer.recv(100) == b'ime show url\n'
viewer.sendall('ime commit ñ\nime key en'.encode())
assert server.clients[0].read() == ['ime commit ñ']

broker = ime.Broker(directory)
broker.send('key a')  # no broker listening: dropped quietly
listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
listener.bind(broker.path)
listener.listen(1)
broker.send('key enter')
peer, _ = listener.accept()
assert peer.recv(100) == b'key enter\n'
peer.close()
broker.send('key tab')  # the broker restarted: reconnects
peer, _ = listener.accept()
received = peer.recv(100)
if received != b'key tab\n':
    broker.send('key tab')
    peer, _ = listener.accept()
    received = peer.recv(100)
assert received == b'key tab\n'

unit = (root / 'overlay/etc/systemd/user/spawn-ime.service').read_text()
assert 'ExecStart=/usr/bin/python /usr/local/lib/spawn-kiosk/ime/spawn_ime.py' in unit
assert os.access(source / 'spawn_ime.py', os.X_OK)
for sock in (peer, listener, viewer, server.server, fake.server):
    sock.close()
broker.close()
shutil.rmtree(runtime, ignore_errors=True)
print('PASS: input method protocol, fallback and sockets (fake compositor)')
