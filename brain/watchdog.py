"""Health monitor, auto-restart watchdog, and rate-limited Telegram alerts."""

from __future__ import annotations

import argparse
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT_DIR = Path(__file__).resolve().parent.parent


def _tcp_open(host: str, port: int, timeout: float = 1.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _http_ok(url: str, timeout: float = 2.0) -> bool:
    try:
        with httpx.Client(timeout=timeout) as client:
            res = client.get(url)
            return res.status_code == 200
    except Exception:
        return False


def read_gpu_stats() -> dict[str, Any]:
    try:
        out = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=name,memory.used,memory.total,temperature.gpu,utilization.gpu",
                "--format=csv,noheader,nounits",
            ],
            text=True,
            timeout=3,
        ).strip()
        if not out:
            return {"ok": False}
        parts = [p.strip() for p in out.splitlines()[0].split(",")]
        return {
            "ok": True,
            "name": parts[0],
            "vram_used_mb": int(parts[1]),
            "vram_total_mb": int(parts[2]),
            "temp_c": int(parts[3]),
            "util_pct": int(parts[4]),
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def collect_health(
    mediamtx_host: str | None = None,
    mediamtx_port: int | None = None,
    tts_url: str | None = None,
    livetalking_url: str | None = None,
    brain_url: str | None = None,
) -> dict[str, Any]:
    m_host = mediamtx_host or os.getenv("MEDIAMTX_HOST", "127.0.0.1")
    m_port = int(mediamtx_port or os.getenv("MEDIAMTX_PORT", "1935"))
    t_url = (tts_url or os.getenv("TTS_URL", "http://127.0.0.1:8080")).rstrip("/")
    l_url = (livetalking_url or os.getenv("LIVETALKING_URL", "http://127.0.0.1:8010")).rstrip("/")
    b_port = os.getenv("BRAIN_PORT", "8090")
    b_url = (brain_url or f"http://127.0.0.1:{b_port}").rstrip("/")

    return {
        "services": {
            "mediamtx": {"ok": _tcp_open(m_host, m_port), "target": f"{m_host}:{m_port}"},
            "tts": {"ok": _http_ok(f"{t_url}/health"), "target": t_url},
            "livetalking": {"ok": _http_ok(f"{l_url}/api/admin/sessions"), "target": l_url},
            "brain": {"ok": _http_ok(f"{b_url}/api/ping"), "target": b_url},
        },
        "gpu": read_gpu_stats(),
        "checked_at": time.strftime("%H:%M:%S"),
    }


class TelegramNotifier:
    """Rate-limited Telegram Bot notifier (no-op when token/chat_id is blank)."""

    def __init__(self, bot_token: str | None = None, chat_id: str | None = None, cooldown_sec: float = 300.0) -> None:
        self.bot_token = (bot_token if bot_token is not None else os.getenv("TELEGRAM_BOT_TOKEN", "")).strip()
        self.chat_id = (chat_id if chat_id is not None else os.getenv("TELEGRAM_CHAT_ID", "")).strip()
        self.cooldown_sec = cooldown_sec
        self._last_sent: dict[str, float] = {}

    @property
    def enabled(self) -> bool:
        return bool(self.bot_token and self.chat_id)

    def send(self, key: str, message: str) -> bool:
        if not self.enabled:
            return False
        now = time.time()
        if now - self._last_sent.get(key, 0.0) < self.cooldown_sec:
            return False
        try:
            url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
            with httpx.Client(timeout=8.0) as client:
                res = client.post(url, json={"chat_id": self.chat_id, "text": message})
                res.raise_for_status()
            self._last_sent[key] = now
            return True
        except Exception as exc:
            print(f"[Watchdog] Telegram send failed: {exc}")
            return False


def _run_ps_script(script_name: str, extra_args: list[str] | None = None) -> None:
    script = ROOT_DIR / "scripts" / script_name
    cmd = ["powershell", "-ExecutionPolicy", "Bypass", "-File", str(script)]
    if extra_args:
        cmd.extend(extra_args)
    subprocess.run(cmd, cwd=str(ROOT_DIR), check=False)


def main() -> None:
    load_dotenv(ROOT_DIR / ".env")
    parser = argparse.ArgumentParser(description="Shopee AI Live 24/7 Watchdog")
    parser.add_argument("--interval", type=int, default=30, help="Seconds between checks")
    parser.add_argument("--max-restarts", type=int, default=3, help="Max auto-restarts per group")
    args = parser.parse_args()

    temp_limit = int(os.getenv("WATCHDOG_GPU_TEMP_LIMIT", "82"))
    notifier = TelegramNotifier()
    restarts = {"stage1": 0, "brain": 0}
    print(f"[Watchdog] Started | interval={args.interval}s | gpu_limit={temp_limit}C | telegram={notifier.enabled}")

    while True:
        health = collect_health()
        svcs = health["services"]
        gpu = health["gpu"]

        stage1_down = [k for k in ("mediamtx", "tts", "livetalking") if not svcs[k]["ok"]]
        if stage1_down:
            msg = f"[Shopee AI Live] Mat ket noi: {', '.join(stage1_down)}"
            print(f"[Watchdog] {msg}")
            if restarts["stage1"] < args.max_restarts:
                restarts["stage1"] += 1
                notifier.send("stage1_down", f"{msg}. Dang tu khoi dong lai lan {restarts['stage1']}/{args.max_restarts}.")
                _run_ps_script("start-stage1.ps1")
            else:
                notifier.send("stage1_fatal", f"{msg}. Da vuot qua {args.max_restarts} lan khoi dong lai — can kiem tra thu cong!")
        else:
            restarts["stage1"] = 0

        if not svcs["brain"]["ok"]:
            print("[Watchdog] Brain :8090 khong phan hoi")
            if restarts["brain"] < args.max_restarts:
                restarts["brain"] += 1
                notifier.send("brain_down", f"[Shopee AI Live] Brain ngung phan hoi. Tu khoi dong lai lan {restarts['brain']}/{args.max_restarts}.")
                _run_ps_script("start-brain.ps1", ["-NoBrowser"])
            else:
                notifier.send("brain_fatal", "[Shopee AI Live] Brain loi lien tuc — can kiem tra thu cong!")
        else:
            restarts["brain"] = 0

        if gpu.get("ok") and gpu["temp_c"] >= temp_limit:
            warn = f"[Shopee AI Live] CANH BAO GPU nong: {gpu['temp_c']}C (nguong {temp_limit}C), VRAM {gpu['vram_used_mb']}/{gpu['vram_total_mb']} MB"
            print(f"[Watchdog] {warn}")
            notifier.send("gpu_temp", warn)

        time.sleep(max(5, args.interval))


if __name__ == "__main__":
    main()
