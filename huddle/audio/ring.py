"""Timestamped audio ring buffer used by the listener."""
from __future__ import annotations

import threading
from collections import deque

import numpy as np


class RingBuffer:
    """Keeps the last `seconds` of mono float32 audio and maps clock time to samples.

    Audio callbacks arrive late by a variable scheduling delay, so each write
    gives one noisy observation of "the clock time of sample 0". The smallest
    recent observation is the least-delayed one; using a sliding window of
    recent writes also tracks slow drift between the audio crystal and the
    system clock.
    """

    def __init__(self, rate: int, seconds: float = 60.0, window_writes: int = 400) -> None:
        self.rate = rate
        self.buf = np.zeros(int(rate * seconds), np.float32)
        self.written = 0  # total samples ever written
        self._origin_obs: deque[float] = deque(maxlen=window_writes)
        self._lock = threading.Lock()

    def write(self, samples: np.ndarray, t_last: float) -> None:
        """`t_last`: clock time at which the last of `samples` was captured (or later)."""
        samples = np.asarray(samples, np.float32)
        with self._lock:
            size = len(self.buf)
            if len(samples) >= size:
                samples = samples[-size:]
            start = self.written % size
            first = min(len(samples), size - start)
            self.buf[start:start + first] = samples[:first]
            self.buf[: len(samples) - first] = samples[first:]
            self.written += len(samples)
            self._origin_obs.append(t_last - (self.written - 1) / self.rate)

    def origin(self) -> float | None:
        with self._lock:
            return min(self._origin_obs) if self._origin_obs else None

    def span(self) -> tuple[float, float] | None:
        """Clock-time range currently held."""
        o = self.origin()
        if o is None:
            return None
        with self._lock:
            first = max(0, self.written - len(self.buf))
            return o + first / self.rate, o + (self.written - 1) / self.rate

    def read(self, start: float, end: float) -> np.ndarray | None:
        """Samples for clock times [start, end), or None if not fully held."""
        o = self.origin()
        if o is None or end <= start:
            return None
        i0 = round((start - o) * self.rate)
        i1 = i0 + round((end - start) * self.rate)
        with self._lock:
            size = len(self.buf)
            if i0 < max(0, self.written - size) or i1 > self.written:
                return None
            idx = np.arange(i0, i1) % size
            return self.buf[idx].copy()

    def level(self, seconds: float = 1.0) -> float:
        with self._lock:
            n = min(self.written, int(seconds * self.rate), len(self.buf))
            if n == 0:
                return 0.0
            idx = np.arange(self.written - n, self.written) % len(self.buf)
            x = self.buf[idx]
        return float(np.sqrt(np.mean(np.square(x, dtype=np.float64))))
