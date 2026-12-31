"""A proxy that loses answers of MongoDB: the server receives the command and does it."""

import asyncio
import struct
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager


class Proxy:
    def __init__(self, host: str, port: int) -> None:
        self._target = (host, port)
        self.url = ""
        self.lose: Callable[[bytes], bool] | None = None
        """Which commands lose their answers."""
        self.times = 0
        self.lost = 0
        self.down = False
        self.tasks: set[asyncio.Task[None] | None] = set()

    def drop(self, lose: Callable[[bytes], bool], times: int) -> None:
        self.lose, self.times, self.lost = lose, times, 0

    async def _message(self, reader: asyncio.StreamReader) -> bytes:
        size = await reader.readexactly(4)
        return size + await reader.readexactly(struct.unpack("<i", size)[0] - 4)

    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        upstream = None
        self.tasks.add(asyncio.current_task())
        try:
            if self.down:
                return
            server, upstream = await asyncio.open_connection(*self._target)
            while True:
                request = await self._message(reader)
                if self.down:
                    return
                upstream.write(request)
                exhaust = b"exhaustAllowed" in request or b"topologyVersion" in request
                answer = await self._message(server)
                if self.lose and self.lost < self.times and self.lose(request):
                    self.lost += 1
                    return
                writer.write(answer)
                await writer.drain()
                while exhaust and struct.unpack("<i", answer[16:20])[0] & 2:
                    answer = await self._message(server)
                    writer.write(answer)
        except asyncio.IncompleteReadError, ConnectionError, asyncio.CancelledError:
            pass
        finally:
            self.tasks.discard(asyncio.current_task())
            writer.close()
            if upstream is not None:
                upstream.close()


@asynccontextmanager
async def proxy(host: str, port: int) -> AsyncIterator[Proxy]:
    middle = Proxy(host, port)
    server = await asyncio.start_server(middle.serve, "127.0.0.1", 0)
    middle.url = f"mongodb://127.0.0.1:{server.sockets[0].getsockname()[1]}/?directConnection=true"
    try:
        yield middle
    finally:
        server.close()
        for task in list(middle.tasks):
            if task is not None:
                task.cancel()
        await asyncio.sleep(0)
