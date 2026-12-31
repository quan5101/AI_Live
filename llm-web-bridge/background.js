// MV3 Service Worker: polls Brain (:8090) for director web-jobs and dispatches them to the pinned Web AI tab.

const DEFAULT_CFG = {
  enabled: true,
  brainUrl: "http://127.0.0.1:8090",
  pinnedTabId: null,
  pinnedHost: "",
  pinnedLabel: "",
  customSelectors: {
    inputSelector: "",
    sendSelector: "",
    responseSelector: ""
  }
};

const KNOWN_HOSTS = [
  "gemini.google.com",
  "chatgpt.com",
  "chat.openai.com",
  "claude.ai",
  "chat.deepseek.com",
  "grok.com",
  "perplexity.ai"
];

let pollTimer = null;
let jobInFlight = false;

async function getCfg() {
  const data = await chrome.storage.local.get(Object.keys(DEFAULT_CFG));
  return {
    ...DEFAULT_CFG,
    ...data,
    customSelectors: { ...DEFAULT_CFG.customSelectors, ...(data.customSelectors || {}) }
  };
}

async function setStatus(patch) {
  const cur = (await chrome.storage.local.get(["bridgeStatus"])).bridgeStatus || {};
  await chrome.storage.local.set({ bridgeStatus: { ...cur, ...patch, updatedAt: Date.now() } });
}

function guessProviderFromUrl(url) {
  const u = String(url || "").toLowerCase();
  if (u.includes("gemini.google.com")) return "gemini-web";
  if (u.includes("chatgpt.com") || u.includes("chat.openai.com")) return "chatgpt-web";
  if (u.includes("claude.ai")) return "claude-web";
  if (u.includes("chat.deepseek.com")) return "deepseek-web";
  if (u.includes("grok.com")) return "grok-web";
  if (u.includes("perplexity.ai")) return "perplexity-web";
  try {
    return "web-" + new URL(url).hostname.replace(/^www\./, "").slice(0, 26);
  } catch (_) {
    return "custom-web";
  }
}

async function resolveTargetTab(cfg) {
  if (cfg.pinnedTabId) {
    try {
      const t = await chrome.tabs.get(cfg.pinnedTabId);
      if (t && t.id && /^https?:\/\//i.test(t.url || "")) return t;
    } catch (_) {}
  }
  const all = await chrome.tabs.query({});
  for (const t of all) {
    const u = String(t.url || "").toLowerCase();
    if (KNOWN_HOSTS.some((h) => u.includes(h))) return t;
  }
  return null;
}

async function ensureContentInjected(tabId) {
  try {
    const ping = await chrome.tabs.sendMessage(tabId, { type: "PING_ADAPTER" });
    if (ping && ping.ok) return ping;
  } catch (_) {}
  await chrome.scripting.executeScript({ target: { tabId }, files: ["adapters.js", "content.js"] });
  return await chrome.tabs.sendMessage(tabId, { type: "PING_ADAPTER" });
}

async function submitResult(brainUrl, payload) {
  await fetch(`${brainUrl.replace(/\/+$/, "")}/api/director/web-result`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload)
  });
}

async function pollOnce() {
  if (jobInFlight) return;
  const cfg = await getCfg();
  if (!cfg.enabled) {
    await setStatus({ state: "paused", note: "Cầu nối đang tạm tắt" });
    return;
  }

  const tab = await resolveTargetTab(cfg);
  const provName = tab ? guessProviderFromUrl(tab.url) : "no-tab";
  const baseUrl = String(cfg.brainUrl || DEFAULT_CFG.brainUrl).replace(/\/+$/, "");

  let jobData = null;
  try {
    const res = await fetch(`${baseUrl}/api/director/web-job?provider=${encodeURIComponent(provName)}`, {
      method: "GET",
      cache: "no-store"
    });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    jobData = await res.json();
  } catch (err) {
    await setStatus({ state: "offline", brainOk: false, note: `Chưa nối được Brain (${baseUrl})` });
    return;
  }

  if (!jobData || !jobData.has_job) {
    await setStatus({
      state: tab ? "ready" : "need_tab",
      brainOk: true,
      activeProvider: provName,
      note: tab
        ? `Sẵn sàng trên ${provName} (đang chờ lệnh từ Đạo diễn AI)`
        : "Đã nối Brain — hãy mở tab Gemini / ChatGPT / Claude / DeepSeek rồi ghim"
    });
    return;
  }

  jobInFlight = true;
  try {
    if (!tab || !tab.id) {
      const errMsg = "Không tìm thấy tab web AI nào đang mở trên Chrome";
      await submitResult(baseUrl, { job_id: jobData.job_id, provider: "none", error: errMsg });
      await setStatus({ state: "error", brainOk: true, lastError: errMsg, note: errMsg });
      return;
    }

    await setStatus({ state: "working", brainOk: true, activeProvider: provName, note: `Đang nhờ ${provName} viết cụm 5 đoạn...` });
    await ensureContentInjected(tab.id);
    const resp = await chrome.tabs.sendMessage(tab.id, {
      type: "RUN_DIRECTOR_JOB",
      prompt: jobData.prompt,
      customCfg: cfg.customSelectors,
      timeoutSec: jobData.timeout_sec || 45
    });

    if (resp && resp.ok && resp.raw_text) {
      await submitResult(baseUrl, {
        job_id: jobData.job_id,
        provider: resp.provider || provName,
        raw_text: resp.raw_text,
        error: ""
      });
      await setStatus({
        state: "ready",
        brainOk: true,
        activeProvider: resp.provider || provName,
        lastError: "",
        note: `Vừa gửi xong kịch bản từ ${resp.provider || provName}!`
      });
    } else {
      const errMsg = (resp && resp.error) || `Không lấy được câu trả lời từ ${provName}`;
      await submitResult(baseUrl, {
        job_id: jobData.job_id,
        provider: (resp && resp.provider) || provName,
        raw_text: "",
        error: errMsg
      });
      await setStatus({ state: "error", brainOk: true, activeProvider: provName, lastError: errMsg, note: errMsg });
    }
  } catch (err) {
    const errMsg = `Lỗi giao tiếp tab ${provName}: ${err && err.message ? err.message : err}`;
    try {
      await submitResult(baseUrl, { job_id: jobData.job_id, provider: provName, raw_text: "", error: errMsg });
    } catch (_) {}
    await setStatus({ state: "error", brainOk: true, lastError: errMsg, note: errMsg });
  } finally {
    jobInFlight = false;
  }
}

function startPollingLoop() {
  if (pollTimer) clearInterval(pollTimer);
  pollTimer = setInterval(() => {
    pollOnce().catch(() => {});
  }, 2500);
  chrome.alarms.create("ab_web_director_keepalive", { periodInMinutes: 0.5 });
}

chrome.runtime.onInstalled.addListener(() => {
  startPollingLoop();
  pollOnce().catch(() => {});
});
chrome.runtime.onStartup.addListener(() => {
  startPollingLoop();
  pollOnce().catch(() => {});
});
chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === "ab_web_director_keepalive") {
    startPollingLoop();
    pollOnce().catch(() => {});
  }
});

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (!msg || !msg.type) return false;
  if (msg.type === "POLL_NOW") {
    startPollingLoop();
    pollOnce().then(() => sendResponse({ ok: true })).catch((e) => sendResponse({ ok: false, error: String(e) }));
    return true;
  }
  if (msg.type === "PIN_TAB") {
    (async () => {
      const tab = await chrome.tabs.get(msg.tabId);
      const ping = await ensureContentInjected(tab.id);
      const host = new URL(tab.url).hostname;
      await chrome.storage.local.set({
        pinnedTabId: tab.id,
        pinnedHost: host,
        pinnedLabel: (ping && ping.label) || host
      });
      startPollingLoop();
      pollOnce().catch(() => {});
      sendResponse({ ok: true, ping, host });
    })().catch((e) => sendResponse({ ok: false, error: String(e && e.message ? e.message : e) }));
    return true;
  }
  return false;
});

startPollingLoop();
