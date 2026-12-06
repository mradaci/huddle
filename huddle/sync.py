from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field

from .devices import Device

log = logging.getLogger(__name__)


class HoldTooLong(ValueError):
    pass


@dataclass
class SyncResult:
    holds: dict[str, float] = field(default_factory=dict)   # tv -> seconds paused
    skipped: dict[str, str] = field(default_factory=dict)   # tv -> reason
    errors: dict[str, str] = field(default_factory=dict)    # tv -> error


class SyncEngine:
    def __init__(self, devices: dict[str, Device], deadband_s: float = 0.25, max_hold_s: float = 60.0) -> None:
        self.devices = devices
        self.deadband_s = deadband_s
        self.max_hold_s = max_hold_s
        self.busy: set[str] = set()

    def plan(self, leads: dict[str, float]) -> tuple[dict[str, float], dict[str, str]]:
        holds, skipped = {}, {}
        for tv, lead in leads.items():
            if tv not in self.devices:
                skipped[tv] = "unknown TV"
            elif lead < self.deadband_s:
                skipped[tv] = "reference" if lead == 0 else f"within deadband ({lead:.2f}s)"
            else:
                holds[tv] = lead
        return holds, skipped

    async def hold(self, tv: str, seconds: float) -> float:
        """Pause `tv` for `seconds` of on-screen time.

        The play command is scheduled relative to when the pause command was
        *sent*, so the network round-trip cancels out (both commands reach the
        box with roughly the same one-way delay).
        """
        dev = self.devices[tv]
        if tv in self.busy:
            raise RuntimeError(f"{tv} is already holding")
        self.busy.add(tv)
        try:
            start = time.perf_counter()
            await dev.pause()
            remaining = seconds - (time.perf_counter() - start)
            if remaining > 0:
                await asyncio.sleep(remaining)
            await dev.play()
            actual = time.perf_counter() - start
            log.info("%s held %.3fs (target %.3fs)", tv, actual, seconds)
            return actual
        finally:
            self.busy.discard(tv)

    async def align(self, leads: dict[str, float], confirm: bool = False) -> SyncResult:
        holds, skipped = self.plan(leads)
        too_long = {tv: s for tv, s in holds.items() if s > self.max_hold_s}
        if too_long and not confirm:
            raise HoldTooLong(
                ", ".join(f"{tv} would pause {s:.1f}s" for tv, s in too_long.items())
                + f" (over {self.max_hold_s:.0f}s); resend with confirm"
            )
        result = SyncResult(skipped=skipped)
        tasks = {tv: asyncio.create_task(self.hold(tv, s)) for tv, s in holds.items()}
        for tv, task in tasks.items():
            try:
                result.holds[tv] = await task
            except Exception as e:  # one dead box shouldn't stop the others
                log.exception("hold failed for %s", tv)
                result.errors[tv] = str(e) or type(e).__name__
        return result
