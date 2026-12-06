"""Server-side handles on listeners: real ones over HTTP, simulated ones for --simulate."""
from __future__ import annotations

import asyncio
import time
from typing import Protocol

import httpx
import numpy as np

SERVER_CLOCK = time.monotonic


class Listener(Protocol):
    async def clock_offset(self) -> float:
        """listener_clock - server_clock, in seconds."""

    async def clip(self, start: float, end: float) -> tuple[np.ndarray, int] | None:
        """Audio for a window on the *listener's* clock, or None if unavailable."""

    async def close(self) -> None: ...


class HttpListener:
    def __init__(self, url: str, timeout: float = 5.0, probes: int = 5) -> None:
        self.url = url.rstrip("/")
        self.probes = probes
        self._client = httpx.AsyncClient(base_url=self.url, timeout=timeout)

    async def clock_offset(self) -> float:
        """Cristian's algorithm: keep the probe with the shortest round trip."""
        best: tuple[float, float] | None = None
        for _ in range(self.probes):
            t0 = SERVER_CLOCK()
            r = await self._client.get("/time")
            t1 = SERVER_CLOCK()
            r.raise_for_status()
            rtt, off = t1 - t0, r.json()["t"] - (t0 + t1) / 2
            if best is None or rtt < best[0]:
                best = (rtt, off)
        return best[1]

    async def clip(self, start: float, end: float):
        r = await self._client.get("/clip", params={"start": start, "end": end})
        if r.status_code == 416:
            return None
        r.raise_for_status()
        x = np.frombuffer(r.content, "<i2").astype(np.float32) / 32767
        return x, int(r.headers["X-Rate"])

    async def close(self) -> None:
        await self._client.aclose()


class SimProgram:
    """Deterministic stand-in for the game's audio: noise with a speech-like envelope."""

    BLOCK = 4000

    def __init__(self, rate: int = 8000, seed: int = 7) -> None:
        self.rate = rate
        self.seed = seed

    def samples(self, k: np.ndarray) -> np.ndarray:
        out = np.zeros(len(k), np.float32)
        ok = k >= 0
        blocks = k[ok] // self.BLOCK
        vals = np.empty(ok.sum(), np.float32)
        for b in np.unique(blocks):
            rng = np.random.default_rng((self.seed, int(b)))
            data = rng.standard_normal(self.BLOCK).astype(np.float32) * rng.uniform(0.05, 0.4)
            sel = blocks == b
            vals[sel] = data[k[ok][sel] % self.BLOCK]
        out[ok] = vals
        return out


class SimListener:
    """Hears a simulated TV whose box is a FakeDevice.

    The TV shows the programme `delay` seconds late. Every pause on the
    FakeDevice (and every simulated rebuffer) freezes it, outputs silence and
    adds the stall to its delay, just like a real box.
    """

    def __init__(self, device, program: SimProgram, start_delay: float, t0: float,
                 rebuffers: list[tuple[float, float]] | None = None) -> None:
        self.device = device
        self.program = program
        self.start_delay = start_delay
        self.t0 = t0  # server-clock time at which programme sample 0 aired at the source
        self.rebuffers = rebuffers or []  # (server time, duration)
        self._pc_off = time.perf_counter() - SERVER_CLOCK()  # FakeDevice stamps perf_counter

    def stalls(self, until: float) -> list[tuple[float, float]]:
        out, start = [], None
        for kind, t in self.device.events:
            t -= self._pc_off
            if kind == "pause" and start is None:
                start = t
            elif kind == "play" and start is not None:
                out.append((start, t))
                start = None
        if start is not None:
            out.append((start, until))
        out += [(t, t + d) for t, d in self.rebuffers if t < until]
        return sorted(out)

    def delay_at(self, t: float) -> float:
        return self.start_delay + sum(min(e, t) - s for s, e in self.stalls(t) if s < t)

    async def clock_offset(self) -> float:
        return 0.0

    async def clip(self, start: float, end: float):
        rate = self.program.rate
        ts = start + np.arange(round((end - start) * rate)) / rate
        if ts[-1] > SERVER_CLOCK():
            return None
        stalls = self.stalls(end)
        delay = np.full(len(ts), self.start_delay)
        silent = np.zeros(len(ts), bool)
        for s, e in stalls:
            delay += np.clip(ts - s, 0, e - s)
            silent |= (ts >= s) & (ts < e)
        k = np.floor((ts - self.t0 - delay) * rate).astype(np.int64)
        x = self.program.samples(k)
        x[silent] = 0
        await asyncio.sleep(0)
        return x, rate

    async def close(self) -> None:
        pass
