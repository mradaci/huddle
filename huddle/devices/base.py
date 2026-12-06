from __future__ import annotations

import time
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass

PLAYBACK_STATES = ("playing", "paused", "buffering", "idle", "unknown")


@dataclass
class NowPlaying:
    """What a box says it's showing. Every field is best-effort: many apps
    don't report a title, and some boxes don't report the app."""

    state: str = "unknown"          # one of PLAYBACK_STATES
    app: str | None = None          # e.g. "YouTube TV"
    title: str | None = None        # e.g. "Hawks at Comets"
    position_s: float | None = None

    def as_dict(self) -> dict:
        return asdict(self)


class Device(ABC):
    """A streaming box that can be paused/resumed over the LAN.

    Drivers only talk to the box. Ordering (no ping during a hold, no two
    holds on one box) and the "never leave a box paused" retries live in
    `SyncEngine`, so drivers stay simple.
    """

    driver = "base"

    def __init__(self, name: str, host: str | None = None, **_: object) -> None:
        self.name = name
        self.host = host
        self.online: bool | None = None
        self.latency_s: float | None = None  # last measured command round-trip
        self.now_playing: NowPlaying | None = None  # last successful report
        self.now_playing_at: float | None = None    # time.monotonic() of that report

    @abstractmethod
    async def pause(self) -> float | None:
        """Pause playback.

        If the driver does some I/O before it sends the actual pause command
        (e.g. a state query), return `time.perf_counter()` taken just before
        sending it, so the hold timer starts at the right moment. Otherwise
        return None.
        """

    @abstractmethod
    async def play(self) -> None:
        """Resume playback. Must be safe to call again if a previous call
        failed part-way (the engine retries it)."""

    async def _ping(self) -> None:
        """Cheap request that proves the box is reachable. Override per driver."""

    async def ping(self) -> bool:
        start = time.perf_counter()
        try:
            await self._ping()
        except Exception:
            self.online = False
            return False
        self.latency_s = time.perf_counter() - start
        self.online = True
        return True

    async def _now_playing(self) -> NowPlaying | None:
        """Ask the box what it's playing. Override per driver; None = not supported."""
        return None

    async def refresh_now_playing(self) -> NowPlaying | None:
        """Update `now_playing`; errors are swallowed (it's informational)."""
        try:
            np_ = await self._now_playing()
        except Exception:
            return self.now_playing
        if np_ is not None:
            self.now_playing, self.now_playing_at = np_, time.monotonic()
        return np_

    async def close(self) -> None:
        pass

    def describe(self) -> dict:
        return {
            "name": self.name,
            "driver": self.driver,
            "host": self.host,
            "online": self.online,
            "latency_ms": None if self.latency_s is None else round(self.latency_s * 1000),
            "playing": self.now_playing.as_dict() if self.now_playing else None,
        }
