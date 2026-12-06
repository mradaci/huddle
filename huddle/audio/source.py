"""AudioXCorrSource: an OffsetSource that measures leads from each TV's audio."""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field

import numpy as np

from .clients import SERVER_CLOCK, Listener
from .signal import SILENCE_RMS, estimate_lag, rms

log = logging.getLogger(__name__)


@dataclass
class TvReading:
    state: str                     # ok | offline | buffering | silent | unsure
    lead_s: float | None = None
    confidence: float | None = None
    detail: str = ""


@dataclass
class Measurement:
    at: float
    readings: dict[str, TvReading] = field(default_factory=dict)

    def leads(self) -> dict[str, float]:
        return {tv: r.lead_s for tv, r in self.readings.items() if r.state == "ok"}


class AudioXCorrSource:
    """Pulls the same wall-clock window from every listener and cross-correlates.

    TVs whose listener is unreachable, silent (paused, muted, cable out) or
    doesn't match the others (e.g. showing a different ad) are left out of
    `leads()`, so they are never touched by an automatic sync; the manual tap
    flow still covers them.
    """

    def __init__(self, listeners: dict[str, Listener], clip_s: float = 30.0, max_lag_s: float = 15.0,
                 min_confidence: float = 12.0, audio_offsets_ms: dict[str, float] | None = None,
                 margin_s: float = 0.5) -> None:
        if max_lag_s >= clip_s:
            raise ValueError("max_lag_s must be smaller than clip_s")
        self.listeners = listeners
        self.clip_s = clip_s
        self.max_lag_s = max_lag_s
        self.min_confidence = min_confidence
        self.audio_offsets_ms = audio_offsets_ms or {}
        self.margin_s = margin_s
        self.last: Measurement | None = None

    # -- OffsetSource -------------------------------------------------------

    def leads(self) -> dict[str, float]:
        if self.last is None:
            return {}
        leads = self.last.leads()
        return leads if len(leads) >= 2 else {}

    def spread(self) -> dict[str, float]:
        return {}

    def reset(self) -> None:
        self.last = None

    # -- measuring ----------------------------------------------------------

    async def _fetch(self, tv: str, start: float, end: float):
        lst = self.listeners[tv]
        try:
            off = await lst.clock_offset()
            got = await lst.clip(start + off, end + off)
        except Exception as e:
            return TvReading("offline", detail=str(e) or type(e).__name__)
        if got is None:
            return TvReading("buffering", detail="listener doesn't have that window yet")
        x, rate = got
        if rms(x) < SILENCE_RMS:
            return TvReading("silent", detail="no audio (paused, muted or unplugged)")
        return x, rate

    async def measure(self) -> Measurement:
        end = SERVER_CLOCK() - self.margin_s
        start = end - self.clip_s
        tvs = list(self.listeners)
        fetched = await asyncio.gather(*(self._fetch(tv, start, end) for tv in tvs))
        m = Measurement(at=SERVER_CLOCK())
        clips = {}
        for tv, f in zip(tvs, fetched):
            if isinstance(f, TvReading):
                m.readings[tv] = f
            else:
                clips[tv] = f
        rates = {r for _, r in clips.values()}
        if len(rates) > 1:
            raise ValueError(f"listeners use different sample rates: {rates}")
        if len(clips) >= 2:
            readings = await asyncio.to_thread(self._correlate, clips)
            m.readings.update(readings)
        else:
            for tv in clips:
                m.readings[tv] = TvReading("unsure", detail="no other TV to compare with")
        self.last = m
        log.info("audio: %s", {tv: (r.state, r.lead_s and round(r.lead_s, 3)) for tv, r in m.readings.items()})
        return m

    def _correlate(self, clips: dict[str, tuple[np.ndarray, int]]) -> dict[str, TvReading]:
        # Reference = the loudest clip (least likely to be a quiet/odd one).
        ref = max(clips, key=lambda tv: rms(clips[tv][0]))
        ref_x, rate = clips[ref]
        delays = {ref: 0.0}
        out: dict[str, TvReading] = {}
        for tv, (x, _) in clips.items():
            if tv == ref:
                continue
            est = estimate_lag(ref_x, x, rate, self.max_lag_s)
            if est.confidence < self.min_confidence:
                out[tv] = TvReading("unsure", confidence=est.confidence,
                                    detail="audio doesn't match (different ad? check the cable)")
                continue
            out[tv] = TvReading("ok", confidence=est.confidence)
            delays[tv] = est.lag_s
        # Per-TV calibration: positive audio_offset_ms = this TV's chain is later than its audio says.
        for tv in delays:
            delays[tv] += self.audio_offsets_ms.get(tv, 0.0) / 1000
        slowest = max(delays.values())
        for tv, d in delays.items():
            reading = out.get(tv) or TvReading("ok")
            reading.lead_s = slowest - d
            out[tv] = reading
        out[ref].detail = "the other TVs were compared against this one"
        return out
