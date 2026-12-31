"""VieNeu-TTS local FastAPI server (OpenAI-compatible /v1/audio/speech + /tts).

Outputs 16 kHz mono audio for LiveTalking's built-in `omnitts` plugin:
- response_format="pcm": streams raw int16 little-endian mono 16 kHz chunks (lowest latency).
- response_format="wav": returns a complete 16-bit PCM WAV file at 16 kHz mono.

Voice drop-in folder: ../assets/voice_samples/
  - If any .wav file is placed there, the first one (alphabetically) is cloned automatically.
  - Otherwise uses the default preset Vietnamese voice from VieNeu-TTS v3 Turbo.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import re
import subprocess
import sys
import time
import wave
from pathlib import Path
from typing import Any, Iterator

import httpx

# Prevent UnicodeEncodeError on Windows cp1252 consoles when logging Vietnamese text
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import numpy as np
import soundfile as sf
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel
from scipy.signal import butter, resample_poly, sosfilt

# Configure eSpeak-NG on Windows automatically before importing vieneu
_ESPEAK_DIR = Path(r"C:\Program Files\eSpeak NG")
if _ESPEAK_DIR.exists():
    os.environ.setdefault("PHONEMIZER_ESPEAK_LIBRARY", str(_ESPEAK_DIR / "libespeak-ng.dll"))
    if str(_ESPEAK_DIR) not in os.environ.get("PATH", ""):
        os.environ["PATH"] = f"{_ESPEAK_DIR};{os.environ.get('PATH', '')}"

from vieneu import Vieneu  # noqa: E402

TARGET_SR = 16000
ROOT_DIR = Path(__file__).resolve().parent.parent
LOG_DIR = ROOT_DIR / "logs"
VOICE_DIR = ROOT_DIR / "assets" / "voice_samples"
VOICE_CONFIG_PATH = ROOT_DIR / "data" / "voice_config.json"
CUSTOM_VOICE_NAME = "shop_voice"
PREVIEW_CUSTOM_VOICE_NAME = "preview_custom"
DEFAULT_PREVIEW_TEXT = "Chào anh chị ghé phiên live sách chính hãng Alpha Books ạ, hôm nay cuốn Phi Lý Trí chỉ 119 nghìn thôi nha!"

_budget_cfg: dict = {"auto_fallback": False, "elevenlabs_daily_limit": 0}
_audio_fx_cfg: dict = {
    "loudnorm_enabled": True,
    "dynamic_emotion_enabled": True,
    "vieneu_emotion_cues": True,
    "current_tone": "shopee_mc",
}
_tts_usage: dict = {"date": "", "elevenlabs_chars": 0, "elevenlabs_requests": 0, "vieneu_requests": 0}

_HPF_SOS = butter(2, 80.0 / (TARGET_SR / 2.0), btype="highpass", output="sos")
_VALID_TONES = ("shopee_mc", "expert", "genz", "sing")
_TONE_VIENEU_PROFILES: dict[str, dict[str, float]] = {
    "shopee_mc": {"temperature": 0.72, "top_p": 0.92, "silence_p": 0.14},
    "expert": {"temperature": 0.64, "top_p": 0.90, "silence_p": 0.18},
    "genz": {"temperature": 0.92, "top_p": 0.96, "silence_p": 0.10},
    "sing": {"temperature": 0.95, "top_p": 0.96, "silence_p": 0.12},
}
_EMOTION_TAG_STRIP_RE = re.compile(
    r"\[\s*(?:cười|thở dài|hắng giọng|chuckle|sigh|clear throat)\s*\]|<\|emotion_\d+\|>",
    re.IGNORECASE,
)


def _broadcast_process_audio(audio_16k: np.ndarray, enabled: bool = True) -> np.ndarray:
    """Broadcast chain: 80Hz HPF + active RMS normalization (~ -14 LUFS) + soft-knee limiter."""
    x = np.asarray(audio_16k, dtype=np.float32)
    if not enabled or x.size < 64:
        return np.clip(x, -1.0, 1.0)
    # 1. Remove sub-bass rumble / plosives
    y = sosfilt(_HPF_SOS, x).astype(np.float32)
    # 2. Active-speech RMS normalization targeting ~0.199 (-14 dBFS / LUFS speech equivalent)
    active = y[np.abs(y) > 0.008]
    rms = float(np.sqrt(np.mean(active * active))) if active.size >= 32 else float(np.sqrt(np.mean(y * y)))
    if rms > 1e-4:
        gain = float(np.clip(0.199 / rms, 0.35, 3.2))
        y = y * gain
    # 3. Soft-knee peak limiter (threshold 0.72, ceiling 0.891 ≈ -1 dBFS)
    threshold = 0.72
    ceiling = 0.891
    mag = np.abs(y)
    over = mag > threshold
    if np.any(over):
        headroom = ceiling - threshold
        y_over = threshold + headroom * np.tanh((mag[over] - threshold) / headroom)
        y[over] = np.sign(y[over]) * y_over
    return np.clip(y, -1.0, 1.0)


def _process_pcm16_chunk(pcm_bytes: bytes, enabled: bool = True) -> bytes:
    """Low-latency PCM16 chunk processing matching broadcast level & soft limiter."""
    if not enabled or not pcm_bytes:
        return pcm_bytes
    if len(pcm_bytes) % 2 == 1:
        pcm_bytes = pcm_bytes[:-1]
    if not pcm_bytes:
        return pcm_bytes
    arr = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0
    proc = _broadcast_process_audio(arr, enabled=True)
    return (np.clip(proc, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes()


def _strip_emotion_cues(text: str) -> str:
    """Always strip VieNeu bracket cues before sending text to ElevenLabs."""
    cleaned = _EMOTION_TAG_STRIP_RE.sub("", text or "")
    return re.sub(r"\s{2,}", " ", cleaned).strip()


def _prepare_text_for_vieneu(text: str, tone: str | None = None) -> str:
    """Optionally inject at most 1 subtle VieNeu v3 Turbo emotion tag for lively tones."""
    src = (text or "").strip()
    if not src or not _audio_fx_cfg.get("vieneu_emotion_cues", True):
        return _strip_emotion_cues(src)
    if _EMOTION_TAG_STRIP_RE.search(src):
        return src
    active_tone = (tone or _audio_fx_cfg.get("current_tone") or "shopee_mc").strip().lower()
    if active_tone not in ("genz", "sing"):
        return src
    low = src.lower()
    if any(k in low for k in ("ủ ê", "buồn quá", "mệt quá", "thở dài")):
        return f"[thở dài] {src}"
    if any(k in low for k in ("haha", "hihi", "mát mát", "vui quá", "cười", "trời ơi", "ủa ", "người yêu", "xinh")):
        return f"[cười] {src}"
    return src


def _apply_elevenlabs_emotion(cfg: dict, tone: str | None = None) -> dict:
    """Adjust ElevenLabs stability/style/speed dynamically based on current tone."""
    out = dict(cfg)
    if not _audio_fx_cfg.get("dynamic_emotion_enabled", True):
        return out
    active_tone = (tone or _audio_fx_cfg.get("current_tone") or "shopee_mc").strip().lower()
    stab = float(out.get("stability", 0.50))
    style = float(out.get("style", 0.15))
    speed = float(out.get("speed", 1.0))
    if active_tone == "expert":
        out["stability"] = _clamp(stab + 0.12, 0.0, 1.0)
        out["style"] = _clamp(min(style, 0.10), 0.0, 1.0)
        out["speed"] = _clamp(speed - 0.04, 0.85, 1.15)
    elif active_tone in ("genz", "sing"):
        out["stability"] = _clamp(stab - 0.10, 0.0, 1.0)
        out["style"] = _clamp(style + 0.16, 0.0, 1.0)
        out["speed"] = _clamp(speed + 0.04, 0.85, 1.18)
    else:  # shopee_mc serious sales pitch
        out["stability"] = _clamp(stab + 0.06, 0.0, 1.0)
        out["style"] = _clamp(min(style, 0.15), 0.0, 1.0)
        out["speed"] = _clamp(speed, 0.85, 1.15)
    return out


def _get_vieneu_prosody(tone: str | None = None) -> dict[str, float]:
    if not _audio_fx_cfg.get("dynamic_emotion_enabled", True):
        return {}
    active_tone = (tone or _audio_fx_cfg.get("current_tone") or "shopee_mc").strip().lower()
    return dict(_TONE_VIENEU_PROFILES.get(active_tone, _TONE_VIENEU_PROFILES["shopee_mc"]))


def _tts_usage_path() -> Path:
    return LOG_DIR / f"tts_usage_{time.strftime('%Y%m%d')}.json"


def _ensure_tts_usage_loaded() -> dict:
    global _tts_usage
    today = time.strftime("%Y-%m-%d")
    if _tts_usage.get("date") != today:
        p = _tts_usage_path()
        loaded = None
        if p.exists():
            try:
                raw = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and raw.get("date") == today:
                    loaded = raw
            except Exception:
                loaded = None
        _tts_usage = loaded or {"date": today, "elevenlabs_chars": 0, "elevenlabs_requests": 0, "vieneu_requests": 0}
    return _tts_usage


def _record_tts_usage(engine: str, chars: int = 0) -> None:
    u = _ensure_tts_usage_loaded()
    if engine == "elevenlabs":
        u["elevenlabs_requests"] = int(u.get("elevenlabs_requests", 0)) + 1
        u["elevenlabs_chars"] = int(u.get("elevenlabs_chars", 0)) + max(0, int(chars))
    else:
        u["vieneu_requests"] = int(u.get("vieneu_requests", 0)) + 1
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        tmp = _tts_usage_path().with_suffix(".json.tmp")
        tmp.write_text(json.dumps(u, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, _tts_usage_path())
    except Exception:
        pass


def _elevenlabs_budget_exceeded() -> bool:
    if not _budget_cfg.get("auto_fallback", False):
        return False
    limit = int(_budget_cfg.get("elevenlabs_daily_limit", 0) or 0)
    if limit <= 0:
        return False
    return int(_ensure_tts_usage_loaded().get("elevenlabs_chars", 0)) >= limit

_ELEVENLABS_NORTHERN_PRESETS: list[dict[str, str]] = [
    {
        "voice_id": "A5w1fw5x0uXded1LDvZp",
        "name": "Nhu — Nữ Bắc (Điềm tĩnh, tự tin)",
        "note": "Review sách, tư vấn sâu, chốt giá rõ ràng",
    },
    {
        "voice_id": "n4euYTvlgaZvihJPnNDf",
        "name": "Thao Linh — Nữ Hà Nội (Trẻ trung, hội thoại)",
        "note": "Tương tác bình luận, trò chuyện gần gũi",
    },
]

_DEFAULT_ELEVENLABS: dict = {
    "api_key": "",
    "voice_id": "A5w1fw5x0uXded1LDvZp",
    "voice_name": "Nhu — Nữ Bắc (Điềm tĩnh, tự tin)",
    "model_id": "eleven_flash_v2_5",
    "stability": 0.50,
    "similarity_boost": 0.78,
    "style": 0.15,
    "speed": 1.0,
    "use_speaker_boost": True,
}
_VALID_TTS_ENGINES = ("vieneu", "edge", "elevenlabs", "minimax", "vbee", "openai_tts")

_EDGE_VI_PRESETS: list[dict[str, str]] = [
    {"voice_id": "vi-VN-HoaiMyNeural", "name": "Hoài My — Nữ Việt (Microsoft Neural · 0 đồng)"},
    {"voice_id": "vi-VN-NamMinhNeural", "name": "Nam Minh — Nam Việt (Microsoft Neural · 0 đồng)"},
]
_MINIMAX_MODELS: tuple[str, ...] = ("speech-02-turbo", "speech-02-hd", "speech-2.5-turbo-preview")
_VBEE_VI_PRESETS: list[dict[str, str]] = [
    {"voice_id": "hn_female_ngochuyen_full_48k-fhg", "name": "Ngọc Huyền — Nữ Hà Nội (Vbee)"},
    {"voice_id": "hn_female_maiphuong_vdts_48k-fhg", "name": "Mai Phương — Nữ Hà Nội (Vbee)"},
    {"voice_id": "sg_female_lantrinh_vdts_48k-fhg", "name": "Lan Trinh — Nữ Sài Gòn (Vbee)"},
]
_OPENAI_TTS_MODELS: tuple[str, ...] = ("gpt-4o-mini-tts", "tts-1", "tts-1-hd")

_DEFAULT_PROVIDERS: dict[str, dict[str, Any]] = {
    "edge": {
        "voice_id": "vi-VN-HoaiMyNeural",
        "voice_name": "Hoài My — Nữ Việt (0 đồng)",
        "speed": 1.0,
    },
    "minimax": {
        "api_key": "",
        "base_url": "https://api.minimax.io",
        "model": "speech-02-turbo",
        "voice_id": "Vietnamese_female_1_v1",
        "voice_name": "MiniMax Việt",
        "speed": 1.0,
        "pitch": 0,
    },
    "vbee": {
        "api_key": "",
        "app_id": "",
        "endpoint": "https://vbee.vn/api/v1/tts",
        "voice_id": "hn_female_ngochuyen_full_48k-fhg",
        "voice_name": "Ngọc Huyền — Nữ Hà Nội (Vbee)",
        "speed": 1.0,
    },
    "openai_tts": {
        "api_key": "",
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o-mini-tts",
        "voice_id": "nova",
        "voice_name": "Nova (OpenAI)",
        "speed": 1.0,
    },
}

_voice_engine: str = "vieneu"
_elevenlabs_cfg: dict = dict(_DEFAULT_ELEVENLABS)
_providers_cfg: dict[str, dict[str, Any]] = {k: dict(v) for k, v in _DEFAULT_PROVIDERS.items()}

app = FastAPI(title="Shopee AI Live - VieNeu-TTS Server")

_tts = None
_src_sr = 48000
_active_voice: str | None = None
_active_voice_source: str = "preset"
_preset_voices: list[tuple] = []


def _to_mono_16k_float(audio: np.ndarray, src_sr: int) -> np.ndarray:
    arr = np.asarray(audio, dtype=np.float32)
    if arr.ndim > 1:
        arr = arr[:, 0]
    if arr.size == 0:
        return arr
    if src_sr != TARGET_SR:
        # 48000 -> 16000 is exact 1/3; general case uses GCD via resample_poly
        from math import gcd

        g = gcd(src_sr, TARGET_SR)
        arr = resample_poly(arr, TARGET_SR // g, src_sr // g).astype(np.float32)
    return np.clip(arr, -1.0, 1.0)


def _float_to_s16le_bytes(audio_16k: np.ndarray) -> bytes:
    pcm = (np.clip(audio_16k, -1.0, 1.0) * 32767.0).astype(np.int16)
    return pcm.tobytes()


def _detect_src_sr(tts_obj) -> int:
    for attr in ("sample_rate", "sr", "output_sample_rate"):
        val = getattr(tts_obj, attr, None)
        if isinstance(val, (int, float)) and val > 0:
            return int(val)
    return 48000


def _mask_secret(key: str) -> str:
    k = (key or "").strip()
    if not k:
        return ""
    if len(k) < 10:
        return "****"
    return f"{k[:4]}...{k[-4:]}"


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(val)))


def _load_voice_config() -> dict:
    if not VOICE_CONFIG_PATH.exists():
        return {}
    try:
        return json.loads(VOICE_CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_full_voice_config(
    engine: str | None = None,
    mode: str | None = None,
    voice: str | None = None,
    custom_file: str | None = None,
    elevenlabs: dict | None = None,
    providers: dict | None = None,
) -> None:
    cfg = _load_voice_config()
    if engine is not None:
        cfg["engine"] = engine
    if mode is not None:
        cfg["mode"] = mode
    if voice is not None:
        cfg["voice"] = voice
    if custom_file is not None:
        cfg["custom_file"] = custom_file
    if elevenlabs is not None:
        cfg["elevenlabs"] = dict(elevenlabs)
    if providers is not None:
        cfg["providers"] = {k: dict(v) for k, v in providers.items()}
    VOICE_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = VOICE_CONFIG_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, VOICE_CONFIG_PATH)


def _save_voice_config(mode: str, voice: str, custom_file: str = "", engine: str = "vieneu") -> None:
    _save_full_voice_config(
        engine=engine,
        mode=mode,
        voice=voice,
        custom_file=custom_file,
        elevenlabs=_elevenlabs_cfg,
        providers=_providers_cfg,
    )


def _providers_public_cfg() -> dict[str, Any]:
    out: dict[str, Any] = {}
    for pname, raw in _providers_cfg.items():
        pub = dict(raw)
        key = str(pub.pop("api_key", "") or "")
        pub["has_key"] = bool(key)
        pub["api_key_masked"] = _mask_secret(key)
        if pname == "edge":
            pub["presets"] = list(_EDGE_VI_PRESETS)
        elif pname == "minimax":
            pub["models"] = list(_MINIMAX_MODELS)
        elif pname == "vbee":
            pub["presets"] = list(_VBEE_VI_PRESETS)
        elif pname == "openai_tts":
            pub["models"] = list(_OPENAI_TTS_MODELS)
        out[pname] = pub
    return out


def _effective_engine() -> str:
    eng = (_voice_engine or "vieneu").strip().lower()
    if eng == "elevenlabs":
        return "elevenlabs" if _elevenlabs_enabled() else "vieneu"
    if eng == "edge":
        return "edge"
    if eng == "minimax":
        c = _providers_cfg.get("minimax") or {}
        return "minimax" if (str(c.get("api_key", "")).strip() and str(c.get("voice_id", "")).strip()) else "vieneu"
    if eng == "vbee":
        c = _providers_cfg.get("vbee") or {}
        return "vbee" if (str(c.get("api_key", "")).strip() and str(c.get("app_id", "")).strip() and str(c.get("voice_id", "")).strip()) else "vieneu"
    if eng == "openai_tts":
        c = _providers_cfg.get("openai_tts") or {}
        return "openai_tts" if (str(c.get("api_key", "")).strip() and str(c.get("voice_id", "")).strip()) else "vieneu"
    return "vieneu"


def _elevenlabs_public_cfg() -> dict:
    key = str(_elevenlabs_cfg.get("api_key", "") or "")
    return {
        "has_key": bool(key),
        "api_key_masked": _mask_secret(key),
        "voice_id": str(_elevenlabs_cfg.get("voice_id", "")),
        "voice_name": str(_elevenlabs_cfg.get("voice_name", "")),
        "model_id": str(_elevenlabs_cfg.get("model_id", "eleven_flash_v2_5")),
        "stability": float(_elevenlabs_cfg.get("stability", 0.50)),
        "similarity_boost": float(_elevenlabs_cfg.get("similarity_boost", 0.78)),
        "style": float(_elevenlabs_cfg.get("style", 0.15)),
        "speed": float(_elevenlabs_cfg.get("speed", 1.0)),
        "use_speaker_boost": bool(_elevenlabs_cfg.get("use_speaker_boost", True)),
        "recommended_presets": list(_ELEVENLABS_NORTHERN_PRESETS),
    }


def _elevenlabs_enabled() -> bool:
    if _elevenlabs_budget_exceeded():
        return False
    return (
        _voice_engine == "elevenlabs"
        and bool(str(_elevenlabs_cfg.get("api_key", "")).strip())
        and bool(str(_elevenlabs_cfg.get("voice_id", "")).strip())
    )


def _current_active_source() -> str:
    eng = _effective_engine()
    if eng == "elevenlabs":
        vname = str(_elevenlabs_cfg.get("voice_name") or _elevenlabs_cfg.get("voice_id") or "custom").strip()
        return f"elevenlabs:{vname}"
    if eng in ("edge", "minimax", "vbee", "openai_tts"):
        c = _providers_cfg.get(eng) or {}
        vname = str(c.get("voice_name") or c.get("voice_id") or eng).strip()
        return f"{eng}:{vname}"
    return _active_voice_source


def _tone_speed(base_speed: float, tone: str | None = None, lo: float = 0.7, hi: float = 1.4) -> float:
    spd = float(base_speed or 1.0)
    if not _audio_fx_cfg.get("dynamic_emotion_enabled", True):
        return _clamp(spd, lo, hi)
    active = (tone or _audio_fx_cfg.get("current_tone") or "shopee_mc").strip().lower()
    if active == "expert":
        spd -= 0.04
    elif active in ("genz", "sing"):
        spd += 0.04
    return _clamp(spd, lo, hi)


def _decode_audio_to_16k_pcm(raw_bytes: bytes, input_fmt: str = "mp3", pcm_sr: int = TARGET_SR) -> bytes:
    """Convert raw audio (pcm/wav/mp3/ogg) into broadcast-processed 16kHz mono int16 PCM."""
    if not raw_bytes:
        raise RuntimeError("Audio rỗng từ nhà cung cấp TTS")
    loudnorm = bool(_audio_fx_cfg.get("loudnorm_enabled", True))
    fmt = (input_fmt or "mp3").lower()
    if fmt == "pcm":
        usable = raw_bytes[:-1] if (len(raw_bytes) % 2 == 1) else raw_bytes
        arr = np.frombuffer(usable, dtype=np.int16).astype(np.float32) / 32768.0
        audio_16k = _to_mono_16k_float(arr, pcm_sr)
        audio_16k = _broadcast_process_audio(audio_16k, enabled=loudnorm)
        return _float_to_s16le_bytes(audio_16k)
    if fmt == "wav":
        try:
            data, sr = sf.read(io.BytesIO(raw_bytes), dtype="float32")
            audio_16k = _to_mono_16k_float(data, int(sr))
            audio_16k = _broadcast_process_audio(audio_16k, enabled=loudnorm)
            return _float_to_s16le_bytes(audio_16k)
        except Exception:
            pass
    proc = subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", "pipe:0", "-f", "s16le", "-acodec", "pcm_s16le", "-ac", "1", "-ar", str(TARGET_SR), "pipe:1"],
        input=raw_bytes,
        capture_output=True,
        timeout=25,
    )
    if proc.returncode != 0 or not proc.stdout:
        raise RuntimeError(f"FFmpeg decode TTS thất bại: {proc.stderr.decode('utf-8', errors='replace')[:180]}")
    return _process_pcm16_chunk(proc.stdout, enabled=loudnorm)


def _minimax_pcm_bytes(text: str, cfg: dict[str, Any], tone: str | None = None) -> bytes:
    api_key = str(cfg.get("api_key", "")).strip()
    if not api_key:
        raise ValueError("Chưa nhập MiniMax API Key")
    base = str(cfg.get("base_url") or "https://api.minimax.io").rstrip("/")
    url = f"{base}/v1/t2a_v2"
    spd = _tone_speed(float(cfg.get("speed", 1.0)), tone=tone, lo=0.5, hi=2.0)
    payload = {
        "model": str(cfg.get("model") or "speech-02-turbo"),
        "text": _strip_emotion_cues(text),
        "stream": False,
        "output_format": "hex",
        "voice_setting": {
            "voice_id": str(cfg.get("voice_id") or "Vietnamese_female_1_v1"),
            "speed": round(spd, 2),
            "vol": 1.0,
            "pitch": int(cfg.get("pitch", 0) or 0),
        },
        "audio_setting": {"sample_rate": TARGET_SR, "format": "pcm", "channel": 1},
    }
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    with httpx.Client(timeout=20.0) as client:
        res = client.post(url, headers=headers, json=payload)
        if res.status_code >= 400:
            raise RuntimeError(f"MiniMax HTTP {res.status_code}: {res.text[:220]}")
        data = res.json()
    base_resp = data.get("base_resp") or {}
    if base_resp.get("status_code") not in (None, 0):
        raise RuntimeError(f"MiniMax error {base_resp.get('status_code')}: {base_resp.get('status_msg', '')}")
    hex_audio = str((data.get("data") or {}).get("audio") or "").strip()
    if not hex_audio:
        raise RuntimeError("MiniMax không trả về dữ liệu audio")
    raw = bytes.fromhex(hex_audio)
    fmt = str((data.get("extra_info") or {}).get("audio_format") or "pcm").lower()
    sr = int((data.get("extra_info") or {}).get("audio_sample_rate") or TARGET_SR)
    return _decode_audio_to_16k_pcm(raw, input_fmt=fmt, pcm_sr=sr)


def _vbee_pcm_bytes(text: str, cfg: dict[str, Any], tone: str | None = None) -> bytes:
    api_key = str(cfg.get("api_key", "")).strip()
    app_id = str(cfg.get("app_id", "")).strip()
    if not api_key or not app_id:
        raise ValueError("Cần nhập đủ Vbee Bearer Token và App-Id")
    endpoint = str(cfg.get("endpoint") or "https://vbee.vn/api/v1/tts").rstrip("/")
    spd = round(_tone_speed(float(cfg.get("speed", 1.0)), tone=tone, lo=0.5, hi=1.8), 2)
    voice_code = str(cfg.get("voice_id") or "hn_female_ngochuyen_full_48k-fhg").strip()
    clean_text = _strip_emotion_cues(text)
    headers = {"Authorization": f"Bearer {api_key}", "app-id": app_id, "App-Id": app_id, "Content-Type": "application/json"}
    payload = {
        "app_id": app_id,
        "input_text": clean_text,
        "text": clean_text,
        "voice_code": voice_code,
        "voiceCode": voice_code,
        "speed_rate": str(spd),
        "speed": spd,
        "audio_type": "mp3",
        "outputFormat": "mp3",
        "response_type": "indirect",
    }
    with httpx.Client(timeout=20.0, follow_redirects=True) as client:
        res = client.post(endpoint, headers=headers, json=payload)
        if res.status_code >= 400:
            raise RuntimeError(f"Vbee HTTP {res.status_code}: {res.text[:220]}")
        ctype = (res.headers.get("content-type") or "").lower()
        if "audio/" in ctype or "octet-stream" in ctype:
            return _decode_audio_to_16k_pcm(res.content, input_fmt="wav" if "wav" in ctype else "mp3")
        data = res.json()
        result = data.get("result") if isinstance(data.get("result"), dict) else data
        audio_url = str(result.get("audio_link") or result.get("audio_url") or result.get("url") or "").strip()
        req_id = str(result.get("request_id") or result.get("id") or "").strip()
        if not audio_url and req_id:
            deadline = time.time() + 8.0
            while time.time() < deadline:
                time.sleep(0.5)
                pr = client.get(f"{endpoint}/{req_id}", headers=headers)
                if pr.status_code == 200:
                    pj = pr.json()
                    p_res = pj.get("result") if isinstance(pj.get("result"), dict) else pj
                    audio_url = str(p_res.get("audio_link") or p_res.get("audio_url") or "").strip()
                    if audio_url:
                        break
                    if str(p_res.get("status", "")).upper() in ("FAILURE", "FAILED", "ERROR"):
                        raise RuntimeError(f"Vbee synthesis failed: {p_res}")
        if not audio_url:
            raise RuntimeError("Vbee chưa trả về audio_link (hãy kiểm tra gói Sync/Indirect trên tài khoản Vbee)")
        aud = client.get(audio_url)
        aud.raise_for_status()
        return _decode_audio_to_16k_pcm(aud.content, input_fmt="wav" if audio_url.lower().endswith(".wav") else "mp3")


def _openai_tts_pcm_bytes(text: str, cfg: dict[str, Any], tone: str | None = None) -> bytes:
    api_key = str(cfg.get("api_key", "")).strip()
    if not api_key:
        raise ValueError("Chưa nhập OpenAI-Compatible TTS API Key")
    base = str(cfg.get("base_url") or "https://api.openai.com/v1").rstrip("/")
    url = base if base.endswith("/audio/speech") else f"{base}/audio/speech"
    spd = round(_tone_speed(float(cfg.get("speed", 1.0)), tone=tone, lo=0.5, hi=2.0), 2)
    payload = {
        "model": str(cfg.get("model") or "gpt-4o-mini-tts"),
        "input": _strip_emotion_cues(text),
        "voice": str(cfg.get("voice_id") or "nova"),
        "speed": spd,
        "response_format": "wav",
    }
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    with httpx.Client(timeout=25.0) as client:
        res = client.post(url, headers=headers, json=payload)
        if res.status_code >= 400:
            raise RuntimeError(f"OpenAI TTS HTTP {res.status_code}: {res.text[:220]}")
        ctype = (res.headers.get("content-type") or "").lower()
        return _decode_audio_to_16k_pcm(res.content, input_fmt="wav" if "wav" in ctype or res.content[:4] == b"RIFF" else "mp3")


def _edge_tts_pcm_bytes(text: str, cfg: dict[str, Any], tone: str | None = None) -> bytes:
    try:
        import edge_tts  # type: ignore
    except ImportError as exc:
        raise RuntimeError("Chưa cài thư viện edge-tts trong tts-server/.venv") from exc
    voice = str(cfg.get("voice_id") or "vi-VN-HoaiMyNeural").strip()
    spd = _tone_speed(float(cfg.get("speed", 1.0)), tone=tone, lo=0.7, hi=1.4)
    pct = int(round((spd - 1.0) * 100))
    rate = f"{pct:+d}%"
    clean_text = _strip_emotion_cues(text)

    async def _collect() -> bytes:
        comm = edge_tts.Communicate(clean_text, voice=voice, rate=rate)
        buf = bytearray()
        async for chunk in comm.stream():
            if chunk.get("type") == "audio" and chunk.get("data"):
                buf.extend(chunk["data"])
        return bytes(buf)

    mp3_bytes = asyncio.run(_collect())
    return _decode_audio_to_16k_pcm(mp3_bytes, input_fmt="mp3")


def _provider_pcm_bytes(engine: str, text: str, cfg: dict[str, Any], tone: str | None = None) -> tuple[bytes, float]:
    t0 = time.perf_counter()
    if engine == "minimax":
        pcm = _minimax_pcm_bytes(text, cfg, tone=tone)
    elif engine == "vbee":
        pcm = _vbee_pcm_bytes(text, cfg, tone=tone)
    elif engine == "openai_tts":
        pcm = _openai_tts_pcm_bytes(text, cfg, tone=tone)
    elif engine == "edge":
        pcm = _edge_tts_pcm_bytes(text, cfg, tone=tone)
    else:
        raise ValueError(f"Unsupported external TTS provider: {engine}")
    return pcm, time.perf_counter() - t0


def _pcm_bytes_chunk_iter(pcm_bytes: bytes, chunk_size: int = 4096) -> Iterator[bytes]:
    for i in range(0, len(pcm_bytes), chunk_size):
        yield pcm_bytes[i : i + chunk_size]


def _pcm_to_wav_bytes(pcm_bytes: bytes, sr: int = TARGET_SR) -> bytes:
    # Ensure 2-byte alignment for int16 PCM
    if len(pcm_bytes) % 2 == 1:
        pcm_bytes = pcm_bytes[:-1]
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


def _build_elevenlabs_payload(text: str, cfg: dict, tone: str | None = None) -> dict:
    eff = _apply_elevenlabs_emotion(cfg, tone=tone)
    return {
        "text": _strip_emotion_cues(text),
        "model_id": str(eff.get("model_id") or "eleven_flash_v2_5"),
        "voice_settings": {
            "stability": _clamp(eff.get("stability", 0.50), 0.0, 1.0),
            "similarity_boost": _clamp(eff.get("similarity_boost", 0.78), 0.0, 1.0),
            "style": _clamp(eff.get("style", 0.15), 0.0, 1.0),
            "use_speaker_boost": bool(eff.get("use_speaker_boost", True)),
            "speed": _clamp(eff.get("speed", 1.0), 0.7, 1.2),
        },
    }


def _elevenlabs_pcm_stream(text: str, cfg: dict, tone: str | None = None) -> Iterator[bytes]:
    t0 = time.perf_counter()
    vid = str(cfg.get("voice_id", "")).strip()
    api_key = str(cfg.get("api_key", "")).strip()
    url = f"https://api.elevenlabs.io/v1/text-to-speech/{vid}/stream?output_format=pcm_16000"
    headers = {"xi-api-key": api_key, "Content-Type": "application/json"}
    payload = _build_elevenlabs_payload(text, cfg, tone=tone)
    loudnorm = bool(_audio_fx_cfg.get("loudnorm_enabled", True))
    yielded_any = False
    carry = b""
    try:
        with httpx.Client(timeout=httpx.Timeout(20.0, connect=6.0)) as client:
            with client.stream("POST", url, headers=headers, json=payload) as res:
                if res.status_code >= 400:
                    err_txt = res.read().decode("utf-8", errors="replace")[:260]
                    raise RuntimeError(f"HTTP {res.status_code}: {err_txt}")
                for chunk in res.iter_bytes(chunk_size=4096):
                    if not chunk:
                        continue
                    data = carry + chunk
                    if len(data) % 2 == 1:
                        carry = data[-1:]
                        data = data[:-1]
                    else:
                        carry = b""
                    if data:
                        if not yielded_any:
                            print(f"[TTS][ElevenLabs] stream first chunk: {time.perf_counter() - t0:.3f}s | tone={tone or _audio_fx_cfg.get('current_tone')} | text={text[:40]!r}")
                            yielded_any = True
                            _record_tts_usage("elevenlabs", chars=len(payload["text"]))
                        yield _process_pcm16_chunk(data, enabled=loudnorm)
    except Exception as exc:
        print(f"[TTS][ElevenLabs] stream failed ({exc}) -> fallback VieNeu-TTS!", file=sys.stderr, flush=True)
        if not yielded_any and _tts is not None:
            _record_tts_usage("vieneu", chars=len(text))
            for local_chunk in _synthesize_pcm_stream(text, _active_voice, tone=tone):
                yield local_chunk


def _elevenlabs_wav_bytes(text: str, cfg: dict, tone: str | None = None) -> tuple[bytes, float]:
    t0 = time.perf_counter()
    vid = str(cfg.get("voice_id", "")).strip()
    api_key = str(cfg.get("api_key", "")).strip()
    url = f"https://api.elevenlabs.io/v1/text-to-speech/{vid}?output_format=pcm_16000"
    headers = {"xi-api-key": api_key, "Content-Type": "application/json"}
    payload = _build_elevenlabs_payload(text, cfg, tone=tone)
    with httpx.Client(timeout=httpx.Timeout(25.0, connect=6.0)) as client:
        res = client.post(url, headers=headers, json=payload)
        if res.status_code >= 400:
            raise RuntimeError(f"ElevenLabs HTTP {res.status_code}: {res.text[:260]}")
        _record_tts_usage("elevenlabs", chars=len(payload["text"]))
        raw_pcm = res.content
        if len(raw_pcm) % 2 == 1:
            raw_pcm = raw_pcm[:-1]
        if _audio_fx_cfg.get("loudnorm_enabled", True) and raw_pcm:
            arr = np.frombuffer(raw_pcm, dtype=np.int16).astype(np.float32) / 32768.0
            proc = _broadcast_process_audio(arr, enabled=True)
            raw_pcm = (np.clip(proc, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes()
        wav = _pcm_to_wav_bytes(raw_pcm, TARGET_SR)
        return wav, time.perf_counter() - t0


def _list_custom_wavs() -> list[str]:
    if not VOICE_DIR.exists():
        return []
    return sorted(p.name for p in VOICE_DIR.glob("*.wav") if p.is_file())


def _safe_voice_path(filename: str) -> Path:
    safe_name = Path(filename or "").name.strip()
    if not safe_name:
        raise ValueError("Thiếu tên file giọng mẫu")
    VOICE_DIR.mkdir(parents=True, exist_ok=True)
    path = (VOICE_DIR / safe_name).resolve()
    if path.parent != VOICE_DIR.resolve() or not path.is_file():
        raise FileNotFoundError(f"Không tìm thấy file giọng mẫu: {safe_name}")
    return path


def _activate_custom_wav(tts_obj, filename: str, voice_slot: str = CUSTOM_VOICE_NAME) -> tuple[str, str]:
    wav_path = _safe_voice_path(filename)
    tts_obj.add_voice(voice_slot, str(wav_path))
    return voice_slot, f"custom:{wav_path.name}"


def _resolve_preset_id(tts_obj, requested: str) -> str | None:
    req = (requested or "").strip()
    if not req:
        return None
    for item in _preset_voices:
        vid = str(item[1] if len(item) > 1 and isinstance(item[1], str) else item[0])
        if vid == req or str(item[0]) == req:
            return vid
    try:
        resolved = tts_obj.resolve_voice_name(req)
        if resolved:
            return str(resolved)
    except Exception:
        pass
    return None


def _pick_default_voice(tts_obj) -> tuple[str | None, str]:
    global _preset_voices
    try:
        _preset_voices = tts_obj.list_preset_voices()
    except Exception:
        _preset_voices = []

    # 1. Respect persisted voice choice from Web Dashboard
    cfg = _load_voice_config()
    if cfg.get("mode") == "custom" and cfg.get("custom_file"):
        try:
            return _activate_custom_wav(tts_obj, str(cfg["custom_file"]))
        except Exception as exc:
            print(f"[TTS] Saved custom voice unavailable: {exc}")
    elif cfg.get("mode") == "preset" and cfg.get("voice"):
        vid = _resolve_preset_id(tts_obj, str(cfg["voice"]))
        if vid:
            return vid, f"preset:{vid}"

    # 2. Custom drop-in voice sample takes priority if no preset saved
    wavs = _list_custom_wavs()
    if wavs:
        try:
            return _activate_custom_wav(tts_obj, wavs[0])
        except Exception as exc:
            print(f"[TTS] Failed to register custom voice {wavs[0]}: {exc}")

    # 3. Fallback to preset voice list
    if _preset_voices:
        preferred = os.environ.get("VIENEU_DEFAULT_VOICE", "Trúc Ly")
        vid = _resolve_preset_id(tts_obj, preferred)
        if vid:
            return vid, f"preset:{vid}"
        first = _preset_voices[0]
        name = str(first[1] if len(first) > 1 and isinstance(first[1], str) else first[0])
        return name, f"preset:{name}"

    return None, "default"


@app.on_event("startup")
def startup_load_model() -> None:
    global _tts, _src_sr, _active_voice, _active_voice_source, _voice_engine, _elevenlabs_cfg, _budget_cfg, _providers_cfg
    t0 = time.perf_counter()
    cfg = _load_voice_config()
    saved_eng = str(cfg.get("engine", "vieneu")).strip().lower()
    _voice_engine = saved_eng if saved_eng in _VALID_TTS_ENGINES else "vieneu"
    merged_el = dict(_DEFAULT_ELEVENLABS)
    if isinstance(cfg.get("elevenlabs"), dict):
        merged_el.update(cfg["elevenlabs"])
    _elevenlabs_cfg = merged_el
    merged_provs = {k: dict(v) for k, v in _DEFAULT_PROVIDERS.items()}
    if isinstance(cfg.get("providers"), dict):
        for pk, pv in cfg["providers"].items():
            if pk in merged_provs and isinstance(pv, dict):
                merged_provs[pk].update(pv)
    _providers_cfg = merged_provs
    if isinstance(cfg.get("budget"), dict):
        _budget_cfg = {
            "auto_fallback": bool(cfg["budget"].get("auto_fallback", False)),
            "elevenlabs_daily_limit": max(0, int(cfg["budget"].get("elevenlabs_daily_limit", 0) or 0)),
        }
    if isinstance(cfg.get("audio_fx"), dict):
        fx = cfg["audio_fx"]
        _audio_fx_cfg.update({
            "loudnorm_enabled": bool(fx.get("loudnorm_enabled", True)),
            "dynamic_emotion_enabled": bool(fx.get("dynamic_emotion_enabled", True)),
            "vieneu_emotion_cues": bool(fx.get("vieneu_emotion_cues", True)),
        })
    _ensure_tts_usage_loaded()

    backend = os.environ.get("VIENEU_BACKEND", "auto")
    device = os.environ.get("VIENEU_DEVICE", "cpu")
    print(f"[TTS] Loading VieNeu-TTS v3 Turbo (device={device}, backend={backend})...")
    _tts = Vieneu(mode="v3turbo", device=device, backend=backend)
    _src_sr = _detect_src_sr(_tts)
    _active_voice, _active_voice_source = _pick_default_voice(_tts)
    print(
        f"[TTS] Ready in {time.perf_counter() - t0:.2f}s | "
        f"src_sr={_src_sr} -> out_sr={TARGET_SR} | engine={_voice_engine} | voice={_current_active_source()}"
    )


def _resolve_voice(requested: str | None) -> str | None:
    if not requested or requested in ("default", "shop_host", "shop_voice"):
        return _active_voice
    # If caller passed a known preset name, use it; otherwise keep active voice
    if _tts is not None:
        try:
            resolved = _tts.resolve_voice_name(requested)
            if resolved:
                return resolved
        except Exception:
            pass
    return _active_voice


def _synthesize_wav_bytes(text: str, voice: str | None, tone: str | None = None) -> tuple[bytes, float]:
    t0 = time.perf_counter()
    prep_text = _prepare_text_for_vieneu(text, tone=tone)
    kwargs: dict = {"text": prep_text}
    if voice:
        kwargs["voice"] = voice
    kwargs.update(_get_vieneu_prosody(tone=tone))
    try:
        raw = _tts.infer(**kwargs)
    except TypeError:
        raw = _tts.infer(text=prep_text, voice=voice) if voice else _tts.infer(text=prep_text)
    audio_16k = _to_mono_16k_float(raw, _src_sr)
    audio_16k = _broadcast_process_audio(audio_16k, enabled=bool(_audio_fx_cfg.get("loudnorm_enabled", True)))
    buf = io.BytesIO()
    sf.write(buf, audio_16k, TARGET_SR, format="WAV", subtype="PCM_16")
    return buf.getvalue(), time.perf_counter() - t0


def _synthesize_pcm_stream(text: str, voice: str | None, tone: str | None = None) -> Iterator[bytes]:
    t0 = time.perf_counter()
    prep_text = _prepare_text_for_vieneu(text, tone=tone)
    kwargs: dict = {"text": prep_text}
    if voice:
        kwargs["voice"] = voice
    prosody = _get_vieneu_prosody(tone=tone)
    prosody.pop("silence_p", None)  # infer_stream does not accept silence_p
    kwargs.update(prosody)
    loudnorm = bool(_audio_fx_cfg.get("loudnorm_enabled", True))
    first = True
    try:
        stream_gen = _tts.infer_stream(**kwargs)
    except TypeError:
        stream_gen = _tts.infer_stream(text=prep_text, voice=voice) if voice else _tts.infer_stream(text=prep_text)
    for chunk in stream_gen:
        if chunk is None or len(chunk) == 0:
            continue
        audio_16k = _to_mono_16k_float(chunk, _src_sr)
        if audio_16k.size == 0:
            continue
        audio_16k = _broadcast_process_audio(audio_16k, enabled=loudnorm)
        if first:
            print(f"[TTS] stream first chunk: {time.perf_counter() - t0:.3f}s | tone={tone or _audio_fx_cfg.get('current_tone')} | text={prep_text[:40]!r}")
            first = False
        yield _float_to_s16le_bytes(audio_16k)


class SpeechRequest(BaseModel):
    input: str
    voice: str | None = None
    response_format: str = "wav"
    speed: float = 1.0
    language: str | None = None
    stream: bool = False
    model: str | None = None


class SimpleTTSRequest(BaseModel):
    text: str
    voice: str | None = None


class VoiceSelectRequest(BaseModel):
    voice: str
    mode: str = "preset"  # "preset" | "custom"


class VoiceRegisterRequest(BaseModel):
    filename: str
    activate: bool = True


class VoicePreviewRequest(BaseModel):
    voice: str = ""
    mode: str = "preset"  # "preset" | "custom" | "elevenlabs" | "minimax" | "vbee" | "openai_tts" | "edge"
    text: str = ""
    api_key: str = ""
    app_id: str = ""
    base_url: str = ""
    endpoint: str = ""
    model_id: str = ""
    model: str = ""
    stability: float | None = None
    similarity_boost: float | None = None
    style: float | None = None
    speed: float | None = None
    pitch: int | None = None
    tone: str = ""


class ProviderConfigRequest(BaseModel):
    provider: str  # "vieneu" | "edge" | "elevenlabs" | "minimax" | "vbee" | "openai_tts"
    activate: bool = True
    api_key: str = ""
    clear_api_key: bool = False
    app_id: str = ""
    base_url: str = ""
    endpoint: str = ""
    model: str = ""
    voice_id: str = ""
    voice_name: str = ""
    speed: float = 1.0
    pitch: int = 0


class ElevenLabsConfigRequest(BaseModel):
    engine: str = "elevenlabs"
    api_key: str = ""
    clear_api_key: bool = False
    voice_id: str = ""
    voice_name: str = ""
    model_id: str = "eleven_flash_v2_5"
    stability: float = 0.50
    similarity_boost: float = 0.78
    style: float = 0.15
    speed: float = 1.0
    use_speaker_boost: bool = True


class ElevenLabsListRequest(BaseModel):
    api_key: str = ""


@app.get("/health")
def health() -> dict:
    return {
        "status": "ok" if _tts is not None else "loading",
        "engine": _effective_engine(),
        "voice": _active_voice,
        "voice_source": _current_active_source(),
        "src_sample_rate": _src_sr,
        "sample_rate": TARGET_SR,
        "preset_count": len(_preset_voices),
    }


@app.get("/voices")
def voices() -> dict:
    return {
        "engine": _effective_engine(),
        "available_engines": list(_VALID_TTS_ENGINES),
        "active_voice": _active_voice,
        "active_source": _current_active_source(),
        "presets": [list(v) for v in _preset_voices],
        "custom_files": _list_custom_wavs(),
        "elevenlabs": _elevenlabs_public_cfg(),
        "providers": _providers_public_cfg(),
    }


@app.get("/voice/providers")
def get_voice_providers() -> dict:
    return {
        "engine": _effective_engine(),
        "available_engines": list(_VALID_TTS_ENGINES),
        "active_source": _current_active_source(),
        "elevenlabs": _elevenlabs_public_cfg(),
        "providers": _providers_public_cfg(),
    }


@app.post("/voice/provider")
def save_voice_provider(req: ProviderConfigRequest) -> dict:
    global _voice_engine
    prov = (req.provider or "").strip().lower()
    if prov not in _VALID_TTS_ENGINES:
        raise HTTPException(status_code=400, detail=f"Hãng giọng không hợp lệ: {prov}")
    if prov in _providers_cfg:
        cur = dict(_providers_cfg[prov])
        if prov != "edge":
            if req.clear_api_key:
                cur["api_key"] = ""
            elif req.api_key.strip():
                cur["api_key"] = req.api_key.strip()
        if req.app_id.strip() or prov == "vbee" and req.clear_api_key:
            cur["app_id"] = "" if req.clear_api_key else req.app_id.strip()
        if req.base_url.strip():
            cur["base_url"] = req.base_url.strip()
        if req.endpoint.strip():
            cur["endpoint"] = req.endpoint.strip()
        if req.model.strip():
            cur["model"] = req.model.strip()
        if req.voice_id.strip():
            cur["voice_id"] = req.voice_id.strip()
        if req.voice_name.strip():
            cur["voice_name"] = req.voice_name.strip()
        elif req.voice_id.strip():
            cur["voice_name"] = req.voice_id.strip()
        cur["speed"] = _clamp(req.speed, 0.5, 2.0)
        if prov == "minimax":
            cur["pitch"] = int(max(-12, min(12, int(req.pitch or 0))))
        _providers_cfg[prov] = cur
    if req.activate:
        _voice_engine = prov
    _save_full_voice_config(engine=_voice_engine, elevenlabs=_elevenlabs_cfg, providers=_providers_cfg)
    return {
        "ok": True,
        "engine": _effective_engine(),
        "active_source": _current_active_source(),
        "providers": _providers_public_cfg(),
    }


@app.post("/voice")
def select_voice(req: VoiceSelectRequest) -> dict:
    global _active_voice, _active_voice_source, _voice_engine
    if _tts is None:
        raise HTTPException(status_code=503, detail="TTS model not loaded yet")
    mode = (req.mode or "preset").strip().lower()
    _voice_engine = "vieneu"
    if mode == "custom":
        try:
            _active_voice, _active_voice_source = _activate_custom_wav(_tts, req.voice)
        except (ValueError, FileNotFoundError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        custom_name = Path(req.voice).name
        _save_voice_config("custom", CUSTOM_VOICE_NAME, custom_name, engine="vieneu")
    else:
        vid = _resolve_preset_id(_tts, req.voice)
        if not vid:
            raise HTTPException(status_code=404, detail=f"Không tìm thấy giọng preset: {req.voice}")
        _active_voice = vid
        _active_voice_source = f"preset:{vid}"
        _save_voice_config("preset", vid, "", engine="vieneu")
    print(f"[TTS] Switched voice live -> {_active_voice_source}")
    return {"ok": True, "engine": "vieneu", "active_voice": _active_voice, "active_source": _active_voice_source}


@app.post("/voice/elevenlabs")
def save_elevenlabs_config(req: ElevenLabsConfigRequest) -> dict:
    global _voice_engine, _elevenlabs_cfg
    eng = (req.engine or "elevenlabs").strip().lower()
    if eng not in ("vieneu", "elevenlabs"):
        raise HTTPException(status_code=400, detail="engine chỉ nhận 'vieneu' hoặc 'elevenlabs'")

    new_key = "" if req.clear_api_key else (req.api_key.strip() or str(_elevenlabs_cfg.get("api_key", "")))
    new_vid = req.voice_id.strip() or str(_elevenlabs_cfg.get("voice_id", ""))
    new_vname = req.voice_name.strip() or new_vid
    _elevenlabs_cfg = {
        "api_key": new_key,
        "voice_id": new_vid,
        "voice_name": new_vname,
        "model_id": (req.model_id or "eleven_flash_v2_5").strip(),
        "stability": _clamp(req.stability, 0.0, 1.0),
        "similarity_boost": _clamp(req.similarity_boost, 0.0, 1.0),
        "style": _clamp(req.style, 0.0, 1.0),
        "speed": _clamp(req.speed, 0.7, 1.2),
        "use_speaker_boost": bool(req.use_speaker_boost),
    }
    _voice_engine = eng
    _save_full_voice_config(engine=_voice_engine, elevenlabs=_elevenlabs_cfg)
    print(f"[TTS] Saved ElevenLabs config | engine={_voice_engine} | voice_id={new_vid} | has_key={bool(new_key)}")
    return {
        "ok": True,
        "engine": "elevenlabs" if _elevenlabs_enabled() else "vieneu",
        "active_source": _current_active_source(),
        "elevenlabs": _elevenlabs_public_cfg(),
    }


@app.post("/voice/elevenlabs/list")
def list_elevenlabs_voices(req: ElevenLabsListRequest) -> dict:
    api_key = req.api_key.strip() or str(_elevenlabs_cfg.get("api_key", "")).strip()
    if not api_key:
        raise HTTPException(status_code=400, detail="Chưa có ElevenLabs API Key")
    try:
        with httpx.Client(timeout=12.0) as client:
            res = client.get("https://api.elevenlabs.io/v1/voices", headers={"xi-api-key": api_key})
            if res.status_code >= 400:
                raise HTTPException(status_code=res.status_code, detail=res.text[:260])
            raw_voices = res.json().get("voices", []) or []
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Lỗi gọi ElevenLabs API: {exc}") from exc

    parsed: list[dict] = []
    for v in raw_voices:
        labels = v.get("labels") or {}
        accent = str(labels.get("accent", "") or "")
        lang = str(labels.get("language", "") or "")
        gender = str(labels.get("gender", "") or "")
        desc = str(v.get("name", "") or "")
        hay = f"{desc} {accent} {lang}".lower()
        priority = 2 if ("viet" in hay or "vi" == lang.lower() or "hanoi" in hay or "bac" in hay) else (1 if gender == "female" else 0)
        parsed.append(
            {
                "voice_id": str(v.get("voice_id", "")),
                "name": desc,
                "category": str(v.get("category", "")),
                "gender": gender,
                "accent": accent,
                "language": lang,
                "preview_url": str(v.get("preview_url", "") or ""),
                "_priority": priority,
            }
        )
    parsed.sort(key=lambda x: (-x["_priority"], x["name"].lower()))
    for item in parsed:
        item.pop("_priority", None)
    return {"ok": True, "voices": parsed[:100]}


@app.post("/voice/register")
def register_custom_voice(req: VoiceRegisterRequest) -> dict:
    global _active_voice, _active_voice_source, _voice_engine
    if _tts is None:
        raise HTTPException(status_code=503, detail="TTS model not loaded yet")
    try:
        if req.activate:
            _voice_engine = "vieneu"
            _active_voice, _active_voice_source = _activate_custom_wav(_tts, req.filename, CUSTOM_VOICE_NAME)
            _save_voice_config("custom", CUSTOM_VOICE_NAME, Path(req.filename).name, engine="vieneu")
        else:
            _activate_custom_wav(_tts, req.filename, PREVIEW_CUSTOM_VOICE_NAME)
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "ok": True,
        "engine": "elevenlabs" if _elevenlabs_enabled() else "vieneu",
        "active_voice": _active_voice,
        "active_source": _current_active_source(),
        "custom_files": _list_custom_wavs(),
    }


@app.post("/voice/preview")
def preview_voice(req: VoicePreviewRequest):
    mode = (req.mode or "preset").strip().lower()
    sample_text = (req.text or "").strip() or DEFAULT_PREVIEW_TEXT

    if mode == "elevenlabs":
        cfg = dict(_elevenlabs_cfg)
        if req.api_key.strip():
            cfg["api_key"] = req.api_key.strip()
        if req.voice.strip():
            cfg["voice_id"] = req.voice.strip()
        if req.model_id.strip():
            cfg["model_id"] = req.model_id.strip()
        if req.stability is not None:
            cfg["stability"] = req.stability
        if req.similarity_boost is not None:
            cfg["similarity_boost"] = req.similarity_boost
        if req.style is not None:
            cfg["style"] = req.style
        if req.speed is not None:
            cfg["speed"] = req.speed
        if not cfg.get("api_key"):
            raise HTTPException(status_code=400, detail="Chưa nhập ElevenLabs API Key để nghe thử")
        if not cfg.get("voice_id"):
            raise HTTPException(status_code=400, detail="Chưa chọn Voice ID ElevenLabs")
        try:
            wav_bytes, elapsed = _elevenlabs_wav_bytes(sample_text, cfg, tone=req.tone or None)
            print(f"[TTS][ElevenLabs] preview synth ({cfg['voice_id']}): {elapsed:.3f}s | bytes={len(wav_bytes)}")
            return Response(content=wav_bytes, media_type="audio/wav")
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    if mode in ("minimax", "vbee", "openai_tts", "edge"):
        cfg = dict(_providers_cfg.get(mode) or {})
        if req.api_key.strip():
            cfg["api_key"] = req.api_key.strip()
        if req.app_id.strip():
            cfg["app_id"] = req.app_id.strip()
        if req.base_url.strip():
            cfg["base_url"] = req.base_url.strip()
        if req.endpoint.strip():
            cfg["endpoint"] = req.endpoint.strip()
        if (req.model or req.model_id).strip():
            cfg["model"] = (req.model or req.model_id).strip()
        if req.voice.strip():
            cfg["voice_id"] = req.voice.strip()
        if req.speed is not None:
            cfg["speed"] = req.speed
        if req.pitch is not None:
            cfg["pitch"] = req.pitch
        try:
            pcm_bytes, elapsed = _provider_pcm_bytes(mode, sample_text, cfg, tone=req.tone or None)
            wav_bytes = _pcm_to_wav_bytes(pcm_bytes, TARGET_SR)
            print(f"[TTS][{mode}] preview synth: {elapsed:.3f}s | bytes={len(wav_bytes)}")
            return Response(content=wav_bytes, media_type="audio/wav")
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    if _tts is None:
        raise HTTPException(status_code=503, detail="TTS model not loaded yet")
    if mode == "custom":
        try:
            target_voice, _ = _activate_custom_wav(_tts, req.voice, PREVIEW_CUSTOM_VOICE_NAME)
        except (ValueError, FileNotFoundError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
    else:
        target_voice = _resolve_preset_id(_tts, req.voice)
        if not target_voice:
            raise HTTPException(status_code=404, detail=f"Không tìm thấy giọng preset: {req.voice}")
    wav_bytes, elapsed = _synthesize_wav_bytes(sample_text, target_voice, tone=req.tone or None)
    print(f"[TTS] preview synth ({mode}:{req.voice}): {elapsed:.3f}s | bytes={len(wav_bytes)}")
    return Response(content=wav_bytes, media_type="audio/wav")


class BudgetConfigRequest(BaseModel):
    auto_fallback: bool = False
    elevenlabs_daily_limit: int = 0


class AudioFxConfigRequest(BaseModel):
    loudnorm_enabled: bool = True
    dynamic_emotion_enabled: bool = True
    vieneu_emotion_cues: bool = True


class MoodRequest(BaseModel):
    tone: str = "shopee_mc"


@app.get("/audio-fx")
def get_audio_fx() -> dict:
    return {**dict(_audio_fx_cfg), "available_tones": list(_VALID_TONES)}


@app.post("/audio-fx")
def save_audio_fx(req: AudioFxConfigRequest) -> dict:
    _audio_fx_cfg.update({
        "loudnorm_enabled": bool(req.loudnorm_enabled),
        "dynamic_emotion_enabled": bool(req.dynamic_emotion_enabled),
        "vieneu_emotion_cues": bool(req.vieneu_emotion_cues),
    })
    cfg = _load_voice_config()
    cfg["audio_fx"] = {
        "loudnorm_enabled": _audio_fx_cfg["loudnorm_enabled"],
        "dynamic_emotion_enabled": _audio_fx_cfg["dynamic_emotion_enabled"],
        "vieneu_emotion_cues": _audio_fx_cfg["vieneu_emotion_cues"],
    }
    VOICE_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = VOICE_CONFIG_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, VOICE_CONFIG_PATH)
    return {"ok": True, **dict(_audio_fx_cfg)}


@app.post("/mood")
def set_mood(req: MoodRequest) -> dict:
    t = (req.tone or "shopee_mc").strip().lower()
    if t not in _VALID_TONES:
        t = "shopee_mc"
    _audio_fx_cfg["current_tone"] = t
    return {"ok": True, "current_tone": t}


@app.get("/usage")
def get_tts_usage() -> dict:
    u = dict(_ensure_tts_usage_loaded())
    return {
        **u,
        "budget": dict(_budget_cfg),
        "budget_exceeded": _elevenlabs_budget_exceeded(),
        "engine": "elevenlabs" if _elevenlabs_enabled() else "vieneu",
    }


@app.post("/budget")
def save_tts_budget(req: BudgetConfigRequest) -> dict:
    global _budget_cfg
    _budget_cfg = {
        "auto_fallback": bool(req.auto_fallback),
        "elevenlabs_daily_limit": max(0, int(req.elevenlabs_daily_limit or 0)),
    }
    cfg = _load_voice_config()
    cfg["budget"] = dict(_budget_cfg)
    VOICE_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = VOICE_CONFIG_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, VOICE_CONFIG_PATH)
    return {"ok": True, "budget": dict(_budget_cfg), "budget_exceeded": _elevenlabs_budget_exceeded()}


@app.post("/v1/audio/speech")
def openai_speech(req: SpeechRequest):
    eff = _effective_engine()
    if _tts is None and eff == "vieneu":
        raise HTTPException(status_code=503, detail="TTS model not loaded yet")
    text = req.input.strip()
    if not text:
        raise HTTPException(status_code=400, detail="input text is empty")
    fmt = (req.response_format or "wav").lower()

    if eff == "elevenlabs":
        if fmt == "pcm":
            return StreamingResponse(
                _elevenlabs_pcm_stream(text, _elevenlabs_cfg),
                media_type="application/octet-stream",
                headers={"X-Audio-Sample-Rate": str(TARGET_SR), "X-Audio-Channels": "1", "X-TTS-Engine": "elevenlabs"},
            )
        try:
            wav_bytes, elapsed = _elevenlabs_wav_bytes(text, _elevenlabs_cfg)
            print(f"[TTS][ElevenLabs] wav synth: {elapsed:.3f}s | bytes={len(wav_bytes)} | text={text[:40]!r}")
            return Response(content=wav_bytes, media_type="audio/wav")
        except Exception as exc:
            print(f"[TTS][ElevenLabs] wav failed ({exc}) -> fallback VieNeu-TTS!", file=sys.stderr, flush=True)
    elif eff in ("minimax", "vbee", "openai_tts", "edge"):
        try:
            pcm_bytes, elapsed = _provider_pcm_bytes(eff, text, _providers_cfg.get(eff) or {})
            print(f"[TTS][{eff}] synth: {elapsed:.3f}s | pcm={len(pcm_bytes)}B | text={text[:40]!r}")
            if fmt == "pcm":
                return StreamingResponse(
                    _pcm_bytes_chunk_iter(pcm_bytes),
                    media_type="application/octet-stream",
                    headers={"X-Audio-Sample-Rate": str(TARGET_SR), "X-Audio-Channels": "1", "X-TTS-Engine": eff},
                )
            return Response(content=_pcm_to_wav_bytes(pcm_bytes, TARGET_SR), media_type="audio/wav")
        except Exception as exc:
            print(f"[TTS][{eff}] failed ({exc}) -> fallback VieNeu-TTS!", file=sys.stderr, flush=True)

    if _tts is None:
        raise HTTPException(status_code=503, detail="TTS fallback model not loaded")
    _record_tts_usage("vieneu", chars=len(text))
    voice = _resolve_voice(req.voice)
    if fmt == "pcm":
        return StreamingResponse(
            _synthesize_pcm_stream(text, voice),
            media_type="application/octet-stream",
            headers={"X-Audio-Sample-Rate": str(TARGET_SR), "X-Audio-Channels": "1", "X-TTS-Engine": "vieneu"},
        )

    wav_bytes, elapsed = _synthesize_wav_bytes(text, voice)
    print(f"[TTS] wav synth: {elapsed:.3f}s | bytes={len(wav_bytes)} | text={text[:40]!r}")
    return Response(content=wav_bytes, media_type="audio/wav")


@app.post("/tts")
def simple_tts(req: SimpleTTSRequest | None = None, text: str | None = Query(default=None)):
    eff = _effective_engine()
    if _tts is None and eff == "vieneu":
        raise HTTPException(status_code=503, detail="TTS model not loaded yet")
    final_text = (req.text if req else text or "").strip()
    if not final_text:
        raise HTTPException(status_code=400, detail="text is empty")
    if eff == "elevenlabs":
        try:
            wav_bytes, elapsed = _elevenlabs_wav_bytes(final_text, _elevenlabs_cfg)
            print(f"[TTS][ElevenLabs] /tts wav synth: {elapsed:.3f}s | bytes={len(wav_bytes)}")
            return Response(content=wav_bytes, media_type="audio/wav")
        except Exception as exc:
            print(f"[TTS][ElevenLabs] /tts failed ({exc}) -> fallback VieNeu-TTS!", file=sys.stderr, flush=True)
    elif eff in ("minimax", "vbee", "openai_tts", "edge"):
        try:
            pcm_bytes, elapsed = _provider_pcm_bytes(eff, final_text, _providers_cfg.get(eff) or {})
            print(f"[TTS][{eff}] /tts wav synth: {elapsed:.3f}s | bytes={len(pcm_bytes)}")
            return Response(content=_pcm_to_wav_bytes(pcm_bytes, TARGET_SR), media_type="audio/wav")
        except Exception as exc:
            print(f"[TTS][{eff}] /tts failed ({exc}) -> fallback VieNeu-TTS!", file=sys.stderr, flush=True)
    if _tts is None:
        raise HTTPException(status_code=503, detail="TTS fallback model not loaded")
    _record_tts_usage("vieneu", chars=len(final_text))
    voice = _resolve_voice(req.voice if req else None)
    wav_bytes, elapsed = _synthesize_wav_bytes(final_text, voice)
    print(f"[TTS] /tts wav synth: {elapsed:.3f}s | bytes={len(wav_bytes)} | text={final_text[:40]!r}")
    return Response(content=wav_bytes, media_type="audio/wav")


if __name__ == "__main__":
    import uvicorn

    port = int(os.environ.get("TTS_PORT", "8080"))
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="info")
