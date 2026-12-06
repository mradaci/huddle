from fastapi.testclient import TestClient

from huddle.server import create_app

CFG = {
    "server": {"host": "127.0.0.1", "port": 0},
    "sync": {"deadband_s": 0.25, "max_hold_s": 2.0},
    "tvs": [{"name": "Living Room", "driver": "roku", "host": "10.0.0.1"},
            {"name": "Bedroom", "driver": "appletv", "host": "10.0.0.2"}],
}


def test_tap_and_sync_flow_dry_run():
    with TestClient(create_app(CFG, dry_run=True)) as c:
        assert c.get("/").status_code == 200
        assert c.post("/api/sync").status_code == 400  # no taps yet
        c.post("/api/tap/Living Room")
        st = c.post("/api/tap/Bedroom").json()
        assert st["rounds"] == 1
        lr = next(t for t in st["tvs"] if t["name"] == "Living Room")
        assert lr["lead_s"] > 0 and next(t for t in st["tvs"] if t["name"] == "Bedroom")["lead_s"] == 0
        st = c.post("/api/sync").json()
        assert st["rounds"] == 0  # taps cleared after sync
        assert st["last_result"] is not None
        assert c.post("/api/tap/Nope").status_code == 404
        assert c.post("/api/nudge/Bedroom?s=0.05").status_code == 200
        assert c.post("/api/nudge/Bedroom?s=99").status_code == 400


async def test_nudge_and_second_sync_refused_while_syncing():
    import asyncio

    import httpx

    from huddle.controller import Controller
    from huddle.devices import FakeDevice
    from huddle.server import build_app

    ctl = Controller({"A": FakeDevice("A"), "B": FakeDevice("B")})
    ctl.taps.taps = {"A": [0.0], "B": [0.4]}
    app = build_app(ctl)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        sync = asyncio.create_task(c.post("/api/sync"))
        await asyncio.sleep(0.05)
        assert (await c.get("/api/status")).json()["syncing"] is True
        r = await c.post("/api/nudge/B?s=0.25")
        assert r.status_code == 409
        assert (await c.post("/api/sync")).status_code == 409
        assert (await sync).status_code == 200
    assert ctl.devices["B"].events == []
