// Content script executing director script jobs inside an already-logged-in Web AI tab.

(function () {
  if (window.__AB_WEB_DIRECTOR_CONTENT__) return;
  window.__AB_WEB_DIRECTOR_CONTENT__ = true;

  let isRunningJob = false;

  function isVisible(el) {
    if (!el || !el.getBoundingClientRect) return false;
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) return false;
    const st = window.getComputedStyle(el);
    return st && st.display !== "none" && st.visibility !== "hidden" && st.opacity !== "0";
  }

  function findFirstVisible(selectors) {
    for (const sel of selectors || []) {
      try {
        const list = document.querySelectorAll(sel);
        for (const el of list) {
          if (isVisible(el)) return el;
        }
      } catch (_) {}
    }
    return null;
  }

  function readLatestResponse(adapter) {
    let bestNodes = [];
    for (const sel of adapter.responses || []) {
      try {
        const nodes = Array.from(document.querySelectorAll(sel)).filter((n) => (n.innerText || "").trim().length > 0);
        if (nodes.length) {
          bestNodes = nodes;
          break;
        }
      } catch (_) {}
    }
    if (!bestNodes.length) return { count: 0, text: "" };
    const last = bestNodes[bestNodes.length - 1];
    return { count: bestNodes.length, text: (last.innerText || last.textContent || "").trim() };
  }

  function isStreaming(adapter) {
    return !!findFirstVisible(adapter.stop || []);
  }

  function hasCompleteDirectorJson(txt) {
    if (!txt || !txt.includes('"segments"')) return false;
    const start = txt.indexOf("{");
    const end = txt.lastIndexOf("}");
    if (start < 0 || end <= start) return false;
    try {
      const obj = JSON.parse(txt.slice(start, end + 1));
      return obj && Array.isArray(obj.segments) && obj.segments.length >= 2;
    } catch (_) {
      return false;
    }
  }

  function fillInputElement(el, text) {
    el.focus();
    const tag = (el.tagName || "").toUpperCase();
    if (tag === "TEXTAREA" || tag === "INPUT") {
      const proto = tag === "TEXTAREA" ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
      const setter = Object.getOwnPropertyDescriptor(proto, "value")?.set;
      if (setter) setter.call(el, text);
      else el.value = text;
      el.dispatchEvent(new Event("input", { bubbles: true }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
      return;
    }
    // contenteditable (Gemini Quill, ChatGPT ProseMirror, Claude ProseMirror, etc.)
    try {
      const sel = window.getSelection();
      const range = document.createRange();
      range.selectNodeContents(el);
      sel.removeAllRanges();
      sel.addRange(range);
      if (!document.execCommand("insertText", false, text)) {
        el.textContent = text;
      }
    } catch (_) {
      el.textContent = text;
    }
    el.dispatchEvent(new InputEvent("input", { bubbles: true, inputType: "insertText", data: text }));
  }

  function triggerSend(inputEl, adapter) {
    const btn = findFirstVisible(adapter.send || []);
    if (btn) {
      btn.click();
      return true;
    }
    // Keyboard Enter fallback (works across DeepSeek, Gemini, ChatGPT, Claude)
    ["keydown", "keypress", "keyup"].forEach((evName) => {
      inputEl.dispatchEvent(
        new KeyboardEvent(evName, {
          key: "Enter",
          code: "Enter",
          keyCode: 13,
          which: 13,
          bubbles: true,
          cancelable: true
        })
      );
    });
    return true;
  }

  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

  async function runDirectorJob(prompt, customCfg, timeoutSec) {
    const helpers = window.__AB_WEB_ADAPTERS__;
    const adapter = helpers.detectAdapter(location.hostname, customCfg);
    const challengeErr = helpers.detectBlockedChallenge();
    if (challengeErr) return { ok: false, provider: adapter.id, error: challengeErr };

    const inputEl = findFirstVisible(adapter.input);
    if (!inputEl) {
      return {
        ok: false,
        provider: adapter.id,
        error: `Không tìm thấy ô nhập chat trên ${adapter.label} (hãy chắc chắn đã đăng nhập và mở khung chat)`
      };
    }

    const before = readLatestResponse(adapter);
    fillInputElement(inputEl, prompt);
    await sleep(350);
    triggerSend(inputEl, adapter);

    const maxMs = Math.max(15000, Math.min(41000, (Number(timeoutSec) || 42) * 1000 - 3000));
    const started = Date.now();
    let sawNew = false;
    let lastText = "";
    let lastChangeAt = Date.now();

    while (Date.now() - started < maxMs) {
      await sleep(700);
      const blk = helpers.detectBlockedChallenge();
      if (blk) return { ok: false, provider: adapter.id, error: blk };

      const cur = readLatestResponse(adapter);
      const isNewNode = cur.count > before.count;
      const isChangedText = cur.text && cur.text !== before.text;
      if (isNewNode || isChangedText) {
        sawNew = true;
        if (cur.text !== lastText) {
          lastText = cur.text;
          lastChangeAt = Date.now();
        }
      }

      if (sawNew && lastText) {
        const streaming = isStreaming(adapter);
        const stableMs = Date.now() - lastChangeAt;
        if (!streaming && hasCompleteDirectorJson(lastText) && stableMs >= 1600) {
          return { ok: true, provider: adapter.id, raw_text: lastText };
        }
        if (!streaming && stableMs >= 3200 && lastText.length > 40) {
          return { ok: true, provider: adapter.id, raw_text: lastText };
        }
      }
    }

    if (sawNew && hasCompleteDirectorJson(lastText)) {
      return { ok: true, provider: adapter.id, raw_text: lastText };
    }
    return {
      ok: false,
      provider: adapter.id,
      error: `Hết thời gian chờ ${adapter.label} trả lời JSON kịch bản`
    };
  }

  chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    if (!msg || !msg.type) return false;
    if (msg.type === "PING_ADAPTER") {
      const helpers = window.__AB_WEB_ADAPTERS__;
      const adapter = helpers.detectAdapter(location.hostname, msg.customCfg);
      const hasInput = !!findFirstVisible(adapter.input);
      const challenge = helpers.detectBlockedChallenge();
      sendResponse({ ok: true, provider: adapter.id, label: adapter.label, hasInput, challenge });
      return true;
    }
    if (msg.type === "RUN_DIRECTOR_JOB") {
      if (isRunningJob) {
        sendResponse({ ok: false, provider: "busy", error: "Tab web AI đang bận xử lý lượt trước" });
        return true;
      }
      isRunningJob = true;
      runDirectorJob(msg.prompt, msg.customCfg, msg.timeoutSec)
        .then((res) => sendResponse(res))
        .catch((err) => sendResponse({ ok: false, provider: "error", error: String(err && err.message ? err.message : err) }))
        .finally(() => {
          isRunningJob = false;
        });
      return true;
    }
    return false;
  });
})();
