"""HTTP adapter for the phone UI. All behaviour lives in `Controller`."""
from __future__ import annotations

import contextlib
import logging
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse

from .controller import Controller, NotReady
from .sync import Busy, HoldTooLong

log = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"


def create_app(cfg: dict, dry_run: bool = False, simulate: bool = False) -> FastAPI:
    return build_app(Controller.from_config(cfg, dry_run=dry_run, simulate=simulate))


def build_app(ctl: Controller) -> FastAPI:
    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI):
        await ctl.start()
        try:
            yield
        finally:
            await ctl.stop()

    app = FastAPI(title="Huddle", lifespan=lifespan)
    app.state.controller = ctl

    def require(tv: str) -> None:
        if tv not in ctl.devices:
            raise HTTPException(404, f"unknown TV {tv!r}")

    @app.get("/")
    async def index():
        return FileResponse(STATIC / "index.html")

    @app.get("/api/status")
    async def get_status():
        return ctl.status()

    @app.post("/api/tap/{tv}")
    async def tap(tv: str):
        require(tv)
        ctl.taps.tap(tv)
        return ctl.status()

    @app.post("/api/undo/{tv}")
    async def undo(tv: str):
        require(tv)
        ctl.taps.undo(tv)
        return ctl.status()

    @app.post("/api/reset")
    async def reset():
        ctl.taps.reset()
        return ctl.status()

    @app.post("/api/sync")
    async def sync(confirm: bool = False):
        try:
            await ctl.sync(confirm=confirm)
        except NotReady as e:
            raise HTTPException(400, str(e))
        except (Busy, HoldTooLong) as e:
            raise HTTPException(409, str(e))
        return ctl.status()

    @app.post("/api/nudge/{tv}")
    async def nudge(tv: str, s: float = 0.5):
        require(tv)
        try:
            await ctl.nudge(tv, s)
        except Busy as e:
            raise HTTPException(409, str(e))
        except ValueError as e:
            raise HTTPException(400, str(e))
        except Exception as e:
            raise HTTPException(502, f"{tv}: {e}")
        return ctl.status()

    @app.post("/api/auto")
    async def auto(on: bool):
        try:
            ctl.set_auto(on)
        except NotReady as e:
            raise HTTPException(400, str(e))
        return ctl.status()

    @app.post("/api/auto/check")
    async def auto_check(confirm: bool = False):
        """Measure from audio now (and sync if needed). confirm=true applies a big gap."""
        try:
            await ctl.auto_check(confirm=confirm)
        except NotReady as e:
            raise HTTPException(400, str(e))
        return ctl.status()

    @app.post("/api/ping")
    async def ping():
        await ctl.ping_all()
        return ctl.status()

    return app
