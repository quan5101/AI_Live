"""Brain orchestrator + Web Control Dashboard (:8090) for Shopee AI Live (Stage 2)."""

from __future__ import annotations

import asyncio
import csv
import io
import json
import os
import random
import re
import subprocess
import sys
import time
import zipfile
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, Response
from pydantic import BaseModel

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT_DIR = Path(__file__).resolve().parent.parent
load_dotenv(ROOT_DIR / ".env")

# Support running as `python brain/server.py` or imported as `brain.server`
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
if str(ROOT_DIR / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT_DIR / "scripts"))

from qa_engine import _DEFAULT_MODELS, CommentFilter, QAEngine, mask_secret  # noqa: E402
from shopee_reader import ShopeeOpenAPIClient, ShopeePlaywrightReader, ShopeeShopClient, TikTokLiveReader  # noqa: E402
from watchdog import TelegramNotifier, collect_health  # noqa: E402
from hardware_profile import apply_hardware_profile, detect_hardware, select_hardware_profile  # noqa: E402
from mcp_server import MCP_TOOLS, handle_mcp_jsonrpc  # noqa: E402

DATA_DIR = Path(os.getenv("BRAIN_DATA_DIR", str(ROOT_DIR / "data")))
ENV_PATH = Path(os.getenv("BRAIN_ENV_FILE", str(ROOT_DIR / ".env")))


def _mask_key(key: str) -> str:
    return mask_secret(key)


def _save_env_updates(env_path: Path, updates: dict[str, str]) -> None:
    lines: list[str] = []
    if env_path.exists():
        lines = env_path.read_text(encoding="utf-8").splitlines()
    remaining = dict(updates)
    new_lines: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in line:
            k = line.split("=", 1)[0].strip()
            if k in remaining:
                new_lines.append(f"{k}={remaining.pop(k)}")
                continue
        new_lines.append(line)
    for k, v in remaining.items():
        new_lines.append(f"{k}={v}")
    env_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = env_path.with_suffix(env_path.suffix + ".tmp")
    tmp_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
    os.replace(tmp_path, env_path)
LOG_DIR = ROOT_DIR / "logs"
SESSION_LOG_DIR = LOG_DIR
STATIC_DIR = Path(__file__).resolve().parent / "static"
SONGS_DIR = Path(os.getenv("BRAIN_SONGS_DIR", str(ROOT_DIR / "assets" / "songs")))
SONGS_DIR.mkdir(parents=True, exist_ok=True)
COVERS_DIR = Path(os.getenv("BRAIN_COVERS_DIR", str(ROOT_DIR / "assets" / "covers")))
COVERS_DIR.mkdir(parents=True, exist_ok=True)
VOICE_SAMPLES_DIR = Path(os.getenv("BRAIN_VOICE_DIR", str(ROOT_DIR / "assets" / "voice_samples")))
VOICE_SAMPLES_DIR.mkdir(parents=True, exist_ok=True)
_DEFAULT_STATE_PATH = DATA_DIR / "studio_state.json"
STUDIO_STATE_PATH = Path(os.getenv("BRAIN_STATE_FILE", str(_DEFAULT_STATE_PATH)))
AVATARS_DIR = Path(os.getenv("BRAIN_AVATARS_DIR", str(ROOT_DIR / "livetalking" / "data" / "avatars")))
LIVETALKING_CONFIG = Path(os.getenv("BRAIN_LT_CONFIG", str(ROOT_DIR / "livetalking" / "config.yaml")))
MOTION_POOL_JSON = Path(os.getenv("BRAIN_MOTION_POOL", str(ROOT_DIR / "livetalking" / "motion_pool.json")))
HOST_VIDEO_DIR = Path(os.getenv("BRAIN_HOST_VIDEO_DIR", str(ROOT_DIR / "assets" / "host_video")))
WATCHDOG_PID_FILE = Path(os.getenv("BRAIN_WATCHDOG_PID", str(LOG_DIR / "watchdog.pid")))
SHOPEE_EXT_DIR = ROOT_DIR / "shopee-chrome-bridge"
DEFAULT_GOOGLE_SHEET_URL = "https://docs.google.com/spreadsheets/d/1srpboiOqnWOHY1W8jD6qkYqh4gZQzj_ZCJlUaeKcmNQ/edit?usp=sharing"
DEFAULT_FAQ_SHEET_URL = "https://docs.google.com/spreadsheets/d/15J3QbmsAkOwsKJwzTDyMvQIf6JyJJuvj8_INfFA5akY/edit?gid=1015459659#gid=1015459659"
_COVER_EXTS = (".jpg", ".jpeg", ".png", ".webp")
_AVATAR_ID_RE = re.compile(r"^[a-z0-9_-]{2,32}$")
_BACKUP_JSON_FILES = ("catalog.json", "faq.json", "idle_script.json", "compliance.json", "studio_state.json")
SHOPEE_API_FILE = DATA_DIR / "shopee_api.json"
_shopee_sync_state: dict[str, Any] = {
    "last_sync_at": 0.0,
    "source": "",
    "matched": 0,
    "added": 0,
    "out_of_stock": 0,
    "total_bag_items": 0,
    "pinned_code": "",
    "vouchers_count": 0,
    "last_error": "",
}
_tiktok_reader: TikTokLiveReader | None = None
_avatar_build_state: dict[str, Any] = {"status": "idle", "avatar_id": "", "message": ""}
_enrich_state: dict[str, Any] = {"running": False, "done": 0, "total": 0, "enriched": 0, "deep": 0, "covers": 0, "message": ""}
_spotlight_state: dict[str, Any] = {
    "running": False,
    "run_id": 0,
    "book_name": "",
    "sku": "",
    "beat_index": 0,
    "total_beats": 0,
    "stage": "",
    "interrupted_for_vip": False,
    "last_error": "",
    "beats_preview": [],
}
_spotlight_task: asyncio.Task[None] | None = None
_GESTURE_DEFS: list[dict[str, Any]] = [
    {"audiotype": 0, "key": "idle", "label": "Dáng nghỉ tự nhiên"},
    {"audiotype": 2, "key": "wave", "label": "Vẫy tay chào"},
    {"audiotype": 3, "key": "point_cart", "label": "Chỉ giỏ hàng"},
    {"audiotype": 4, "key": "nod_listen", "label": "Gật đầu biểu cảm"},
]
TTS_URL = os.getenv("TTS_URL", "http://127.0.0.1:8080").rstrip("/")
_SUPPORTED_SONG_EXTS = {".wav", ".mp3", ".m4a", ".ogg", ".flac"}
UNANSWERED_CSV = Path(os.getenv("UNANSWERED_CSV", str(LOG_DIR / "unanswered_questions.csv")))
LIVETALKING_URL = os.getenv("LIVETALKING_URL", "http://127.0.0.1:8010").rstrip("/")
DRY_RUN = os.getenv("LIVETALKING_DRY_RUN", "0") == "1"
COMMENT_MODE = os.getenv("SHOPEE_COMMENT_MODE", "mock").strip().lower()

qa_engine = QAEngine(data_dir=DATA_DIR, unanswered_csv=UNANSWERED_CSV)
comment_filter = CommentFilter(dedupe_window_sec=30.0, max_age_sec=45.0)
notifier = TelegramNotifier()

_queue: asyncio.PriorityQueue[tuple[int, int, dict[str, Any]]] = asyncio.PriorityQueue(maxsize=30)
_queue_seq = 0
_history: deque[dict[str, Any]] = deque(maxlen=50)
_director_queue: deque[dict[str, Any]] = deque()
_recent_skus: deque[str] = deque(maxlen=60)
_DEFAULT_OVERLAY: dict[str, Any] = {
    "show_card": True,
    "show_subtitle": True,
    "show_ticker": True,
    "ticker_text": "ALPHA BOOKS CHÍNH HÃNG · VOUCHER 20K ĐƠN TỪ 150K · ĐỔI TRẢ 7 NGÀY · BẤM GIỎ HÀNG GÓC TRÁI",
}
_state: dict[str, Any] = {
    "idle_loop_enabled": False,
    "auto_director_enabled": True,
    "director_source": "api",
    "song_gift_enabled": False,
    "idle_pause_sec": 4.0,
    "director_hint": "",
    "pinned_sku": "",
    "google_sheet_url": DEFAULT_GOOGLE_SHEET_URL,
    "faq_sheet_url": DEFAULT_FAQ_SHEET_URL,
    "shopee_auto_sync_enabled": False,
    "shopee_sync_interval_sec": 150,
    "shopee_session_id": "",
    "sentence_chunking_enabled": True,
    "user_memory_enabled": True,
    "web_lookup_enabled": True,
    "auto_gesture_enabled": True,
    "active_audiotype": 0,
    "budget": {"auto_fallback": False, "llm_daily_limit": 0, "elevenlabs_daily_limit": 0},
    "flash_sale": {"active": False, "label": "FLASH SALE", "ends_at": 0.0, "duration_sec": 300},
    "overlay": dict(_DEFAULT_OVERLAY),
    "director_block_count": 0,
    "director_prefetching": False,
    "director_last_error": "",
    "idle_index": 0,
    "idle_book_turns": 0,
    "song_index": 0,
    "last_idle_push": 0.0,
    "last_comment_handled": 0.0,
    "dropped_spam": 0,
    "dropped_stale": 0,
    "ignored_by_ai": 0,
    "vip_handled": 0,
    "compliance_filtered": 0,
    "overlay_active_sku": "",
    "overlay_sku_expires_at": 0.0,
    "overlay_book_override": None,
    "overlay_book_override_expires_at": 0.0,
    "overlay_subtitle_text": "",
    "overlay_subtitle_user": "",
    "overlay_subtitle_expires_at": 0.0,
    "last_spotlight_pinned_sku": "",
}


def _new_analytics() -> dict[str, Any]:
    return {
        "total_turns": 0,
        "comment_turns": 0,
        "vip_comments": 0,
        "llm_ok": 0,
        "rule_ok": 0,
        "fallback_count": 0,
        "ignored_count": 0,
        "price_guarded_count": 0,
        "compliance_filtered_count": 0,
        "latency_sum_ms": 0.0,
        "latency_count": 0,
        "sku_counts": {},
    }


_analytics: dict[str, Any] = _new_analytics()
_PERSIST_KEYS = (
    "idle_loop_enabled",
    "auto_director_enabled",
    "director_source",
    "song_gift_enabled",
    "idle_pause_sec",
    "director_hint",
    "pinned_sku",
    "google_sheet_url",
    "faq_sheet_url",
    "shopee_auto_sync_enabled",
    "shopee_sync_interval_sec",
    "shopee_session_id",
    "sentence_chunking_enabled",
    "user_memory_enabled",
    "web_lookup_enabled",
    "auto_gesture_enabled",
    "budget",
    "overlay",
)


def _load_studio_state() -> None:
    if not STUDIO_STATE_PATH.exists():
        return
    try:
        saved = json.loads(STUDIO_STATE_PATH.read_text(encoding="utf-8"))
        if not isinstance(saved, dict):
            return
        for k in ("idle_loop_enabled", "auto_director_enabled", "song_gift_enabled", "sentence_chunking_enabled", "user_memory_enabled", "web_lookup_enabled", "auto_gesture_enabled"):
            if k in saved:
                _state[k] = bool(saved[k])
        qa_engine.user_memory_enabled = bool(_state.get("user_memory_enabled", True))
        qa_engine.web_lookup_enabled = bool(_state.get("web_lookup_enabled", True))
        if isinstance(saved.get("budget"), dict):
            b = saved["budget"]
            _state["budget"] = {
                "auto_fallback": bool(b.get("auto_fallback", False)),
                "llm_daily_limit": max(0, int(b.get("llm_daily_limit", 0) or 0)),
                "elevenlabs_daily_limit": max(0, int(b.get("elevenlabs_daily_limit", 0) or 0)),
            }
            qa_engine.budget = {
                "auto_fallback": _state["budget"]["auto_fallback"],
                "llm_daily_limit": _state["budget"]["llm_daily_limit"],
            }
        if "idle_pause_sec" in saved:
            _state["idle_pause_sec"] = max(1.5, min(30.0, float(saved["idle_pause_sec"])))
        if "director_hint" in saved:
            _state["director_hint"] = str(saved["director_hint"] or "").strip()[:200]
        if saved.get("director_source") in ("api", "web_bridge"):
            _state["director_source"] = str(saved["director_source"])
        if "pinned_sku" in saved:
            sku = str(saved["pinned_sku"] or "").strip().upper()
            _state["pinned_sku"] = sku if (sku and qa_engine._find_product_by_sku(sku)) else ""
        if "google_sheet_url" in saved and str(saved["google_sheet_url"]).strip():
            _state["google_sheet_url"] = str(saved["google_sheet_url"]).strip()
        if isinstance(saved.get("overlay"), dict):
            ov = dict(_DEFAULT_OVERLAY)
            for key in ("show_card", "show_subtitle", "show_ticker"):
                if key in saved["overlay"]:
                    ov[key] = bool(saved["overlay"][key])
            if "ticker_text" in saved["overlay"]:
                ov["ticker_text"] = str(saved["overlay"]["ticker_text"] or "").strip()[:240]
            _state["overlay"] = ov
    except Exception as exc:
        print(f"[Brain] load studio_state warning: {exc}", file=sys.stderr, flush=True)


def _save_studio_state() -> None:
    if DRY_RUN and STUDIO_STATE_PATH.resolve() == _DEFAULT_STATE_PATH.resolve():
        return
    try:
        payload = {k: _state[k] for k in _PERSIST_KEYS}
        STUDIO_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = STUDIO_STATE_PATH.with_suffix(STUDIO_STATE_PATH.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, STUDIO_STATE_PATH)
    except Exception as exc:
        print(f"[Brain] save studio_state warning: {exc}", file=sys.stderr, flush=True)


def _today_session_path() -> Path:
    return SESSION_LOG_DIR / f"session_{time.strftime('%Y%m%d')}.jsonl"


def _apply_event_to_analytics(ev: dict[str, Any]) -> None:
    _analytics["total_turns"] += 1
    layer = str(ev.get("layer", ""))
    is_comment = layer.startswith(("llm:", "rule_", "fallback"))
    if is_comment:
        _analytics["comment_turns"] += 1
    if ev.get("vip"):
        _analytics["vip_comments"] += 1
    if ev.get("action") == "ignore":
        _analytics["ignored_count"] += 1
    elif layer.startswith("llm:"):
        _analytics["llm_ok"] += 1
    elif layer.startswith("rule_"):
        _analytics["rule_ok"] += 1
    elif layer == "fallback":
        _analytics["fallback_count"] += 1
    if ev.get("price_guarded"):
        _analytics["price_guarded_count"] += 1
    if ev.get("compliance_hits"):
        _analytics["compliance_filtered_count"] += 1
    lat = float(ev.get("latency_ms") or 0.0)
    if lat > 0:
        _analytics["latency_sum_ms"] += lat
        _analytics["latency_count"] += 1
    sku = str(ev.get("sku") or "").strip().upper()
    if sku and is_comment:
        counts = _analytics["sku_counts"]
        counts[sku] = int(counts.get(sku, 0)) + 1


def _load_today_analytics() -> None:
    global _analytics
    _analytics = _new_analytics()
    p = _today_session_path()
    if not p.exists():
        return
    try:
        with p.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                ev = json.loads(line)
                if isinstance(ev, dict):
                    _apply_event_to_analytics(ev)
        _state["compliance_filtered"] = _analytics["compliance_filtered_count"]
        _state["vip_handled"] = _analytics["vip_comments"]
    except Exception as exc:
        print(f"[Brain] load session analytics warning: {exc}", file=sys.stderr, flush=True)


def _record_session_event(entry: dict[str, Any]) -> None:
    _apply_event_to_analytics(entry)
    _state["compliance_filtered"] = _analytics["compliance_filtered_count"]
    _state["vip_handled"] = _analytics["vip_comments"]
    if DRY_RUN and SESSION_LOG_DIR.resolve() == LOG_DIR.resolve():
        return
    try:
        p = _today_session_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        record = {
            "date": time.strftime("%Y-%m-%d"),
            "time": entry.get("time", time.strftime("%H:%M:%S")),
            "user": entry.get("user", ""),
            "question": entry.get("question", ""),
            "answer": entry.get("answer", ""),
            "layer": entry.get("layer", ""),
            "action": entry.get("action", "reply"),
            "tone": entry.get("tone", ""),
            "sku": entry.get("sku") or "",
            "vip": bool(entry.get("vip", False)),
            "price_guarded": bool(entry.get("price_guarded", False)),
            "compliance_hits": list(entry.get("compliance_hits") or []),
            "latency_ms": float(entry.get("latency_ms") or 0.0),
            "pushed": bool(entry.get("pushed", False)),
        }
        with p.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception as exc:
        print(f"[Brain] write session log warning: {exc}", file=sys.stderr, flush=True)


def _find_cover_path(sku: str) -> Path | None:
    code = Path((sku or "").strip().upper()).name
    if not code or not COVERS_DIR.exists():
        return None
    for ext in _COVER_EXTS:
        for candidate in (COVERS_DIR / f"{code}{ext}", COVERS_DIR / f"{code.lower()}{ext}"):
            if candidate.is_file() and candidate.resolve().parent == COVERS_DIR.resolve():
                return candidate
    return None


def _update_overlay_live(
    speech: str,
    user: str = "",
    sku: str | None = None,
    book_override: dict[str, Any] | None = None,
) -> None:
    clean = (speech or "").strip()
    now = time.time()
    if clean:
        dur = max(6.0, min(18.0, len(clean.split()) / 2.6 + 2.5))
        _state["overlay_subtitle_text"] = clean[:220]
        _state["overlay_subtitle_user"] = (user or "").strip()[:40]
        _state["overlay_subtitle_expires_at"] = now + dur
    if sku:
        code = str(sku).strip().upper()
        if qa_engine._find_product_by_sku(code):
            _state["overlay_active_sku"] = code
            _state["overlay_sku_expires_at"] = now + 45.0
            _state["overlay_book_override"] = None
            _state["overlay_book_override_expires_at"] = 0.0
    elif book_override and book_override.get("name"):
        _state["overlay_book_override"] = {
            "code": str(book_override.get("sku") or "WEB"),
            "name": str(book_override.get("name", "")),
            "price": int(book_override.get("price") or 0),
            "promo_price": int(book_override.get("promo_price") or book_override.get("price") or 0),
            "voucher_discount": int(book_override.get("voucher_discount") or 0),
            "voucher_price": int(book_override.get("voucher_price") or 0),
            "sale_pct": str(book_override.get("sale_pct") or ""),
            "cover_url": str(book_override.get("cover_url") or ""),
        }
        _state["overlay_book_override_expires_at"] = now + 60.0


def _apply_compliance(text: str) -> tuple[str, list[str]]:
    cleaned, hits = qa_engine.sanitize_compliance(text)
    if hits:
        _state["compliance_filtered"] += 1
    return cleaned, hits


WEB_DIRECTOR_TIMEOUT_SEC = 45.0
WEB_BRIDGE_DIR = ROOT_DIR / "llm-web-bridge"
_web_director_state: dict[str, Any] = {
    "job": None,
    "event": None,
    "result": None,
    "last_poll_at": 0.0,
    "last_provider": "",
    "last_result_at": 0.0,
    "last_error": "",
    "completed_count": 0,
}


def _director_can_run() -> bool:
    return qa_engine.llm_enabled() or _state.get("director_source") == "web_bridge"


def _web_bridge_snapshot() -> dict[str, Any]:
    now = time.time()
    job = _web_director_state.get("job")
    last_poll = float(_web_director_state.get("last_poll_at") or 0.0)
    return {
        "director_source": _state.get("director_source", "api"),
        "online": (now - last_poll) < 15.0 if last_poll > 0 else False,
        "last_poll_age_sec": round(now - last_poll, 1) if last_poll > 0 else None,
        "last_provider": str(_web_director_state.get("last_provider") or ""),
        "pending_job_id": str(job["job_id"]) if isinstance(job, dict) else "",
        "completed_count": int(_web_director_state.get("completed_count") or 0),
        "last_error": str(_web_director_state.get("last_error") or ""),
        "extension_path": str(WEB_BRIDGE_DIR),
        "extension_installed_ok": (WEB_BRIDGE_DIR / "manifest.json").is_file(),
    }


async def _run_web_bridge_host_block(
    recent_lines: list[str],
    recent_skus: list[str],
    include_sing: bool,
    director_hint: str,
    pinned_sku: str,
    force_clear: bool = False,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    sys_prompt, picked = qa_engine.build_host_block_prompt(
        recent_lines=recent_lines,
        recent_skus=recent_skus,
        include_sing=include_sing,
        director_hint=director_hint,
        pinned_sku=pinned_sku,
    )
    full_prompt = (
        f"{sys_prompt}\n\n"
        "QUAN TRỌNG: Chỉ trả về DUY NHẤT 1 khối JSON hợp lệ đúng mẫu {\"segments\":[...]} như trên, không viết thêm lời mở đầu hay giải thích."
    )
    job_id = f"wd_{int(time.time() * 1000)}_{_state['director_block_count']}"
    ev = asyncio.Event()
    _web_director_state["job"] = {
        "job_id": job_id,
        "prompt": full_prompt,
        "picked": picked,
        "include_sing": include_sing,
        "force_clear": force_clear,
        "created_at": time.time(),
        "claimed_at": 0.0,
        "claimed_by": "",
    }
    _web_director_state["event"] = ev
    _web_director_state["result"] = None
    try:
        await asyncio.wait_for(ev.wait(), timeout=WEB_DIRECTOR_TIMEOUT_SEC)
    except asyncio.TimeoutError:
        _web_director_state["job"] = None
        _web_director_state["event"] = None
        _web_director_state["last_error"] = f"Quá {int(WEB_DIRECTOR_TIMEOUT_SEC)}s chưa thấy web AI trả lời (kiểm tra tab Chrome)"
        return {
            "ok": False,
            "error": "web_bridge_timeout",
            "segments": [],
            "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
        }
    res = _web_director_state.get("result")
    _web_director_state["job"] = None
    _web_director_state["event"] = None
    if isinstance(res, dict) and res.get("ok"):
        res["latency_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        return res
    err = str((res or {}).get("error") or "web_bridge_failed")
    return {
        "ok": False,
        "error": err,
        "segments": [],
        "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
    }


async def _prefetch_director_block(force_clear: bool = False) -> dict[str, Any]:
    if _state["director_prefetching"]:
        return {"ok": False, "error": "already_prefetching"}
    if not _director_can_run():
        return {"ok": False, "error": "llm_disabled"}

    _state["director_prefetching"] = True
    try:
        recent_lines = [
            str(x.get("answer", "")).strip()
            for x in list(_history)[:10]
            if str(x.get("answer", "")).strip() and x.get("action") != "ignore"
        ][:5]
        pinned_sku = str(_state.get("pinned_sku", "") or "").strip().upper()
        include_sing = bool(_state.get("song_gift_enabled", False)) and ((_state["director_block_count"] % 2) == 1)
        spotlight_segs: list[dict[str, Any]] = []
        if pinned_sku and (
            _state.get("last_spotlight_pinned_sku") != pinned_sku
            or (_state["director_block_count"] % 2) == 0
        ):
            try:
                sp = await qa_engine.generate_book_spotlight(sku=pinned_sku)
                if sp.get("ok") and sp.get("beats"):
                    for b in sp["beats"]:
                        spotlight_segs.append({
                            "type": "spotlight",
                            "sku": pinned_sku,
                            "speech": b["speech"],
                            "tone": b.get("tone", "shopee_mc"),
                            "clip": b.get("clip", ""),
                            "stage": b.get("stage", ""),
                            "price_guarded": bool(b.get("price_guarded", False)),
                            "compliance_hits": list(b.get("compliance_hits") or []),
                            "provider": sp.get("provider", "spotlight"),
                        })
                    _state["last_spotlight_pinned_sku"] = pinned_sku
            except Exception as sp_exc:
                print(f"[Director] pinned spotlight error: {sp_exc}", file=sys.stderr, flush=True)

        if _state.get("director_source") == "web_bridge":
            res = await _run_web_bridge_host_block(
                recent_lines=recent_lines,
                recent_skus=list(_recent_skus),
                include_sing=include_sing,
                director_hint=str(_state["director_hint"] or ""),
                pinned_sku=pinned_sku,
                force_clear=force_clear,
            )
            if (not res.get("ok")) and qa_engine.llm_enabled():
                # Safe automatic fallback to API LLM so live never goes silent
                res = await qa_engine.generate_host_block(
                    recent_lines=recent_lines,
                    recent_skus=list(_recent_skus),
                    include_sing=include_sing,
                    director_hint=str(_state["director_hint"] or ""),
                    pinned_sku=pinned_sku,
                )
        else:
            res = await qa_engine.generate_host_block(
                recent_lines=recent_lines,
                recent_skus=list(_recent_skus),
                include_sing=include_sing,
                director_hint=str(_state["director_hint"] or ""),
                pinned_sku=pinned_sku,
            )
        if spotlight_segs or (res.get("ok") and res.get("segments")):
            if force_clear:
                _director_queue.clear()
            for seg in spotlight_segs:
                _director_queue.append(seg)
            if res.get("ok") and res.get("segments"):
                for seg in res["segments"]:
                    _director_queue.append(seg)
                for code in res.get("picked_skus", []):
                    if code:
                        _recent_skus.append(code)
            _state["director_block_count"] += 1
            _state["director_last_error"] = ""
        else:
            _state["director_last_error"] = str(res.get("error", "director_failed"))
        return res if not spotlight_segs else {**res, "ok": True, "spotlight_beats": len(spotlight_segs)}
    finally:
        _state["director_prefetching"] = False


def _list_voice_files() -> list[str]:
    if not VOICE_SAMPLES_DIR.exists():
        return []
    return sorted(p.name for p in VOICE_SAMPLES_DIR.glob("*.wav") if p.is_file())


def _convert_voice_to_wav(raw_bytes: bytes, ext: str, dest: Path, max_sec: int = 30) -> None:
    tmp_in = dest.with_suffix(ext + ".in.tmp")
    tmp_out = dest.with_suffix(".wav.tmp")
    tmp_in.write_bytes(raw_bytes)
    try:
        cmd = [
            "ffmpeg", "-y", "-i", str(tmp_in),
            "-t", str(max_sec), "-ac", "1", "-ar", "24000",
            "-sample_fmt", "s16", str(tmp_out),
        ]
        proc = subprocess.run(cmd, capture_output=True, timeout=30)
        if proc.returncode == 0 and tmp_out.exists() and tmp_out.stat().st_size > 0:
            os.replace(tmp_out, dest)
            return
    except Exception as exc:
        print(f"[Brain] ffmpeg voice convert warning: {exc}", file=sys.stderr, flush=True)
    finally:
        if tmp_in.exists():
            tmp_in.unlink(missing_ok=True)
        if tmp_out.exists():
            tmp_out.unlink(missing_ok=True)
    if ext == ".wav":
        dest.write_bytes(raw_bytes)
        return
    raise RuntimeError("Không chuyển đổi được file giọng mẫu sang WAV (cần ffmpeg)")


def _make_silence_wav(duration_sec: float = 0.1, sr: int = 16000) -> bytes:
    import io
    import wave

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(b"\x00\x00" * int(sr * duration_sec))
    return buf.getvalue()


def _list_song_files() -> list[Path]:
    if not SONGS_DIR.exists():
        return []
    return sorted(
        p for p in SONGS_DIR.iterdir()
        if p.is_file() and p.suffix.lower() in _SUPPORTED_SONG_EXTS
    )


def _convert_audio_to_wav16k(path: Path, max_sec: int = 45) -> bytes:
    cmd = [
        "ffmpeg", "-y", "-i", str(path),
        "-t", str(max_sec), "-ac", "1", "-ar", "16000",
        "-f", "wav", "pipe:1",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=30)
        if proc.returncode == 0 and proc.stdout:
            return proc.stdout
    except Exception as exc:
        print(f"[Brain] ffmpeg song convert warning: {exc}", file=sys.stderr, flush=True)
    if path.suffix.lower() == ".wav":
        return path.read_bytes()
    raise RuntimeError(f"Không chuyển đổi được file nhạc '{path.name}' sang WAV 16kHz (cần ffmpeg)")


async def _push_audio_to_livetalking(wav_bytes: bytes, filename: str) -> tuple[bool, str]:
    if DRY_RUN:
        return True, "dry_run"
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            res = await client.post(
                f"{LIVETALKING_URL}/humanaudio",
                data={"sessionid": "0"},
                files={"file": (filename, wav_bytes, "audio/wav")},
            )
            res.raise_for_status()
            return True, "sent_audio"
    except Exception as exc:
        return False, f"error:{exc}"


async def _wait_until_mc_quiet(max_wait_sec: float = 12.0) -> None:
    if DRY_RUN:
        return
    await asyncio.sleep(1.2)
    deadline = time.time() + max_wait_sec
    while time.time() < deadline:
        if not await _is_mc_speaking():
            return
        await asyncio.sleep(0.4)


async def _perform_song_gift(
    source_user: str,
    question: str,
    intro_text: str | None = None,
    song_name: str | None = None,
    interrupt: bool = False,
    latency_ms: float = 0.0,
) -> dict[str, Any]:
    songs = _list_song_files()
    chosen: Path | None = None
    if song_name:
        target = Path(song_name).name
        chosen = next((p for p in songs if p.name == target), None)
    elif songs:
        chosen = songs[_state["song_index"] % len(songs)]
        _state["song_index"] += 1

    if chosen is not None:
        intro = (intro_text or "").strip() or qa_engine.next_song_intro(chosen.stem)
        pushed_intro, intro_status, intro_hits = await _push_to_livetalking(intro, interrupt=interrupt, user=source_user)
        await _wait_until_mc_quiet(12.0)
        try:
            wav_bytes = await asyncio.to_thread(_convert_audio_to_wav16k, chosen)
            pushed_audio, audio_status = await _push_audio_to_livetalking(wav_bytes, f"{chosen.stem}.wav")
        except Exception as exc:
            pushed_audio, audio_status = False, f"error:{exc}"
        display = f"{intro} [🎵 Nhép môi theo nhạc: {chosen.name}]" if pushed_audio else f"{intro} [Lỗi phát nhạc: {audio_status}]"
        entry = {
            "time": time.strftime("%H:%M:%S"),
            "user": source_user,
            "question": question,
            "answer": display,
            "layer": "song_audio",
            "matched_id": chosen.name,
            "action": "sing",
            "tone": "genz",
            "sku": None,
            "vip": False,
            "price_guarded": False,
            "compliance_hits": intro_hits,
            "latency_ms": latency_ms,
            "pushed": pushed_intro or pushed_audio,
            "push_status": audio_status,
        }
        _history.appendleft(entry)
        _record_session_event(entry)
        _state["last_comment_handled"] = time.time()
        return {"ok": pushed_audio, "mode": "song_audio", "song": chosen.name, "answer": display, "push_status": audio_status}

    poem_id, poem_text = qa_engine.next_chill_poem()
    clean_intro = (intro_text or "").strip()
    speech = f"{clean_intro} {poem_text}".strip() if clean_intro and len(clean_intro.split()) <= 25 else poem_text
    pushed, push_status, comp_hits = await _push_to_livetalking(speech, interrupt=interrupt, user=source_user)
    entry = {
        "time": time.strftime("%H:%M:%S"),
        "user": source_user,
        "question": question,
        "answer": speech,
        "layer": "song_poem",
        "matched_id": poem_id,
        "action": "sing",
        "tone": "genz",
        "sku": None,
        "vip": False,
        "price_guarded": False,
        "compliance_hits": comp_hits,
        "latency_ms": latency_ms,
        "pushed": pushed,
        "push_status": push_status,
    }
    _history.appendleft(entry)
    _record_session_event(entry)
    _state["last_comment_handled"] = time.time()
    return {"ok": pushed, "mode": "song_poem", "poem_id": poem_id, "answer": speech, "push_status": push_status}


def split_speech_chunks(text: str, min_total_words: int = 18) -> list[str]:
    """Split longer replies into 2 natural spoken chunks so LiveTalking speaks the first sentence sooner."""
    clean = re.sub(r"\s+", " ", (text or "").strip())
    if not clean or len(clean.split()) < min_total_words:
        return [clean] if clean else []

    parts = [p.strip() for p in re.split(r"(?<=[.!?])\s+", clean) if p.strip()]
    if len(parts) >= 2:
        first = parts[0]
        rest = " ".join(parts[1:]).strip()
        if len(first.split()) >= 5 and len(rest.split()) >= 5:
            return [first, rest]

    if " — " in clean and len(clean.split()) >= 22:
        left, right = clean.split(" — ", 1)
        if len(left.split()) >= 5 and len(right.split()) >= 5:
            return [left.strip(), right.strip()]
    return [clean]


async def _set_tts_mood(tone: str) -> None:
    if DRY_RUN:
        return
    t = (tone or "shopee_mc").strip().lower()
    try:
        async with httpx.AsyncClient(timeout=1.5) as client:
            await client.post(f"{TTS_URL}/mood", json={"tone": t})
    except Exception:
        pass


async def _set_avatar_gesture(audiotype: int) -> tuple[bool, str]:
    at = int(audiotype)
    _state["active_audiotype"] = at
    if DRY_RUN:
        return True, "dry_run"
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            res = await client.post(f"{LIVETALKING_URL}/set_audiotype", json={"sessionid": "0", "audiotype": at})
            return res.status_code == 200, res.text[:120]
    except Exception as exc:
        return False, str(exc)


async def _hint_motion_pool_clip(clip_id: str) -> None:
    if DRY_RUN or not clip_id:
        return
    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            await client.post(f"{LIVETALKING_URL}/api/motion_pool", json={"sessionid": "0", "next_clip": clip_id})
    except Exception:
        pass


def _choose_context_clip(text: str, user: str, sku: str | None, action: str) -> str:
    low = (text or "").lower()
    if user == "Chào đón" or action == "welcome":
        return "act_wave"
    if "cảm ơn" in low or "cám ơn" in low:
        return "act_heart_thanks"
    if sku:
        return random.choice(("act_point_cart", "act_two_hands", "act_count_points", "shop_host_active"))
    if action in ("chitchat", "sing"):
        return random.choice(("act_nod_listen", "act_thumbs_up", "act_lean_curious"))
    return random.choice(("shop_host_active", "shop_host", "act_nod_listen"))


async def _push_to_livetalking(
    text: str,
    interrupt: bool = False,
    user: str = "",
    sku: str | None = None,
    tone: str = "shopee_mc",
    action: str = "reply",
    clip_override: str | None = None,
    book_override: dict[str, Any] | None = None,
) -> tuple[bool, str, list[str]]:
    safe_text, comp_hits = _apply_compliance(text)
    _update_overlay_live(safe_text, user=user, sku=sku, book_override=book_override)
    if DRY_RUN:
        return True, "dry_run", comp_hits
    chunks = split_speech_chunks(safe_text) if _state.get("sentence_chunking_enabled", True) else [safe_text]
    if not chunks:
        return False, "empty", comp_hits
    await _set_tts_mood(tone)
    if _state.get("auto_gesture_enabled", True):
        chosen_clip = clip_override or _choose_context_clip(safe_text, user, sku, action)
        await _hint_motion_pool_clip(chosen_clip)
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            for idx, chunk in enumerate(chunks):
                payload = {
                    "text": chunk,
                    "type": "echo",
                    "interrupt": interrupt if idx == 0 else False,
                    "sessionid": "0",
                }
                res = await client.post(f"{LIVETALKING_URL}/human", json=payload)
                res.raise_for_status()
        return True, f"sent:{len(chunks)}", comp_hits
    except Exception as exc:
        return False, f"error:{exc}", comp_hits


def _read_active_avatar_id() -> str:
    if not LIVETALKING_CONFIG.exists():
        return "shop_host"
    txt = LIVETALKING_CONFIG.read_text(encoding="utf-8", errors="ignore")
    m = re.search(r"^\s*avatar_id:\s*['\"]?([a-zA-Z0-9_-]+)['\"]?", txt, flags=re.MULTILINE)
    return m.group(1) if m else "shop_host"


def _write_active_avatar_id(avatar_id: str) -> None:
    if not LIVETALKING_CONFIG.exists():
        raise FileNotFoundError("Không tìm thấy livetalking/config.yaml")
    txt = LIVETALKING_CONFIG.read_text(encoding="utf-8")
    if re.search(r"^\s*avatar_id:.*$", txt, flags=re.MULTILINE):
        new_txt = re.sub(r"^(\s*avatar_id:\s*).*$", rf"\g<1>{avatar_id}", txt, flags=re.MULTILINE)
    else:
        new_txt = txt.rstrip() + f"\navatar_id: {avatar_id}\n"
    tmp = LIVETALKING_CONFIG.with_suffix(".yaml.tmp")
    tmp.write_text(new_txt, encoding="utf-8")
    os.replace(tmp, LIVETALKING_CONFIG)


def _list_avatars() -> list[dict[str, Any]]:
    active = _read_active_avatar_id()
    if not AVATARS_DIR.exists():
        return []
    out: list[dict[str, Any]] = []
    for d in sorted(AVATARS_DIR.iterdir()):
        if not d.is_dir():
            continue
        frames_dir = d / "full_imgs"
        if not frames_dir.is_dir():
            continue
        frames = sorted(frames_dir.glob("*.png"))
        if not frames:
            continue
        out.append({
            "id": d.name,
            "frames": len(frames),
            "active": d.name == active,
            "thumb_url": f"/api/avatars/{d.name}/thumb",
        })
    return out


def _is_pid_running(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        out = subprocess.check_output(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            text=True,
            timeout=3,
            stderr=subprocess.DEVNULL,
        )
        return str(pid) in out
    except Exception:
        return False


def _read_watchdog_pid() -> int:
    if not WATCHDOG_PID_FILE.exists():
        return 0
    try:
        return int(WATCHDOG_PID_FILE.read_text(encoding="utf-8").strip())
    except Exception:
        return 0


def _get_watchdog_status() -> dict[str, Any]:
    pid = _read_watchdog_pid()
    running = _is_pid_running(pid) if (pid and not DRY_RUN) else False
    return {
        "running": running,
        "pid": pid if running else 0,
        "gpu_temp_limit": int(os.getenv("WATCHDOG_GPU_TEMP_LIMIT", "82")),
        "telegram_enabled": notifier.enabled,
        "bot_token_masked": _mask_key(notifier.bot_token),
        "chat_id": notifier.chat_id,
    }


def _flash_sale_snapshot() -> dict[str, Any]:
    fs = _state.get("flash_sale") or {}
    now = time.time()
    ends_at = float(fs.get("ends_at", 0.0) or 0.0)
    active = bool(fs.get("active", False)) and ends_at > now
    if not active and fs.get("active"):
        fs["active"] = False
    return {
        "active": active,
        "label": str(fs.get("label", "FLASH SALE") or "FLASH SALE"),
        "ends_at": ends_at if active else 0.0,
        "remaining_sec": max(0, int(round(ends_at - now))) if active else 0,
        "duration_sec": int(fs.get("duration_sec", 300) or 300),
    }


def _restart_livetalking_bg() -> None:
    """Stop existing LiveTalking :8010 process and spawn fresh instance with updated config.yaml."""
    try:
        ps = (
            "$c = Get-NetTCPConnection -LocalPort 8010 -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1; "
            "if ($c) { Stop-Process -Id $c.OwningProcess -Force -ErrorAction SilentlyContinue; Start-Sleep -Seconds 2 }; "
            f"$py = '{(ROOT_DIR / 'livetalking' / '.venv' / 'Scripts' / 'python.exe')}'; "
            f"$wd = '{(ROOT_DIR / 'livetalking')}'; "
            "Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{ CommandLine = ('\"' + $py + '\" app.py --config config.yaml'); CurrentDirectory = $wd } | Out-Null"
        )
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
        subprocess.Popen(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps], creationflags=flags, close_fds=True)
    except Exception as exc:
        print(f"[Brain] restart livetalking warning: {exc}", file=sys.stderr, flush=True)


async def _is_mc_speaking() -> bool:
    if DRY_RUN:
        return False
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            res = await client.post(f"{LIVETALKING_URL}/is_speaking", json={"sessionid": "0"})
            if res.status_code == 200:
                return bool(res.json().get("data", False))
    except Exception:
        pass
    return False


async def _enqueue_comment(user: str, text: str, created_at: float | None = None, interrupt: bool = False) -> dict[str, Any]:
    global _queue_seq
    ok, reason = comment_filter.check(text)
    if not ok:
        _state["dropped_spam"] += 1
        return {"accepted": False, "reason": reason, "vip": False}

    is_vip = bool(interrupt) or qa_engine.is_purchase_intent(text)
    priority = 0 if is_vip else 1
    item = {
        "user": user.strip() or "Khách",
        "text": text.strip(),
        "created_at": time.time() if created_at is None else created_at,
        "interrupt": interrupt,
        "vip": is_vip,
    }
    # Keep queue fresh: if full, drop oldest casual item first so VIP buyer questions stay intact
    if _queue.full():
        heap = _queue._queue  # type: ignore[attr-defined]
        casual_idx = next((i for i, entry in enumerate(heap) if entry[0] == 1), None)
        if casual_idx is not None:
            heap.pop(casual_idx)
            import heapq
            heapq.heapify(heap)
            _state["dropped_stale"] += 1
        else:
            try:
                _queue.get_nowait()
                _state["dropped_stale"] += 1
            except asyncio.QueueEmpty:
                pass
    _queue_seq += 1
    await _queue.put((priority, _queue_seq, item))
    return {"accepted": True, "reason": "queued", "vip": is_vip, "queue_size": _queue.qsize()}


async def _comment_worker() -> None:
    while True:
        _prio, _seq, item = await _queue.get()
        try:
            if comment_filter.is_stale(item["created_at"]):
                _state["dropped_stale"] += 1
                continue
            allow_sing = bool(_state.get("song_gift_enabled", False))
            qa = await qa_engine.answer(item["user"], item["text"], allow_sing=allow_sing)
            if qa.action == "ignore":
                _state["ignored_by_ai"] += 1
                entry = {
                    "time": time.strftime("%H:%M:%S"),
                    "user": item["user"],
                    "question": item["text"],
                    "answer": "(Bỏ qua bình luận nhiễu)",
                    "layer": qa.layer,
                    "matched_id": qa.matched_id,
                    "action": "ignore",
                    "tone": qa.tone,
                    "sku": qa.sku,
                    "vip": bool(item.get("vip", False)),
                    "price_guarded": False,
                    "compliance_hits": [],
                    "latency_ms": qa.latency_ms,
                    "pushed": False,
                    "push_status": "ignored",
                }
                _history.appendleft(entry)
                _record_session_event(entry)
                continue

            if qa.action == "sing" and _state.get("song_gift_enabled", False):
                await _perform_song_gift(
                    source_user=item["user"],
                    question=item["text"],
                    intro_text=qa.answer,
                    interrupt=item["interrupt"],
                    latency_ms=qa.latency_ms,
                )
                continue

            pushed, push_status, push_hits = await _push_to_livetalking(
                qa.answer, interrupt=item["interrupt"], user=item["user"], sku=qa.sku, tone=qa.tone, action=qa.action
            )
            all_hits = list(dict.fromkeys([*list(qa.compliance_hits or []), *push_hits]))
            safe_ans = qa.answer
            if push_hits:
                safe_ans, _ = qa_engine.sanitize_compliance(qa.answer)
            _state["last_comment_handled"] = time.time()
            entry = {
                "time": time.strftime("%H:%M:%S"),
                "user": item["user"],
                "question": item["text"],
                "answer": safe_ans,
                "layer": qa.layer,
                "matched_id": qa.matched_id,
                "action": qa.action,
                "tone": qa.tone,
                "sku": qa.sku,
                "vip": bool(item.get("vip", False)),
                "price_guarded": qa.price_guarded,
                "compliance_hits": all_hits,
                "latency_ms": qa.latency_ms,
                "pushed": pushed,
                "push_status": push_status,
            }
            _history.appendleft(entry)
            _record_session_event(entry)
        except Exception as exc:
            print(f"[Brain] worker error: {exc}")
        finally:
            _queue.task_done()


async def _run_spotlight_beats(
    run_id: int,
    book: dict[str, Any],
    beats: list[dict[str, Any]],
    provider: str = "local_fallback",
    interrupt_first: bool = True,
) -> None:
    short_title = str(book.get("name", "")).split(" - ")[0].strip()[:48] or "Sách Alpha"
    sku = str(book.get("sku") or "").strip().upper() or None
    book_ov = None if sku else book
    try:
        for idx, beat in enumerate(beats):
            if _spotlight_state.get("run_id") != run_id:
                return
            if idx > 0:
                if not DRY_RUN:
                    for _ in range(45):
                        if _spotlight_state.get("run_id") != run_id:
                            return
                        if not _queue.empty():
                            _spotlight_state["interrupted_for_vip"] = True
                            _spotlight_state["running"] = False
                            return
                        if not await _is_mc_speaking():
                            break
                        await asyncio.sleep(0.6)
                elif not _queue.empty():
                    _spotlight_state["interrupted_for_vip"] = True
                    _spotlight_state["running"] = False
                    return

            _spotlight_state["beat_index"] = idx + 1
            _spotlight_state["stage"] = str(beat.get("stage", ""))
            pushed, push_status, push_hits = await _push_to_livetalking(
                beat["speech"],
                interrupt=(interrupt_first and idx == 0),
                user="Review Sâu",
                sku=sku,
                tone=str(beat.get("tone", "shopee_mc")),
                action="spotlight",
                clip_override=str(beat.get("clip") or "") or None,
                book_override=book_ov,
            )
            _state["last_idle_push"] = time.time()
            all_hits = list(dict.fromkeys([*list(beat.get("compliance_hits") or []), *push_hits]))
            entry = {
                "time": time.strftime("%H:%M:%S"),
                "user": "Review Sâu",
                "question": f"(Review sâu {idx + 1}/{len(beats)}: {short_title})",
                "answer": beat["speech"],
                "layer": f"spotlight:{provider}",
                "matched_id": sku or beat.get("stage", "spotlight"),
                "action": "spotlight",
                "tone": str(beat.get("tone", "shopee_mc")),
                "sku": sku,
                "vip": False,
                "price_guarded": bool(beat.get("price_guarded", False)),
                "compliance_hits": all_hits,
                "latency_ms": 0.0,
                "pushed": pushed,
                "push_status": push_status,
            }
            _history.appendleft(entry)
            _record_session_event(entry)
    except asyncio.CancelledError:
        pass
    except Exception as exc:
        if _spotlight_state.get("run_id") == run_id:
            _spotlight_state["last_error"] = str(exc)
    finally:
        if _spotlight_state.get("run_id") == run_id:
            _spotlight_state["running"] = False


async def _idle_loop_worker() -> None:
    while True:
        await asyncio.sleep(2.0)
        if not _state["idle_loop_enabled"] or not _queue.empty() or _spotlight_state.get("running"):
            continue
        script = qa_engine.idle_script
        if not script:
            continue
        now = time.time()
        pause_sec = float(_state.get("idle_pause_sec", 4.0) or 4.0)
        if now - max(_state["last_idle_push"], _state["last_comment_handled"]) < pause_sec:
            continue
        if await _is_mc_speaking():
            continue

        # Prefer AI Rolling Block Director (60% serious books / 30% story+interact / 10% sing)
        if _state.get("auto_director_enabled") and _director_can_run():
            if not _director_queue and not _state["director_prefetching"]:
                await _prefetch_director_block()
            if _director_queue:
                seg = _director_queue.popleft()
                _state["last_idle_push"] = time.time()
                if seg.get("type") == "sing":
                    if not _state.get("song_gift_enabled", False):
                        continue
                    await _perform_song_gift(
                        source_user="Đạo diễn AI",
                        question="(AI tự chọn tặng bài hát ủ ê)",
                        intro_text=seg.get("speech", ""),
                    )
                else:
                    is_spotlight = seg.get("type") == "spotlight"
                    is_book = is_spotlight or seg.get("type") == "book"
                    seg_tone = str(seg.get("tone") or ("shopee_mc" if is_book else "genz"))
                    seg_action = "spotlight" if is_spotlight else ("reply" if is_book else "chitchat")
                    pushed, push_status, push_hits = await _push_to_livetalking(
                        seg["speech"],
                        interrupt=False,
                        user="Đạo diễn AI",
                        sku=seg.get("sku") or None,
                        tone=seg_tone,
                        action=seg_action,
                        clip_override=str(seg.get("clip") or "") or None if is_spotlight else None,
                    )
                    prov = seg.get("provider") or qa_engine.llm_provider
                    all_hits = list(dict.fromkeys([*list(seg.get("compliance_hits") or []), *push_hits]))
                    q_label = (
                        f"(Đạo diễn · Review sâu sách Ghim: {seg.get('stage', '')})"
                        if is_spotlight
                        else f"(Tự đạo diễn: {'Giới thiệu sách' if is_book else 'Chuyện đời thường'})"
                    )
                    entry = {
                        "time": time.strftime("%H:%M:%S"),
                        "user": "Đạo diễn AI",
                        "question": q_label,
                        "answer": seg["speech"],
                        "layer": f"spotlight_director:{prov}" if is_spotlight else f"ai_director:{prov}",
                        "matched_id": seg.get("sku") or seg.get("type"),
                        "action": seg_action,
                        "tone": seg_tone,
                        "sku": seg.get("sku") or None,
                        "vip": False,
                        "price_guarded": bool(seg.get("price_guarded", False)),
                        "compliance_hits": all_hits,
                        "latency_ms": 0.0,
                        "pushed": pushed,
                        "push_status": push_status,
                    }
                    _history.appendleft(entry)
                    _record_session_event(entry)
                if len(_director_queue) <= 1 and not _state["director_prefetching"]:
                    asyncio.create_task(_prefetch_director_block())
                continue

        # Fallback: static idle_script.json + song every 4 book turns
        if not script:
            continue
        if _state.get("song_gift_enabled", False) and _state["idle_book_turns"] >= 4:
            _state["idle_book_turns"] = 0
            _state["last_idle_push"] = time.time()
            await _perform_song_gift(
                source_user="Kịch bản nền",
                question="(Tự động tặng bài hát ủ ê)",
            )
            continue
        line = script[_state["idle_index"] % len(script)]
        _state["idle_index"] += 1
        _state["idle_book_turns"] += 1
        _state["last_idle_push"] = time.time()
        pushed, push_status, push_hits = await _push_to_livetalking(line, interrupt=False, user="Kịch bản nền")
        entry = {
            "time": time.strftime("%H:%M:%S"),
            "user": "Kịch bản nền",
            "question": "(Tự động đọc giới thiệu)",
            "answer": line,
            "layer": "idle_script",
            "matched_id": f"line_{(_state['idle_index'] - 1) % len(script) + 1}",
            "action": "reply",
            "tone": "shopee_mc",
            "sku": None,
            "vip": False,
            "price_guarded": False,
            "compliance_hits": push_hits,
            "latency_ms": 0.0,
            "pushed": pushed,
            "push_status": push_status,
        }
        _history.appendleft(entry)
        _record_session_event(entry)


async def _reader_alert(msg: str) -> None:
    print(f"[Reader] {msg}")
    notifier.send("reader_alert", msg)


def _load_shopee_api_cfg() -> dict[str, Any]:
    path = qa_engine.data_dir / "shopee_api.json"
    default = {
        "partner_id": os.getenv("SHOPEE_PARTNER_ID", "").strip(),
        "partner_key": os.getenv("SHOPEE_PARTNER_KEY", "").strip(),
        "shop_id": os.getenv("SHOPEE_SHOP_ID", "").strip(),
        "session_id": str(_state.get("shopee_session_id", "") or os.getenv("SHOPEE_SESSION_ID", "")).strip(),
        "access_token": os.getenv("SHOPEE_ACCESS_TOKEN", "").strip(),
        "refresh_token": os.getenv("SHOPEE_REFRESH_TOKEN", "").strip(),
        "expires_at": 0.0,
        "redirect_url": "http://127.0.0.1:8090/api/shopee/oauth-callback",
    }
    if not path.exists():
        return default
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(saved, dict):
            return {**default, **saved}
    except Exception:
        pass
    return default


def _save_shopee_api_cfg(cfg: dict[str, Any]) -> None:
    path = qa_engine.data_dir / "shopee_api.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


async def _run_shopee_api_sync() -> dict[str, Any]:
    cfg = _load_shopee_api_cfg()
    if not (cfg.get("partner_id") and cfg.get("partner_key") and cfg.get("shop_id")):
        raise ValueError("Chưa cấu hình đủ Partner ID, Partner Key và Shop ID của Shopee Open Platform")
    client = ShopeeShopClient(
        partner_id=cfg["partner_id"],
        partner_key=cfg["partner_key"],
        shop_id=cfg["shop_id"],
        access_token=cfg.get("access_token", ""),
        refresh_token=cfg.get("refresh_token", ""),
        expires_at=float(cfg.get("expires_at", 0.0) or 0.0),
    )
    snap = await client.fetch_live_shop_snapshot(session_id=str(cfg.get("session_id", "") or ""))
    if snap.get("token_refreshed") and snap.get("tokens"):
        cfg.update(snap["tokens"])
        _save_shopee_api_cfg(cfg)
    items = snap.get("items") or []
    vouchers = snap.get("vouchers") or []
    stats = qa_engine.merge_shopee_items(items, source="shopee_api", vouchers=vouchers)
    _shopee_sync_state.update({
        "last_sync_at": stats["synced_at"],
        "source": "shopee_api",
        "matched": stats["matched"],
        "added": stats["added"],
        "out_of_stock": stats["out_of_stock"],
        "total_bag_items": len(items),
        "pinned_code": stats["pinned_code"],
        "vouchers_count": len(vouchers),
        "last_error": "",
    })
    if stats.get("pinned_code"):
        _state["pinned_sku"] = stats["pinned_code"]
        _save_studio_state()
    return {"ok": True, "source": "shopee_api", "vouchers_count": len(vouchers), **stats}


async def _shopee_auto_sync_worker() -> None:
    last_run = 0.0
    while True:
        await asyncio.sleep(15.0)
        if DRY_RUN or not _state.get("shopee_auto_sync_enabled"):
            continue
        interval = max(60, min(900, int(_state.get("shopee_sync_interval_sec", 150) or 150)))
        if (time.time() - last_run) < interval:
            continue
        cfg = _load_shopee_api_cfg()
        if not (cfg.get("partner_id") and cfg.get("partner_key") and cfg.get("shop_id") and (cfg.get("access_token") or cfg.get("refresh_token"))):
            continue
        last_run = time.time()
        try:
            await _run_shopee_api_sync()
        except Exception as exc:
            _shopee_sync_state["last_error"] = str(exc)[:180]


@asynccontextmanager
async def lifespan(_app: FastAPI):
    _load_studio_state()
    _load_today_analytics()
    tasks = [
        asyncio.create_task(_comment_worker()),
        asyncio.create_task(_idle_loop_worker()),
        asyncio.create_task(_shopee_auto_sync_worker()),
    ]
    if COMMENT_MODE == "openapi":
        pid = os.getenv("SHOPEE_PARTNER_ID", "")
        pkey = os.getenv("SHOPEE_PARTNER_KEY", "")
        token = os.getenv("SHOPEE_ACCESS_TOKEN", "")
        sid = os.getenv("SHOPEE_SESSION_ID", "")
        if all((pid, pkey, token, sid)):
            client = ShopeeOpenAPIClient(pid, pkey, token, sid)
            tasks.append(
                asyncio.create_task(
                    client.poll_forever(
                        lambda u, t, ts: _enqueue_comment(u, t, created_at=ts),
                        on_error=_reader_alert,
                    )
                )
            )
            print("[Brain] Shopee Open API reader enabled.")
        else:
            print("[Brain] SHOPEE_COMMENT_MODE=openapi thiếu thông tin trong .env — tạm chạy mock.")
    elif COMMENT_MODE == "playwright":
        live_url = os.getenv("SHOPEE_LIVE_URL", "https://banhang.shopee.vn/")
        reader = ShopeePlaywrightReader(live_url)
        tasks.append(
            asyncio.create_task(
                reader.run(
                    lambda u, t, ts: _enqueue_comment(u, t, created_at=ts),
                    on_alert=_reader_alert,
                )
            )
        )
    yield
    if _tiktok_reader is not None:
        await _tiktok_reader.stop()
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


app = FastAPI(title="Shopee AI Live - Brain & Dashboard", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://127.0.0.1:8090",
        "http://localhost:8090",
    ],
    allow_origin_regex=r"^chrome-extension://.*$",
    allow_credentials=False,
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)


class CommentInput(BaseModel):
    user: str = "Khách test"
    text: str
    interrupt: bool = False


class IdleToggle(BaseModel):
    enabled: bool


class SpeakInput(BaseModel):
    text: str
    interrupt: bool = False


class SingInput(BaseModel):
    song_name: str = ""
    interrupt: bool = False


class VoiceSelectInput(BaseModel):
    voice: str
    mode: str = "preset"


class VoicePreviewInput(BaseModel):
    voice: str = ""
    mode: str = "preset"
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


class VoiceProviderConfigInput(BaseModel):
    provider: str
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


class McpConfigInput(BaseModel):
    enabled: bool = True
    token: str = ""
    clear_token: bool = False


class ElevenLabsConfigInput(BaseModel):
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


class ElevenLabsListInput(BaseModel):
    api_key: str = ""


class DirectorConfigInput(BaseModel):
    auto_director_enabled: bool = True
    director_source: str | None = None
    song_gift_enabled: bool | None = None
    idle_pause_sec: float = 4.0
    director_hint: str = ""
    regenerate_now: bool = False


class WebDirectorResultInput(BaseModel):
    job_id: str
    raw_text: str = ""
    provider: str = "web_ai"
    error: str = ""


class PinSkuInput(BaseModel):
    sku: str = ""


class OverlayConfigInput(BaseModel):
    show_card: bool = True
    show_subtitle: bool = True
    show_ticker: bool = True
    ticker_text: str = ""


class ComplianceConfigInput(BaseModel):
    enabled: bool = True
    platform: str = "shopee"
    custom_rules: list[dict[str, str]] | None = None


class ComplianceTestInput(BaseModel):
    text: str


class SheetSyncInput(BaseModel):
    sheet_url: str = ""
    replace: bool = True


class FaqSheetSyncInput(BaseModel):
    sheet_url: str = ""
    replace: bool = False


class SpeechTuningInput(BaseModel):
    sentence_chunking_enabled: bool = True
    user_memory_enabled: bool = True


class TikTokConnectInput(BaseModel):
    username: str
    welcome_enabled: bool = False


class ShopeeBagItemInput(BaseModel):
    name: str
    shopee_item_id: str = ""
    price: int = 0
    promo_price: int = 0
    sale_pct: str = ""
    promo_label: str = ""
    promo_end_ts: int = 0
    stock_qty: int | None = None
    stock: str = "còn hàng"
    is_pinned: bool = False
    cover_url: str = ""
    models: list[dict[str, Any]] = []


class ShopeeBagSyncInput(BaseModel):
    items: list[ShopeeBagItemInput] = []
    vouchers: list[dict[str, Any]] = []
    source: str = "shopee_chrome"
    auto_pin: bool = True


class ShopeeApiConfigInput(BaseModel):
    partner_id: str = ""
    partner_key: str = ""
    shop_id: str = ""
    session_id: str = ""
    access_token: str = ""
    refresh_token: str = ""
    redirect_url: str = "http://127.0.0.1:8090/api/shopee/oauth-callback"
    auto_sync_enabled: bool = False
    sync_interval_sec: int = 150
    clear_secrets: bool = False


class FlashSaleInput(BaseModel):
    active: bool = True
    duration_sec: int = 300
    label: str = "FLASH SALE"
    sku: str = ""


class AvatarActivateInput(BaseModel):
    avatar_id: str


class WatchdogConfigInput(BaseModel):
    gpu_temp_limit: int = 82
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    clear_telegram: bool = False


class WatchdogToggleInput(BaseModel):
    enabled: bool


class BudgetUpdateInput(BaseModel):
    auto_fallback: bool = False
    llm_daily_limit: int = 0
    elevenlabs_daily_limit: int = 0


class ActionTriggerInput(BaseModel):
    audiotype: int = 0
    auto_gesture_enabled: bool | None = None


class AudioFxInput(BaseModel):
    loudnorm_enabled: bool = True
    dynamic_emotion_enabled: bool = True
    vieneu_emotion_cues: bool = True


class WebLookupConfigInput(BaseModel):
    enabled: bool = True


class WebLookupTestInput(BaseModel):
    query: str


class CatalogEnrichInput(BaseModel):
    download_covers: bool = True
    limit: int = 67
    force_refresh: bool = False


class SpotlightRequest(BaseModel):
    sku: str = ""
    url_or_query: str = ""
    interrupt: bool = True
    force_refresh: bool = False


class MotionPoolUpdateInput(BaseModel):
    auto_cycle: bool | None = None
    enabled_ids: list[str] | None = None
    next_clip: str = ""


class FaqInput(BaseModel):
    id: str | None = None
    keywords: list[str]
    answer: str


class CatalogInput(BaseModel):
    code: str
    name: str
    price: int = 0
    promo_price: int = 0
    unit: str = "sản phẩm"
    stock: str = "còn hàng"
    aliases: list[str] | str = []
    highlight: str = ""
    note: str = ""


class TeachInput(BaseModel):
    question: str
    keywords: list[str]
    answer: str


class LlmConfigInput(BaseModel):
    llm_provider: str = "none"
    llm_api_key: str = ""
    clear_primary_key: bool = False
    llm_model: str = ""
    llm_primary_timeout: float = 10.0
    fallback_provider: str = "none"
    fallback_api_key: str = ""
    clear_fallback_key: bool = False
    fallback_model: str = ""


class LlmTestInput(BaseModel):
    target: str = "primary"  # "primary" | "fallback" | "custom"
    provider: str = ""
    api_key: str = ""
    model: str = ""
    base_url: str = ""
    protocol: str = ""


class CustomProviderInput(BaseModel):
    id: str
    name: str = ""
    base_url: str
    protocol: str = "openai_chat"
    api_key: str = ""
    clear_api_key: bool = False
    models: list[str] | str = []


class FetchModelsInput(BaseModel):
    provider_id: str = ""
    base_url: str
    protocol: str = "openai_chat"
    api_key: str = ""


@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/overlay")
def overlay_page():
    return FileResponse(STATIC_DIR / "overlay.html")


@app.get("/covers/{sku}")
def get_cover_image(sku: str):
    path = _find_cover_path(sku)
    if path is None:
        raise HTTPException(status_code=404, detail="Chưa có ảnh bìa cho mã sách này")
    return FileResponse(path)


@app.get("/api/overlay-state")
def get_overlay_state() -> dict[str, Any]:
    now = time.time()
    pinned_sku = str(_state.get("pinned_sku", "") or "").strip().upper()
    active_sku = ""
    is_pinned = False
    if pinned_sku and qa_engine._find_product_by_sku(pinned_sku):
        active_sku = pinned_sku
        is_pinned = True
    elif _state.get("overlay_active_sku") and now < float(_state.get("overlay_sku_expires_at") or 0.0):
        active_sku = str(_state["overlay_active_sku"]).upper()

    product_data: dict[str, Any] | None = None
    if active_sku:
        item = qa_engine._find_product_by_sku(active_sku)
        if item is not None:
            product_data = dict(item)
            product_data["cover_url"] = f"/covers/{item['code']}" if _find_cover_path(item["code"]) else ""
    elif _state.get("overlay_book_override") and now < float(_state.get("overlay_book_override_expires_at") or 0.0):
        product_data = dict(_state["overlay_book_override"])
        active_sku = str(product_data.get("code") or "WEB")

    subtitle = None
    if _state.get("overlay_subtitle_text") and now < float(_state.get("overlay_subtitle_expires_at") or 0.0):
        subtitle = {
            "text": _state["overlay_subtitle_text"],
            "user": _state["overlay_subtitle_user"],
        }

    return {
        "pinned": is_pinned,
        "active_sku": active_sku,
        "product": product_data,
        "subtitle": subtitle,
        "flash_sale": _flash_sale_snapshot(),
        "config": {
            **dict(_state.get("overlay") or _DEFAULT_OVERLAY),
            "platform": qa_engine.compliance.get("platform", "shopee"),
        },
        "covers_folder": str(COVERS_DIR),
    }


@app.post("/api/covers/{sku}")
async def upload_cover(sku: str, file: UploadFile = File(...)) -> dict[str, Any]:
    item = qa_engine._find_product_by_sku(sku)
    if item is None:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy mã sách '{sku}'")
    code = item["code"]
    safe_orig = Path(file.filename or "").name.strip()
    ext = Path(safe_orig).suffix.lower()
    if ext not in _COVER_EXTS:
        raise HTTPException(status_code=400, detail="Chỉ hỗ trợ ảnh .jpg, .jpeg, .png, .webp")
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="File ảnh trống")

    COVERS_DIR.mkdir(parents=True, exist_ok=True)
    # Remove any previous cover extension for this SKU
    for old_ext in _COVER_EXTS:
        old_p = COVERS_DIR / f"{code}{old_ext}"
        if old_p.is_file():
            old_p.unlink(missing_ok=True)

    dest = COVERS_DIR / f"{code}.jpg"
    tmp_in = COVERS_DIR / f"._tmp_{code}{ext}"
    tmp_out = COVERS_DIR / f"._tmp_{code}.out.jpg"
    tmp_in.write_bytes(raw)
    resized = False
    try:
        proc = subprocess.run(
            [
                "ffmpeg", "-y", "-v", "error", "-i", str(tmp_in),
                "-vf", "scale=400:560:force_original_aspect_ratio=increase,crop=400:560",
                "-q:v", "3", str(tmp_out),
            ],
            capture_output=True,
            timeout=15,
        )
        if proc.returncode == 0 and tmp_out.exists() and tmp_out.stat().st_size > 0:
            os.replace(tmp_out, dest)
            resized = True
    except Exception:
        resized = False
    finally:
        tmp_in.unlink(missing_ok=True)
        tmp_out.unlink(missing_ok=True)

    if not resized:
        # Fallback for tiny synthetic unit-test images or missing ffmpeg
        dest = COVERS_DIR / f"{code}{ext}"
        dest.write_bytes(raw)

    return {"ok": True, "sku": code, "cover_url": f"/covers/{code}?t={int(time.time())}", "resized": resized}


@app.delete("/api/covers/{sku}")
def delete_cover(sku: str) -> dict[str, Any]:
    path = _find_cover_path(sku)
    if path is None:
        raise HTTPException(status_code=404, detail="Không có ảnh bìa để xóa")
    path.unlink(missing_ok=True)
    return {"ok": True, "sku": sku.upper()}


@app.post("/api/flash-sale")
def update_flash_sale(req: FlashSaleInput) -> dict[str, Any]:
    if req.active:
        dur = max(30, min(7200, int(req.duration_sec or 300)))
        _state["flash_sale"] = {
            "active": True,
            "label": (req.label or "FLASH SALE").strip()[:28] or "FLASH SALE",
            "duration_sec": dur,
            "ends_at": time.time() + dur,
        }
        if req.sku.strip():
            item = qa_engine._find_product_by_sku(req.sku)
            if item is not None:
                _state["pinned_sku"] = item["code"]
                _state["overlay_active_sku"] = item["code"]
                _state["overlay_sku_expires_at"] = time.time() + dur
                _save_studio_state()
    else:
        _state["flash_sale"] = {
            "active": False,
            "label": (req.label or "FLASH SALE").strip()[:28] or "FLASH SALE",
            "duration_sec": int(req.duration_sec or 300),
            "ends_at": 0.0,
        }
    return {"ok": True, "flash_sale": _flash_sale_snapshot()}


@app.post("/api/speech-tuning")
def save_speech_tuning(req: SpeechTuningInput) -> dict[str, Any]:
    _state["sentence_chunking_enabled"] = bool(req.sentence_chunking_enabled)
    _state["user_memory_enabled"] = bool(req.user_memory_enabled)
    qa_engine.user_memory_enabled = _state["user_memory_enabled"]
    _save_studio_state()
    return {
        "ok": True,
        "sentence_chunking_enabled": _state["sentence_chunking_enabled"],
        "user_memory_enabled": _state["user_memory_enabled"],
    }


@app.get("/api/live-readers")
def get_live_readers() -> dict[str, Any]:
    return {
        "tiktok": _tiktok_reader.status() if _tiktok_reader is not None else {
            "running": False, "connected": False, "username": "", "welcome_enabled": False,
            "comments_received": 0, "joins_received": 0, "last_error": "",
        },
        "shopee_extension": {
            "path": str(SHOPEE_EXT_DIR),
            "installed_files_ok": (SHOPEE_EXT_DIR / "manifest.json").is_file(),
        },
    }


@app.post("/api/tiktok/connect")
async def connect_tiktok(req: TikTokConnectInput) -> dict[str, Any]:
    global _tiktok_reader
    uname = (req.username or "").strip().lstrip("@")
    if not uname:
        raise HTTPException(status_code=400, detail="Chưa nhập @username kênh TikTok")
    if DRY_RUN:
        return {"ok": True, "dry_run": True, "tiktok": {"running": True, "connected": False, "username": uname, "welcome_enabled": req.welcome_enabled}}

    if _tiktok_reader is not None:
        await _tiktok_reader.stop()
    reader = TikTokLiveReader(uname, welcome_enabled=req.welcome_enabled)
    _tiktok_reader = reader

    async def _welcome(user_name: str) -> None:
        await _push_to_livetalking(f"Chào {user_name} ghé phiên live Alpha Books nha, cần tìm sách gì cứ bình luận giúp em ạ!", interrupt=False, user="Chào đón")

    try:
        await reader.start(
            on_comment=lambda u, t, ts: _enqueue_comment(u, t, created_at=ts),
            on_welcome=_welcome,
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return {"ok": True, "tiktok": reader.status()}


@app.post("/api/tiktok/disconnect")
async def disconnect_tiktok() -> dict[str, Any]:
    global _tiktok_reader
    if _tiktok_reader is not None:
        await _tiktok_reader.stop()
    return {"ok": True, "tiktok": _tiktok_reader.status() if _tiktok_reader else {"running": False, "connected": False}}


@app.post("/api/shopee/sync-bag")
def sync_shopee_bag(req: ShopeeBagSyncInput) -> dict[str, Any]:
    raw_items = [it.model_dump() for it in req.items if (it.name or "").strip()]
    if not raw_items:
        raise HTTPException(status_code=400, detail="Không có sản phẩm nào trong giỏ Live gửi lên")
    stats = qa_engine.merge_shopee_items(raw_items, source=(req.source or "shopee_chrome"), vouchers=req.vouchers or None)
    _shopee_sync_state.update({
        "last_sync_at": stats["synced_at"],
        "source": req.source or "shopee_chrome",
        "matched": stats["matched"],
        "added": stats["added"],
        "out_of_stock": stats["out_of_stock"],
        "total_bag_items": len(raw_items),
        "pinned_code": stats["pinned_code"],
        "vouchers_count": len(req.vouchers or []),
        "last_error": "",
    })
    if req.auto_pin and stats.get("pinned_code"):
        _state["pinned_sku"] = stats["pinned_code"]
        _save_studio_state()
    return {"ok": True, "source": req.source or "shopee_chrome", **stats}


@app.get("/api/shopee/config")
def get_shopee_config() -> dict[str, Any]:
    cfg = _load_shopee_api_cfg()
    return {
        "partner_id": cfg.get("partner_id", ""),
        "has_partner_key": bool(cfg.get("partner_key")),
        "partner_key_masked": _mask_key(cfg.get("partner_key", "")),
        "shop_id": cfg.get("shop_id", ""),
        "session_id": cfg.get("session_id", ""),
        "has_tokens": bool(cfg.get("access_token") or cfg.get("refresh_token")),
        "token_expires_at": float(cfg.get("expires_at", 0.0) or 0.0),
        "redirect_url": cfg.get("redirect_url") or "http://127.0.0.1:8090/api/shopee/oauth-callback",
        "auto_sync_enabled": bool(_state.get("shopee_auto_sync_enabled", False)),
        "sync_interval_sec": int(_state.get("shopee_sync_interval_sec", 150) or 150),
        "sync_status": dict(_shopee_sync_state),
    }


@app.post("/api/shopee/config")
def save_shopee_config(req: ShopeeApiConfigInput) -> dict[str, Any]:
    cur = _load_shopee_api_cfg()
    if req.clear_secrets:
        cur["partner_key"] = ""
        cur["access_token"] = ""
        cur["refresh_token"] = ""
        cur["expires_at"] = 0.0
    else:
        if req.partner_key.strip():
            cur["partner_key"] = req.partner_key.strip()
        if req.access_token.strip():
            cur["access_token"] = req.access_token.strip()
        if req.refresh_token.strip():
            cur["refresh_token"] = req.refresh_token.strip()
    cur["partner_id"] = req.partner_id.strip()
    cur["shop_id"] = req.shop_id.strip()
    cur["session_id"] = req.session_id.strip()
    cur["redirect_url"] = (req.redirect_url or "http://127.0.0.1:8090/api/shopee/oauth-callback").strip()
    _save_shopee_api_cfg(cur)

    _state["shopee_auto_sync_enabled"] = bool(req.auto_sync_enabled)
    _state["shopee_sync_interval_sec"] = max(60, min(900, int(req.sync_interval_sec or 150)))
    _state["shopee_session_id"] = cur["session_id"]
    _save_studio_state()
    return {"ok": True, **get_shopee_config()}


@app.post("/api/shopee/auth-url")
def build_shopee_auth_url() -> dict[str, Any]:
    cfg = _load_shopee_api_cfg()
    client = ShopeeShopClient(partner_id=cfg.get("partner_id", ""), partner_key=cfg.get("partner_key", ""))
    try:
        url = client.build_auth_url(cfg.get("redirect_url") or "http://127.0.0.1:8090/api/shopee/oauth-callback")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "auth_url": url}


@app.get("/api/shopee/oauth-callback")
async def shopee_oauth_callback(code: str = "", shop_id: str = "") -> HTMLResponse:
    if not code.strip():
        return HTMLResponse("<h3>Thiếu mã code ủy quyền từ Shopee.</h3>", status_code=400)
    cfg = _load_shopee_api_cfg()
    sid = shop_id.strip() or cfg.get("shop_id", "")
    client = ShopeeShopClient(partner_id=cfg.get("partner_id", ""), partner_key=cfg.get("partner_key", ""), shop_id=sid)
    try:
        tok = await client.exchange_code(code.strip(), shop_id=sid)
        cfg.update(tok)
        _save_shopee_api_cfg(cfg)
        return HTMLResponse(
            "<div style='font-family:Segoe UI,sans-serif;padding:28px;max-width:480px;margin:40px auto;background:#10131a;color:#f1f5f9;border-radius:14px;border:1px solid #86efac'>"
            "<h2 style='color:#86efac;margin-top:0'>Kết nối gian hàng Shopee thành công!</h2>"
            f"<p>Đã lưu token ủy quyền cho <b>Shop ID: {tok['shop_id']}</b>. Bạn có thể đóng tab này và quay lại Web Điều Khiển bấm <b>Đồng bộ API ngay</b>.</p>"
            "</div>"
        )
    except Exception as exc:
        return HTMLResponse(f"<h3>Lỗi lấy token Shopee: {exc}</h3>", status_code=502)


@app.post("/api/shopee/sync-api")
async def trigger_shopee_api_sync() -> dict[str, Any]:
    try:
        return await _run_shopee_api_sync()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        _shopee_sync_state["last_error"] = str(exc)[:180]
        raise HTTPException(status_code=502, detail=f"Lỗi đồng bộ Shopee Open API: {exc}") from exc


@app.get("/api/avatars")
def list_avatars() -> dict[str, Any]:
    return {
        "active": _read_active_avatar_id(),
        "items": _list_avatars(),
        "build": dict(_avatar_build_state),
    }


@app.get("/api/avatars/{avatar_id}/thumb")
def get_avatar_thumb(avatar_id: str):
    if not _AVATAR_ID_RE.match(avatar_id):
        raise HTTPException(status_code=400, detail="Mã avatar không hợp lệ")
    frames_dir = (AVATARS_DIR / avatar_id / "full_imgs").resolve()
    if not frames_dir.is_dir():
        raise HTTPException(status_code=404, detail="Không tìm thấy avatar")
    first = next(iter(sorted(frames_dir.glob("*.png"))), None)
    if first is None:
        raise HTTPException(status_code=404, detail="Avatar chưa có frame ảnh")
    return FileResponse(first)


@app.post("/api/avatars/activate")
def activate_avatar(req: AvatarActivateInput) -> dict[str, Any]:
    aid = (req.avatar_id or "").strip().lower()
    if not _AVATAR_ID_RE.match(aid):
        raise HTTPException(status_code=400, detail="Mã avatar chỉ gồm chữ thường, số, gạch ngang/dưới (2-32 ký tự)")
    if not (AVATARS_DIR / aid / "full_imgs").is_dir():
        raise HTTPException(status_code=404, detail=f"Không tìm thấy dữ liệu avatar '{aid}'")
    _write_active_avatar_id(aid)
    if not DRY_RUN:
        _restart_livetalking_bg()
    return {"ok": True, "avatar_id": aid, "restarting": not DRY_RUN}


@app.post("/api/avatars/upload")
async def upload_avatar_video(file: UploadFile = File(...), avatar_id: str = Form(...)) -> dict[str, Any]:
    aid = (avatar_id or "").strip().lower()
    if not _AVATAR_ID_RE.match(aid):
        raise HTTPException(status_code=400, detail="Tên dáng MC chỉ gồm chữ thường, số, '-', '_' (ví dụ: mc_ao_trang)")
    if _avatar_build_state.get("status") == "building":
        raise HTTPException(status_code=409, detail="Đang xử lý 1 dáng MC khác, vui lòng chờ xong")
    safe_name = Path(file.filename or "").name
    if Path(safe_name).suffix.lower() not in (".mp4", ".mov", ".webm", ".mkv"):
        raise HTTPException(status_code=400, detail="Chỉ hỗ trợ file video .mp4, .mov, .webm, .mkv")
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="File video trống")

    HOST_VIDEO_DIR.mkdir(parents=True, exist_ok=True)
    video_path = HOST_VIDEO_DIR / f"{aid}{Path(safe_name).suffix.lower()}"
    video_path.write_bytes(raw)
    if DRY_RUN:
        return {"ok": True, "dry_run": True, "avatar_id": aid, "video": video_path.name}

    script_path = ROOT_DIR / "scripts" / "rebuild-avatar.ps1"
    _avatar_build_state.update({"status": "building", "avatar_id": aid, "message": "Đang tách khung hình & pre-bake MuseTalk..."})

    async def _run_bake() -> None:
        try:
            proc = await asyncio.to_thread(
                subprocess.run,
                ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script_path), "-Video", str(video_path), "-AvatarId", aid, "-MaxSeconds", "12"],
                capture_output=True,
                text=True,
                timeout=300,
                cwd=str(ROOT_DIR),
            )
            if proc.returncode == 0:
                _avatar_build_state.update({"status": "done", "avatar_id": aid, "message": f"Đã tạo xong dáng '{aid}'! Bấm Đổi dáng MC để áp dụng."})
            else:
                tail = (proc.stderr or proc.stdout or "")[-220:]
                _avatar_build_state.update({"status": "error", "avatar_id": aid, "message": f"Lỗi pre-bake: {tail}"})
        except Exception as exc:
            _avatar_build_state.update({"status": "error", "avatar_id": aid, "message": str(exc)})

    asyncio.create_task(_run_bake())
    return {"ok": True, "avatar_id": aid, "status": "building"}


@app.get("/api/watchdog")
def get_watchdog() -> dict[str, Any]:
    return _get_watchdog_status()


@app.post("/api/watchdog/config")
def save_watchdog_config(req: WatchdogConfigInput) -> dict[str, Any]:
    global notifier
    limit = max(65, min(92, int(req.gpu_temp_limit or 82)))
    updates: dict[str, str] = {"WATCHDOG_GPU_TEMP_LIMIT": str(limit)}
    if req.clear_telegram:
        updates["TELEGRAM_BOT_TOKEN"] = ""
        updates["TELEGRAM_CHAT_ID"] = ""
    else:
        if req.telegram_bot_token.strip():
            updates["TELEGRAM_BOT_TOKEN"] = req.telegram_bot_token.strip()
        if req.telegram_chat_id.strip():
            updates["TELEGRAM_CHAT_ID"] = req.telegram_chat_id.strip()
    if not (DRY_RUN and ENV_PATH.resolve() == (ROOT_DIR / ".env").resolve()):
        _save_env_updates(ENV_PATH, updates)
    for k, v in updates.items():
        os.environ[k] = v
    notifier = TelegramNotifier(
        bot_token=os.getenv("TELEGRAM_BOT_TOKEN", ""),
        chat_id=os.getenv("TELEGRAM_CHAT_ID", ""),
    )
    return {"ok": True, **_get_watchdog_status()}


@app.post("/api/watchdog/toggle")
def toggle_watchdog(req: WatchdogToggleInput) -> dict[str, Any]:
    if DRY_RUN:
        return {"ok": True, "dry_run": True, "running": req.enabled, "pid": 0}
    cur_pid = _read_watchdog_pid()
    if not req.enabled:
        if cur_pid and _is_pid_running(cur_pid):
            subprocess.run(["taskkill", "/F", "/PID", str(cur_pid)], capture_output=True)
        WATCHDOG_PID_FILE.unlink(missing_ok=True)
        return {"ok": True, **_get_watchdog_status()}

    if cur_pid and _is_pid_running(cur_pid):
        return {"ok": True, **_get_watchdog_status()}

    py_exe = ROOT_DIR / "brain" / ".venv" / "Scripts" / "python.exe"
    wd_script = ROOT_DIR / "brain" / "watchdog.py"
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
    proc = subprocess.Popen(
        [str(py_exe), str(wd_script), "--interval", "30"],
        cwd=str(ROOT_DIR),
        creationflags=flags,
        close_fds=True,
    )
    WATCHDOG_PID_FILE.parent.mkdir(parents=True, exist_ok=True)
    WATCHDOG_PID_FILE.write_text(str(proc.pid), encoding="utf-8")
    return {"ok": True, "running": True, "pid": proc.pid, **_get_watchdog_status()}


@app.post("/api/watchdog/test-telegram")
def test_telegram_alert() -> dict[str, Any]:
    if not notifier.enabled:
        return {"ok": False, "detail": "Chưa cấu hình Telegram Bot Token hoặc Chat ID"}
    if DRY_RUN:
        return {"ok": True, "dry_run": True, "detail": "dry_run"}
    # Bypass cooldown for explicit user test button
    notifier._last_sent.pop("ui_test", None)
    ok = notifier.send("ui_test", "[Alpha Books AI Live] Tin nhắn kiểm tra từ bảng điều khiển — hệ thống hoạt động tốt!")
    return {"ok": ok, "detail": "Đã gửi tin test lên Telegram!" if ok else "Gửi thất bại — kiểm tra lại Bot Token / Chat ID"}


@app.get("/api/budget")
async def get_budget_overview() -> dict[str, Any]:
    llm_u = qa_engine.get_llm_usage()
    tts_u: dict[str, Any] = {"elevenlabs_chars": 0, "elevenlabs_requests": 0, "vieneu_requests": 0, "budget_exceeded": False, "online": False}
    if not DRY_RUN:
        try:
            async with httpx.AsyncClient(timeout=3.0) as client:
                res = await client.get(f"{TTS_URL}/usage")
                if res.status_code == 200:
                    data = res.json()
                    tts_u = {**data, "online": True}
        except Exception:
            pass
    est_usd = round((llm_u.get("total_calls", 0) * 0.0002) + ((tts_u.get("elevenlabs_chars", 0) / 1000.0) * 0.15), 4)
    return {
        "date": time.strftime("%Y-%m-%d"),
        "budget": dict(_state.get("budget") or {"auto_fallback": False, "llm_daily_limit": 0, "elevenlabs_daily_limit": 0}),
        "llm": llm_u,
        "tts": tts_u,
        "est_cost_usd": est_usd,
        "est_cost_vnd": int(round(est_usd * 25400)),
    }


@app.post("/api/budget")
async def save_budget_settings(req: BudgetUpdateInput) -> dict[str, Any]:
    b = {
        "auto_fallback": bool(req.auto_fallback),
        "llm_daily_limit": max(0, int(req.llm_daily_limit or 0)),
        "elevenlabs_daily_limit": max(0, int(req.elevenlabs_daily_limit or 0)),
    }
    _state["budget"] = b
    qa_engine.budget = {"auto_fallback": b["auto_fallback"], "llm_daily_limit": b["llm_daily_limit"]}
    _save_studio_state()
    tts_synced = False
    if not DRY_RUN:
        try:
            async with httpx.AsyncClient(timeout=4.0) as client:
                res = await client.post(
                    f"{TTS_URL}/budget",
                    json={"auto_fallback": b["auto_fallback"], "elevenlabs_daily_limit": b["elevenlabs_daily_limit"]},
                )
                tts_synced = res.status_code == 200
        except Exception:
            tts_synced = False
    return {"ok": True, "budget": b, "tts_synced": tts_synced}


@app.get("/api/backup/export")
def export_backup_zip() -> Response:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for fn in _BACKUP_JSON_FILES:
            p = qa_engine.data_dir / fn
            if p.is_file():
                zf.write(p, arcname=f"data/{fn}")
        if STUDIO_STATE_PATH.is_file() and STUDIO_STATE_PATH.parent != qa_engine.data_dir:
            zf.write(STUDIO_STATE_PATH, arcname="data/studio_state.json")
        if COVERS_DIR.exists():
            for img in sorted(COVERS_DIR.iterdir()):
                if img.is_file() and img.suffix.lower() in _COVER_EXTS:
                    zf.write(img, arcname=f"covers/{img.name}")
    fname = f"alpha_books_backup_{time.strftime('%Y%m%d_%H%M')}.zip"
    return Response(
        content=buf.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@app.post("/api/backup/restore")
async def restore_backup_zip(file: UploadFile = File(...)) -> dict[str, Any]:
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="File sao lưu trống")
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw), "r")
    except zipfile.BadZipFile as exc:
        raise HTTPException(status_code=400, detail="File không phải định dạng .zip hợp lệ") from exc

    restored: list[str] = []
    with zf:
        for info in zf.infolist():
            name = info.filename.replace("\\", "/")
            if info.is_dir() or name.startswith("/") or ".." in name.split("/") or ":" in name:
                continue
            if name.startswith("data/") and Path(name).name in _BACKUP_JSON_FILES:
                fn = Path(name).name
                content = zf.read(info)
                # Validate valid JSON before writing
                json.loads(content.decode("utf-8"))
                target = STUDIO_STATE_PATH if fn == "studio_state.json" else (qa_engine.data_dir / fn)
                target.parent.mkdir(parents=True, exist_ok=True)
                tmp = target.with_suffix(target.suffix + ".tmp")
                tmp.write_bytes(content)
                os.replace(tmp, target)
                restored.append(f"data/{fn}")
            elif name.startswith("covers/") and Path(name).suffix.lower() in _COVER_EXTS:
                fn = Path(name).name
                COVERS_DIR.mkdir(parents=True, exist_ok=True)
                dest = (COVERS_DIR / fn).resolve()
                if dest.parent == COVERS_DIR.resolve():
                    dest.write_bytes(zf.read(info))
                    restored.append(f"covers/{fn}")

    if not restored:
        raise HTTPException(status_code=400, detail="Không tìm thấy dữ liệu hợp lệ trong file sao lưu")
    qa_engine.reload_data()
    _load_studio_state()
    return {"ok": True, "restored": restored, "count": len(restored)}


@app.get("/api/actions")
def list_actions() -> dict[str, Any]:
    return {
        "actions": list(_GESTURE_DEFS),
        "active_audiotype": int(_state.get("active_audiotype", 0)),
        "auto_gesture_enabled": bool(_state.get("auto_gesture_enabled", True)),
    }


def _read_motion_pool_file() -> dict[str, Any]:
    if not MOTION_POOL_JSON.is_file():
        return {"auto_cycle": True, "clips": []}
    try:
        return json.loads(MOTION_POOL_JSON.read_text(encoding="utf-8"))
    except Exception:
        return {"auto_cycle": True, "clips": []}


def _write_motion_pool_file(auto_cycle: bool | None = None, enabled_ids: list[str] | None = None) -> None:
    cfg = _read_motion_pool_file()
    if auto_cycle is not None:
        cfg["auto_cycle"] = bool(auto_cycle)
    if enabled_ids is not None:
        enabled_set = set(enabled_ids)
        for c in cfg.get("clips", []):
            c["enabled"] = str(c.get("id", "")) in enabled_set
    MOTION_POOL_JSON.parent.mkdir(parents=True, exist_ok=True)
    tmp = MOTION_POOL_JSON.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, MOTION_POOL_JSON)


@app.get("/api/motion-pool")
async def get_motion_pool_proxy() -> dict[str, Any]:
    if DRY_RUN:
        cfg = _read_motion_pool_file()
        clips = cfg.get("clips", [])
        return {
            "ok": True,
            "auto_cycle": bool(cfg.get("auto_cycle", True)),
            "current_clip_id": clips[0]["id"] if clips else "shop_host_active",
            "loaded_count": len(clips),
            "enabled_count": sum(1 for c in clips if c.get("enabled", True)),
            "clip_switches": 0,
            "clips": [{**c, "playing": i == 0, "thumb_url": f"/api/avatars/{c['id']}/thumb"} for i, c in enumerate(clips)],
        }
    try:
        async with httpx.AsyncClient(timeout=4.0) as client:
            res = await client.get(f"{LIVETALKING_URL}/api/motion_pool", params={"sessionid": "0"})
            if res.status_code == 200:
                payload = res.json()
                if payload.get("code") == 0 and isinstance(payload.get("data"), dict):
                    return {"ok": True, **payload["data"]}
    except Exception as exc:
        return {"ok": False, "error": str(exc), "clips": _read_motion_pool_file().get("clips", [])}
    return {"ok": False, "clips": _read_motion_pool_file().get("clips", [])}


@app.post("/api/motion-pool")
async def update_motion_pool_proxy(req: MotionPoolUpdateInput) -> dict[str, Any]:
    if not (DRY_RUN and MOTION_POOL_JSON.resolve() == (ROOT_DIR / "livetalking" / "motion_pool.json").resolve()):
        if req.auto_cycle is not None or req.enabled_ids is not None:
            _write_motion_pool_file(auto_cycle=req.auto_cycle, enabled_ids=req.enabled_ids)
    if DRY_RUN:
        return {
            "ok": True,
            "dry_run": True,
            "auto_cycle": req.auto_cycle if req.auto_cycle is not None else True,
            "enabled_ids": req.enabled_ids,
            "next_clip": req.next_clip,
        }
    body: dict[str, Any] = {"sessionid": "0"}
    if req.auto_cycle is not None:
        body["auto_cycle"] = bool(req.auto_cycle)
    if req.enabled_ids is not None:
        body["enabled_ids"] = list(req.enabled_ids)
    if req.next_clip.strip():
        body["next_clip"] = req.next_clip.strip()
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            res = await client.post(f"{LIVETALKING_URL}/api/motion_pool", json=body)
            res.raise_for_status()
            data = res.json().get("data") or {}
            return {"ok": True, **data}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Không cập nhật được Kho chuyển động: {exc}") from exc


@app.post("/api/actions/trigger")
async def trigger_action(req: ActionTriggerInput) -> dict[str, Any]:
    if req.auto_gesture_enabled is not None:
        _state["auto_gesture_enabled"] = bool(req.auto_gesture_enabled)
        _save_studio_state()
    ok, detail = await _set_avatar_gesture(req.audiotype)
    return {
        "ok": ok,
        "detail": detail,
        "active_audiotype": int(_state.get("active_audiotype", 0)),
        "auto_gesture_enabled": bool(_state.get("auto_gesture_enabled", True)),
    }


@app.get("/api/audio-fx")
async def get_audio_fx_proxy() -> dict[str, Any]:
    if DRY_RUN:
        return {
            "loudnorm_enabled": True,
            "dynamic_emotion_enabled": True,
            "vieneu_emotion_cues": True,
            "current_tone": "shopee_mc",
            "available_tones": ["shopee_mc", "expert", "genz", "sing"],
        }
    try:
        async with httpx.AsyncClient(timeout=4.0) as client:
            res = await client.get(f"{TTS_URL}/audio-fx")
            res.raise_for_status()
            return res.json()
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Không kết nối được TTS (:8080/audio-fx): {exc}") from exc


@app.post("/api/audio-fx")
async def save_audio_fx_proxy(req: AudioFxInput) -> dict[str, Any]:
    if DRY_RUN:
        return {"ok": True, "dry_run": True, **req.model_dump()}
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            res = await client.post(f"{TTS_URL}/audio-fx", json=req.model_dump())
            res.raise_for_status()
            return res.json()
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Lỗi lưu cài đặt âm thanh/cảm xúc: {exc}") from exc


@app.post("/api/web-lookup/config")
def save_web_lookup_config(req: WebLookupConfigInput) -> dict[str, Any]:
    _state["web_lookup_enabled"] = bool(req.enabled)
    qa_engine.web_lookup_enabled = _state["web_lookup_enabled"]
    _save_studio_state()
    return {"ok": True, "web_lookup_enabled": _state["web_lookup_enabled"]}


@app.post("/api/web-lookup/test")
async def test_web_lookup(req: WebLookupTestInput) -> dict[str, Any]:
    q = (req.query or "").strip()
    if not q:
        raise HTTPException(status_code=400, detail="Nhập tên sách hoặc link shop.alphabooks.vn cần tra cứu")
    info = await qa_engine.lookup_alphabooks_web(q, timeout_sec=8.0, force_refresh=True)
    if not info:
        return {"ok": False, "error": "Không tìm thấy sách khớp trên shop.alphabooks.vn (hoặc link không hợp lệ)"}
    out = dict(info)
    out["body_chars"] = len(str(info.get("full_description") or ""))
    out["key_points_count"] = len(info.get("key_points") or [])
    return {"ok": True, "book": out}


@app.post("/api/spotlight/preview")
async def spotlight_preview(req: SpotlightRequest) -> dict[str, Any]:
    profile = await qa_engine.resolve_book_profile(
        sku=req.sku, url_or_query=req.url_or_query, force_refresh=req.force_refresh
    )
    if not profile:
        return {"ok": False, "error": "Không tìm thấy nội dung sách phù hợp trên kho hoặc shop.alphabooks.vn"}
    return {"ok": True, "book": profile}


@app.get("/api/spotlight/status")
def spotlight_status() -> dict[str, Any]:
    return dict(_spotlight_state)


@app.post("/api/spotlight/stop")
async def spotlight_stop() -> dict[str, Any]:
    global _spotlight_task
    _spotlight_state["run_id"] = int(_spotlight_state.get("run_id", 0)) + 1
    _spotlight_state["running"] = False
    if _spotlight_task and not _spotlight_task.done():
        _spotlight_task.cancel()
        _spotlight_task = None
    return {"ok": True, "status": dict(_spotlight_state)}


@app.post("/api/spotlight/start")
async def spotlight_start(req: SpotlightRequest) -> dict[str, Any]:
    global _spotlight_task
    if not (req.sku or req.url_or_query):
        raise HTTPException(status_code=400, detail="Chọn mã sách hoặc dán link shop.alphabooks.vn")
    if _spotlight_task and not _spotlight_task.done():
        _spotlight_task.cancel()
        _spotlight_task = None

    res = await qa_engine.generate_book_spotlight(
        sku=req.sku, url_or_query=req.url_or_query, force_refresh=req.force_refresh
    )
    if not res.get("ok"):
        return res

    book = res["book"]
    beats = res["beats"]
    provider = str(res.get("provider", "local_fallback"))
    new_run_id = int(_spotlight_state.get("run_id", 0)) + 1
    _spotlight_state.update({
        "running": True,
        "run_id": new_run_id,
        "book_name": str(book.get("name", "")),
        "sku": str(book.get("sku", "")),
        "beat_index": 0,
        "total_beats": len(beats),
        "stage": "starting",
        "interrupted_for_vip": False,
        "last_error": "",
        "beats_preview": [{"stage": b["stage"], "speech": b["speech"]} for b in beats],
    })
    if DRY_RUN:
        await _run_spotlight_beats(new_run_id, book, beats, provider=provider, interrupt_first=req.interrupt)
    else:
        _spotlight_task = asyncio.create_task(
            _run_spotlight_beats(new_run_id, book, beats, provider=provider, interrupt_first=req.interrupt)
        )
    return {
        "ok": True,
        "book": book,
        "beats": beats,
        "provider": provider,
        "latency_ms": res.get("latency_ms", 0.0),
        "status": dict(_spotlight_state),
    }


def _download_and_save_cover_sync(code: str, img_url: str) -> bool:
    try:
        with httpx.Client(follow_redirects=True, timeout=10.0) as client:
            res = client.get(img_url)
            if res.status_code != 200 or not res.content:
                return False
        COVERS_DIR.mkdir(parents=True, exist_ok=True)
        dest = COVERS_DIR / f"{code}.jpg"
        tmp_in = COVERS_DIR / f"._dl_{code}.bin"
        tmp_out = COVERS_DIR / f"._dl_{code}.jpg"
        tmp_in.write_bytes(res.content)
        try:
            proc = subprocess.run(
                [
                    "ffmpeg", "-y", "-v", "error", "-i", str(tmp_in),
                    "-vf", "scale=400:560:force_original_aspect_ratio=increase,crop=400:560",
                    "-q:v", "3", str(tmp_out),
                ],
                capture_output=True,
                timeout=15,
            )
            if proc.returncode == 0 and tmp_out.exists() and tmp_out.stat().st_size > 0:
                os.replace(tmp_out, dest)
                return True
        finally:
            tmp_in.unlink(missing_ok=True)
            tmp_out.unlink(missing_ok=True)
    except Exception:
        pass
    return False


@app.get("/api/catalog/enrich-status")
def get_enrich_status() -> dict[str, Any]:
    return dict(_enrich_state)


@app.post("/api/catalog/enrich-web")
async def start_catalog_enrich(req: CatalogEnrichInput) -> dict[str, Any]:
    if _enrich_state.get("running"):
        return {"ok": False, "error": "Đang chạy làm giàu dữ liệu rồi", **_enrich_state}
    targets = qa_engine.catalog[: max(1, min(200, int(req.limit or 67)))]
    if DRY_RUN:
        return {"ok": True, "dry_run": True, "total": len(targets)}
    _enrich_state.update({
        "running": True, "done": 0, "total": len(targets), "enriched": 0, "deep": 0, "covers": 0,
        "message": f"Đang đào hồ sơ sâu {len(targets)} đầu sách trên shop.alphabooks.vn...",
    })

    async def _worker() -> None:
        try:
            for idx, item in enumerate(targets, start=1):
                code = str(item.get("code", "")).upper()
                info = await qa_engine.enrich_catalog_item_from_web(item, force_refresh=bool(req.force_refresh))
                if info:
                    _enrich_state["enriched"] += 1
                    if item.get("full_description"):
                        _enrich_state["deep"] += 1
                    if req.download_covers and info.get("cover_url") and _find_cover_path(code) is None:
                        ok_cov = await asyncio.to_thread(_download_and_save_cover_sync, code, info["cover_url"])
                        if ok_cov:
                            _enrich_state["covers"] += 1
                _enrich_state["done"] = idx
                _enrich_state["message"] = (
                    f"Tiến độ {idx}/{len(targets)} · {_enrich_state['deep']} hồ sơ sâu · tải {_enrich_state['covers']} bìa"
                )
                await asyncio.sleep(0.25)
            _enrich_state["message"] = (
                f"Xong! Đã làm giàu {_enrich_state['enriched']}/{len(targets)} sách "
                f"({_enrich_state['deep']} hồ sơ sâu) và tải {_enrich_state['covers']} ảnh bìa chính hãng."
            )
        except Exception as exc:
            _enrich_state["message"] = f"Lỗi: {exc}"
        finally:
            _enrich_state["running"] = False

    asyncio.create_task(_worker())
    return {"ok": True, **_enrich_state}


@app.post("/api/overlay-config")
def save_overlay_config(req: OverlayConfigInput) -> dict[str, Any]:
    _state["overlay"] = {
        "show_card": bool(req.show_card),
        "show_subtitle": bool(req.show_subtitle),
        "show_ticker": bool(req.show_ticker),
        "ticker_text": (req.ticker_text or "").strip()[:240] or _DEFAULT_OVERLAY["ticker_text"],
    }
    _save_studio_state()
    return {"ok": True, "overlay": _state["overlay"]}


@app.post("/api/pin")
def pin_sku(req: PinSkuInput) -> dict[str, Any]:
    code = (req.sku or "").strip().upper()
    if code:
        item = qa_engine._find_product_by_sku(code)
        if item is None:
            raise HTTPException(status_code=404, detail=f"Không tìm thấy mã sách '{code}' trong kho")
        _state["pinned_sku"] = item["code"]
        _state["overlay_active_sku"] = item["code"]
        _state["overlay_sku_expires_at"] = time.time() + 3600.0
    else:
        _state["pinned_sku"] = ""
    _director_queue.clear()
    _save_studio_state()
    return {"ok": True, "pinned_sku": _state["pinned_sku"]}


@app.get("/api/compliance")
def get_compliance() -> dict[str, Any]:
    return qa_engine.get_compliance_config()


@app.post("/api/compliance")
def save_compliance(req: ComplianceConfigInput) -> dict[str, Any]:
    try:
        persist = not (DRY_RUN and (qa_engine.data_dir.resolve() == (ROOT_DIR / "data").resolve()))
        cfg = qa_engine.update_compliance_config(
            enabled=req.enabled,
            platform=req.platform,
            custom_rules=req.custom_rules,
            persist=persist,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, **cfg}


@app.post("/api/compliance/test")
def test_compliance(req: ComplianceTestInput) -> dict[str, Any]:
    cleaned, hits = qa_engine.sanitize_compliance(req.text or "")
    return {"original": req.text or "", "cleaned": cleaned, "hits": hits, "platform": qa_engine.compliance.get("platform", "shopee")}


@app.post("/api/catalog/sync-sheet")
async def sync_catalog_sheet(req: SheetSyncInput) -> dict[str, Any]:
    url = (req.sheet_url or _state.get("google_sheet_url") or DEFAULT_GOOGLE_SHEET_URL).strip()
    try:
        stats = await qa_engine.sync_catalog_from_google_sheet(url, replace=req.replace)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Lỗi đồng bộ Google Sheet: {exc}") from exc
    _state["google_sheet_url"] = url
    _save_studio_state()
    return {"ok": True, "sheet_url": url, **stats}


@app.get("/api/analytics")
def get_analytics() -> dict[str, Any]:
    c_turns = int(_analytics["comment_turns"])
    llm_rate = round((_analytics["llm_ok"] / c_turns) * 100, 1) if c_turns > 0 else 0.0
    avg_lat = round(_analytics["latency_sum_ms"] / _analytics["latency_count"], 1) if _analytics["latency_count"] > 0 else 0.0
    top_skus: list[dict[str, Any]] = []
    for code, count in sorted(_analytics["sku_counts"].items(), key=lambda kv: kv[1], reverse=True)[:8]:
        item = qa_engine._find_product_by_sku(code) or {}
        top_skus.append({
            "code": code,
            "name": item.get("name", code),
            "count": count,
            "promo_price": item.get("promo_price", 0),
            "voucher_price": item.get("voucher_price", 0),
        })
    return {
        "date": time.strftime("%Y-%m-%d"),
        "total_turns": _analytics["total_turns"],
        "total_comments": c_turns,
        "vip_comments": _analytics["vip_comments"],
        "llm_ok": _analytics["llm_ok"],
        "rule_ok": _analytics["rule_ok"],
        "llm_rate_pct": llm_rate,
        "fallback_count": _analytics["fallback_count"],
        "ignored_count": _analytics["ignored_count"],
        "price_guarded": _analytics["price_guarded_count"],
        "compliance_filtered": _analytics["compliance_filtered_count"],
        "avg_latency_ms": avg_lat,
        "top_skus": top_skus,
    }


@app.get("/api/analytics/export")
def export_analytics_csv() -> Response:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["Ngày", "Giờ", "Khách", "VIP", "Mã sách", "Lớp xử lý", "Hành động", "Độ trễ (ms)", "Khóa giá", "Từ cấm đã lọc", "Câu hỏi", "Câu MC trả lời"])
    p = _today_session_path()
    if p.exists():
        with p.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except Exception:
                    continue
                writer.writerow([
                    ev.get("date", ""),
                    ev.get("time", ""),
                    ev.get("user", ""),
                    "Có" if ev.get("vip") else "",
                    ev.get("sku", ""),
                    ev.get("layer", ""),
                    ev.get("action", ""),
                    ev.get("latency_ms", 0),
                    "Có" if ev.get("price_guarded") else "",
                    "; ".join(ev.get("compliance_hits") or []),
                    ev.get("question", ""),
                    ev.get("answer", ""),
                ])
    fname = f"alpha_books_live_{time.strftime('%Y%m%d')}.csv"
    return Response(
        content=buf.getvalue().encode("utf-8-sig"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@app.get("/api/ping")
def ping() -> dict[str, Any]:
    return {"status": "ok"}


@app.get("/api/system/hardware")
def get_system_hardware() -> dict[str, Any]:
    specs = detect_hardware(ROOT_DIR)
    profile = select_hardware_profile(specs)
    return {"ok": True, "specs": specs, "profile": profile}


@app.post("/api/system/hardware/apply")
def apply_system_hardware() -> dict[str, Any]:
    res = apply_hardware_profile(ROOT_DIR)
    return {"ok": True, **res}


@app.get("/api/status")
def status() -> dict[str, Any]:
    health = collect_health()
    # Mark brain itself online since this endpoint answered
    health["services"]["brain"]["ok"] = True
    return {
        **health,
        "config": {
            "llm_provider": qa_engine.llm_provider,
            "llm_enabled": qa_engine.primary_llm_enabled(),
            "llm_fallback_provider": qa_engine.fallback_provider,
            "llm_fallback_enabled": qa_engine.fallback_llm_enabled(),
            "retrieval_mode": qa_engine.retrieval_mode(),
            "prefix_cache_threshold": qa_engine.prefix_cache_threshold,
            "comment_mode": COMMENT_MODE,
            "telegram_enabled": notifier.enabled,
            "dry_run": DRY_RUN,
        },
        "runtime": {
            "idle_loop_enabled": _state["idle_loop_enabled"],
            "auto_director_enabled": _state["auto_director_enabled"],
            "song_gift_enabled": _state["song_gift_enabled"],
            "idle_pause_sec": _state["idle_pause_sec"],
            "director_hint": _state["director_hint"],
            "pinned_sku": _state["pinned_sku"],
            "google_sheet_url": _state["google_sheet_url"],
            "faq_sheet_url": _state.get("faq_sheet_url", DEFAULT_FAQ_SHEET_URL),
            "sentence_chunking_enabled": bool(_state.get("sentence_chunking_enabled", True)),
            "user_memory_enabled": bool(_state.get("user_memory_enabled", True)),
            "web_lookup_enabled": bool(_state.get("web_lookup_enabled", True)),
            "auto_gesture_enabled": bool(_state.get("auto_gesture_enabled", True)),
            "active_audiotype": int(_state.get("active_audiotype", 0)),
            "flash_sale": _flash_sale_snapshot(),
            "tiktok_connected": bool(_tiktok_reader and _tiktok_reader.status_info.get("connected")),
            "tiktok_running": bool(_tiktok_reader and _tiktok_reader.status_info.get("running")),
            "platform": qa_engine.compliance.get("platform", "shopee"),
            "compliance_enabled": bool(qa_engine.compliance.get("enabled", True)),
            "overlay": dict(_state.get("overlay") or _DEFAULT_OVERLAY),
            "director_queue_size": len(_director_queue),
            "director_source": _state.get("director_source", "api"),
            "web_bridge": _web_bridge_snapshot(),
            "director_prefetching": _state["director_prefetching"],
            "director_rotated_books": len(set(_recent_skus)),
            "director_last_error": _state["director_last_error"],
            "queue_size": _queue.qsize(),
            "dropped_spam": _state["dropped_spam"],
            "dropped_stale": _state["dropped_stale"],
            "ignored_by_ai": _state["ignored_by_ai"],
            "vip_handled": _state["vip_handled"],
            "compliance_filtered": _state["compliance_filtered"],
            "catalog_count": len(qa_engine.catalog),
            "faq_count": len(qa_engine.faq),
            "script_count": len(qa_engine.idle_script),
        },
    }


@app.post("/api/comment")
async def post_comment(req: CommentInput) -> dict[str, Any]:
    result = await _enqueue_comment(req.user, req.text, interrupt=req.interrupt)
    return result


@app.post("/api/idle")
def toggle_idle(req: IdleToggle) -> dict[str, Any]:
    _state["idle_loop_enabled"] = req.enabled
    _save_studio_state()
    return {"idle_loop_enabled": _state["idle_loop_enabled"]}


@app.post("/api/director")
async def update_director(req: DirectorConfigInput) -> dict[str, Any]:
    _state["auto_director_enabled"] = bool(req.auto_director_enabled)
    if req.director_source in ("api", "web_bridge"):
        _state["director_source"] = req.director_source
    if req.song_gift_enabled is not None:
        _state["song_gift_enabled"] = bool(req.song_gift_enabled)
        if not _state["song_gift_enabled"]:
            kept = [seg for seg in _director_queue if seg.get("type") != "sing"]
            _director_queue.clear()
            _director_queue.extend(kept)
    _state["idle_pause_sec"] = max(1.5, min(30.0, float(req.idle_pause_sec)))
    _state["director_hint"] = (req.director_hint or "").strip()[:200]
    _save_studio_state()
    regenerated = False
    if req.regenerate_now:
        _director_queue.clear()
        if _state["auto_director_enabled"] and _director_can_run() and not DRY_RUN:
            asyncio.create_task(_prefetch_director_block(force_clear=True))
            regenerated = True
    return {
        "ok": True,
        "auto_director_enabled": _state["auto_director_enabled"],
        "director_source": _state.get("director_source", "api"),
        "song_gift_enabled": _state["song_gift_enabled"],
        "idle_pause_sec": _state["idle_pause_sec"],
        "director_hint": _state["director_hint"],
        "director_queue_size": len(_director_queue),
        "regenerated": regenerated,
    }


@app.get("/api/director/web-status")
def get_web_director_status() -> dict[str, Any]:
    return _web_bridge_snapshot()


@app.get("/api/director/web-job")
def poll_web_director_job(provider: str = "") -> dict[str, Any]:
    now = time.time()
    _web_director_state["last_poll_at"] = now
    if provider.strip():
        _web_director_state["last_provider"] = provider.strip()[:48]
    job = _web_director_state.get("job")
    if not isinstance(job, dict):
        return {"has_job": False, "director_source": _state.get("director_source", "api")}
    if job.get("claimed_at") and (now - float(job["claimed_at"])) < WEB_DIRECTOR_TIMEOUT_SEC:
        return {"has_job": False, "busy_job_id": job["job_id"]}
    job["claimed_at"] = now
    job["claimed_by"] = provider.strip()[:48] or "web_ai"
    return {
        "has_job": True,
        "job_id": job["job_id"],
        "prompt": job["prompt"],
        "timeout_sec": WEB_DIRECTOR_TIMEOUT_SEC,
    }


@app.post("/api/director/web-result")
def submit_web_director_result(req: WebDirectorResultInput) -> dict[str, Any]:
    prov = (req.provider or "web_ai").strip()[:48]
    _web_director_state["last_poll_at"] = time.time()
    _web_director_state["last_provider"] = prov
    job = _web_director_state.get("job")
    ev = _web_director_state.get("event")

    if not isinstance(job, dict) or job.get("job_id") != req.job_id:
        raise HTTPException(status_code=404, detail="Job không tồn tại hoặc đã hết hạn")

    if req.error.strip():
        err_msg = req.error.strip()[:200]
        _web_director_state["last_error"] = err_msg
        _web_director_state["result"] = {"ok": False, "error": err_msg, "segments": []}
        if isinstance(ev, asyncio.Event):
            ev.set()
        return {"ok": False, "error": err_msg}

    try:
        validated = qa_engine.validate_host_block_raw(
            req.raw_text,
            job.get("picked") or [],
            provider_label=f"web:{prov}",
            allow_sing=bool(job.get("include_sing", False)),
        )
    except Exception as exc:
        err_msg = f"Không đọc được JSON kịch bản từ {prov}: {exc}"
        _web_director_state["last_error"] = err_msg[:200]
        _web_director_state["result"] = {"ok": False, "error": err_msg[:200], "segments": []}
        if isinstance(ev, asyncio.Event):
            ev.set()
        return {"ok": False, "error": err_msg[:200]}

    _web_director_state["last_error"] = ""
    _web_director_state["last_result_at"] = time.time()
    _web_director_state["completed_count"] = int(_web_director_state.get("completed_count") or 0) + 1
    _web_director_state["result"] = validated
    if isinstance(ev, asyncio.Event):
        ev.set()
    return {"ok": True, "provider": validated["provider"], "segments_count": len(validated["segments"])}


@app.post("/api/interrupt")
async def interrupt_mc() -> dict[str, Any]:
    if DRY_RUN:
        return {"ok": True, "detail": "dry_run"}
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            res = await client.post(f"{LIVETALKING_URL}/interrupt_talk", json={"sessionid": "0"})
            return {"ok": res.status_code == 200, "detail": res.text}
    except Exception as exc:
        return {"ok": False, "detail": str(exc)}


@app.post("/api/reload")
def reload_knowledge() -> dict[str, Any]:
    counts = qa_engine.reload_data()
    return {"ok": True, "counts": counts}


@app.get("/api/history")
def get_history() -> dict[str, Any]:
    return {"items": list(_history)}


@app.get("/api/unanswered")
def get_unanswered() -> dict[str, Any]:
    return {"items": qa_engine.read_unanswered(limit=50)}


@app.post("/api/speak")
async def manual_speak(req: SpeakInput) -> dict[str, Any]:
    text = req.text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="Nội dung đọc không được để trống")
    pushed, push_status, push_hits = await _push_to_livetalking(text, interrupt=req.interrupt, user="Chủ shop")
    safe_text = qa_engine.sanitize_compliance(text)[0] if push_hits else text
    _state["last_comment_handled"] = time.time()
    entry = {
        "time": time.strftime("%H:%M:%S"),
        "user": "Chủ shop",
        "question": "(Đọc trực tiếp)",
        "answer": safe_text,
        "layer": "manual_speak",
        "matched_id": "manual",
        "action": "reply",
        "tone": "shopee_mc",
        "sku": None,
        "vip": False,
        "price_guarded": False,
        "compliance_hits": push_hits,
        "latency_ms": 0.0,
        "pushed": pushed,
        "push_status": push_status,
    }
    _history.appendleft(entry)
    _record_session_event(entry)
    return {"ok": pushed, "push_status": push_status, "compliance_hits": push_hits, "spoken_text": safe_text}


@app.get("/api/songs")
def list_songs() -> dict[str, Any]:
    return {
        "songs": [p.name for p in _list_song_files()],
        "poem_count": len(qa_engine.chill_poems),
        "folder": str(SONGS_DIR),
    }


@app.post("/api/sing")
async def manual_sing(req: SingInput) -> dict[str, Any]:
    return await _perform_song_gift(
        source_user="Chủ shop",
        question="(Tặng bài hát ủ ê)",
        song_name=req.song_name.strip() or None,
        interrupt=req.interrupt,
    )


@app.post("/api/songs/upload")
async def upload_song(file: UploadFile = File(...)) -> dict[str, Any]:
    safe_name = Path(file.filename or "").name.strip()
    if not safe_name:
        raise HTTPException(status_code=400, detail="Thiếu tên file nhạc")
    ext = Path(safe_name).suffix.lower()
    if ext not in _SUPPORTED_SONG_EXTS:
        raise HTTPException(status_code=400, detail=f"Chỉ hỗ trợ file {', '.join(sorted(_SUPPORTED_SONG_EXTS))}")
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="File nhạc trống")
    SONGS_DIR.mkdir(parents=True, exist_ok=True)
    dest = (SONGS_DIR / safe_name).resolve()
    if dest.parent != SONGS_DIR.resolve():
        raise HTTPException(status_code=400, detail="Tên file không hợp lệ")
    tmp = dest.with_suffix(dest.suffix + ".tmp")
    tmp.write_bytes(raw)
    os.replace(tmp, dest)
    return {"ok": True, "filename": safe_name, "songs": [p.name for p in _list_song_files()]}


@app.delete("/api/songs/{filename}")
def delete_song(filename: str) -> dict[str, Any]:
    safe_name = Path(filename).name
    target = (SONGS_DIR / safe_name).resolve()
    if target.parent != SONGS_DIR.resolve() or not target.is_file():
        raise HTTPException(status_code=404, detail="Không tìm thấy file nhạc")
    target.unlink()
    return {"ok": True, "songs": [p.name for p in _list_song_files()]}


@app.get("/api/voices")
async def list_voices() -> dict[str, Any]:
    if DRY_RUN:
        return {
            "engine": "vieneu",
            "active_voice": "Trúc Ly",
            "active_source": "preset:Trúc Ly",
            "presets": [
                ["⭐ Trúc Ly — Nữ · Bắc · Phong cách tự nhiên", "Trúc Ly"],
                ["⭐ Thùy Dung — Nữ · Nam · Phong cách tin tức", "Thùy Dung"],
            ],
            "custom_files": _list_voice_files(),
            "elevenlabs": {
                "has_key": False,
                "api_key_masked": "",
                "voice_id": "A5w1fw5x0uXded1LDvZp",
                "voice_name": "Nhu — Nữ Bắc (Điềm tĩnh, tự tin)",
                "model_id": "eleven_flash_v2_5",
                "stability": 0.50,
                "similarity_boost": 0.78,
                "style": 0.15,
                "speed": 1.0,
                "use_speaker_boost": True,
                "recommended_presets": [
                    {"voice_id": "A5w1fw5x0uXded1LDvZp", "name": "Nhu — Nữ Bắc (Điềm tĩnh, tự tin)", "note": "Review sách, tư vấn sâu"},
                    {"voice_id": "n4euYTvlgaZvihJPnNDf", "name": "Thao Linh — Nữ Hà Nội (Trẻ trung, hội thoại)", "note": "Tương tác bình luận"},
                ],
            },
        }
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            res = await client.get(f"{TTS_URL}/voices")
            res.raise_for_status()
            data = res.json()
            data["custom_files"] = _list_voice_files()
            return data
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Không kết nối được VieNeu-TTS (:8080): {exc}") from exc


@app.get("/api/voices/providers")
async def get_voice_providers_proxy() -> dict[str, Any]:
    if DRY_RUN:
        return {
            "engine": "vieneu",
            "available_engines": ["vieneu", "edge", "elevenlabs", "minimax", "vbee", "openai_tts"],
            "active_source": "preset:Trúc Ly",
            "providers": {
                "edge": {"voice_id": "vi-VN-HoaiMyNeural", "voice_name": "Hoài My", "speed": 1.0, "has_key": False},
                "minimax": {"base_url": "https://api.minimax.io", "model": "speech-02-turbo", "voice_id": "Vietnamese_female_1_v1", "speed": 1.0, "pitch": 0, "has_key": False, "api_key_masked": ""},
                "vbee": {"endpoint": "https://vbee.vn/api/v1/tts", "app_id": "", "voice_id": "hn_female_ngochuyen_full_48k-fhg", "speed": 1.0, "has_key": False, "api_key_masked": ""},
                "openai_tts": {"base_url": "https://api.openai.com/v1", "model": "gpt-4o-mini-tts", "voice_id": "nova", "speed": 1.0, "has_key": False, "api_key_masked": ""},
            },
        }
    try:
        async with httpx.AsyncClient(timeout=6.0) as client:
            res = await client.get(f"{TTS_URL}/voice/providers")
            res.raise_for_status()
            return res.json()
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Không lấy được cấu hình TTS providers (:8080): {exc}") from exc


@app.post("/api/voices/provider")
async def save_voice_provider_proxy(req: VoiceProviderConfigInput) -> dict[str, Any]:
    if DRY_RUN:
        return {
            "ok": True,
            "dry_run": True,
            "engine": req.provider if req.activate else "vieneu",
            "active_source": f"{req.provider}:{req.voice_name or req.voice_id or 'default'}",
        }
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            res = await client.post(f"{TTS_URL}/voice/provider", json=req.model_dump())
            if res.status_code >= 400:
                raise HTTPException(status_code=res.status_code, detail=res.text)
            return res.json()
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Lỗi lưu cấu hình hãng giọng nói: {exc}") from exc


def _load_mcp_cfg() -> dict[str, Any]:
    path = qa_engine.data_dir / "mcp_config.json"
    default = {"enabled": True, "token": ""}
    if not path.exists():
        return default
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {"enabled": bool(data.get("enabled", True)), "token": str(data.get("token", "") or "").strip()}
    except Exception:
        pass
    return default


def _save_mcp_cfg(cfg: dict[str, Any]) -> None:
    path = qa_engine.data_dir / "mcp_config.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


async def _execute_mcp_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    if name == "get_live_status":
        st = status()
        hw = detect_hardware(ROOT_DIR)
        return {"services": st["services"], "runtime": st["runtime"], "hardware": select_hardware_profile(hw)}
    if name == "search_books":
        q = str(args.get("query", "") or "").strip()
        if bool(args.get("deep_web")):
            prof = await qa_engine.resolve_book_profile(url_or_query=q)
            return {"ok": prof is not None, "book": prof}
        sku_hit = qa_engine._find_product_by_sku(q)
        if sku_hit:
            return {"ok": True, "items": [sku_hit]}
        return {"ok": True, "items": qa_engine.retrieve_products(q, top_k=5)}
    if name == "speak_now":
        txt = str(args.get("text", "") or "").strip()
        if not txt:
            raise ValueError("Thiếu nội dung text")
        ok, push_st, hits = await _push_to_livetalking(txt, interrupt=bool(args.get("interrupt", False)), user="MCP AI")
        return {"ok": ok, "push_status": push_st, "compliance_hits": hits}
    if name == "review_book_deep":
        req = SpotlightRequest(
            sku=str(args.get("sku", "") or ""),
            url_or_query=str(args.get("url_or_query", "") or ""),
            interrupt=bool(args.get("interrupt", True)),
        )
        return await spotlight_start(req)
    if name == "pin_flash_sale":
        sku = str(args.get("sku", "") or "").strip().upper()
        pin_res = pin_sku(PinSkuInput(sku=sku))
        dur = int(args.get("duration_sec", 0) or 0)
        if dur > 0:
            update_flash_sale(FlashSaleInput(active=True, duration_sec=dur, sku=sku))
        return {"ok": True, "pinned_sku": pin_res.get("pinned_sku", ""), "flash_sale": _flash_sale_snapshot()}
    if name == "set_director_hint":
        hint = str(args.get("hint", "") or "").strip()
        _state["director_hint"] = hint
        _save_studio_state()
        if bool(args.get("regenerate_now", True)) and qa_engine.llm_enabled():
            asyncio.create_task(_prefetch_director_block(force_clear=True))
        return {"ok": True, "director_hint": hint}
    if name == "switch_tts_provider":
        prov = str(args.get("provider", "") or "").strip().lower()
        vid = str(args.get("voice_id", "") or "").strip()
        return await save_voice_provider_proxy(VoiceProviderConfigInput(provider=prov, voice_id=vid, activate=True))
    if name == "get_recent_comments":
        lim = max(1, min(30, int(args.get("limit", 12) or 12)))
        return {"ok": True, "items": list(_history)[:lim]}
    if name == "get_analytics":
        return get_analytics()
    if name == "sync_shopee_bag":
        raw_items = args.get("items") or []
        req = ShopeeBagSyncInput(
            items=[ShopeeBagItemInput(**it) for it in raw_items if isinstance(it, dict) and it.get("name")],
            source="mcp_client",
            auto_pin=bool(args.get("auto_pin", True)),
        )
        return sync_shopee_bag(req)
    raise ValueError(f"Unknown tool: {name}")


@app.get("/api/mcp/config")
def get_mcp_config() -> dict[str, Any]:
    cfg = _load_mcp_cfg()
    py_path = str((ROOT_DIR / "brain" / ".venv" / "Scripts" / "python.exe").resolve())
    mcp_script = str((ROOT_DIR / "brain" / "mcp_server.py").resolve())
    stdio_snippet = {
        "mcpServers": {
            "alpha-books-ai-live": {
                "command": py_path,
                "args": [mcp_script],
                "env": {"BRAIN_URL": "http://127.0.0.1:8090"},
            }
        }
    }
    if cfg.get("token"):
        stdio_snippet["mcpServers"]["alpha-books-ai-live"]["env"]["MCP_TOKEN"] = "<DAN_TOKEN_CUA_BAN>"
    return {
        "enabled": cfg["enabled"],
        "has_token": bool(cfg["token"]),
        "token_masked": _mask_key(cfg["token"]),
        "http_endpoint": "http://127.0.0.1:8090/mcp",
        "tools_count": len(MCP_TOOLS),
        "tools": [{"name": t["name"], "description": t["description"]} for t in MCP_TOOLS],
        "stdio_config": stdio_snippet,
    }


@app.post("/api/mcp/config")
def save_mcp_config(req: McpConfigInput) -> dict[str, Any]:
    cur = _load_mcp_cfg()
    cur["enabled"] = bool(req.enabled)
    if req.clear_token:
        cur["token"] = ""
    elif req.token.strip():
        cur["token"] = req.token.strip()
    _save_mcp_cfg(cur)
    return {"ok": True, **get_mcp_config()}


@app.post("/mcp")
async def mcp_http_endpoint(request: Request) -> Response:
    cfg = _load_mcp_cfg()
    if not cfg.get("enabled", True):
        raise HTTPException(status_code=503, detail="MCP Server đang tắt trong Cài đặt")
    expected = cfg.get("token", "")
    if expected:
        auth = request.headers.get("authorization", "")
        if auth != f"Bearer {expected}":
            raise HTTPException(status_code=401, detail="Sai hoặc thiếu Bearer MCP Token")
    try:
        payload = await request.json()
    except Exception:
        return Response(
            content=json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}),
            media_type="application/json",
            status_code=400,
        )
    resp = await handle_mcp_jsonrpc(payload, _execute_mcp_tool)
    if resp is None:
        return Response(status_code=204)
    return Response(content=json.dumps(resp, ensure_ascii=False), media_type="application/json")


@app.post("/api/voices/elevenlabs")
async def save_elevenlabs(req: ElevenLabsConfigInput) -> dict[str, Any]:
    if DRY_RUN:
        masked = mask_secret(req.api_key) if req.api_key and not req.clear_api_key else ""
        return {
            "ok": True,
            "dry_run": True,
            "engine": req.engine if req.api_key else "vieneu",
            "active_source": f"elevenlabs:{req.voice_name or req.voice_id}" if (req.engine == "elevenlabs" and req.api_key) else "preset:Trúc Ly",
            "elevenlabs": {
                "has_key": bool(req.api_key and not req.clear_api_key),
                "api_key_masked": masked,
                "voice_id": req.voice_id,
                "voice_name": req.voice_name,
                "model_id": req.model_id,
                "stability": req.stability,
                "similarity_boost": req.similarity_boost,
                "style": req.style,
                "speed": req.speed,
                "use_speaker_boost": req.use_speaker_boost,
            },
        }
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            res = await client.post(f"{TTS_URL}/voice/elevenlabs", json=req.model_dump())
            if res.status_code >= 400:
                raise HTTPException(status_code=res.status_code, detail=res.text)
            return res.json()
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Lỗi lưu cấu hình ElevenLabs: {exc}") from exc


@app.post("/api/voices/elevenlabs/list")
async def fetch_elevenlabs_voices(req: ElevenLabsListInput) -> dict[str, Any]:
    if DRY_RUN:
        return {
            "ok": True,
            "dry_run": True,
            "voices": [
                {"voice_id": "A5w1fw5x0uXded1LDvZp", "name": "Nhu - Northern Female", "gender": "female", "accent": "northern", "language": "vi"},
                {"voice_id": "n4euYTvlgaZvihJPnNDf", "name": "Thao Linh - Hanoi Female", "gender": "female", "accent": "hanoi", "language": "vi"},
            ],
        }
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            res = await client.post(f"{TTS_URL}/voice/elevenlabs/list", json={"api_key": req.api_key})
            if res.status_code >= 400:
                raise HTTPException(status_code=res.status_code, detail=res.text)
            return res.json()
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Lỗi tải danh sách giọng ElevenLabs: {exc}") from exc


@app.post("/api/voices/select")
async def select_voice(req: VoiceSelectInput) -> dict[str, Any]:
    if DRY_RUN:
        return {
            "ok": True,
            "dry_run": True,
            "active_voice": req.voice,
            "active_source": f"{req.mode}:{req.voice}",
        }
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            res = await client.post(f"{TTS_URL}/voice", json={"voice": req.voice, "mode": req.mode})
            if res.status_code >= 400:
                raise HTTPException(status_code=res.status_code, detail=res.text)
            return res.json()
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Lỗi đổi giọng: {exc}") from exc


@app.post("/api/voices/preview")
async def preview_voice(req: VoicePreviewInput) -> Response:
    if DRY_RUN:
        return Response(content=_make_silence_wav(0.1), media_type="audio/wav")
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            res = await client.post(f"{TTS_URL}/voice/preview", json=req.model_dump())
            if res.status_code >= 400:
                raise HTTPException(status_code=res.status_code, detail=res.text)
            return Response(content=res.content, media_type="audio/wav")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Lỗi tạo nghe thử giọng: {exc}") from exc


@app.post("/api/voices/upload")
async def upload_voice(file: UploadFile = File(...), activate: bool = Form(default=True)) -> dict[str, Any]:
    import re

    safe_orig = Path(file.filename or "").name.strip()
    if not safe_orig:
        raise HTTPException(status_code=400, detail="Thiếu tên file giọng mẫu")
    ext = Path(safe_orig).suffix.lower()
    if ext not in _SUPPORTED_SONG_EXTS:
        raise HTTPException(status_code=400, detail=f"Chỉ hỗ trợ file {', '.join(sorted(_SUPPORTED_SONG_EXTS))}")
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="File giọng mẫu trống")

    stem = re.sub(r"[^a-zA-Z0-9_-]+", "_", Path(safe_orig).stem).strip("_") or f"voice_{int(time.time())}"
    final_name = f"{stem[:48]}.wav"
    VOICE_SAMPLES_DIR.mkdir(parents=True, exist_ok=True)
    dest = (VOICE_SAMPLES_DIR / final_name).resolve()
    if dest.parent != VOICE_SAMPLES_DIR.resolve():
        raise HTTPException(status_code=400, detail="Tên file không hợp lệ")

    try:
        await asyncio.to_thread(_convert_voice_to_wav, raw, ext, dest, 30)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    active_source = f"custom:{final_name}"
    if not DRY_RUN:
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                res = await client.post(
                    f"{TTS_URL}/voice/register",
                    json={"filename": final_name, "activate": activate},
                )
                if res.status_code >= 400:
                    raise HTTPException(status_code=res.status_code, detail=res.text)
                active_source = res.json().get("active_source", active_source)
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Đã lưu file nhưng lỗi nạp giọng vào TTS: {exc}") from exc

    return {"ok": True, "filename": final_name, "active_source": active_source, "custom_files": _list_voice_files()}


@app.get("/api/faq")
def list_faq() -> dict[str, Any]:
    return {"items": qa_engine.faq}


@app.post("/api/faq")
def save_faq(req: FaqInput) -> dict[str, Any]:
    try:
        item = qa_engine.upsert_faq(req.id, req.keywords, req.answer)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "item": item, "count": len(qa_engine.faq)}


@app.post("/api/faq/sync-sheet")
async def sync_faq_sheet(req: FaqSheetSyncInput) -> dict[str, Any]:
    url = (req.sheet_url or _state.get("faq_sheet_url") or DEFAULT_FAQ_SHEET_URL).strip()
    try:
        stats = await qa_engine.sync_faq_from_google_sheet(url, replace=req.replace)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Lỗi đồng bộ FAQ Google Sheet: {exc}") from exc
    _state["faq_sheet_url"] = url
    _save_studio_state()
    return {"ok": True, "sheet_url": url, **stats}


@app.delete("/api/faq/{faq_id}")
def delete_faq(faq_id: str) -> dict[str, Any]:
    deleted = qa_engine.delete_faq(faq_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Không tìm thấy FAQ")
    return {"ok": True, "count": len(qa_engine.faq)}


@app.get("/api/catalog")
def list_catalog() -> dict[str, Any]:
    items = []
    for x in qa_engine.catalog:
        row = dict(x)
        row["has_cover"] = _find_cover_path(str(x.get("code", ""))) is not None
        row["has_deep"] = bool(str(x.get("full_description") or "").strip())
        row["author"] = str(x.get("author") or "")
        row["key_points_count"] = len(x.get("key_points") or [])
        items.append(row)
    return {"items": items}


@app.post("/api/catalog")
def save_catalog(req: CatalogInput) -> dict[str, Any]:
    try:
        item = qa_engine.upsert_catalog(req.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "item": item, "count": len(qa_engine.catalog)}


@app.delete("/api/catalog/{code}")
def delete_catalog(code: str) -> dict[str, Any]:
    deleted = qa_engine.delete_catalog(code)
    if not deleted:
        raise HTTPException(status_code=404, detail="Không tìm thấy mã sản phẩm")
    return {"ok": True, "count": len(qa_engine.catalog)}


@app.get("/api/catalog/template")
def download_catalog_template() -> Response:
    content = qa_engine.export_catalog_template_csv()
    return Response(
        content=content,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="catalog_template.csv"'},
    )


@app.post("/api/catalog/import")
async def import_catalog(file: UploadFile = File(...), replace: bool = Form(default=False)) -> dict[str, Any]:
    raw = await file.read()
    try:
        stats = qa_engine.import_catalog_bytes(file.filename or "", raw, replace=replace)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, **stats}


@app.post("/api/teach")
def teach_from_unanswered(req: TeachInput) -> dict[str, Any]:
    try:
        item = qa_engine.upsert_faq(None, req.keywords, req.answer)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    removed = qa_engine.remove_unanswered(req.question)
    return {"ok": True, "item": item, "removed": removed, "faq_count": len(qa_engine.faq)}


@app.post("/api/shutdown")
def shutdown_all() -> dict[str, Any]:
    if DRY_RUN:
        return {"ok": True, "detail": "dry_run"}
    stop_script = ROOT_DIR / "scripts" / "stop-all.ps1"
    if not stop_script.exists():
        raise HTTPException(status_code=404, detail="Không tìm thấy scripts/stop-all.ps1")
    ps_cmd = f"Start-Sleep -Milliseconds 600; & '{str(stop_script).replace(chr(39), chr(39) * 2)}'"
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
    subprocess.Popen(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_cmd],
        cwd=str(ROOT_DIR),
        creationflags=flags,
        close_fds=True,
    )
    return {"ok": True, "detail": "shutting_down"}


@app.get("/api/llm-config")
def get_llm_config() -> dict[str, Any]:
    p_cp = qa_engine.find_custom_provider(qa_engine.llm_provider)
    f_cp = qa_engine.find_custom_provider(qa_engine.fallback_provider)
    p_key = str(p_cp.get("api_key", "")) if p_cp else qa_engine.llm_api_key
    f_key = str(f_cp.get("api_key", "")) if f_cp else qa_engine.fallback_api_key
    return {
        "llm_provider": qa_engine.llm_provider,
        "llm_model": qa_engine.llm_model,
        "llm_primary_timeout": qa_engine.primary_timeout_sec,
        "has_primary_key": bool(p_key),
        "primary_key_masked": _mask_key(p_key),
        "fallback_provider": qa_engine.fallback_provider,
        "fallback_model": qa_engine.fallback_model,
        "has_fallback_key": bool(f_key),
        "fallback_key_masked": _mask_key(f_key),
        "default_models": dict(_DEFAULT_MODELS),
        "custom_providers": qa_engine.list_custom_providers(masked=True),
    }


@app.post("/api/llm-config")
def save_llm_config(req: LlmConfigInput) -> dict[str, Any]:
    valid_providers = qa_engine.all_valid_provider_ids()
    primary_prov = req.llm_provider.strip().lower()
    fb_prov = req.fallback_provider.strip().lower()
    if primary_prov not in valid_providers:
        raise HTTPException(status_code=400, detail=f"AI chính không hợp lệ: {primary_prov}")
    if fb_prov not in valid_providers:
        raise HTTPException(status_code=400, detail=f"AI dự phòng không hợp lệ: {fb_prov}")

    new_primary_key = "" if req.clear_primary_key else (req.llm_api_key.strip() or qa_engine.llm_api_key)
    new_fb_key = "" if req.clear_fallback_key else (req.fallback_api_key.strip() or qa_engine.fallback_api_key)
    timeout_val = max(1.0, min(30.0, float(req.llm_primary_timeout)))

    updates = {
        "LLM_PROVIDER": primary_prov,
        "LLM_API_KEY": new_primary_key,
        "LLM_MODEL": req.llm_model.strip(),
        "LLM_PRIMARY_TIMEOUT": str(timeout_val),
        "LLM_FALLBACK_PROVIDER": fb_prov,
        "LLM_FALLBACK_API_KEY": new_fb_key,
        "LLM_FALLBACK_MODEL": req.fallback_model.strip(),
    }
    _save_env_updates(ENV_PATH, updates)
    for k, v in updates.items():
        os.environ[k] = v
    qa_engine.update_llm_config(
        llm_provider=primary_prov,
        llm_api_key=new_primary_key,
        llm_model=req.llm_model.strip(),
        fallback_provider=fb_prov,
        fallback_api_key=new_fb_key,
        fallback_model=req.fallback_model.strip(),
        primary_timeout_sec=timeout_val,
    )
    return {"ok": True, "config": get_llm_config()}


@app.post("/api/llm-config/test")
async def test_llm_config(req: LlmTestInput) -> dict[str, Any]:
    target = req.target.strip().lower()
    if target == "custom":
        cp = qa_engine.find_custom_provider(req.provider)
        key = req.api_key.strip() or (str(cp.get("api_key", "")) if cp else "")
        base_url = req.base_url.strip() or (str(cp.get("base_url", "")) if cp else "")
        protocol = req.protocol.strip() or (str(cp.get("protocol", "openai_chat")) if cp else "openai_chat")
        model = req.model.strip() or ((cp.get("models") or [""])[0] if cp else "")
        if DRY_RUN:
            if not base_url or not key or not model:
                return {"ok": False, "error": "Thiếu URL gốc, Khóa API hoặc Model ID"}
            return {
                "ok": True,
                "dry_run": True,
                "provider": req.provider or "custom",
                "protocol": protocol,
                "model": model,
                "latency_ms": 1.0,
                "parsed": {"action": "reply", "tone": "shopee_mc", "sku": "S01", "speech": "Test Custom OK (dry_run)"},
            }
        return await qa_engine.test_provider_connection(
            req.provider or "custom",
            api_key=key,
            model_override=model,
            timeout_sec=12.0,
            base_url_override=base_url,
            protocol_override=protocol,
        )

    is_fb = target == "fallback"
    prov = (req.provider or (qa_engine.fallback_provider if is_fb else qa_engine.llm_provider)).strip().lower()
    cp = qa_engine.find_custom_provider(prov)
    key = req.api_key.strip() or (
        str(cp.get("api_key", "")) if cp else (qa_engine.fallback_api_key if is_fb else qa_engine.llm_api_key)
    )
    model = req.model.strip() or (qa_engine.fallback_model if is_fb else qa_engine.llm_model)
    if cp and not model:
        model = (cp.get("models") or [""])[0]

    if DRY_RUN:
        if prov not in qa_engine.all_valid_provider_ids() or prov == "none" or not key:
            return {"ok": False, "error": "Cần chọn nhà cung cấp và nhập API Key"}
        return {
            "ok": True,
            "dry_run": True,
            "provider": prov,
            "model": model or _DEFAULT_MODELS.get(prov, "custom"),
            "latency_ms": 1.0,
            "parsed": {"action": "reply", "tone": "shopee_mc", "sku": "S01", "speech": "Test OK (dry_run)"},
        }
    return await qa_engine.test_provider_connection(prov, key, model_override=model, timeout_sec=12.0)


@app.get("/api/custom-providers")
def list_custom_providers() -> dict[str, Any]:
    return {"items": qa_engine.list_custom_providers(masked=True)}


@app.post("/api/custom-providers")
def save_custom_provider(req: CustomProviderInput) -> dict[str, Any]:
    try:
        item = qa_engine.upsert_custom_provider(req.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "item": item, "items": qa_engine.list_custom_providers(masked=True)}


@app.delete("/api/custom-providers/{provider_id}")
def delete_custom_provider(provider_id: str) -> dict[str, Any]:
    deleted = qa_engine.delete_custom_provider(provider_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Không tìm thấy nhà cung cấp tùy chỉnh")
    return {"ok": True, "items": qa_engine.list_custom_providers(masked=True)}


@app.post("/api/custom-providers/fetch-models")
async def fetch_custom_models(req: FetchModelsInput) -> dict[str, Any]:
    cp = qa_engine.find_custom_provider(req.provider_id) if req.provider_id else None
    key = req.api_key.strip() or (str(cp.get("api_key", "")) if cp else "")
    if DRY_RUN:
        return {"ok": True, "dry_run": True, "models": ["claude-sonnet-4-5", "deepseek-chat"]}
    return await qa_engine.fetch_remote_models(req.base_url, req.protocol, key)


if __name__ == "__main__":
    import uvicorn

    port = int(os.getenv("BRAIN_PORT", "8090"))
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="info")
