import httpx
import pytest

from huddle import content
from huddle.controller import Controller
from huddle.devices import FakeDevice
from huddle.devices.androidtv import parse_media_session
from huddle.devices.roku import RokuDevice

# -- title matching -------------------------------------------------------------


@pytest.mark.parametrize("a,b,same", [
    ("Chiefs at Bills", "Kansas City Chiefs vs. Buffalo Bills", True),
    ("Chiefs @ Bills", "Chiefs at Bills", True),
    ("Chiefs at Bills", "Lakers at Celtics", False),
    ("NFL RedZone", "Chiefs at Bills", False),
    ("", "Chiefs at Bills", True),  # nothing to compare: not a mismatch
])
def test_titles_match(a, b, same):
    assert content.titles_match(a, b) is same


# -- content check ----------------------------------------------------------------

def np_(state="playing", app="YouTube TV", title=None):
    return {"state": state, "app": app, "title": title, "position_s": None}


def test_same_by_titles():
    r = content.check({"A": np_(title="Chiefs at Bills"), "B": np_(title="Kansas City Chiefs vs Buffalo Bills")})
    assert r["state"] == "same" and r["basis"] == "titles"


def test_different_by_titles_flags_the_minority():
    r = content.check({"A": np_(title="Chiefs at Bills"), "B": np_(title="Chiefs at Bills"),
                       "C": np_(title="Lakers at Celtics")})
    assert r["state"] == "different" and r["odd"] == ["C"]
    assert "Chiefs at Bills" in r["message"]


def test_audio_mismatch_wins_even_when_titles_agree():
    tvs = {"A": np_(title="Chiefs at Bills"), "B": np_(title="Chiefs at Bills")}
    r = content.check(tvs, audio={"A": "ok", "B": "unsure"})
    assert r["state"] == "different" and r["basis"] == "audio" and r["odd"] == ["B"]


def test_audio_match_confirms_same_without_titles():
    r = content.check({"A": np_(), "B": np_()}, audio={"A": "ok", "B": "ok"})
    assert r["state"] == "same" and r["basis"] == "audio"


def test_paused_tv_needs_checking_but_huddle_holds_dont_count():
    tvs = {"A": np_(title="X at Y"), "B": np_(state="paused", title="X at Y")}
    assert content.check(tvs)["state"] == "check"
    assert content.check(tvs, holding={"B"})["state"] == "same"


def test_unknown_when_nothing_reported():
    r = content.check({"A": np_(), "B": None})
    assert r["state"] == "unknown"


def test_partial_coverage_is_unknown():
    r = content.check({"A": np_(title="X at Y"), "B": np_(title="X at Y"), "C": np_()})
    assert r["state"] == "unknown" and "C" in r["message"]


# -- drivers -----------------------------------------------------------------------

DUMPSYS = """
MEDIA SESSION SERVICE (dumpsys media_session)
Sessions Stack - have 2 sessions:
    Netflix /Netflix (userId=0)
      package=com.netflix.ninja
      active=false
      state=PlaybackState {state=2, position=5000, buffered position=0, speed=0.0}
      metadata: size=0, description=null
    YouTube TV /YTU (userId=0)
      package=com.google.android.youtube.tvunplugged
      active=true
      state=PlaybackState {state=3, position=1234567, buffered position=0, speed=1.0}
      metadata: size=5, description=Chiefs at Bills, NFL on CBS, null
"""


def test_parse_media_session_picks_playing_session():
    np = parse_media_session(DUMPSYS)
    assert (np.state, np.app, np.title) == ("playing", "YouTube TV", "Chiefs at Bills")
    assert np.position_s == pytest.approx(1234.567)


def test_parse_media_session_nothing_playing():
    assert parse_media_session("MEDIA SESSION SERVICE\nSessions Stack - have 0 sessions:\n").state == "idle"
    assert parse_media_session("garbage").state == "idle"


def roku_with(app_xml, player_xml):
    def handler(req):
        if req.url.path == "/query/active-app":
            return httpx.Response(200, text=app_xml)
        if req.url.path == "/query/media-player":
            return httpx.Response(200, text=player_xml)
        return httpx.Response(404)

    dev = RokuDevice("R", "10.0.0.9")
    dev._client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://r")
    return dev


async def test_roku_now_playing():
    dev = roku_with('<active-app><app id="195316" type="appl">YouTube TV</app></active-app>',
                    '<player error="false" state="play"><position>60500 ms</position></player>')
    np = await dev.refresh_now_playing()
    assert (np.state, np.app, np.title, np.position_s) == ("playing", "YouTube TV", None, 60.5)
    assert dev.describe()["playing"]["app"] == "YouTube TV"


async def test_roku_home_screen_is_idle():
    dev = roku_with("<active-app><app>Roku</app></active-app>", '<player state="close"/>')
    assert (await dev.refresh_now_playing()).state == "idle"


async def test_refresh_errors_keep_last_report():
    dev = FakeDevice("A")
    await dev.refresh_now_playing()

    async def boom():
        raise ConnectionError("gone")

    dev._now_playing = boom
    assert (await dev.refresh_now_playing()).title == "Hawks at Comets"


# -- controller ------------------------------------------------------------------------

async def test_sync_skips_paused_tv_and_status_reports_content():
    a, b, c = FakeDevice("A"), FakeDevice("B"), FakeDevice("C")
    c.sim_state = "paused"
    ctl = Controller({"A": a, "B": b, "C": c})
    ctl.taps.taps = {"A": [1.0], "B": [1.6], "C": [1.0]}
    res = await ctl.sync()
    assert set(res["holds"]) == {"A"}
    assert "paused" in res["skipped"]["C"]
    assert c.events == []
    st = ctl.status()
    assert st["content"]["state"] == "check" and "C is paused" in st["content"]["message"]
    assert st["tvs"][0]["playing"]["title"] == "Hawks at Comets"


async def test_status_flags_tv_on_other_game():
    devs = {"A": FakeDevice("A"), "B": FakeDevice("B", sim_title="Lakers at Celtics"), "C": FakeDevice("C")}
    ctl = Controller(devs)
    await ctl.ping_all()
    assert ctl.status()["content"]["odd"] == ["B"]


async def test_appletv_now_playing():
    from types import SimpleNamespace

    from pyatv.const import DeviceState

    from huddle.devices.appletv import AppleTVDevice

    class Meta:
        app = SimpleNamespace(name="ESPN", identifier="com.espn.ScoreCenter")

        async def playing(self):
            return SimpleNamespace(device_state=DeviceState.Paused, title=None, series_name="Chiefs at Bills", position=42)

    dev = AppleTVDevice("ATV", "10.0.0.2")
    dev._atv = SimpleNamespace(metadata=Meta())
    np = await dev.refresh_now_playing()
    assert (np.state, np.app, np.title, np.position_s) == ("paused", "ESPN", "Chiefs at Bills", 42.0)


def test_audio_match_overrides_title_mismatch():
    tvs = {"A": np_(title="Chiefs at Bills"), "B": np_(title="NFL on CBS")}
    assert content.check(tvs)["state"] == "different"
    r = content.check(tvs, audio={"A": "ok", "B": "ok"})
    assert r["state"] == "same" and r["basis"] == "audio"
