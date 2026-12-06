"""Ways of measuring how far each TV is ahead of the slowest one.

Every OffsetSource returns {tv_name: lead_seconds}: how far each TV is ahead,
i.e. how long it must pause. The slowest TV should have lead 0, but
`SyncEngine.plan` re-bases on the minimum anyway, so a source may report
offsets against any reference. TVs a source couldn't measure are simply left
out of the dict and are not touched.

Phase 2 adds an AudioXCorrSource with the same interface; `Controller.sync`
accepts any OffsetSource.
"""
from __future__ import annotations

import statistics
import time
from typing import Callable, Protocol


class OffsetSource(Protocol):
    def leads(self) -> dict[str, float]:
        """Current best estimate; {} when there isn't enough data yet."""

    def spread(self) -> dict[str, float]:
        """Per-TV uncertainty in seconds (may be {})."""

    def reset(self) -> None:
        """Called after a sync moved the boxes: existing measurements are stale."""


class ManualTapSource:
    """The user taps a TV's button the moment a shared cue appears on that TV.

    The k-th tap for every TV forms a "cue round". Within a round the TV that
    showed the cue last is the slowest; each other TV's lead is how much
    earlier it showed it. Leads are averaged across complete rounds to reduce
    reaction-time error.
    """

    def __init__(self, tv_names: list[str], clock: Callable[[], float] = time.monotonic) -> None:
        self.tv_names = list(tv_names)
        self._clock = clock
        self.taps: dict[str, list[float]] = {n: [] for n in self.tv_names}

    def tap(self, tv: str) -> None:
        if tv not in self.taps:
            raise KeyError(tv)
        self.taps[tv].append(self._clock())

    def undo(self, tv: str) -> None:
        if self.taps.get(tv):
            self.taps[tv].pop()

    def reset(self) -> None:
        for v in self.taps.values():
            v.clear()

    def shift(self, tv: str, seconds: float) -> None:
        """`tv` was paused for `seconds` (a nudge), so it now shows everything
        that much later. Move its recorded taps to match, keeping the user's
        other taps valid instead of silently mixing before/after positions."""
        self.taps[tv] = [t + seconds for t in self.taps[tv]]

    def complete_rounds(self) -> int:
        return min((len(v) for v in self.taps.values()), default=0)

    def round_leads(self) -> list[dict[str, float]]:
        rounds = []
        for k in range(self.complete_rounds()):
            times = {n: self.taps[n][k] for n in self.tv_names}
            slowest = max(times.values())
            rounds.append({n: slowest - t for n, t in times.items()})
        return rounds

    def leads(self) -> dict[str, float]:
        rounds = self.round_leads()
        if not rounds:
            return {}
        return {n: statistics.mean(r[n] for r in rounds) for n in self.tv_names}

    def spread(self) -> dict[str, float]:
        """Std-dev of each TV's lead across rounds, a rough accuracy estimate."""
        rounds = self.round_leads()
        if len(rounds) < 2:
            return {}
        return {n: statistics.stdev(r[n] for r in rounds) for n in self.tv_names}
