"""Tests for quiet-voice auto gain and adaptive speech detection.

Run: .venv\\Scripts\\python.exe scripts\\test_autogain.py
"""

from __future__ import annotations

import sys
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

from autogain import amplify_for_asr, speech_levels  # noqa: E402
from ov_asr import has_speech  # noqa: E402
from recorder import Recorder  # noqa: E402


def load_wav(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as f:
        assert f.getframerate() == 16000 and f.getnchannels() == 1
        data = np.frombuffer(f.readframes(f.getnframes()), dtype="<i2")
    return data.astype(np.float32) / 32768.0


def check(name: str, ok: bool, detail: str = "") -> bool:
    print(f"{name}: {'PASS' if ok else 'FAIL'} {detail}".rstrip())
    return ok


def test_gain_rules(zh: np.ndarray) -> bool:
    rng = np.random.default_rng(0)
    ok = True

    quiet = zh * 0.25  # RMS ~0.0115: below the old fixed 0.012 gate
    out, gain_db = amplify_for_asr(quiet)
    n_out, s_out, _ = speech_levels(out)
    ok &= check(
        "quiet speech amplified",
        gain_db > 3.0 and np.sqrt(np.mean(out**2)) > 0.02 and len(out) == len(quiet),
        f"gain=+{gain_db:.1f}dB speech_rms {speech_levels(quiet)[1]:.4f}->{s_out:.4f}",
    )
    ok &= check(
        "old gate rejects quiet speech",
        not has_speech(quiet),
        f"rms={np.sqrt(np.mean(quiet**2)):.4f}",
    )
    ok &= check("amplified quiet speech passes VAD", has_speech(out), f"rms={np.sqrt(np.mean(out**2)):.4f}")

    # Long trailing silence (reproduces the 18s session that ended with
    # "VAD 未检测到语音" although the preview had text).
    quiet_long = np.concatenate([zh * 0.2, np.zeros(16000 * 12, dtype=np.float32)])
    out_long, gain_long = amplify_for_asr(quiet_long)
    ok &= check("old gate rejects quiet speech + long silence", not has_speech(quiet_long))
    ok &= check(
        "long clip amplified and passes VAD",
        gain_long > 3.0 and has_speech(out_long),
        f"gain=+{gain_long:.1f}dB rms={np.sqrt(np.mean(out_long**2)):.4f}",
    )

    # Loud speech is left untouched.
    _, gain_loud = amplify_for_asr(zh)
    ok &= check("loud speech unchanged", gain_loud == 0.0, f"gain={gain_loud}")

    # Stationary room noise must not be boosted into fake speech.
    noise = rng.normal(0.0, 0.003, 16000 * 4).astype(np.float32)
    out_noise, gain_noise = amplify_for_asr(noise)
    ok &= check(
        "room noise not amplified",
        gain_noise == 0.0 and not has_speech(out_noise),
        f"gain={gain_noise} rms={np.sqrt(np.mean(noise**2)):.4f}",
    )

    silence = np.zeros(16000, dtype=np.float32)
    _, gain_silence = amplify_for_asr(silence)
    ok &= check("digital silence not amplified", gain_silence == 0.0)

    _, gain_off = amplify_for_asr(quiet, enabled=False)
    ok &= check("disabled auto gain leaves audio alone", gain_off == 0.0)
    return ok


def feed(rec: Recorder, rms: float, seconds: float, seed: int = 0) -> None:
    rng = np.random.default_rng(seed)
    block = 800  # 50 ms at 16 kHz
    for _ in range(int(seconds * 16000 / block)):
        data = rng.normal(0.0, rms, block).astype(np.float32)
        rec._callback(data.reshape(-1, 1), block, None, None)


def test_adaptive_speech() -> bool:
    rec = Recorder()
    feed(rec, 0.003, 1.5, seed=1)
    quiet_room = not rec.speaking
    room_level = rec.level
    feed(rec, 0.008, 0.6, seed=2)  # quiet voice
    voice_level = rec.level
    quiet_voice = rec.speaking and voice_level >= 0.08
    feed(rec, 0.003, 0.6, seed=3)
    back_to_silence = not rec.speaking
    ok = True
    ok &= check("steady room noise is not speech", quiet_room, f"level={room_level:.3f}")
    ok &= check("quiet voice detected as speech", quiet_voice, f"level={voice_level:.3f}")
    ok &= check("quiet voice then silence stops speech", back_to_silence)
    return ok


def test_models() -> bool:
    cfg_ok = True
    try:
        from config import load_config
        from asr import ASREngine

        cfg = load_config()
        if not Path(cfg["ov_preview_model_dir"]).exists():
            print("model inference: SKIP (tiny model not found)")
            return True
        engine = ASREngine(
            cfg["model_dir"],
            language="zh",
            num_threads=cfg["num_threads"],
            preview_model_dir=cfg["preview_model_dir"],
            fast_model_dir=cfg["fast_model_dir"],
            model_tier="small",
            ov_model_dir=cfg["ov_model_dir"],
            ov_preview_model_dir=cfg["ov_preview_model_dir"],
            ov_fast_model_dir=cfg["ov_fast_model_dir"],
            ov_device=cfg["ov_device"],
            use_openvino=True,
        )
        engine.load()
        zh = load_wav(ROOT / "tests" / "fixtures" / "zh_test.wav")
        quiet = zh * 0.2
        engine.auto_gain = False
        off_final = engine.transcribe_final(quiet)
        off_preview = engine.transcribe_preview(quiet)
        engine.auto_gain = True
        on_final = engine.transcribe_final(quiet)
        on_preview = engine.transcribe_preview(quiet)
        cfg_ok &= check(
            "quiet final recognised with auto gain",
            "语音输入" in on_final and "语音输入" not in off_final,
            f"{off_final!r} -> {on_final!r}",
        )
        # Preview uses the Tiny model, so check the gist instead of exact words.
        cfg_ok &= check(
            "quiet preview recognised with auto gain",
            bool(on_preview) and "天气" in on_preview and not off_preview,
            f"{off_preview!r} -> {on_preview!r}",
        )
        long_quiet = np.concatenate([zh * 0.2, np.zeros(16000 * 12, dtype=np.float32)])
        long_final = engine.transcribe_final(long_quiet)
        cfg_ok &= check(
            "quiet speech + 12s silence recognised",
            "语音输入" in long_final,
            repr(long_final),
        )
        rng = np.random.default_rng(7)
        noise = rng.normal(0.0, 0.003, 16000 * 4).astype(np.float32)
        noise_final = engine.transcribe_final(noise)
        cfg_ok &= check("room noise returns empty", noise_final == "", repr(noise_final))
        engine.close()
    except Exception as exc:  # pragma: no cover - environment dependent
        import traceback

        traceback.print_exc()
        cfg_ok &= check("model inference", False, str(exc))
    return cfg_ok


def main() -> int:
    zh = load_wav(ROOT / "tests" / "fixtures" / "zh_test.wav")
    ok = True
    ok &= test_gain_rules(zh)
    ok &= test_adaptive_speech()
    if "--no-models" not in sys.argv:
        ok &= test_models()
    print("ALL PASS" if ok else "SOME FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
