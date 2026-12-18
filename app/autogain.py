"""Automatic gain for quiet microphones and quiet speech.

Whisper and Silero VAD expect speech near a normal recording level.  Laptop
array microphones often deliver quiet speech whose whole-clip RMS sits below
the fixed energy gate (0.012), so Voxa used to answer "VAD 未检测到语音" even
though the preview had already recognised a few words.

The gain is computed on speech frames only and is skipped when the input is
just stationary room noise, so amplifying silence does not create
hallucinations.
"""

from __future__ import annotations

import numpy as np

TARGET_SPEECH_RMS = 0.085
MAX_GAIN = 32.0        # +30 dB
SPEECH_FLOOR = 0.0018  # below this there is only digital silence
NOISE_FLOOR_OK = 0.0015
NOISE_SNR = 1.6


def frame_rms(
    audio: np.ndarray, sr: int = 16000, frame_ms: int = 25, hop_ms: int = 10
) -> np.ndarray:
    """RMS of overlapping frames (float64)."""
    x = np.asarray(audio, dtype=np.float64).reshape(-1)
    frame = max(1, int(sr * frame_ms / 1000))
    hop = max(1, int(sr * hop_ms / 1000))
    if len(x) < frame:
        return np.array([float(np.sqrt(np.mean(x * x))) if len(x) else 0.0])
    windows = np.lib.stride_tricks.sliding_window_view(x, frame)[::hop]
    return np.sqrt(np.mean(windows * windows, axis=1))


def speech_levels(audio: np.ndarray) -> tuple[float, float, float]:
    """Return (noise_rms, speech_rms, peak) for a 16 kHz mono clip.

    noise_rms is the 10th percentile of frame RMS (room floor), speech_rms
    the 99th percentile (loud speech frames).  Using 99 instead of 95 keeps
    sparse speech detectable in long recordings with lots of silence, while
    stationary noise percentiles stay tight around its RMS.
    """
    x = np.asarray(audio, dtype=np.float64).reshape(-1)
    if len(x) == 0:
        return 0.0, 0.0, 0.0
    x = x - float(np.mean(x))
    frames = frame_rms(x)
    noise = float(np.percentile(frames, 10))
    speech = float(np.percentile(frames, 99))
    peak = float(np.max(np.abs(x)))
    return noise, speech, peak


def amplify_for_asr(
    audio: np.ndarray,
    enabled: bool = True,
    target_rms: float = TARGET_SPEECH_RMS,
    max_gain: float = MAX_GAIN,
) -> tuple[np.ndarray, float]:
    """Amplify quiet speech to ``target_rms``.

    Returns (audio, gain_db).  Loud clips, digital silence and stationary
    noise are returned with gain 0 dB.
    """
    x = np.asarray(audio, dtype=np.float32).reshape(-1)
    if not enabled or x.size == 0:
        return x, 0.0
    x = x - np.float32(np.mean(x))
    noise, speech, peak = speech_levels(x)
    if peak < 1e-4 or speech < SPEECH_FLOOR:
        return x, 0.0
    if noise >= NOISE_FLOOR_OK and speech < noise * NOISE_SNR:
        # Stationary room noise: do not turn it into fake speech.
        return x, 0.0
    gain = min(float(target_rms) / speech, float(max_gain), 0.98 / peak)
    if gain <= 1.05:
        return x, 0.0
    y = np.clip(x * np.float32(gain), -1.0, 1.0).astype(np.float32)
    return y, float(20.0 * np.log10(gain))
