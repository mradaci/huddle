from __future__ import annotations

import asyncio

from .base import Device


class AppleTVDevice(Device):
    """Apple TV via pyatv. Pair once with `huddle pair-appletv <name>`."""

    driver = "appletv"

    def __init__(self, name: str, host: str, credentials: str | None = None, **kw: object) -> None:
        super().__init__(name, host, **kw)
        self.credentials = credentials
        self._atv = None
        self._lock = asyncio.Lock()

    async def _connect(self):
        async with self._lock:
            if self._atv is not None:
                return self._atv
            import pyatv
            from pyatv.const import Protocol

            loop = asyncio.get_running_loop()
            confs = await pyatv.scan(loop, hosts=[self.host], timeout=5)
            if not confs:
                raise ConnectionError(f"Apple TV not found at {self.host}")
            conf = confs[0]
            if self.credentials:
                conf.set_credentials(Protocol.Companion, self.credentials)
            self._atv = await pyatv.connect(conf, loop)
            return self._atv

    async def _call(self, method: str) -> None:
        try:
            atv = await self._connect()
            await getattr(atv.remote_control, method)()
        except Exception:
            await self.close()  # drop the stale connection; next call reconnects
            raise

    async def pause(self) -> None:
        await self._call("pause")

    async def play(self) -> None:
        await self._call("play")

    async def _ping(self) -> None:
        await self._connect()

    async def close(self) -> None:
        if self._atv is not None:
            self._atv.close()
            self._atv = None
