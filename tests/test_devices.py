import asyncio

import httpx
import pytest

from huddle.devices.androidtv import AndroidTVDevice
from huddle.devices.appletv import AppleTVDevice
from huddle.devices.roku import RokuDevice


class FakeRoku:
    """Minimal ECP: a player whose Play key toggles; can drop the next keypress reply."""

    def __init__(self, state="play"):
        self.state = state
        self.keys = 0
        self.queries = 0
        self.lose_next_reply = False

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/query/media-player":
            self.queries += 1
            return httpx.Response(200, text=f'<player error="false" state="{self.state}"/>')
        if request.url.path == "/keypress/Play":
            self.keys += 1
            if self.state in ("play", "pause"):
                self.state = "pause" if self.state == "play" else "play"
            if self.lose_next_reply:
                self.lose_next_reply = False
                raise httpx.ReadTimeout("reply lost", request=request)
            return httpx.Response(200)
        return httpx.Response(404)


def roku(box: FakeRoku) -> RokuDevice:
    dev = RokuDevice("R", "10.0.0.9")
    dev._client = httpx.AsyncClient(transport=httpx.MockTransport(box.handler), base_url="http://r")
    return dev


async def test_roku_pause_then_play_toggles_twice_and_reports_send_time():
    box = FakeRoku("play")
    dev = roku(box)
    assert isinstance(await dev.pause(), float)
    assert box.state == "pause"
    await dev.play()
    assert box.state == "play" and box.keys == 2
    assert box.queries == 1  # play() on the happy path adds no extra round-trip


async def test_roku_already_paused_is_left_alone():
    box = FakeRoku("pause")
    dev = roku(box)
    assert await dev.pause() is None
    await dev.play()
    assert box.state == "pause" and box.keys == 0


async def test_roku_play_without_our_pause_never_toggles():
    box = FakeRoku("play")
    await roku(box).play()
    assert box.state == "play" and box.keys == 0


async def test_roku_retry_after_lost_play_reply_does_not_repause():
    box = FakeRoku("play")
    dev = roku(box)
    await dev.pause()
    box.lose_next_reply = True
    with pytest.raises(httpx.ReadTimeout):
        await dev.play()  # toggle landed, reply lost
    await dev.play()       # the engine's retry
    assert box.state == "play" and box.keys == 2


async def test_roku_retry_after_play_that_never_landed_toggles():
    box = FakeRoku("play")
    dev = roku(box)
    await dev.pause()
    dev._unsure = True  # as if the last keypress errored before reaching the box
    await dev.play()
    assert box.state == "play"


async def test_roku_unknown_state_on_retry_raises_instead_of_guessing():
    box = FakeRoku("play")
    dev = roku(box)
    await dev.pause()
    dev._unsure = True
    box.state = "none"
    with pytest.raises(RuntimeError):
        await dev.play()
    assert box.keys == 1


async def test_appletv_forgets_lost_connection_and_awaits_close_tasks():
    closed = []

    class Atv:
        def close(self):
            async def teardown():
                closed.append(True)
            return {asyncio.ensure_future(teardown())}

    dev = AppleTVDevice("A", "10.0.0.2")
    dev._atv = Atv()
    dev.connection_lost(ConnectionResetError())
    assert dev._atv is None and dev.online is False
    dev._atv = Atv()
    await dev.close()
    assert closed == [True] and dev._atv is None


async def test_androidtv_commands_are_serialized():
    active = peak = 0

    class Adb:
        available = True

        async def shell(self, cmd):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.02)
            active -= 1
            return "ok"

        async def close(self):
            pass

    dev = AndroidTVDevice("F", "10.0.0.3")
    dev._dev = Adb()
    await asyncio.gather(dev.pause(), dev.ping(), dev.play())
    assert peak == 1
