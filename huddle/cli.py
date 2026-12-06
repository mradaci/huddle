from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from pathlib import Path

from . import config as config_mod


def cmd_serve(args) -> None:
    import uvicorn

    from .server import create_app

    cfg = config_mod.load(args.config)
    app = create_app(cfg, dry_run=args.dry_run, simulate=args.simulate)
    host = args.host or cfg["server"]["host"]
    port = args.port or cfg["server"]["port"]
    print(f"Huddle on http://{host}:{port}  (open it on your phone using this machine's LAN IP)")
    uvicorn.run(app, host=host, port=port, log_level="info")


def cmd_listen(args) -> None:
    import time

    import uvicorn

    from .audio.listener import RATE, build_listener_app, start_capture
    from .audio.ring import RingBuffer

    ring = RingBuffer(RATE, seconds=60)
    device = int(args.device) if args.device and args.device.isdigit() else args.device
    stream = start_capture(ring, device, device_rate=args.rate)
    print(f"Huddle listener on http://{args.host}:{args.port}  (audio device: {args.device or 'default'})")
    print(f"Add to that TV in the server's config.yaml:  listener: http://<this-machine-ip>:{args.port}")
    try:
        uvicorn.run(build_listener_app(ring), host=args.host, port=args.port, log_level="warning")
    finally:
        stream.stop()
        stream.close()


def cmd_audio_devices(args) -> None:
    from .audio.listener import list_devices

    print(list_devices())


def cmd_discover(args) -> None:
    from .discovery import discover_all

    found = asyncio.run(discover_all())
    if not found:
        print("No boxes found. Add them to the config by IP (see config.example.yaml).")
        return
    for d in found:
        print(f"  {d['driver']:10} {d['host']:16} {d['name']}")
    path = Path(args.config)
    if path.exists() and not args.force:
        print(f"\n{path} exists; not overwriting (use --force).")
        return
    config_mod.save(path, {**config_mod.DEFAULTS, "tvs": found})
    print(f"\nWrote {path}. Rename the TVs to something friendly, e.g. 'Living Room'.")


def cmd_pair_appletv(args) -> None:
    import pyatv
    from pyatv.const import Protocol

    import yaml

    cfg_path = Path(args.config)
    raw = yaml.safe_load(cfg_path.read_text())
    tv = next((t for t in raw["tvs"] if t["name"] == args.name), None)
    if not tv or tv.get("driver") != "appletv":
        sys.exit(f"No appletv entry named {args.name!r} in {cfg_path}")

    async def pair():
        loop = asyncio.get_running_loop()
        confs = await pyatv.scan(loop, hosts=[tv["host"]], timeout=5)
        if not confs:
            sys.exit(f"Apple TV not found at {tv['host']}")
        pairing = await pyatv.pair(confs[0], Protocol.Companion, loop)
        try:
            await pairing.begin()
            pin = await asyncio.to_thread(input, "Enter the PIN shown on the TV: ")
            pairing.pin(pin.strip())
            await pairing.finish()
        finally:
            await pairing.close()
        if not pairing.has_paired:
            sys.exit("Pairing failed")
        return pairing.service.credentials

    tv["credentials"] = asyncio.run(pair())
    config_mod.save(cfg_path, raw)
    print(f"Paired {args.name}; credentials saved to {cfg_path}")


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="huddle", description="Keep multiple TVs' live streams in sync")
    p.add_argument("-c", "--config", default="config.yaml")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("serve", help="run the phone web UI + sync server")
    s.add_argument("--dry-run", action="store_true", help="use fake devices (no commands sent to TVs)")
    s.add_argument("--simulate", action="store_true",
                   help="fake TVs that drift + simulated audio listeners, to try auto sync with no hardware")
    s.add_argument("--host")
    s.add_argument("--port", type=int)
    s.set_defaults(func=cmd_serve)

    li = sub.add_parser("listen", help="Phase 2: run next to a TV and serve its audio to the Huddle server")
    li.add_argument("--device", help="audio input name or index (see `huddle audio-devices`)")
    li.add_argument("--rate", type=int, default=48000, help="capture sample rate (multiple of 8000)")
    li.add_argument("--host", default="0.0.0.0")
    li.add_argument("--port", type=int, default=8770)
    li.set_defaults(func=cmd_listen)

    ad = sub.add_parser("audio-devices", help="list audio inputs for `huddle listen`")
    ad.set_defaults(func=cmd_audio_devices)

    d = sub.add_parser("discover", help="scan the LAN for Roku / Apple TV / Google TV and write config")
    d.add_argument("--force", action="store_true")
    d.set_defaults(func=cmd_discover)

    a = sub.add_parser("pair-appletv", help="pair with an Apple TV from the config (PIN on screen)")
    a.add_argument("name")
    a.set_defaults(func=cmd_pair_appletv)

    args = p.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    args.func(args)


if __name__ == "__main__":
    main()
