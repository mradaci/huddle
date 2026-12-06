"""Application core: devices + offset sources + sync engine + background tasks.

The HTTP layer (`server.py`) is a thin adapter over this class.

Two ways of measuring offsets live side by side:
  * manual taps (`ManualTapSource`) - always available, needs no hardware;
  * audio (`AudioXCorrSource`, Phase 2) - only for TVs that have a listener.
    The auto loop measures every `interval_s` and syncs on its own. TVs whose
    listener is missing, offline, silent or unsure are simply left out, so the
    manual flow keeps working for them (and for everything, if auto is off).
"""
from __future__ import annotations

import asyncio
import logging
import time

from . import content
from .devices import Device, make_device
from .offsets import ManualTapSource, OffsetSource
from .sync import Busy, HoldTooLong, SyncEngine

log = logging.getLogger(__name__)
PING_INTERVAL_S = 15
AUTO_DEFAULTS = {"enabled": False, "interval_s": 30.0, "clip_s": 30.0, "max_lag_s": 15.0, "min_confidence": 12.0}


class NotReady(ValueError):
    """The offset source has no usable measurement yet."""


class Controller:
    def __init__(self, devices: dict[str, Device], deadband_s: float = 0.25, max_hold_s: float = 60.0,
                 dry_run: bool = False, ping_interval_s: float = PING_INTERVAL_S,
                 audio=None, auto_enabled: bool = False, auto_interval_s: float = 30.0,
                 simulated: bool = False) -> None:
        self.devices = devices
        self.dry_run = dry_run
        self.simulated = simulated
        self.engine = SyncEngine(devices, deadband_s=deadband_s, max_hold_s=max_hold_s)
        self.taps = ManualTapSource(list(devices))
        self.last_result: dict | None = None
        self.ping_interval_s = ping_interval_s
        self._ping_task: asyncio.Task | None = None
        # Phase 2 (optional)
        self.audio = audio  # AudioXCorrSource | None
        self.auto_enabled = auto_enabled and audio is not None
        self.auto_interval_s = auto_interval_s
        self.auto_state: dict = {"code": "off", "message": "auto sync is off", "at": None}
        self.audio_readings: dict = {}
        self._auto_task: asyncio.Task | None = None
        self._auto_wake = asyncio.Event()
        self._auto_lock = asyncio.Lock()

    @classmethod
    def from_config(cls, cfg: dict, dry_run: bool = False, simulate: bool = False) -> "Controller":
        tvs = [dict(t) for t in cfg["tvs"]]
        listener_urls = {t["name"]: t.pop("listener") for t in tvs if t.get("listener")}
        offsets = {t["name"]: float(t.pop("audio_offset_ms")) for t in tvs if t.get("audio_offset_ms")}
        for t in tvs:
            t.pop("listener", None)
            t.pop("audio_offset_ms", None)
        devices = {t["name"]: make_device(t, dry_run=dry_run or simulate) for t in tvs}
        auto = {**AUTO_DEFAULTS, **(cfg.get("auto") or {})}

        audio = None
        if simulate:
            from .audio.sim import simulated_listeners
            listeners = simulated_listeners(devices)
        elif listener_urls:
            from .audio.clients import HttpListener
            listeners = {tv: HttpListener(url) for tv, url in listener_urls.items()}
        else:
            listeners = {}
        if listeners:
            from .audio.source import AudioXCorrSource
            audio = AudioXCorrSource(listeners, clip_s=auto["clip_s"], max_lag_s=auto["max_lag_s"],
                                     min_confidence=auto["min_confidence"], audio_offsets_ms=offsets)
        return cls(devices, dry_run=dry_run or simulate, audio=audio, auto_enabled=auto["enabled"] or simulate,
                   auto_interval_s=auto["interval_s"], simulated=simulate, **cfg["sync"])

    # -- lifecycle ----------------------------------------------------------

    async def start(self) -> None:
        self._ping_task = asyncio.create_task(self._ping_loop())
        if self.audio is not None:
            self._auto_task = asyncio.create_task(self._auto_loop())
            if self.auto_enabled:
                self.auto_state = {"code": "starting", "message": "listening…", "at": None}

    async def stop(self) -> None:
        """Stop background loops, resume any box mid-hold, then close connections."""
        for attr in ("_ping_task", "_auto_task"):
            task = getattr(self, attr)
            if task is not None:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                setattr(self, attr, None)
        await self.engine.shutdown()
        closers = [d.close() for d in self.devices.values()]
        if self.audio is not None:
            closers += [lst.close() for lst in self.audio.listeners.values()]
        await asyncio.gather(*closers, return_exceptions=True)

    async def _ping_loop(self) -> None:
        while True:
            try:
                await self.engine.ping_all()
            except Exception:  # never let one bad ping kill the loop
                log.exception("ping loop")
            await asyncio.sleep(self.ping_interval_s)

    async def _auto_loop(self) -> None:
        while True:
            if self.auto_enabled:
                try:
                    await self.auto_check()
                except Exception as e:  # keep the loop alive
                    log.exception("auto check")
                    self._set_auto("error", f"auto check failed: {e}")
            self._auto_wake.clear()
            try:
                await asyncio.wait_for(self._auto_wake.wait(), self.auto_interval_s)
            except asyncio.TimeoutError:
                pass

    def _set_auto(self, code: str, message: str) -> None:
        self.auto_state = {"code": code, "message": message, "at": time.time()}

    def set_auto(self, enabled: bool) -> None:
        if self.audio is None:
            raise NotReady("no audio listeners configured (see README, Phase 2)")
        self.auto_enabled = enabled
        if enabled:
            self._set_auto("starting", "listening…")
            self._auto_wake.set()  # check right away
        else:
            self._set_auto("off", "auto sync is off")

    def settle_remaining(self) -> float:
        """Seconds until the audio window no longer contains the last pause."""
        if self.audio is None:
            return 0.0
        quiet_needed = self.audio.clip_s + self.audio.margin_s + 1.0
        return max(0.0, quiet_needed - (time.monotonic() - self.engine.last_hold_end))

    async def auto_check(self, confirm: bool = False) -> dict:
        """Measure from audio and, if needed, sync. Returns the new auto_state."""
        if self.audio is None:
            raise NotReady("no audio listeners configured")
        if self._auto_lock.locked():
            return self.auto_state
        async with self._auto_lock:
            if self.engine.aligning or self.engine.busy:
                self._set_auto("waiting", "waiting for a pause to finish")
                return self.auto_state
            wait = self.settle_remaining()
            if wait > 0 and not confirm:
                self._set_auto("settling", f"letting the audio settle after the last pause ({wait:.0f}s)")
                return self.auto_state
            if not confirm or self.audio.last is None:
                m = await self.audio.measure()
                self.audio_readings = {tv: vars(r).copy() for tv, r in m.readings.items()}
            leads = self.audio.leads()
            if not leads:
                self._set_auto("no_match", "need at least 2 TVs with matching audio; tap-sync the others")
                return self.auto_state
            holds, _ = self.engine.plan(leads)
            if not holds:
                self.audio.reset()
                self._set_auto("in_sync", "in sync")
                return self.auto_state
            try:
                result = await self.sync(source=self.audio, confirm=confirm)
            except HoldTooLong as e:
                self._set_auto("needs_confirm", f"big gap: {e}")
                return self.auto_state
            except Busy:
                self._set_auto("waiting", "waiting for a pause to finish")
                return self.auto_state
            done = ", ".join(f"{tv} −{s:.2f}s" for tv, s in result["holds"].items())
            errs = ", ".join(f"{tv}: {e}" for tv, e in result["errors"].items())
            self._set_auto("error" if errs else "synced", f"synced: {done}" + (f"; failed {errs}" if errs else ""))
            return self.auto_state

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
        # Don't touch a TV that's paused or not playing anything: pausing it
        # would be meaningless (or, on Roku, start it playing).
        if not (self.engine.aligning or self.engine.busy):
            await self.engine.refresh_now_playing()
        not_playing = self.not_playing()
        usable = {tv: lead for tv, lead in leads.items() if tv not in not_playing}
        result = await self.engine.align(usable, confirm=confirm)
        result.skipped.update({tv: f"skipped: {why}" for tv, why in not_playing.items() if tv in leads})
        self.last_result = {"holds": result.holds, "skipped": result.skipped, "errors": result.errors}
        source.reset()  # offsets are stale once the boxes have moved
        return self.last_result

    def not_playing(self) -> dict[str, str]:
        """TVs whose box says it's paused or idle (excluding ones Huddle is holding)."""
        out = {}
        for tv, d in self.devices.items():
            np_ = d.now_playing
            if tv in self.engine.busy or np_ is None:
                continue
            if np_.state == "paused":
                out[tv] = "paused"
            elif np_.state == "idle":
                out[tv] = "not playing anything"
        return out

    def content_status(self) -> dict:
        audio = {}
        if self.audio is not None and self.auto_enabled:
            audio = {tv: r["state"] for tv, r in self.audio_readings.items()}
        return content.check({tv: d.describe()["playing"] for tv, d in self.devices.items()},
                             audio=audio, holding=set(self.engine.busy))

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
                 "will_hold_s": holds.get(n), "busy": n in self.engine.busy,
                 "audio": self.audio_readings.get(n) if self.audio and n in self.audio.listeners else None}
                for n, d in self.devices.items()
            ],
            "rounds": self.taps.complete_rounds(),
            "spread_s": self.taps.spread(),
            "deadband_s": self.engine.deadband_s,
            "max_hold_s": self.engine.max_hold_s,
            "syncing": self.engine.aligning,
            "last_result": self.last_result,
            "content": self.content_status(),
            "auto": {
                "available": self.audio is not None,
                "enabled": self.auto_enabled,
                "simulated": self.simulated,
                "interval_s": self.auto_interval_s,
                "listeners": sorted(self.audio.listeners) if self.audio else [],
                **self.auto_state,
            },
        }
