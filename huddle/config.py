from __future__ import annotations

from pathlib import Path

import yaml

DEFAULTS = {
    "server": {"host": "0.0.0.0", "port": 8000},
    "sync": {"deadband_s": 0.25, "max_hold_s": 60.0},
    "tvs": [],
}


def load(path: str | Path) -> dict:
    data = yaml.safe_load(Path(path).read_text()) or {}
    cfg = {k: (dict(v) if isinstance(v, dict) else v) for k, v in DEFAULTS.items()}
    for key in ("server", "sync"):
        cfg[key].update(data.get(key) or {})
    cfg["tvs"] = data.get("tvs") or []
    names = [t["name"] for t in cfg["tvs"]]
    if len(names) != len(set(names)):
        raise ValueError("TV names in config must be unique")
    if len(names) < 2:
        raise ValueError("config needs at least two TVs")
    return cfg


def save(path: str | Path, cfg: dict) -> None:
    Path(path).write_text(yaml.safe_dump(cfg, sort_keys=False))
