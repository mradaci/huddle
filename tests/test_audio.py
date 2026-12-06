import asyncio

import numpy as np
import pytest

from huddle.audio.clients import SERVER_CLOCK, SimListener, SimProgram
from huddle.audio.listener import build_listener_app
from huddle.audio.ring import RingBuffer
from huddle.audio.signal import estimate_lag
from huddle.audio.source import AudioXCorrSource
from huddle.controller import Controller
from huddle.devices import FakeDevice

RATE = 8000


def program(seconds, seed=3):
    p = SimProgram(seed=seed)
    return p.samples(np.arange(int(seconds * RATE)))


# -- signal -------------------------------------------------------------------

@pytest.mark.parametrize("delay_s", [0.0, 0.137, 2.5, -4.25, 11.0])
def test_estimate_lag_recovers_delay(delay_s):
    src = program(60)
    n, base = 20 * RATE, 30 * RATE
    ref = src[base: base + n]
    d = int(round(delay_s * RATE))
    sig = src[base - d: base - d + n] + np.random.default_rng(0).normal(0, 0.05, n).astype(np.float32)
    est = estimate_lag(ref, sig, RATE, max_lag_s=12)
    assert est.lag_s == pytest.approx(delay_s, abs=1 / RATE)
    assert est.confidence > 30


def test_unrelated_audio_has_low_confidence():
    a, b = program(20, seed=1), program(20, seed=2)  # e.g. two different ads
    assert estimate_lag(a, b, RATE, max_lag_s=8).confidence < 8


# -- ring buffer / listener ---------------------------------------------------------

def test_ring_buffer_maps_clock_time_to_samples():
    ring = RingBuffer(RATE, seconds=5)
    src = program(10)
    t = 100.0
    for i in range(0, 8 * RATE, 80):  # 10 ms blocks, delivered with jitter
        block = src[i:i + 80]
        jitter = 0.003 if (i // 80) % 7 else 0.0
        ring.write(block, t + (i + 79) / RATE + jitter)
    x = ring.read(t + 4.0, t + 6.0)
    assert x is not None and len(x) == 2 * RATE
    assert np.array_equal(x, src[4 * RATE: 6 * RATE])
    assert ring.read(t + 1.0, t + 2.0) is None   # too old (only 5 s kept)
    assert ring.read(t + 7.5, t + 9.0) is None   # not captured yet


def test_listener_http_api():
    from fastapi.testclient import TestClient

    ring = RingBuffer(RATE, seconds=10)
    ring.write(program(5), 5.0)
    c = TestClient(build_listener_app(ring, clock=lambda: 42.0))
    assert c.get("/time").json() == {"t": 42.0}
    r = c.get("/clip", params={"start": 1.0, "end": 3.0})
    assert r.status_code == 200 and r.headers["X-Rate"] == "8000" and len(r.content) == 2 * 2 * RATE
    assert c.get("/clip", params={"start": 8.0, "end": 9.0}).status_code == 416
    assert c.get("/status").json()["level"] > 0


# -- source with simulated TVs ------------------------------------------------------

def sim_setup(delays, **kw):
    devs = {f"TV{i}": FakeDevice(f"TV{i}") for i in range(len(delays))}
    prog = SimProgram()
    now = SERVER_CLOCK()
    lst = {n: SimListener(d, prog, start_delay=delays[i], t0=now - 600) for i, (n, d) in enumerate(devs.items())}
    return devs, AudioXCorrSource(lst, clip_s=10, max_lag_s=5, **kw)


async def test_source_measures_leads_from_audio():
    _, src = sim_setup([0.4, 2.9, 1.15])
    m = await src.measure()
    assert all(r.state == "ok" for r in m.readings.values())
    assert src.leads() == pytest.approx({"TV0": 2.5, "TV1": 0.0, "TV2": 1.75}, abs=0.002)


async def test_offline_and_silent_tvs_are_left_out():
    devs, src = sim_setup([0.0, 1.0, 2.0])

    class Dead:
        async def clock_offset(self):
            raise ConnectionError("no route to host")

        async def close(self):
            pass

    src.listeners["TV2"] = Dead()
    devs["TV1"].events.append(("pause", __import__("time").perf_counter() - 30))  # paused -> silent
    m = await src.measure()
    assert m.readings["TV2"].state == "offline"
    assert m.readings["TV1"].state == "silent"
    assert src.leads() == {}  # only one usable TV: nothing to compare


async def test_calibration_offset_applied():
    _, src = sim_setup([1.0, 1.0], audio_offsets_ms={"TV0": 200})
    await src.measure()
    assert src.leads()["TV1"] == pytest.approx(0.2, abs=0.002)


# -- controller auto loop -----------------------------------------------------------

async def test_auto_check_syncs_simulated_tvs_and_falls_back():
    devs = {n: FakeDevice(n) for n in ("A", "B", "C")}
    from huddle.audio.sim import simulated_listeners

    lst = simulated_listeners(devs, start_delays=[0.0, 0.9, 0.3], rebuffer_every_s=0)
    src = AudioXCorrSource(lst, clip_s=3, max_lag_s=1.5, margin_s=0.1)
    ctl = Controller(devs, audio=src, auto_enabled=True)

    state = await ctl.auto_check()
    assert state["code"] == "synced"
    assert devs["A"].holds() == [pytest.approx(0.9, abs=0.03)]
    assert devs["C"].holds() == [pytest.approx(0.6, abs=0.03)]
    assert devs["B"].events == []

    # straight after a pause the audio window is stale: it must wait
    assert (await ctl.auto_check())["code"] == "settling"

    # once the window no longer contains the pause, every TV reads as in sync
    await asyncio.sleep(ctl.settle_remaining() + 0.05)
    assert (await ctl.auto_check())["code"] == "in_sync"
    assert all(t["audio"]["state"] == "ok" for t in ctl.status()["tvs"])

    # manual taps keep working alongside auto
    ctl.taps.taps = {"A": [1.0], "B": [1.5], "C": [1.5]}
    res = await ctl.sync()
    assert set(res["holds"]) == {"A"}


async def test_big_gap_needs_confirm():
    devs = {n: FakeDevice(n) for n in ("A", "B")}
    from huddle.audio.sim import simulated_listeners

    lst = simulated_listeners(devs, start_delays=[0.0, 2.0], rebuffer_every_s=0)
    ctl = Controller(devs, max_hold_s=1.0, audio=AudioXCorrSource(lst, clip_s=6, max_lag_s=3))
    assert (await ctl.auto_check())["code"] == "needs_confirm"
    assert devs["A"].events == []
    assert (await ctl.auto_check(confirm=True))["code"] == "synced"
    assert devs["A"].holds() == [pytest.approx(2.0, abs=0.03)]


async def test_no_listeners_means_manual_only():
    ctl = Controller({"A": FakeDevice("A"), "B": FakeDevice("B")})
    assert ctl.status()["auto"]["available"] is False
    with pytest.raises(Exception):
        ctl.set_auto(True)


async def test_http_listener_round_trip_and_clock_offset():
    import httpx

    from huddle.audio.clients import HttpListener

    ring = RingBuffer(RATE, seconds=20)
    skew = 1000.0  # listener clock runs 1000 s ahead of the server's
    now = SERVER_CLOCK()
    src = program(12)
    ring.write(src, now + skew)  # last sample captured "now" on the listener clock
    app = build_listener_app(ring, clock=lambda: SERVER_CLOCK() + skew)

    lst = HttpListener("http://listener")
    await lst._client.aclose()
    lst._client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://listener")
    off = await lst.clock_offset()
    assert off == pytest.approx(skew, abs=0.01)
    x, rate = await lst.clip(now - 5 + off, now - 3 + off)
    assert rate == RATE and len(x) == 2 * RATE
    # int16 transport: within quantisation of the original
    start = len(src) - 1 - round((5 + (off - skew)) * RATE)
    assert np.allclose(x, src[start:start + 2 * RATE], atol=2e-4)
    assert await lst.clip(now - 30 + off, now - 28 + off) is None
    await lst.close()
