from __future__ import annotations

import asyncio
from pathlib import Path

from .base import Device, NowPlaying

KEY_DIR = Path.home() / ".huddle"
KEYCODE_MEDIA_PLAY = 126
KEYCODE_MEDIA_PAUSE = 127


class AndroidTVDevice(Device):
    """Fire TV / Google TV via ADB over Wi-Fi (port 5555).

    Enable Developer options > ADB debugging on the box. The first connection
    shows an "Allow USB debugging?" prompt on the TV; tick "Always allow".
    """

    driver = "androidtv"

    def __init__(self, name: str, host: str, port: int = 5555, **kw: object) -> None:
        super().__init__(name, host, **kw)
        self.port = port
        self._dev = None
        self._lock = asyncio.Lock()

    @staticmethod
    def _signer():
        from adb_shell.auth.keygen import keygen
        from adb_shell.auth.sign_pythonrsa import PythonRSASigner

        KEY_DIR.mkdir(exist_ok=True)
        priv = KEY_DIR / "adbkey"
        if not priv.exists():
            keygen(str(priv))
        return PythonRSASigner(priv.with_suffix(".pub").read_text(), priv.read_text())

    async def _connect(self):
        # caller holds self._lock
        if self._dev is not None and self._dev.available:
            return self._dev
        from adb_shell.adb_device_async import AdbDeviceTcpAsync

        dev = AdbDeviceTcpAsync(self.host, self.port, default_transport_timeout_s=5.0)
        signer = await asyncio.to_thread(self._signer)
        await dev.connect(rsa_keys=[signer], auth_timeout_s=30)
        self._dev = dev
        return dev

    async def _shell(self, cmd: str) -> str:
        # One command at a time per connection: adb-shell isn't safe for
        # concurrent use, and a failed command tears the connection down,
        # which must not happen under another in-flight command.
        async with self._lock:
            try:
                dev = await self._connect()
                return await dev.shell(cmd)
            except Exception:
                await self.close()
                raise

    async def pause(self) -> None:
        await self._shell(f"input keyevent {KEYCODE_MEDIA_PAUSE}")

    async def play(self) -> None:
        await self._shell(f"input keyevent {KEYCODE_MEDIA_PLAY}")

    async def _now_playing(self) -> NowPlaying:
        return parse_media_session(await self._shell("dumpsys media_session"))

    async def _ping(self) -> None:
        await self._shell("echo ok")

    async def close(self) -> None:
        if self._dev is not None:
            try:
                await self._dev.close()
            finally:
                self._dev = None


# Friendly names for common streaming apps; anything else shows its package name.
APP_NAMES = {
    "com.google.android.youtube.tvunplugged": "YouTube TV",
    "com.google.android.youtube.tv": "YouTube",
    "com.google.android.youtube": "YouTube",
    "com.espn.score_center": "ESPN",
    "com.espn.gtv": "ESPN",
    "com.fubo.firetv.screen": "Fubo",
    "com.fubo.android": "Fubo",
    "com.hulu.livingroomplus": "Hulu",
    "com.hulu.plus": "Hulu",
    "com.peacocktv.peacockandroid": "Peacock",
    "com.amazon.avod": "Prime Video",
    "com.amazon.amazonvideo.livingroom": "Prime Video",
    "com.netflix.ninja": "Netflix",
    "com.sling": "Sling TV",
    "com.nfl.fantasy.core.android": "NFL",
    "com.gotv.nflgamecenter.us.lite": "NFL",
    "com.cbs.ott": "Paramount+",
    "com.wbd.stream": "Max",
    "com.directv.dtvstream": "DIRECTV",
}

# android.media.session.PlaybackState constants
_PB_STATES = {0: "idle", 1: "idle", 2: "paused", 3: "playing", 4: "buffering", 5: "buffering",
              6: "buffering", 7: "idle", 8: "buffering", 9: "buffering", 10: "buffering", 11: "buffering"}


def parse_media_session(dump: str) -> NowPlaying:
    """Pick the session that is actually playing (or the most recent one) from
    `dumpsys media_session` and turn it into NowPlaying."""
    import re

    stack = dump.split("Sessions Stack", 1)
    if len(stack) < 2:
        return NowPlaying(state="idle")
    sessions: list[dict] = []
    cur: dict | None = None
    for line in stack[1].splitlines():
        line = line.strip()
        if line.startswith("package="):
            cur = {"package": line.split("=", 1)[1].strip()}
            sessions.append(cur)
        elif cur is None:
            continue
        elif line.startswith("active="):
            cur["active"] = line.endswith("true")
        elif line.startswith("state=PlaybackState"):
            m = re.search(r"state=(\d+)", line[len("state=PlaybackState"):])
            if m:
                cur["state"] = _PB_STATES.get(int(m.group(1)), "unknown")
            m = re.search(r"position=(-?\d+)", line)
            if m and int(m.group(1)) >= 0:
                cur["position_s"] = int(m.group(1)) / 1000
        elif line.startswith("metadata:") and "description=" in line:
            desc = line.split("description=", 1)[1].split(",")[0].strip()
            if desc and desc != "null":
                cur["title"] = desc
    if not sessions:
        return NowPlaying(state="idle")
    rank = {"playing": 0, "buffering": 1, "paused": 2}
    best = min(sessions, key=lambda s: (rank.get(s.get("state"), 3), not s.get("active", False)))
    pkg = best["package"]
    return NowPlaying(state=best.get("state", "unknown"), app=APP_NAMES.get(pkg, pkg),
                      title=best.get("title"), position_s=best.get("position_s"))
