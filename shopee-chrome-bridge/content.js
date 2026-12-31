(() => {
  const MAX_SEEN = 500;
  const seen = new Set();
  const seenOrder = [];
  let enabled = true;
  let syncBagEnabled = true;

  const SELECTORS = [
    '[data-testid*="comment"]',
    '[class*="comment-item"]',
    '[class*="chat-item"]',
    '[class*="ChatItem"]',
    '[class*="message-item"]',
  ];

  const BAG_ITEM_SELECTORS = [
    '[data-testid*="product"]',
    '[class*="product-item"]',
    '[class*="item-card"]',
    '[class*="goods-item"]',
    '[class*="bag-item"]',
    '[class*="live-product"]',
    '[class*="product-row"]',
  ];

  chrome.storage.local.get({ enabled: true, syncBagEnabled: true }, (res) => {
    enabled = res.enabled !== false;
    syncBagEnabled = res.syncBagEnabled !== false;
  });
  chrome.storage.onChanged.addListener((changes, area) => {
    if (area === "local") {
      if (changes.enabled) enabled = changes.enabled.newValue !== false;
      if (changes.syncBagEnabled) syncBagEnabled = changes.syncBagEnabled.newValue !== false;
    }
  });

  function remember(key) {
    if (seen.has(key)) return false;
    seen.add(key);
    seenOrder.push(key);
    if (seenOrder.length > MAX_SEEN) {
      const oldest = seenOrder.shift();
      seen.delete(oldest);
    }
    return true;
  }

  function extractComment(el) {
    if (!(el instanceof Element)) return null;
    const raw = (el.innerText || "").replace(/\s+/g, " ").trim();
    if (!raw || raw.length < 3 || raw.length > 320) return null;

    const low = raw.toLowerCase();
    if (low.includes("đã tham gia") || low.includes("đã vào xem") || low.includes("đã thích phiên live")) {
      return null;
    }

    const userEl = el.querySelector('[class*="name"], [class*="user"], [class*="nick"]');
    const msgEl = el.querySelector('[class*="content"], [class*="text"], [class*="msg"], [class*="body"]');
    let user = "";
    let text = "";

    if (userEl && msgEl && userEl !== msgEl) {
      user = (userEl.textContent || "").replace(/[:：]\s*$/, "").trim();
      text = (msgEl.textContent || "").trim();
    } else if (raw.includes(":")) {
      const idx = raw.indexOf(":");
      user = raw.slice(0, idx).trim();
      text = raw.slice(idx + 1).trim();
    }

    if (!text || text.length < 2) return null;
    if (!user || user.length > 48) user = "Khách Shopee";
    return { user, text };
  }

  function scanNode(root) {
    if (!enabled || !root) return;
    const query = SELECTORS.join(",");
    const nodes = root instanceof Element && root.matches?.(query)
      ? [root]
      : (root.querySelectorAll ? Array.from(root.querySelectorAll(query)) : []);

    for (const el of nodes) {
      const parsed = extractComment(el);
      if (!parsed) continue;
      const key = `${parsed.user}::${parsed.text}`.toLowerCase();
      if (!remember(key)) continue;
      chrome.runtime.sendMessage({
        type: "FORWARD_COMMENT",
        user: parsed.user,
        text: parsed.text,
      });
    }
  }

  // ── Live Bag / Product & Sale Scanner ──────────────────────────────────

  function parseVndNumber(raw) {
    if (!raw) return 0;
    const cleaned = String(raw).replace(/[^\d]/g, "");
    const n = parseInt(cleaned, 10);
    return Number.isFinite(n) && n >= 1000 ? n : 0;
  }

  function extractBagItem(el) {
    if (!(el instanceof Element)) return null;
    const fullTxt = (el.innerText || "").replace(/\s+/g, " ").trim();
    if (!fullTxt || fullTxt.length < 6 || fullTxt.length > 500) return null;
    if (!/(?:₫|\bđ\b|\d{2,3}[.,]\d{3})/i.test(fullTxt)) return null;

    const titleEl = el.querySelector('[class*="title"], [class*="name"], h3, h4, a[title]');
    let name = titleEl ? (titleEl.getAttribute("title") || titleEl.textContent || "") : "";
    name = name.replace(/\s+/g, " ").trim();
    if (!name || name.length < 4) {
      name = fullTxt.split(/₫|\d{2,3}[.,]\d{3}/)[0].replace(/\s+/g, " ").trim();
    }
    if (!name || name.length < 4 || name.length > 220) return null;

    const priceMatches = Array.from(fullTxt.matchAll(/(?:₫\s*)?(\d{1,3}(?:[.,]\d{3})+)(?:\s*[₫đ])?/gi))
      .map((m) => parseVndNumber(m[1]))
      .filter((n) => n >= 1000 && n <= 50000000);
    if (!priceMatches.length) return null;

    const promoPrice = Math.min(...priceMatches);
    const origPrice = Math.max(...priceMatches);
    const pctMatch = fullTxt.match(/-\s*(\d{1,2})\s*%/);
    const salePct = pctMatch ? `${pctMatch[1]}%` : (origPrice > promoPrice ? `${Math.round((1 - promoPrice / origPrice) * 100)}%` : "");

    const low = fullTxt.toLowerCase();
    const isOos = low.includes("hết hàng") || low.includes("sold out") || /\bkho[:\s]*0\b/.test(low);
    const stockMatch = low.match(/(?:kho|tồn kho|còn)\s*[:\s]*(\d+)/);
    const stockQty = isOos ? 0 : (stockMatch ? parseInt(stockMatch[1], 10) : null);
    const isPinned = low.includes("đang ghim") || low.includes("đang trình chiếu") || low.includes("đang hiển thị") || low.includes("showing") || low.includes("pinned");
    const isFlash = low.includes("flash sale") || low.includes("giá sốc");

    const imgEl = el.querySelector("img");
    const coverUrl = imgEl ? (imgEl.getAttribute("src") || "") : "";
    const linkEl = el.querySelector('a[href*="-i."], a[href*="/product/"]');
    let shopeeItemId = "";
    if (linkEl) {
      const mId = (linkEl.getAttribute("href") || "").match(/(?:-i\.\d+\.|\/product\/\d+\/)(\d+)/);
      if (mId) shopeeItemId = mId[1];
    }

    return {
      name,
      shopee_item_id: shopeeItemId,
      price: origPrice,
      promo_price: promoPrice,
      sale_pct: salePct,
      promo_label: isFlash ? "Flash Sale" : (origPrice > promoPrice ? "Đang sale" : ""),
      stock_qty: stockQty,
      stock: isOos ? "hết hàng" : "còn hàng",
      is_pinned: isPinned,
      cover_url: coverUrl.startsWith("http") ? coverUrl : "",
    };
  }

  function scanLiveBag(manual = false) {
    if (!manual && !syncBagEnabled) return [];
    const nodes = document.querySelectorAll(BAG_ITEM_SELECTORS.join(","));
    const items = [];
    const seenNames = new Set();
    for (const el of nodes) {
      const item = extractBagItem(el);
      if (!item) continue;
      const key = item.name.toLowerCase();
      if (seenNames.has(key)) continue;
      seenNames.add(key);
      items.push(item);
      if (items.length >= 100) break;
    }
    if (items.length > 0) {
      chrome.runtime.sendMessage({ type: "SYNC_BAG", items, manual });
    }
    return items;
  }

  chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    if (msg && msg.type === "TRIGGER_BAG_SYNC") {
      const items = scanLiveBag(true);
      sendResponse({ ok: items.length > 0, count: items.length });
      return true;
    }
    return false;
  });

  const observer = new MutationObserver((mutations) => {
    if (!enabled) return;
    for (const m of mutations) {
      for (const node of m.addedNodes) {
        if (node.nodeType === 1) scanNode(node);
      }
    }
  });

  if (document.body) {
    observer.observe(document.body, { childList: true, subtree: true });
    setTimeout(() => {
      const query = SELECTORS.join(",");
      for (const el of document.querySelectorAll(query)) {
        const parsed = extractComment(el);
        if (parsed) remember(`${parsed.user}::${parsed.text}`.toLowerCase());
      }
    }, 1500);
    setTimeout(() => scanLiveBag(false), 4000);
    setInterval(() => scanLiveBag(false), 120000);
  }
})();
