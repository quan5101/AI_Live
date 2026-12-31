"""Shopee Live comment reader adapters (Open Platform v2 API + Playwright scaffold)."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import time
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import urlencode

import httpx


class ShopeeOpenAPIClient:
    """Official Shopee Open Platform v2 Livestream comment poller."""

    COMMENT_PATH = "/api/v2/livestream/get_latest_comment_list"

    def __init__(
        self,
        partner_id: str,
        partner_key: str,
        access_token: str,
        session_id: str,
        base_url: str = "https://partner.shopeemobile.com",
    ) -> None:
        self.partner_id = str(partner_id).strip()
        self.partner_key = str(partner_key).strip()
        self.access_token = str(access_token).strip()
        self.session_id = str(session_id).strip()
        self.base_url = base_url.rstrip("/")
        self._seen_ids: set[str] = set()

    def build_signed_params(self, timestamp: int | None = None, path: str | None = None) -> dict[str, str | int]:
        ts = int(time.time()) if timestamp is None else int(timestamp)
        api_path = path or self.COMMENT_PATH
        base_string = f"{self.partner_id}{api_path}{ts}{self.access_token}{self.session_id}"
        sign = hmac.new(
            self.partner_key.encode("utf-8"),
            base_string.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        return {
            "partner_id": int(self.partner_id) if self.partner_id.isdigit() else self.partner_id,
            "timestamp": ts,
            "access_token": self.access_token,
            "session_id": self.session_id,
            "sign": sign,
        }

    def extract_new_comments(self, payload: dict[str, Any]) -> list[dict[str, Any]]:
        """Deduplicates comments by comment_id across poll intervals."""
        items = payload.get("response", {}).get("list", []) or []
        fresh: list[dict[str, Any]] = []
        for item in items:
            cid = str(item.get("comment_id", ""))
            if cid and cid in self._seen_ids:
                continue
            if cid:
                self._seen_ids.add(cid)
            fresh.append(
                {
                    "comment_id": cid,
                    "user": item.get("user_name") or str(item.get("user_id", "khach")),
                    "text": str(item.get("comment_content", "")).strip(),
                    "created_at": float(item.get("comment_time") or time.time()),
                }
            )
        # Bound memory for long 24/7 streams
        if len(self._seen_ids) > 5000:
            self._seen_ids = set(list(self._seen_ids)[-2000:])
        return fresh

    async def fetch_latest(self) -> list[dict[str, Any]]:
        params = self.build_signed_params()
        async with httpx.AsyncClient(timeout=8.0) as client:
            res = await client.get(f"{self.base_url}{self.COMMENT_PATH}", params=params)
            res.raise_for_status()
            return self.extract_new_comments(res.json())

    async def poll_forever(
        self,
        on_comment: Callable[[str, str, float], Awaitable[None]],
        on_error: Callable[[str], Awaitable[None]] | None = None,
        interval_sec: float = 4.0,
    ) -> None:
        while True:
            try:
                for c in await self.fetch_latest():
                    if c["text"]:
                        await on_comment(c["user"], c["text"], c["created_at"])
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if on_error:
                    await on_error(f"Shopee Open API poll error: {exc}")
            await asyncio.sleep(interval_sec)


class ShopeePlaywrightReader:
    """Optional scaffold for local Live Dashboard WebSocket capture (disabled by default).

    Does NOT bypass logins or CAPTCHAs — alerts the operator via callback if blocked.
    """

    def __init__(self, live_url: str) -> None:
        self.live_url = live_url

    async def run(
        self,
        on_comment: Callable[[str, str, float], Awaitable[None]],
        on_alert: Callable[[str], Awaitable[None]],
    ) -> None:
        try:
            from playwright.async_api import async_playwright  # type: ignore
        except ImportError:
            await on_alert("Playwright chưa được cài trong brain/.venv (giữ SHOPEE_COMMENT_MODE=mock).")
            return

        await on_alert("Chế độ Playwright đang ở khung chờ. Cần mở profile đăng nhập hợp lệ thủ công, không tự vượt CAPTCHA.")
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=False)
            page = await browser.new_page()
            await page.goto(self.live_url, wait_until="domcontentloaded")
            # shortcut: WS payload schema changes periodically, inspect DevTools and wire parser once whitelisted.
            await on_alert(f"Đã mở {self.live_url}. Vui lòng cấu hình parser WebSocket theo phiên Live thực tế.")
            try:
                while True:
                    await asyncio.sleep(10)
            finally:
                await browser.close()


class TikTokLiveReader:
    """Real-time TikTok Live comment & join reader using TikTokLive."""

    def __init__(
        self,
        username: str,
        welcome_enabled: bool = False,
        welcome_cooldown_sec: float = 25.0,
    ) -> None:
        self.username = username.strip().lstrip("@")
        self.welcome_enabled = bool(welcome_enabled)
        self.welcome_cooldown_sec = max(10.0, float(welcome_cooldown_sec))
        self._client: Any = None
        self._task: asyncio.Task[Any] | None = None
        self._last_welcome_at: float = 0.0
        self.status_info: dict[str, Any] = {
            "running": False,
            "connected": False,
            "username": self.username,
            "welcome_enabled": self.welcome_enabled,
            "comments_received": 0,
            "joins_received": 0,
            "last_error": "",
            "started_at": 0.0,
        }

    def status(self) -> dict[str, Any]:
        return dict(self.status_info)

    async def start(
        self,
        on_comment: Callable[[str, str, float], Awaitable[Any]],
        on_welcome: Callable[[str], Awaitable[Any]] | None = None,
    ) -> None:
        if not self.username:
            raise ValueError("Chưa nhập @username TikTok")
        if self._task and not self._task.done():
            await self.stop()

        try:
            from TikTokLive import TikTokLiveClient  # type: ignore
            from TikTokLive.events import CommentEvent, ConnectEvent, DisconnectEvent, JoinEvent  # type: ignore
        except ImportError as exc:
            self.status_info["last_error"] = "Thiếu thư viện TikTokLive trong brain/.venv"
            raise RuntimeError(self.status_info["last_error"]) from exc

        client = TikTokLiveClient(unique_id=self.username)
        self._client = client
        self.status_info.update({
            "running": True,
            "connected": False,
            "username": self.username,
            "welcome_enabled": self.welcome_enabled,
            "comments_received": 0,
            "joins_received": 0,
            "last_error": "",
            "started_at": time.time(),
        })

        @client.on(ConnectEvent)
        async def _on_connect(_event: Any) -> None:
            self.status_info["connected"] = True
            self.status_info["last_error"] = ""

        @client.on(DisconnectEvent)
        async def _on_disconnect(_event: Any) -> None:
            self.status_info["connected"] = False

        @client.on(CommentEvent)
        async def _on_comment(event: Any) -> None:
            text = str(getattr(event, "comment", "") or "").strip()
            user_obj = getattr(event, "user", None)
            user = (
                str(getattr(user_obj, "nickname", "") or getattr(user_obj, "unique_id", "") or "Khách TikTok").strip()
            )
            if text:
                self.status_info["comments_received"] = int(self.status_info["comments_received"]) + 1
                await on_comment(user, text, time.time())

        @client.on(JoinEvent)
        async def _on_join(event: Any) -> None:
            self.status_info["joins_received"] = int(self.status_info["joins_received"]) + 1
            if not self.welcome_enabled or on_welcome is None:
                return
            now = time.time()
            if now - self._last_welcome_at < self.welcome_cooldown_sec:
                return
            user_obj = getattr(event, "user", None)
            user = str(getattr(user_obj, "nickname", "") or getattr(user_obj, "unique_id", "") or "").strip()
            if user:
                self._last_welcome_at = now
                await on_welcome(user)

        async def _runner() -> None:
            try:
                await client.start()
            except asyncio.CancelledError:
                pass
            except Exception as exc:
                self.status_info["last_error"] = f"{type(exc).__name__}: {exc}"
            finally:
                self.status_info["connected"] = False
                self.status_info["running"] = False

        self._task = asyncio.create_task(_runner())

    async def stop(self) -> None:
        self.status_info["running"] = False
        self.status_info["connected"] = False
        client = self._client
        self._client = None
        if client is not None:
            try:
                await client.disconnect()
            except Exception:
                pass
        if self._task is not None and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
        self._task = None


class ShopeeShopClient:
    """Official Shopee Open Platform v2 client for shop products, models, promotions, vouchers & live bag."""

    AUTH_PARTNER_PATH = "/api/v2/shop/auth_partner"
    TOKEN_GET_PATH = "/api/v2/auth/token/get"
    TOKEN_REFRESH_PATH = "/api/v2/auth/access_token/get"
    ITEM_LIST_PATH = "/api/v2/product/get_item_list"
    ITEM_BASE_INFO_PATH = "/api/v2/product/get_item_base_info"
    MODEL_LIST_PATH = "/api/v2/product/get_model_list"
    ITEM_PROMO_PATH = "/api/v2/product/get_item_promotion"
    VOUCHER_LIST_PATH = "/api/v2/voucher/get_voucher_list"
    LIVE_ITEM_LIST_PATH = "/api/v2/livestream/get_item_list"

    def __init__(
        self,
        partner_id: str,
        partner_key: str,
        shop_id: str = "",
        access_token: str = "",
        refresh_token: str = "",
        expires_at: float = 0.0,
        base_url: str = "https://partner.shopeemobile.com",
    ) -> None:
        self.partner_id = str(partner_id or "").strip()
        self.partner_key = str(partner_key or "").strip()
        self.shop_id = str(shop_id or "").strip()
        self.access_token = str(access_token or "").strip()
        self.refresh_token = str(refresh_token or "").strip()
        self.expires_at = float(expires_at or 0.0)
        self.base_url = base_url.rstrip("/")

    def _pid_val(self) -> int | str:
        return int(self.partner_id) if self.partner_id.isdigit() else self.partner_id

    def _sid_val(self) -> int | str:
        return int(self.shop_id) if self.shop_id.isdigit() else self.shop_id

    def sign_public(self, path: str, ts: int) -> str:
        base = f"{self.partner_id}{path}{ts}"
        return hmac.new(self.partner_key.encode("utf-8"), base.encode("utf-8"), hashlib.sha256).hexdigest()

    def sign_shop(self, path: str, ts: int) -> str:
        base = f"{self.partner_id}{path}{ts}{self.access_token}{self.shop_id}"
        return hmac.new(self.partner_key.encode("utf-8"), base.encode("utf-8"), hashlib.sha256).hexdigest()

    def build_auth_url(self, redirect_url: str, ts: int | None = None) -> str:
        if not self.partner_id or not self.partner_key:
            raise ValueError("Thiếu Partner ID hoặc Partner Key của Shopee Open Platform")
        now_ts = int(time.time()) if ts is None else int(ts)
        sign = self.sign_public(self.AUTH_PARTNER_PATH, now_ts)
        q = urlencode({
            "partner_id": self._pid_val(),
            "timestamp": now_ts,
            "sign": sign,
            "redirect": redirect_url.strip(),
        })
        return f"{self.base_url}{self.AUTH_PARTNER_PATH}?{q}"

    async def exchange_code(self, code: str, shop_id: str | None = None) -> dict[str, Any]:
        sid = str(shop_id or self.shop_id).strip()
        if not self.partner_id or not self.partner_key or not code.strip() or not sid:
            raise ValueError("Thiếu Partner ID, Partner Key, code hoặc shop_id để lấy token")
        ts = int(time.time())
        sign = self.sign_public(self.TOKEN_GET_PATH, ts)
        params = {"partner_id": self._pid_val(), "timestamp": ts, "sign": sign}
        body = {
            "code": code.strip(),
            "shop_id": int(sid) if sid.isdigit() else sid,
            "partner_id": self._pid_val(),
        }
        async with httpx.AsyncClient(timeout=12.0) as client:
            res = await client.post(f"{self.base_url}{self.TOKEN_GET_PATH}", params=params, json=body)
            res.raise_for_status()
            data = res.json()
        if data.get("error"):
            raise RuntimeError(f"Shopee auth error: {data.get('error')} - {data.get('message', '')}")
        self.shop_id = sid
        self.access_token = str(data.get("access_token", "") or "").strip()
        self.refresh_token = str(data.get("refresh_token", "") or "").strip()
        expire_in = int(data.get("expire_in", 14400) or 14400)
        self.expires_at = time.time() + expire_in
        return {
            "shop_id": self.shop_id,
            "access_token": self.access_token,
            "refresh_token": self.refresh_token,
            "expire_in": expire_in,
            "expires_at": self.expires_at,
        }

    async def refresh_access_token(self) -> dict[str, Any]:
        if not self.partner_id or not self.partner_key or not self.refresh_token or not self.shop_id:
            raise ValueError("Thiếu thông tin refresh_token / shop_id để gia hạn token Shopee")
        ts = int(time.time())
        sign = self.sign_public(self.TOKEN_REFRESH_PATH, ts)
        params = {"partner_id": self._pid_val(), "timestamp": ts, "sign": sign}
        body = {
            "refresh_token": self.refresh_token,
            "shop_id": self._sid_val(),
            "partner_id": self._pid_val(),
        }
        async with httpx.AsyncClient(timeout=12.0) as client:
            res = await client.post(f"{self.base_url}{self.TOKEN_REFRESH_PATH}", params=params, json=body)
            res.raise_for_status()
            data = res.json()
        if data.get("error"):
            raise RuntimeError(f"Shopee refresh error: {data.get('error')} - {data.get('message', '')}")
        self.access_token = str(data.get("access_token", "") or "").strip()
        if data.get("refresh_token"):
            self.refresh_token = str(data.get("refresh_token")).strip()
        expire_in = int(data.get("expire_in", 14400) or 14400)
        self.expires_at = time.time() + expire_in
        return {
            "access_token": self.access_token,
            "refresh_token": self.refresh_token,
            "expire_in": expire_in,
            "expires_at": self.expires_at,
        }

    async def _ensure_valid_token(self) -> bool:
        if self.refresh_token and (not self.access_token or (self.expires_at > 0 and time.time() >= self.expires_at - 600)):
            await self.refresh_access_token()
            return True
        if not self.access_token:
            raise ValueError("Chưa có access_token — hãy bấm Ủy quyền Shop (OAuth) trước")
        return False

    async def _shop_get(self, client: httpx.AsyncClient, path: str, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        ts = int(time.time())
        params: dict[str, Any] = {
            "partner_id": self._pid_val(),
            "timestamp": ts,
            "access_token": self.access_token,
            "shop_id": self._sid_val(),
            "sign": self.sign_shop(path, ts),
        }
        if extra:
            params.update(extra)
        res = await client.get(f"{self.base_url}{path}", params=params)
        res.raise_for_status()
        data = res.json()
        if data.get("error"):
            raise RuntimeError(f"Shopee API {path}: {data.get('error')} - {data.get('message', '')}")
        return data

    @staticmethod
    def _extract_stock_qty(obj: dict[str, Any]) -> int | None:
        s_v2 = obj.get("stock_info_v2")
        if isinstance(s_v2, dict):
            summary = s_v2.get("summary_info") or {}
            if "total_available_stock" in summary:
                return max(0, int(summary["total_available_stock"] or 0))
            seller_stocks = s_v2.get("seller_stock") or []
            if isinstance(seller_stocks, list) and seller_stocks:
                return sum(max(0, int(x.get("stock", 0) or 0)) for x in seller_stocks if isinstance(x, dict))
        s_v1 = obj.get("stock_info")
        if isinstance(s_v1, list) and s_v1:
            return sum(max(0, int(x.get("current_stock", 0) or 0)) for x in s_v1 if isinstance(x, dict))
        if "stock" in obj and isinstance(obj["stock"], (int, float)):
            return max(0, int(obj["stock"]))
        return None

    @staticmethod
    def _extract_prices(obj: dict[str, Any]) -> tuple[int, int]:
        p_list = obj.get("price_info") or []
        if isinstance(p_list, list) and p_list and isinstance(p_list[0], dict):
            p0 = p_list[0]
            orig = int(round(float(p0.get("original_price", 0) or 0)))
            curr = int(round(float(p0.get("current_price", orig) or orig)))
            return orig, curr
        orig = int(round(float(obj.get("original_price", 0) or 0)))
        curr = int(round(float(obj.get("current_price", orig) or orig)))
        return orig, curr

    async def fetch_live_shop_snapshot(self, session_id: str = "", max_items: int = 100) -> dict[str, Any]:
        """Pull live bag (or active shop catalog) + variants + ongoing promos + live vouchers."""
        token_refreshed = await self._ensure_valid_token()
        item_ids: list[int] = []
        pinned_ids: set[int] = set()
        in_live_bag = False

        async with httpx.AsyncClient(timeout=14.0) as client:
            if session_id.strip():
                try:
                    live_data = await self._shop_get(
                        client,
                        self.LIVE_ITEM_LIST_PATH,
                        {"session_id": int(session_id) if session_id.strip().isdigit() else session_id.strip(), "offset": 0, "page_size": min(100, max_items)},
                    )
                    live_list = (live_data.get("response") or {}).get("item_list") or []
                    for row in live_list:
                        iid = int(row.get("item_id", 0) or 0)
                        if iid:
                            item_ids.append(iid)
                            if row.get("is_show") or row.get("is_pinned"):
                                pinned_ids.add(iid)
                    if item_ids:
                        in_live_bag = True
                except Exception:
                    pass

            if not item_ids:
                list_data = await self._shop_get(
                    client,
                    self.ITEM_LIST_PATH,
                    {"offset": 0, "page_size": min(100, max_items), "item_status": "NORMAL"},
                )
                for row in (list_data.get("response") or {}).get("item") or []:
                    iid = int(row.get("item_id", 0) or 0)
                    if iid:
                        item_ids.append(iid)

            item_ids = list(dict.fromkeys(item_ids))[:max_items]
            if not item_ids:
                return {
                    "items": [],
                    "vouchers": [],
                    "token_refreshed": token_refreshed,
                    "tokens": {"access_token": self.access_token, "refresh_token": self.refresh_token, "expires_at": self.expires_at},
                }

            # Base info in batches of 50
            base_items: list[dict[str, Any]] = []
            for i in range(0, len(item_ids), 50):
                batch = item_ids[i : i + 50]
                b_data = await self._shop_get(
                    client,
                    self.ITEM_BASE_INFO_PATH,
                    {"item_id_list": ",".join(str(x) for x in batch)},
                )
                base_items.extend((b_data.get("response") or {}).get("item_list") or [])

            # Promotions in batches of 50 (best effort)
            promo_by_id: dict[int, dict[str, Any]] = {}
            for i in range(0, len(item_ids), 50):
                batch = item_ids[i : i + 50]
                try:
                    p_data = await self._shop_get(
                        client,
                        self.ITEM_PROMO_PATH,
                        {"item_id_list": ",".join(str(x) for x in batch)},
                    )
                    for row in (p_data.get("response") or {}).get("success_list") or []:
                        iid = int(row.get("item_id", 0) or 0)
                        promos = row.get("promotion") or []
                        ongoing = [pr for pr in promos if str(pr.get("promotion_staging", "")).lower() in ("ongoing", "active", "")]
                        chosen = ongoing[0] if ongoing else (promos[0] if promos else None)
                        if iid and isinstance(chosen, dict):
                            promo_by_id[iid] = chosen
                except Exception:
                    pass

            # Variants (models) for items with has_model=True
            sem = asyncio.Semaphore(5)
            models_by_id: dict[int, list[dict[str, Any]]] = {}

            async def _fetch_models(iid: int) -> None:
                async with sem:
                    try:
                        m_data = await self._shop_get(client, self.MODEL_LIST_PATH, {"item_id": iid})
                        resp = m_data.get("response") or {}
                        tiers = resp.get("tier_variation") or []
                        out_models: list[dict[str, Any]] = []
                        for m in resp.get("model") or []:
                            m_name = str(m.get("model_name", "") or "").strip()
                            if not m_name and tiers and isinstance(m.get("tier_index"), list):
                                parts = []
                                for t_idx, opt_i in enumerate(m["tier_index"]):
                                    if t_idx < len(tiers):
                                        opts = tiers[t_idx].get("option_list") or []
                                        if 0 <= int(opt_i) < len(opts):
                                            parts.append(str(opts[int(opt_i)].get("option", "")).strip())
                                m_name = " - ".join(p for p in parts if p)
                            m_orig, m_curr = self._extract_prices(m)
                            m_stock = self._extract_stock_qty(m)
                            out_models.append({
                                "name": m_name or str(m.get("model_sku") or m.get("model_id") or "Mặc định"),
                                "price": m_orig or m_curr,
                                "promo_price": m_curr or m_orig,
                                "stock_qty": m_stock,
                            })
                        models_by_id[iid] = out_models
                    except Exception:
                        pass

            model_tasks = [_fetch_models(int(it["item_id"])) for it in base_items if it.get("has_model") and it.get("item_id")]
            if model_tasks:
                await asyncio.gather(*model_tasks)

            # Ongoing vouchers (best effort)
            vouchers: list[dict[str, Any]] = []
            try:
                v_data = await self._shop_get(client, self.VOUCHER_LIST_PATH, {"status": "ongoing", "page_no": 1, "page_size": 20})
                for v in (v_data.get("response") or {}).get("voucher_list") or []:
                    vouchers.append({
                        "voucher_id": str(v.get("voucher_id", "")),
                        "code": str(v.get("voucher_code", "")),
                        "name": str(v.get("voucher_name", "")),
                        "discount_amount": int(round(float(v.get("discount_amount", 0) or 0))),
                        "percentage": int(round(float(v.get("percentage", 0) or 0))),
                        "min_spend": int(round(float(v.get("min_basket_price", 0) or 0))),
                        "display_channels": v.get("display_channel_list") or [],
                        "end_time": int(v.get("end_time", 0) or 0),
                    })
            except Exception:
                pass

        normalized_items: list[dict[str, Any]] = []
        for it in base_items:
            iid = int(it.get("item_id", 0) or 0)
            name = str(it.get("item_name", "") or "").strip()
            if not name:
                continue
            orig, curr = self._extract_prices(it)
            models = models_by_id.get(iid) or []
            if (orig == 0 or curr == 0) and models:
                valid_curr = [m["promo_price"] for m in models if m["promo_price"] > 0]
                valid_orig = [m["price"] for m in models if m["price"] > 0]
                if valid_curr:
                    curr = min(valid_curr)
                if valid_orig:
                    orig = max(valid_orig)

            stock_qty = self._extract_stock_qty(it)
            if stock_qty is None and models:
                m_stocks = [m["stock_qty"] for m in models if m["stock_qty"] is not None]
                if m_stocks:
                    stock_qty = sum(m_stocks)

            promo = promo_by_id.get(iid) or {}
            promo_label = ""
            promo_end_ts = int(promo.get("end_time", 0) or 0)
            if promo:
                ptype = str(promo.get("promotion_type", "") or "").lower()
                promo_label = "Flash Sale" if "flash" in ptype else "Đang sale"
                p_list = promo.get("promotion_price_info") or []
                if isinstance(p_list, list) and p_list and isinstance(p_list[0], dict):
                    p_val = int(round(float(p_list[0].get("promotion_price", 0) or 0)))
                    if 0 < p_val < (curr or 10**9):
                        curr = p_val

            sale_pct = f"{round((1 - curr / orig) * 100)}%" if (orig > curr > 0) else ""
            imgs = (it.get("image") or {}).get("image_url_list") or []
            normalized_items.append({
                "shopee_item_id": str(iid),
                "name": name,
                "price": orig or curr,
                "promo_price": curr or orig,
                "sale_pct": sale_pct,
                "promo_label": promo_label,
                "promo_end_ts": promo_end_ts,
                "stock_qty": stock_qty,
                "stock": "hết hàng" if stock_qty == 0 else "còn hàng",
                "models": models,
                "cover_url": str(imgs[0]) if imgs else "",
                "is_pinned": iid in pinned_ids,
                "in_live_bag": in_live_bag,
            })

        return {
            "items": normalized_items,
            "vouchers": vouchers,
            "token_refreshed": token_refreshed,
            "tokens": {"access_token": self.access_token, "refresh_token": self.refresh_token, "expires_at": self.expires_at},
        }
