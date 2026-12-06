from __future__ import annotations

import time
from abc import ABC, abstractmethod


class Device(ABC):
    """A streaming box that can be paused/resumed over the LAN."""

    driver = "base"

    def __init__(self, name: str, host: str | None = None, **_: object) -> None:
        self.name = name
        self.host = host
        self.online: bool | None = None
        self.latency_s: float | None = None  # last measured command round-trip

    @abstractmethod
    async def pause(self) -> None: ...

    @abstractmethod
    async def play(self) -> None: ...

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

    async def close(self) -> None:
        pass

    def describe(self) -> dict:
        return {
            "name": self.name,
            "driver": self.driver,
            "host": self.host,
            "online": self.online,
            "latency_ms": None if self.latency_s is None else round(self.latency_s * 1000),
        }
