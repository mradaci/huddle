from __future__ import annotations

import logging
import time

from .base import Device, NowPlaying

log = logging.getLogger(__name__)


class FakeDevice(Device):
    """Records pause/play timestamps instead of talking to hardware."""

    driver = "fake"

    def __init__(self, name: str, host: str | None = None, sim_app: str | None = "YouTube TV",
                 sim_title: str | None = "Hawks at Comets", **kw: object) -> None:
        super().__init__(name, host, **kw)
        self.events: list[tuple[str, float]] = []
        self.sim_app = sim_app
        self.sim_title = sim_title
        self.sim_state: str | None = None  # force a state (tests / demos), else derived from events

    async def pause(self) -> None:
        self.events.append(("pause", time.perf_counter()))
        log.info("[fake] %s PAUSE", self.name)

    async def play(self) -> None:
        self.events.append(("play", time.perf_counter()))
        log.info("[fake] %s PLAY", self.name)

    async def _now_playing(self) -> NowPlaying:
        state = self.sim_state or ("paused" if self.events and self.events[-1][0] == "pause" else "playing")
        return NowPlaying(state=state, app=self.sim_app, title=self.sim_title)

    def holds(self) -> list[float]:
        """Durations between each pause and the following play."""
        out, start = [], None
        for kind, t in self.events:
            if kind == "pause":
                start = t
            elif kind == "play" and start is not None:
                out.append(t - start)
                start = None
        return out
