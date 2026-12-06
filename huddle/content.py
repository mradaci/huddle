"""Are all the TVs showing the same thing? Combines audio matching (strong
evidence) with what each box reports as now playing (a hint)."""
from __future__ import annotations

import re

# words that don't help tell two broadcasts apart
_STOP = {"at", "vs", "v", "versus", "the", "live", "game", "match", "and", "&", "-", "–", "on", "@"}


def _tokens(title: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", title.lower())
    return {w for w in words if w not in _STOP}


def titles_match(a: str, b: str) -> bool:
    """Loose comparison: 'Chiefs at Bills' ~ 'Kansas City Chiefs vs. Buffalo Bills'.

    Only clearly different titles count as a mismatch, since apps word
    things differently.
    """
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return True
    overlap = len(ta & tb) / min(len(ta), len(tb))
    return overlap >= 0.5


def check(tvs: dict[str, dict | None], audio: dict[str, str] | None = None,
          holding: set[str] | None = None) -> dict:
    """Summarise whether every TV is on the same content.

    tvs:     name -> NowPlaying.as_dict() (or None if unknown)
    audio:   name -> audio reading state ("ok", "unsure", ...) for TVs with a
             listener while auto sync is on
    holding: TVs Huddle itself is pausing right now (not a problem)

    Returns {"state": same|different|check|unknown, "basis", "message",
             "odd": [tv...], "not_playing": {tv: reason}}.
    """
    audio = audio or {}
    holding = holding or set()

    not_playing: dict[str, str] = {}
    for tv, np_ in tvs.items():
        if tv in holding or not np_:
            continue
        if np_["state"] == "paused":
            not_playing[tv] = "paused"
        elif np_["state"] == "idle":
            not_playing[tv] = "not playing anything"

    # 1. audio: a TV whose sound doesn't match the rest is showing something else
    audio_odd = sorted(tv for tv, st in audio.items() if st == "unsure")
    audio_ok = sorted(tv for tv, st in audio.items() if st == "ok")

    # 2. titles: group the TVs that report one
    titled = {tv: np_["title"] for tv, np_ in tvs.items() if np_ and np_.get("title")}
    groups: list[list[str]] = []
    for tv, title in titled.items():
        for g in groups:
            if titles_match(titled[g[0]], title):
                g.append(tv)
                break
        else:
            groups.append([tv])
    title_odd: list[str] = []
    if len(groups) > 1:
        groups.sort(key=len, reverse=True)
        title_odd = sorted(tv for g in groups[1:] for tv in g)
        if len(audio_ok) >= 2:
            # A confident audio match beats metadata: same sound = same broadcast,
            # whatever each app calls it.
            title_odd = [tv for tv in title_odd if tv not in audio_ok]

    odd = sorted(set(audio_odd) | set(title_odd))
    if odd:
        basis = "audio" if audio_odd else "titles"
        what = ", ".join(odd)
        if title_odd and not audio_odd:
            main = titled[groups[0][0]]
            msg = f"{what} {'is' if len(odd) == 1 else 'are'} on something else (not “{main}”)"
        else:
            msg = f"{what} {'sounds' if len(odd) == 1 else 'sound'} different: another channel, a replay, or an ad?"
        return {"state": "different", "basis": basis, "message": msg, "odd": odd, "not_playing": not_playing}

    if not_playing:
        msg = "; ".join(f"{tv} is {why}" for tv, why in not_playing.items())
        return {"state": "check", "basis": None, "message": msg, "odd": [], "not_playing": not_playing}

    covered = set(audio_ok) | set(titled)
    if len(audio_ok) >= 2 and covered >= set(tvs):
        return {"state": "same", "basis": "audio", "message": "Same broadcast on every TV (audio match)",
                "odd": [], "not_playing": {}}
    if len(titled) >= 2 and covered >= set(tvs):
        title = next(iter(titled.values()))
        return {"state": "same", "basis": "titles", "message": f"All TVs on “{title}”", "odd": [], "not_playing": {}}
    if len(audio_ok) >= 2 or len(titled) >= 2:
        unknown = sorted(set(tvs) - covered)
        return {"state": "unknown", "basis": "audio" if len(audio_ok) >= 2 else "titles",
                "message": f"Matching so far; can't tell for {', '.join(unknown)}", "odd": [], "not_playing": {}}
    return {"state": "unknown", "basis": None, "message": "Can't confirm what's playing (no titles reported)",
            "odd": [], "not_playing": {}}
