// Modular DOM adapter registry for Web AI platforms (Gemini, ChatGPT, Claude, DeepSeek, Grok, Perplexity, Custom).
// Safety: Never attempts to solve/bypass CAPTCHA, Turnstile, or login walls — reports them cleanly to the user.

(function () {
  if (window.__AB_WEB_ADAPTERS__) return;

  const ADAPTERS = [
    {
      id: "gemini-web",
      label: "Gemini Web",
      match: (host) => host.includes("gemini.google.com"),
      input: [
        'rich-textarea div.ql-editor[contenteditable="true"]',
        'div.ql-editor[contenteditable="true"]',
        'div[role="textbox"][contenteditable="true"]',
        "textarea"
      ],
      send: [
        "button.send-button:not([disabled])",
        'button[aria-label*="Send" i]:not([disabled])',
        'button[aria-label*="Gửi" i]:not([disabled])',
        'button[data-test-id="send-button"]:not([disabled])'
      ],
      stop: [
        'button[aria-label*="Stop" i]',
        'button[aria-label*="Dừng" i]',
        "mat-icon[fonticon='stop']"
      ],
      responses: [
        "model-response .model-response-text",
        "model-response message-content",
        "message-content",
        ".response-content"
      ]
    },
    {
      id: "chatgpt-web",
      label: "ChatGPT Web",
      match: (host) => host.includes("chatgpt.com") || host.includes("chat.openai.com"),
      input: [
        '#prompt-textarea[contenteditable="true"]',
        "textarea#prompt-textarea",
        'div[role="textbox"][contenteditable="true"]'
      ],
      send: [
        'button[data-testid="send-button"]:not([disabled])',
        'button[aria-label*="Send" i]:not([disabled])',
        'button[aria-label*="Gửi" i]:not([disabled])'
      ],
      stop: [
        'button[data-testid="stop-button"]',
        'button[aria-label*="Stop" i]'
      ],
      responses: [
        '[data-message-author-role="assistant"] .markdown',
        '[data-message-author-role="assistant"]',
        "article .markdown"
      ]
    },
    {
      id: "claude-web",
      label: "Claude Web",
      match: (host) => host.includes("claude.ai"),
      input: [
        'div.ProseMirror[contenteditable="true"]',
        'div[contenteditable="true"][aria-label*="Claude" i]',
        'div[role="textbox"][contenteditable="true"]'
      ],
      send: [
        'button[aria-label*="Send Message" i]:not([disabled])',
        'button[aria-label*="Send" i]:not([disabled])',
        'button[aria-label*="Gửi" i]:not([disabled])'
      ],
      stop: [
        '[data-is-streaming="true"]',
        'button[aria-label*="Stop" i]'
      ],
      responses: [
        '[data-test-render-count] .font-claude-response',
        '[data-test-render-count] .font-claude-message',
        ".font-claude-response",
        ".font-claude-message",
        '[data-is-streaming]'
      ]
    },
    {
      id: "deepseek-web",
      label: "DeepSeek Web",
      match: (host) => host.includes("chat.deepseek.com"),
      input: [
        "textarea#chat-input",
        "textarea",
        'div[contenteditable="true"]'
      ],
      send: [
        'div[role="button"].ds-icon-button[aria-disabled="false"]',
        'button[aria-label*="Send" i]:not([disabled])',
        'button[type="submit"]:not([disabled])'
      ],
      stop: [
        'button[aria-label*="Stop" i]',
        'div[role="button"][aria-label*="Stop" i]'
      ],
      responses: [
        ".ds-markdown",
        ".ds-message .markdown-body",
        ".markdown-body"
      ]
    },
    {
      id: "grok-web",
      label: "Grok Web",
      match: (host) => host.includes("grok.com"),
      input: [
        'textarea[aria-label*="Ask" i]',
        'div.ProseMirror[contenteditable="true"]',
        "textarea",
        'div[contenteditable="true"]'
      ],
      send: [
        'button[type="submit"]:not([disabled])',
        'button[aria-label*="Send" i]:not([disabled])'
      ],
      stop: ['button[aria-label*="Stop" i]'],
      responses: [".response-content-markdown", ".message-bubble", ".markdown"]
    },
    {
      id: "perplexity-web",
      label: "Perplexity Web",
      match: (host) => host.includes("perplexity.ai"),
      input: [
        'div[contenteditable="true"][id="ask-input"]',
        "textarea",
        'div[role="textbox"][contenteditable="true"]'
      ],
      send: [
        'button[aria-label*="Submit" i]:not([disabled])',
        'button[aria-label*="Send" i]:not([disabled])',
        'button[type="submit"]:not([disabled])'
      ],
      stop: ['button[aria-label*="Stop" i]'],
      responses: [".prose", ".markdown", "article"]
    }
  ];

  const GENERIC_FALLBACK = {
    id: "custom-web",
    label: "Web AI tùy chỉnh",
    match: () => true,
    input: [
      'div.ProseMirror[contenteditable="true"]',
      'div[role="textbox"][contenteditable="true"]',
      'textarea:not([readonly]):not([disabled])',
      'div[contenteditable="true"]'
    ],
    send: [
      'button[data-testid*="send" i]:not([disabled])',
      'button[aria-label*="send" i]:not([disabled])',
      'button[aria-label*="gửi" i]:not([disabled])',
      'button[type="submit"]:not([disabled])'
    ],
    stop: [
      '[data-is-streaming="true"]',
      'button[data-testid*="stop" i]',
      'button[aria-label*="stop" i]',
      'button[aria-label*="dừng" i]'
    ],
    responses: [
      '[data-message-author-role="assistant"]',
      "model-response",
      ".ds-markdown",
      ".font-claude-response",
      ".markdown",
      ".prose",
      "article"
    ]
  };

  function detectAdapter(hostname, customCfg) {
    const host = String(hostname || location.hostname || "").toLowerCase();
    const base = ADAPTERS.find((a) => a.match(host)) || GENERIC_FALLBACK;
    const cfg = customCfg && typeof customCfg === "object" ? customCfg : {};
    return {
      id: base.id === "custom-web" && host ? `web-${host.replace(/^www\./, "").slice(0, 28)}` : base.id,
      label: base.id === "custom-web" && host ? `${host.replace(/^www\./, "")}` : base.label,
      input: [cfg.inputSelector, ...base.input].filter(Boolean),
      send: [cfg.sendSelector, ...base.send].filter(Boolean),
      stop: base.stop,
      responses: [cfg.responseSelector, ...base.responses].filter(Boolean)
    };
  }

  function detectBlockedChallenge() {
    const title = String(document.title || "").toLowerCase();
    if (title.includes("just a moment") || title.includes("attention required")) {
      return "Tab web AI đang hiện kiểm tra trình duyệt — hãy xử lý thủ công trên tab Chrome.";
    }
    if (document.querySelector('iframe[src*="challenges.cloudflare.com"], iframe[src*="recaptcha"], iframe[src*="hcaptcha"]')) {
      return "Tab web AI đang yêu cầu xác minh người dùng (CAPTCHA) — hãy tích thủ công trên tab Chrome.";
    }
    return "";
  }

  window.__AB_WEB_ADAPTERS__ = { detectAdapter, detectBlockedChallenge };
})();
