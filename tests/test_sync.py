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


# -- concurrency and "never leave a box paused" ----------------------------

from huddle.sync import Busy, ResumeFailed  # noqa: E402


async def test_plan_rebases_leads_on_slowest():
    e = engine(FakeDevice("A"), FakeDevice("B"))
    holds, skipped = e.plan({"A": 12.0, "B": 10.0})  # offsets against some other reference
    assert holds == {"A": pytest.approx(2.0)}
    assert skipped["B"] == "reference"


async def test_nudge_refused_while_aligning_and_vice_versa():
    a, b = FakeDevice("A"), FakeDevice("B")
    e = engine(a, b)
    sync = asyncio.create_task(e.align({"A": 0.3, "B": 0.0}))
    await asyncio.sleep(0.05)
    with pytest.raises(Busy):
        await e.hold("B", 0.3)  # nudging the reference mid-sync would corrupt it
    await sync
    nudge = asyncio.create_task(e.hold("B", 0.3))
    await asyncio.sleep(0.05)
    with pytest.raises(Busy):
        await e.align({"A": 0.3, "B": 0.0})
    with pytest.raises(Busy):
        await e.hold("B", 0.3)  # same TV twice
    await nudge
    assert e.busy == set() and not e.aligning
    assert b.holds() == [pytest.approx(0.3, abs=0.02)]


async def test_cancelled_hold_still_resumes():
    a = FakeDevice("A")
    e = engine(a, FakeDevice("B"))
    task = asyncio.create_task(e.hold("A", 5.0))
    await asyncio.sleep(0.05)
    await e.shutdown()  # what server shutdown does
    assert task.cancelled()
    assert [k for k, _ in a.events] == ["pause", "play"]
    assert e.busy == set()


async def test_play_is_retried(monkeypatch):
    monkeypatch.setattr("huddle.sync.RESUME_RETRY_S", 0.01)

    class Flaky(FakeDevice):
        fails = 1

        async def play(self):
            if self.fails:
                self.fails -= 1
                raise ConnectionError("blip")
            await super().play()

    a = Flaky("A")
    res = await engine(a, FakeDevice("B")).align({"A": 0.3, "B": 0.0})
    assert "A" in res.holds and a.holds() == [pytest.approx(0.3, abs=0.03)]


async def test_play_failing_every_time_is_reported(monkeypatch):
    monkeypatch.setattr("huddle.sync.RESUME_RETRY_S", 0.01)

    class Stuck(FakeDevice):
        async def play(self):
            raise ConnectionError("gone")

    res = await engine(Stuck("A"), FakeDevice("B")).align({"A": 0.3, "B": 0.0})
    assert "may still be paused" in res.errors["A"]
    with pytest.raises(ResumeFailed):
        await engine(Stuck("A"), FakeDevice("B")).hold("A", 0.3)


async def test_failed_pause_still_sends_play():
    class Timeout(FakeDevice):
        async def pause(self):
            await super().pause()  # reached the box...
            raise TimeoutError("...but the reply was lost")

    a = Timeout("A")
    with pytest.raises(TimeoutError):
        await engine(a, FakeDevice("B")).hold("A", 0.3)
    assert [k for k, _ in a.events] == ["pause", "play"]


async def test_timer_starts_when_driver_says_pause_was_sent():
    class Prequery(FakeDevice):
        async def pause(self):
            await asyncio.sleep(0.2)  # e.g. Roku state query
            sent = time.perf_counter()
            await super().pause()
            return sent

    a = Prequery("A")
    await engine(a, FakeDevice("B")).hold("A", 0.4)
    assert a.holds() == [pytest.approx(0.4, abs=0.02)]


async def test_ping_skips_holding_box_and_hold_waits_for_ping():
    class SlowPing(FakeDevice):
        async def _ping(self):
            await asyncio.sleep(0.2)

    a = SlowPing("A")
    e = engine(a, FakeDevice("B"))
    ping = asyncio.create_task(e.ping("A"))
    await asyncio.sleep(0.01)
    t0 = time.perf_counter()
    await e.hold("A", 0.2)
    assert await ping is True
    pause_at = a.events[0][1]
    assert pause_at - t0 >= 0.15  # pause waited for the in-flight ping
    assert a.holds() == [pytest.approx(0.2, abs=0.02)]  # ...and the hold is still exact

    hold = asyncio.create_task(e.hold("A", 0.2))
    await asyncio.sleep(0.01)
    assert await e.ping("A") is None  # skipped while holding
    await hold
