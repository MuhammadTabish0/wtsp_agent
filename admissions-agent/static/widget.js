/**
 * Zero-Cost Embeddable Admissions & Student Support Chat Widget
 * Supports English, Urdu (automatic RTL layout), and Roman Urdu.
 * Embed on any webpage with one script tag:
 *   <script src="/static/widget.js" data-api-base="" defer></script>
 */
(function () {
  "use strict";

  const currentScript = document.currentScript;
  const API_BASE =
    (currentScript && currentScript.getAttribute("data-api-base")) ||
    window.location.origin;
  const STORAGE_KEY = "admissions_widget_conversation_id";
  const URDU_REGEX = /[\u0600-\u06FF\u0750-\u077F\uFB50-\uFDFF\uFE70-\uFEFF]/;

  function isRtlText(text) {
    return URDU_REGEX.test(text || "");
  }

  function injectStyles() {
    if (document.getElementById("admissions-widget-css")) return;
    const style = document.createElement("style");
    style.id = "admissions-widget-css";
    style.textContent = `
      #adm-widget-launcher {
        position: fixed;
        bottom: 22px;
        right: 22px;
        z-index: 9999;
        background: #0f766e;
        color: #ffffff;
        border: none;
        border-radius: 999px;
        padding: 13px 20px;
        font-family: "Inter", "Segoe UI", system-ui, sans-serif;
        font-size: 15px;
        font-weight: 600;
        cursor: pointer;
        box-shadow: 0 10px 25px rgba(15, 118, 110, 0.35);
        display: flex;
        align-items: center;
        gap: 8px;
      }
      #adm-widget-launcher:hover { background: #115e59; }
      #adm-widget-panel {
        position: fixed;
        bottom: 84px;
        right: 22px;
        width: 375px;
        max-width: calc(100vw - 24px);
        height: 540px;
        max-height: calc(100vh - 110px);
        background: #ffffff;
        border: 1px solid #e2e8f0;
        border-radius: 16px;
        box-shadow: 0 20px 50px rgba(15, 23, 42, 0.22);
        z-index: 9999;
        display: none;
        flex-direction: column;
        overflow: hidden;
        font-family: "Inter", "Segoe UI", system-ui, sans-serif;
      }
      #adm-widget-panel.open { display: flex; }
      .adm-header {
        background: linear-gradient(135deg, #0f766e, #115e59);
        color: #fff;
        padding: 14px 16px;
        display: flex;
        justify-content: space-between;
        align-items: center;
      }
      .adm-header-title { font-weight: 700; font-size: 15px; }
      .adm-header-sub { font-size: 11.5px; opacity: 0.9; margin-top: 2px; }
      .adm-close-btn {
        background: transparent;
        border: none;
        color: #fff;
        font-size: 20px;
        cursor: pointer;
        line-height: 1;
      }
      .adm-messages {
        flex: 1;
        overflow-y: auto;
        padding: 14px;
        background: #f8fafc;
        display: flex;
        flex-direction: column;
        gap: 10px;
      }
      .adm-bubble {
        max-width: 84%;
        padding: 10px 13px;
        border-radius: 14px;
        font-size: 13.8px;
        line-height: 1.48;
        white-space: pre-wrap;
        word-wrap: break-word;
      }
      .adm-bubble.rtl {
        direction: rtl;
        text-align: right;
        font-family: "Noto Nastaliq Urdu", "Segoe UI", Tahoma, sans-serif;
        line-height: 1.9;
      }
      .adm-bubble.ai {
        align-self: flex-start;
        background: #ffffff;
        color: #0f172a;
        border: 1px solid #e2e8f0;
      }
      .adm-bubble.staff {
        align-self: flex-start;
        background: #eff6ff;
        color: #1e3a8a;
        border: 1px solid #bfdbfe;
      }
      .adm-bubble.student {
        align-self: flex-end;
        background: #0f766e;
        color: #ffffff;
      }
      .adm-sender-tag {
        font-size: 10.5px;
        font-weight: 600;
        opacity: 0.72;
        margin-bottom: 3px;
      }
      .adm-quick-replies {
        display: flex;
        flex-wrap: wrap;
        gap: 6px;
        padding: 8px 14px;
        background: #f8fafc;
        border-top: 1px solid #e2e8f0;
      }
      .adm-qr-btn {
        background: #ffffff;
        border: 1px solid #0f766e;
        color: #0f766e;
        border-radius: 999px;
        padding: 5px 11px;
        font-size: 12px;
        cursor: pointer;
      }
      .adm-qr-btn:hover { background: #f0fdfa; }
      .adm-input-row {
        display: flex;
        gap: 8px;
        padding: 10px 12px;
        background: #ffffff;
        border-top: 1px solid #e2e8f0;
      }
      .adm-input {
        flex: 1;
        border: 1px solid #cbd5e1;
        border-radius: 10px;
        padding: 9px 12px;
        font-size: 13.8px;
        outline: none;
      }
      .adm-input:focus { border-color: #0f766e; }
      .adm-send-btn {
        background: #0f766e;
        color: #fff;
        border: none;
        border-radius: 10px;
        padding: 0 16px;
        font-weight: 600;
        cursor: pointer;
      }
      .adm-send-btn:disabled { opacity: 0.6; cursor: not-allowed; }
      .adm-privacy {
        font-size: 10.5px;
        color: #64748b;
        text-align: center;
        padding: 4px 10px 8px;
        background: #ffffff;
      }
    `;
    document.head.appendChild(style);
  }

  function buildWidget() {
    injectStyles();

    const launcher = document.createElement("button");
    launcher.id = "adm-widget-launcher";
    launcher.type = "button";
    launcher.innerHTML = "💬 Admissions Chat";

    const panel = document.createElement("div");
    panel.id = "adm-widget-panel";
    panel.innerHTML = `
      <div class="adm-header">
        <div>
          <div class="adm-header-title">Admissions & Student Support</div>
          <div class="adm-header-sub">AI Assistant · English / اردو / Roman Urdu · Ask for a human anytime</div>
        </div>
        <button class="adm-close-btn" type="button" aria-label="Close chat">&times;</button>
      </div>
      <div class="adm-messages" id="adm-messages"></div>
      <div class="adm-quick-replies" id="adm-quick-replies"></div>
      <form class="adm-input-row" id="adm-form">
        <input class="adm-input" id="adm-input" type="text" placeholder="Type in English, Urdu, or Roman Urdu..." autocomplete="off" />
        <button class="adm-send-btn" id="adm-send-btn" type="submit">Send</button>
      </form>
      <div class="adm-privacy">AI-powered assistant. Do not share CNIC or bank card numbers.</div>
    `;

    document.body.appendChild(launcher);
    document.body.appendChild(panel);

    const messagesEl = panel.querySelector("#adm-messages");
    const quickRepliesEl = panel.querySelector("#adm-quick-replies");
    const formEl = panel.querySelector("#adm-form");
    const inputEl = panel.querySelector("#adm-input");
    const sendBtn = panel.querySelector("#adm-send-btn");
    const closeBtn = panel.querySelector(".adm-close-btn");

    let conversationId = localStorage.getItem(STORAGE_KEY) || null;
    let socket = null;
    let initialized = false;

    function appendMessage(sender, body) {
      const bubble = document.createElement("div");
      bubble.className = "adm-bubble " + sender + (isRtlText(body) ? " rtl" : "");
      if (sender === "staff" || sender === "ai") {
        const tag = document.createElement("div");
        tag.className = "adm-sender-tag";
        tag.textContent = sender === "staff" ? "Human Counsellor" : "AI Assistant";
        bubble.appendChild(tag);
      }
      const textNode = document.createElement("div");
      textNode.textContent = body;
      bubble.appendChild(textNode);
      messagesEl.appendChild(bubble);
      messagesEl.scrollTop = messagesEl.scrollHeight;
    }

    function renderQuickReplies(options) {
      quickRepliesEl.innerHTML = "";
      if (!options || !options.length) {
        quickRepliesEl.style.display = "none";
        return;
      }
      quickRepliesEl.style.display = "flex";
      options.forEach(function (opt) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "adm-qr-btn";
        btn.textContent = opt;
        btn.addEventListener("click", function () {
          sendMessage(opt);
        });
        quickRepliesEl.appendChild(btn);
      });
    }

    function connectWebSocket(convId) {
      try {
        if (socket) socket.close();
        const wsProto = API_BASE.startsWith("https") ? "wss" : "ws";
        const host = API_BASE.replace(/^https?:\/\//, "");
        socket = new WebSocket(`${wsProto}://${host}/ws/chat/${convId}`);
        socket.onmessage = function (ev) {
          try {
            const payload = JSON.parse(ev.data);
            if (payload.type === "message" && payload.sender === "staff") {
              appendMessage("staff", payload.body);
            }
          } catch (_) {}
        };
      } catch (_) {}
    }

    async function initSession() {
      if (initialized) return;
      initialized = true;

      if (conversationId) {
        try {
          const histRes = await fetch(`${API_BASE}/api/chat/history/${conversationId}`);
          if (histRes.ok) {
            const hist = await histRes.json();
            messagesEl.innerHTML = "";
            (hist.messages || []).forEach(function (m) {
              appendMessage(m.sender, m.body);
            });
            connectWebSocket(conversationId);
            return;
          }
        } catch (_) {}
        localStorage.removeItem(STORAGE_KEY);
        conversationId = null;
      }

      const res = await fetch(`${API_BASE}/api/chat/session`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ preferred_language: "en" }),
      });
      if (!res.ok) {
        appendMessage("ai", "Could not start chat session. Please refresh and try again.");
        return;
      }
      const data = await res.json();
      conversationId = data.conversation_id;
      localStorage.setItem(STORAGE_KEY, conversationId);
      appendMessage("ai", data.welcome_message);
      renderQuickReplies(data.quick_replies || []);
      connectWebSocket(conversationId);
    }

    async function sendMessage(text) {
      const trimmed = (text || "").trim();
      if (!trimmed) return;
      if (!conversationId) await initSession();

      appendMessage("student", trimmed);
      inputEl.value = "";
      inputEl.dir = "auto";
      renderQuickReplies([]);
      sendBtn.disabled = true;

      try {
        const res = await fetch(`${API_BASE}/api/chat/message`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ conversation_id: conversationId, message: trimmed }),
        });
        if (!res.ok) {
          const err = await res.json().catch(function () { return {}; });
          appendMessage("ai", err.detail || "Sorry, something went wrong. Please try again.");
          return;
        }
        const data = await res.json();
        if (data.reply) {
          appendMessage("ai", data.reply);
        }
        if (data.quick_replies && data.quick_replies.length) {
          renderQuickReplies(data.quick_replies);
        }
      } catch (_) {
        appendMessage("ai", "Network error. Please check your connection and try again.");
      } finally {
        sendBtn.disabled = false;
        inputEl.focus();
      }
    }

    inputEl.addEventListener("input", function () {
      inputEl.dir = isRtlText(inputEl.value) ? "rtl" : "ltr";
    });

    formEl.addEventListener("submit", function (e) {
      e.preventDefault();
      sendMessage(inputEl.value);
    });

    launcher.addEventListener("click", function () {
      panel.classList.toggle("open");
      if (panel.classList.contains("open")) {
        initSession();
        inputEl.focus();
      }
    });

    closeBtn.addEventListener("click", function () {
      panel.classList.remove("open");
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", buildWidget);
  } else {
    buildWidget();
  }
})();
