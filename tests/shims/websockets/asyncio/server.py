import asyncio
import contextlib

from _wscodec import Connection, server_handshake


@contextlib.asynccontextmanager
async def serve(handler, host, port, max_size=1 << 20, ping_interval=None, **kw):
    tasks = set()

    async def on_conn(reader, writer):
        try:
            ok = await server_handshake(reader, writer)
        except Exception:
            writer.close(); return
        if not ok:
            writer.close(); return
        ws = Connection(reader, writer, False, max_size)
        t = asyncio.current_task(); tasks.add(t)
        try:
            await handler(ws)
        finally:
            tasks.discard(t)
            with contextlib.suppress(Exception):
                await ws.close()

    server = await asyncio.start_server(on_conn, host, port)
    try:
        yield server
    finally:
        server.close()
        for t in list(tasks):
            t.cancel()
