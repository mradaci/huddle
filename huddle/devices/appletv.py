from __future__ import annotations

import asyncio
import logging

from .base import Device, NowPlaying

log = logging.getLogger(__name__)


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
            atv = await pyatv.connect(conf, loop)
            atv.listener = self  # pyatv keeps only a weak ref; self outlives the connection
            self._atv = atv
            return atv

    # pyatv DeviceListener callbacks: forget a dead connection so the next
    # call (or ping) reconnects instead of reporting a stale "online".
    def connection_lost(self, exception: Exception) -> None:
        log.warning("%s: connection lost (%s)", self.name, exception)
        self._atv = None
        self.online = False

    def connection_closed(self) -> None:
        self._atv = None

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

    async def _now_playing(self) -> NowPlaying:
        from pyatv.const import DeviceState

        atv = await self._connect()
        p = await atv.metadata.playing()
        state = {DeviceState.Playing: "playing", DeviceState.Paused: "paused", DeviceState.Loading: "buffering",
                 DeviceState.Seeking: "buffering", DeviceState.Idle: "idle", DeviceState.Stopped: "idle"}
        try:
            app = atv.metadata.app
            app_name = app.name if app else None
        except Exception:  # not supported on every tvOS/protocol combination
            app_name = None
        title = p.title or p.series_name or None
        return NowPlaying(state=state.get(p.device_state, "unknown"), app=app_name, title=title,
                          position_s=float(p.position) if p.position is not None else None)

    async def close(self) -> None:
        atv, self._atv = self._atv, None
        if atv is not None:
            pending = atv.close()  # returns the tasks doing the teardown
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
