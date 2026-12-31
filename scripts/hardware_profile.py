"""Hardware auto-detector & optimizer for Shopee Vid AI (Alpha Books AI Live).

Zero third-party dependencies (stdlib only) so it works both during first-time setup
and at runtime from Brain (:8090).
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ALL_CLIPS_PRIORITY: tuple[str, ...] = (
    "shop_host",
    "shop_host_active",
    "act_point_cart",
    "act_wave",
    "act_nod_listen",
    "act_two_hands",
    "act_count_points",
    "act_lean_curious",
    "act_thumbs_up",
    "act_heart_thanks",
)


def _get_ram_gb() -> float:
    if os.name == "nt":
        try:
            class _MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            st = _MEMORYSTATUSEX()
            st.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
                return round(st.ullTotalPhys / (1024**3), 1)
        except Exception:
            pass
    return 0.0


def _detect_nvidia_gpu() -> dict[str, Any]:
    try:
        proc = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=name,memory.total,driver_version",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            first = proc.stdout.strip().splitlines()[0]
            parts = [p.strip() for p in first.split(",")]
            if len(parts) >= 2:
                return {
                    "has_nvidia": True,
                    "gpu_name": parts[0],
                    "vram_mb": int(round(float(parts[1]))),
                    "driver_version": parts[2] if len(parts) >= 3 else "",
                }
    except Exception:
        pass
    return {"has_nvidia": False, "gpu_name": "Không phát hiện GPU NVIDIA", "vram_mb": 0, "driver_version": ""}


def _find_obs_exe() -> str:
    candidates = [
        Path(r"C:\Program Files\obs-studio\bin\64bit\obs64.exe"),
        Path(r"C:\Program Files (x86)\obs-studio\bin\64bit\obs64.exe"),
    ]
    for c in candidates:
        if c.is_file():
            return str(c)
    return ""


def detect_hardware(root_dir: Path | None = None) -> dict[str, Any]:
    root = Path(root_dir) if root_dir else Path(__file__).resolve().parent.parent
    gpu = _detect_nvidia_gpu()
    ram_gb = _get_ram_gb()
    try:
        disk_free_gb = round(shutil.disk_usage(root).free / (1024**3), 1)
    except Exception:
        disk_free_gb = 0.0

    ffmpeg_path = shutil.which("ffmpeg") or ""
    git_path = shutil.which("git") or ""
    obs_path = _find_obs_exe()

    return {
        "os": f"{platform.system()} {platform.release()}",
        "python_version": platform.python_version(),
        "cpu_cores": os.cpu_count() or 1,
        "ram_gb": ram_gb,
        "disk_free_gb": disk_free_gb,
        **gpu,
        "tools": {
            "ffmpeg": bool(ffmpeg_path),
            "ffmpeg_path": ffmpeg_path,
            "git": bool(git_path),
            "obs": bool(obs_path),
            "obs_path": obs_path,
        },
        "detected_at": time.time(),
    }


def _pick_torch_cuda_tag(gpu_name: str, driver_version: str) -> str:
    low = (gpu_name or "").lower()
    if "rtx 50" in low or "blackwell" in low:
        return "cu128"
    try:
        major = int(str(driver_version or "0").split(".")[0])
        if major >= 570:
            return "cu128"
    except Exception:
        pass
    return "cu124"


def select_hardware_profile(specs: dict[str, Any]) -> dict[str, Any]:
    """Choose safe optimal LiveTalking / Motion Pool settings for detected hardware."""
    has_nvidia = bool(specs.get("has_nvidia"))
    vram_mb = int(specs.get("vram_mb") or 0)
    ram_gb = float(specs.get("ram_gb") or 0.0)
    gpu_name = str(specs.get("gpu_name") or "")
    driver = str(specs.get("driver_version") or "")
    torch_tag = _pick_torch_cuda_tag(gpu_name, driver) if has_nvidia else "cpu"

    warnings: list[str] = []
    tools = specs.get("tools") or {}
    if not tools.get("ffmpeg"):
        warnings.append("Chưa có FFmpeg trong PATH — cần cài FFmpeg để xử lý video/âm thanh.")
    if not tools.get("obs"):
        warnings.append("Chưa thấy OBS Studio — cần cài OBS để phát luồng lên Shopee/TikTok.")
    if float(specs.get("disk_free_gb") or 99) < 12.0:
        warnings.append("Ổ đĩa còn dưới 12 GB trống — cần ít nhất 12–15 GB cho thư viện & model AI.")

    if has_nvidia and vram_mb >= 11500 and ram_gb >= 22.0:
        tier = "high"
        label = "Máy Mạnh (High · RTX ≥12GB VRAM)"
        batch_size = 16
        fps = 25
        clips = list(ALL_CLIPS_PRIORITY[:10])
        can_musetalk = True
    elif has_nvidia and vram_mb >= 7500 and ram_gb >= 14.0:
        tier = "mid"
        label = "Máy Trung Bình Khá (Mid · 8GB VRAM)"
        batch_size = 8
        fps = 25
        clips = list(ALL_CLIPS_PRIORITY[:6])
        can_musetalk = True
    elif has_nvidia and vram_mb >= 3800:
        tier = "entry"
        label = "Máy Phổ Thông (Entry · 4–6GB VRAM)"
        batch_size = 4
        fps = 20
        clips = list(ALL_CLIPS_PRIORITY[:3])
        can_musetalk = True
        if ram_gb and ram_gb < 15.0:
            warnings.append("RAM máy dưới 16 GB — đã tự giới hạn còn 3 clip cử chỉ để tránh tràn RAM.")
    else:
        tier = "cpu_only"
        label = "Không đủ GPU NVIDIA (<4GB VRAM · Chế độ Brain + Giọng)"
        batch_size = 4
        fps = 20
        clips = ["shop_host"]
        can_musetalk = False
        warnings.append(
            "Không phát hiện GPU NVIDIA >= 4GB VRAM: không thể chạy nhép miệng MuseTalk thời gian thực. "
            "Khuyến nghị dùng máy có RTX 3060 / 4060 trở lên, hoặc dùng chế độ chỉ chạy Brain + Giọng nói + OBS Overlay."
        )

    return {
        "tier": tier,
        "label": label,
        "can_run_musetalk": can_musetalk,
        "batch_size": batch_size,
        "fps": fps,
        "max_clips": len(clips),
        "enabled_clips": clips,
        "auto_cycle": len(clips) > 1,
        "torch_cuda_tag": torch_tag,
        "warnings": warnings,
    }


def apply_hardware_profile(root_dir: Path, specs: dict[str, Any] | None = None) -> dict[str, Any]:
    """Detect hardware, compute tier, and apply settings to config.yaml + motion_pool.json."""
    root = Path(root_dir)
    hw = specs if specs is not None else detect_hardware(root)
    prof = select_hardware_profile(hw)

    updated_files: list[str] = []

    # 1. Update livetalking/config.yaml
    cfg_path = root / "livetalking" / "config.yaml"
    if cfg_path.is_file():
        txt = cfg_path.read_text(encoding="utf-8")
        txt = re.sub(r"(?m)^(\s*fps:\s*)\d+", rf"\g<1>{prof['fps']}", txt)
        txt = re.sub(r"(?m)^(\s*batch_size:\s*)\d+", rf"\g<1>{prof['batch_size']}", txt)
        tmp = cfg_path.with_suffix(".yaml.tmp")
        tmp.write_text(txt, encoding="utf-8")
        os.replace(tmp, cfg_path)
        updated_files.append("livetalking/config.yaml")

    # 2. Update livetalking/motion_pool.json
    mp_path = root / "livetalking" / "motion_pool.json"
    if mp_path.is_file():
        mp = json.loads(mp_path.read_text(encoding="utf-8"))
        enabled_set = set(prof["enabled_clips"])
        mp["auto_cycle"] = bool(prof["auto_cycle"])
        for c in mp.get("clips") or []:
            if isinstance(c, dict):
                c["enabled"] = str(c.get("id", "")) in enabled_set
        tmp = mp_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(mp, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, mp_path)
        updated_files.append("livetalking/motion_pool.json")

    # 3. Persist snapshot to data/hardware_profile.json
    snap = {
        "specs": hw,
        "profile": prof,
        "updated_files": updated_files,
        "applied_at": time.time(),
    }
    out_path = root / "data" / "hardware_profile.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(snap, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, out_path)
    return snap


def main() -> int:
    parser = argparse.ArgumentParser(description="Quét thông số máy & tự tối ưu cấu hình Shopee Vid AI")
    parser.add_argument("--root", default="", help="Thư mục gốc dự án")
    parser.add_argument("--apply", action="store_true", help="Áp dụng cấu hình tối ưu vào config.yaml và motion_pool.json")
    parser.add_argument("--json", action="store_true", help="Xuất kết quả JSON")
    args = parser.parse_args()

    root = Path(args.root).resolve() if args.root else Path(__file__).resolve().parent.parent
    if args.apply:
        result = apply_hardware_profile(root)
    else:
        hw = detect_hardware(root)
        result = {"specs": hw, "profile": select_hardware_profile(hw), "updated_files": []}

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    hw = result["specs"]
    prof = result["profile"]
    print("=== THONG SO PHAN CUNG MAY NAY ===")
    print(f"  He dieu hanh : {hw['os']} | Python {hw['python_version']}")
    print(f"  CPU / RAM    : {hw['cpu_cores']} luong | {hw['ram_gb']} GB RAM | O trong {hw['disk_free_gb']} GB")
    print(f"  GPU          : {hw['gpu_name']} ({hw['vram_mb']} MB VRAM, driver {hw['driver_version'] or '--'})")
    print(f"  Phan loai    : {prof['label']}")
    print(f"  Cau hinh ap  : batch_size={prof['batch_size']} | fps={prof['fps']} | {prof['max_clips']} clip chuyen dong | PyTorch={prof['torch_cuda_tag']}")
    for w in prof.get("warnings") or []:
        print(f"  [CANH BAO]   : {w}")
    if result.get("updated_files"):
        print("  Da ghi file  :", ", ".join(result["updated_files"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
