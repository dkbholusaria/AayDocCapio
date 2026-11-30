"""ITAT audio captcha solver (bugslayer-style, hardened).

- Fetches /captcha/show then /captcha/listen/ in same session.
- Decodes MP3 via ffmpeg to 16k mono wav.
- Transcribes with faster-whisper (tiny.en by default, optional base.en consensus).
- Normalizes to strict 6-char [0-9A-Z]; never returns non-6-char code.
"""
from __future__ import annotations

import os
import re
import subprocess
import tempfile
import wave
from pathlib import Path

import numpy as np
from faster_whisper import WhisperModel

WORD_TO_CHAR = {
    "zero": "0", "oh": "0", "o": "0",
    "one": "1", "won": "1",
    "two": "2", "to": "2", "too": "2",
    "three": "3",
    "four": "4", "for": "4",
    "five": "5",
    "six": "6",
    "seven": "7",
    "eight": "8", "ate": "8",
    "nine": "9",
}
ALNUM = set("0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ")
_CODE_RE = re.compile(r"^[0-9A-Z]{6}$")

_MODELS: dict[str, WhisperModel] = {}


def _get_model(name: str = "tiny.en") -> WhisperModel:
    if name not in _MODELS:
        _MODELS[name] = WhisperModel(name, device="cpu", compute_type="int8")
    return _MODELS[name]


def normalize(text: str) -> str:
    t = (text or "").lower()
    for w, d in WORD_TO_CHAR.items():
        t = re.sub(rf"\b{re.escape(w)}\b", d, t)
    s = re.sub(r"[^a-z0-9]", "", t).upper()
    s = "".join(c for c in s if c in ALNUM)
    return s


def decode_audio(path: str, sr: int = 16000) -> np.ndarray:
    wav = str(Path(path).with_suffix(".wav"))
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-i", str(path), "-ar", str(sr), "-ac", "1", wav],
        check=True,
    )
    with wave.open(wav, "rb") as wf:
        n = wf.getnframes()
        rate = wf.getframerate()
        ch = wf.getnchannels()
        data = wf.readframes(n)
    try:
        os.unlink(wav)
    except OSError:
        pass
    a = np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0
    if ch > 1:
        a = a.reshape(-1, ch).mean(axis=1)
    if rate != sr:
        x = np.linspace(0, 1, len(a), endpoint=False)
        xi = np.linspace(0, 1, int(len(a) * sr / rate), endpoint=False)
        a = np.interp(xi, x, a).astype(np.float32)
    return a


def transcribe_audio_bytes(audio_bytes: bytes, model_name: str = "tiny.en", beam_size: int = 5) -> dict:
    if not audio_bytes or len(audio_bytes) < 200:
        return {"code": "", "confidence": "none", "reason": "empty-audio", "raw": "", "normalized": ""}
    with tempfile.TemporaryDirectory(prefix="itat-audio-") as td:
        mp3 = os.path.join(td, "cap.mp3")
        with open(mp3, "wb") as f:
            f.write(audio_bytes)
        try:
            audio = decode_audio(mp3)
        except Exception as e:
            return {"code": "", "confidence": "none", "reason": f"decode-error:{e.__class__.__name__}", "raw": "", "normalized": ""}
        model = _get_model(model_name)
        try:
            segs, _ = model.transcribe(
                audio, beam_size=beam_size, language="en", vad_filter=False,
                condition_on_previous_text=False,
            )
            raw = "".join(s.text for s in segs).strip()
        except Exception as e:
            return {"code": "", "confidence": "none", "reason": f"transcribe-error:{e.__class__.__name__}", "raw": "", "normalized": ""}
    norm = normalize(raw)
    # strict 6-char output
    if _CODE_RE.match(norm):
        return {"code": norm, "confidence": "medium", "reason": "audio-6", "raw": raw, "normalized": norm}
    # if longer, try to pick best 6-char window? no, risky. only accept exact 6.
    return {"code": "", "confidence": "none", "reason": f"bad-len:{len(norm)}:{norm}", "raw": raw, "normalized": norm}


def solve_audio_bytes(audio_bytes: bytes) -> dict:
    """Generate ranked strict 6-char candidates from multiple Whisper passes."""
    attempts = []
    configs = [
        ("small.en", 5, 0.0),
        ("base.en", 5, 0.0),
        ("small.en", 10, 0.0),
        ("base.en", 10, 0.0),
        ("small.en", 5, 0.2),
    ]
    for model_name, beam, temp in configs:
        try:
            with tempfile.TemporaryDirectory(prefix="itat-audio-") as td:
                mp3 = os.path.join(td, "cap.mp3")
                with open(mp3, "wb") as f:
                    f.write(audio_bytes)
                audio = decode_audio(mp3)
            model = _get_model(model_name)
            segs, _ = model.transcribe(
                audio, beam_size=beam, language="en", vad_filter=False,
                condition_on_previous_text=False, temperature=temp,
            )
            raw = "".join(s.text for s in segs).strip()
            norm = normalize(raw)
            attempts.append({"model": model_name, "beam": beam, "temp": temp, "raw": raw, "normalized": norm, "code": norm if _CODE_RE.match(norm) else "", "confidence": "medium" if _CODE_RE.match(norm) else "none", "reason": "audio-6" if _CODE_RE.match(norm) else f"bad-len:{len(norm)}:{norm}"})
        except Exception as e:
            attempts.append({"model": model_name, "beam": beam, "temp": temp, "raw": "", "normalized": "", "code": "", "confidence": "none", "reason": f"model-error:{e.__class__.__name__}"})

    from collections import Counter
    valid = [a["normalized"] for a in attempts if _CODE_RE.match(a.get("normalized", ""))]
    counts = Counter(valid)
    ranked = [c for c, _ in counts.most_common()]
    # include any other unique 6-char normalized not in counts? none
    result = {
        "code": ranked[0] if ranked else "",
        "confidence": "high" if counts and counts[ranked[0]] >= 2 else ("medium" if ranked else "none"),
        "reason": "audio-consensus" if counts and counts[ranked[0]] >= 2 else ("audio-6" if ranked else (attempts[-1]["reason"] if attempts else "no-attempts")),
        "raw": next((a["raw"] for a in attempts if a.get("normalized") == ranked[0]), attempts[-1].get("raw", "") if attempts else ""),
        "normalized": ranked[0] if ranked else (attempts[-1].get("normalized", "") if attempts else ""),
        "candidates": ranked[:5],
        "attempts": attempts,
    }
    return result


def should_submit(result: dict | None) -> bool:
    return bool(result and _CODE_RE.match((result.get("code") or "").strip().upper()))
