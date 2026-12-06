from __future__ import annotations

import logging
import re
import time
import xml.etree.ElementTree as ET

import httpx

from .base import Device, NowPlaying

log = logging.getLogger(__name__)


class RokuDevice(Device):
    """Roku External Control Protocol (HTTP on port 8060).

    Requires Settings > System > Advanced system settings >
    Control by mobile apps > Network access = Default/Permissive.

    ECP has no discrete pause/play, only the Play *toggle* key, so a stray
    toggle can leave the TV paused. To avoid that:
      * pause() checks /query/media-player first and does nothing if the box
        is already paused (play() then leaves it alone too);
      * play() only toggles if we paused the box ourselves;
      * if a toggle may or may not have landed (the request errored), the next
        play() re-reads the player state instead of toggling blindly.
    """

    driver = "roku"

    def __init__(self, name: str, host: str, **kw: object) -> None:
        super().__init__(name, host, **kw)
        self._client = httpx.AsyncClient(base_url=f"http://{host}:8060", timeout=3.0)
        self._paused_by_us = False  # our pause toggle was sent (maybe landed)
        self._unsure = False        # the last toggle errored; real state unknown

    async def _key(self, key: str) -> None:
        r = await self._client.post(f"/keypress/{key}")
        r.raise_for_status()

    async def state(self) -> str | None:
        """Player state ('play', 'pause', 'buffering', 'close', ...) or None."""
        r = await self._client.get("/query/media-player")
        r.raise_for_status()
        try:
            return ET.fromstring(r.text).get("state")
        except ET.ParseError:
            return None

    async def pause(self) -> float | None:
        try:
            state = await self.state()
        except httpx.HTTPError:
            state = None  # can't tell; toggle as before (it fails too if the box is gone)
        if state == "pause":
            log.warning("%s is already paused; not toggling", self.name)
            return None
        sent = time.perf_counter()
        self._paused_by_us = self._unsure = True
        await self._key("Play")
        self._unsure = False
        return sent

    async def play(self) -> None:
        if not self._paused_by_us:
            return  # we didn't pause it; a toggle here would pause it
        if self._unsure:
            state = await self.state()
            if state in ("play", "buffering"):
                self._paused_by_us = self._unsure = False
                return
            if state != "pause":
                raise RuntimeError(f"can't tell whether it is paused (player state {state!r})")
        self._unsure = True
        await self._key("Play")
        self._paused_by_us = self._unsure = False

    _STATES = {"play": "playing", "pause": "paused", "buffer": "buffering", "startup": "buffering",
               "open": "buffering", "close": "idle", "stop": "idle", "none": "idle"}

    async def _now_playing(self) -> NowPlaying:
        """ECP reports the app and player state, but not the programme title."""
        app_r = await self._client.get("/query/active-app")
        app_r.raise_for_status()
        app_el = ET.fromstring(app_r.text).find("app")
        app = (app_el.text or "").strip() if app_el is not None else None
        if not app or app == "Roku":  # home screen / screensaver
            return NowPlaying(state="idle", app=None)
        pl = await self._client.get("/query/media-player")
        pl.raise_for_status()
        root = ET.fromstring(pl.text)
        pos = root.findtext("position") or ""
        m = re.match(r"\s*(\d+)\s*ms", pos)
        return NowPlaying(state=self._STATES.get(root.get("state", ""), "unknown"), app=app,
                          position_s=int(m.group(1)) / 1000 if m else None)

    async def _ping(self) -> None:
        r = await self._client.get("/query/device-info")
        r.raise_for_status()

    async def close(self) -> None:
        await self._client.aclose()
