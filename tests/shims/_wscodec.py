"""Minimal RFC 6455 codec on asyncio streams - TEST SUPPORT ONLY (stands in for the `websockets` package, which cannot be installed offline).

The real harness runs on the real `websockets` library (requirements-ple.txt); these shims exist so the official taskbridge.py and an
emulated evaluator can talk to each other inside the offline sandbox. They are loaded only when `import websockets` fails.
"""
import asyncio
import base64
import hashlib
import os
import struct

GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


class ConnectionClosed(Exception):
    pass


async def read_frame(reader: asyncio.StreamReader, max_size: int):
    head = await reader.readexactly(2)
    fin, op, masked, n = head[0] & 0x80, head[0] & 0x0F, head[1] & 0x80, head[1] & 0x7F
    if n == 126:
        n = struct.unpack(">H", await reader.readexactly(2))[0]
    elif n == 127:
        n = struct.unpack(">Q", await reader.readexactly(8))[0]
    if n > max_size:
        raise ConnectionClosed(f"frame too large: {n}")
    key = await reader.readexactly(4) if masked else None
    data = await reader.readexactly(n) if n else b""
    if key:
        data = bytes(b ^ key[i % 4] for i, b in enumerate(data))
    return fin, op, data


def encode(data: bytes, opcode: int, mask: bool) -> bytes:
    n = len(data); m = 0x80 if mask else 0
    head = bytes([0x80 | opcode]) + (bytes([m | n]) if n < 126 else bytes([m | 126]) + struct.pack(">H", n) if n < 65536 else bytes([m | 127]) + struct.pack(">Q", n))
    if mask:
        key = os.urandom(4)
        return head + key + bytes(b ^ key[i % 4] for i, b in enumerate(data))
    return head + data


class Connection:
    def __init__(self, reader, writer, mask: bool, max_size: int):
        self.r, self.w, self.mask, self.max_size, self.closed = reader, writer, mask, max_size, False

    async def send(self, text):
        if self.closed:
            raise ConnectionClosed("closed")
        try:
            self.w.write(encode(text.encode() if isinstance(text, str) else text, 1, self.mask)); await self.w.drain()
        except (ConnectionError, OSError):
            self.closed = True
            raise ConnectionClosed("send failed")

    async def recv(self):
        msg = b""
        while True:
            try:
                fin, op, data = await read_frame(self.r, self.max_size)
            except (asyncio.IncompleteReadError, ConnectionError, OSError):
                self.closed = True
                raise ConnectionClosed("closed")
            if op == 8:
                self.closed = True
                raise ConnectionClosed("close frame")
            if op == 9:
                self.w.write(encode(data, 10, self.mask)); continue
            if op == 10:
                continue
            msg += data
            if fin:
                return msg.decode("utf-8", "replace")

    def __aiter__(self): return self
    async def __anext__(self):
        try:
            return await self.recv()
        except ConnectionClosed:
            raise StopAsyncIteration

    async def close(self):
        self.closed = True
        try:
            self.w.write(encode(b"", 8, self.mask)); await self.w.drain(); self.w.close()
        except Exception:
            pass


async def server_handshake(reader, writer):
    req = await reader.readuntil(b"\r\n\r\n")
    key = next((l.split(b":", 1)[1].strip() for l in req.split(b"\r\n") if l.lower().startswith(b"sec-websocket-key")), None)
    if not key:
        writer.write(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n\r\n"); await writer.drain(); return False
    acc = base64.b64encode(hashlib.sha1(key + GUID).digest())
    writer.write(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: " + acc + b"\r\n\r\n")
    await writer.drain()
    return True


async def client_connect(host, port, max_size=64 << 20):
    reader, writer = await asyncio.open_connection(host, port)
    key = base64.b64encode(os.urandom(16))
    writer.write(b"GET / HTTP/1.1\r\nHost: %s\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n\r\n" % (host.encode(), key))
    await writer.drain()
    resp = await reader.readuntil(b"\r\n\r\n")
    if b" 101 " not in resp.split(b"\r\n")[0]:
        raise ConnectionError(resp[:80])
    return Connection(reader, writer, True, max_size)
