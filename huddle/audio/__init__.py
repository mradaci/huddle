"""Phase 2: automatic offset measurement from each box's audio.

Each TV gets a *listener* (`huddle listen`, typically on a Raspberry Pi next to
the TV) fed by an HDMI audio extractor. The listener keeps the last minute of
audio, timestamped on its own clock. The Huddle server pulls the same
wall-clock window from every listener, cross-correlates them, and gets each
TV's delay to within a few milliseconds.

Requires the optional `numpy` (server) and `sounddevice` (listener) packages:
    pip install -e '.[auto]'
"""
