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
3. Use the **Pause 0.25s / 1s** buttons to fine-tune. Re-sync after ad breaks.

## How it works
- `huddle/offsets.py` — `ManualTapSource` turns taps into a lead for each TV, averaged over cue rounds.
- `huddle/sync.py` — `SyncEngine` pauses every leading TV in parallel. Play is timed from when pause was *sent*, so network delay cancels out. It skips leads under 0.25 s and asks for confirmation on holds over 60 s.
- `huddle/devices/` — one driver per box type, all sharing the `pause()` / `play()` / `ping()` interface.

## Phase 2 (not built yet)
Put an HDMI splitter and a USB capture dongle on each box. An `AudioXCorrSource` (same `leads()` interface) would cross-correlate the audio every ~30 s to get the offset within about 10 ms, and `SyncEngine` would correct drift automatically.

## Tests
`.venv/bin/pytest`

## License
MIT, see [LICENSE](LICENSE).
