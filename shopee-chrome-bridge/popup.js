const enabledEl = document.getElementById("enabled");
const syncBagEl = document.getElementById("syncBagEnabled");
const brainUrlEl = document.getElementById("brainUrl");
const statusBox = document.getElementById("statusBox");
const savePingBtn = document.getElementById("savePing");
const syncBagBtn = document.getElementById("syncBagNow");

const INIT_STATE = {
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

function renderStats(cfg, extraMsg = "") {
  const errLine = cfg.lastError ? `<div class="err">Lỗi cmt: ${cfg.lastError}</div>` : "";
  const bagErr = cfg.lastBagError ? `<div class="err">Lỗi giỏ: ${cfg.lastBagError}</div>` : "";
  const lastLine = cfg.lastComment ? `<div>Cmt mới: ${cfg.lastComment}</div>` : "";
  const bagLine = cfg.lastBagSyncAt
    ? `<div>Giỏ Live: <b class="ok">${cfg.lastBagCount || 0} SP</b> (${cfg.lastBagSyncAt})</div>`
    : `<div>Giỏ Live: chưa đồng bộ</div>`;
  statusBox.innerHTML = `
    <div>Bình luận đã đẩy: <b class="ok">${cfg.forwardedCount || 0}</b></div>
    ${bagLine}
    ${extraMsg ? `<div>${extraMsg}</div>` : ""}
    ${lastLine}${errLine}${bagErr}
  `;
}

chrome.storage.local.get(INIT_STATE, (cfg) => {
  enabledEl.checked = cfg.enabled !== false;
  syncBagEl.checked = cfg.syncBagEnabled !== false;
  brainUrlEl.value = cfg.brainUrl || "http://127.0.0.1:8090";
  renderStats(cfg);
});

enabledEl.addEventListener("change", () => {
  chrome.storage.local.set({ enabled: enabledEl.checked });
});

syncBagEl.addEventListener("change", () => {
  chrome.storage.local.set({ syncBagEnabled: syncBagEl.checked });
});

savePingBtn.addEventListener("click", async () => {
  const brainUrl = brainUrlEl.value.trim().replace(/\/+$/, "") || "http://127.0.0.1:8090";
  await chrome.storage.local.set({ enabled: enabledEl.checked, syncBagEnabled: syncBagEl.checked, brainUrl });
  chrome.runtime.sendMessage({ type: "PING_BRAIN", brainUrl }, async (res) => {
    const cfg = await chrome.storage.local.get(INIT_STATE);
    const msg = res && res.ok ? `<span class="ok">Kết nối Brain OK!</span>` : `<span class="err">Không gọi được Brain (:8090)</span>`;
    renderStats(cfg, msg);
  });
});

syncBagBtn.addEventListener("click", async () => {
  const tabs = await chrome.tabs.query({ active: true, currentWindow: true });
  const tab = tabs && tabs[0];
  if (!tab || !tab.id) {
    const cfg = await chrome.storage.local.get(INIT_STATE);
    renderStats(cfg, `<span class="err">Mở tab Shopee Live / Seller Center trước!</span>`);
    return;
  }
  chrome.tabs.sendMessage(tab.id, { type: "TRIGGER_BAG_SYNC" }, async (res) => {
    const cfg = await chrome.storage.local.get(INIT_STATE);
    if (chrome.runtime.lastError) {
      renderStats(cfg, `<span class="err">Tab này không phải Shopee Live / Seller Center.</span>`);
      return;
    }
    const msg = res && res.ok
      ? `<span class="ok">Đã quét &amp; gửi ${res.count} sản phẩm trong Giỏ Live!</span>`
      : `<span class="err">Không thấy danh sách sản phẩm nào trên màn hình hiện tại.</span>`;
    setTimeout(async () => {
      const fresh = await chrome.storage.local.get(INIT_STATE);
      renderStats(fresh, msg);
    }, 500);
  });
});
