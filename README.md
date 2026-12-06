# Huddle

Keeps several TVs watching the same live game in sync. Each streaming box buffers on its own, so they drift apart. Huddle measures how far ahead each TV is, then **pauses the leading boxes over your LAN** for exactly that long. Every TV ends up matching the slowest one.

Supported boxes: **Roku** (ECP), **Apple TV** (pyatv), **Fire TV / Google TV** (ADB over Wi-Fi).

## Setup
```sh
uv venv && uv pip install -e '.[all]'
.venv/bin/huddle discover            # writes config.yaml; add any missing Fire TVs by IP
# edit config.yaml: give TVs friendly names (see config.example.yaml)
.venv/bin/huddle pair-appletv "Bedroom"   # once per Apple TV (PIN shown on TV)
.venv/bin/huddle serve               # then open http://<this-machine-ip>:8000 on your phone
```
Per-box prerequisites:
- **Roku:** Settings → System → Advanced system settings → *Control by mobile apps* → Network access = Default.
- **Fire TV / Google TV:** enable Developer options → *ADB debugging*. On the first connection, accept the prompt on the TV and tick "Always allow".
- **Apple TV:** pair once with the command above.

Try the UI with no TVs: `huddle serve --dry-run`.

## Using it
1. When a clear moment happens (whistle, score change, replay start), tap **"Seen on <TV>"** the instant you see it on that TV. Do this for every TV. Two or three moments give a better average, and the ± figure shows how consistent your taps were.
2. Press **Sync**. TVs that are ahead pause briefly and resume, and all TVs now match the slowest one.
3. Use the **Pause 0.25s / 1s** buttons to fine-tune. Re-sync after ad breaks. (Nudges are disabled while a sync is running or while that TV is already paused.)

## How it works
- `huddle/offsets.py` — the `OffsetSource` protocol (`leads()`, `spread()`, `reset()`) and `ManualTapSource`, which turns taps into a lead for each TV, averaged over cue rounds. A nudge shifts that TV's recorded taps, so taps you've already made stay valid.
- `huddle/sync.py` — `SyncEngine` pauses every leading TV in parallel. Play is timed from when pause was *sent*, so network delay cancels out. It skips leads under 0.25 s and asks for confirmation on holds over 60 s. It also serializes access to each box: a sync and a nudge never overlap, two holds never hit one box, and a background ping never runs during a hold. Once a pause has been sent, play is always attempted, with retries, even if the hold errors or the server shuts down. If play still fails, the result says that TV may still be paused.
- `huddle/controller.py` — `Controller` ties devices, the tap source, the engine and the background ping loop together and owns startup/shutdown. On shutdown it resumes any box mid-hold before closing connections.
- `huddle/server.py` — thin FastAPI layer over `Controller` for the phone UI.
- `huddle/devices/` — one driver per box type, all sharing the `pause()` / `play()` / `ping()` interface. Roku only has a play/pause *toggle*, so its driver reads the player state first and won't toggle a box it didn't pause, or re-toggle after an uncertain command.

## Phase 2 (not built yet)
Put an HDMI splitter and a USB capture dongle on each box. An `AudioXCorrSource` implementing `OffsetSource` would cross-correlate the audio every ~30 s to get the offset within about 10 ms. An auto-sync task in `Controller` would call `await controller.sync(source=audio)` to correct drift; the engine already refuses to overlap it with manual syncs and nudges. Drivers and the UI don't need to change.

## Tests
`.venv/bin/pytest`

## License
MIT, see [LICENSE](LICENSE).
