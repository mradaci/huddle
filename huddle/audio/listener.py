"""`huddle listen`: runs next to a TV and serves its recent audio over HTTP.

Hardware: streaming box -> HDMI audio extractor -> TV, with the extractor's
analog/optical output going into a USB audio input on this machine (e.g. a
Raspberry Pi). Audio is downsampled to 8 kHz mono and kept for 60 s.

Endpoints:
  GET /time                      -> {"t": <listener clock>}
  GET /clip?start=..&end=..      -> int16 PCM for that listener-clock window (X-Rate header)
  GET /status                    -> level / span info, handy for checking the wiring
"""
from __future__ import annotations

import logging
import time

import numpy as np
from fastapi import FastAPI, HTTPException, Response

from .ring import RingBuffer

log = logging.getLogger(__name__)
RATE = 8000
CLOCK = time.monotonic


def build_listener_app(ring: RingBuffer, clock=CLOCK) -> FastAPI:
    app = FastAPI(title="Huddle listener")

    @app.get("/time")
    async def get_time():
        return {"t": clock()}

    @app.get("/clip")
    async def clip(start: float, end: float):
        if not 0 < end - start <= 120:
            raise HTTPException(400, "window must be 0-120 s")
        x = ring.read(start, end)
        if x is None:
            raise HTTPException(416, "window not in buffer (too old, too new, or still filling)")
        pcm = (np.clip(x, -1, 1) * 32767).astype("<i2").tobytes()
        return Response(pcm, media_type="application/octet-stream", headers={"X-Rate": str(ring.rate)})

    @app.get("/status")
    async def status():
        span = ring.span()
        return {"rate": ring.rate, "level": ring.level(), "seconds_buffered": 0 if span is None else span[1] - span[0]}

    return app


def start_capture(ring: RingBuffer, device: str | int | None, device_rate: int = 48000):
    """Start a sounddevice input stream writing into `ring`. Returns the stream."""
    import sounddevice as sd

    if device_rate % ring.rate:
        raise ValueError(f"device rate {device_rate} must be a multiple of {ring.rate}")
    factor = device_rate // ring.rate
    block = factor * 80  # 10 ms at 8 kHz

    def callback(indata, frames, _time_info, status):
        now = CLOCK()
        if status:
            log.debug("audio status: %s", status)
        mono = indata.mean(axis=1, dtype=np.float32)
        usable = (len(mono) // factor) * factor
        ring.write(mono[:usable].reshape(-1, factor).mean(axis=1), now)  # box-filter decimation

    stream = sd.InputStream(device=device, channels=1, samplerate=device_rate, blocksize=block,
                            dtype="float32", callback=callback, latency="low")
    stream.start()
    return stream


def list_devices() -> str:
    import sounddevice as sd

    return str(sd.query_devices())
