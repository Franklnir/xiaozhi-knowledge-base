"""Synthesized 6-preset remote alarm generator (MP3 24kHz Stereo) for Clova ON+ speakers.

Each preset uses a distinct synthesis family, frequency register, harmonic profile, and rhythm
so all 6 sounds are immediately recognizable on the physical Clova ON+ speaker.
"""

from __future__ import annotations

import array
import math
import shutil
import subprocess
import threading
from typing import Any, Callable, Dict, Optional

SAMPLE_RATE = 24000
MAX_AMP = 28000

CLOVA_ALARM_PRESETS: tuple[Dict[str, Any], ...] = (
    {
        "id": "classic_bell",
        "label": "Bel Klasik",
        "icon": "🔔",
        "description": "Dering bel weker mekanik bergetar nyaring (trrring-trrring)",
        "duration": "00:08",
        "duration_sec": 8.0,
    },
    {
        "id": "digital_beep",
        "label": "Beep Digital",
        "icon": "⏰",
        "description": "Buzzer jam digital Casio 4x bip tajam (square wave 2.5 kHz)",
        "duration": "00:08",
        "duration_sec": 8.0,
    },
    {
        "id": "morning_chime",
        "label": "Melodi Pagi",
        "icon": "🌅",
        "description": "Arpeggio harpa & kotak musik lembut berlapis pembangun pagi",
        "duration": "00:08",
        "duration_sec": 8.0,
    },
    {
        "id": "siren_alert",
        "label": "Sirine Darurat",
        "icon": "🚨",
        "description": "Sirine klakson darurat brass naik-turun cepat & tegas",
        "duration": "00:08",
        "duration_sec": 8.0,
    },
    {
        "id": "doorbell_dingdong",
        "label": "Bel Panggil",
        "icon": "🚪",
        "description": "Chime tabung rumah Ding-Dong bergema jernih 2 nada",
        "duration": "00:06",
        "duration_sec": 6.0,
    },
    {
        "id": "mosque_chime",
        "label": "Chime Pengingat",
        "icon": "🕌",
        "description": "Gong rendah hangat & 3 ketukan lonceng khidmat bergema",
        "duration": "00:08",
        "duration_sec": 8.0,
    },
)

_PRESETS_BY_ID: Dict[str, Dict[str, Any]] = {p["id"]: p for p in CLOVA_ALARM_PRESETS}
_ALARM_MP3_CACHE: Dict[str, bytes] = {}
_CACHE_LOCK = threading.Lock()


def get_clova_alarm_preset(preset_id: str) -> Optional[Dict[str, Any]]:
    key = (preset_id or "").strip().lower()
    if key.endswith(".mp3"):
        key = key[:-4]
    return _PRESETS_BY_ID.get(key)


def _envelope(t_local: float, seg_len: float, attack: float = 0.015, release: float = 0.03) -> float:
    if t_local < 0.0 or t_local >= seg_len:
        return 0.0
    if attack > 0.0 and t_local < attack:
        return t_local / attack
    if release > 0.0 and t_local > (seg_len - release):
        return max(0.0, (seg_len - t_local) / release)
    return 1.0


def _sample_classic_bell(t: float) -> float:
    """Twin-bell mechanical alarm clock: rapid 26 Hz hammer rattle on inharmonic metal partials."""
    cycle = t % 1.0
    if cycle >= 0.64:
        return 0.0

    # Metallic twin-bell inharmonic partials (bright brass/steel dome)
    bell = (
        0.44 * math.sin(2.0 * math.pi * 1380.0 * t)
        + 0.28 * math.sin(2.0 * math.pi * 2115.0 * t)
        + 0.18 * math.sin(2.0 * math.pi * 3190.0 * t)
        + 0.10 * math.sin(2.0 * math.pi * 4620.0 * t)
    )

    if cycle < 0.48:
        # Rapid mechanical striker hits at 26 Hz
        strike_t = cycle % (1.0 / 26.0)
        hammer = 0.42 + 0.58 * math.exp(-55.0 * strike_t)
        env = _envelope(cycle, 0.48, 0.008, 0.02) * hammer
        return 0.92 * env * bell

    # Short metallic ring-out after hammer stops
    tail_t = cycle - 0.48
    env = math.exp(-16.0 * tail_t) * _envelope(tail_t, 0.16, 0.0, 0.03)
    return 0.55 * env * bell


def _sample_digital_beep(t: float) -> float:
    """Classic digital wristwatch piezo buzzer: crisp band-limited square wave at 2520 Hz."""
    cycle = t % 1.0
    # 4 crisp 55ms beeps every 95ms (0.0..0.38s), followed by 620ms silence
    if cycle >= 0.38:
        return 0.0
    sub = cycle % 0.095
    if sub >= 0.055:
        return 0.0
    env = _envelope(sub, 0.055, 0.003, 0.005)
    f = 2520.0
    # Odd harmonics approximate a sharp piezo square wave cleanly without aliasing
    sq = (
        0.74 * math.sin(2.0 * math.pi * f * t)
        + 0.24 * math.sin(2.0 * math.pi * (3.0 * f) * t)
        + 0.12 * math.sin(2.0 * math.pi * (5.0 * f) * t)
    )
    return 0.85 * env * math.tanh(1.25 * sq)


def _sample_morning_chime(t: float) -> float:
    """Warm overlapping harp / music-box Maj9 arpeggio (gentle, melodic, airy)."""
    notes = (
        261.63,  # C4
        329.63,  # E4
        392.00,  # G4
        493.88,  # B4
        587.33,  # D5
        783.99,  # G5
        659.25,  # E5
        523.25,  # C5
    )
    phrase = t % 4.0
    step = 0.42
    val = 0.0
    # Sum overlapping plucked notes so harmonies bloom gently together
    for idx, freq in enumerate(notes):
        onset = idx * step
        dt = phrase - onset
        if dt < 0.0 or dt > 1.45:
            continue
        env = _envelope(dt, 1.45, 0.018, 0.18) * math.exp(-2.15 * dt)
        vib = 1.0 + 0.003 * math.sin(2.0 * math.pi * 4.8 * dt)
        # Warm harp pluck: strong fundamental, gentle 2nd harmonic, whisper of 3rd
        tone = (
            0.78 * math.sin(2.0 * math.pi * freq * vib * dt)
            + 0.17 * math.sin(2.0 * math.pi * freq * 2.0 * dt)
            + 0.05 * math.sin(2.0 * math.pi * freq * 3.0 * dt)
        )
        val += 0.46 * env * tone
    return max(-0.95, min(0.95, val))


def _sample_siren_alert(t: float) -> float:
    """Urgent brass/sawtooth emergency siren sweeping 440 Hz <-> 1320 Hz in 1.6s whoops."""
    period = 1.6
    # Continuous phase integral for f(t) = 880 - 440*cos(2*pi*t/period)
    omega = 2.0 * math.pi / period
    cum_phase = 2.0 * math.pi * (880.0 * t - (440.0 / omega) * math.sin(omega * t))
    env = _envelope(t, 8.0, 0.04, 0.14)
    # Brassy sawtooth harmonics for unmistakable urgent horn character
    saw = (
        0.56 * math.sin(cum_phase)
        + 0.28 * math.sin(2.0 * cum_phase)
        + 0.18 * math.sin(3.0 * cum_phase)
        + 0.11 * math.sin(4.0 * cum_phase)
        + 0.07 * math.sin(5.0 * cum_phase)
    )
    # Slight pulse emphasis on the upper sweep crest
    crest = 0.82 + 0.18 * (0.5 - 0.5 * math.cos(omega * t))
    return 0.88 * env * crest * math.tanh(1.3 * saw)


def _sample_doorbell_dingdong(t: float) -> float:
    """Authentic 2-tone tubular home doorbell (DING E5 -> deep resonant DOOOONG C5+C4)."""
    cycle = t % 2.0
    val = 0.0

    # Note 1: DING (E5 = 659.25 Hz) struck at t=0.00, rings through the DONG
    if 0.0 <= cycle < 1.15:
        dt1 = cycle
        env1 = _envelope(dt1, 1.15, 0.006, 0.12) * math.exp(-3.4 * dt1)
        ding = (
            0.66 * math.sin(2.0 * math.pi * 659.25 * dt1)
            + 0.22 * math.sin(2.0 * math.pi * 1318.50 * dt1) * math.exp(-2.0 * dt1)
            + 0.12 * math.sin(2.0 * math.pi * 1819.53 * dt1) * math.exp(-5.0 * dt1)  # 2.76x tubular overtone
        )
        val += 0.80 * env1 * ding

    # Note 2: DOOOONG (C5 = 523.25 Hz + warm octave C4 = 261.63 Hz) struck at t=0.44
    if 0.44 <= cycle < 1.88:
        dt2 = cycle - 0.44
        env2 = _envelope(dt2, 1.44, 0.008, 0.16) * math.exp(-2.05 * dt2)
        dong = (
            0.55 * math.sin(2.0 * math.pi * 523.25 * dt2)
            + 0.26 * math.sin(2.0 * math.pi * 261.63 * dt2)
            + 0.13 * math.sin(2.0 * math.pi * 1046.50 * dt2) * math.exp(-2.2 * dt2)
            + 0.06 * math.sin(2.0 * math.pi * 1444.17 * dt2) * math.exp(-5.5 * dt2)
        )
        val += 0.88 * env2 * dong

    return max(-0.95, min(0.95, val))


def _sample_mosque_chime(t: float) -> float:
    """Solemn deep brass gong (220 Hz) followed by 3 slow resonant contemplative chimes."""
    cycle = t % 4.0
    val = 0.0

    # 1. Deep solemn gong at t=0.00s (A3=220 Hz + warm fifth E4=329.63 Hz + octave A4=440 Hz)
    if cycle < 2.2:
        dt0 = cycle
        env0 = _envelope(dt0, 2.2, 0.025, 0.25) * math.exp(-1.55 * dt0)
        shimmer = 1.0 + 0.08 * math.sin(2.0 * math.pi * 2.5 * dt0)
        gong = (
            0.52 * math.sin(2.0 * math.pi * 220.0 * dt0)
            + 0.24 * math.sin(2.0 * math.pi * 329.63 * dt0)
            + 0.16 * math.sin(2.0 * math.pi * 440.0 * dt0)
            + 0.08 * math.sin(2.0 * math.pi * 659.25 * dt0) * math.exp(-2.0 * dt0)
        )
        val += 0.82 * env0 * shimmer * gong

    # 2. Three slow solemn chimes: E4 (329.63) -> A4 (440.0) -> E4 (329.63)
    chimes = ((1.20, 329.63), (1.95, 440.00), (2.70, 329.63))
    for onset, freq in chimes:
        dt = cycle - onset
        if dt < 0.0 or dt > 1.25:
            continue
        env = _envelope(dt, 1.25, 0.022, 0.16) * math.exp(-2.1 * dt)
        tone = (
            0.68 * math.sin(2.0 * math.pi * freq * dt)
            + 0.22 * math.sin(2.0 * math.pi * (freq * 1.5) * dt) * math.exp(-1.8 * dt)
            + 0.10 * math.sin(2.0 * math.pi * (freq * 0.5) * dt)
        )
        val += 0.62 * env * tone

    return max(-0.95, min(0.95, val))


_SAMPLE_GENERATORS: Dict[str, Callable[[float], float]] = {
    "classic_bell": _sample_classic_bell,
    "digital_beep": _sample_digital_beep,
    "morning_chime": _sample_morning_chime,
    "siren_alert": _sample_siren_alert,
    "doorbell_dingdong": _sample_doorbell_dingdong,
    "mosque_chime": _sample_mosque_chime,
}


def synthesize_alarm_pcm(preset_id: str, sample_rate: int = SAMPLE_RATE) -> bytes:
    """Synthesize stereo S16_LE PCM bytes for one of the 6 whitelisted alarm presets."""
    preset = get_clova_alarm_preset(preset_id)
    if not preset:
        raise ValueError(f"Unknown alarm preset: {preset_id}")
    fn = _SAMPLE_GENERATORS[preset["id"]]
    total_frames = int(float(preset["duration_sec"]) * sample_rate)
    samples = array.array("h")
    inv_sr = 1.0 / float(sample_rate)
    for i in range(total_frames):
        val = fn(i * inv_sr)
        if val > 1.0:
            val = 1.0
        elif val < -1.0:
            val = -1.0
        s16 = int(val * MAX_AMP)
        samples.append(s16)
        samples.append(s16)
    return samples.tobytes()


def get_clova_alarm_mp3(preset_id: str) -> bytes:
    """Return cached 24kHz stereo MP3 bytes for the requested preset (encoded once via ffmpeg)."""
    preset = get_clova_alarm_preset(preset_id)
    if not preset:
        raise KeyError(preset_id)
    pid = preset["id"]
    with _CACHE_LOCK:
        cached = _ALARM_MP3_CACHE.get(pid)
        if cached:
            return cached

    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        raise RuntimeError("ffmpeg binary is required to encode alarm MP3")

    pcm_bytes = synthesize_alarm_pcm(pid, sample_rate=SAMPLE_RATE)
    proc = subprocess.run(
        [
            ffmpeg_bin,
            "-v",
            "error",
            "-f",
            "s16le",
            "-ar",
            str(SAMPLE_RATE),
            "-ac",
            "2",
            "-i",
            "pipe:0",
            "-c:a",
            "libmp3lame",
            "-b:a",
            "96k",
            "-f",
            "mp3",
            "pipe:1",
        ],
        input=pcm_bytes,
        capture_output=True,
        check=True,
        timeout=15,
    )
    mp3_bytes = proc.stdout
    with _CACHE_LOCK:
        _ALARM_MP3_CACHE[pid] = mp3_bytes
    return mp3_bytes
