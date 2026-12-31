const KNOWN_ORIGINS = [
  "gemini.google.com",
  "chatgpt.com",
  "chat.openai.com",
  "claude.ai",
  "chat.deepseek.com",
  "grok.com",
  "perplexity.ai"
];

async function refreshPopup() {
  const data = await chrome.storage.local.get([
    "enabled",
    "brainUrl",
    "pinnedTabId",
    "pinnedLabel",
    "pinnedHost",
    "customSelectors",
    "bridgeStatus"
  ]);
  document.getElementById("enabled-chk").checked = data.enabled !== false;
  document.getElementById("brain-url").value = data.brainUrl || "http://127.0.0.1:8090";
  const cs = data.customSelectors || {};
  document.getElementById("sel-input").value = cs.inputSelector || "";
  document.getElementById("sel-send").value = cs.sendSelector || "";
  document.getElementById("sel-resp").value = cs.responseSelector || "";
  document.getElementById("pinned-label").textContent = data.pinnedTabId
    ? `${data.pinnedLabel || data.pinnedHost || "Tab"} (#${data.pinnedTabId})`
    : "Tự tìm tab mở";

  const st = data.bridgeStatus || {};
  const pill = document.getElementById("status-pill");
  const note = document.getElementById("status-note");
  if (st.state === "ready" || st.state === "working") {
    pill.className = "pill ok";
    pill.textContent = st.state === "working" ? "Đang viết..." : "Đã nối";
  } else if (st.state === "error" || st.state === "offline") {
    pill.className = "pill err";
    pill.textContent = st.state === "offline" ? "Mất Brain" : "Cần kiểm tra";
  } else {
    pill.className = "pill";
    pill.textContent = st.state === "paused" ? "Đang tắt" : "Chờ tab";
  }
  note.textContent = st.note || "Đang kiểm tra kết nối Brain...";
}

async function saveSettings() {
  const payload = {
    enabled: document.getElementById("enabled-chk").checked,
    brainUrl: document.getElementById("brain-url").value.trim() || "http://127.0.0.1:8090",
    customSelectors: {
      inputSelector: document.getElementById("sel-input").value.trim(),
      sendSelector: document.getElementById("sel-send").value.trim(),
      responseSelector: document.getElementById("sel-resp").value.trim()
    }
  };
  await chrome.storage.local.set(payload);
  await chrome.runtime.sendMessage({ type: "POLL_NOW" });
  await refreshPopup();
}

async function pinCurrentTab() {
  const hint = document.getElementById("tab-hint");
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (!tab || !tab.id || !/^https?:\/\//i.test(tab.url || "")) {
    hint.textContent = "Tab hiện tại không phải trang web AI hợp lệ (cần http/https).";
    return;
  }
  const u = new URL(tab.url);
  const isKnown = KNOWN_ORIGINS.some((h) => u.hostname.toLowerCase().includes(h));
  if (!isKnown) {
    const granted = await chrome.permissions.request({ origins: [`${u.origin}/*`] });
    if (!granted) {
      hint.textContent = "Bạn chưa cấp quyền cho trang web AI tùy chỉnh này.";
      return;
    }
  }
  hint.textContent = "Đang gắn cầu nối vào tab...";
  const res = await chrome.runtime.sendMessage({ type: "PIN_TAB", tabId: tab.id });
  if (res && res.ok) {
    const hasInp = res.ping && res.ping.hasInput;
    hint.textContent = hasInp
      ? `Đã ghim ${res.ping.label} (đã thấy ô nhập chat sẵn sàng!).`
      : `Đã ghim ${res.host}, nhưng chưa thấy ô chat — hãy đăng nhập / mở khung chat hoặc điền Selector bên dưới.`;
  } else {
    hint.textContent = "Lỗi ghim tab: " + ((res && res.error) || "không xác định");
  }
  await refreshPopup();
}

document.getElementById("enabled-chk").addEventListener("change", saveSettings);
document.getElementById("save-btn").addEventListener("click", saveSettings);
document.getElementById("pin-btn").addEventListener("click", pinCurrentTab);
document.getElementById("clear-pin-btn").addEventListener("click", async () => {
  await chrome.storage.local.set({ pinnedTabId: null, pinnedHost: "", pinnedLabel: "" });
  await chrome.runtime.sendMessage({ type: "POLL_NOW" });
  await refreshPopup();
});

refreshPopup();
chrome.runtime.sendMessage({ type: "POLL_NOW" }).then(refreshPopup).catch(() => {});
