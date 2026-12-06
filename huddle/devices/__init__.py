from __future__ import annotations

from .base import Device
from .fake import FakeDevice


def make_device(cfg: dict, dry_run: bool = False) -> Device:
    cfg = dict(cfg)
    driver = "fake" if dry_run else cfg.pop("driver", "fake")
    cfg.pop("driver", None)
    if driver == "fake":
        return FakeDevice(**cfg)
    if driver == "roku":
        from .roku import RokuDevice
        return RokuDevice(**cfg)
    if driver == "appletv":
        from .appletv import AppleTVDevice
        return AppleTVDevice(**cfg)
    if driver == "androidtv":
        from .androidtv import AndroidTVDevice
        return AndroidTVDevice(**cfg)
    raise ValueError(f"unknown driver {driver!r} for {cfg.get('name')}")


__all__ = ["Device", "FakeDevice", "make_device"]
