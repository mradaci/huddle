import pytest

from huddle.offsets import ManualTapSource


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def tap_at(src, clock, tv, t):
    clock.t = t
    src.tap(tv)


def test_no_leads_until_every_tv_tapped():
    c = Clock()
    s = ManualTapSource(["A", "B"], clock=c)
    tap_at(s, c, "A", 10.0)
    assert s.leads() == {}
    assert s.complete_rounds() == 0


def test_single_round_slowest_is_reference():
    c = Clock()
    s = ManualTapSource(["A", "B", "C"], clock=c)
    tap_at(s, c, "A", 10.0)   # A shows the cue first -> furthest ahead
    tap_at(s, c, "C", 11.5)
    tap_at(s, c, "B", 13.0)   # B is slowest
    assert s.leads() == pytest.approx({"A": 3.0, "B": 0.0, "C": 1.5})


def test_rounds_are_averaged_and_spread_reported():
    c = Clock()
    s = ManualTapSource(["A", "B"], clock=c)
    tap_at(s, c, "A", 0.0); tap_at(s, c, "B", 2.2)
    tap_at(s, c, "A", 30.0); tap_at(s, c, "B", 31.8)
    assert s.complete_rounds() == 2
    assert s.leads()["A"] == pytest.approx(2.0)
    assert s.spread()["A"] == pytest.approx(0.2828, abs=1e-3)


def test_undo_and_reset():
    c = Clock()
    s = ManualTapSource(["A", "B"], clock=c)
    tap_at(s, c, "A", 1.0); tap_at(s, c, "B", 2.0)
    s.undo("B")
    assert s.complete_rounds() == 0
    s.reset()
    assert s.taps == {"A": [], "B": []}


def test_unknown_tv():
    with pytest.raises(KeyError):
        ManualTapSource(["A"]).tap("Z")


def test_shift_moves_one_tvs_taps_later():
    c = Clock()
    s = ManualTapSource(["A", "B"], clock=c)
    tap_at(s, c, "A", 10.0); tap_at(s, c, "B", 13.0)
    s.shift("A", 1.0)  # A was nudged back 1s
    assert s.leads() == pytest.approx({"A": 2.0, "B": 0.0})
