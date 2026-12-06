# Huddle

Keeps several TVs watching the same live game in sync. Each streaming box buffers on its own, so they drift apart. Huddle measures how far ahead each TV is, then **pauses the leading boxes over your LAN** for exactly that long. Every TV ends up matching the slowest one.

Supported boxes: **Roku** (ECP), **Apple TV** (pyatv), **Fire TV / Google TV** (ADB over Wi-Fi).

There are two ways to measure how far apart the TVs are, and they work side by side:

| | Manual sync (Phase 1) | Auto sync (Phase 2) |
|---|---|---|
| Hardware | none, just your phone | per TV: HDMI audio extractor + USB audio input + small computer (e.g. Raspberry Pi) |
| How | tap "Seen on <TV>" on a shared moment, press Sync | listens to each box's audio and compares it every ~30 s |
| Accuracy | ±0.25–0.5 s | ±10–50 ms |
| Keeps up with drift | only when you re-tap | automatically, including after ad breaks and rebuffers |

**Manual sync always works.** Auto sync covers only the TVs that have a listener, and only while it can hear them. If a listener is unplugged or offline, a TV is paused or muted, or the TVs are showing different ads, that TV is simply skipped and the phone shows why. You can always fall back to tapping, for one TV or for all of them, without changing any settings.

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

Try it with no TVs:
- `huddle serve --dry-run` uses fake TVs for manual sync.
- `huddle serve --simulate` uses fake TVs that start out of sync and rebuffer now and then, with simulated audio, so you can watch auto sync work.

## Using it
1. When a clear moment happens (whistle, score change, replay start), tap **"Seen on <TV>"** the instant you see it on that TV. Do this for every TV. Two or three moments give a better average, and the ± figure shows how consistent your taps were.
2. Press **Sync**. TVs that are ahead pause briefly and resume, and all TVs now match the slowest one.
3. Use the **Pause 0.25s / 1s** buttons to fine-tune. Re-sync after ad breaks. (Nudges are disabled while a sync is running or while that TV is already paused.)

## Now playing check
Each TV card shows what its box reports it's playing, e.g. `YouTube TV · Chiefs at Bills · ▶`. The **Now playing** row at the top says whether every TV is on the same broadcast:

- **Matched / Same:** the audio matches (auto sync on), or the titles agree.
- **Different:** a TV's audio doesn't match the others, or its title clearly differs. The headline switches to "Wrong game" and that TV is marked red.
- **Check:** a TV is paused or not playing anything. Syncs skip it rather than sending it a pause.
- **Unconfirmed:** the boxes didn't report enough to tell.

What each box reports: **Apple TV** gives the app, usually the title, and the play state. **Roku** gives the app and play state, but not the title. **Fire TV / Google TV** give the app and play state, and the title in some apps. When the audio matches confidently, that overrides different titles, because apps label the same game differently.

## Auto sync setup (Phase 2, optional)
For each TV you want auto-synced:

1. **Audio tap:** streaming box → **HDMI audio extractor** → TV. The extractor's analog or optical output goes into a **USB audio input** on a small computer next to the TV. A Raspberry Pi works; so does the Huddle server itself if the TV is close by.
   - Don't use an HDMI *video* capture card. Streaming apps copy-protect the video (HDCP), so those usually record a black screen. Only the audio is needed.
2. **Listener:** on that computer, install Huddle with `uv pip install -e '.[auto]'`, then:
   ```sh
   huddle audio-devices                  # find the USB input's name or number
   huddle listen --device 2              # serves the last 60 s of audio on port 8770
   ```
3. **Server config:** add `listener: http://<that-computer-ip>:8770` to the TV in `config.yaml`, then restart `huddle serve`. An **Auto sync** card appears on the phone page.

The listener's clock doesn't need to be set accurately: the server measures each listener's clock offset over the network every time it takes a measurement.

How it behaves:
- Every `auto.interval_s` it pulls the same 30 s window from every listener and cross-correlates the audio (GCC-PHAT), giving each TV's delay to within a few milliseconds.
- If a TV is ahead by more than the deadband, it pauses that TV for exactly the gap, just like a manual sync.
- After any pause it waits until the 30 s window is clear of it before measuring again.
- Gaps over `max_hold_s` need you to press **Apply big gap**.
- Manual taps, nudges and auto sync never run at the same time.
- If the TVs' pictures differ slightly even when their audio matches (e.g. one TV has extra picture processing), set `audio_offset_ms` for that TV.

## How it works
- `huddle/offsets.py` — the `OffsetSource` protocol (`leads()`, `spread()`, `reset()`) and `ManualTapSource`, which turns taps into a lead for each TV, averaged over cue rounds. A nudge shifts that TV's recorded taps, so taps you've already made stay valid.
- `huddle/sync.py` — `SyncEngine` pauses every leading TV in parallel. Play is timed from when pause was *sent*, so network delay cancels out. It skips leads under 0.25 s and asks for confirmation on holds over 60 s. It also serializes access to each box: a sync and a nudge never overlap, two holds never hit one box, and a background ping never runs during a hold. Once a pause has been sent, play is always attempted, with retries, even if the hold errors or the server shuts down. If play still fails, the result says that TV may still be paused.
- `huddle/controller.py` — `Controller` ties devices, the tap source, the optional audio source, the engine and the background ping and auto-sync loops together and owns startup/shutdown. On shutdown it resumes any box mid-hold before closing connections.
- `huddle/server.py` — thin FastAPI layer over `Controller` for the phone UI.
- `huddle/devices/` — one driver per box type, all sharing the `pause()` / `play()` / `ping()` interface, plus an optional `_now_playing()` (app, title, state).
- `huddle/content.py` — the same-content check (audio first, then loose title matching). Roku only has a play/pause *toggle*, so its driver reads the player state first and won't toggle a box it didn't pause, or re-toggle after an uncertain command.

- `huddle/audio/` — Phase 2:
  - `listener.py` + `ring.py`: the `huddle listen` service. It keeps a timestamped 60 s ring buffer at 8 kHz mono.
  - `clients.py`: talks to listeners over HTTP and syncs their clocks, plus the simulated listeners.
  - `signal.py`: GCC-PHAT delay estimate with a confidence score.
  - `source.py`: `AudioXCorrSource`, another `OffsetSource`.
  - The auto loop lives in `Controller.auto_check`.

## Tests
`.venv/bin/pytest`

## License
MIT, see [LICENSE](LICENSE).
