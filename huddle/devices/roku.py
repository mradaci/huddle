from __future__ import annotations

import httpx

from .base import Device


class RokuDevice(Device):
    """Roku External Control Protocol (HTTP on port 8060).

    Requires Settings > System > Advanced system settings >
    Control by mobile apps > Network access = Default/Permissive.
    ECP has no discrete pause/play, only the Play toggle key.
    """

    driver = "roku"

    def __init__(self, name: str, host: str, **kw: object) -> None:
        super().__init__(name, host, **kw)
        self._client = httpx.AsyncClient(base_url=f"http://{host}:8060", timeout=3.0)

    async def _key(self, key: str) -> None:
        r = await self._client.post(f"/keypress/{key}")
        r.raise_for_status()

    async def pause(self) -> None:
        await self._key("Play")

    async def play(self) -> None:
        await self._key("Play")

    async def _ping(self) -> None:
        r = await self._client.get("/query/device-info")
        r.raise_for_status()

    async def close(self) -> None:
        await self._client.aclose()
