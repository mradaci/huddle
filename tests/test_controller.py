import pytest

from huddle.controller import Controller, NotReady
from huddle.devices import FakeDevice


def controller(*names, **kw):
    return Controller({n: FakeDevice(n) for n in names}, **kw)


class StaticSource:
    """Stand-in for a Phase 2 source (e.g. AudioXCorrSource)."""

    def __init__(self, leads):
        self._leads = leads
        self.resets = 0

    def leads(self):
        return dict(self._leads)

    def spread(self):
        return {}

    def reset(self):
        self.resets += 1


async def test_sync_accepts_any_offset_source():
    ctl = controller("A", "B")
    src = StaticSource({"A": 0.3, "B": 0.0})
    result = await ctl.sync(source=src)
    assert set(result["holds"]) == {"A"}
    assert src.resets == 1
    assert ctl.devices["A"].holds() == [pytest.approx(0.3, abs=0.02)]


async def test_sync_without_measurement_is_not_ready():
    with pytest.raises(NotReady):
        await controller("A", "B").sync()


async def test_nudge_shifts_existing_taps():
    ctl = controller("A", "B")
    ctl.taps.taps = {"A": [10.0], "B": [10.5]}
    await ctl.nudge("A", 0.3)
    assert ctl.taps.leads() == pytest.approx({"A": 0.2, "B": 0.0})
    with pytest.raises(ValueError):
        await ctl.nudge("A", 0)
    with pytest.raises(KeyError):
        await ctl.nudge("Z", 0.3)


async def test_stop_resumes_boxes_mid_hold_and_closes_devices():
    import asyncio

    closed = []

    class Closing(FakeDevice):
        async def close(self):
            closed.append(self.name)

    ctl = Controller({"A": Closing("A"), "B": Closing("B")})
    await ctl.start()
    nudge = asyncio.create_task(ctl.nudge("A", 10.0))
    await asyncio.sleep(0.05)
    await ctl.stop()
    assert nudge.cancelled()
    assert [k for k, _ in ctl.devices["A"].events] == ["pause", "play"]
    assert sorted(closed) == ["A", "B"]
