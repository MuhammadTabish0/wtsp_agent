/**
 * ICL Technologies — Zero-Cost Embeddable AI Admissions & Student Support Widget
 * Styled to match https://icl-technologies.vercel.app/ (Obsidian + ICL Lime + Sage Cream)
 * Supports English, Urdu (automatic RTL layout), Roman Urdu, and live team handoff replies.
 *
 * Embed on any webpage or Next.js site with one script tag:
 *   <script src="https://YOUR-API-URL/static/widget.js" data-api-base="https://YOUR-API-URL" defer></script>
 */
(function () {
  "use strict";

  const currentScript = document.currentScript;
  const API_BASE =
    ((currentScript && currentScript.getAttribute("data-api-base")) || window.location.origin).replace(/\/+$/, "");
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
        background: #0e0f0c;
        color: #ffffff;
        border: 1px solid rgba(184, 227, 106, 0.45);
        border-radius: 999px;
        padding: 13px 20px;
        font-family: "Bricolage Grotesque", "DM Sans", system-ui, sans-serif;
        font-size: 14.5px;
        font-weight: 700;
        cursor: pointer;
        box-shadow: 0 14px 34px rgba(14, 15, 12, 0.28);
        display: flex;
        align-items: center;
        gap: 9px;
        transition: transform 0.14s ease, background 0.14s ease;
      }
      #adm-widget-launcher:hover { background: #1a1c17; transform: translateY(-1px); }
      .adm-launcher-dot {
        width: 9px;
        height: 9px;
        border-radius: 50%;
        background: #b8e36a;
        box-shadow: 0 0 0 3px rgba(184, 227, 106, 0.28);
      }
      #adm-widget-panel {
        position: fixed;
        bottom: 84px;
        right: 22px;
        width: 385px;
        max-width: calc(100vw - 24px);
        height: 560px;
        max-height: calc(100vh - 110px);
        background: #eef0e8;
        border: 1px solid #c9cdbf;
        border-radius: 24px;
        box-shadow: 0 24px 60px rgba(14, 15, 12, 0.28);
        z-index: 9999;
        display: none;
        flex-direction: column;
        overflow: hidden;
        font-family: "DM Sans", "Segoe UI", system-ui, sans-serif;
      }
      #adm-widget-panel.open { display: flex; }
      .adm-header {
        background: #0e0f0c;
        color: #ffffff;
        padding: 15px 18px;
        display: flex;
        justify-content: space-between;
        align-items: center;
        gap: 10px;
      }
      .adm-header-title {
        font-family: "Bricolage Grotesque", "DM Sans", system-ui, sans-serif;
        font-weight: 700;
        font-size: 15.5px;
        display: flex;
        align-items: center;
        gap: 8px;
      }
      .adm-header-sub { font-size: 11.5px; color: #b9bdb1; margin-top: 2px; }
      .adm-close-btn {
        background: #1a1c17;
        border: 1px solid #2c2f27;
        color: #fff;
        width: 30px;
        height: 30px;
        border-radius: 50%;
        font-size: 18px;
        cursor: pointer;
        line-height: 1;
        display: flex;
        align-items: center;
        justify-content: center;
      }
      .adm-close-btn:hover { background: #2c2f27; }
      .adm-messages {
        flex: 1;
        overflow-y: auto;
        padding: 15px;
        background: #eef0e8;
        display: flex;
        flex-direction: column;
        gap: 10px;
      }
      .adm-bubble {
        max-width: 84%;
        padding: 10px 14px;
        border-radius: 18px;
        font-size: 13.8px;
        line-height: 1.5;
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
        color: #0e0f0c;
        border: 1px solid #dcdfd3;
        border-bottom-left-radius: 5px;
      }
      .adm-bubble.staff {
        align-self: flex-start;
        background: #e3f3c4;
        color: #0e0f0c;
        border: 1px solid #b8d87f;
        border-bottom-left-radius: 5px;
      }
      .adm-bubble.student {
        align-self: flex-end;
        background: #0e0f0c;
        color: #ffffff;
        border-bottom-right-radius: 5px;
      }
      .adm-sender-tag {
        font-size: 10.5px;
        font-weight: 700;
        color: #55594f;
        margin-bottom: 3px;
        text-transform: uppercase;
        letter-spacing: 0.04em;
      }
      .adm-quick-replies {
        display: flex;
        flex-wrap: wrap;
        gap: 6px;
        padding: 8px 14px;
        background: #eef0e8;
        border-top: 1px solid #dcdfd3;
      }
      .adm-qr-btn {
        background: #ffffff;
        border: 1px solid #c9cdbf;
        color: #0e0f0c;
        border-radius: 999px;
        padding: 6px 12px;
        font-size: 12px;
        font-weight: 600;
        cursor: pointer;
      }
      .adm-qr-btn:hover { background: #e3f3c4; border-color: #9ec954; }
      .adm-input-row {
        display: flex;
        gap: 8px;
        padding: 10px 12px;
        background: #ffffff;
        border-top: 1px solid #dcdfd3;
      }
      .adm-input {
        flex: 1;
        border: 1px solid #c9cdbf;
        background: #eef0e8;
        border-radius: 999px;
        padding: 9px 14px;
        font-size: 13.8px;
        color: #0e0f0c;
        outline: none;
      }
      .adm-input:focus { border-color: #0e0f0c; background: #ffffff; }
      .adm-send-btn {
        background: #0e0f0c;
        color: #b8e36a;
        border: none;
        border-radius: 999px;
        padding: 0 18px;
        font-weight: 700;
        cursor: pointer;
      }
      .adm-send-btn:hover:not(:disabled) { background: #23261f; }
      .adm-send-btn:disabled { opacity: 0.55; cursor: not-allowed; }
      .adm-privacy {
        font-size: 10.5px;
        color: #55594f;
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
    launcher.innerHTML = `<span class="adm-launcher-dot"></span> AI Admissions Demo`;

    const panel = document.createElement("div");
    panel.id = "adm-widget-panel";
    panel.innerHTML = `
      <div class="adm-header">
        <div>
          <div class="adm-header-title"><span class="adm-launcher-dot"></span> AI Support &amp; Admissions</div>
          <div class="adm-header-sub">Online 24/7 · English · اردو · Roman Urdu · Ask for a human anytime</div>
        </div>
        <button class="adm-close-btn" type="button" aria-label="Close chat">&times;</button>
      </div>
      <div class="adm-messages" id="adm-messages"></div>
      <div class="adm-quick-replies" id="adm-quick-replies"></div>
      <form class="adm-input-row" id="adm-form">
        <input class="adm-input" id="adm-input" type="text" placeholder="Type in English, Urdu, or Roman Urdu..." autocomplete="off" />
        <button class="adm-send-btn" id="adm-send-btn" type="submit">Send</button>
      </form>
      <div class="adm-privacy">ICL Technologies AI Agent · Do not share CNIC or bank card numbers.</div>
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
        body: JSON.stringify({ preferred_language: "en", source: "floating-widget" }),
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
        } else if (data.status_note) {
          appendMessage("ai", data.status_note);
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
