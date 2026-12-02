#!/usr/bin/env python3
"""Spawn Point input method: shows the on-screen keyboard when a text field is
focused, and types through the Wayland input-method protocol. Runs as the
kiosk user in the kiosk Hyprland session.

Hyprland relays zwp_text_input_v3 (Spawn and spawn-browser, started with
--enable-wayland-ime --wayland-text-input-version=3) to one
zwp_input_method_v2 client per seat: this one. When a text field gains focus
the compositor sends activate, content_type and done; this daemon tells the
overlay to show the keyboard with a content hint. Text the overlay types
arrives back here and is committed with commit_string, so any Unicode text
lands, not only the US layout uinput can type. Non-text keys (Enter, arrows,
Tab, Escape) still go through the gamepad broker's uinput keyboard, after a
wl_display.sync so they arrive after any text committed before them.

Overlay socket: $XDG_RUNTIME_DIR/spawn-point/ime.sock, one UTF-8 line per
message.
  ime -> overlay: "ime ready 1|0"   an input method is bound (0: unavailable,
                                    the overlay keeps typing through uinput)
                  "ime show HINT"   a text field is focused; HINT is one of
                                    text alpha digits number phone url email
                                    name password pin date time datetime
                                    terminal
                  "ime hide"        no text field is focused
  overlay -> ime: "ime hello"       replies with ready and show/hide
                  "ime commit TEXT" the rest of the line, verbatim
                  "ime key NAME"    backspace enter space tab esc left right
                                    up down
While no text field is active, commits and keys go to the broker as
"key NAME" lines, so the overlay can always send here when connected.
Committed text is never logged.
"""
import os
import pwd
import select
import socket
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import wlwire  # noqa: E402

KIOSK_USER = 'spawn'
MANAGER = 'zwp_input_method_manager_v2'
HIDDEN_TEXT, SENSITIVE_DATA, MULTILINE = 0x40, 0x80, 0x200
PURPOSES = ['text', 'alpha', 'digits', 'number', 'phone', 'url', 'email', 'name',
            'password', 'pin', 'date', 'time', 'datetime', 'terminal']
BROKER_KEYS = {'enter', 'tab', 'esc', 'left', 'right', 'up', 'down', 'backspace', 'space'}
COMMIT_LIMIT = 4000  # bytes per commit_string; a Wayland message is at most 4096

# zwp_input_method_v2 (input-method-unstable-v2.xml, version 1). Opcodes are
# the declaration order, matching Hyprland's generated
# /usr/include/hyprland/protocols/input-method-unstable-v2.hpp.
IM_EVENTS = ['', '', 'suu', 'u', 'uu', '', '']  # activate deactivate surrounding_text
#                                                 text_change_cause content_type done unavailable
IM_COMMIT_STRING, IM_DELETE_SURROUNDING, IM_COMMIT = 0, 2, 3


def hint_name(hint, purpose):
    name = PURPOSES[purpose] if 0 <= purpose < len(PURPOSES) else 'text'
    if hint & (HIDDEN_TEXT | SENSITIVE_DATA) and name not in ('pin', 'password'):
        name = 'password'
    return name


def chunks(text, limit=COMMIT_LIMIT):
    """UTF-8 pieces of at most limit bytes, split only between code points."""
    piece = ''
    for char in text:
        if len((piece + char).encode()) > limit:
            yield piece
            piece = ''
        piece += char
    if piece:
        yield piece


def prev_char_bytes(text, cursor):
    """Byte length of the code point before byte offset cursor in text."""
    i = cursor - 1
    while i > 0 and (text[i] & 0xC0) == 0x80:
        i -= 1
    return cursor - i


class InputMethod:
    """zwp_input_method_v2 state. request(opcode, sig, *args) sends on the
    input-method object; sync(fn) calls fn once the compositor has processed
    every request sent so far; overlay(line) and broker(line) deliver lines."""
    def __init__(self, request, sync, overlay, broker):
        self.request, self.sync, self.overlay, self.broker = request, sync, overlay, broker
        self.serial = 0  # the number of done events received, per the protocol
        self.available = True
        self.active = False
        self.content = (0, 0)
        self.surrounding = None  # (utf-8 bytes, cursor, anchor) or None
        self.pending = None

    # -- compositor events -----------------------------------------------------
    def _pending(self):
        if self.pending is None:
            self.pending = {'activate': None, 'content': self.content,
                            'surrounding': self.surrounding}
        return self.pending

    def on_event(self, opcode, args):
        if opcode == 0:  # activate: every other state resets to initial
            self.pending = {'activate': True, 'content': (0, 0), 'surrounding': None}
        elif opcode == 1:
            self._pending()['activate'] = False
        elif opcode == 2:
            text, cursor, anchor = args
            text = text or b''
            if cursor <= len(text) and anchor <= len(text):
                self._pending()['surrounding'] = (text, cursor, anchor)
        elif opcode == 4:
            self._pending()['content'] = (args[0], args[1])
        elif opcode == 5:
            self.serial += 1
            self._apply()
        elif opcode == 6:
            self.available, self.pending = False, None
            if self.active:
                self.active = False
                self.overlay('ime hide')
            self.overlay('ime ready 0')

    def _apply(self):
        state, self.pending = self.pending, None
        if state is None:
            return
        was, hint = self.active, self.hint()
        if state['activate'] is not None:
            self.active = state['activate']
        if not self.active:
            self.content, self.surrounding = (0, 0), None
            if was:
                self.overlay('ime hide')
            return
        self.content, self.surrounding = state['content'], state['surrounding']
        if not was or state['activate'] or self.hint() != hint:
            self.overlay('ime show ' + self.hint())

    def hint(self):
        return hint_name(*self.content)

    def status(self):
        return ['ime ready ' + ('1' if self.available else '0'),
                'ime show ' + self.hint() if self.active else 'ime hide']

    # -- overlay commands ------------------------------------------------------
    def on_line(self, line):
        words = line.rstrip('\r\n').split(' ', 2)
        if len(words) < 2 or words[0] != 'ime':
            return
        verb, arg = words[1], words[2] if len(words) > 2 else ''
        if verb == 'hello':
            for reply in self.status():
                self.overlay(reply)
        elif verb == 'commit' and arg:
            self.commit(arg)
        elif verb == 'key' and arg in BROKER_KEYS:
            self.key(arg)

    def commit(self, text):
        if not self.active:
            for char in text:
                self.broker('key ' + ('space' if char == ' ' else char))
            return
        for piece in chunks(text):
            self.request(IM_COMMIT_STRING, 's', piece)
            self.request(IM_COMMIT, 'u', self.serial)
            self._predict_insert(piece.encode())

    def key(self, name):
        if self.active and name == 'space':
            self.commit(' ')
        elif self.active and name == 'backspace' and self._can_delete():
            text, cursor, _ = self.surrounding
            n = prev_char_bytes(text, cursor)
            self.request(IM_DELETE_SURROUNDING, 'uu', n, 0)
            self.request(IM_COMMIT, 'u', self.serial)
            self.surrounding = (text[:cursor - n] + text[cursor:], cursor - n, cursor - n)
        elif self.active:
            # Real key events: Enter submits forms (a committed newline would
            # not), and a selection or unknown surrounding text needs a real
            # Backspace. Sync first so they land after earlier commits.
            self.sync(lambda: self.broker('key ' + name))
        else:
            self.broker('key ' + name)

    def _can_delete(self):
        return self.surrounding is not None and self.surrounding[1] == self.surrounding[2] \
            and self.surrounding[1] > 0

    def _predict_insert(self, raw):
        """Track our own edits until the client reports the surrounding text."""
        if self.surrounding is None:
            return
        text, cursor, anchor = self.surrounding
        lo, hi = min(cursor, anchor), max(cursor, anchor)
        self.surrounding = (text[:lo] + raw + text[hi:], lo + len(raw), lo + len(raw))


class Client:
    """The Wayland side: registry, then a wl_seat and the input-method manager,
    then one zwp_input_method_v2 driven by an InputMethod."""
    def __init__(self, conn, overlay, broker):
        self.conn, self.overlay, self.broker = conn, overlay, broker
        self.callbacks = {}
        self.globals = []
        self.ime = None
        self.im_id = None
        self.registry = conn.new_id()
        conn.request(1, 1, 'n', self.registry)  # wl_display.get_registry
        self.sync(self._bind)

    def sync(self, fn):
        callback = self.conn.new_id()
        self.conn.request(1, 0, 'n', callback)  # wl_display.sync
        self.callbacks[callback] = fn

    def _bind(self):
        seats = [g for g in self.globals if g[1] == b'wl_seat']
        managers = [g for g in self.globals if g[1] == MANAGER.encode()]
        if not seats or not managers:
            raise LookupError('compositor offers no wl_seat or ' + MANAGER)
        seat, manager = self.conn.new_id(), self.conn.new_id()
        self.conn.request(self.registry, 0, 'usun', seats[0][0], 'wl_seat', 1, seat)
        self.conn.request(self.registry, 0, 'usun', managers[0][0], MANAGER, 1, manager)
        self.im_id = self.conn.new_id()
        self.conn.request(manager, 0, 'on', seat, self.im_id)  # get_input_method
        self.ime = InputMethod(lambda op, sig, *a: self.conn.request(self.im_id, op, sig, *a),
                               self.sync, self.overlay, self.broker)
        self.overlay('ime ready 1')

    def dispatch(self):
        for obj, opcode, payload in self.conn.receive():
            if obj == 1 and opcode == 0:
                _, code, message = wlwire.decode('ous', payload)
                raise RuntimeError(f'Wayland protocol error {code}: '
                                   + (message or b'').decode('utf-8', 'replace'))
            if obj == self.registry and opcode == 0:
                name, interface, version = wlwire.decode('usu', payload)
                self.globals.append((name, interface, version))
            elif obj in self.callbacks and opcode == 0:
                self.callbacks.pop(obj)()
            elif self.ime is not None and obj == self.im_id and opcode < len(IM_EVENTS):
                self.ime.on_event(opcode, wlwire.decode(IM_EVENTS[opcode], payload))
            # Anything else (wl_seat capabilities, delete_id, ...) is ignored.


class Lines:
    """Line framing for one non-blocking stream socket."""
    def __init__(self, sock):
        self.sock, self.buffer = sock, b''

    def fileno(self):
        return self.sock.fileno()

    def read(self):
        try:
            data = self.sock.recv(4096)
        except (BlockingIOError, InterruptedError):
            return []
        except OSError:
            data = b''
        if not data:
            raise ConnectionError
        *lines, self.buffer = (self.buffer + data).split(b'\n')
        return [line.decode('utf-8', 'replace') for line in lines]

    def send(self, line):
        self.sock.sendall((line + '\n').encode())


class OverlayServer:
    """The overlay's socket: listens, broadcasts one line to every client."""
    def __init__(self, directory):
        self.path = os.path.join(directory, 'ime.sock')
        try:
            os.unlink(self.path)
        except FileNotFoundError:
            pass
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(self.path)
        os.chmod(self.path, 0o600)
        self.server.listen(4)
        self.server.setblocking(False)
        self.clients = []

    def accept(self):
        try:
            conn, _ = self.server.accept()
        except BlockingIOError:
            return
        conn.setblocking(False)
        self.clients.append(Lines(conn))

    def drop(self, client):
        if client in self.clients:
            self.clients.remove(client)
            client.sock.close()

    def send(self, line):
        for client in list(self.clients):
            try:
                client.send(line)
            except OSError:
                self.drop(client)


class Broker:
    """A client of the gamepad broker's controller.sock, for uinput keys.
    Reconnects on demand; incoming lines are drained and ignored."""
    def __init__(self, directory):
        self.path = os.path.join(directory, 'controller.sock')
        self.link = None

    def send(self, line):
        for _ in range(2):
            if self.link is None:
                try:
                    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                    sock.connect(self.path)
                    sock.setblocking(False)
                    self.link = Lines(sock)
                except OSError:
                    return
            try:
                self.link.send(line)
                return
            except OSError:
                self.close()

    def close(self):
        if self.link is not None:
            self.link.sock.close()
            self.link = None


def connect_wayland():
    """The only place that connects to a compositor (tests replace it)."""
    fd = os.environ.get('WAYLAND_SOCKET')
    if fd:
        return socket.socket(fileno=int(fd))
    name = os.environ.get('WAYLAND_DISPLAY') or 'wayland-0'
    path = name if name.startswith('/') else os.path.join(os.environ['XDG_RUNTIME_DIR'], name)
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.connect(path)
    return sock


def runtime_dir():
    runtime = os.environ.get('XDG_RUNTIME_DIR') or f'/run/user/{os.getuid()}'
    directory = os.path.join(runtime, 'spawn-point')
    os.makedirs(directory, mode=0o700, exist_ok=True)
    os.chmod(directory, 0o700)
    return directory


def serve(client, overlay, broker):
    while True:
        sources = [client.conn, overlay.server] + overlay.clients
        if broker.link is not None:
            sources.append(broker.link)
        try:
            ready, _, _ = select.select(sources, [], [])
        except InterruptedError:
            continue
        for source in ready:
            if source is client.conn:
                client.dispatch()
            elif source is overlay.server:
                overlay.accept()
            elif source is broker.link:
                try:
                    source.read()
                except ConnectionError:
                    broker.close()
            elif source in overlay.clients:
                try:
                    lines = source.read()
                except ConnectionError:
                    overlay.drop(source)
                    continue
                for line in lines:
                    if client.ime is not None:
                        client.ime.on_line(line)
                    elif line.strip() == 'ime hello':
                        source.send('ime ready 0')


def main():
    # On the owner's desktop this would replace their input method; refuse.
    if pwd.getpwuid(os.getuid()).pw_name != KIOSK_USER and not os.environ.get('SPAWN_IME_ANY_USER'):
        print('spawn-ime: runs only as the kiosk user', file=sys.stderr)
        return 2
    directory = runtime_dir()
    overlay, broker = OverlayServer(directory), Broker(directory)
    try:
        client = Client(wlwire.Connection(connect_wayland()), overlay.send, broker.send)
        serve(client, overlay, broker)
    except LookupError as error:
        # Permanent: this compositor has no input-method support. Exit
        # cleanly (no restart); the overlay keeps typing through uinput.
        print(f'spawn-ime: {error}', file=sys.stderr)
        return 0
    except (OSError, RuntimeError, ValueError) as error:
        # Compositor gone or a protocol error: exit non-zero, systemd restarts.
        print(f'spawn-ime: {error}', file=sys.stderr)
        return 1
    finally:
        try:
            os.unlink(overlay.path)
        except OSError:
            pass


if __name__ == '__main__':
    sys.exit(main())
