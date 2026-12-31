const DEFAULT_CFG = {
  enabled: true,
  syncBagEnabled: true,
  brainUrl: "http://127.0.0.1:8090",
  forwardedCount: 0,
  lastError: "",
  lastComment: "",
  lastBagCount: 0,
  lastBagSyncAt: "",
  lastBagError: "",
};

async function getCfg() {
  const data = await chrome.storage.local.get(DEFAULT_CFG);
  return { ...DEFAULT_CFG, ...data };
}

chrome.runtime.onInstalled.addListener(async () => {
  const cur = await getCfg();
  await chrome.storage.local.set(cur);
});

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (!msg || !msg.type) return false;

  if (msg.type === "PING_BRAIN") {
    getCfg().then(async (cfg) => {
      const base = (msg.brainUrl || cfg.brainUrl || DEFAULT_CFG.brainUrl).replace(/\/+$/, "");
      try {
        const res = await fetch(`${base}/api/ping`, { method: "GET" });
        sendResponse({ ok: res.ok, status: res.status });
      } catch (err) {
        sendResponse({ ok: false, error: String(err) });
      }
    });
    return true;
  }

  if (msg.type === "FORWARD_COMMENT") {
    getCfg().then(async (cfg) => {
      if (!cfg.enabled) {
        sendResponse({ ok: false, skipped: "disabled" });
        return;
      }
      const base = (cfg.brainUrl || DEFAULT_CFG.brainUrl).replace(/\/+$/, "");
      try {
        const res = await fetch(`${base}/api/comment`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            user: String(msg.user || "Khách Shopee").slice(0, 60),
            text: String(msg.text || "").slice(0, 300),
          }),
        });
        const ok = res.ok;
        await chrome.storage.local.set({
          forwardedCount: ok ? Number(cfg.forwardedCount || 0) + 1 : cfg.forwardedCount,
          lastError: ok ? "" : `HTTP ${res.status}`,
          lastComment: ok ? `${msg.user}: ${msg.text}`.slice(0, 80) : cfg.lastComment,
        });
        sendResponse({ ok, status: res.status });
      } catch (err) {
        await chrome.storage.local.set({ lastError: String(err).slice(0, 120) });
        sendResponse({ ok: false, error: String(err) });
      }
    });
    return true;
  }

  if (msg.type === "SYNC_BAG") {
    getCfg().then(async (cfg) => {
      if (!msg.manual && !cfg.syncBagEnabled) {
        sendResponse({ ok: false, skipped: "bag_sync_disabled" });
        return;
      }
      const items = Array.isArray(msg.items) ? msg.items : [];
      if (!items.length) {
        sendResponse({ ok: false, error: "empty_bag" });
        return;
      }
      const base = (cfg.brainUrl || DEFAULT_CFG.brainUrl).replace(/\/+$/, "");
      try {
        const res = await fetch(`${base}/api/shopee/sync-bag`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            items,
            source: "shopee_chrome",
            auto_pin: true,
          }),
        });
        const data = res.ok ? await res.json() : {};
        const nowStr = new Date().toLocaleTimeString("vi-VN", { hour12: false });
        await chrome.storage.local.set({
          lastBagCount: res.ok ? items.length : cfg.lastBagCount,
          lastBagSyncAt: res.ok ? nowStr : cfg.lastBagSyncAt,
          lastBagError: res.ok ? "" : `HTTP ${res.status}`,
        });
        sendResponse({ ok: res.ok, count: items.length, data });
      } catch (err) {
        await chrome.storage.local.set({ lastBagError: String(err).slice(0, 120) });
        sendResponse({ ok: false, error: String(err) });
      }
    });
    return true;
  }

  return false;
});
