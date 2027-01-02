"""Light sound effects, made here from scratch: no sample files, no licences, no downloads.

Three sounds, all soft and dark on purpose (a bright, loud whoosh is what makes an edit sound
cheap, and hiss was the one thing users complained about):

* ``air``   - a breath of low-passed air that swells into a closer shot and stops with it;
* ``tap``   - a short low wooden tap under a big key word;
* ``title`` - a deep, round touch as the title lands.

They are laid on one track, each at a level relative to how loud the speaker is, and FFmpeg
adds that track under the finished voice (`editor.build_filtergraph`). The voice is not touched.
"""

from __future__ import annotations

import wave
from functools import lru_cache
from pathlib import Path
from typing import Any, NamedTuple

RATE = 48000
DEFAULT_VOICE_DB = -24.0
STUDIO_VOICE_DB = -15.0  # Studio brings every voice to the same loudness
# Where the loudest moment of a sound is, in seconds from its start.
PEAK_AT = {"air": 0.30, "tap": 0.004, "title": 0.012}


class Effect(NamedTuple):
    at: float  # when it should be loudest, in output time
    kind: str  # air | tap | title
    level: float  # dB relative to the speaker


def voice_level(env_db: Any) -> float | None:
    """The speaker's usual level (dBFS) from the energy envelope of the recording."""
    import numpy as np

    if env_db is None or len(env_db) < 20:
        return None
    floor = float(np.percentile(env_db, 10))
    talk = env_db[env_db > max(floor + 10.0, -60.0)]
    return round(float(np.percentile(talk, 65)), 1) if len(talk) >= 10 else None


def _noise(n: int, low: float, high: float, seed: int) -> Any:
    """Noise with smooth spectral edges, the same on every run."""
    import numpy as np

    spectrum = np.fft.rfft(np.random.default_rng(seed).normal(size=n))
    f = np.fft.rfftfreq(n, 1 / RATE)
    spectrum *= 1 / np.sqrt(1 + (low / np.maximum(f, 1)) ** 6) / np.sqrt(1 + (f / high) ** 4)
    return np.fft.irfft(spectrum, n)


@lru_cache(maxsize=8)
def sound(kind: str) -> Any:
    """One effect as float samples, scaled so that its loudest 50 ms have an RMS of 1."""
    import numpy as np

    if kind == "air":
        n = int(RATE * 0.46)
        t = np.arange(n) / RATE
        peak = PEAK_AT["air"]
        swell = np.where(t < peak, np.sin(np.pi / 2 * t / peak) ** 3, np.cos(np.pi / 2 * (t - peak) / (0.46 - peak)) ** 2)
        # The colour opens as it comes closer: dark air at first, a little more edge at the peak.
        open_ = np.clip(t / peak, 0, 1) ** 2
        x = swell * (_noise(n, 180, 520, 11) * (1 - 0.6 * open_) + _noise(n, 300, 1500, 12) * 0.9 * open_)
    elif kind == "tap":
        n = int(RATE * 0.16)
        t = np.arange(n) / RATE
        x = (np.sin(2 * np.pi * 196 * t) * np.exp(-t / 0.030) + 0.45 * np.sin(2 * np.pi * 392 * t + .4) * np.exp(-t / 0.018)
             + 0.12 * _noise(n, 500, 2400, 13) / 0.05 * np.exp(-t / 0.004) * 0.05)
        x *= np.clip(t / 0.002, 0, 1)
    elif kind == "title":
        n = int(RATE * 0.55)
        t = np.arange(n) / RATE
        pitch = 62 + 46 * np.exp(-t / 0.035)
        x = np.sin(2 * np.pi * np.cumsum(pitch) / RATE) * np.exp(-t / 0.13)
        # Phones can't play 62 Hz: a quiet octave pair keeps the touch audible on them.
        x += 0.40 * np.sin(2 * np.pi * np.cumsum(pitch * 3) / RATE) * np.exp(-t / 0.055)
        x *= np.clip(t / 0.005, 0, 1)
    else:
        raise ValueError(kind)
    fade = int(RATE * 0.012)
    x[-fade:] *= np.linspace(1, 0, fade)
    win = int(RATE * 0.05)
    power = np.convolve(x * x, np.ones(win) / win)
    return x / np.sqrt(power.max())


def write_track(path: Path, effects: list[Effect], duration: float, voice_db: float | None,
                channels: int = 1) -> bool:
    """A WAV as long as the video with every effect in its place. False when there is none."""
    import numpy as np

    base = DEFAULT_VOICE_DB if voice_db is None else min(-10.0, max(-45.0, voice_db))
    track = np.zeros(max(1, round(duration * RATE)), dtype="<i2")  # whole minutes of silence: keep them small
    placed = 0
    for effect in effects:
        x = sound(effect.kind) * 10 ** ((base + effect.level) / 20)
        start = round((effect.at - PEAK_AT[effect.kind]) * RATE)
        x = x[max(0, -start):]
        start = max(0, start)
        x = x[:len(track) - start]
        if len(x):
            here = track[start:start + len(x)]
            here[:] = np.clip(here + x * 32767, -29490, 29490)  # 0.9 of full scale
            placed += 1
    if not placed:
        return False
    with wave.open(str(path), "wb") as out:
        out.setparams((channels, 2, RATE, 0, "NONE", "NONE"))
        for i in range(0, len(track), RATE * 30):
            out.writeframesraw(np.repeat(track[i:i + RATE * 30], channels).tobytes())
    return True


def space_out(effects: list[Effect], gap: float) -> list[Effect]:
    """Keep effects rare: the title first, then closer shots, then key words, `gap` seconds apart.

    The title's touch is low and quiet, so the next sound may follow it sooner.
    """
    order = {"title": 0, "air": 1, "tap": 2}
    kept: list[Effect] = []
    for effect in sorted(effects, key=lambda e: (order[e.kind], e.at)):
        if all(abs(effect.at - other.at) >= (min(gap, 2.0) if other.kind == "title" else gap) for other in kept):
            kept.append(effect)
    return sorted(kept)
