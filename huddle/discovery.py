"""Find streaming boxes on the LAN and produce starter config entries."""
from __future__ import annotations

import asyncio
import re
import socket
import time

SSDP_ADDR = ("239.255.255.250", 1900)
ROKU_SEARCH = (
    "M-SEARCH * HTTP/1.1\r\nHost: 239.255.255.250:1900\r\n"
    'Man: "ssdp:discover"\r\nMX: 2\r\nST: roku:ecp\r\n\r\n'
)


def find_rokus(timeout: float = 3.0) -> list[dict]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    sock.settimeout(timeout)
    sock.sendto(ROKU_SEARCH.encode(), SSDP_ADDR)
    found: dict[str, dict] = {}
    try:
        while True:
            data, (ip, _) = sock.recvfrom(2048)
            if re.search(rb"roku:ecp", data, re.I):
                found[ip] = {"name": f"Roku {ip}", "driver": "roku", "host": ip}
    except socket.timeout:
        pass
    finally:
        sock.close()
    return list(found.values())


async def find_apple_tvs(timeout: float = 5.0) -> list[dict]:
    try:
        import pyatv
        from pyatv.const import OperatingSystem
    except ImportError:
        return []
    confs = await pyatv.scan(asyncio.get_running_loop(), timeout=timeout)
    return [
        {"name": c.name, "driver": "appletv", "host": str(c.address), "credentials": None}
        for c in confs
        if c.device_info.operating_system == OperatingSystem.TvOS
    ]


def find_android_tvs(timeout: float = 3.0) -> list[dict]:
    """Google TV / Android TV advertise _androidtvremote2._tcp. Fire TVs mostly
    don't advertise anything useful; add them by IP."""
    try:
        from zeroconf import ServiceBrowser, Zeroconf
    except ImportError:
        return []
    found: dict[str, dict] = {}

    class Listener:
        def add_service(self, zc, type_, name):
            info = zc.get_service_info(type_, name)
            if info and info.parsed_addresses():
                ip = info.parsed_addresses()[0]
                found[ip] = {"name": name.split(".")[0], "driver": "androidtv", "host": ip}

        update_service = add_service

        def remove_service(self, *a):
            pass

    zc = Zeroconf()
    try:
        ServiceBrowser(zc, "_androidtvremote2._tcp.local.", Listener())
        time.sleep(timeout)
    finally:
        zc.close()
    return list(found.values())


async def discover_all() -> list[dict]:
    rokus, androids, apples = await asyncio.gather(
        asyncio.to_thread(find_rokus),
        asyncio.to_thread(find_android_tvs),
        find_apple_tvs(),
    )
    return rokus + apples + androids
