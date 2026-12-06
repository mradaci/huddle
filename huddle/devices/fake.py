from __future__ import annotations

import logging
import time

from .base import Device

log = logging.getLogger(__name__)


class FakeDevice(Device):
    """Records pause/play timestamps instead of talking to hardware."""

    driver = "fake"

    def __init__(self, name: str, host: str | None = None, **kw: object) -> None:
        super().__init__(name, host, **kw)
        self.events: list[tuple[str, float]] = []

    async def pause(self) -> None:
        self.events.append(("pause", time.perf_counter()))
        log.info("[fake] %s PAUSE", self.name)

    async def play(self) -> None:
        self.events.append(("play", time.perf_counter()))
        log.info("[fake] %s PLAY", self.name)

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
