from __future__ import annotations

import asyncio
from pathlib import Path

from .base import Device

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

    async def _ping(self) -> None:
        await self._shell("echo ok")

    async def close(self) -> None:
        if self._dev is not None:
            try:
                await self._dev.close()
            finally:
                self._dev = None
