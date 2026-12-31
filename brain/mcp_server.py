"""MCP (Model Context Protocol) JSON-RPC 2.0 server for Alpha Books AI Live.

Supports both:
  1. Direct stdio transport (`python brain/mcp_server.py`) for Claude Desktop,
     Gemini CLI, Antigravity, Cursor, etc. — proxies tool calls to Brain (:8090).
  2. In-process / HTTP handler (`MCP_TOOLS`, `handle_mcp_jsonrpc`) imported by
     `brain/server.py` at `POST /mcp` for ChatGPT, n8n, or remote MCP clients.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from collections.abc import Awaitable, Callable
from typing import Any

import httpx

MCP_PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "alpha-books-ai-live", "version": "1.0.0"}

MCP_TOOLS: list[dict[str, Any]] = [
    {
        "name": "get_live_status",
        "description": "Xem trạng thái 4 dịch vụ live (RTMP, TTS, MC, Brain), phần cứng GPU/VRAM, sách đang ghim và chế độ giọng đang dùng.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "search_books",
        "description": "Tìm sách trong kho Alpha Books (giá bìa, giá live, voucher, phân loại, tồn kho) hoặc tra cứu sâu trên shop.alphabooks.vn.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Tên sách, mã SP (VD: S01) hoặc link shop.alphabooks.vn"},
                "deep_web": {"type": "boolean", "description": "Có kéo nội dung chi tiết từ shop.alphabooks.vn không", "default": False},
            },
            "required": ["query"],
        },
    },
    {
        "name": "speak_now",
        "description": "Cho MC livestream đọc ngay một câu tiếng Việt lên sóng (qua bộ lọc từ cấm Shopee/TikTok).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Nội dung câu MC cần đọc to"},
                "interrupt": {"type": "boolean", "description": "Có ngắt câu MC đang đọc dở để nói ngay không", "default": False},
            },
            "required": ["text"],
        },
    },
    {
        "name": "review_book_deep",
        "description": "Cho MC thuyết trình Review Sâu 4 nhịp (50–75 giây: Mở móc → Ý chính → Ai nên đọc → Chốt giá) cho 1 cuốn sách.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "sku": {"type": "string", "description": "Mã sách trong kho (VD: S01, S16)"},
                "url_or_query": {"type": "string", "description": "Hoặc tên sách / link shop.alphabooks.vn"},
                "interrupt": {"type": "boolean", "default": True},
            },
        },
    },
    {
        "name": "pin_flash_sale",
        "description": "Ghim 1 mã sách chủ lực lên OBS Overlay & Đạo diễn AI, tùy chọn bật đồng hồ đếm ngược Flash Sale.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "sku": {"type": "string", "description": "Mã sách cần ghim (để trống để bỏ ghim)"},
                "duration_sec": {"type": "integer", "description": "Số giây đếm ngược Flash Sale (0 = không bật đếm ngược)", "default": 0},
            },
        },
    },
    {
        "name": "set_director_hint",
        "description": "Gửi chỉ đạo nóng cho Đạo diễn AI để đổi chủ đề dẫn chuyện hoặc viết cụm kịch bản mới ngay.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "hint": {"type": "string", "description": "Gợi ý chủ đề (VD: tập trung sách tâm lý và combo tiết kiệm)"},
                "regenerate_now": {"type": "boolean", "default": True},
            },
            "required": ["hint"],
        },
    },
    {
        "name": "switch_tts_provider",
        "description": "Chuyển đổi nhanh hãng giọng đọc MC (vieneu, edge, elevenlabs, minimax, vbee, openai_tts).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "provider": {
                    "type": "string",
                    "enum": ["vieneu", "edge", "elevenlabs", "minimax", "vbee", "openai_tts"],
                    "description": "Tên hãng TTS cần kích hoạt",
                },
                "voice_id": {"type": "string", "description": "Mã giọng cụ thể (tùy chọn)"},
            },
            "required": ["provider"],
        },
    },
    {
        "name": "get_recent_comments",
        "description": "Lấy danh sách bình luận khách và lượt trả lời gần nhất của MC trên phiên live.",
        "inputSchema": {
            "type": "object",
            "properties": {"limit": {"type": "integer", "default": 12}},
        },
    },
    {
        "name": "get_analytics",
        "description": "Xem thống kê phiên live trong ngày (tổng lượt, khách VIP, độ trễ TB, lọc từ cấm, Top sách được hỏi nhiều).",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "sync_shopee_bag",
        "description": "Đồng bộ danh sách sản phẩm / giá sale / tồn kho / mã ghim từ gian hàng Shopee vào kho live.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "items": {
                    "type": "array",
                    "description": "Danh sách sản phẩm {name, price, promo_price, stock_qty, is_pinned}",
                    "items": {"type": "object"},
                },
                "auto_pin": {"type": "boolean", "default": True},
            },
            "required": ["items"],
        },
    },
]


def _jsonrpc_ok(req_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _jsonrpc_err(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


async def handle_mcp_jsonrpc(
    payload: dict[str, Any],
    executor: Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]],
) -> dict[str, Any] | None:
    """Process one MCP JSON-RPC 2.0 request dict; returns None for notifications."""
    if not isinstance(payload, dict):
        return _jsonrpc_err(None, -32600, "Invalid JSON-RPC request")
    method = str(payload.get("method", "") or "")
    req_id = payload.get("id")
    params = payload.get("params") if isinstance(payload.get("params"), dict) else {}

    # Notifications have no id and expect no response
    if method.startswith("notifications/"):
        return None

    if method == "initialize":
        return _jsonrpc_ok(
            req_id,
            {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO,
            },
        )
    if method == "ping":
        return _jsonrpc_ok(req_id, {})
    if method == "tools/list":
        return _jsonrpc_ok(req_id, {"tools": MCP_TOOLS})
    if method == "tools/call":
        name = str(params.get("name", "") or "").strip()
        args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        if not name or not any(t["name"] == name for t in MCP_TOOLS):
            return _jsonrpc_err(req_id, -32602, f"Unknown tool: {name}")
        try:
            data = await executor(name, args)
            return _jsonrpc_ok(
                req_id,
                {
                    "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}],
                    "isError": False,
                },
            )
        except Exception as exc:
            return _jsonrpc_ok(
                req_id,
                {
                    "content": [{"type": "text", "text": json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)}],
                    "isError": True,
                },
            )

    return _jsonrpc_err(req_id, -32601, f"Method not found: {method}")


async def _http_brain_executor(name: str, args: dict[str, Any]) -> dict[str, Any]:
    """Used by standalone stdio MCP server to forward tool calls to local Brain (:8090)."""
    base = os.getenv("BRAIN_URL", "http://127.0.0.1:8090").rstrip("/")
    headers: dict[str, str] = {"Content-Type": "application/json"}
    token = os.getenv("MCP_TOKEN", "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"

    async with httpx.AsyncClient(timeout=25.0) as client:
        res = await client.post(
            f"{base}/mcp",
            headers=headers,
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}},
        )
        res.raise_for_status()
        body = res.json()
        if "error" in body:
            raise RuntimeError(body["error"].get("message", "MCP error"))
        content = ((body.get("result") or {}).get("content") or [{}])[0].get("text", "{}")
        return json.loads(content)


async def _run_stdio_loop() -> None:
    """Standard MCP newline-delimited JSON-RPC stdio transport."""
    for line in sys.stdin:
        raw = line.strip()
        if not raw:
            continue
        try:
            req = json.loads(raw)
        except Exception:
            out = _jsonrpc_err(None, -32700, "Parse error")
            sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
            sys.stdout.flush()
            continue
        resp = await handle_mcp_jsonrpc(req, _http_brain_executor)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    asyncio.run(_run_stdio_loop())
