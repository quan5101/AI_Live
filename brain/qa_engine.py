"""Adaptive Vietnamese Q&A engine (Prefix Cache / Top-K + Built-in & Custom Relay Providers + Guardrails + CSV/XLSX import)."""

from __future__ import annotations

import csv
import html as html_lib
import io
import json
import os
import re
import sys
import time
import unicodedata
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

_SPAM_KEYWORDS = ("http://", "https://", "www.", "t.me/", "zalo", "inbox rieng", "lua dao", "scam")
_LOCAL_FALLBACK_POOL = (
    "Dạ shop vừa ghi nhận bình luận rồi ạ, anh chị ghé giỏ hàng góc trái hoặc nhắn tin để shop chốt deal nhanh nhất nha!",
    "Câu này thú vị quá trời luôn! Anh chị chờ shop một xíu hoặc ghim mã sách đang mê để em báo giá siêu hời ngay nhé!",
    "Ơ kìa mạng bên em hơi chớp nhẹ một nhịp, anh chị nhắn lại giúp em hoặc xem nhanh các đầu sách hot trong giỏ live nha!",
)
_FALLBACK_REPLY = _LOCAL_FALLBACK_POOL[0]
_DEFAULT_MODELS = {
    "deepseek": "deepseek-chat",
    "gemini": "gemini-2.5-flash-lite",
    "openai": "gpt-4o-mini",
    "claude": "claude-haiku-4-5",
}
_BUILTIN_RUNTIME = {
    "deepseek": ("https://api.deepseek.com/v1", "openai_chat"),
    "openai": ("https://api.openai.com/v1", "openai_chat"),
    "gemini": ("https://generativelanguage.googleapis.com/v1beta", "gemini_generate"),
    "claude": ("https://api.anthropic.com/v1", "anthropic_messages"),
}
_VALID_PROTOCOLS = {"openai_chat", "anthropic_messages", "gemini_generate"}
_PROVIDER_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{1,39}$")
_VALID_ACTIONS = {"reply", "chitchat", "ignore", "unanswered", "sing"}
_VALID_TONES = {"genz", "shopee_mc", "expert"}

_CHILL_POEMS: tuple[tuple[str, str], ...] = (
    (
        "poem_1",
        "Hôm nay trời nhẹ hiu hiu, tiền thì không thấy chỉ nhiều âu lo. Ngồi buồn lật sách cho đỡ tủi, đọc xong Outliers thấy đời bớt lo!",
    ),
    (
        "poem_2",
        "Trời buồn trời đổ cơn mưa, sao mình thức khuya mãi chưa giàu liền? Thôi thì tắt bớt âu phiền, mở trang Deep Work kiếm tiền từ từ!",
    ),
    (
        "poem_3",
        "Chiều buồn gió thổi lưa thưa, lương chưa kịp tới mà trưa đói rồi. Lòng buồn thì cứ ngồi chơi, nghe em đọc sách cho đời thêm chill!",
    ),
    (
        "poem_4",
        "Đời là bể khổ mênh mông, lướt mạng cả buổi vẫn không thấy người. Thôi đừng ủ ê nữa ơi, chốt ngay cuốn sách cười tươi cả ngày!",
    ),
    (
        "poem_5",
        "Gió đưa cành trúc la đà, hôm nay hơi mệt chắc là thiếu vui. Ngồi nghe em ngâm một bài, hết buồn rồi lại ghé giỏ hàng nha!",
    ),
)

_SONG_INTROS: tuple[str, ...] = (
    "Ủa rồi cả nhà ơi, lấy khăn giấy ra chuẩn bị tinh thần nghe em hát tặng bài ủ ê {title} nha!",
    "Đúng lúc tâm trạng hơi bay bổng nè, tặng ngay cả phòng live bài {title} cho đời thêm sâu lắng nhé!",
    "Không bán sách một nhịp, em chuyển nghề ca sĩ ủ ê tặng anh chị bài {title}, nghe xong nhớ đừng cười nha!",
)

_SING_KEYWORDS = (
    "hat di",
    "hat nghe",
    "hat tang",
    "tang bai hat",
    "hat u e",
    "hat mot bai",
    "hat bai",
    "ca mot bai",
    "len nhac",
    "mo nhac",
    "hat cho",
)

_COLUMN_ALIASES = {
    "code": ("ma", "ma sp", "ma san pham", "sku", "code", "id"),
    "group_stt": ("stt sp", "stt"),
    "name": ("ten", "ten sp", "ten san pham", "ten sach", "san pham", "name", "product"),
    "price": ("gia goc", "gia niem yet", "gia bia", "gia", "price", "original price"),
    "promo_price": ("gia live", "gia trong live", "gia ban", "gia km", "gia khuyen mai", "promo price", "sale price", "sale"),
    "voucher_discount": ("voucher", "giam voucher", "voucher tiktok 20k cho don 150k"),
    "voucher_price": ("gia sau voucher", "gia giam sau voucher", "voucher price"),
    "sale_pct": ("sale pct", "sale sau voucher", "giam gia", "phan tram sale"),
    "tiktok_id": ("id tiktok", "tiktok id"),
    "unit": ("don vi", "quy cach", "unit", "pack"),
    "stock": ("ton kho", "tinh trang", "trang thai", "stock", "status"),
    "aliases": ("tu khoa", "goi khac", "aliases", "keywords"),
    "highlight": ("diem noi bat", "mo ta", "dac diem", "cong dung", "highlight", "description", "kich ban gioi thieu"),
    "note": ("ghi chu", "note", "luu y"),
}

_VALID_PLATFORMS = {"shopee", "tiktok"}
_COMPLIANCE_COMMON_RULES: tuple[tuple[str, str], ...] = (
    ("zalo", "nhắn tin trên live"),
    ("facebook", "kênh chính hãng"),
    ("fb", "kênh chính hãng"),
    ("messenger", "tin nhắn trong giỏ"),
    ("instagram", "kênh chính hãng"),
    ("telegram", "tin nhắn trong giỏ"),
    ("whatsapp", "tin nhắn trong giỏ"),
    ("inbox riêng", "nhắn tin trong giỏ hàng"),
    ("nhắn riêng", "nhắn tin trong giỏ hàng"),
    ("chuyển khoản ngoài", "đặt trực tiếp trong giỏ hàng"),
    ("ck ngoài", "đặt trực tiếp trong giỏ hàng"),
    ("giao dịch ngoài", "đặt trực tiếp trong giỏ hàng"),
    ("số điện thoại", "tin nhắn shop"),
    ("rẻ nhất thị trường", "giá ưu đãi trên live"),
    ("rẻ nhất việt nam", "giá ưu đãi trên live"),
    ("rẻ nhất", "giá rất hời"),
    ("cam kết 100%", "được rất nhiều độc giả đánh giá cao"),
    ("chắc chắn 100%", "rất đáng trải nghiệm"),
    ("chữa khỏi bệnh", "hỗ trợ cải thiện sức khỏe"),
    ("chữa bệnh", "bổ sung kiến thức sức khỏe"),
    ("trị bệnh", "bổ sung kiến thức sức khỏe"),
)
_COMPLIANCE_SHOPEE_RULES: tuple[tuple[str, str], ...] = (
    ("tiktok shop", "giỏ hàng live"),
    ("tiktok", "sàn khác"),
    ("tik tok", "sàn khác"),
    ("lazada", "sàn khác"),
    ("tiki", "sàn khác"),
    ("sendo", "sàn khác"),
)
_COMPLIANCE_TIKTOK_RULES: tuple[tuple[str, str], ...] = (
    ("shopee live", "phiên live này"),
    ("shopee", "sàn khác"),
    ("lazada", "sàn khác"),
    ("tiki", "sàn khác"),
    ("sendo", "sàn khác"),
)
_PURCHASE_INTENT_KEYWORDS: tuple[str, ...] = (
    "gia", "bao nhieu", "bn", "voucher", "ma", "giam", "combo", "link", "gio hang",
    "mua", "chot", "dat", "ship", "freeship", "con hang", "sach", "cuon", "tap", "bo", "deal", "flash",
)
_SKU_TOKEN_RE = re.compile(r"\b(?:sp|s)\d{1,3}\b", re.IGNORECASE)
_DEEP_BOOK_KEYWORDS: tuple[str, ...] = (
    "tac gia", "dich gia", "bao nhieu trang", "so trang", "nha xuat ban", "nxb",
    "bia cung", "bia mem", "kich thuoc", "noi dung", "tom tat", "viet ve gi", "review",
    "chuong", "hinh thuc", "day khong", "mong khong",
    "chi tiet", "bai hoc", "hay khong", "nen doc", "danh cho ai", "noi ve gi",
    "review ky", "review sau", "gioi thieu ky",
)
_ALPHABOOKS_HOSTS = {"shop.alphabooks.vn", "www.shop.alphabooks.vn"}
_BODY_BOILERPLATE_NORM = {
    "xem them", "thu gon", "doc them", "danh gia san pham", "mo ta san pham", "binh luan",
    "xem tat ca", "chia se", "yeu thich",
}
_KEY_POINT_MARKERS = ("noi dung", "tieu bieu", "diem noi bat", "bai hoc", "chuong", "kham pha")
_TARGET_READER_MARKERS = ("danh cho ai", "doi tuong", "phu hop voi", "ai nen doc")
_SPOTLIGHT_BEATS: tuple[dict[str, str], ...] = (
    {"stage": "hook", "clip": "act_lean_curious", "tone": "shopee_mc"},
    {"stage": "insights", "clip": "act_count_points", "tone": "expert"},
    {"stage": "audience", "clip": "act_two_hands", "tone": "shopee_mc"},
    {"stage": "offer", "clip": "act_point_cart", "tone": "shopee_mc"},
)
_BOOK_MENTION_KEYWORDS: tuple[str, ...] = ("sach", "cuon", "quyen", "tap", "bo sach", "tac gia")
_QUERY_STOPWORDS = {
    "cuon", "sach", "quyen", "cho", "em", "hoi", "shop", "oi", "gia", "bao", "nhieu", "sao",
    "la", "ai", "co", "khong", "duoc", "nhu", "the", "nao", "noi", "dung", "ve", "gi", "tom",
    "tat", "tac", "gia", "so", "trang", "bia", "cung", "mem", "nxb", "nha", "xuat", "ban",
    "kich", "thuoc", "minh", "anh", "chi", "nha", "nhe", "a", "va", "cua", "nay", "kia",
}


def _is_alphabooks_url(raw: str) -> bool:
    s = (raw or "").strip()
    if not s:
        return False
    try:
        parsed = urlparse(s)
    except Exception:
        return False
    host = (parsed.hostname or "").lower()
    return parsed.scheme in ("http", "https") and host in _ALPHABOOKS_HOSTS


def _strip_html_to_lines(html_chunk: str) -> list[str]:
    if not html_chunk:
        return []
    s = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", html_chunk, flags=re.S | re.I)
    s = re.sub(r"</(?:p|div|li|h[1-6]|tr)[^>]*>|<br\s*/?>", "\n", s, flags=re.I)
    s = re.sub(r"<[^>]+>", "", s)
    s = html_lib.unescape(s).replace("\xa0", " ")
    out: list[str] = []
    for raw_ln in s.splitlines():
        ln = re.sub(r"\s+", " ", raw_ln).strip()
        if not ln:
            continue
        if ln.startswith("id="):
            continue
        if normalize_vi(ln) in _BODY_BOILERPLATE_NORM:
            continue
        out.append(ln)
    return out


def _extract_deep_body(html_text: str, book_title: str = "") -> tuple[str, list[str], str]:
    """Extract (full_description, key_points, target_readers) from Nhanh.vn product HTML body."""
    if not html_text:
        return "", [], ""
    idx = html_text.find('id="pills-tabContent"')
    if idx != -1:
        chunk_start = html_text.find(">", idx)
        chunk = html_text[chunk_start + 1 : chunk_start + 22000] if chunk_start != -1 else html_text[idx : idx + 22000]
    else:
        m = re.search(r'class="[^"]*max-height-content[^"]*"[^>]*>', html_text, flags=re.I)
        if not m:
            return "", [], ""
        chunk = html_text[m.end() : m.end() + 22000]

    end_m = re.search(
        r'(?:<div[^>]*class="[^"]*(?:product-relate|box-view|comment-product|review-product|section-)[^"]*"|</footer>)',
        chunk,
        flags=re.I,
    )
    if end_m:
        chunk = chunk[: end_m.start()]

    lines = _strip_html_to_lines(chunk)
    if not lines:
        return "", [], ""

    full_desc = "\n".join(lines)
    if len(full_desc) > 2800:
        cut = full_desc[:2797]
        if "\n" in cut[2200:]:
            full_desc = cut.rsplit("\n", 1)[0].strip()
        else:
            full_desc = cut.rsplit(" ", 1)[0].rstrip(",.;:-") + "..."

    title_norm = normalize_vi(book_title.split(" - ")[0]) if book_title else ""

    # Target readers: 1-2 lines following marker
    target_lines: list[str] = []
    for i, ln in enumerate(lines):
        ln_norm = normalize_vi(ln)
        if any(mk in ln_norm for mk in _TARGET_READER_MARKERS):
            # If the marker line itself has useful content after ':' include it
            if ":" in ln:
                tail = ln.split(":", 1)[1].strip()
                if len(tail) >= 20:
                    target_lines.append(tail)
            for nxt in lines[i + 1 : i + 3]:
                nxt_norm = normalize_vi(nxt)
                if len(nxt) < 15 or any(mk in nxt_norm for mk in _TARGET_READER_MARKERS):
                    continue
                target_lines.append(nxt)
                if sum(len(x) for x in target_lines) >= 240:
                    break
            break
    target_readers = " ".join(target_lines).strip()
    if len(target_readers) > 320:
        target_readers = target_readers[:317].rsplit(" ", 1)[0].rstrip(",.;:-") + "..."

    # Key points: prioritize lines inside explicit content/insight sections over generic intro questions
    zone_items: list[str] = []
    other_questions: list[str] = []
    general: list[str] = []
    in_insight_zone = False
    for ln in lines:
        ln_norm = normalize_vi(ln)
        if any(mk in ln_norm for mk in _KEY_POINT_MARKERS) and len(ln) < 90:
            in_insight_zone = True
            continue
        if any(mk in ln_norm for mk in _TARGET_READER_MARKERS) and len(ln) < 90:
            in_insight_zone = False
            continue
        if ln_norm.startswith("gioi thieu cuon sach") or ln_norm.startswith("gioi thieu sach"):
            continue
        if title_norm and (ln_norm == title_norm or (len(ln_norm) <= len(title_norm) + 12 and title_norm in ln_norm)):
            continue
        if not (35 <= len(ln) <= 220):
            continue
        cleaned_ln = ln.lstrip("-•*–✓ ").strip()
        if in_insight_zone:
            zone_items.append(cleaned_ln)
        elif "?" in ln or ln.startswith(("-", "•", "*", "–", "✓")):
            other_questions.append(cleaned_ln)
        else:
            general.append(cleaned_ln)

    key_points: list[str] = []
    seen_kp: set[str] = set()
    for cand in [*zone_items, *other_questions, *general]:
        ck = normalize_vi(cand)
        if not ck or ck in seen_kp:
            continue
        seen_kp.add(ck)
        key_points.append(cand)
        if len(key_points) >= 5:
            break

    return full_desc, key_points, target_readers


def _pick_best_alphabooks_link(query: str, links: list[str]) -> str | None:
    """Rank search result links to pick the exact single book over unrelated combo bundles."""
    if not links:
        return None
    q_norm = normalize_vi_search(query)
    is_combo_q = any(w in q_norm for w in ("combo", "bo sach", "bo ", "tuyen tap", "tron bo"))
    q_tokens = [t for t in q_norm.split() if len(t) >= 2 and t not in _QUERY_STOPWORDS]
    if not q_tokens:
        q_tokens = [t for t in q_norm.split() if len(t) >= 2]
    prefix_2 = "-".join(q_tokens[:2]) if len(q_tokens) >= 2 else ""

    best_link: str | None = None
    best_score = -10**9
    for link in links:
        low = link.lower()
        slug = re.sub(r"^/+", "", low)
        slug = re.sub(r"-p\d+\.html.*$", "", slug)
        slug_tokens = set(re.sub(r"[^a-z0-9-]+", "-", slug).split("-"))
        score = 0.0
        for tok in q_tokens:
            if tok in slug_tokens:
                score += 12.0
            elif tok in slug:
                score += 4.0
        if prefix_2 and slug.startswith(prefix_2):
            score += 15.0
        is_bundle = low.startswith(("/combo-", "/bo-sach-", "/tron-bo-"))
        if is_bundle:
            score += 20.0 if is_combo_q else -40.0
        score -= 0.15 * len(slug_tokens)
        if score > best_score:
            best_score = score
            best_link = link
    return best_link


def parse_alphabooks_product_html(html_text: str, url: str = "") -> dict[str, Any]:
    """Parse structured book info (author, pages, publisher, cover, summary, deep body) from shop.alphabooks.vn HTML."""
    out: dict[str, Any] = {
        "name": "",
        "author": "",
        "translator": "",
        "publisher": "",
        "pages": "",
        "size": "",
        "cover_type": "",
        "summary": "",
        "full_description": "",
        "key_points": [],
        "target_readers": "",
        "cover_url": "",
        "price": 0,
        "web_url": url,
    }
    if not html_text:
        return out

    # 1. JSON-LD Product block
    for m in re.finditer(r'<script[^>]*ld\+json[^>]*>(.*?)</script>', html_text, flags=re.S | re.I):
        raw_ld = html_lib.unescape(m.group(1).strip())
        try:
            data = json.loads(raw_ld)
        except Exception:
            continue
        objs = data if isinstance(data, list) else [data]
        for obj in objs:
            if not isinstance(obj, dict) or obj.get("@type") != "Product":
                continue
            out["name"] = out["name"] or str(obj.get("name", "") or "").strip()
            out["web_url"] = out["web_url"] or str(obj.get("url", "") or "").strip()
            img = obj.get("image")
            if isinstance(img, list) and img:
                out["cover_url"] = out["cover_url"] or str(img[0]).strip()
            elif isinstance(img, str) and img.strip():
                out["cover_url"] = out["cover_url"] or img.strip()
            offers = obj.get("offers")
            if isinstance(offers, dict) and offers.get("price"):
                out["price"] = out["price"] or parse_price_vnd(offers.get("price"))

    # 2. Fallback title & cover from HTML
    if not out["name"]:
        tm = re.search(r"<h1[^>]*>(.*?)</h1>", html_text, flags=re.S | re.I)
        if tm:
            out["name"] = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", html_lib.unescape(tm.group(1)))).strip()
    if not out["cover_url"]:
        im = re.search(r'https://pos\.nvncdn\.com/[^"\'\s]+?\.(?:jpg|jpeg|png|webp)', html_text, flags=re.I)
        if im:
            out["cover_url"] = im.group(0)

    # 3. Nhanh.vn spec table
    for k_raw, v_raw in re.findall(r"<tr[^>]*>\s*<t[dh][^>]*>(.*?)</t[dh]>\s*<t[dh][^>]*>(.*?)</t[dh]>", html_text, flags=re.S | re.I):
        k = normalize_vi(re.sub(r"<[^>]+>", "", html_lib.unescape(k_raw)))
        v = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", html_lib.unescape(v_raw))).replace("\xa0", " ").strip()
        if not v:
            continue
        if "tac gia" in k and not out["author"]:
            out["author"] = v
        elif "dich gia" in k and not out["translator"]:
            out["translator"] = v
        elif ("nha xuat ban" in k or k == "nxb") and not out["publisher"]:
            out["publisher"] = v
        elif "so trang" in k and not out["pages"]:
            out["pages"] = v
        elif "kich thuoc" in k and not out["size"]:
            out["size"] = v
        elif "hinh thuc" in k and not out["cover_type"]:
            out["cover_type"] = v

    # 4. Meta description summary + deep HTML body
    md = re.search(r'name="description"[^>]*content="([^"]+)"', html_text, flags=re.I)
    if md:
        desc = re.sub(r"\s+", " ", html_lib.unescape(md.group(1))).strip()
        if len(desc) > 320:
            desc = desc[:317].rsplit(" ", 1)[0].rstrip(",.;:-") + "..."
        out["summary"] = desc
    full_desc, key_points, target_readers = _extract_deep_body(html_text, book_title=out["name"])
    out["full_description"] = full_desc
    out["key_points"] = key_points
    out["target_readers"] = target_readers
    if not out["summary"] and full_desc:
        flat = re.sub(r"\s+", " ", full_desc).strip()
        out["summary"] = flat[:277].rsplit(" ", 1)[0].rstrip(",.;:-") + "..." if len(flat) > 280 else flat
    return out


def extract_google_sheet_export_url(sheet_url: str) -> str:
    """Convert a Google Sheet share URL or raw ID into its public CSV export URL."""
    raw = (sheet_url or "").strip()
    if not raw:
        raise ValueError("Chưa nhập link Google Sheet")
    m = re.search(r"/spreadsheets/d/([a-zA-Z0-9-_]+)", raw)
    if m:
        sheet_id = m.group(1)
    elif re.fullmatch(r"[a-zA-Z0-9-_]{20,}", raw):
        sheet_id = raw
    else:
        raise ValueError("Link Google Sheet không hợp lệ (cần chứa /spreadsheets/d/...)")
    gid_m = re.search(r"[?#&]gid=(\d+)", raw)
    url = f"https://docs.google.com/spreadsheets/d/{sheet_id}/export?format=csv"
    if gid_m:
        url += f"&gid={gid_m.group(1)}"
    return url

_MONEY_PATTERN = re.compile(
    r"(?<!\w)(\d{1,3}(?:[.,]\d{3})+|\d+(?:[.,]\d+)?)\s*(triệu|trieu|tr|nghìn|nghin|ngàn|ngan|k|đồng|dong|vnđ|vnd|đ|d)(?![a-zA-Z0-9])",
    re.IGNORECASE,
)


_EMOJI_RE = re.compile(r"[\U00010000-\U0010FFFF\u2600-\u27BF\uFE0F\u200D]")


def strip_tts_emojis(text: str) -> str:
    """Remove emojis/pictographs and collapse extra spaces so TTS never stutters."""
    if not text:
        return ""
    cleaned = _EMOJI_RE.sub("", text)
    lines = [re.sub(r"[ \t]{2,}", " ", ln).strip() for ln in cleaned.splitlines()]
    return "\n".join(ln for ln in lines if ln).strip()


def normalize_vi(text: str) -> str:
    """Lowercase, strip Vietnamese diacritics, collapse punctuation & whitespace."""
    if not text:
        return ""
    text = text.replace("đ", "d").replace("Đ", "D")
    nfd = unicodedata.normalize("NFD", text)
    no_marks = "".join(ch for ch in nfd if unicodedata.category(ch) != "Mn")
    cleaned = re.sub(r"[^a-z0-9\s]", " ", no_marks.lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def normalize_vi_search(text: str) -> str:
    """Search-friendly normalization treating trailing Vietnamese 'y' and 'i' equivalently."""
    return re.sub(r"y\b", "i", normalize_vi(text))


def format_vnd(amount: int | float) -> str:
    val = int(round(amount))
    if val >= 1000 and val % 1000 == 0:
        return f"{val // 1000} nghìn"
    return f"{val:,} đồng".replace(",", ".")


def mask_secret(key: str) -> str:
    k = (key or "").strip()
    if not k:
        return ""
    if len(k) < 10:
        return "****"
    return f"{k[:4]}...{k[-4:]}"


def parse_price_vnd(raw: Any) -> int:
    """Parse flexible Vietnamese price strings like '59.000đ', '59k', '1,2tr', 59000 -> int VND."""
    if raw is None:
        return 0
    if isinstance(raw, (int, float)):
        return max(0, int(round(raw)))
    s = str(raw).strip().lower()
    if not s:
        return 0
    m = _MONEY_PATTERN.search(s)
    if m:
        return _money_token_to_int(m.group(1), m.group(2))
    digits = re.sub(r"[^\d]", "", s)
    return int(digits) if digits else 0


def _money_token_to_int(num_str: str, unit_str: str) -> int:
    unit = normalize_vi(unit_str)
    s = num_str.strip()
    if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", s):
        val = float(re.sub(r"[.,]", "", s))
    else:
        val = float(s.replace(",", "."))

    if unit in ("trieu", "tr"):
        return int(round(val * 1_000_000))
    if unit in ("nghin", "ngan", "k"):
        return int(round(val * 1_000))
    return int(round(val))


def extract_vnd_amounts(text: str) -> list[int]:
    """Extract all monetary values mentioned in Vietnamese text as integer VND."""
    amounts: list[int] = []
    for m in _MONEY_PATTERN.finditer(text or ""):
        unit_norm = normalize_vi(m.group(2))
        num_raw = m.group(1)
        val = _money_token_to_int(num_raw, m.group(2))
        if unit_norm == "d" and "." not in num_raw and "," not in num_raw and val < 1000:
            continue
        if val >= 1000:
            amounts.append(val)
    return amounts


def _join_endpoint(base_url: str, path: str, ensure_v1: bool = False) -> str:
    b = (base_url or "").strip().rstrip("/")
    if ensure_v1 and not re.search(r"/v1(?:beta\d*)?$", b, flags=re.IGNORECASE):
        b = f"{b}/v1"
    return f"{b}/{path.lstrip('/')}"


class CommentFilter:
    """Drops empty/emoji/spam comments, dedupes repeats within a window, flags stale items."""

    def __init__(self, dedupe_window_sec: float = 30.0, max_age_sec: float = 45.0) -> None:
        self.dedupe_window_sec = dedupe_window_sec
        self.max_age_sec = max_age_sec
        self._recent: dict[str, float] = {}

    def is_stale(self, created_at: float, now: float | None = None) -> bool:
        cur = time.time() if now is None else now
        return (cur - created_at) > self.max_age_sec

    def check(self, text: str, now: float | None = None) -> tuple[bool, str]:
        cur = time.time() if now is None else now
        raw_lower = (text or "").lower()
        norm = normalize_vi(text)
        if len(norm) < 2:
            return False, "too_short_or_emoji"
        if any(bad in raw_lower or bad in norm for bad in _SPAM_KEYWORDS):
            return False, "spam_keyword"

        cutoff = cur - self.dedupe_window_sec
        self._recent = {k: ts for k, ts in self._recent.items() if ts >= cutoff}

        if norm in self._recent:
            return False, "duplicate_within_window"

        self._recent[norm] = cur
        return True, "ok"


@dataclass
class QAResult:
    answer: str
    layer: str  # "llm:<provider>" | "rule_catalog" | "rule_faq" | "fallback"
    latency_ms: float
    matched_id: str | None = None
    action: str = "reply"  # "reply" | "chitchat" | "ignore"
    tone: str = "shopee_mc"  # "genz" | "shopee_mc" | "expert"
    sku: str | None = None
    price_guarded: bool = False
    compliance_hits: list[str] = field(default_factory=list)


class QAEngine:
    def __init__(
        self,
        data_dir: Path,
        unanswered_csv: Path,
        llm_provider: str | None = None,
        llm_api_key: str | None = None,
        llm_model: str | None = None,
        fallback_provider: str | None = None,
        fallback_api_key: str | None = None,
        fallback_model: str | None = None,
        primary_timeout_sec: float | None = None,
        fallback_timeout_sec: float | None = None,
        prefix_cache_threshold: int = 120,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.unanswered_csv = Path(unanswered_csv)

        self.llm_provider = (llm_provider if llm_provider is not None else os.getenv("LLM_PROVIDER", "none")).strip().lower()
        self.llm_api_key = (llm_api_key if llm_api_key is not None else os.getenv("LLM_API_KEY", "")).strip()
        self.llm_model = (llm_model if llm_model is not None else os.getenv("LLM_MODEL", "")).strip()

        self.fallback_provider = (
            fallback_provider if fallback_provider is not None else os.getenv("LLM_FALLBACK_PROVIDER", "none")
        ).strip().lower()
        self.fallback_api_key = (
            fallback_api_key if fallback_api_key is not None else os.getenv("LLM_FALLBACK_API_KEY", "")
        ).strip()
        self.fallback_model = (
            fallback_model if fallback_model is not None else os.getenv("LLM_FALLBACK_MODEL", "")
        ).strip()

        self.primary_timeout_sec = float(
            primary_timeout_sec if primary_timeout_sec is not None else os.getenv("LLM_PRIMARY_TIMEOUT", "10.0")
        )
        self.fallback_timeout_sec = float(
            fallback_timeout_sec if fallback_timeout_sec is not None else os.getenv("LLM_FALLBACK_TIMEOUT", "10.0")
        )
        self.prefix_cache_threshold = int(prefix_cache_threshold)
        self._http: httpx.AsyncClient | None = None
        self._fallback_idx = 0
        self._poem_idx = 0
        self._song_intro_idx = 0

        self.catalog: list[dict[str, Any]] = []
        self.faq: list[dict[str, Any]] = []
        self.idle_script: list[str] = []
        self.custom_providers: list[dict[str, Any]] = []
        self.compliance: dict[str, Any] = {"enabled": True, "platform": "shopee", "custom_rules": []}
        self.user_memory_enabled: bool = True
        self.web_lookup_enabled: bool = True
        self._web_cache: dict[str, dict[str, Any]] = {}
        self._user_memory: dict[str, deque[tuple[float, str, str]]] = {}
        self.usage_dir: Path = self.unanswered_csv.parent
        self.budget: dict[str, Any] = {"auto_fallback": False, "llm_daily_limit": 0}
        self._llm_usage_cache: dict[str, Any] = {"date": "", "llm_calls": 0, "director_calls": 0, "est_chars": 0}
        self.reload_data()

    def _get_http_client(self) -> httpx.AsyncClient:
        if self._http is None or self._http.is_closed:
            self._http = httpx.AsyncClient(
                limits=httpx.Limits(max_connections=10, max_keepalive_connections=5)
            )
        return self._http

    def _next_fallback_reply(self) -> str:
        msg = _LOCAL_FALLBACK_POOL[self._fallback_idx % len(_LOCAL_FALLBACK_POOL)]
        self._fallback_idx += 1
        return msg

    @property
    def chill_poems(self) -> tuple[tuple[str, str], ...]:
        return _CHILL_POEMS

    def next_chill_poem(self) -> tuple[str, str]:
        item = _CHILL_POEMS[self._poem_idx % len(_CHILL_POEMS)]
        self._poem_idx += 1
        return item

    def next_song_intro(self, title: str = "siêu ủ ê") -> str:
        tpl = _SONG_INTROS[self._song_intro_idx % len(_SONG_INTROS)]
        self._song_intro_idx += 1
        clean_title = re.sub(r"[_-]+", " ", (title or "").strip()) or "siêu ủ ê"
        return tpl.format(title=clean_title)

    @staticmethod
    def _is_sing_request(norm: str) -> bool:
        s = normalize_vi(norm)
        return any(re.search(rf"\b{re.escape(kw)}\b", s) for kw in _SING_KEYWORDS)

    def reload_data(self) -> dict[str, int]:
        self.catalog = self._load_json(self.data_dir / "catalog.json", [])
        self.faq = self._load_json(self.data_dir / "faq.json", [])
        self.idle_script = self._load_json(self.data_dir / "idle_script.json", [])
        self.custom_providers = self._load_json(self.data_dir / "llm_providers.json", [])
        raw_wc = self._load_json(self.data_dir / "web_book_cache.json", {})
        self._web_cache = raw_wc if isinstance(raw_wc, dict) else {}
        raw_comp = self._load_json(self.data_dir / "compliance.json", None)
        if isinstance(raw_comp, dict):
            plat = str(raw_comp.get("platform", "shopee")).strip().lower()
            if plat not in _VALID_PLATFORMS:
                plat = "shopee"
            rules_in = raw_comp.get("custom_rules", [])
            clean_rules: list[dict[str, str]] = []
            if isinstance(rules_in, list):
                for r in rules_in:
                    if isinstance(r, dict) and str(r.get("pattern", "")).strip():
                        clean_rules.append({
                            "pattern": str(r.get("pattern", "")).strip(),
                            "replacement": str(r.get("replacement", "")).strip() or "sản phẩm chính hãng",
                        })
            self.compliance = {
                "enabled": bool(raw_comp.get("enabled", True)),
                "platform": plat,
                "custom_rules": clean_rules,
            }
        else:
            self.compliance = {"enabled": True, "platform": "shopee", "custom_rules": []}
        return {
            "catalog": len(self.catalog),
            "faq": len(self.faq),
            "idle_script": len(self.idle_script),
            "custom_providers": len(self.custom_providers),
        }

    # ── Compliance Guardrail (Shopee / TikTok) & Purchase-Intent ──────────

    def _active_platform_rules(self) -> tuple[tuple[str, str], ...]:
        plat = str(self.compliance.get("platform", "shopee")).lower()
        return _COMPLIANCE_TIKTOK_RULES if plat == "tiktok" else _COMPLIANCE_SHOPEE_RULES

    def get_compliance_config(self) -> dict[str, Any]:
        plat = str(self.compliance.get("platform", "shopee")).lower()
        plat_rules = self._active_platform_rules()
        return {
            "enabled": bool(self.compliance.get("enabled", True)),
            "platform": plat if plat in _VALID_PLATFORMS else "shopee",
            "custom_rules": list(self.compliance.get("custom_rules", [])),
            "builtin_common_count": len(_COMPLIANCE_COMMON_RULES),
            "builtin_platform_count": len(plat_rules),
            "builtin_preview": [
                {"pattern": p, "replacement": r} for p, r in (*plat_rules, *_COMPLIANCE_COMMON_RULES)
            ],
        }

    def update_compliance_config(
        self,
        enabled: bool | None = None,
        platform: str | None = None,
        custom_rules: list[dict[str, str]] | None = None,
        persist: bool = True,
    ) -> dict[str, Any]:
        if enabled is not None:
            self.compliance["enabled"] = bool(enabled)
        if platform is not None:
            plat = str(platform).strip().lower()
            if plat not in _VALID_PLATFORMS:
                raise ValueError(f"Sàn không hợp lệ: {platform} (chỉ hỗ trợ shopee hoặc tiktok)")
            self.compliance["platform"] = plat
        if custom_rules is not None:
            cleaned: list[dict[str, str]] = []
            for r in custom_rules:
                if not isinstance(r, dict):
                    continue
                pat = str(r.get("pattern", "")).strip()
                rep = str(r.get("replacement", "")).strip() or "nhắn tin trong giỏ hàng"
                if pat:
                    cleaned.append({"pattern": pat, "replacement": rep})
            self.compliance["custom_rules"] = cleaned
        if persist:
            self._save_json_atomic(self.data_dir / "compliance.json", self.compliance)
        return self.get_compliance_config()

    @staticmethod
    def _build_vi_accent_pattern(phrase: str) -> str:
        """Build regex matching Vietnamese phrase case-insensitively and with or without diacritics."""
        acc_map = {
            "a": "[aàáạảãâầấậẩẫăằắặẳẵ]",
            "e": "[eèéẹẻẽêềếệểễ]",
            "i": "[iìíịỉĩ]",
            "o": "[oòóọỏõôồốộổỗơờớợởỡ]",
            "u": "[uùúụủũưừứựửữ]",
            "y": "[yỳýỵỷỹ]",
            "d": "[dđ]",
        }
        parts: list[str] = []
        for ch in (phrase or "").strip():
            if ch.isspace():
                parts.append(r"\s+")
                continue
            low = ch.lower()
            if low in acc_map:
                parts.append(acc_map[low])
            elif ch in "àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ":
                parts.append(re.escape(low))
            else:
                parts.append(re.escape(ch))
        body = "".join(parts)
        return rf"(?<![0-9a-zA-ZÀ-ỹ]){body}(?![0-9a-zA-ZÀ-ỹ])"

    def sanitize_compliance(self, text: str) -> tuple[str, list[str]]:
        """Scrub platform-restricted terms before TTS while preserving natural Vietnamese flow."""
        if not text or not self.compliance.get("enabled", True):
            return text, []

        merged: list[tuple[str, str]] = [
            *self._active_platform_rules(),
            *_COMPLIANCE_COMMON_RULES,
            *((str(r.get("pattern", "")).strip(), str(r.get("replacement", "")).strip()) for r in self.compliance.get("custom_rules", [])),
        ]
        # Longer phrases first so 'rẻ nhất thị trường' wins over 'rẻ nhất'
        dedup: dict[str, tuple[str, str]] = {}
        for pat, rep in merged:
            if not pat:
                continue
            dedup[pat.lower()] = (pat, rep)
        ordered = sorted(dedup.values(), key=lambda x: len(x[0]), reverse=True)

        cleaned = text
        hits: list[str] = []
        for pat, rep in ordered:
            # Skip already-applied safe phrase if custom rule targets same text
            regex = re.compile(self._build_vi_accent_pattern(pat), flags=re.IGNORECASE)
            if regex.search(cleaned):
                hits.append(pat)
                cleaned = regex.sub(rep, cleaned)
        cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
        return cleaned, hits

    def is_purchase_intent(self, text: str) -> bool:
        """Detect high-intent buyer comments so they jump ahead in the VIP queue lane."""
        norm = normalize_vi_search(text)
        if not norm:
            return False
        if _SKU_TOKEN_RE.search(norm):
            return True
        for kw in _PURCHASE_INTENT_KEYWORDS:
            if re.search(rf"\b{re.escape(kw)}\b", norm):
                return True
        return self._match_catalog(norm) is not None

    # ── Short-Term User Memory & Daily LLM Usage Tracker ──────────────────

    def _usage_file_path(self) -> Path:
        return self.usage_dir / f"llm_usage_{datetime.now().strftime('%Y%m%d')}.json"

    def _ensure_llm_usage_loaded(self) -> dict[str, Any]:
        today = datetime.now().strftime("%Y-%m-%d")
        if self._llm_usage_cache.get("date") != today:
            p = self._usage_file_path()
            loaded: dict[str, Any] | None = None
            if p.exists():
                try:
                    raw = json.loads(p.read_text(encoding="utf-8"))
                    if isinstance(raw, dict) and raw.get("date") == today:
                        loaded = raw
                except Exception:
                    loaded = None
            self._llm_usage_cache = loaded or {
                "date": today,
                "llm_calls": 0,
                "director_calls": 0,
                "est_chars": 0,
            }
        return self._llm_usage_cache

    def record_llm_usage(self, kind: str = "comment", chars: int = 0) -> None:
        u = self._ensure_llm_usage_loaded()
        if kind == "director":
            u["director_calls"] = int(u.get("director_calls", 0)) + 1
        else:
            u["llm_calls"] = int(u.get("llm_calls", 0)) + 1
        u["est_chars"] = int(u.get("est_chars", 0)) + max(0, int(chars))
        try:
            self._save_json_atomic(self._usage_file_path(), u)
        except Exception:
            pass

    def get_llm_usage(self) -> dict[str, Any]:
        u = dict(self._ensure_llm_usage_loaded())
        u["total_calls"] = int(u.get("llm_calls", 0)) + int(u.get("director_calls", 0))
        u["budget"] = dict(self.budget)
        u["budget_exceeded"] = self.is_llm_budget_exceeded()
        return u

    def is_llm_budget_exceeded(self) -> bool:
        if not self.budget.get("auto_fallback", False):
            return False
        limit = int(self.budget.get("llm_daily_limit", 0) or 0)
        if limit <= 0:
            return False
        u = self._ensure_llm_usage_loaded()
        total = int(u.get("llm_calls", 0)) + int(u.get("director_calls", 0))
        return total >= limit

    def get_user_history(self, user: str, ttl_sec: float = 600.0) -> list[tuple[str, str]]:
        key = normalize_vi(user)
        if not key or key not in self._user_memory:
            return []
        cutoff = time.time() - ttl_sec
        dq = self._user_memory[key]
        kept = [(ts, q, a) for ts, q, a in dq if ts >= cutoff]
        if not kept:
            self._user_memory.pop(key, None)
            return []
        if len(kept) != len(dq):
            self._user_memory[key] = deque(kept, maxlen=5)
        return [(q, a) for _, q, a in kept]

    def record_user_turn(self, user: str, question: str, answer: str) -> None:
        key = normalize_vi(user)
        if not key or not question or not answer:
            return
        if key not in self._user_memory:
            if len(self._user_memory) >= 200:
                oldest_key = next(iter(self._user_memory))
                self._user_memory.pop(oldest_key, None)
            self._user_memory[key] = deque(maxlen=5)
        self._user_memory[key].append((time.time(), question.strip()[:140], answer.strip()[:180]))

    # ── Alpha Books Web Lookup (shop.alphabooks.vn) ───────────────────────

    @staticmethod
    def _clean_book_search_query(text: str) -> str:
        raw = re.sub(r"[?!.,;:()\[\]{}\"']", " ", text or "")
        tokens = [t for t in raw.split() if t.strip()]
        kept = [t for t in tokens if normalize_vi(t) not in _QUERY_STOPWORDS and len(t) >= 2]
        return " ".join(kept[:6]).strip()

    def _is_deep_book_question(self, question: str) -> bool:
        norm = normalize_vi_search(question)
        return bool(norm and any(kw in norm for kw in _DEEP_BOOK_KEYWORDS))

    def _needs_web_book_lookup(self, question: str, matched_item: dict[str, Any] | None) -> str | None:
        norm = normalize_vi_search(question)
        if not norm:
            return None
        asks_deep = any(kw in norm for kw in _DEEP_BOOK_KEYWORDS)
        if matched_item is not None:
            if asks_deep and not matched_item.get("full_description"):
                title = str(matched_item.get("name", "")).split(" - ")[0].strip()
                return title or None
            return None
        # Not in 67-book catalog: only search web when question looks like a book query
        mentions_book = any(re.search(rf"\b{re.escape(kw)}\b", norm) for kw in _BOOK_MENTION_KEYWORDS)
        if mentions_book or asks_deep:
            q = self._clean_book_search_query(question)
            if len(q.split()) >= 2 or len(q) >= 5:
                return q
        return None

    @staticmethod
    def format_web_book_context(info: dict[str, Any], deep: bool = False) -> str:
        parts: list[str] = []
        if info.get("name"):
            parts.append(f"Tên: {info['name']}")
        if info.get("author"):
            parts.append(f"Tác giả: {info['author']}")
        if info.get("translator"):
            parts.append(f"Dịch giả: {info['translator']}")
        if info.get("publisher"):
            parts.append(f"NXB: {info['publisher']}")
        if info.get("pages"):
            parts.append(f"Số trang: {info['pages']}")
        if info.get("cover_type"):
            parts.append(f"Hình thức: {info['cover_type']}")
        if info.get("summary"):
            parts.append(f"Tóm tắt: {info['summary']}")
        kps = [str(p).strip() for p in (info.get("key_points") or []) if str(p).strip()]
        if deep:
            if kps:
                parts.append("Ý chính đắt giá: " + " ; ".join(kps[:4]))
            if info.get("target_readers"):
                parts.append(f"Ai nên đọc: {info['target_readers']}")
            if info.get("full_description"):
                parts.append(f"Nội dung chi tiết: {str(info['full_description'])[:1400]}")
        elif kps:
            parts.append("Ý chính: " + " ; ".join(kps[:2]))
        return " | ".join(parts)

    async def lookup_alphabooks_web(self, query: str, timeout_sec: float = 6.0, force_refresh: bool = False) -> dict[str, Any] | None:
        q = (query or "").strip()
        if not q:
            return None
        is_url = q.lower().startswith(("http://", "https://"))
        if is_url:
            if not _is_alphabooks_url(q):
                return None
            cache_key = f"url:{q.split('?')[0].rstrip('/').lower()}"
        else:
            cache_key = normalize_vi_search(q)
            if not cache_key:
                return None

        cached = self._web_cache.get(cache_key)
        if (
            not force_refresh
            and isinstance(cached, dict)
            and "full_description" in cached
            and (time.time() - float(cached.get("_cached_at", 0))) < 86400
        ):
            data = dict(cached)
            data.pop("_cached_at", None)
            return data if data.get("name") else None

        try:
            client = self._get_http_client()
            headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AlphaBooksLive/1.0"}
            if is_url:
                prod_url = q
            else:
                search_res = await client.get(
                    "https://shop.alphabooks.vn/search",
                    params={"q": q},
                    headers=headers,
                    follow_redirects=True,
                    timeout=timeout_sec,
                )
                if search_res.status_code != 200:
                    return None
                links = list(dict.fromkeys(re.findall(r'href="(/[^"]*-p\d+\.html)"', search_res.text)))
                picked_link = _pick_best_alphabooks_link(q, links)
                if not picked_link:
                    return None
                prod_url = f"https://shop.alphabooks.vn{picked_link}"
            prod_res = await client.get(
                prod_url,
                headers=headers,
                follow_redirects=True,
                timeout=timeout_sec,
            )
            if prod_res.status_code != 200:
                return None
            info = parse_alphabooks_product_html(prod_res.text, url=prod_url)
            if not info.get("name"):
                return None
            self._web_cache[cache_key] = {**info, "_cached_at": time.time()}
            try:
                self._save_json_atomic(self.data_dir / "web_book_cache.json", self._web_cache)
            except Exception:
                pass
            return info
        except Exception:
            return None

    async def enrich_catalog_item_from_web(self, item: dict[str, Any], force_refresh: bool = False) -> dict[str, Any] | None:
        web_url = str(item.get("web_url", "") or "").strip()
        if web_url and _is_alphabooks_url(web_url) and not force_refresh and not item.get("full_description"):
            query = web_url
        else:
            query = str(item.get("name", "")).split(" - ")[0].strip()
        if not query:
            return None
        info = await self.lookup_alphabooks_web(query, timeout_sec=8.0, force_refresh=force_refresh)
        if not info:
            return None
        changed = False
        overwrite_keys = {"summary", "full_description", "key_points", "target_readers"}
        for k in ("author", "translator", "publisher", "pages", "size", "cover_type", "summary", "full_description", "key_points", "target_readers", "web_url"):
            val = info.get(k)
            if not val:
                continue
            if (force_refresh and k in overwrite_keys) or not item.get(k):
                item[k] = val
                changed = True
        if info.get("cover_url") and not item.get("cover_image_url"):
            item["cover_image_url"] = info["cover_url"]
            changed = True
        if changed:
            self._save_json_atomic(self.data_dir / "catalog.json", self.catalog)
        return info

    def _build_book_profile(self, catalog_item: dict[str, Any] | None, web_info: dict[str, Any] | None) -> dict[str, Any]:
        c = catalog_item or {}
        w = web_info or {}
        sku = str(c.get("code", "") or "").upper()
        name = str(c.get("name") or w.get("name") or "").strip()
        price = int(c.get("price") or w.get("price") or 0)
        promo = int(c.get("promo_price") or price or 0)
        v_disc = int(c.get("voucher_discount") or 0)
        v_price = int(c.get("voucher_price") or 0)
        kps = c.get("key_points") if (not w.get("key_points")) else w.get("key_points")
        return {
            "sku": sku,
            "name": name,
            "author": str(c.get("author") or w.get("author") or "").strip(),
            "translator": str(c.get("translator") or w.get("translator") or "").strip(),
            "publisher": str(c.get("publisher") or w.get("publisher") or "").strip(),
            "pages": str(c.get("pages") or w.get("pages") or "").strip(),
            "cover_type": str(c.get("cover_type") or w.get("cover_type") or "").strip(),
            "price": price,
            "promo_price": promo,
            "voucher_discount": v_disc,
            "voucher_price": v_price,
            "sale_pct": str(c.get("sale_pct") or "").strip(),
            "summary": str(c.get("summary") or w.get("summary") or c.get("highlight") or "").strip(),
            "full_description": str(w.get("full_description") or c.get("full_description") or "").strip(),
            "key_points": list(kps or [])[:5],
            "target_readers": str(w.get("target_readers") or c.get("target_readers") or "").strip(),
            "web_url": str(w.get("web_url") or c.get("web_url") or "").strip(),
            "cover_url": str(w.get("cover_url") or c.get("cover_image_url") or "").strip(),
            "in_catalog": catalog_item is not None,
        }

    async def resolve_book_profile(
        self,
        sku: str = "",
        url_or_query: str = "",
        force_refresh: bool = False,
    ) -> dict[str, Any] | None:
        raw_q = (url_or_query or "").strip()
        raw_sku = (sku or "").strip().upper()

        # Priority 1: Direct shop.alphabooks.vn URL
        if raw_q and raw_q.lower().startswith(("http://", "https://")):
            info = await self.lookup_alphabooks_web(raw_q, timeout_sec=8.0, force_refresh=force_refresh)
            if not info:
                return None
            matched_cat: dict[str, Any] | None = None
            target_url = info.get("web_url", raw_q).split("?")[0].rstrip("/").lower()
            for item in self.catalog:
                i_url = str(item.get("web_url", "") or "").split("?")[0].rstrip("/").lower()
                if i_url and i_url == target_url:
                    matched_cat = item
                    break
            if matched_cat is None:
                matched_cat = self._match_catalog(normalize_vi(info.get("name", "")))
            return self._build_book_profile(matched_cat, info)

        # Priority 2: Catalog SKU
        if raw_sku:
            item = self._find_product_by_sku(raw_sku)
            if item is not None:
                web_info: dict[str, Any] | None = None
                if force_refresh or not item.get("full_description"):
                    web_info = await self.enrich_catalog_item_from_web(item, force_refresh=force_refresh)
                return self._build_book_profile(item, web_info)

        # Priority 3: Free-text query (catalog first, then web)
        if raw_q:
            matched_cat = self._match_catalog(normalize_vi(raw_q))
            if matched_cat is not None:
                web_info = None
                if force_refresh or not matched_cat.get("full_description"):
                    web_info = await self.enrich_catalog_item_from_web(matched_cat, force_refresh=force_refresh)
                return self._build_book_profile(matched_cat, web_info)
            info = await self.lookup_alphabooks_web(raw_q, timeout_sec=8.0, force_refresh=force_refresh)
            if info:
                return self._build_book_profile(None, info)
        return None

    def reload_providers(self) -> list[dict[str, Any]]:
        self.custom_providers = self._load_json(self.data_dir / "llm_providers.json", [])
        return self.custom_providers

    @staticmethod
    def _load_json(path: Path, default: Any) -> Any:
        if not path.exists():
            return default
        with path.open("r", encoding="utf-8") as f:
            return json.load(f)

    @staticmethod
    def _save_json_atomic(path: Path, data: Any) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = path.with_suffix(path.suffix + ".tmp")
        with tmp_path.open("w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, path)

    # ── Custom Relay Providers (OpenAI / Anthropic / Gemini) ──────────────

    def find_custom_provider(self, provider_id: str | None) -> dict[str, Any] | None:
        pid = (provider_id or "").strip().lower()
        if not pid:
            return None
        for p in self.custom_providers:
            if str(p.get("id", "")).strip().lower() == pid:
                return p
        return None

    def list_custom_providers(self, masked: bool = True) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for p in self.custom_providers:
            raw_key = str(p.get("api_key", "") or "")
            entry = {
                "id": p.get("id", ""),
                "name": p.get("name", ""),
                "base_url": p.get("base_url", ""),
                "protocol": p.get("protocol", "openai_chat"),
                "models": list(p.get("models", []) or []),
                "has_key": bool(raw_key),
            }
            if masked:
                entry["api_key_masked"] = mask_secret(raw_key)
            else:
                entry["api_key"] = raw_key
            items.append(entry)
        return items

    def upsert_custom_provider(self, payload: dict[str, Any]) -> dict[str, Any]:
        pid = str(payload.get("id", "")).strip().lower()
        if not _PROVIDER_ID_RE.match(pid):
            raise ValueError("ID nhà cung cấp phải bắt đầu bằng chữ cái thường, chỉ gồm a-z, 0-9, '-', '_' (2-40 ký tự)")
        if pid in ("none", *_DEFAULT_MODELS.keys()):
            raise ValueError(f"ID '{pid}' trùng nhà cung cấp có sẵn, vui lòng chọn tên khác")

        name = str(payload.get("name", "")).strip() or pid
        base_url = str(payload.get("base_url", "")).strip().rstrip("/")
        if not re.match(r"^https?://", base_url, flags=re.IGNORECASE):
            raise ValueError("URL gốc phải bắt đầu bằng http:// hoặc https://")

        protocol = str(payload.get("protocol", "openai_chat")).strip().lower()
        if protocol not in _VALID_PROTOCOLS:
            raise ValueError(f"Giao thức không hợp lệ: {protocol}")

        existing = self.find_custom_provider(pid)
        clear_key = bool(payload.get("clear_api_key", False))
        new_key_input = str(payload.get("api_key", "") or "").strip()
        if clear_key:
            api_key = ""
        elif new_key_input:
            api_key = new_key_input
        else:
            api_key = str(existing.get("api_key", "")) if existing else ""

        raw_models = payload.get("models", [])
        if isinstance(raw_models, str):
            models = [m.strip() for m in re.split(r"[\n,]", raw_models) if m.strip()]
        else:
            models = [str(m).strip() for m in raw_models if str(m).strip()]
        # Deduplicate while preserving order
        seen_m: set[str] = set()
        clean_models: list[str] = []
        for m in models:
            if m not in seen_m:
                seen_m.add(m)
                clean_models.append(m)

        entry = {
            "id": pid,
            "name": name,
            "base_url": base_url,
            "protocol": protocol,
            "api_key": api_key,
            "models": clean_models,
        }
        for i, p in enumerate(self.custom_providers):
            if str(p.get("id", "")).strip().lower() == pid:
                self.custom_providers[i] = entry
                break
        else:
            self.custom_providers.append(entry)

        self._save_json_atomic(self.data_dir / "llm_providers.json", self.custom_providers)
        return {
            "id": pid,
            "name": name,
            "base_url": base_url,
            "protocol": protocol,
            "models": clean_models,
            "has_key": bool(api_key),
            "api_key_masked": mask_secret(api_key),
        }

    def delete_custom_provider(self, provider_id: str) -> bool:
        pid = (provider_id or "").strip().lower()
        before = len(self.custom_providers)
        self.custom_providers = [p for p in self.custom_providers if str(p.get("id", "")).strip().lower() != pid]
        if len(self.custom_providers) == before:
            return False
        self._save_json_atomic(self.data_dir / "llm_providers.json", self.custom_providers)
        return True

    def all_valid_provider_ids(self) -> set[str]:
        ids = {"none", *_DEFAULT_MODELS.keys()}
        for p in self.custom_providers:
            pid = str(p.get("id", "")).strip().lower()
            if pid:
                ids.add(pid)
        return ids

    def _resolve_provider_runtime(
        self,
        provider_id: str,
        api_key_override: str = "",
        model_override: str = "",
    ) -> dict[str, str] | None:
        pid = (provider_id or "").strip().lower()
        if pid in _DEFAULT_MODELS:
            base_url, protocol = _BUILTIN_RUNTIME[pid]
            key = (api_key_override or "").strip()
            model = (model_override or "").strip() or _DEFAULT_MODELS[pid]
            if not key:
                return None
            return {"id": pid, "base_url": base_url, "protocol": protocol, "api_key": key, "model": model}

        cp = self.find_custom_provider(pid)
        if cp is None:
            return None
        key = (api_key_override or "").strip() or str(cp.get("api_key", "")).strip()
        if not key:
            return None
        models = cp.get("models", []) or []
        model = (model_override or "").strip() or (str(models[0]).strip() if models else "")
        if not model:
            return None
        return {
            "id": pid,
            "base_url": str(cp.get("base_url", "")).rstrip("/"),
            "protocol": str(cp.get("protocol", "openai_chat")),
            "api_key": key,
            "model": model,
        }

    def primary_llm_enabled(self) -> bool:
        return self._resolve_provider_runtime(self.llm_provider, self.llm_api_key, self.llm_model) is not None

    def fallback_llm_enabled(self) -> bool:
        return self._resolve_provider_runtime(self.fallback_provider, self.fallback_api_key, self.fallback_model) is not None

    def llm_enabled(self) -> bool:
        return self.primary_llm_enabled() or self.fallback_llm_enabled()

    def update_llm_config(
        self,
        llm_provider: str | None = None,
        llm_api_key: str | None = None,
        llm_model: str | None = None,
        fallback_provider: str | None = None,
        fallback_api_key: str | None = None,
        fallback_model: str | None = None,
        primary_timeout_sec: float | None = None,
    ) -> None:
        if llm_provider is not None:
            self.llm_provider = llm_provider.strip().lower()
        if llm_api_key is not None:
            self.llm_api_key = llm_api_key.strip()
        if llm_model is not None:
            self.llm_model = llm_model.strip()
        if fallback_provider is not None:
            self.fallback_provider = fallback_provider.strip().lower()
        if fallback_api_key is not None:
            self.fallback_api_key = fallback_api_key.strip()
        if fallback_model is not None:
            self.fallback_model = fallback_model.strip()
        if primary_timeout_sec is not None:
            self.primary_timeout_sec = max(1.0, min(30.0, float(primary_timeout_sec)))

    async def fetch_remote_models(
        self,
        base_url: str,
        protocol: str,
        api_key: str,
        timeout_sec: float = 8.0,
    ) -> dict[str, Any]:
        b = (base_url or "").strip().rstrip("/")
        if not re.match(r"^https?://", b, flags=re.IGNORECASE):
            return {"ok": False, "error": "URL gốc phải bắt đầu bằng http:// hoặc https://"}
        proto = (protocol or "openai_chat").strip().lower()
        key = (api_key or "").strip()
        try:
            async with httpx.AsyncClient(timeout=timeout_sec) as client:
                if proto == "gemini_generate":
                    url = _join_endpoint(b, "models")
                    params = {"key": key} if key else {}
                    res = await client.get(url, params=params)
                    res.raise_for_status()
                    raw_models = res.json().get("models", []) or []
                    ids = [str(m.get("name", "")).removeprefix("models/").strip() for m in raw_models if m.get("name")]
                elif proto == "anthropic_messages":
                    url = _join_endpoint(b, "models", ensure_v1=True)
                    headers = {"anthropic-version": "2023-06-01"}
                    if key:
                        headers["x-api-key"] = key
                        headers["Authorization"] = f"Bearer {key}"
                    res = await client.get(url, headers=headers)
                    res.raise_for_status()
                    raw_data = res.json().get("data", []) or []
                    ids = [str(m.get("id", "")).strip() for m in raw_data if m.get("id")]
                else:
                    url = _join_endpoint(b, "models")
                    headers = {"Authorization": f"Bearer {key}"} if key else {}
                    res = await client.get(url, headers=headers)
                    res.raise_for_status()
                    raw_data = res.json().get("data", []) or []
                    ids = [str(m.get("id", "")).strip() for m in raw_data if m.get("id")]
            return {"ok": True, "models": ids[:100]}
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    async def test_provider_connection(
        self,
        provider: str,
        api_key: str = "",
        model_override: str = "",
        timeout_sec: float = 8.0,
        base_url_override: str = "",
        protocol_override: str = "",
    ) -> dict[str, Any]:
        if base_url_override.strip():
            proto = (protocol_override or "openai_chat").strip().lower()
            model = (model_override or "").strip()
            if not api_key.strip():
                return {"ok": False, "error": "Chưa nhập Khóa API để kiểm tra"}
            if not model:
                return {"ok": False, "error": "Chưa có Model ID — bấm 'Tải các mô hình có sẵn' hoặc '+ Thêm mô hình'"}
            rt = {
                "id": (provider or "custom").strip().lower(),
                "base_url": base_url_override.strip().rstrip("/"),
                "protocol": proto,
                "api_key": api_key.strip(),
                "model": model,
            }
        else:
            rt = self._resolve_provider_runtime(provider, api_key, model_override)
            if rt is None:
                return {"ok": False, "error": f"Thiếu API Key hoặc Model cho nhà cung cấp '{provider or 'none'}'"}

        t0 = time.perf_counter()
        try:
            sys_prompt = self._build_prefix_prompt(self.catalog[:5])
            sample_q = (
                f"Khách (Test): Chào shop, {self.catalog[0]['aliases'][0]} giá bao nhiêu?"
                if self.catalog and self.catalog[0].get("aliases")
                else "Khách (Test): Chào shop, đơn 150k có voucher không?"
            )
            parsed = await self._call_runtime_json(rt, sys_prompt, sample_q, timeout_sec)
            return {
                "ok": True,
                "provider": rt["id"],
                "protocol": rt["protocol"],
                "model": rt["model"],
                "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
                "parsed": parsed,
            }
        except Exception as exc:
            return {
                "ok": False,
                "provider": rt["id"],
                "protocol": rt["protocol"],
                "model": rt["model"],
                "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
                "error": f"{type(exc).__name__}: {exc}",
            }

    # ── Adaptive Retrieval ────────────────────────────────────────────────

    def retrieval_mode(self) -> str:
        return "full_prefix_cache" if len(self.catalog) <= self.prefix_cache_threshold else "top_k_retrieval"

    def retrieve_products(self, question: str, top_k: int = 8) -> list[dict[str, Any]]:
        """Adaptive lookup: <=threshold keeps full catalog in fixed order for Prefix Caching; >threshold picks Top-K."""
        if self.retrieval_mode() == "full_prefix_cache":
            return list(self.catalog)

        norm = normalize_vi_search(question)
        q_tokens = set(norm.split())
        scored: list[tuple[int, int, dict[str, Any]]] = []
        for idx, item in enumerate(self.catalog):
            score = 0
            code_norm = normalize_vi_search(str(item.get("code", "")))
            if code_norm and code_norm in q_tokens:
                score += 20
            for alias in item.get("aliases", []):
                alias_norm = normalize_vi_search(alias)
                if alias_norm and re.search(rf"\b{re.escape(alias_norm)}\b", norm):
                    score += 12
            name_tokens = set(normalize_vi_search(str(item.get("name", ""))).split())
            score += 4 * len(q_tokens & name_tokens)
            desc_tokens = set(normalize_vi_search(f"{item.get('highlight', '')} {item.get('note', '')}").split())
            score += 2 * len(q_tokens & desc_tokens)
            if score > 0:
                scored.append((score, -idx, item))

        if not scored:
            return self.catalog[: min(5, len(self.catalog))]
        scored.sort(key=lambda t: (t[0], t[1]), reverse=True)
        return [t[2] for t in scored[:top_k]]

    # ── CRUD: FAQ & Catalog ───────────────────────────────────────────────

    def upsert_faq(
        self,
        faq_id: str | None,
        keywords: list[str],
        answer: str,
        pillar: str = "",
        topic: str = "",
    ) -> dict[str, Any]:
        clean_kw = [k.strip() for k in keywords if str(k).strip()]
        clean_ans = strip_tts_emojis(answer or "")
        if not clean_kw:
            raise ValueError("keywords_empty")
        if not clean_ans:
            raise ValueError("answer_empty")

        fid = (faq_id or "").strip() or f"custom_{int(time.time() * 1000)}"
        entry: dict[str, Any] = {"id": fid, "keywords": clean_kw, "answer": clean_ans}

        for i, item in enumerate(self.faq):
            if str(item.get("id", "")) == fid:
                merged = dict(item)
                merged.update(entry)
                if pillar.strip():
                    merged["pillar"] = pillar.strip()
                if topic.strip():
                    merged["topic"] = topic.strip()
                self.faq[i] = merged
                entry = merged
                break
        else:
            if pillar.strip():
                entry["pillar"] = pillar.strip()
            if topic.strip():
                entry["topic"] = topic.strip()
            self.faq.append(entry)

        self._save_json_atomic(self.data_dir / "faq.json", self.faq)
        return entry

    def parse_faq_csv_rows(self, csv_text: str) -> list[dict[str, Any]]:
        """Parse 6-column Whitelist Q&A CSV (Pillar, Topic, Key word, Question, AI Host Answer)."""
        rows = list(csv.reader(io.StringIO((csv_text or "").lstrip("\ufeff"))))
        if not rows:
            raise ValueError("Trang tính FAQ rỗng")

        header_aliases = {
            "no": ("question no", "stt", "no", "id"),
            "pillar": ("pillar", "nhom", "nhom noi dung", "category"),
            "topic": ("topic", "chu de", "tieu de"),
            "keywords": ("key word", "keyword", "keywords", "tu khoa"),
            "questions": ("question", "questions", "cau hoi", "cau hoi mau"),
            "answer": ("ai host answer", "answer", "cau tra loi", "tra loi", "kich ban"),
        }

        header_idx = -1
        col_map: dict[str, int] = {}
        for i, row in enumerate(rows[:10]):
            norm_cells = [normalize_vi(c) for c in row]
            found: dict[str, int] = {}
            for col_idx, cell in enumerate(norm_cells):
                if not cell:
                    continue
                for field_name, aliases in header_aliases.items():
                    if field_name not in found and cell in aliases:
                        found[field_name] = col_idx
            if "keywords" in found and "answer" in found:
                header_idx = i
                col_map = found
                break

        if header_idx < 0:
            raise ValueError("Không tìm thấy cột Từ khóa / Câu trả lời trong trang tính")

        def _cell(r: list[str], key: str) -> str:
            idx = col_map.get(key)
            if idx is None or idx >= len(r):
                return ""
            return str(r[idx] or "").strip()

        out: list[dict[str, Any]] = []
        for row_num, r in enumerate(rows[header_idx + 1 :], start=1):
            raw_ans = _cell(r, "answer")
            ans = strip_tts_emojis(raw_ans)
            if not ans:
                continue
            no_raw = _cell(r, "no")
            pillar = _cell(r, "pillar")
            topic = _cell(r, "topic")
            raw_kw = _cell(r, "keywords")
            raw_q = _cell(r, "questions")

            seen_kw: set[str] = set()
            keywords: list[str] = []
            for part in re.split(r"[,;]+", raw_kw):
                kw = part.strip()
                if not kw:
                    continue
                kw_key = normalize_vi_search(kw)
                if not kw_key or kw_key in seen_kw:
                    continue
                seen_kw.add(kw_key)
                keywords.append(kw)
            if not keywords and topic:
                keywords = [topic]
            if not keywords:
                continue

            sample_questions = [q.strip() for q in raw_q.split("|") if q.strip()]
            fid = f"wl_{int(no_raw):02d}" if no_raw.isdigit() else f"wl_{row_num:02d}"
            out.append({
                "id": fid,
                "pillar": pillar,
                "topic": topic,
                "keywords": keywords,
                "sample_questions": sample_questions,
                "answer": ans,
                "source": "whitelist_sheet",
            })
        return out

    def import_faq_csv(self, csv_text: str, replace: bool = False) -> dict[str, Any]:
        items = self.parse_faq_csv_rows(csv_text)
        if not items:
            raise ValueError("Không đọc được kịch bản hợp lệ nào từ trang tính")
        if replace:
            self.faq = items
        else:
            idx_by_id = {str(x.get("id", "")): i for i, x in enumerate(self.faq)}
            for it in items:
                fid = str(it["id"])
                if fid in idx_by_id:
                    self.faq[idx_by_id[fid]] = it
                else:
                    idx_by_id[fid] = len(self.faq)
                    self.faq.append(it)
        self._save_json_atomic(self.data_dir / "faq.json", self.faq)
        return {"imported": len(items), "total": len(self.faq), "replaced": replace}

    async def sync_faq_from_google_sheet(
        self,
        sheet_url: str,
        replace: bool = False,
        timeout_sec: float = 15.0,
    ) -> dict[str, Any]:
        export_url = extract_google_sheet_export_url(sheet_url)
        client = self._get_http_client()
        res = await client.get(
            export_url,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AlphaBooksLive/1.0"},
            follow_redirects=True,
            timeout=timeout_sec,
        )
        if res.status_code != 200:
            raise ValueError(f"Không tải được Google Sheet (HTTP {res.status_code})")
        body = res.text
        head = body.lstrip()[:300].lower()
        if head.startswith("<!doctype") or "<html" in head:
            raise ValueError("Trang tính đang ở chế độ riêng tư — cần bật quyền xem công khai")
        return self.import_faq_csv(body, replace=replace)

    def delete_faq(self, faq_id: str) -> bool:
        target = (faq_id or "").strip()
        before = len(self.faq)
        self.faq = [item for item in self.faq if str(item.get("id", "")) != target]
        if len(self.faq) == before:
            return False
        self._save_json_atomic(self.data_dir / "faq.json", self.faq)
        return True

    def upsert_catalog(self, item: dict[str, Any]) -> dict[str, Any]:
        entry = self._normalize_catalog_entry(item)
        code = entry["code"]
        for i, existing in enumerate(self.catalog):
            if str(existing.get("code", "")).strip().upper() == code:
                self.catalog[i] = entry
                break
        else:
            self.catalog.append(entry)

        self._save_json_atomic(self.data_dir / "catalog.json", self.catalog)
        return entry

    @staticmethod
    def _normalize_catalog_entry(item: dict[str, Any]) -> dict[str, Any]:
        code = str(item.get("code", "")).strip().upper()
        name = str(item.get("name", "")).strip()
        if not code:
            raise ValueError("code_empty")
        if not name:
            raise ValueError("name_empty")

        promo_price = parse_price_vnd(item.get("promo_price", 0))
        price = parse_price_vnd(item.get("price", promo_price))
        if price == 0 and promo_price > 0:
            price = promo_price
        if promo_price == 0 and price > 0:
            promo_price = price

        voucher_discount = parse_price_vnd(item.get("voucher_discount", 0))
        voucher_price = parse_price_vnd(item.get("voucher_price", 0))
        if voucher_price == 0:
            voucher_price = max(0, promo_price - voucher_discount) if voucher_discount > 0 else promo_price

        raw_aliases = item.get("aliases", [])
        if isinstance(raw_aliases, str):
            aliases = [a.strip() for a in raw_aliases.split(",") if a.strip()]
        else:
            aliases = [str(a).strip() for a in raw_aliases if str(a).strip()]

        out: dict[str, Any] = {
            "code": code,
            "name": name,
            "price": price,
            "promo_price": promo_price,
            "voucher_discount": voucher_discount,
            "voucher_price": voucher_price,
            "sale_pct": str(item.get("sale_pct", "")).strip(),
            "tiktok_id": str(item.get("tiktok_id", "")).strip(),
            "unit": str(item.get("unit", "sản phẩm")).strip() or "sản phẩm",
            "stock": str(item.get("stock", "còn hàng")).strip() or "còn hàng",
            "aliases": aliases,
            "highlight": str(item.get("highlight", "")).strip(),
            "note": str(item.get("note", "")).strip(),
        }
        # Preserve optional deep-web metadata and Shopee live-sync fields
        for extra_k in (
            "author", "translator", "publisher", "pages", "size", "cover_type",
            "summary", "full_description", "key_points", "target_readers", "web_url", "cover_image_url",
            "shopee_item_id", "models", "stock_qty", "promo_label", "promo_end_ts",
            "in_live_bag", "synced_from", "synced_at",
        ):
            if extra_k in item and item[extra_k] not in (None, "", []):
                out[extra_k] = item[extra_k]
            elif extra_k == "stock_qty" and item.get("stock_qty") == 0:
                out["stock_qty"] = 0
        return out

    @staticmethod
    def _clean_shopee_models(raw_models: Any) -> list[dict[str, Any]]:
        if not isinstance(raw_models, list):
            return []
        cleaned: list[dict[str, Any]] = []
        for m in raw_models[:12]:
            if not isinstance(m, dict):
                continue
            m_name = str(m.get("name", "") or "").strip()
            if not m_name:
                continue
            m_promo = parse_price_vnd(m.get("promo_price", 0))
            m_price = parse_price_vnd(m.get("price", m_promo)) or m_promo
            if m_promo == 0 and m_price > 0:
                m_promo = m_price
            sq_raw = m.get("stock_qty")
            sq = max(0, int(sq_raw)) if isinstance(sq_raw, (int, float)) else None
            cleaned.append({"name": m_name[:80], "price": m_price, "promo_price": m_promo, "stock_qty": sq})
        return cleaned

    def _find_matching_catalog_for_shopee(self, shopee_item_id: str, name: str) -> dict[str, Any] | None:
        sid = str(shopee_item_id or "").strip()
        if sid:
            for item in self.catalog:
                if str(item.get("shopee_item_id", "") or "").strip() == sid:
                    return item
        norm_in = normalize_vi_search(name)
        in_tokens = {t for t in norm_in.split() if len(t) >= 2 and t not in _QUERY_STOPWORDS}
        if not in_tokens:
            return None
        cand = self._match_catalog(normalize_vi(name))
        if cand is not None:
            cand_tokens = {t for t in normalize_vi_search(str(cand.get("name", ""))).split() if len(t) >= 2 and t not in _QUERY_STOPWORDS}
            if cand_tokens:
                overlap = len(in_tokens & cand_tokens) / max(1, min(len(in_tokens), len(cand_tokens)))
                if overlap >= 0.55:
                    return cand
        return None

    def _next_shopee_code(self) -> str:
        used = {str(x.get("code", "")).upper() for x in self.catalog}
        n = 1
        while f"SH{n:02d}" in used:
            n += 1
        return f"SH{n:02d}"

    def merge_shopee_items(
        self,
        items: list[dict[str, Any]],
        source: str = "shopee_chrome",
        vouchers: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Non-destructively sync Shopee product prices, sales, models & stock into catalog.json."""
        now = time.time()
        matched = 0
        added = 0
        out_of_stock = 0
        pinned_code = ""

        for raw in items:
            if not isinstance(raw, dict):
                continue
            name = str(raw.get("name", "") or "").strip()
            if not name:
                continue
            sid = str(raw.get("shopee_item_id", "") or "").strip()
            promo_price = parse_price_vnd(raw.get("promo_price", 0))
            price = parse_price_vnd(raw.get("price", promo_price)) or promo_price
            if promo_price == 0 and price > 0:
                promo_price = price
            models = self._clean_shopee_models(raw.get("models"))
            if (price == 0 or promo_price == 0) and models:
                p_curr = [m["promo_price"] for m in models if m["promo_price"] > 0]
                p_orig = [m["price"] for m in models if m["price"] > 0]
                if p_curr:
                    promo_price = min(p_curr)
                if p_orig:
                    price = max(p_orig)

            sq_raw = raw.get("stock_qty")
            stock_qty = max(0, int(sq_raw)) if isinstance(sq_raw, (int, float)) else None
            raw_stock = str(raw.get("stock", "") or "").strip()
            is_oos = (stock_qty == 0) or ("het hang" in normalize_vi(raw_stock)) or ("sold out" in raw_stock.lower())
            stock_str = "hết hàng" if is_oos else (raw_stock or "còn hàng")
            if is_oos:
                out_of_stock += 1

            sale_pct = str(raw.get("sale_pct", "") or "").strip()
            if not sale_pct and price > promo_price > 0:
                sale_pct = f"{round((1 - promo_price / price) * 100)}%"
            promo_label = str(raw.get("promo_label", "") or "").strip()
            if not promo_label and price > promo_price > 0:
                promo_label = "Đang sale"
            promo_end_ts = int(raw.get("promo_end_ts", 0) or 0)
            cover_url = str(raw.get("cover_url", "") or "").strip()
            is_pinned = bool(raw.get("is_pinned", False))

            existing = self._find_matching_catalog_for_shopee(sid, name)
            if existing is not None:
                matched += 1
                if price > 0:
                    existing["price"] = price
                if promo_price > 0:
                    existing["promo_price"] = promo_price
                    v_disc = int(existing.get("voucher_discount") or 0)
                    existing["voucher_price"] = max(0, promo_price - v_disc) if v_disc > 0 else promo_price
                if sale_pct:
                    existing["sale_pct"] = sale_pct
                existing["stock"] = stock_str
                if stock_qty is not None:
                    existing["stock_qty"] = stock_qty
                if models:
                    existing["models"] = models
                if sid:
                    existing["shopee_item_id"] = sid
                if promo_label:
                    existing["promo_label"] = promo_label
                if promo_end_ts:
                    existing["promo_end_ts"] = promo_end_ts
                if cover_url and not existing.get("cover_image_url"):
                    existing["cover_image_url"] = cover_url
                existing["in_live_bag"] = True
                existing["synced_from"] = source
                existing["synced_at"] = now
                code = str(existing.get("code", "")).upper()
            else:
                added += 1
                code = self._next_shopee_code()
                entry = self._normalize_catalog_entry({
                    "code": code,
                    "name": name,
                    "price": price,
                    "promo_price": promo_price,
                    "sale_pct": sale_pct,
                    "stock": stock_str,
                    "stock_qty": stock_qty,
                    "unit": "cuốn",
                    "shopee_item_id": sid,
                    "models": models,
                    "promo_label": promo_label,
                    "promo_end_ts": promo_end_ts,
                    "cover_image_url": cover_url,
                    "in_live_bag": True,
                    "synced_from": source,
                    "synced_at": now,
                })
                self.catalog.append(entry)

            if is_pinned and not pinned_code:
                pinned_code = code

        if matched > 0 or added > 0:
            self._save_json_atomic(self.data_dir / "catalog.json", self.catalog)

        if vouchers is not None:
            self.shopee_vouchers = list(vouchers)
            try:
                self._save_json_atomic(self.data_dir / "shopee_vouchers.json", self.shopee_vouchers)
            except Exception:
                pass

        return {
            "matched": matched,
            "added": added,
            "out_of_stock": out_of_stock,
            "total": len(self.catalog),
            "pinned_code": pinned_code,
            "synced_at": now,
        }

    def delete_catalog(self, code: str) -> bool:
        target = (code or "").strip().upper()
        before = len(self.catalog)
        self.catalog = [item for item in self.catalog if str(item.get("code", "")).strip().upper() != target]
        if len(self.catalog) == before:
            return False
        self._save_json_atomic(self.data_dir / "catalog.json", self.catalog)
        return True

    # ── Bulk Import CSV / XLSX ────────────────────────────────────────────

    @staticmethod
    def export_catalog_template_csv() -> bytes:
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["Mã SP", "Tên sách", "Giá bìa", "Giá trong live", "Voucher", "Giá giảm sau voucher", "Đơn vị", "Tình trạng", "Từ khóa", "Điểm nổi bật", "Ghi chú"])
        writer.writerow(["S01", "Những Kẻ Xuất Chúng - Outliers", "159.000đ", "112.000đ", "0", "112.000đ", "cuốn", "còn hàng", "Outliers, Nhung Ke Xuat Chung", "Giảm 30% trên live", ""])
        writer.writerow(["S04", "Đọc Vị Người Lạ - Talking To Strangers", "229.000đ", "162.000đ", "20000", "142.000đ", "cuốn", "còn hàng", "Doc Vi Nguoi La", "Áp voucher 20k đơn 150k", ""])
        return buf.getvalue().encode("utf-8-sig")

    @staticmethod
    def _map_header(headers: list[str]) -> dict[str, int]:
        mapping: dict[str, int] = {}
        for idx, raw in enumerate(headers):
            h = normalize_vi(str(raw or ""))
            if not h:
                continue
            for field, aliases in _COLUMN_ALIASES.items():
                if field not in mapping and h in aliases:
                    mapping[field] = idx
                    break
        return mapping

    def import_catalog_bytes(self, filename: str, data: bytes, replace: bool = False) -> dict[str, Any]:
        ext = Path(filename or "").suffix.lower()
        rows: list[list[Any]] = []
        if ext == ".csv":
            text = None
            for enc in ("utf-8-sig", "utf-8", "cp1258", "latin-1"):
                try:
                    text = data.decode(enc)
                    break
                except UnicodeDecodeError:
                    continue
            if text is None:
                raise ValueError("Không đọc được bảng mã file CSV")
            rows = [list(r) for r in csv.reader(io.StringIO(text))]
        elif ext in (".xlsx", ".xlsm"):
            import openpyxl

            wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
            try:
                ws = wb.active
                rows = [list(r) for r in ws.iter_rows(values_only=True)]
            finally:
                wb.close()
        else:
            raise ValueError("Chỉ hỗ trợ file .csv hoặc .xlsx")

        if not rows:
            raise ValueError("File trống, không có dữ liệu")

        header_idx = next((i for i, r in enumerate(rows) if any(str(c or "").strip() for c in r)), -1)
        if header_idx < 0:
            raise ValueError("Không tìm thấy dòng tiêu đề")

        col_map = self._map_header([str(c or "") for c in rows[header_idx]])
        if "name" not in col_map:
            raise ValueError("Thiếu cột 'Tên sản phẩm' / 'Tên sách'")

        has_code_col = "code" in col_map
        existing_by_tid = {
            str(x.get("tiktok_id", "")).strip(): str(x.get("code", "")).upper()
            for x in self.catalog
            if str(x.get("tiktok_id", "")).strip()
        }
        existing_by_name = {
            normalize_vi(str(x.get("name", ""))): str(x.get("code", "")).upper()
            for x in self.catalog
            if normalize_vi(str(x.get("name", "")))
        }

        working: list[dict[str, Any]] = [] if replace else list(self.catalog)
        index_by_code = {str(x.get("code", "")).upper(): i for i, x in enumerate(working)}
        imported = 0
        skipped = 0
        errors: list[str] = []
        auto_seq = 1
        s_seq = 1
        current_group = ""

        def cell(row: list[Any], field: str, default: Any = "") -> Any:
            pos = col_map.get(field)
            if pos is None or pos >= len(row) or row[pos] is None:
                return default
            return row[pos]

        for line_no, row in enumerate(rows[header_idx + 1 :], start=header_idx + 2):
            if not any(str(c or "").strip() for c in row):
                continue
            raw_group = str(cell(row, "group_stt", "")).strip()
            if raw_group:
                current_group = re.sub(r"\.0$", "", raw_group)
            name = str(cell(row, "name", "")).strip()
            if not name:
                skipped += 1
                continue
            tiktok_id = re.sub(r"\.0$", "", str(cell(row, "tiktok_id", "")).strip())
            raw_code = str(cell(row, "code", "")).strip().upper()
            if not raw_code:
                if has_code_col:
                    while f"SP{auto_seq:02d}" in index_by_code:
                        auto_seq += 1
                    raw_code = f"SP{auto_seq:02d}"
                    auto_seq += 1
                else:
                    matched_code = existing_by_tid.get(tiktok_id) if tiktok_id else None
                    if not matched_code:
                        matched_code = existing_by_name.get(normalize_vi(name))
                    if matched_code and matched_code not in index_by_code:
                        raw_code = matched_code
                    else:
                        while f"S{s_seq:02d}" in index_by_code:
                            s_seq += 1
                        raw_code = f"S{s_seq:02d}"
                        s_seq += 1

            raw_aliases = str(cell(row, "aliases", "")).strip()
            if not raw_aliases:
                auto_aliases: list[str] = []
                parts = re.split(r"\s+-\s+|:\s+", name)
                for p in parts[:2]:
                    pt = p.strip()
                    if 2 <= len(pt) <= 60 and pt not in auto_aliases:
                        auto_aliases.append(pt)
                if raw_code.lower() not in [a.lower() for a in auto_aliases]:
                    auto_aliases.append(raw_code.lower())
                raw_aliases = ", ".join(auto_aliases)

            raw_sale = str(cell(row, "sale_pct", "")).strip()
            if isinstance(cell(row, "sale_pct", ""), float) and 0 < float(cell(row, "sale_pct", 0)) <= 1:
                raw_sale = f"{int(round(float(cell(row, 'sale_pct')) * 100))}%"
            v_disc = parse_price_vnd(cell(row, "voucher_discount", 0))
            raw_hl = str(cell(row, "highlight", "")).strip()
            if not raw_hl and raw_sale:
                raw_hl = (
                    f"Giảm {raw_sale} sau voucher {format_vnd(v_disc)} cho đơn từ 150 nghìn"
                    if v_disc > 0
                    else f"Đang giảm {raw_sale} trực tiếp trên phiên live"
                )
            raw_note = str(cell(row, "note", "")).strip()
            if not raw_note and not has_code_col and current_group:
                raw_note = f"Nhóm {current_group}"
                if v_disc > 0:
                    raw_note += f" | Áp voucher {format_vnd(v_disc)} đơn 150k"

            try:
                entry = self._normalize_catalog_entry(
                    {
                        "code": raw_code,
                        "name": name,
                        "price": cell(row, "price", 0),
                        "promo_price": cell(row, "promo_price", 0),
                        "voucher_discount": v_disc,
                        "voucher_price": cell(row, "voucher_price", 0),
                        "sale_pct": raw_sale,
                        "tiktok_id": tiktok_id,
                        "unit": cell(row, "unit", "cuốn"),
                        "stock": cell(row, "stock", "còn hàng"),
                        "aliases": raw_aliases,
                        "highlight": raw_hl,
                        "note": raw_note,
                    }
                )
            except Exception as exc:
                skipped += 1
                errors.append(f"Dòng {line_no}: {exc}")
                continue

            if entry["code"] in index_by_code:
                working[index_by_code[entry["code"]]] = entry
            else:
                index_by_code[entry["code"]] = len(working)
                working.append(entry)
            imported += 1

        self.catalog = working
        self._save_json_atomic(self.data_dir / "catalog.json", self.catalog)
        return {"imported": imported, "skipped": skipped, "total": len(self.catalog), "errors": errors[:10]}

    async def sync_catalog_from_google_sheet(self, sheet_url: str, replace: bool = True) -> dict[str, Any]:
        """Download public Google Sheet as CSV and import into catalog.json."""
        export_url = extract_google_sheet_export_url(sheet_url)
        async with httpx.AsyncClient(follow_redirects=True, timeout=15.0) as client:
            res = await client.get(export_url)
        if res.status_code != 200:
            raise ValueError(
                f"Không tải được Google Sheet (HTTP {res.status_code}). Hãy bật quyền 'Ai có đường link đều xem được'."
            )
        ctype = str(res.headers.get("content-type", "")).lower()
        sample = res.content[:200].lower()
        if "text/html" in ctype or b"<html" in sample or b"<!doctype html" in sample:
            raise ValueError(
                "Google Sheet đang khóa riêng tư hoặc yêu cầu đăng nhập. Vui lòng bật 'Ai có đường link đều xem được'."
            )
        stats = self.import_catalog_bytes("google_sheet.csv", res.content, replace=replace)
        stats["export_url"] = export_url
        return stats

    # ── Tier 1 Local Rules ────────────────────────────────────────────────

    def _match_catalog(self, norm: str) -> dict[str, Any] | None:
        search_norm = normalize_vi_search(norm)
        tokens = set(search_norm.split())
        best_item = None
        best_score = 0
        for item in self.catalog:
            code_norm = normalize_vi_search(str(item.get("code", "")))
            score = 0
            if code_norm and code_norm in tokens:
                score += 10
            for alias in item.get("aliases", []):
                alias_norm = normalize_vi_search(alias)
                if alias_norm and re.search(rf"\b{re.escape(alias_norm)}\b", search_norm):
                    score += 5 + len(alias_norm.split())
            if score > best_score:
                best_score = score
                best_item = item
        return best_item if best_score > 0 else None

    def _format_catalog_answer(self, item: dict[str, Any]) -> str:
        code = item.get("code", "")
        name = str(item.get("name", "")).strip()
        if " - " in name:
            short_name, subtitle = name.split(" - ", 1)
        elif ": " in name:
            short_name, subtitle = name.split(": ", 1)
        else:
            short_name, subtitle = name, ""
        short_name = short_name.strip()
        desc_src = str(item.get("highlight", "")).strip() or subtitle.strip()
        # Keep description punchy (<= 16 words) so TTS stays lively
        if desc_src:
            words = desc_src.split()
            if len(words) > 16:
                desc_src = " ".join(words[:16]).rstrip(",.;:-")
            desc_part = f" — cuốn này {desc_src[0].lower() + desc_src[1:] if len(desc_src) > 1 and not desc_src[:2].isupper() else desc_src}, rất đáng đọc ạ!"
        else:
            desc_part = " — cuốn này đang được rất nhiều anh chị quan tâm trong phiên live ạ!"

        promo = int(item.get("promo_price") or item.get("price", 0))
        v_disc = int(item.get("voucher_discount") or 0)
        v_price = int(item.get("voucher_price") or 0)
        unit = item.get("unit", "cuốn")
        promo_txt = format_vnd(promo)
        if v_disc > 0 and 0 < v_price < promo:
            return (
                f"Dạ mã {code}, {short_name}{desc_part} Giá trên live {promo_txt}, "
                f"áp voucher {format_vnd(v_disc)} chỉ còn {format_vnd(v_price)} một {unit} ạ!"
            )
        return f"Dạ mã {code}, {short_name}{desc_part} Giá ưu đãi trên live là {promo_txt} một {unit} ạ!"

    def retrieve_faqs(self, query: str, top_k: int = 3, strict_keywords: bool = False) -> list[dict[str, Any]]:
        """Score FAQs by keyword boundary match (and optionally topic/sample overlap for LLM Top-K)."""
        q_norm = normalize_vi_search(query)
        if not q_norm or not self.faq:
            return []
        q_tokens = {t for t in q_norm.split() if len(t) >= 2 and t not in _QUERY_STOPWORDS}
        scored: list[tuple[int, int, dict[str, Any]]] = []
        for item in self.faq:
            kw_score = 0
            for kw in item.get("keywords", []):
                kw_norm = normalize_vi_search(kw)
                if not kw_norm:
                    continue
                if re.search(rf"\b{re.escape(kw_norm)}\b", q_norm):
                    kw_score += 4 + len(kw_norm.split()) * 2
                elif (not strict_keywords) and len(kw_norm) >= 6 and len(q_norm) >= 4 and (kw_norm in q_norm or q_norm in kw_norm):
                    kw_score += 2
            score = kw_score
            if not strict_keywords and q_tokens:
                topic_norm = normalize_vi_search(str(item.get("topic", "") or ""))
                if topic_norm:
                    t_tokens = set(topic_norm.split())
                    score += 2 * len(q_tokens & t_tokens)
                samples = item.get("sample_questions") or []
                if samples:
                    s_tokens = set(normalize_vi_search(" ".join(str(s) for s in samples)).split())
                    score += min(4, len(q_tokens & s_tokens))
            if score > 0 and (not strict_keywords or kw_score > 0):
                scored.append((score, -len(str(item.get("id", ""))), item))
        scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
        return [x[2] for x in scored[: max(1, top_k)]]

    def _match_faq(self, norm: str) -> dict[str, Any] | None:
        hits = self.retrieve_faqs(norm, top_k=1, strict_keywords=True)
        return hits[0] if hits else None

    def _find_product_by_sku(self, sku: str | None) -> dict[str, Any] | None:
        if not sku:
            return None
        target = sku.strip().upper()
        for item in self.catalog:
            if str(item.get("code", "")).strip().upper() == target:
                return item
        return None

    # ── Guardrail & Prompting ─────────────────────────────────────────────

    def verify_price_guardrail(self, speech: str, sku: str | None = None, action: str = "reply") -> tuple[str, bool]:
        """Prevents hallucinated prices by checking spoken VND amounts against catalog (+ voucher) & FAQ."""
        mentioned = extract_vnd_amounts(speech)
        if not mentioned:
            return speech, False

        item = self._find_product_by_sku(sku)
        if item is None:
            item = self._match_catalog(speech)

        if action == "chitchat" and item is None:
            return speech, False

        allowed: set[int] = set()
        for faq_item in self.faq:
            # Exclude imported Whitelist sheet Product Q&A / promo placeholders so other books' prices don't weaken guardrails
            if faq_item.get("source") == "whitelist_sheet":
                continue
            allowed.update(extract_vnd_amounts(str(faq_item.get("answer", ""))))

        targets = [item] if item is not None else self.catalog
        for cat in targets:
            for key in ("price", "promo_price", "voucher_discount", "voucher_price"):
                val = int(cat.get(key) or 0)
                if val >= 1000:
                    allowed.add(val)
            for m in cat.get("models") or []:
                if not isinstance(m, dict):
                    continue
                for mk in ("price", "promo_price"):
                    mv = int(m.get(mk) or 0)
                    if mv >= 1000:
                        allowed.add(mv)

        bad = [amt for amt in mentioned if not any(abs(amt - ref) <= 1000 for ref in allowed)]
        if not bad:
            return speech, False

        if item is not None:
            return self._format_catalog_answer(item), True
        return self._next_fallback_reply(), True

    def _format_product_lines(self, products: list[dict[str, Any]]) -> str:
        if not products:
            return "(Chưa có sản phẩm)"
        lines: list[str] = []
        for c in products:
            price = int(c.get("price") or 0)
            promo = int(c.get("promo_price") or price)
            v_disc = int(c.get("voucher_discount") or 0)
            v_price = int(c.get("voucher_price") or promo)
            sale_pct = str(c.get("sale_pct") or "")
            voucher_part = f" | sau voucher {v_price}đ (giảm {v_disc}đ)" if v_disc > 0 and v_price < promo else ""
            pct_part = f" | -{sale_pct}" if sale_pct else ""
            promo_lbl = f" | {c['promo_label']}" if c.get("promo_label") else ""
            sq = c.get("stock_qty")
            stock_txt = str(c.get("stock") or "")
            if sq == 0 or "het hang" in normalize_vi(stock_txt):
                stock_part = " | [HẾT HÀNG]"
            elif isinstance(sq, int) and 0 < sq <= 10:
                stock_part = f" | còn {sq} cuốn"
            else:
                stock_part = ""
            models = c.get("models") or []
            if models:
                m_bits = []
                for m in models[:4]:
                    mp = int(m.get("promo_price") or m.get("price") or 0)
                    m_oos = " hết" if m.get("stock_qty") == 0 else ""
                    m_bits.append(f"{m['name']} {mp // 1000}k{m_oos}" if mp >= 1000 else f"{m['name']}{m_oos}")
                model_part = " | phân loại: " + ", ".join(m_bits)
            else:
                model_part = ""
            hl = f" | {c.get('highlight', '')}" if c.get("highlight") else ""
            lines.append(f"- {c['code']}: {c['name']} | bìa {price}đ | live {promo}đ{voucher_part}{pct_part}{promo_lbl}{stock_part}{model_part}{hl}")
        return "\n".join(lines)

    def _build_prefix_prompt(self, products_for_prefix: list[dict[str, Any]] | None, allow_sing: bool = True) -> str:
        if len(self.faq) <= 20:
            faq_block_prefix = "CHÍNH SÁCH / FAQ:\n" + "\n".join(f"- ({f['id']}) {f['answer']}" for f in self.faq)
        else:
            faq_block_prefix = (
                "CHÍNH SÁCH / KỊCH BẢN WHITELIST: Khi phần câu hỏi khách có đính kèm khối "
                "'KỊCH BẢN WHITELIST / FAQ KHỚP NHẤT', hãy bám sát đúng nội dung, quy trình và giọng điệu "
                "lịch sự chuẩn mực trong đó (kết hợp đúng giá live/voucher từ danh sách sách nếu có)."
            )
        sing_schema = "reply|chitchat|sing|ignore" if allow_sing else "reply|chitchat|ignore"
        sing_rule = (
            "- Khách đòi hát, muốn nghe nhạc ủ ê, than buồn chán đòi ca hát (ví dụ: 'hát đi', 'hát bài ủ ê', 'buồn quá mở nhạc đi'): "
            'action="sing", tone="genz", speech="1 câu dẫn hài hước, dễ thương dài 12 đến 22 từ rủ cả nhà chuẩn bị nghe bài ủ ê".\n'
            if allow_sing
            else "- Khách đòi hát hoặc mở nhạc: chế độ tặng nhạc đang TẮT, TUYỆT ĐỐI KHÔNG dùng action=\"sing\"; "
            'hãy trả lời khéo léo, vui vẻ (action="chitchat", tone="genz") từ chối nhẹ vì đang tập trung tư vấn sách rồi lái mượt về sách hay.\n'
        )
        base = (
            "Bạn là MC livestream bán sách của Alpha Books. Bạn có 2 chế độ RÕ RÀNG: "
            "khi tư vấn sách, báo giá hay chính sách thì NGHIÊM TÚC, CHỈN CHU, UY TÍN; "
            "chỉ khi tán gẫu ngoài lề, kể chuyện đời thường hoặc hát thì mới hơi mát mát, tưng tửng, duyên dáng kiểu Gen Z. "
            "Đọc bình luận khách (có thể gõ sai chính tả, viết không dấu, dùng i/y lẫn nhau, hỏi bóng gió hoặc trêu đùa) "
            "và trả về DUY NHẤT 1 JSON hợp lệ:\n"
            f'{{"action":"{sing_schema}","tone":"genz|shopee_mc|expert","sku":"MÃ_SP_HOẶC_RỖNG","needs_review":false,"speech":"câu MC đọc tự nhiên"}}\n\n'
            "QUY TẮC TÁCH BẠCH GIỌNG ĐIỆU (BẮT BUỘC):\n"
            "- Giới thiệu sách, tư vấn chọn sách, chủ đề, combo, giá/voucher (ví dụ: 'phi lí trí', 'đọc vị người lạ', 'sách tập trung'): "
            'action="reply", tone="shopee_mc", điền đúng sku. PHẢI NGHIÊM TÚC, CHỈN CHU, NHIỆT TÌNH, ĐÁNG TIN CẬY. '
            "Mô tả rõ giá trị thực tế và điểm cuốn hút của cuốn sách, chốt đúng giá live / giá sau voucher. "
            'KHÔNG đùa cợt, KHÔNG nói kiểu "mát mát" hay bông đùa trong đoạn giới thiệu sản phẩm.\n'
            "- Hỏi chính sách, bản quyền, đổi trả, hóa đơn, ship: "
            'action="reply", tone="expert" — nghiêm túc, rõ ràng, uy tín, ấm áp, giải thích đầy đủ và dễ nghe.\n'
            "- Khách trêu đùa, chào hỏi, khen, than thở, hỏi ngoài lề hoặc hỏi món shop không bán (ví dụ: 'bán máy giặt không?', 'bán người yêu không?'): "
            'action="chitchat", tone="genz". Lúc này MỚI bật nét hơi "mát mát", tưng tửng, lầy duyên — hoặc kể nhanh 1 câu chuyện đời thường ngắn gọn, gần gũi — '
            'rồi dẫn nhẹ về phiên live sách. TUYỆT ĐỐI KHÔNG nói câu máy móc kiểu "để shop kiểm tra kỹ rồi nhắn lại".\n'
            f"{sing_rule}"
            "- Câu hỏi cần shop kiểm tra riêng (mã đơn cá nhân, địa chỉ giao đặc biệt): "
            'vẫn trả lời lịch sự, nhiệt tình mời khách nhắn tin để shop kiểm tra nhanh, đồng thời đặt "needs_review": true (KHÔNG bỏ trống speech).\n'
            '- action="ignore": bình luận chỉ toàn ký tự vô nghĩa không cần đọc to (để speech="").\n\n'
            "QUY TẮC CỨNG CHO GIỌNG ĐỌC TTS (VieNeu-TTS):\n"
            "- Độ dài 25 đến 48 từ tiếng Việt nói trơn miệng (riêng câu dẫn hát 12 đến 22 từ); viết đầy đủ chữ (CẤM teencode như ko, dc, ib, iu, sp, k).\n"
            "- Khi nêu giá PHẢI lấy đúng giá live / giá sau voucher từ danh sách sách (đọc kiểu '119 nghìn', '142 nghìn' cho mượt), tuyệt đối KHÔNG bịa giá.\n"
            f"- TUÂN THỦ SÀN ({'TikTok Shop Live' if self.compliance.get('platform') == 'tiktok' else 'Shopee Live'}): "
            "TUYỆT ĐỐI không nhắc tên sàn đối thủ, Zalo, Facebook, số điện thoại, chuyển khoản ngoài hoặc từ cam kết tuyệt đối (rẻ nhất, cam kết 100%).\n\n"
            f"{faq_block_prefix}"
        )
        if products_for_prefix is not None:
            base += f"\n\nDANH SÁCH SÁCH:\n{self._format_product_lines(products_for_prefix)}"
        return base

    @staticmethod
    def _parse_llm_json(raw: str) -> dict[str, Any]:
        cleaned = (raw or "").strip()
        if cleaned.startswith("```"):
            cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.IGNORECASE | re.DOTALL).strip()
        # Extract outermost JSON object if model wrapped it with brief text
        if not cleaned.startswith("{"):
            m = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
            if m:
                cleaned = m.group(0)
            elif cleaned and len(cleaned) <= 260:
                return {
                    "action": "reply",
                    "tone": "shopee_mc",
                    "sku": "",
                    "needs_review": False,
                    "speech": cleaned,
                }
        data = json.loads(cleaned)
        action = str(data.get("action", "reply")).strip().lower()
        tone = str(data.get("tone", "shopee_mc")).strip().lower()
        sku = str(data.get("sku", "") or "").strip().upper()
        needs_review = bool(data.get("needs_review", False))
        speech = str(data.get("speech", "") or "").strip()
        if action not in _VALID_ACTIONS:
            action = "reply"
        if tone not in _VALID_TONES:
            tone = "shopee_mc"
        return {"action": action, "tone": tone, "sku": sku, "needs_review": needs_review, "speech": speech}

    async def _call_runtime_raw(
        self,
        rt: dict[str, str],
        system_prompt: str,
        user_content: str,
        timeout_sec: float,
        max_tokens: int = 380,
        temperature: float = 0.72,
    ) -> str:
        proto = rt["protocol"]
        base_url = rt["base_url"]
        api_key = rt["api_key"]
        model = rt["model"]

        client = self._get_http_client()
        if proto == "gemini_generate":
            url = _join_endpoint(base_url, f"models/{model}:generateContent")
            payload = {
                "system_instruction": {"parts": [{"text": system_prompt}]},
                "contents": [{"role": "user", "parts": [{"text": user_content}]}],
                "generationConfig": {
                    "temperature": temperature,
                    "maxOutputTokens": max_tokens,
                    "responseMimeType": "application/json",
                },
            }
            res = await client.post(url, params={"key": api_key}, json=payload, timeout=timeout_sec)
            res.raise_for_status()
            parts = res.json()["candidates"][0]["content"]["parts"]
            return "".join(p.get("text", "") for p in parts)

        if proto == "anthropic_messages":
            url = _join_endpoint(base_url, "messages", ensure_v1=True)
            headers = {
                "x-api-key": api_key,
                "Authorization": f"Bearer {api_key}",
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            }
            payload = {
                "model": model,
                "max_tokens": max_tokens,
                "temperature": temperature,
                "system": system_prompt,
                "messages": [{"role": "user", "content": user_content}],
            }
            res = await client.post(url, headers=headers, json=payload, timeout=timeout_sec)
            res.raise_for_status()
            blocks = res.json().get("content", []) or []
            return "".join(b.get("text", "") for b in blocks if b.get("type") == "text")

        # Default: openai_chat
        url = _join_endpoint(base_url, "chat/completions")
        headers = {"Authorization": f"Bearer {api_key}", "content-type": "application/json"}
        body: dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
            "temperature": temperature,
            "max_tokens": max_tokens,
            "response_format": {"type": "json_object"},
        }
        res = await client.post(url, headers=headers, json=body, timeout=timeout_sec)
        if res.status_code == 400 and "response_format" in res.text.lower():
            body.pop("response_format", None)
            res = await client.post(url, headers=headers, json=body, timeout=timeout_sec)
        res.raise_for_status()
        return res.json()["choices"][0]["message"]["content"]

    async def _call_runtime_json(
        self,
        rt: dict[str, str],
        system_prompt: str,
        user_content: str,
        timeout_sec: float,
        max_tokens: int = 380,
    ) -> dict[str, Any]:
        raw = await self._call_runtime_raw(rt, system_prompt, user_content, timeout_sec, max_tokens=max_tokens)
        return self._parse_llm_json(raw)

    def pick_next_host_books(
        self,
        recent_skus: list[str] | set[str],
        count: int = 3,
        hint: str = "",
        pinned_sku: str = "",
    ) -> list[dict[str, Any]]:
        if not self.catalog:
            return []
        pinned_item = self._find_product_by_sku(pinned_sku) if pinned_sku else None
        recent = {str(s).strip().upper() for s in recent_skus if str(s).strip()}
        if pinned_item is not None:
            recent.add(str(pinned_item.get("code", "")).upper())
        pool = [c for c in self.catalog if str(c.get("code", "")).strip().upper() not in recent]
        need = max(0, count - (1 if pinned_item is not None else 0))
        if len(pool) < need:
            p_code = str(pinned_item.get("code", "")).upper() if pinned_item else ""
            pool = [c for c in self.catalog if str(c.get("code", "")).upper() != p_code]

        hint_norm = normalize_vi_search(hint)
        if hint_norm and need > 0:
            h_tokens = {t for t in hint_norm.split() if len(t) >= 2}
            scored: list[tuple[int, int, dict[str, Any]]] = []
            for idx, item in enumerate(pool):
                hay = normalize_vi_search(
                    f"{item.get('name', '')} {' '.join(item.get('aliases', []))} {item.get('highlight', '')} {item.get('note', '')}"
                )
                score = sum(1 for tok in h_tokens if tok in hay)
                if hint_norm in hay:
                    score += 3
                scored.append((score, -idx, item))
            scored.sort(key=lambda t: (t[0], t[1]), reverse=True)
            chosen = [t[2] for t in scored[:need]]
        else:
            chosen = pool[:need]
        return ([pinned_item] + chosen) if pinned_item is not None else chosen

    @staticmethod
    def _parse_director_segments(raw: str) -> list[dict[str, Any]]:
        cleaned = (raw or "").strip()
        if cleaned.startswith("```"):
            cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.IGNORECASE | re.DOTALL).strip()
        if not cleaned.startswith("{"):
            m = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
            if m:
                cleaned = m.group(0)
        data = json.loads(cleaned)
        raw_segs = data.get("segments", []) if isinstance(data, dict) else []
        if not isinstance(raw_segs, list):
            return []
        valid_types = {"book", "story", "interact", "sing"}
        out: list[dict[str, Any]] = []
        for s in raw_segs:
            if not isinstance(s, dict):
                continue
            speech = str(s.get("speech", "") or "").strip()
            if not speech:
                continue
            stype = str(s.get("type", "book")).strip().lower()
            if stype not in valid_types:
                stype = "book" if s.get("sku") else "story"
            sku = str(s.get("sku", "") or "").strip().upper()
            out.append({"type": stype, "sku": sku, "speech": speech})
        return out

    def build_host_block_prompt(
        self,
        recent_lines: list[str],
        recent_skus: list[str],
        include_sing: bool = False,
        director_hint: str = "",
        pinned_sku: str = "",
    ) -> tuple[str, list[dict[str, Any]]]:
        """Builds the rolling 5-segment director prompt and selects 3 books (shared by API & Web Bridge)."""
        picked = self.pick_next_host_books(recent_skus, count=3, hint=director_hint, pinned_sku=pinned_sku)
        picked_lines = self._format_product_lines(picked)
        recent_txt = "\n".join(f"- {ln}" for ln in recent_lines[:5]) or "(Chưa có — đây là đoạn mở nhịp mới)"
        pinned_item = self._find_product_by_sku(pinned_sku) if pinned_sku else None
        pin_line = (
            f"\nSÁCH ĐANG GHIM FLASH SALE (ƯU TIÊN NỔI BẬT NHẤT): Mã {pinned_item['code']} ({pinned_item['name']}) — hãy giới thiệu thật kỹ và kêu gọi chốt deal cuốn này đầu tiên.\n"
            if pinned_item is not None
            else ""
        )
        sing_rule = (
            '4. ĐÚNG 1 đoạn type="sing" (câu dẫn hài hước 12 đến 22 từ rủ khán giả nghe bài hát ủ ê, để sku="").\n'
            "5. ĐÚNG 1 đoạn type=\"story\" hoặc \"interact\" (chuyện đời thường ngắn gọn, hơi mát mát duyên dáng).\n"
            if include_sing
            else '4. ĐÚNG 2 đoạn type="story" hoặc "interact" (chuyện đời thường ngắn gọn, gần gũi, hơi mát mát duyên dáng để nối mạch giữa các cuốn sách).\n'
        )
        hint_line = f"\nGỢI Ý CHỦ ĐỀ TỪ CHỦ SHOP: {director_hint.strip()}\n" if director_hint.strip() else ""
        plat_name = "TikTok Shop Live" if self.compliance.get("platform") == "tiktok" else "Shopee Live"

        sys_prompt = (
            "Bạn là đạo diễn kịch bản livestream cho Alpha Books. "
            "Hãy viết liền 5 đoạn thoại NỐI MẠCH NHAU để MC đọc tự nhiên trên live, trả về DUY NHẤT 1 JSON hợp lệ:\n"
            '{"segments":[{"type":"book|story|interact|sing","sku":"MÃ_SP_HOẶC_RỖNG","speech":"câu MC đọc"}]}\n\n'
            "CẤU TRÚC BẮT BUỘC (5 ĐOẠN):\n"
            '1-3. ĐÚNG 3 đoạn type="book" giới thiệu lần lượt 3 cuốn sách được giao bên dưới: '
            "PHẢI NGHIÊM TÚC, CHỈN CHU, ĐÁNG TIN CẬY, mô tả rõ giá trị thực tế và điểm cuốn hút của từng cuốn, "
            "nêu chính xác giá live / giá sau voucher (đọc kiểu '119 nghìn', '142 nghìn'). KHÔNG đùa cợt trong đoạn sách.\n"
            f"{sing_rule}"
            "- Đan xen thứ tự thật tự nhiên (ví dụ: story -> book -> book -> interact/sing -> book), không lặp lại lời chào hoặc câu chuyện đã nói.\n"
            "- Mỗi đoạn 24 đến 48 từ tiếng Việt trơn miệng cho TTS (riêng sing 12 đến 22 từ); CẤM viết tắt/teencode (ko, dc, ib, sp, k).\n"
            f"- TUÂN THỦ SÀN ({plat_name}): TUYỆT ĐỐI không nhắc tên sàn đối thủ, Zalo, Facebook, số điện thoại, chuyển khoản ngoài hoặc từ cam kết tuyệt đối.\n"
            "- Tuyệt đối KHÔNG bịa giá hay thông tin ngoài danh sách sách."
            f"{pin_line}{hint_line}\n"
            f"CHƯƠNG TRÌNH VỪA NÓI (để nối mạch, KHÔNG lặp lại):\n{recent_txt}\n\n"
            f"3 CUỐN SÁCH ĐƯỢC GIAO CHO CỤM NÀY:\n{picked_lines}"
        )
        return sys_prompt, picked

    def validate_host_block_raw(
        self,
        raw: str,
        picked: list[dict[str, Any]],
        provider_label: str,
        allow_sing: bool = True,
    ) -> dict[str, Any]:
        """Parses raw LLM/Web output and enforces price guardrail + platform compliance."""
        segs = self._parse_director_segments(raw)
        if not segs:
            raise ValueError("empty_director_segments")
        validated: list[dict[str, Any]] = []
        for seg in segs[:5]:
            if seg["type"] == "sing" and not allow_sing:
                continue
            speech = seg["speech"]
            sku = seg["sku"]
            guarded = False
            if seg["type"] == "book" or sku:
                speech, guarded = self.verify_price_guardrail(speech, sku or None, action="reply")
            speech, comp_hits = self.sanitize_compliance(speech)
            validated.append(
                {
                    "type": seg["type"],
                    "sku": sku,
                    "speech": speech,
                    "price_guarded": guarded,
                    "compliance_hits": comp_hits,
                    "provider": provider_label,
                }
            )
        if not validated:
            raise ValueError("empty_director_segments")
        return {
            "ok": True,
            "provider": provider_label,
            "segments": validated,
            "picked_skus": [str(b.get("code", "")).upper() for b in picked],
        }

    async def generate_host_block(
        self,
        recent_lines: list[str],
        recent_skus: list[str],
        include_sing: bool = False,
        director_hint: str = "",
        pinned_sku: str = "",
    ) -> dict[str, Any]:
        """Generates a cohesive 5-segment rolling host block (60% serious books / 30% story+interact / 10% sing)."""
        if not self.llm_enabled():
            return {"ok": False, "error": "llm_disabled", "segments": []}
        if self.is_llm_budget_exceeded():
            return {"ok": False, "error": "llm_budget_limit", "segments": []}

        sys_prompt, picked = self.build_host_block_prompt(
            recent_lines=recent_lines,
            recent_skus=recent_skus,
            include_sing=include_sing,
            director_hint=director_hint,
            pinned_sku=pinned_sku,
        )

        chain: list[tuple[str, str, str, float]] = []
        if self.primary_llm_enabled():
            chain.append((self.llm_provider, self.llm_api_key, self.llm_model, max(self.primary_timeout_sec, 16.0)))
        if self.fallback_llm_enabled():
            chain.append((self.fallback_provider, self.fallback_api_key, self.fallback_model, max(self.fallback_timeout_sec, 16.0)))

        t0 = time.perf_counter()
        last_err = ""
        for prov, key, model_override, timeout_sec in chain:
            try:
                rt = self._resolve_provider_runtime(prov, key, model_override)
                if rt is None:
                    continue
                raw = await self._call_runtime_raw(
                    rt,
                    sys_prompt,
                    "Hãy viết cụm 5 đoạn nối mạch theo đúng cấu trúc JSON.",
                    timeout_sec=timeout_sec,
                    max_tokens=950,
                    temperature=0.75,
                )
                out = self.validate_host_block_raw(raw, picked, prov, allow_sing=include_sing)
                self.record_llm_usage("director", chars=len(sys_prompt) + len(raw))
                out["latency_ms"] = round((time.perf_counter() - t0) * 1000, 1)
                return out
            except Exception as exc:
                print(f"[Director] {prov} failed ({type(exc).__name__}): {exc}", file=sys.stderr, flush=True)
                last_err = f"{prov}:{type(exc).__name__}"

        return {
            "ok": False,
            "error": last_err or "director_failed",
            "segments": [],
            "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
        }

    @staticmethod
    def _build_fallback_spotlight_beats(profile: dict[str, Any]) -> list[dict[str, Any]]:
        short_title = str(profile.get("name", "")).split(" - ")[0].strip() or "cuốn sách này"
        author = str(profile.get("author", "") or "").strip()
        pages = str(profile.get("pages", "") or "").strip()
        cover = str(profile.get("cover_type", "") or "").strip()
        def _end_punct(s: str) -> str:
            t = s.strip()
            if not t:
                return ""
            return t if t[-1] in ".!?" else t + "."

        kps = [str(x).strip() for x in (profile.get("key_points") or []) if str(x).strip()]
        summary = str(profile.get("summary", "") or "").strip()
        target = str(profile.get("target_readers", "") or "").strip()

        hook_speech = (
            f"Cả nhà ơi, có bao giờ anh chị tự hỏi điều gì tạo nên sự khác biệt thật sự trong công việc và cuộc sống chưa? "
            f"Hôm nay em mời cả nhà dành một phút đi sâu vào cuốn {short_title}."
        )
        author_bit = f" của tác giả {author}" if author else ""
        spec_bits = [b for b in (pages, cover.lower() if cover else "") if b]
        spec_txt = f" ({', '.join(spec_bits)})" if spec_bits else ""
        if len(kps) >= 2:
            kp1 = _end_punct(kps[0])
            kp2 = _end_punct(kps[1])
            insights_speech = (
                f"Trong {short_title}{author_bit}{spec_txt}, có những góc nhìn rất đáng nhớ: "
                f"thứ nhất, {kp1} Thứ hai, {kp2}"
            )
            if len(kps) >= 3 and len(insights_speech.split()) < 65:
                insights_speech += f" Ngoài ra còn có điểm hay là {_end_punct(kps[2])}"
        elif summary:
            insights_speech = f"Cuốn {short_title}{author_bit}{spec_txt} nổi bật với nội dung: {_end_punct(summary)}"
        else:
            insights_speech = (
                f"Cuốn {short_title}{author_bit}{spec_txt} mang đến góc nhìn hệ thống, nhiều ví dụ thực tế và bài học dễ áp dụng ngay mỗi ngày."
            )

        if target:
            audience_speech = f"Cuốn này đặc biệt hợp với {_end_punct(target)} Đọc xong anh chị sẽ có thêm khung tư duy rõ ràng hơn rất nhiều."
        else:
            audience_speech = (
                f"Ai đang muốn nâng cấp tư duy, làm việc tỉnh táo hơn hoặc tìm một cuốn sách đọc chậm mà thấm thì {short_title} là lựa chọn rất đáng có trên kệ."
            )

        price = int(profile.get("price") or 0)
        promo = int(profile.get("promo_price") or price or 0)
        v_price = int(profile.get("voucher_price") or 0)
        v_disc = int(profile.get("voucher_discount") or 0)
        if profile.get("in_catalog") and promo > 0:
            price_part = f"Giá bìa {format_vnd(price)}, giá trên live chỉ {format_vnd(promo)}" if price > promo else f"Giá trên live chỉ {format_vnd(promo)}"
            v_part = f", áp voucher còn {format_vnd(v_price)}" if (v_disc > 0 and 0 < v_price < promo) else ""
            offer_speech = f"{price_part}{v_part}. Anh chị ưng cuốn {short_title} thì bấm giỏ hàng góc trái chốt ngay trước khi hết ưu đãi nha!"
        elif price > 0:
            offer_speech = f"Giá tham khảo chính hãng Alpha Books là {format_vnd(price)}. Anh chị nhắn tin trong giỏ hàng để shop kiểm tra mã ưu đãi phiên live cho mình nha!"
        else:
            offer_speech = f"Anh chị quan tâm cuốn {short_title} hãy nhắn tin trong giỏ hàng để shop báo giá ưu đãi chính hãng nhanh nhất nha!"

        speeches = (hook_speech, insights_speech, audience_speech, offer_speech)
        return [
            {"stage": spec["stage"], "clip": spec["clip"], "tone": spec["tone"], "speech": sp}
            for spec, sp in zip(_SPOTLIGHT_BEATS, speeches)
        ]

    @staticmethod
    def _parse_spotlight_beats(raw: str) -> list[dict[str, Any]]:
        cleaned = (raw or "").strip()
        if cleaned.startswith("```"):
            cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.IGNORECASE | re.DOTALL).strip()
        if not cleaned.startswith("{"):
            m = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
            if m:
                cleaned = m.group(0)
        data = json.loads(cleaned)
        raw_beats = data.get("beats", []) if isinstance(data, dict) else []
        if not isinstance(raw_beats, list):
            return []
        spec_by_stage = {s["stage"]: s for s in _SPOTLIGHT_BEATS}
        out: list[dict[str, Any]] = []
        for idx, b in enumerate(raw_beats[:4]):
            if not isinstance(b, dict):
                continue
            speech = str(b.get("speech", "") or "").strip()
            if not speech:
                continue
            stage = str(b.get("stage", "") or "").strip().lower()
            spec = spec_by_stage.get(stage) or _SPOTLIGHT_BEATS[min(idx, len(_SPOTLIGHT_BEATS) - 1)]
            out.append({"stage": spec["stage"], "clip": spec["clip"], "tone": spec["tone"], "speech": speech})
        return out

    async def generate_book_spotlight(
        self,
        sku: str = "",
        url_or_query: str = "",
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        """Generate a cohesive 4-beat deep book pitch (50-75s, ~160-220 words) grounded in real Alpha Books content."""
        t0 = time.perf_counter()
        profile = await self.resolve_book_profile(sku=sku, url_or_query=url_or_query, force_refresh=force_refresh)
        if not profile or not profile.get("name"):
            return {"ok": False, "error": "Không tìm thấy nội dung sách phù hợp trên kho hoặc shop.alphabooks.vn"}

        sku_code = profile.get("sku") or None
        used_provider = "local_fallback"
        beats: list[dict[str, Any]] = []

        if self.llm_enabled() and not self.is_llm_budget_exceeded():
            ctx = self.format_web_book_context(profile, deep=True)
            if profile.get("in_catalog") and profile.get("promo_price"):
                price_info = (
                    f"TRONG KHO LIVE · Mã {sku_code} | Giá bìa {format_vnd(profile['price'])} | "
                    f"Giá live {format_vnd(profile['promo_price'])}"
                )
                if profile.get("voucher_discount") and 0 < int(profile.get("voucher_price") or 0) < int(profile["promo_price"]):
                    price_info += f" | Giá sau voucher {format_vnd(profile['voucher_price'])}"
            elif profile.get("price"):
                price_info = f"NGOÀI KHO LIVE · Giá tham khảo web {format_vnd(profile['price'])} (không tự bịa giá giảm/voucher, mời nhắn shop kiểm tra)."
            else:
                price_info = "NGOÀI KHO LIVE · Chưa có giá live (tuyệt đối không bịa giá, mời nhắn shop kiểm tra)."

            plat_name = "TikTok Shop Live" if self.compliance.get("platform") == "tiktok" else "Shopee Live"
            sys_prompt = (
                "Bạn là MC livestream chuyên nghiệp của Alpha Books. Hãy viết bài GIỚI THIỆU SÂU 4 NHỊP nối mạch nhau "
                "(tổng 160 đến 220 từ, khoảng 50 đến 75 giây đọc), trả về DUY NHẤT 1 JSON hợp lệ:\n"
                '{"beats":[{"stage":"hook","speech":"..."},{"stage":"insights","speech":"..."},{"stage":"audience","speech":"..."},{"stage":"offer","speech":"..."}]}\n\n'
                "4 NHỊP BẮT BUỘC:\n"
                "1. hook (35-50 từ): mở móc tâm lý / câu hỏi gần gũi chạm đúng nỗi đau người đọc rồi giới thiệu tên sách.\n"
                "2. insights (50-65 từ): nêu tác giả + 2 đến 3 ý chính hoặc ví dụ cụ thể RÚT TRỰC TIẾP từ dữ liệu sách bên dưới (không bịa).\n"
                "3. audience (35-50 từ): nói rõ ai nên đọc cuốn này và đọc xong áp dụng được điều gì thực tế.\n"
                "4. offer (35-50 từ): chốt giá chính xác theo mục GIÁ bên dưới (đọc kiểu '119 nghìn') và kêu gọi bấm giỏ hàng góc trái.\n\n"
                "QUY TẮC CỨNG:\n"
                "- Nghiêm túc, chỉn chu, thuyết phục, truyền cảm, KHÔNG đùa cợt.\n"
                "- Viết đầy đủ tiếng Việt tự nhiên cho giọng đọc TTS, CẤM teencode (ko, dc, ib, sp, k).\n"
                f"- TUÂN THỦ SÀN ({plat_name}): cấm nhắc sàn đối thủ, Zalo, Facebook, SĐT, chuyển khoản ngoài, từ cam kết tuyệt đối.\n"
                f"\nGIÁ BÁN:\n{price_info}\n\nDỮ LIỆU THẬT CỦA SÁCH:\n{ctx}"
            )
            chain: list[tuple[str, str, str, float]] = []
            if self.primary_llm_enabled():
                chain.append((self.llm_provider, self.llm_api_key, self.llm_model, max(self.primary_timeout_sec, 20.0)))
            if self.fallback_llm_enabled():
                chain.append((self.fallback_provider, self.fallback_api_key, self.fallback_model, max(self.fallback_timeout_sec, 20.0)))

            for prov, key, model_override, timeout_sec in chain:
                try:
                    rt = self._resolve_provider_runtime(prov, key, model_override)
                    if rt is None:
                        continue
                    raw = await self._call_runtime_raw(
                        rt,
                        sys_prompt,
                        "Viết bài giới thiệu sâu 4 nhịp theo đúng JSON.",
                        timeout_sec=timeout_sec,
                        max_tokens=1100,
                        temperature=0.68,
                    )
                    parsed_beats = self._parse_spotlight_beats(raw)
                    if len(parsed_beats) >= 2:
                        beats = parsed_beats
                        used_provider = prov
                        self.record_llm_usage("spotlight", chars=len(sys_prompt) + len(raw))
                        break
                except Exception as exc:
                    print(f"[Spotlight] {prov} failed ({type(exc).__name__}): {exc}", file=sys.stderr, flush=True)

        if not beats:
            beats = self._build_fallback_spotlight_beats(profile)

        validated: list[dict[str, Any]] = []
        for b in beats:
            speech = b["speech"]
            guarded = False
            if sku_code:
                speech, guarded = self.verify_price_guardrail(speech, sku_code, action="reply")
            speech, comp_hits = self.sanitize_compliance(speech)
            validated.append(
                {
                    "stage": b["stage"],
                    "clip": b["clip"],
                    "tone": b["tone"],
                    "speech": speech,
                    "price_guarded": guarded,
                    "compliance_hits": comp_hits,
                }
            )
        return {
            "ok": True,
            "book": profile,
            "beats": validated,
            "provider": used_provider,
            "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
        }

    async def _call_provider_json(
        self,
        provider: str,
        api_key: str,
        model_override: str,
        system_prompt: str,
        user_content: str,
        timeout_sec: float,
        max_tokens: int = 380,
    ) -> dict[str, str]:
        """Backward-compatible wrapper resolving built-in or custom provider ID."""
        rt = self._resolve_provider_runtime(provider, api_key, model_override)
        if rt is None:
            raise RuntimeError(f"Provider '{provider}' not configured")
        return await self._call_runtime_json(rt, system_prompt, user_content, timeout_sec, max_tokens=max_tokens)

    # ── Unanswered Log ────────────────────────────────────────────────────

    def log_unanswered(self, user: str, question: str, reason: str) -> None:
        self.unanswered_csv.parent.mkdir(parents=True, exist_ok=True)
        write_header = not self.unanswered_csv.exists() or self.unanswered_csv.stat().st_size == 0
        with self.unanswered_csv.open("a", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            if write_header:
                writer.writerow(["timestamp", "user", "question", "reason"])
            writer.writerow([datetime.now().strftime("%Y-%m-%d %H:%M:%S"), user, question, reason])

    def read_unanswered(self, limit: int = 50) -> list[dict[str, str]]:
        if not self.unanswered_csv.exists():
            return []
        with self.unanswered_csv.open("r", encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        return list(reversed(rows[-limit:]))

    def remove_unanswered(self, question: str) -> int:
        if not self.unanswered_csv.exists():
            return 0
        target_norm = normalize_vi(question)
        with self.unanswered_csv.open("r", encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        kept = [r for r in rows if normalize_vi(r.get("question", "")) != target_norm]
        removed = len(rows) - len(kept)
        if removed == 0:
            return 0
        tmp_path = self.unanswered_csv.with_suffix(".csv.tmp")
        with tmp_path.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["timestamp", "user", "question", "reason"])
            for r in kept:
                writer.writerow([r.get("timestamp", ""), r.get("user", ""), r.get("question", ""), r.get("reason", "")])
        os.replace(tmp_path, self.unanswered_csv)
        return removed

    # ── Main Entry ────────────────────────────────────────────────────────

    def _answer_local_rules(self, user: str, question: str, t0: float, fallback_reason: str, allow_sing: bool = True) -> QAResult:
        norm = normalize_vi(question)
        item = self._match_catalog(norm)
        if item is not None:
            safe_ans, comp_hits = self.sanitize_compliance(self._format_catalog_answer(item))
            if self.user_memory_enabled:
                self.record_user_turn(user, question, safe_ans)
            return QAResult(
                answer=safe_ans,
                layer="rule_catalog",
                latency_ms=round((time.perf_counter() - t0) * 1000, 1),
                matched_id=str(item.get("code", "")),
                action="reply",
                tone="shopee_mc",
                sku=str(item.get("code", "")),
                compliance_hits=comp_hits,
            )

        faq_item = self._match_faq(norm)
        if faq_item is not None:
            safe_ans, comp_hits = self.sanitize_compliance(str(faq_item["answer"]))
            if self.user_memory_enabled:
                self.record_user_turn(user, question, safe_ans)
            return QAResult(
                answer=safe_ans,
                layer="rule_faq",
                latency_ms=round((time.perf_counter() - t0) * 1000, 1),
                matched_id=str(faq_item.get("id", "")),
                action="reply",
                tone="expert" if faq_item.get("id") in ("return_policy", "authentic", "vat_invoice", "inspect") else "shopee_mc",
                compliance_hits=comp_hits,
            )

        if allow_sing and self._is_sing_request(norm):
            safe_ans, comp_hits = self.sanitize_compliance(self.next_song_intro("siêu ủ ê"))
            return QAResult(
                answer=safe_ans,
                layer="rule_sing",
                latency_ms=round((time.perf_counter() - t0) * 1000, 1),
                matched_id="sing_request",
                action="sing",
                tone="genz",
                compliance_hits=comp_hits,
            )

        self.log_unanswered(user, question, fallback_reason)
        safe_ans, comp_hits = self.sanitize_compliance(self._next_fallback_reply())
        return QAResult(
            answer=safe_ans,
            layer="fallback",
            latency_ms=round((time.perf_counter() - t0) * 1000, 1),
            matched_id=fallback_reason,
            action="reply",
            tone="shopee_mc",
            compliance_hits=comp_hits,
        )

    async def answer(self, user: str, question: str, allow_sing: bool = True) -> QAResult:
        t0 = time.perf_counter()

        asks_deep = self._is_deep_book_question(question)
        matched_pre = self._match_catalog(normalize_vi(question))
        web_info: dict[str, Any] | None = None
        if asks_deep and matched_pre is not None and (matched_pre.get("full_description") or matched_pre.get("key_points")):
            web_info = self._build_book_profile(matched_pre, None)
        elif self.web_lookup_enabled:
            web_q = self._needs_web_book_lookup(question, matched_pre)
            if web_q:
                web_info = await self.lookup_alphabooks_web(web_q)

        if self.llm_enabled():
            if self.is_llm_budget_exceeded():
                return self._answer_local_rules(user, question, t0, fallback_reason="llm_budget_limit", allow_sing=allow_sing)
            mem_block = ""
            if self.user_memory_enabled:
                past = self.get_user_history(user)
                if past:
                    lines = [f"- Khách: {pq} | MC: {pa}" for pq, pa in past[-4:]]
                    mem_block = "LỊCH SỬ GẦN ĐÂY CỦA KHÁCH NÀY (để trả lời nối mạch):\n" + "\n".join(lines) + "\n\n"
            web_block = (
                f"THÔNG TIN TRA CỨU TRỰC TIẾP TỪ SHOP.ALPHABOOKS.VN:\n{self.format_web_book_context(web_info, deep=asks_deep)}\n\n"
                if web_info
                else ""
            )
            deep_note = (
                "LƯU Ý: Khách đang hỏi sâu về nội dung sách — được phép trả lời chi tiết 70 đến 110 từ, "
                "nêu rõ tác giả, 2–3 ý/ví dụ đắt giá rút từ dữ liệu sách ở trên, ai nên đọc và chốt giá live/voucher rõ ràng.\n\n"
                if (asks_deep and (web_info or matched_pre))
                else ""
            )
            matched_faqs: list[dict[str, Any]] = []
            faq_block = ""
            if len(self.faq) > 20:
                matched_faqs = self.retrieve_faqs(question, top_k=3)
                if matched_faqs:
                    f_lines = []
                    for f in matched_faqs:
                        label = f"{f['id']}" + (f" · {f['topic']}" if f.get("topic") else "")
                        f_lines.append(f"- [{label}]: {str(f.get('answer', ''))[:700]}")
                    faq_block = (
                        "KỊCH BẢN WHITELIST / FAQ KHỚP NHẤT (bám sát đúng ý, giữ văn phong chuẩn mực Alpha Books):\n"
                        + "\n".join(f_lines)
                        + "\n\n"
                    )
            mode = self.retrieval_mode()
            if mode == "full_prefix_cache":
                system_prompt = self._build_prefix_prompt(self.catalog, allow_sing=allow_sing)
                user_content = f"{faq_block}{web_block}{deep_note}{mem_block}Khách ({user}): {question}"
            else:
                top_products = self.retrieve_products(question, top_k=8)
                system_prompt = self._build_prefix_prompt(None, allow_sing=allow_sing)
                user_content = (
                    f"SÁCH LIÊN QUAN NHẤT:\n{self._format_product_lines(top_products)}\n\n"
                    f"{faq_block}{web_block}{deep_note}{mem_block}Khách ({user}): {question}"
                )

            chain: list[tuple[str, str, str, float]] = []
            if self.primary_llm_enabled():
                chain.append((self.llm_provider, self.llm_api_key, self.llm_model, self.primary_timeout_sec))
            if self.fallback_llm_enabled():
                chain.append((self.fallback_provider, self.fallback_api_key, self.fallback_model, self.fallback_timeout_sec))

            has_long_faq = any(len(str(f.get("answer", ""))) > 300 for f in matched_faqs)
            req_max_tokens = 560 if (has_long_faq or (asks_deep and (web_info or matched_pre))) else 380
            last_err = ""
            for prov, key, model_override, timeout_sec in chain:
                try:
                    try:
                        parsed = await self._call_provider_json(
                            prov, key, model_override, system_prompt, user_content, timeout_sec, max_tokens=req_max_tokens
                        )
                    except TypeError:
                        # Compatibility with monkeypatched fake _call_provider_json(prov, key, model, sys, user, timeout)
                        parsed = await self._call_provider_json(
                            prov, key, model_override, system_prompt, user_content, timeout_sec
                        )
                    action = parsed["action"]
                    tone = parsed["tone"]
                    sku = parsed["sku"] or None
                    needs_review = bool(parsed.get("needs_review", False))
                    speech = parsed["speech"]

                    if action == "ignore":
                        return QAResult(
                            answer="",
                            layer=f"llm:{prov}",
                            latency_ms=round((time.perf_counter() - t0) * 1000, 1),
                            matched_id="ignored",
                            action="ignore",
                            tone=tone,
                            sku=sku,
                        )
                    if not speech or (action == "unanswered" and not speech):
                        reason = f"llm_{prov}_unanswered"
                        self.log_unanswered(user, question, reason)
                        return QAResult(
                            answer=self._next_fallback_reply(),
                            layer="fallback",
                            latency_ms=round((time.perf_counter() - t0) * 1000, 1),
                            matched_id=reason,
                            action="reply",
                            tone="shopee_mc",
                        )

                    if not allow_sing and action == "sing":
                        action = "chitchat"

                    if needs_review or action == "unanswered":
                        self.log_unanswered(user, question, f"needs_review:{prov}")
                        if action == "unanswered":
                            action = "chitchat"

                    safe_speech, guarded = self.verify_price_guardrail(speech, sku, action=action)
                    safe_speech, comp_hits = self.sanitize_compliance(safe_speech)
                    self.record_llm_usage("comment", chars=len(user_content) + len(safe_speech))
                    if self.user_memory_enabled:
                        self.record_user_turn(user, question, safe_speech)
                    return QAResult(
                        answer=safe_speech,
                        layer=f"llm:{prov}",
                        latency_ms=round((time.perf_counter() - t0) * 1000, 1),
                        matched_id=sku or prov,
                        action=action,
                        tone=tone,
                        sku=sku,
                        price_guarded=guarded,
                        compliance_hits=comp_hits,
                    )
                except Exception as exc:
                    print(f"[QA] {prov} failed ({type(exc).__name__}): {exc}", file=sys.stderr, flush=True)
                    last_err = f"{prov}:{type(exc).__name__}"

            if web_info and web_info.get("name"):
                facts = []
                if web_info.get("author"):
                    facts.append(f"tác giả {web_info['author']}")
                if web_info.get("pages"):
                    facts.append(f"dày {web_info['pages']}")
                if web_info.get("cover_type"):
                    facts.append(str(web_info["cover_type"]).lower())
                fact_txt = (", ".join(facts) + ". ") if facts else ""
                ans, hits = self.sanitize_compliance(f"Dạ theo thông tin chính hãng Alpha Books, cuốn {web_info['name'].split(' - ')[0]} {fact_txt}Anh chị xem chi tiết hoặc nhắn tin trong giỏ hàng để shop tư vấn nhanh nha!")
                return QAResult(answer=ans, layer="web_alphabooks", latency_ms=round((time.perf_counter() - t0) * 1000, 1), matched_id="web", action="reply", tone="expert", compliance_hits=hits)
            return self._answer_local_rules(user, question, t0, fallback_reason=f"llm_chain_failed:{last_err}", allow_sing=allow_sing)

        if web_info and web_info.get("name") and self._match_catalog(normalize_vi(question)) is None:
            facts = []
            if web_info.get("author"):
                facts.append(f"tác giả {web_info['author']}")
            if web_info.get("pages"):
                facts.append(f"dày {web_info['pages']}")
            if web_info.get("cover_type"):
                facts.append(str(web_info["cover_type"]).lower())
            fact_txt = (", ".join(facts) + ". ") if facts else ""
            ans, hits = self.sanitize_compliance(f"Dạ theo thông tin chính hãng Alpha Books, cuốn {web_info['name'].split(' - ')[0]} {fact_txt}Anh chị xem trong giỏ hàng giúp em nha!")
            return QAResult(answer=ans, layer="web_alphabooks", latency_ms=round((time.perf_counter() - t0) * 1000, 1), matched_id="web", action="reply", tone="expert", compliance_hits=hits)
        return self._answer_local_rules(user, question, t0, fallback_reason="no_rule_match_llm_disabled", allow_sing=allow_sing)
