import asyncio
import time

import pytest

from huddle.devices import FakeDevice
from huddle.sync import HoldTooLong, SyncEngine


class SlowFake(FakeDevice):
    """Fake whose commands take `rtt` seconds and land halfway through."""

    def __init__(self, name, rtt):
        super().__init__(name)
        self.rtt = rtt

    async def pause(self):
        await asyncio.sleep(self.rtt / 2)
        await super().pause()
        await asyncio.sleep(self.rtt / 2)

    async def play(self):
        await asyncio.sleep(self.rtt / 2)
        await super().play()
        await asyncio.sleep(self.rtt / 2)


def engine(*devs, **kw):
    return SyncEngine({d.name: d for d in devs}, **kw)


def test_plan_deadband_and_reference():
    e = engine(FakeDevice("A"), FakeDevice("B"), FakeDevice("C"), deadband_s=0.25)
    holds, skipped = e.plan({"A": 2.0, "B": 0.0, "C": 0.1})
    assert holds == {"A": 2.0}
    assert skipped["B"] == "reference"
    assert "deadband" in skipped["C"]


async def test_align_holds_match_leads_concurrently():
    a, b, c = FakeDevice("A"), FakeDevice("B"), FakeDevice("C")
    e = engine(a, b, c)
    t0 = time.perf_counter()
    res = await e.align({"A": 0.6, "B": 0.0, "C": 0.3})
    elapsed = time.perf_counter() - t0
    assert a.holds() == [pytest.approx(0.6, abs=0.02)]
    assert c.holds() == [pytest.approx(0.3, abs=0.02)]
    assert b.events == []
    assert elapsed < 0.7  # ran in parallel, not 0.9s in series
    assert set(res.holds) == {"A", "C"}


async def test_network_latency_cancels_out():
    a = SlowFake("A", rtt=0.15)
    e = engine(a, FakeDevice("B"))
    await e.align({"A": 0.5, "B": 0.0})
    # time between the box receiving pause and receiving play
    assert a.holds() == [pytest.approx(0.5, abs=0.02)]


async def test_long_hold_needs_confirm():
    e = engine(FakeDevice("A"), FakeDevice("B"), max_hold_s=1.0)
    with pytest.raises(HoldTooLong):
        await e.align({"A": 5.0, "B": 0.0})


async def test_one_failing_device_does_not_block_others():
    class Broken(FakeDevice):
        async def pause(self):
            raise ConnectionError("box offline")

    a, bad = FakeDevice("A"), Broken("X")
    e = engine(a, bad, FakeDevice("B"))
    res = await e.align({"A": 0.3, "X": 0.3, "B": 0.0})
    assert "X" in res.errors and "A" in res.holds
    assert a.holds() == [pytest.approx(0.3, abs=0.02)]
