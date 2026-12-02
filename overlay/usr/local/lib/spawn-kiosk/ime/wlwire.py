"""A minimal Wayland wire-protocol client, pure Python, standard library only.

Enough for one input-method client: no file descriptors are sent, and any
received are closed. Message format (wayland.freedesktop.org, "Wire Format"):
a header of two native-endian 32-bit words, the object id and
(size << 16 | opcode), then the arguments, each padded to 32 bits. Signature
letters follow libwayland: u uint, i int, f fixed, s string, o object,
n new_id, a array. Strings decode to bytes (None for a null string), so byte
offsets such as text-input cursors stay exact.
"""
import array
import socket
import struct

MAX_MESSAGE = 4096  # libwayland's limit for one message, header included


def _pad(n):
    return (n + 3) & ~3


def encode(obj, opcode, sig='', *args):
    if len(sig) != len(args):
        raise ValueError('signature and arguments differ')
    body = bytearray()
    for kind, value in zip(sig, args):
        if kind in 'uon':
            body += struct.pack('=I', value)
        elif kind == 'i':
            body += struct.pack('=i', value)
        elif kind == 'f':
            body += struct.pack('=i', int(round(value * 256)))
        elif kind in 'sa':
            if value is None:
                body += struct.pack('=I', 0)
                continue
            raw = value.encode('utf-8') if isinstance(value, str) else bytes(value)
            if kind == 's':
                raw += b'\0'
            body += struct.pack('=I', len(raw)) + raw + b'\0' * (_pad(len(raw)) - len(raw))
        else:
            raise ValueError('unsupported argument type ' + kind)
    size = 8 + len(body)
    if size > MAX_MESSAGE:
        raise ValueError('message too large')
    return struct.pack('=II', obj, (size << 16) | opcode) + bytes(body)


def decode(sig, payload):
    out, off = [], 0
    for kind in sig:
        if kind in 'uon':
            out.append(struct.unpack_from('=I', payload, off)[0]); off += 4
        elif kind == 'i':
            out.append(struct.unpack_from('=i', payload, off)[0]); off += 4
        elif kind == 'f':
            out.append(struct.unpack_from('=i', payload, off)[0] / 256); off += 4
        elif kind in 'sa':
            n = struct.unpack_from('=I', payload, off)[0]; off += 4
            if off + n > len(payload):
                raise ValueError('truncated argument')
            if kind == 's':
                out.append(None if n == 0 else bytes(payload[off:off + n - 1]))
            else:
                out.append(bytes(payload[off:off + n]))
            off += _pad(n)
        else:
            raise ValueError('unsupported argument type ' + kind)
    return out


def split(buffer):
    """Whole messages in buffer as (object, opcode, payload), and the rest."""
    messages, off = [], 0
    while len(buffer) - off >= 8:
        obj, word = struct.unpack_from('=II', buffer, off)
        size, opcode = word >> 16, word & 0xffff
        if size < 8:
            raise ValueError('bad message size')
        if len(buffer) - off < size:
            break
        messages.append((obj, opcode, bytes(buffer[off + 8:off + size])))
        off += size
    return messages, bytes(buffer[off:])


class Connection:
    """One client connection. Object ids are handed out in order and never
    reused, which libwayland's server accepts (each is the next free slot)."""
    def __init__(self, sock):
        self.sock = sock
        self.buffer = b''
        self.next_id = 2  # 1 is wl_display

    def fileno(self):
        return self.sock.fileno()

    def new_id(self):
        new, self.next_id = self.next_id, self.next_id + 1
        return new

    def request(self, obj, opcode, sig='', *args):
        self.sock.sendall(encode(obj, opcode, sig, *args))

    def receive(self):
        fds = array.array('i')
        data, ancillary, _, _ = self.sock.recvmsg(65536, socket.CMSG_SPACE(16 * fds.itemsize))
        for level, kind, payload in ancillary:
            if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
                fds.frombytes(payload[:len(payload) - len(payload) % fds.itemsize])
        for fd in fds:  # no event this client binds carries one; never leak
            try:
                socket.close(fd)
            except OSError:
                pass
        if not data:
            raise ConnectionError('compositor closed the connection')
        messages, self.buffer = split(self.buffer + data)
        return messages
