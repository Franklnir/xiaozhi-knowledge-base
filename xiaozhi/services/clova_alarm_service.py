"""Synthesized 6-preset remote alarm generator (MP3 24kHz Stereo) for Clova ON+ speakers."""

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
        "description": "Dering bel weker klasik nyaring berulang",
        "duration": "00:08",
        "duration_sec": 8.0,
    },
    {
        "id": "digital_beep",
        "label": "Beep Digital",
        "icon": "⏰",
        "description": "Beep jam digital cepat dan tegas",
        "duration": "00:08",
        "duration_sec": 8.0,
    },
    {
        "id": "morning_chime",
        "label": "Melodi Pagi",
        "icon": "🌅",
        "description": "Akord nada lembut pembangun pagi",
        "duration": "00:08",
        "duration_sec": 8.0,
    },
    {
        "id": "siren_alert",
        "label": "Sirine Darurat",
        "icon": "🚨",
        "description": "Sirine naik-turun tegas untuk peringatan",
        "duration": "00:08",
        "duration_sec": 8.0,
    },
    {
        "id": "doorbell_dingdong",
        "label": "Bel Panggil",
        "icon": "🚪",
        "description": "Nada Ding-Dong jernih 3x untuk memanggil",
        "duration": "00:06",
        "duration_sec": 6.0,
    },
    {
        "id": "mosque_chime",
        "label": "Chime Pengingat",
        "icon": "🕌",
        "description": "Nada chime harmonik 5-ketukan khidmat",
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
    cycle = t % 1.0
    if cycle >= 0.55:
        return 0.0
    strike = cycle % 0.05
    env = _envelope(cycle, 0.55, 0.01, 0.04) * (0.65 + 0.35 * math.sin(2.0 * math.pi * 20.0 * strike))
    tone = 0.6 * math.sin(2.0 * math.pi * 1568.0 * t) + 0.4 * math.sin(2.0 * math.pi * 2349.3 * t)
    return env * tone


def _sample_digital_beep(t: float) -> float:
    cycle = t % 1.0
    # 4 crisp 80ms beeps every 120ms, followed by 520ms pause
    if cycle >= 0.48:
        return 0.0
    sub = cycle % 0.12
    if sub >= 0.08:
        return 0.0
    env = _envelope(sub, 0.08, 0.008, 0.012)
    tone = 0.75 * math.sin(2.0 * math.pi * 2000.0 * t) + 0.25 * math.sin(2.0 * math.pi * 4000.0 * t)
    return env * tone


def _sample_morning_chime(t: float) -> float:
    notes = (523.25, 659.25, 783.99, 1046.50)  # C5 E5 G5 C6
    cycle = t % 2.0
    idx = min(3, int(cycle / 0.42))
    if cycle >= 1.68:
        return 0.0
    local = cycle - idx * 0.42
    freq = notes[idx]
    decay = math.exp(-3.2 * local)
    env = _envelope(local, 0.42, 0.015, 0.05) * decay
    tone = 0.75 * math.sin(2.0 * math.pi * freq * local) + 0.25 * math.sin(2.0 * math.pi * freq * 2.0 * local)
    return env * tone


def _sample_siren_alert(t: float) -> float:
    # Smooth frequency sweep 620Hz <-> 1180Hz every 1s
    phase_mod = 0.5 - 0.5 * math.cos(2.0 * math.pi * t)
    freq = 620.0 + 560.0 * phase_mod
    env = _envelope(t, 8.0, 0.04, 0.12)
    # Approximate integral for continuous phase without clicks
    cum_phase = 2.0 * math.pi * (900.0 * t - (280.0 / (2.0 * math.pi)) * math.sin(2.0 * math.pi * t))
    tone = 0.75 * math.sin(cum_phase) + 0.25 * math.sin(2.0 * cum_phase)
    return env * tone


def _sample_doorbell_dingdong(t: float) -> float:
    cycle = t % 2.0
    if cycle < 0.45:
        local = cycle
        freq = 783.99  # G5 Ding
        env = _envelope(local, 0.45, 0.01, 0.05) * math.exp(-3.5 * local)
    elif cycle < 1.35:
        local = cycle - 0.45
        freq = 622.25  # D#5/E5-ish warm Dong
        env = _envelope(local, 0.90, 0.01, 0.08) * math.exp(-2.8 * local)
    else:
        return 0.0
    tone = 0.75 * math.sin(2.0 * math.pi * freq * local) + 0.25 * math.sin(2.0 * math.pi * freq * 2.0 * local)
    return env * tone


def _sample_mosque_chime(t: float) -> float:
    notes = (440.0, 554.37, 659.25, 880.0, 659.25)  # A4 C#5 E5 A5 E5
    cycle = t % 4.0
    step = 0.65
    idx = int(cycle / step)
    if idx >= len(notes):
        return 0.0
    local = cycle - idx * step
    freq = notes[idx]
    env = _envelope(local, step, 0.02, 0.08) * math.exp(-2.4 * local)
    tone = 0.7 * math.sin(2.0 * math.pi * freq * local) + 0.3 * math.sin(2.0 * math.pi * freq * 1.5 * local)
    return env * tone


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
