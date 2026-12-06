from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field

from .devices import Device

log = logging.getLogger(__name__)

RESUME_ATTEMPTS = 3
RESUME_RETRY_S = 0.2


class HoldTooLong(ValueError):
    pass


class Busy(RuntimeError):
    """Another sync or hold is in progress, so this one was refused."""


class ResumeFailed(RuntimeError):
    """The box was paused but every play attempt failed; it may still be paused."""


@dataclass
class SyncResult:
    holds: dict[str, float] = field(default_factory=dict)   # tv -> seconds paused
    skipped: dict[str, str] = field(default_factory=dict)   # tv -> reason
    errors: dict[str, str] = field(default_factory=dict)    # tv -> error


class SyncEngine:
    """Pauses leading boxes for exactly their lead. Owns all device I/O ordering.

    Rules:
      * at most one hold per TV at a time (a second one raises `Busy`);
      * `align` refuses to start while any hold is running and `hold` refuses
        while an `align` is running, since either one invalidates the other's
        offsets;
      * a ping never runs alongside a hold on the same box, so it can't delay
        the pause or tear down the connection the hold is using;
      * once a pause has been sent, play is always attempted (with retries),
        even if the hold is cancelled or the pause itself errored.
    """

    def __init__(self, devices: dict[str, Device], deadband_s: float = 0.25, max_hold_s: float = 60.0) -> None:
        self.devices = devices
        self.deadband_s = deadband_s
        self.max_hold_s = max_hold_s
        self.busy: set[str] = set()   # TVs currently holding
        self.aligning = False
        self._io = {tv: asyncio.Lock() for tv in devices}
        self._tasks: set[asyncio.Task] = set()
        self.last_hold_end = float("-inf")  # time.monotonic() when the latest hold finished

    # -- planning -----------------------------------------------------------

    def plan(self, leads: dict[str, float]) -> tuple[dict[str, float], dict[str, str]]:
        holds, skipped = {}, {}
        if not leads:
            return holds, skipped
        base = min(leads.values())  # re-base so the slowest reported TV is 0
        for tv, raw in leads.items():
            lead = raw - base
            if tv not in self.devices:
                skipped[tv] = "unknown TV"
            elif lead < self.deadband_s:
                skipped[tv] = "reference" if lead == 0 else f"within deadband ({lead:.2f}s)"
            else:
                holds[tv] = lead
        return holds, skipped

    # -- public operations --------------------------------------------------

    async def align(self, leads: dict[str, float], confirm: bool = False) -> SyncResult:
        if self.aligning:
            raise Busy("a sync is already running")
        if self.busy:
            raise Busy(f"wait for {', '.join(sorted(self.busy))} to finish pausing")
        holds, skipped = self.plan(leads)
        too_long = {tv: s for tv, s in holds.items() if s > self.max_hold_s}
        if too_long and not confirm:
            raise HoldTooLong(
                ", ".join(f"{tv} would pause {s:.1f}s" for tv, s in too_long.items())
                + f" (over {self.max_hold_s:.0f}s); resend with confirm"
            )
        result = SyncResult(skipped=skipped)
        self.aligning = True
        try:
            tasks = {tv: self._start_hold(tv, s) for tv, s in holds.items()}
            outcomes = await asyncio.gather(*tasks.values(), return_exceptions=True)
        finally:
            self.aligning = False
        for tv, out in zip(tasks, outcomes):
            if isinstance(out, BaseException):  # one dead box shouldn't stop the others
                log.error("hold failed for %s: %r", tv, out)
                result.errors[tv] = str(out) or type(out).__name__
            else:
                result.holds[tv] = out
        return result

    async def hold(self, tv: str, seconds: float) -> float:
        """Pause one TV for `seconds` (a manual nudge)."""
        if self.aligning:
            raise Busy("a sync is running")
        return await self._start_hold(tv, seconds)

    async def ping(self, tv: str) -> bool | None:
        """Ping one box unless it is in use; None means skipped."""
        lock = self._io[tv]
        if tv in self.busy or lock.locked():
            return None
        async with lock:
            dev = self.devices[tv]
            ok = await dev.ping()
            if ok:
                await dev.refresh_now_playing()
            return ok

    async def ping_all(self) -> None:
        await asyncio.gather(*(self.ping(tv) for tv in self.devices))

    async def refresh_now_playing(self, timeout_s: float = 2.0) -> None:
        """Ask every idle box what it's playing, without waiting long on slow ones."""
        async def one(tv: str) -> None:
            lock = self._io[tv]
            if tv in self.busy or lock.locked():
                return
            async with lock:
                await self.devices[tv].refresh_now_playing()

        tasks = [asyncio.create_task(one(tv)) for tv in self.devices]
        _, pending = await asyncio.wait(tasks, timeout=timeout_s)
        for t in pending:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def shutdown(self) -> None:
        """Cut every running hold short (each one resumes its box) and wait."""
        tasks = list(self._tasks)
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    # -- internals ----------------------------------------------------------

    def _start_hold(self, tv: str, seconds: float) -> asyncio.Task:
        if tv in self.busy:
            raise Busy(f"{tv} is already holding")
        self.busy.add(tv)
        task = asyncio.create_task(self._hold(tv, seconds))
        self._tasks.add(task)

        def done(t: asyncio.Task) -> None:  # runs even if cancelled before starting
            self._tasks.discard(t)
            self.busy.discard(tv)
            self.last_hold_end = time.monotonic()

        task.add_done_callback(done)
        return task

    async def _hold(self, tv: str, seconds: float) -> float:
        """Pause `tv` for `seconds` of on-screen time.

        The play command is scheduled relative to when the pause command was
        *sent*, so the network round-trip cancels out (both commands reach the
        box with roughly the same one-way delay).
        """
        dev = self.devices[tv]
        async with self._io[tv]:  # waits for an in-flight ping, before timing starts
            start = time.perf_counter()
            try:
                sent = await dev.pause()
            except (Exception, asyncio.CancelledError):
                # The pause may have reached the box before the error.
                await asyncio.shield(self._resume(dev, attempts=1, raise_on_fail=False))
                raise
            if sent is not None:
                start = sent
            try:
                remaining = seconds - (time.perf_counter() - start)
                if remaining > 0:
                    await asyncio.sleep(remaining)
            except asyncio.CancelledError:
                await asyncio.shield(self._resume(dev, raise_on_fail=False))
                raise
            await self._resume(dev)
            actual = time.perf_counter() - start
            log.info("%s held %.3fs (target %.3fs)", tv, actual, seconds)
            return actual

    async def _resume(self, dev: Device, attempts: int = RESUME_ATTEMPTS, raise_on_fail: bool = True) -> None:
        err: Exception | None = None
        for i in range(attempts):
            try:
                await dev.play()
                return
            except Exception as e:
                err = e
                log.warning("%s: play attempt %d/%d failed: %r", dev.name, i + 1, attempts, e)
                if i + 1 < attempts:
                    await asyncio.sleep(RESUME_RETRY_S)
        msg = f"{dev.name} may still be paused, press play on its remote ({err})"
        if raise_on_fail:
            raise ResumeFailed(msg) from err
        log.error(msg)
