from __future__ import annotations

import asyncio
import contextlib
import logging
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse

from .devices import Device, make_device
from .offsets import ManualTapSource
from .sync import HoldTooLong, SyncEngine

log = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"
PING_INTERVAL_S = 15


def create_app(cfg: dict, dry_run: bool = False) -> FastAPI:
    devices: dict[str, Device] = {t["name"]: make_device(t, dry_run=dry_run) for t in cfg["tvs"]}
    names = list(devices)
    taps = ManualTapSource(names)
    engine = SyncEngine(devices, **cfg["sync"])
    state = {"last_result": None, "syncing": False}

    async def ping_all() -> None:
        await asyncio.gather(*(d.ping() for d in devices.values() if d.name not in engine.busy))

    async def ping_loop() -> None:
        while True:
            await ping_all()
            await asyncio.sleep(PING_INTERVAL_S)

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI):
        task = asyncio.create_task(ping_loop())
        yield
        task.cancel()
        await asyncio.gather(*(d.close() for d in devices.values()), return_exceptions=True)

    app = FastAPI(title="Huddle", lifespan=lifespan)

    def require(tv: str) -> None:
        if tv not in devices:
            raise HTTPException(404, f"unknown TV {tv!r}")

    def status() -> dict:
        leads = taps.leads()
        holds, _ = engine.plan(leads)
        return {
            "dry_run": dry_run,
            "tvs": [
                {**d.describe(), "taps": len(taps.taps[n]), "lead_s": leads.get(n),
                 "will_hold_s": holds.get(n), "busy": n in engine.busy}
                for n, d in devices.items()
            ],
            "rounds": taps.complete_rounds(),
            "spread_s": taps.spread(),
            "deadband_s": engine.deadband_s,
            "max_hold_s": engine.max_hold_s,
            "syncing": state["syncing"],
            "last_result": state["last_result"],
        }

    @app.get("/")
    async def index():
        return FileResponse(STATIC / "index.html")

    @app.get("/api/status")
    async def get_status():
        return status()

    @app.post("/api/tap/{tv}")
    async def tap(tv: str):
        require(tv)
        taps.tap(tv)
        return status()

    @app.post("/api/undo/{tv}")
    async def undo(tv: str):
        require(tv)
        taps.undo(tv)
        return status()

    @app.post("/api/reset")
    async def reset():
        taps.reset()
        return status()

    @app.post("/api/sync")
    async def sync(confirm: bool = False):
        leads = taps.leads()
        if not leads:
            raise HTTPException(400, "tap every TV on at least one cue first")
        if state["syncing"]:
            raise HTTPException(409, "a sync is already running")
        state["syncing"] = True
        try:
            result = await engine.align(leads, confirm=confirm)
        except HoldTooLong as e:
            raise HTTPException(409, str(e))
        finally:
            state["syncing"] = False
        state["last_result"] = {"holds": result.holds, "skipped": result.skipped, "errors": result.errors}
        taps.reset()  # offsets are stale once the boxes have moved
        return status()

    @app.post("/api/nudge/{tv}")
    async def nudge(tv: str, s: float = 0.5):
        require(tv)
        if not 0 < s <= engine.max_hold_s:
            raise HTTPException(400, f"s must be in (0, {engine.max_hold_s}]")
        try:
            await engine.hold(tv, s)
        except RuntimeError as e:
            raise HTTPException(409, str(e))
        except Exception as e:
            raise HTTPException(502, f"{tv}: {e}")
        return status()

    @app.post("/api/ping")
    async def ping():
        await ping_all()
        return status()

    return app
