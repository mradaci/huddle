"""Application core: devices + offset sources + sync engine + background pings.

The HTTP layer (`server.py`) is a thin adapter over this class. Phase 2 plugs
in here: an `AudioXCorrSource` is just another `OffsetSource`, and an auto-sync
loop would be another background task that calls `await self.sync(source=...)`.
The drivers and the phone UI don't change.
"""
from __future__ import annotations

import asyncio
import logging

from .devices import Device, make_device
from .offsets import ManualTapSource, OffsetSource
from .sync import SyncEngine

log = logging.getLogger(__name__)
PING_INTERVAL_S = 15


class NotReady(ValueError):
    """The offset source has no usable measurement yet."""


class Controller:
    def __init__(self, devices: dict[str, Device], deadband_s: float = 0.25, max_hold_s: float = 60.0,
                 dry_run: bool = False, ping_interval_s: float = PING_INTERVAL_S) -> None:
        self.devices = devices
        self.dry_run = dry_run
        self.engine = SyncEngine(devices, deadband_s=deadband_s, max_hold_s=max_hold_s)
        self.taps = ManualTapSource(list(devices))
        self.last_result: dict | None = None
        self.ping_interval_s = ping_interval_s
        self._ping_task: asyncio.Task | None = None

    @classmethod
    def from_config(cls, cfg: dict, dry_run: bool = False) -> "Controller":
        devices = {t["name"]: make_device(t, dry_run=dry_run) for t in cfg["tvs"]}
        return cls(devices, dry_run=dry_run, **cfg["sync"])

    # -- lifecycle ----------------------------------------------------------

    async def start(self) -> None:
        self._ping_task = asyncio.create_task(self._ping_loop())

    async def stop(self) -> None:
        """Stop pinging, resume any box mid-hold, then close connections."""
        if self._ping_task is not None:
            self._ping_task.cancel()
            await asyncio.gather(self._ping_task, return_exceptions=True)
            self._ping_task = None
        await self.engine.shutdown()
        await asyncio.gather(*(d.close() for d in self.devices.values()), return_exceptions=True)

    async def _ping_loop(self) -> None:
        while True:
            try:
                await self.engine.ping_all()
            except Exception:  # never let one bad ping kill the loop
                log.exception("ping loop")
            await asyncio.sleep(self.ping_interval_s)

    # -- operations ---------------------------------------------------------

    def require(self, tv: str) -> None:
        if tv not in self.devices:
            raise KeyError(tv)

    async def sync(self, confirm: bool = False, source: OffsetSource | None = None) -> dict:
        """Align every TV using `source` (the manual taps by default)."""
        source = source or self.taps
        leads = source.leads()
        if not leads:
            raise NotReady("tap every TV on at least one cue first")
        result = await self.engine.align(leads, confirm=confirm)
        self.last_result = {"holds": result.holds, "skipped": result.skipped, "errors": result.errors}
        source.reset()  # offsets are stale once the boxes have moved
        return self.last_result

    async def nudge(self, tv: str, seconds: float) -> float:
        self.require(tv)
        if not 0 < seconds <= self.engine.max_hold_s:
            raise ValueError(f"s must be in (0, {self.engine.max_hold_s}]")
        held = await self.engine.hold(tv, seconds)
        # Keep taps already recorded consistent. The on-screen pause is
        # `seconds` (the play RTT included in `held` cancels out on the box).
        self.taps.shift(tv, seconds)
        return held

    async def ping_all(self) -> None:
        await self.engine.ping_all()

    def status(self) -> dict:
        leads = self.taps.leads()
        holds, _ = self.engine.plan(leads)
        return {
            "dry_run": self.dry_run,
            "tvs": [
                {**d.describe(), "taps": len(self.taps.taps[n]), "lead_s": leads.get(n),
                 "will_hold_s": holds.get(n), "busy": n in self.engine.busy}
                for n, d in self.devices.items()
            ],
            "rounds": self.taps.complete_rounds(),
            "spread_s": self.taps.spread(),
            "deadband_s": self.engine.deadband_s,
            "max_hold_s": self.engine.max_hold_s,
            "syncing": self.engine.aligning,
            "last_result": self.last_result,
        }
