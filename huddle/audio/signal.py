"""Delay estimation between two recordings of the same programme audio."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

SILENCE_RMS = 1e-4  # float audio in [-1, 1]; below this the TV is paused/muted


@dataclass
class LagEstimate:
    lag_s: float       # >0: `sig` hears things later than `ref` (sig's TV is behind)
    confidence: float  # peak height in noise-floor standard deviations


def rms(x: np.ndarray) -> float:
    return float(np.sqrt(np.mean(np.square(x, dtype=np.float64)))) if len(x) else 0.0


def estimate_lag(ref: np.ndarray, sig: np.ndarray, rate: int, max_lag_s: float) -> LagEstimate:
    """GCC-PHAT cross-correlation, searched over ±max_lag_s.

    PHAT weighting whitens the spectrum so the peak is sharp regardless of how
    loud or bassy the commentary/crowd is. Both clips should cover the same
    wall-clock window; the overlap at the largest lag is len - max_lag.
    """
    n = min(len(ref), len(sig))
    max_lag = int(max_lag_s * rate)
    if n == 0 or max_lag >= n:
        raise ValueError("clips must be longer than max_lag_s")
    ref = ref[:n] - np.mean(ref[:n])
    sig = sig[:n] - np.mean(sig[:n])
    nfft = 1 << (2 * n - 1).bit_length()
    cross = np.fft.rfft(sig, nfft) * np.conj(np.fft.rfft(ref, nfft))
    cross /= np.abs(cross) + 1e-12
    cc = np.fft.irfft(cross, nfft)
    window = np.concatenate((cc[-max_lag:], cc[: max_lag + 1]))  # lags -max..+max
    peak = int(np.argmax(window))
    # noise floor: everything except ±20 ms around the peak
    guard = max(1, int(0.02 * rate))
    mask = np.ones(len(window), bool)
    mask[max(0, peak - guard): peak + guard + 1] = False
    floor = window[mask]
    conf = float((window[peak] - floor.mean()) / (floor.std() + 1e-12))
    return LagEstimate(lag_s=(peak - max_lag) / rate, confidence=conf)
