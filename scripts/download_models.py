"""Download required MuseTalk 1.5 AI models and MediaMTX Windows binary (stdlib only)."""

from __future__ import annotations

import argparse
import io
import json
import os
import sys
import urllib.request
import zipfile
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

MODEL_FILES: tuple[tuple[str, str, int], ...] = (
    (
        "livetalking/models/musetalkV15/musetalk.json",
        "https://huggingface.co/TMElyralab/MuseTalk/resolve/main/musetalkV15/musetalk.json",
        100,
    ),
    (
        "livetalking/models/musetalkV15/unet.pth",
        "https://huggingface.co/TMElyralab/MuseTalk/resolve/main/musetalkV15/unet.pth",
        1_000_000_000,
    ),
    (
        "livetalking/models/sd-vae/config.json",
        "https://huggingface.co/stabilityai/sd-vae-ft-mse/resolve/main/config.json",
        100,
    ),
    (
        "livetalking/models/sd-vae/diffusion_pytorch_model.bin",
        "https://huggingface.co/stabilityai/sd-vae-ft-mse/resolve/main/diffusion_pytorch_model.bin",
        200_000_000,
    ),
    (
        "livetalking/models/whisper/config.json",
        "https://huggingface.co/openai/whisper-tiny/resolve/main/config.json",
        100,
    ),
    (
        "livetalking/models/whisper/preprocessor_config.json",
        "https://huggingface.co/openai/whisper-tiny/resolve/main/preprocessor_config.json",
        100,
    ),
    (
        "livetalking/models/whisper/pytorch_model.bin",
        "https://huggingface.co/openai/whisper-tiny/resolve/main/pytorch_model.bin",
        100_000_000,
    ),
    (
        "livetalking/models/face-parse-bisent/79999_iter.pth",
        "https://huggingface.co/ManyOtherFunctions/face-parse-bisent/resolve/main/79999_iter.pth",
        40_000_000,
    ),
    (
        "livetalking/models/face-parse-bisent/resnet18-5c106cde.pth",
        "https://download.pytorch.org/models/resnet18-5c106cde.pth",
        40_000_000,
    ),
)


def _download_file(url: str, dest: Path, min_bytes: int) -> None:
    if dest.is_file() and dest.stat().st_size >= min_bytes:
        print(f"  [OK] Da co san: {dest.name} ({dest.stat().st_size / (1024**2):.1f} MB)")
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    print(f"  [TAI] {dest.name} <- {url}")
    req = urllib.request.Request(url, headers={"User-Agent": "ShopeeVidAI/1.0"})
    with urllib.request.urlopen(req, timeout=120) as resp:
        total = int(resp.headers.get("Content-Length") or 0)
        done = 0
        last_pct = -1
        with tmp.open("wb") as f:
            while True:
                chunk = resp.read(1024 * 1024)
                if not chunk:
                    break
                f.write(chunk)
                done += len(chunk)
                if total > 0:
                    pct = int(done * 100 / total)
                    if pct >= last_pct + 10:
                        last_pct = pct
                        print(f"        {pct}% ({done / (1024**2):.1f} / {total / (1024**2):.1f} MB)", flush=True)
    os.replace(tmp, dest)
    print(f"  [XONG] {dest.name} ({dest.stat().st_size / (1024**2):.1f} MB)")


def download_mediamtx(root: Path) -> None:
    exe = root / "mediamtx" / "mediamtx.exe"
    if exe.is_file() and exe.stat().st_size > 10_000_000:
        print(f"  [OK] Da co san: mediamtx.exe ({exe.stat().st_size / (1024**2):.1f} MB)")
        return
    print("  [TAI] Dang tim ban MediaMTX Windows amd64 moi nhat...")
    req = urllib.request.Request(
        "https://api.github.com/repos/bluenviron/mediamtx/releases/latest",
        headers={"User-Agent": "ShopeeVidAI/1.0", "Accept": "application/vnd.github+json"},
    )
    with urllib.request.urlopen(req, timeout=20) as r:
        rel = json.loads(r.read().decode("utf-8"))
    asset_url = ""
    for a in rel.get("assets") or []:
        name = str(a.get("name", "")).lower()
        if "windows_amd64" in name and name.endswith(".zip"):
            asset_url = str(a.get("browser_download_url", ""))
            break
    if not asset_url:
        raise RuntimeError("Khong tim thay ban MediaMTX windows_amd64.zip tren GitHub Releases")

    print(f"  [TAI] {asset_url}")
    req2 = urllib.request.Request(asset_url, headers={"User-Agent": "ShopeeVidAI/1.0"})
    with urllib.request.urlopen(req2, timeout=120) as r2:
        raw_zip = r2.read()
    exe.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(raw_zip)) as zf:
        for member in zf.namelist():
            if member.lower().endswith("mediamtx.exe"):
                exe.write_bytes(zf.read(member))
                break
    if not exe.is_file():
        raise RuntimeError("Giai nen MediaMTX khong co file mediamtx.exe")
    print(f"  [XONG] mediamtx.exe ({exe.stat().st_size / (1024**2):.1f} MB)")


def main() -> int:
    parser = argparse.ArgumentParser(description="Tai MediaMTX va bo model MuseTalk 1.5 cho Shopee Vid AI")
    parser.add_argument("--root", default="", help="Thu muc goc du an")
    parser.add_argument("--skip-models", action="store_true", help="Chi tai MediaMTX (danh cho may khong co GPU NVIDIA)")
    args = parser.parse_args()

    root = Path(args.root).resolve() if args.root else Path(__file__).resolve().parent.parent
    print("=== [1/2] TAI MEDIAMTX (RTMP SERVER) ===")
    download_mediamtx(root)

    if args.skip_models:
        print("=== [2/2] BO QUA TAI MODEL MUSETALK (--skip-models) ===")
        return 0

    print("=== [2/2] TAI MODEL MUSETALK 1.5 / SD-VAE / WHISPER / FACE-PARSE (~3.8 GB) ===")
    for rel, url, min_b in MODEL_FILES:
        _download_file(root / rel, url, min_b)
    print("HOAN TAT TAI TOAN BO MODEL!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
