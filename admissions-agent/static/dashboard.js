/**
 * Admissions & Student Support Operations Dashboard
 * Handles: Team Referral Queue (3-pane inbox), Interactive SVG Analytics,
 * Leads/Demos/KB Management, Live WebSocket Sync, and Role-Aware Controls.
 */
(function () {
  "use strict";

  const URDU_RE = /[\u0600-\u06FF\u0750-\u077F\uFB50-\uFDFF\uFE70-\uFEFF]/;

  const CANNED_REPLIES = [
    {
      title: "Warm Greeting (EN / Roman Urdu)",
      text: "Assalam-o-Alaikum! I am an admissions counsellor from the team. I have reviewed your chat — how can I assist you further?",
    },
    {
      title: "Fee & 2-Installment Option",
      text: "Courses priced at PKR 25,000 or above can be paid in 2 equal installments (50% before classes start, 50% by Week 4) via Bank Transfer, JazzCash, EasyPaisa, or at our campus reception.",
    },
    {
      title: "Scholarship / Discount Review",
      text: "Thank you for asking about a discount/scholarship. Please share your preferred course and brief background (merit/sibling/need-based) so our Admissions Office can review and confirm your eligibility.",
    },
    {
      title: "Free Demo Class Follow-Up",
      text: "We would love to host you in a free 60-minute live demo session! Please let me know which course and day works best for you, and I will reserve your seat right away.",
    },
    {
      title: "Campus Location & Timings",
      text: "Our campus reception and admissions desk is open Monday to Saturday, 9:00 AM to 6:00 PM PKT. Feel free to visit us or reply here if you would like a quick callback.",
    },
    {
      title: "Roman Urdu Quick Check-In",
      text: "Assalam-o-Alaikum! Main admissions team se baat kar raha/rahi hoon. Aap ka sawal parh liya hai — barah-e-karam apna preferred course aur timing share kar dein taake main aap ki mukammal rehnumai kar sakoon.",
    },
    {
      title: "Closing & Hand Back to AI",
      text: "I hope that answers your question! I am handing this chat back to our 24/7 AI assistant for any quick course or demo queries — you can ask for a human counsellor again anytime.",
    },
  ];

  // -------------------- Application State --------------------
  const state = {
    staff: {
      username: "Staff",
      role: "viewer",
      can_write: false,
      institute_name: "Admissions Ops",
      assistant_name: "AI Assistant",
      support_hours: "",
    },
    activeView: "queue",
    queue: {
      status: "all",
      channel: "all",
      needsReply: false,
      search: "",
      conversations: [],
      counts: { all: 0, human: 0, needs_reply: 0, bot: 0, closed: 0, whatsapp: 0, web: 0 },
      selectedId: null,
      detail: null,
      composerMode: "reply", // 'reply' | 'private'
      inspectorOpen: window.innerWidth > 1120,
    },
    analytics: {
      days: 0,
      trendMode: "conversations", // 'conversations' | 'leads' | 'messages'
      data: null,
    },
    crm: {
      subtab: "leads", // 'leads' | 'bookings' | 'kb'
      leads: [],
      bookings: [],
      kbDocs: [],
    },
    alerts: {
      items: [],
      unread: 0,
    },
    ws: null,
    wsReconnectTimer: null,
    wsPingTimer: null,
    wsAttempt: 0,
    pollTimer: null,
    searchDebounce: null,
  };

  // -------------------- Helpers --------------------
  const $ = (id) => document.getElementById(id);

  function escapeHtml(str) {
    return String(str == null ? "" : str).replace(/[&<>"']/g, (m) => ({
      "&": "&amp;",
      "<": "&lt;",
      ">": "&gt;",
      '"': "&quot;",
      "'": "&#39;",
    }[m]));
  }

  function safeUrl(url) {
    const s = String(url || "").trim();
    if (/^https?:\/\//i.test(s)) return s;
    return "";
  }

  function isRtl(text) {
    return URDU_RE.test(text || "");
  }

  function initials(name) {
    const parts = String(name || "ST").trim().split(/\s+/).filter(Boolean);
    if (!parts.length) return "ST";
    if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
    return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase();
  }

  function formatNumber(n) {
    return Number(n || 0).toLocaleString();
  }

  function formatReason(reason) {
    if (!reason) return "Staff Requested";
    return String(reason)
      .replace(/^handoff:/i, "")
      .replace(/[_-]+/g, " ")
      .replace(/\b\w/g, (c) => c.toUpperCase());
  }

  function formatRelativeTime(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return "";
    const diffSec = Math.floor((Date.now() - d.getTime()) / 1000);
    if (diffSec < 45) return "Just now";
    if (diffSec < 3600) return `${Math.floor(diffSec / 60)}m ago`;
    if (diffSec < 86400) return `${Math.floor(diffSec / 3600)}h ago`;
    if (diffSec < 604800) return `${Math.floor(diffSec / 86400)}d ago`;
    return d.toLocaleDateString(undefined, { month: "short", day: "numeric" });
  }

  function formatClockTime(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return "";
    return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  }

  function formatDateHeading(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return "";
    const today = new Date();
    const yest = new Date(today);
    yest.setDate(today.getDate() - 1);
    if (d.toDateString() === today.toDateString()) return "Today";
    if (d.toDateString() === yest.toDateString()) return "Yesterday";
    return d.toLocaleDateString(undefined, { weekday: "short", month: "short", day: "numeric" });
  }

  async function apiFetch(url, options = {}) {
    const opts = Object.assign({ credentials: "same-origin" }, options);
    const res = await fetch(url, opts);
    if (!res.ok) {
      let detail = `Request failed (${res.status})`;
      try {
        const body = await res.json();
        if (body && body.detail) detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
      } catch (_) {}
      const err = new Error(detail);
      err.status = res.status;
      throw err;
    }
    return res.json();
  }

  // -------------------- Toast Notifications --------------------
  function showToast(title, desc = "", variant = "info", action = null) {
    const stack = $("toast-stack");
    const el = document.createElement("div");
    el.className = `toast ${variant}`;
    el.innerHTML = `
      <div style="min-width:0; flex:1;">
        <div class="toast-title">${escapeHtml(title)}</div>
        ${desc ? `<div class="toast-desc">${escapeHtml(desc)}</div>` : ""}
      </div>
      <div style="display:flex; gap:6px; align-items:center; flex-shrink:0;">
        ${action ? `<button type="button" class="btn btn-xs btn-soft-brand toast-action-btn">${escapeHtml(action.label)}</button>` : ""}
        <button type="button" class="btn btn-icon-sm btn-ghost toast-close-btn" aria-label="Dismiss">&times;</button>
      </div>
    `;
    if (action) {
      el.querySelector(".toast-action-btn").addEventListener("click", () => {
        action.onClick();
        el.remove();
      });
    }
    el.querySelector(".toast-close-btn").addEventListener("click", () => el.remove());
    stack.appendChild(el);
    setTimeout(() => {
      if (el.parentNode) el.remove();
    }, action ? 8000 : 4500);
  }

  async function copyToClipboard(text, label = "Copied") {
    try {
      await navigator.clipboard.writeText(text);
      showToast(label, text, "success");
    } catch (_) {
      showToast("Could not copy automatically", text, "warn");
    }
  }

  // -------------------- Theme --------------------
  function initTheme() {
    const saved = localStorage.getItem("adm_dashboard_theme");
    const theme = saved === "dark" ? "dark" : "light";
    applyTheme(theme);
    $("btn-theme").addEventListener("click", () => {
      const next = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
      applyTheme(next);
      localStorage.setItem("adm_dashboard_theme", next);
    });
  }

  function applyTheme(theme) {
    document.documentElement.setAttribute("data-theme", theme);
    $("icon-moon").classList.toggle("hidden", theme === "dark");
    $("icon-sun").classList.toggle("hidden", theme !== "dark");
  }

  // -------------------- Modals --------------------
  function openModal(id) {
    const el = $(id);
    if (el) el.classList.remove("hidden");
  }

  function closeModal(id) {
    const el = $(id);
    if (el) el.classList.add("hidden");
  }

  function openKbModal(prefill = {}) {
    if (!state.staff.can_write) {
      showToast("Read-only access", "Viewer accounts cannot publish Knowledge Base articles.", "warn");
      return;
    }
    $("kb-title").value = prefill.title || "";
    $("kb-owner").value = prefill.owner || `${state.staff.institute_name} Team`;
    $("kb-body").value = prefill.body || "";
    openModal("modal-kb");
    $("kb-title").focus();
  }

  // -------------------- Navigation & Views --------------------
  const VIEW_TITLES = {
    queue: "Team Queue",
    analytics: "Analytics & Performance",
    leads: "Leads, Demos & KB",
    alerts: "Live Team Alerts",
  };

  function setView(viewName, { pushHash = true } = {}) {
    if (!VIEW_TITLES[viewName]) viewName = "queue";
    state.activeView = viewName;

    document.querySelectorAll(".nav-item[data-view]").forEach((btn) => {
      btn.classList.toggle("active", btn.getAttribute("data-view") === viewName);
    });
    ["queue", "analytics", "leads", "alerts"].forEach((v) => {
      const pane = $(`view-${v}`);
      if (pane) pane.classList.toggle("hidden", v !== viewName);
    });

    $("mobile-view-title").textContent = VIEW_TITLES[viewName];
    closeMobileSidebar();

    if (pushHash && window.location.hash !== `#${viewName}`) {
      history.replaceState(null, "", `#${viewName}`);
    }

    if (viewName === "queue") {
      loadConversations();
    } else if (viewName === "analytics") {
      loadAnalytics();
    } else if (viewName === "leads") {
      loadActiveCrmSubtab();
    } else if (viewName === "alerts") {
      state.alerts.unread = 0;
      updateAlertBadge();
      loadAlerts();
    }
  }

  function openMobileSidebar() {
    $("sidebar").classList.add("open");
    $("sidebar-backdrop").classList.add("open");
  }

  function closeMobileSidebar() {
    $("sidebar").classList.remove("open");
    $("sidebar-backdrop").classList.remove("open");
  }

  function jumpToConversation(convId) {
    if (!convId) return;
    setView("queue");
    // Ensure filters don't hide the conversation if user searches for it
    state.queue.status = "all";
    state.queue.channel = "all";
    state.queue.needsReply = false;
    state.queue.search = "";
    $("queue-search").value = "";
    syncQueueFilterUI();
    loadConversations().then(() => openConversation(convId));
  }

  // -------------------- Staff Profile --------------------
  async function loadStaffProfile() {
    try {
      const me = await apiFetch("/api/staff/me");
      state.staff = me;
      $("brand-institute").textContent = me.institute_name || "Admissions Ops";
      $("brand-assistant").textContent = `${me.assistant_name || "AI"} + Team`;
      $("staff-avatar").textContent = initials(me.username);
      $("staff-username").textContent = me.username;
      $("staff-role").textContent = me.can_write ? `${me.role} · Full Access` : `${me.role} · Read-only`;

      if (!me.can_write) {
        $("nav-add-kb").classList.add("hidden");
        $("btn-analytics-add-kb").classList.add("hidden");
        $("btn-crm-add-kb").classList.add("hidden");
      }
    } catch (err) {
      showToast("Session check failed", err.message, "error");
    }
  }

  // -------------------- WebSocket Live Sync --------------------
  function setLiveStatus(mode, text) {
    const dot = $("live-dot");
    dot.className = "live-dot" + (mode === "live" ? "" : mode === "polling" ? " polling" : " offline");
    $("live-label").textContent = text;
  }

  function connectStaffWebSocket() {
    if (state.ws && (state.ws.readyState === WebSocket.OPEN || state.ws.readyState === WebSocket.CONNECTING)) {
      return;
    }
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const url = `${proto}//${window.location.host}/api/staff/ws`;

    try {
      const ws = new WebSocket(url);
      state.ws = ws;

      ws.onopen = () => {
        state.wsAttempt = 0;
        setLiveStatus("live", "Live sync");
        clearInterval(state.wsPingTimer);
        state.wsPingTimer = setInterval(() => {
          if (ws.readyState === WebSocket.OPEN) {
            try { ws.send("ping"); } catch (_) {}
          }
        }, 25000);
      };

      ws.onmessage = (ev) => {
        let msg;
        try { msg = JSON.parse(ev.data); } catch (_) { return; }
        handleLiveEvent(msg);
      };

      ws.onclose = () => {
        clearInterval(state.wsPingTimer);
        setLiveStatus("polling", "Auto-sync");
        const delay = Math.min(15000, 2000 * Math.pow(1.6, state.wsAttempt));
        state.wsAttempt += 1;
        clearTimeout(state.wsReconnectTimer);
        state.wsReconnectTimer = setTimeout(connectStaffWebSocket, delay);
      };

      ws.onerror = () => {
        setLiveStatus("polling", "Auto-sync");
      };
    } catch (_) {
      setLiveStatus("polling", "Auto-sync");
    }
  }

  function handleLiveEvent(msg) {
    if (!msg || msg.type === "pong" || msg.type === "connected") return;

    if (msg.type === "alert" && msg.alert) {
      const alert = msg.alert;
      state.alerts.items.unshift(alert);
      if (state.alerts.items.length > 100) state.alerts.items.pop();
      if (state.activeView !== "alerts") {
        state.alerts.unread += 1;
        updateAlertBadge();
      } else {
        renderAlerts();
      }

      const convId = alert.payload && alert.payload.conversation_id;
      const action = convId ? { label: "Open Chat", onClick: () => jumpToConversation(convId) } : null;

      if (alert.event === "handoff") {
        showToast(
          "Student referred to team",
          `${formatReason(alert.payload.reason)} — ${(alert.payload.summary || "").slice(0, 100)}`,
          "warn",
          action
        );
      } else if (alert.event === "student_message") {
        showToast(
          "New message in assigned chat",
          (alert.payload.body || "").slice(0, 100),
          "info",
          action
        );
      } else if (alert.event === "hot_lead") {
        showToast(
          "Hot admissions lead captured",
          `${alert.payload.name || "Student"} · ${alert.payload.course_name || "Course inquiry"}`,
          "success",
          action
        );
      }

      // Refresh relevant active view immediately
      loadConversations({ silent: true });
      if (convId && convId === state.queue.selectedId) {
        openConversation(convId, { preserveScroll: true });
      }
      if (state.activeView === "analytics") {
        loadAnalytics({ silent: true });
      }
      return;
    }

    if (msg.type === "conversation_updated") {
      loadConversations({ silent: true });
      if (msg.conversation_id && msg.conversation_id === state.queue.selectedId) {
        openConversation(msg.conversation_id, { preserveScroll: true });
      }
    }
  }

  function updateAlertBadge() {
    const badge = $("badge-alerts");
    const count = state.alerts.unread;
    badge.textContent = count > 99 ? "99+" : String(count);
    badge.classList.toggle("hidden", count <= 0);
  }

  // -------------------- VIEW 1: TEAM QUEUE --------------------
  function syncQueueFilterUI() {
    document.querySelectorAll(".filter-tab[data-status]").forEach((btn) => {
      btn.classList.toggle("active", btn.getAttribute("data-status") === state.queue.status);
    });
    document.querySelectorAll(".chip[data-channel]").forEach((btn) => {
      btn.classList.toggle("active", btn.getAttribute("data-channel") === state.queue.channel);
    });
    $("toggle-needs-reply").classList.toggle("active", state.queue.needsReply);
    $("queue-search-clear").classList.toggle("hidden", !state.queue.search);
  }

  async function loadConversations({ silent = false } = {}) {
    const params = new URLSearchParams();
    if (state.queue.status !== "all") params.set("status", state.queue.status);
    if (state.queue.channel !== "all") params.set("channel", state.queue.channel);
    if (state.queue.needsReply) params.set("needs_reply", "true");
    if (state.queue.search.trim()) params.set("q", state.queue.search.trim());
    params.set("limit", "100");

    try {
      const data = await apiFetch(`/api/staff/conversations?${params.toString()}`);
      state.queue.conversations = data.conversations || [];
      state.queue.counts = data.counts || state.queue.counts;
      updateQueueCounts();
      renderQueueList();
    } catch (err) {
      if (!silent) {
        $("queue-list").innerHTML = `<div style="padding:20px; text-align:center; color:var(--rose-text);">${escapeHtml(err.message)}</div>`;
      }
    }
  }

  function updateQueueCounts() {
    const c = state.queue.counts;
    $("cnt-all").textContent = formatNumber(c.all);
    $("cnt-human").textContent = formatNumber(c.human);
    $("cnt-human").classList.toggle("has-items", (c.human || 0) > 0);
    $("cnt-bot").textContent = formatNumber(c.bot);
    $("cnt-closed").textContent = formatNumber(c.closed);
    $("cnt-needs-reply").textContent = formatNumber(c.needs_reply);

    const waitingBadge = $("badge-waiting");
    const waiting = c.needs_reply || 0;
    waitingBadge.textContent = waiting > 99 ? "99+" : String(waiting);
    waitingBadge.classList.toggle("hidden", waiting <= 0);

    // Update empty-state CTA button
    const nextBtn = $("btn-open-next-waiting");
    const nextWaiting = state.queue.conversations.find((item) => item.needs_reply) ||
      state.queue.conversations.find((item) => item.status === "human");
    if (nextWaiting) {
      nextBtn.classList.remove("hidden");
      nextBtn.textContent = waiting > 0
        ? `Answer Next Referred Student (${waiting} waiting)`
        : "Open Next Referred Conversation";
      nextBtn.onclick = () => openConversation(nextWaiting.id);
    } else {
      nextBtn.classList.add("hidden");
    }
  }

  function renderQueueList() {
    const listEl = $("queue-list");
    const items = state.queue.conversations;

    if (!items.length) {
      listEl.innerHTML = `
        <div style="padding:36px 16px; text-align:center; color:var(--muted);">
          <div style="font-weight:700; color:var(--text); margin-bottom:4px;">Queue is clear</div>
          <div style="font-size:0.82rem;">No conversations match the current filter.</div>
        </div>
      `;
      return;
    }

    listEl.innerHTML = items.map((c) => {
      const isSelected = c.id === state.queue.selectedId;
      const statusClass = c.needs_reply ? "is-waiting" : c.status === "human" ? "is-human" : "";
      const chBadge = c.channel === "whatsapp"
        ? `<span class="conv-channel-badge wa" title="WhatsApp">W</span>`
        : `<span class="conv-channel-badge web" title="Website Chat">G</span>`;
      const avatarCls = c.channel === "whatsapp" ? "avatar-wa" : "avatar-web";

      let statusPill = "";
      if (c.needs_reply) {
        statusPill = `<span class="pill pill-waiting"><span class="dot dot-pulse"></span>Needs Reply</span>`;
      } else if (c.status === "human") {
        statusPill = `<span class="pill pill-human">Team Active</span>`;
      } else if (c.status === "bot") {
        statusPill = `<span class="pill pill-bot">AI Active</span>`;
      } else {
        statusPill = `<span class="pill pill-closed">Closed</span>`;
      }

      const extraPills = [];
      if (c.handoff_reason && c.status === "human") {
        extraPills.push(`<span class="pill pill-closed">${escapeHtml(formatReason(c.handoff_reason))}</span>`);
      }
      if (c.lead_score === "hot") {
        extraPills.push(`<span class="pill pill-hot">Hot Lead</span>`);
      }
      if (c.open_tickets_count > 0) {
        extraPills.push(`<span class="pill pill-open">${c.open_tickets_count} Ticket${c.open_tickets_count > 1 ? "s" : ""}</span>`);
      }

      const preview = c.last_message || (c.handoff_summary ? `[Summary] ${c.handoff_summary}` : "No messages yet");
      const rtlCls = isRtl(preview) ? " rtl" : "";

      return `
        <div class="conv-card ${statusClass} ${isSelected ? "selected" : ""}" data-id="${escapeHtml(c.id)}" role="button" tabindex="0">
          <div class="avatar ${avatarCls}">
            ${escapeHtml(initials(c.contact_name))}
            ${chBadge}
          </div>
          <div class="conv-body">
            <div class="conv-top">
              <span class="conv-name">${escapeHtml(c.contact_name)}</span>
              <span class="conv-time tabular">${escapeHtml(formatRelativeTime(c.last_message_at || c.created_at))}</span>
            </div>
            <div class="conv-tags">
              ${statusPill}
              ${extraPills.join("")}
            </div>
            <div class="conv-preview${rtlCls}">${escapeHtml(preview)}</div>
          </div>
        </div>
      `;
    }).join("");

    listEl.querySelectorAll(".conv-card").forEach((el) => {
      const id = el.getAttribute("data-id");
      el.addEventListener("click", () => openConversation(id));
      el.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          openConversation(id);
        }
      });
    });
  }

  async function openConversation(convId, { preserveScroll = false } = {}) {
    const isSameConv = state.queue.selectedId === convId;
    const prevDetail = isSameConv ? state.queue.detail : null;
    state.queue.selectedId = convId;
    document.querySelectorAll(".conv-card").forEach((el) => {
      el.classList.toggle("selected", el.getAttribute("data-id") === convId);
    });

    // Mobile slide-over
    $("inbox-workspace").classList.add("mobile-thread-open");
    $("btn-mobile-back").classList.toggle("hidden", window.innerWidth > 960);

    try {
      const data = await apiFetch(`/api/staff/conversations/${encodeURIComponent(convId)}`);
      state.queue.detail = data;

      const prevMsgSig = prevDetail
        ? `${prevDetail.conversation.status}|${prevDetail.messages.length}|${prevDetail.messages.length ? prevDetail.messages[prevDetail.messages.length - 1].id : 0}`
        : "";
      const nextMsgSig = `${data.conversation.status}|${data.messages.length}|${data.messages.length ? data.messages[data.messages.length - 1].id : 0}`;

      if (!preserveScroll || prevMsgSig !== nextMsgSig) {
        renderThreadDetail(data, { preserveScroll });
      }

      const inspectorFocused = $("inspector-pane").contains(document.activeElement);
      const prevInspSig = prevDetail
        ? JSON.stringify([prevDetail.contact, prevDetail.tickets, prevDetail.leads, prevDetail.bookings, prevDetail.enrolments])
        : "";
      const nextInspSig = JSON.stringify([data.contact, data.tickets, data.leads, data.bookings, data.enrolments]);
      if (!preserveScroll || (!inspectorFocused && prevInspSig !== nextInspSig)) {
        renderInspector(data);
      }
    } catch (err) {
      if (!preserveScroll) {
        showToast("Failed to load conversation", err.message, "error");
      }
    }
  }

  function renderThreadDetail(data, { preserveScroll = false } = {}) {
    const conv = data.conversation;
    const contact = data.contact;

    $("thread-empty").classList.add("hidden");
    $("thread-active").classList.remove("hidden");

    const avatarEl = $("detail-avatar");
    avatarEl.textContent = initials(contact.full_name);
    avatarEl.className = `avatar ${conv.channel === "whatsapp" ? "avatar-wa" : "avatar-web"}`;

    $("detail-name").textContent = contact.full_name || "Student";

    const stPill = $("detail-status-pill");
    if (conv.status === "human") {
      stPill.className = "pill pill-human";
      stPill.textContent = "Referred to Team";
    } else if (conv.status === "bot") {
      stPill.className = "pill pill-bot";
      stPill.textContent = "AI Active";
    } else {
      stPill.className = "pill pill-closed";
      stPill.textContent = "Closed";
    }

    const chPill = $("detail-channel-pill");
    if (conv.channel === "whatsapp") {
      chPill.className = "pill pill-whatsapp";
      chPill.textContent = "WhatsApp";
    } else {
      chPill.className = "pill pill-web";
      chPill.textContent = "Website Chat";
    }

    const subParts = [];
    if (contact.phone_e164) {
      subParts.push(`${contact.phone_e164} ${contact.phone_verified ? "· Verified" : "· Unverified"}`);
    } else if (contact.wa_bsuid) {
      subParts.push(`WhatsApp ID: ${contact.wa_bsuid}`);
    } else {
      subParts.push("Web visitor");
    }
    if (contact.email) subParts.push(contact.email);
    if (contact.opted_out) subParts.push("OPTED OUT");
    $("detail-subtitle").textContent = subParts.join(" · ");

    // Action buttons (role-aware)
    const canWrite = Boolean(state.staff.can_write);
    $("viewer-readonly-pill").classList.toggle("hidden", canWrite);
    $("btn-takeover").classList.toggle("hidden", !canWrite || conv.status === "human");
    $("btn-takeover").textContent = conv.status === "closed" ? "Reopen (Team)" : "Take Over (Pause AI)";
    $("btn-return-bot").classList.toggle("hidden", !canWrite || conv.status === "bot");
    $("btn-resolve-open").classList.toggle("hidden", !canWrite || conv.status === "closed");

    // Composer visibility & channel indicator
    $("composer-wrap").classList.toggle("hidden", !canWrite);
    const destPill = $("composer-channel-dest");
    if (state.queue.composerMode === "private") {
      destPill.className = "pill pill-human";
      destPill.textContent = "Internal Note Only";
    } else if (conv.channel === "whatsapp") {
      destPill.className = "pill pill-whatsapp";
      destPill.textContent = `Sends via WhatsApp`;
    } else {
      destPill.className = "pill pill-web";
      destPill.textContent = `Sends to Website Live Chat`;
    }
    $("composer-optout-warn").classList.toggle("hidden", !contact.opted_out);

    // Referral Context Card
    const refCard = $("referral-card");
    if (conv.handoff_reason || conv.handoff_summary) {
      refCard.classList.remove("hidden");
      $("referral-reason-pill").textContent = formatReason(conv.handoff_reason);
      $("referral-summary-text").textContent = conv.handoff_summary || "No summary recorded.";
      $("btn-referral-add-kb").classList.toggle("hidden", !canWrite);
    } else {
      refCard.classList.add("hidden");
    }

    // Message Timeline with date separators
    const threadEl = $("messages-scroll");
    const wasNearBottom = threadEl.scrollHeight - threadEl.scrollTop - threadEl.clientHeight < 80;

    const msgs = data.messages || [];
    if (!msgs.length) {
      threadEl.innerHTML = `<div style="margin:auto; color:var(--muted); font-size:0.86rem;">No messages in this conversation yet.</div>`;
    } else {
      let lastDay = "";
      const html = [];
      for (const m of msgs) {
        const dayLabel = formatDateHeading(m.created_at);
        if (dayLabel && dayLabel !== lastDay) {
          lastDay = dayLabel;
          html.push(`<div class="date-divider">${escapeHtml(dayLabel)}</div>`);
        }

        const isSys = m.sender === "system" && !String(m.body || "").startsWith("[AI Handoff");
        const rowCls = m.is_private
          ? (isSys ? "system" : "private")
          : (m.sender === "student" ? "student" : m.sender === "staff" ? "staff" : "ai");
        const rtlCls = isRtl(m.body) ? " rtl" : "";

        const metaBits = [];
        if (rowCls === "student") metaBits.push(escapeHtml(contact.full_name || "Student"));
        else if (rowCls === "staff") metaBits.push("Team Counsellor");
        else if (rowCls === "ai") {
          metaBits.push(escapeHtml(state.staff.assistant_name || "AI"));
          if (m.provider) metaBits.push(escapeHtml(m.provider));
          if (m.latency_ms != null) metaBits.push(`${Math.round(m.latency_ms)}ms`);
        } else if (rowCls === "private") {
          metaBits.push(`Private Team Note (${escapeHtml(m.sender)})`);
        }

        const timeStr = formatClockTime(m.created_at);
        if (timeStr) metaBits.push(timeStr);

        html.push(`
          <div class="msg-row ${rowCls}">
            <div class="msg-bubble${rtlCls}">${escapeHtml(m.body)}</div>
            ${rowCls !== "system" ? `<div class="msg-meta tabular">${metaBits.join(" · ")}</div>` : ""}
          </div>
        `);
      }
      threadEl.innerHTML = html.join("");
    }

    if (!preserveScroll || wasNearBottom) {
      threadEl.scrollTop = threadEl.scrollHeight;
    }
  }

  function renderInspector(data) {
    $("inspector-empty").classList.add("hidden");
    $("inspector-content").classList.remove("hidden");

    const c = data.contact || {};
    const canWrite = Boolean(state.staff.can_write);

    // 1. Profile
    const profileRows = [
      ["Name", escapeHtml(c.full_name || "Student")],
      [
        "Phone",
        c.phone_e164
          ? `<span class="mono" style="font-size:0.78rem;">${escapeHtml(c.phone_e164)}</span>
             <span class="pill ${c.phone_verified ? "pill-bot" : "pill-closed"}" style="margin-left:4px;">${c.phone_verified ? "Verified" : "Unverified"}</span>`
          : `<span style="color:var(--muted);">Not provided</span>`,
      ],
      ["Email", c.email ? escapeHtml(c.email) : `<span style="color:var(--muted);">—</span>`],
      ["Language", escapeHtml((c.preferred_language || "Auto").replace("_", " "))],
      [
        "Reminders",
        c.opted_out
          ? `<span class="pill pill-waiting">Opted Out</span>`
          : c.marketing_opt_in
            ? `<span class="pill pill-bot">Opted In</span>`
            : `<span class="pill pill-closed">Transactional only</span>`,
      ],
    ];
    $("inspector-profile").innerHTML = profileRows.map(([k, v]) => `
      <div class="profile-row">
        <span class="profile-row-label">${k}</span>
        <span class="profile-row-val">${v}</span>
      </div>
    `).join("");

    // 2. Tickets
    const tickets = data.tickets || [];
    $("inspector-tickets-count").textContent = String(tickets.length);
    if (!tickets.length) {
      $("inspector-tickets").innerHTML = `<div class="mini-card-meta">No tickets raised for this chat.</div>`;
    } else {
      $("inspector-tickets").innerHTML = tickets.map((tk) => {
        const isOpen = tk.status === "open" || tk.status === "in_progress";
        const pillCls = isOpen ? "pill-open" : "pill-resolved";
        return `
          <div class="mini-card">
            <div class="mini-card-head">
              <span>${escapeHtml(formatReason(tk.category))}</span>
              <span class="pill ${pillCls}">${escapeHtml(tk.status)}</span>
            </div>
            <div class="mini-card-meta">${escapeHtml(tk.summary)}</div>
            <div class="inline-controls" style="justify-content:space-between;">
              <span class="mini-card-meta tabular">${escapeHtml(formatRelativeTime(tk.created_at))}</span>
              ${canWrite ? `
                <button type="button" class="btn btn-xs ${isOpen ? "btn-soft-brand" : ""}" data-ticket-toggle="${escapeHtml(tk.id)}" data-next-status="${isOpen ? "resolved" : "open"}">
                  ${isOpen ? "Mark Resolved" : "Reopen"}
                </button>
              ` : ""}
            </div>
          </div>
        `;
      }).join("");

      $("inspector-tickets").querySelectorAll("[data-ticket-toggle]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const tkId = btn.getAttribute("data-ticket-toggle");
          const nextStatus = btn.getAttribute("data-next-status");
          try {
            await apiFetch(`/api/staff/tickets/${encodeURIComponent(tkId)}`, {
              method: "PATCH",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ status: nextStatus }),
            });
            showToast("Ticket updated", `Status set to ${nextStatus}`, "success");
            await openConversation(state.queue.selectedId, { preserveScroll: true });
            loadConversations({ silent: true });
          } catch (err) {
            showToast("Ticket update failed", err.message, "error");
          }
        });
      });
    }

    // 3. Leads
    const leads = data.leads || [];
    $("inspector-leads-count").textContent = String(leads.length);
    if (!leads.length) {
      $("inspector-leads").innerHTML = `<div class="mini-card-meta">No admissions lead captured yet.</div>`;
    } else {
      $("inspector-leads").innerHTML = leads.map((ld) => `
        <div class="mini-card">
          <div class="mini-card-head">
            <span>${escapeHtml(ld.course_name || "General Inquiry")}</span>
            <span class="pill pill-${escapeHtml(ld.score || "cold")}">${escapeHtml((ld.score || "cold").toUpperCase())}</span>
          </div>
          <div class="mini-card-meta">
            ${[ld.city, ld.education_level, ld.preferred_time, ld.source ? `via ${ld.source}` : null].filter(Boolean).map(escapeHtml).join(" · ") || "No extra details"}
          </div>
          ${canWrite ? `
            <div class="inline-controls">
              <select class="select" data-lead-stage="${escapeHtml(ld.id)}" aria-label="Lead stage">
                ${["new", "qualified", "demo_booked", "attended", "enrolled", "lost"].map((st) => `
                  <option value="${st}" ${ld.stage === st ? "selected" : ""}>${formatReason(st)}</option>
                `).join("")}
              </select>
              <select class="select" data-lead-score="${escapeHtml(ld.id)}" aria-label="Lead score" style="max-width:92px;">
                ${["hot", "warm", "cold"].map((sc) => `
                  <option value="${sc}" ${(ld.score || "cold") === sc ? "selected" : ""}>${sc.toUpperCase()}</option>
                `).join("")}
              </select>
            </div>
          ` : `<div class="mini-card-meta">Stage: <strong>${escapeHtml(formatReason(ld.stage))}</strong></div>`}
        </div>
      `).join("");

      $("inspector-leads").querySelectorAll("[data-lead-stage]").forEach((sel) => {
        sel.addEventListener("change", () => updateLeadInline(sel.getAttribute("data-lead-stage"), { stage: sel.value }));
      });
      $("inspector-leads").querySelectorAll("[data-lead-score]").forEach((sel) => {
        sel.addEventListener("change", () => updateLeadInline(sel.getAttribute("data-lead-score"), { score: sel.value }));
      });
    }

    // 4. Demo Bookings
    const bookings = data.bookings || [];
    $("inspector-bookings-count").textContent = String(bookings.length);
    if (!bookings.length) {
      $("inspector-bookings").innerHTML = `<div class="mini-card-meta">No demo classes booked yet.</div>`;
    } else {
      $("inspector-bookings").innerHTML = bookings.map((bk) => {
        const link = safeUrl(bk.meet_link);
        return `
          <div class="mini-card">
            <div class="mini-card-head">
              <span>${escapeHtml(bk.course_name)}</span>
              <span class="pill ${bk.status === "attended" ? "pill-bot" : bk.status === "confirmed" ? "pill-brand" : "pill-closed"}">${escapeHtml(formatReason(bk.status))}</span>
            </div>
            <div class="mini-card-meta tabular">${escapeHtml(bk.starts_at_pkt)}</div>
            <div class="inline-controls">
              ${canWrite ? `
                <select class="select" data-booking-status="${escapeHtml(bk.id)}" aria-label="Booking status">
                  ${["confirmed", "attended", "no_show", "cancelled"].map((st) => `
                    <option value="${st}" ${bk.status === st ? "selected" : ""}>${formatReason(st)}</option>
                  `).join("")}
                </select>
              ` : ""}
              ${link ? `<button type="button" class="btn btn-xs" data-copy-link="${escapeHtml(link)}">Copy Jitsi</button>` : ""}
            </div>
          </div>
        `;
      }).join("");

      $("inspector-bookings").querySelectorAll("[data-booking-status]").forEach((sel) => {
        sel.addEventListener("change", () => updateBookingInline(sel.getAttribute("data-booking-status"), sel.value));
      });
      $("inspector-bookings").querySelectorAll("[data-copy-link]").forEach((btn) => {
        btn.addEventListener("click", () => copyToClipboard(btn.getAttribute("data-copy-link"), "Meeting link copied"));
      });
    }

    // 5. Enrolments (only show section if student is enrolled)
    const enrolments = data.enrolments || [];
    const enrSec = $("inspector-enrolments-section");
    enrSec.classList.toggle("hidden", enrolments.length === 0);
    if (enrolments.length) {
      $("inspector-enrolments").innerHTML = enrolments.map((enr) => `
        <div class="mini-card">
          <div class="mini-card-head">
            <span class="mono">${escapeHtml(enr.student_code)}</span>
            <span class="pill pill-bot">${escapeHtml(enr.status)}</span>
          </div>
          <div class="mini-card-meta">${escapeHtml(enr.course_name)} · ${escapeHtml(enr.batch_name || "")}</div>
          <div class="mini-card-meta">${escapeHtml(enr.schedule || "")}</div>
          <div class="mini-card-meta tabular">
            Fee due: <strong style="color:${enr.fee_due > 0 ? "var(--amber-text)" : "var(--emerald-text)"};">PKR ${formatNumber(enr.fee_due)}</strong>
          </div>
        </div>
      `).join("");
    }
  }

  async function updateLeadInline(leadId, patch) {
    try {
      await apiFetch(`/api/staff/leads/${encodeURIComponent(leadId)}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(patch),
      });
      showToast("Lead updated", Object.entries(patch).map(([k, v]) => `${k}: ${v}`).join(", "), "success");
      if (state.queue.selectedId) openConversation(state.queue.selectedId, { preserveScroll: true });
      loadConversations({ silent: true });
      if (state.activeView === "leads") loadLeads();
    } catch (err) {
      showToast("Lead update failed", err.message, "error");
    }
  }

  async function updateBookingInline(bookingId, status) {
    try {
      await apiFetch(`/api/staff/bookings/${encodeURIComponent(bookingId)}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ status }),
      });
      showToast("Demo booking updated", `Marked as ${formatReason(status)}`, "success");
      if (state.queue.selectedId) openConversation(state.queue.selectedId, { preserveScroll: true });
      if (state.activeView === "leads") loadBookings();
    } catch (err) {
      showToast("Booking update failed", err.message, "error");
    }
  }

  // -------------------- Composer Controls --------------------
  function setComposerMode(mode) {
    state.queue.composerMode = mode;
    const isPrivate = mode === "private";
    $("reply-form").classList.toggle("private-mode", isPrivate);
    $("mode-reply-btn").className = "mode-tab" + (!isPrivate ? " active-reply" : "");
    $("mode-private-btn").className = "mode-tab" + (isPrivate ? " active-private" : "");
    $("btn-send-reply").textContent = isPrivate ? "Add Private Note" : "Send Reply";
    $("btn-send-reply").className = `btn btn-sm ${isPrivate ? "btn-amber" : "btn-primary"}`;
    $("reply-textarea").placeholder = isPrivate
      ? "Write an internal note for your team (hidden from the student)..."
      : "Write a helpful reply to the student (English, Urdu, or Roman Urdu)...";

    if (state.queue.detail) {
      const ch = state.queue.detail.conversation.channel;
      const destPill = $("composer-channel-dest");
      if (isPrivate) {
        destPill.className = "pill pill-human";
        destPill.textContent = "Internal Note Only";
      } else if (ch === "whatsapp") {
        destPill.className = "pill pill-whatsapp";
        destPill.textContent = "Sends via WhatsApp";
      } else {
        destPill.className = "pill pill-web";
        destPill.textContent = "Sends to Website Live Chat";
      }
    }
  }

  function autoGrowTextarea(el) {
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 180)}px`;
  }

  function populateTemplates() {
    $("templates-list").innerHTML = CANNED_REPLIES.map((tpl, idx) => `
      <button type="button" class="template-item" data-tpl-idx="${idx}">
        <span class="template-item-title">${escapeHtml(tpl.title)}</span>
        <span class="template-item-text">${escapeHtml(tpl.text)}</span>
      </button>
    `).join("");

    $("templates-list").querySelectorAll(".template-item").forEach((btn) => {
      btn.addEventListener("click", () => {
        const tpl = CANNED_REPLIES[Number(btn.getAttribute("data-tpl-idx"))];
        const ta = $("reply-textarea");
        ta.value = ta.value ? `${ta.value.trimEnd()}\n${tpl.text}` : tpl.text;
        ta.dir = isRtl(ta.value) ? "rtl" : "ltr";
        autoGrowTextarea(ta);
        $("composer-char-count").textContent = `${ta.value.length} / 4000`;
        $("templates-popover").classList.add("hidden");
        ta.focus();
      });
    });
  }

  async function submitReply(e) {
    if (e) e.preventDefault();
    if (!state.queue.selectedId || !state.staff.can_write) return;
    const ta = $("reply-textarea");
    const text = ta.value.trim();
    if (!text) return;

    const isPrivate = state.queue.composerMode === "private";
    const btn = $("btn-send-reply");
    btn.disabled = true;
    const origText = btn.textContent;
    btn.textContent = isPrivate ? "Saving..." : "Sending...";

    try {
      const res = await apiFetch(`/api/staff/conversations/${encodeURIComponent(state.queue.selectedId)}/reply`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message: text, is_private: isPrivate }),
      });

      ta.value = "";
      ta.dir = "ltr";
      autoGrowTextarea(ta);
      $("composer-char-count").textContent = "0 / 4000";

      if (!isPrivate && res.delivery && res.delivery.ok === false) {
        showToast(
          "Saved, but channel delivery failed",
          res.delivery.error || "Check WAHA WhatsApp connection.",
          "warn"
        );
      } else {
        showToast(isPrivate ? "Private note saved" : "Reply sent", "", "success");
      }

      if (isPrivate) setComposerMode("reply");
      await openConversation(state.queue.selectedId);
      await loadConversations({ silent: true });
    } catch (err) {
      showToast("Failed to send reply", err.message, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = origText;
    }
  }

  // -------------------- VIEW 2: ANALYTICS & CHARTS --------------------
  async function loadAnalytics({ silent = false } = {}) {
    const qs = state.analytics.days > 0 ? `?days=${state.analytics.days}` : "";
    try {
      const data = await apiFetch(`/api/analytics/summary${qs}`);
      state.analytics.data = data;
      renderAnalytics(data);
    } catch (err) {
      if (!silent) showToast("Failed to load analytics", err.message, "error");
    }
  }

  function renderAnalytics(d) {
    const f = d.funnel || {};
    const q = d.quality || {};
    const c = d.cost_tracking || {};
    const snap = d.queue_snapshot || {};
    const br = d.breakdowns || {};
    const ch = d.channels || { whatsapp: 0, web: 0 };

    // Sync sidebar badges from live snapshot
    const waitBadge = $("badge-waiting");
    const waiting = snap.human_waiting || 0;
    waitBadge.textContent = waiting > 99 ? "99+" : String(waiting);
    waitBadge.classList.toggle("hidden", waiting <= 0);

    const hotBadge = $("badge-hot-leads");
    const hotCnt = snap.hot_leads || 0;
    hotBadge.textContent = hotCnt > 99 ? "99+" : String(hotCnt);
    hotBadge.classList.toggle("hidden", hotCnt <= 0);

    // Subtitle
    const periodLabel = d.period_days ? `Last ${d.period_days} days` : "All time";
    $("analytics-subtitle").textContent = `${periodLabel} · Updated ${formatClockTime(d.generated_at) || "just now"} · 100% Zero-Cost Stack`;

    // Pending Handoffs Action Banner
    const banner = $("analytics-waiting-banner");
    if (waiting > 0 || (snap.open_tickets || 0) > 0) {
      banner.classList.remove("hidden");
      $("banner-waiting-title").textContent = waiting > 0
        ? `${waiting} referred student${waiting > 1 ? "s are" : " is"} waiting for a team reply right now`
        : `${snap.open_tickets} open support/handoff ticket${snap.open_tickets > 1 ? "s" : ""} need attention`;
      $("banner-waiting-sub").textContent = `${snap.human_total || 0} total team-owned chats · ${snap.open_tickets || 0} open tickets · ${snap.upcoming_demos || 0} upcoming demo bookings`;
    } else {
      banner.classList.add("hidden");
    }

    // 1. 6-Card KPI Strip
    $("kpi-grid").innerHTML = `
      <div class="kpi-card">
        <div class="kpi-top">
          <span class="kpi-label">Conversations</span>
          <span class="kpi-icon"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg></span>
        </div>
        <div class="kpi-value tabular">${formatNumber(f.conversations)}</div>
        <div class="kpi-sub">WA: ${formatNumber(ch.whatsapp)} · Web: ${formatNumber(ch.web)}</div>
      </div>

      <div class="kpi-card">
        <div class="kpi-top">
          <span class="kpi-label">AI Self-Serve Rate</span>
          <span class="kpi-icon emerald"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"/><polyline points="22 4 12 14.01 9 11.01"/></svg></span>
        </div>
        <div class="kpi-value tabular">${q.self_serve_rate_pct || 0}%</div>
        <div class="kpi-sub">${formatNumber((f.conversations || 0) - (q.handed_off_conversations || 0))} resolved by AI alone</div>
      </div>

      <div class="kpi-card">
        <div class="kpi-top">
          <span class="kpi-label">Referred to Team</span>
          <span class="kpi-icon amber"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M23 21v-2a4 4 0 0 0-3-3.87"/></svg></span>
        </div>
        <div class="kpi-value tabular">${formatNumber(q.handed_off_conversations)}</div>
        <div class="kpi-sub">
          <span>${q.handoff_rate_pct || 0}% handoff</span>
          ${waiting > 0 ? `<span class="pill pill-waiting">${waiting} waiting</span>` : ""}
        </div>
      </div>

      <div class="kpi-card">
        <div class="kpi-top">
          <span class="kpi-label">Leads Captured</span>
          <span class="kpi-icon indigo"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"/></svg></span>
        </div>
        <div class="kpi-value tabular">${formatNumber(f.leads)}</div>
        <div class="kpi-sub">${f.lead_conversion_pct || 0}% conv · ${formatNumber((br.leads_by_score && br.leads_by_score.hot) || 0)} hot</div>
      </div>

      <div class="kpi-card">
        <div class="kpi-top">
          <span class="kpi-label">Demos Booked</span>
          <span class="kpi-icon"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="4" width="18" height="18" rx="2"/><line x1="16" y1="2" x2="16" y2="6"/><line x1="8" y1="2" x2="8" y2="6"/><line x1="3" y1="10" x2="21" y2="10"/></svg></span>
        </div>
        <div class="kpi-value tabular">${formatNumber(f.demos_booked)}</div>
        <div class="kpi-sub">${f.attendance_pct || 0}% attended · ${formatNumber(snap.upcoming_demos)} upcoming</div>
      </div>

      <div class="kpi-card">
        <div class="kpi-top">
          <span class="kpi-label">Running Cost</span>
          <span class="kpi-icon emerald"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><line x1="12" y1="1" x2="12" y2="23"/><path d="M17 5H9.5a3.5 3.5 0 0 0 0 7h5a3.5 3.5 0 0 1 0 7H6"/></svg></span>
        </div>
        <div class="kpi-value emerald tabular">$${Number(c.total_cost_usd || 0).toFixed(2)}</div>
        <div class="kpi-sub">Quota: ${c.quota_utilization_pct || 0}% · Avg ${Math.round(q.avg_reply_latency_ms || 0)}ms</div>
      </div>
    `;

    // 2. Interactive Daily Activity Trend Chart
    renderTrendChart(d.timeseries || []);

    // 3. Visual Conversion Funnel
    renderFunnel(f);

    // 4. Channel Donut + Live Queue Breakdown
    renderChannelDonut(ch, snap);

    // 5. Handoff Reasons
    renderHandoffReasons(q.handoff_reasons || []);

    // 6. Course Demand & Lead Scores
    renderCourseDemand(br);

    // 7. Quota & Latency
    renderQuotaLatency(c, q);

    // 8. Provider Usage Table
    const providers = c.providers || [];
    $("provider-table").querySelector("tbody").innerHTML = providers.length
      ? providers.map((p) => `
          <tr>
            <td><strong>${escapeHtml(p.provider)}</strong></td>
            <td class="tabular">${formatNumber(p.replies)}</td>
            <td class="tabular">${formatNumber(p.input_tokens)}</td>
            <td class="tabular">${formatNumber(p.output_tokens)}</td>
            <td><span class="pill pill-bot tabular">$0.00</span></td>
          </tr>
        `).join("")
      : `<tr><td colspan="5" class="empty-cell">No AI replies recorded for this period yet.</td></tr>`;

    // 9. Unanswered Questions / Knowledge Gaps Table
    const unanswered = q.recent_unanswered || [];
    const canWrite = Boolean(state.staff.can_write);
    const tbody = $("unanswered-table").querySelector("tbody");
    tbody.innerHTML = unanswered.length
      ? unanswered.map((u, idx) => `
          <tr>
            <td>
              <div style="font-weight:600;">${escapeHtml(u.contact_name || "Student")}</div>
              <span class="pill ${u.channel === "whatsapp" ? "pill-whatsapp" : "pill-web"}" style="margin-top:2px;">
                ${escapeHtml(u.channel || "chat")}
              </span>
            </td>
            <td><span class="pill pill-human">${escapeHtml(formatReason(u.reason))}</span></td>
            <td style="max-width:380px;">${escapeHtml(u.summary || "No summary logged.")}</td>
            <td class="tabular" style="white-space:nowrap; color:var(--muted);">${escapeHtml(formatRelativeTime(u.created_at))}</td>
            <td style="text-align:right; white-space:nowrap;">
              <button type="button" class="btn btn-xs" data-open-conv="${escapeHtml(u.conversation_id)}">Open Chat</button>
              ${canWrite ? `<button type="button" class="btn btn-xs btn-soft-brand" data-kb-from-unanswered="${idx}" style="margin-left:4px;">+ Add to KB</button>` : ""}
            </td>
          </tr>
        `).join("")
      : `<tr><td colspan="5" class="empty-cell">No unanswered questions logged — your Knowledge Base is covering student queries well.</td></tr>`;

    tbody.querySelectorAll("[data-open-conv]").forEach((btn) => {
      btn.addEventListener("click", () => jumpToConversation(btn.getAttribute("data-open-conv")));
    });
    tbody.querySelectorAll("[data-kb-from-unanswered]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const item = unanswered[Number(btn.getAttribute("data-kb-from-unanswered"))];
        if (!item) return;
        openKbModal({
          title: `FAQ: ${formatReason(item.reason)}`,
          body: `Question context: ${item.summary || ""}\n\nOfficial Answer:\n`,
        });
      });
    });
  }

  function renderTrendChart(series) {
    const wrap = $("trend-chart-wrap");
    const legend = $("trend-chart-legend");
    if (!series.length) {
      wrap.innerHTML = `<div style="padding:40px; text-align:center; color:var(--muted);">No daily activity data yet.</div>`;
      legend.innerHTML = "";
      return;
    }

    const mode = state.analytics.trendMode;
    let s1 = { key: "conversations", label: "Conversations", color: "#0d7a6f" };
    let s2 = { key: "handoffs", label: "Referred to Team", color: "#d97706" };
    if (mode === "leads") {
      s1 = { key: "leads", label: "Leads Captured", color: "#4f46e5" };
      s2 = { key: "bookings", label: "Demos Booked", color: "#059669" };
    } else if (mode === "messages") {
      s1 = { key: "messages", label: "Messages Exchanged", color: "#0d7a6f" };
      s2 = null;
    }

    const W = 640;
    const H = 220;
    const padL = 36;
    const padR = 14;
    const padT = 16;
    const padB = 30;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;

    const maxVal = Math.max(
      4,
      ...series.map((d) => Math.max(d[s1.key] || 0, s2 ? (d[s2.key] || 0) : 0))
    );
    const yTicks = 4;
    const yStep = Math.ceil(maxVal / yTicks);
    const yMax = yStep * yTicks;

    const n = series.length;
    const xPos = (i) => padL + (n === 1 ? plotW / 2 : (i / (n - 1)) * plotW);
    const yPos = (v) => padT + plotH - ((v || 0) / yMax) * plotH;

    // Grid lines
    let gridSvg = "";
    for (let t = 0; t <= yTicks; t++) {
      const val = t * yStep;
      const y = yPos(val);
      gridSvg += `
        <line x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}" stroke="var(--border)" stroke-dasharray="${t === 0 ? "" : "3 3"}" />
        <text x="${padL - 8}" y="${y + 4}" text-anchor="end" fill="var(--muted)" font-size="10.5" class="tabular">${val}</text>
      `;
    }

    // Series 1 area & line
    const pts1 = series.map((d, i) => [xPos(i), yPos(d[s1.key])]);
    const line1 = pts1.map(([x, y], i) => `${i === 0 ? "M" : "L"}${x.toFixed(1)},${y.toFixed(1)}`).join(" ");
    const area1 = `${line1} L${pts1[pts1.length - 1][0].toFixed(1)},${(padT + plotH).toFixed(1)} L${pts1[0][0].toFixed(1)},${(padT + plotH).toFixed(1)} Z`;

    // Series 2 bars
    let barsSvg = "";
    if (s2) {
      const barW = Math.max(4, Math.min(18, (plotW / Math.max(n, 1)) * 0.42));
      barsSvg = series.map((d, i) => {
        const val = d[s2.key] || 0;
        if (!val) return "";
        const h = (val / yMax) * plotH;
        const x = xPos(i) - barW / 2;
        const y = padT + plotH - h;
        return `<rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${barW.toFixed(1)}" height="${h.toFixed(1)}" rx="3" fill="${s2.color}" opacity="0.82" />`;
      }).join("");
    }

    // Dots for series 1
    const dots1 = pts1.map(([x, y]) => `<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="3.2" fill="var(--surface)" stroke="${s1.color}" stroke-width="2" />`).join("");

    // X-axis labels (thin gracefully so never crowded)
    const labelEvery = Math.max(1, Math.ceil(n / 7));
    const xLabels = series.map((d, i) => {
      if (i % labelEvery !== 0 && i !== n - 1) return "";
      return `<text x="${xPos(i).toFixed(1)}" y="${H - 8}" text-anchor="middle" fill="var(--muted)" font-size="10.5">${escapeHtml(d.label)}</text>`;
    }).join("");

    // Hover columns
    const colW = plotW / Math.max(n, 1);
    const hitCols = series.map((d, i) => {
      const x = Math.max(padL, xPos(i) - colW / 2);
      return `<rect class="trend-hit" data-idx="${i}" x="${x.toFixed(1)}" y="${padT}" width="${colW.toFixed(1)}" height="${plotH}" fill="transparent" style="cursor:crosshair;" />`;
    }).join("");

    wrap.innerHTML = `
      <svg class="chart-svg" viewBox="0 0 ${W} ${H}" role="img" aria-label="Daily activity trend chart">
        <defs>
          <linearGradient id="trendGrad1" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stop-color="${s1.color}" stop-opacity="0.24" />
            <stop offset="100%" stop-color="${s1.color}" stop-opacity="0.01" />
          </linearGradient>
        </defs>
        ${gridSvg}
        ${barsSvg}
        <path d="${area1}" fill="url(#trendGrad1)" />
        <path d="${line1}" fill="none" stroke="${s1.color}" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" />
        <line id="trend-hover-line" x1="0" y1="${padT}" x2="0" y2="${padT + plotH}" stroke="var(--muted-light)" stroke-dasharray="3 3" opacity="0" />
        ${dots1}
        ${xLabels}
        ${hitCols}
      </svg>
      <div class="chart-tooltip hidden" id="trend-tooltip"></div>
    `;

    legend.innerHTML = `
      <span class="legend-item"><span class="legend-swatch" style="background:${s1.color};"></span>${escapeHtml(s1.label)}</span>
      ${s2 ? `<span class="legend-item"><span class="legend-swatch" style="background:${s2.color};"></span>${escapeHtml(s2.label)}</span>` : ""}
    `;

    const tooltip = $("trend-tooltip");
    const hoverLine = $("trend-hover-line");
    wrap.querySelectorAll(".trend-hit").forEach((rect) => {
      rect.addEventListener("mouseenter", () => {
        const idx = Number(rect.getAttribute("data-idx"));
        const pt = series[idx];
        const xSvg = xPos(idx);
        hoverLine.setAttribute("x1", xSvg);
        hoverLine.setAttribute("x2", xSvg);
        hoverLine.setAttribute("opacity", "1");

        tooltip.innerHTML = `
          <div class="chart-tooltip-date">${escapeHtml(pt.label)} (${escapeHtml(pt.date)})</div>
          <div class="chart-tooltip-row"><span>${escapeHtml(s1.label)}</span><strong class="tabular">${pt[s1.key]}</strong></div>
          ${s2 ? `<div class="chart-tooltip-row"><span>${escapeHtml(s2.label)}</span><strong class="tabular">${pt[s2.key]}</strong></div>` : ""}
        `;
        tooltip.classList.remove("hidden");

        const pctX = xSvg / W;
        const leftPx = pctX > 0.68 ? Math.max(8, wrap.clientWidth * pctX - 155) : Math.min(wrap.clientWidth - 155, wrap.clientWidth * pctX + 12);
        tooltip.style.left = `${leftPx}px`;
        tooltip.style.top = "12px";
      });
    });

    wrap.addEventListener("mouseleave", () => {
      hoverLine.setAttribute("opacity", "0");
      tooltip.classList.add("hidden");
    });
  }

  function renderFunnel(f) {
    const base = Math.max(1, f.conversations || 0);
    const steps = [
      { label: "Conversations Started", count: f.conversations || 0, pct: f.conversations ? 100 : 0, color: "#0d7a6f" },
      { label: "Leads Captured", count: f.leads || 0, pct: f.lead_conversion_pct || 0, color: "#0ea5e9" },
      { label: "Demo Classes Booked", count: f.demos_booked || 0, pct: f.demo_booking_pct || 0, color: "#4f46e5" },
      { label: "Demos Attended", count: f.attended || 0, pct: f.attendance_pct || 0, color: "#8b5cf6" },
      { label: "Students Enrolled", count: f.enrolled || 0, pct: f.enrolment_pct || 0, color: "#059669" },
    ];

    $("funnel-bars").innerHTML = steps.map((st) => {
      const widthPct = f.conversations ? Math.max(st.count > 0 ? 6 : 0, Math.round((st.count / base) * 100)) : 0;
      return `
        <div class="funnel-step">
          <div class="funnel-step-head">
            <span class="funnel-step-name">${escapeHtml(st.label)}</span>
            <span class="funnel-step-nums">
              <span class="funnel-step-count tabular">${formatNumber(st.count)}</span>
              <span class="funnel-step-pct tabular">${st.pct}%</span>
            </span>
          </div>
          <div class="funnel-track">
            <div class="funnel-fill" style="width:${widthPct}%; background:${st.color};"></div>
          </div>
        </div>
      `;
    }).join("");
  }

  function renderChannelDonut(ch, snap) {
    const wa = ch.whatsapp || 0;
    const web = ch.web || 0;
    const total = wa + web;
    const r = 50;
    const circ = 2 * Math.PI * r;
    const waLen = total ? (wa / total) * circ : 0;
    const webLen = total ? (web / total) * circ : 0;
    const waPct = total ? Math.round((wa / total) * 100) : 0;
    const webPct = total ? 100 - waPct : 0;

    $("channel-donut-body").innerHTML = `
      <div class="donut-wrap">
        <div class="donut-svg-box">
          <svg viewBox="0 0 130 130" width="136" height="136" aria-label="Channel split donut chart">
            <circle cx="65" cy="65" r="${r}" fill="none" stroke="var(--surface-subtle)" stroke-width="16" />
            ${total > 0 ? `
              <circle cx="65" cy="65" r="${r}" fill="none" stroke="#16a34a" stroke-width="16"
                stroke-dasharray="${waLen.toFixed(1)} ${circ.toFixed(1)}" transform="rotate(-90 65 65)" />
              <circle cx="65" cy="65" r="${r}" fill="none" stroke="#4f46e5" stroke-width="16"
                stroke-dasharray="${webLen.toFixed(1)} ${circ.toFixed(1)}"
                stroke-dashoffset="-${waLen.toFixed(1)}" transform="rotate(-90 65 65)" />
            ` : ""}
          </svg>
          <div class="donut-center">
            <span class="donut-total tabular">${formatNumber(total)}</span>
            <span class="donut-caption">Chats</span>
          </div>
        </div>

        <div class="donut-stats">
          <div class="donut-stat-row">
            <span class="legend-item"><span class="legend-swatch" style="background:#16a34a;"></span>WhatsApp</span>
            <strong class="tabular">${formatNumber(wa)} (${waPct}%)</strong>
          </div>
          <div class="donut-stat-row">
            <span class="legend-item"><span class="legend-swatch" style="background:#4f46e5;"></span>Website</span>
            <strong class="tabular">${formatNumber(web)} (${webPct}%)</strong>
          </div>
          <div style="border-top:1px solid var(--border); padding-top:10px; display:flex; gap:6px; flex-wrap:wrap;">
            <span class="pill pill-human tabular">Team: ${snap.human_total || 0}</span>
            <span class="pill pill-bot tabular">AI: ${snap.bot_active || 0}</span>
            <span class="pill pill-closed tabular">Done: ${snap.closed || 0}</span>
          </div>
        </div>
      </div>
    `;
  }

  function renderHandoffReasons(reasons) {
    const el = $("handoff-reasons-body");
    if (!reasons.length) {
      el.innerHTML = `<div style="color:var(--muted); font-size:0.84rem; padding:18px 0;">No human escalations recorded in this period.</div>`;
      return;
    }
    const maxCnt = Math.max(1, ...reasons.map((r) => r.count || 0));
    el.innerHTML = `<div class="bar-list">${reasons.map((r) => {
      const pct = Math.max(8, Math.round((r.count / maxCnt) * 100));
      return `
        <div class="bar-row">
          <div class="bar-row-head">
            <span class="bar-row-label" title="${escapeHtml(r.reason)}">${escapeHtml(formatReason(r.reason))}</span>
            <span class="bar-row-val tabular">${formatNumber(r.count)}</span>
          </div>
          <div class="bar-track">
            <div class="bar-fill" style="width:${pct}%; background:var(--amber);"></div>
          </div>
        </div>
      `;
    }).join("")}</div>`;
  }

  function renderCourseDemand(br) {
    const el = $("course-demand-body");
    const courses = Object.entries(br.leads_by_course || {}).sort((a, b) => b[1] - a[1]).slice(0, 5);
    const scores = br.leads_by_score || { hot: 0, warm: 0, cold: 0 };

    const scoreRow = `
      <div style="display:flex; gap:6px; flex-wrap:wrap; margin-bottom:14px;">
        <span class="pill pill-hot tabular">Hot: ${formatNumber(scores.hot)}</span>
        <span class="pill pill-warm tabular">Warm: ${formatNumber(scores.warm)}</span>
        <span class="pill pill-cold tabular">Cold: ${formatNumber(scores.cold)}</span>
      </div>
    `;

    if (!courses.length) {
      el.innerHTML = scoreRow + `<div style="color:var(--muted); font-size:0.84rem;">No course-specific leads captured yet.</div>`;
      return;
    }
    const maxCnt = Math.max(1, ...courses.map(([, cnt]) => cnt));
    el.innerHTML = scoreRow + `<div class="bar-list">${courses.map(([name, cnt]) => {
      const pct = Math.max(8, Math.round((cnt / maxCnt) * 100));
      return `
        <div class="bar-row">
          <div class="bar-row-head">
            <span class="bar-row-label" title="${escapeHtml(name)}">${escapeHtml(name)}</span>
            <span class="bar-row-val tabular">${formatNumber(cnt)}</span>
          </div>
          <div class="bar-track">
            <div class="bar-fill" style="width:${pct}%; background:var(--indigo);"></div>
          </div>
        </div>
      `;
    }).join("")}</div>`;
  }

  function renderQuotaLatency(c, q) {
    const pct = Math.min(100, Number(c.quota_utilization_pct || 0));
    const fillCls = pct >= 90 ? "danger" : pct >= 70 ? "warn" : "";
    const lp = q.latency_percentiles || { avg_ms: q.avg_reply_latency_ms || 0, p50_ms: 0, p95_ms: 0, max_ms: 0 };

    $("quota-latency-body").innerHTML = `
      <div style="display:flex; justify-content:space-between; align-items:baseline; gap:8px;">
        <span style="font-size:0.84rem; font-weight:600;">Daily Free-Tier LLM Calls</span>
        <span class="tabular" style="font-weight:800;">${formatNumber(c.calls_today)} / ${formatNumber(c.daily_free_tier_limit)} <span style="color:var(--muted); font-weight:600;">(${pct}%)</span></span>
      </div>
      <div class="quota-meter">
        <div class="quota-fill ${fillCls}" style="width:${pct}%;"></div>
      </div>
      <div style="display:flex; justify-content:space-between; font-size:0.76rem; color:var(--muted); flex-wrap:wrap; gap:6px;">
        <span>Total AI replies: <strong class="tabular" style="color:var(--text);">${formatNumber(c.total_ai_replies)}</strong></span>
        <span>Tokens: <strong class="tabular" style="color:var(--text);">${formatNumber((c.total_input_tokens || 0) + (c.total_output_tokens || 0))}</strong></span>
      </div>

      <div class="metric-strip">
        <div class="metric-tile">
          <div class="metric-tile-label">Avg Latency</div>
          <div class="metric-tile-val tabular">${Math.round(lp.avg_ms || 0)}ms</div>
        </div>
        <div class="metric-tile">
          <div class="metric-tile-label">P50 Median</div>
          <div class="metric-tile-val tabular">${Math.round(lp.p50_ms || 0)}ms</div>
        </div>
        <div class="metric-tile">
          <div class="metric-tile-label">P95 Speed</div>
          <div class="metric-tile-val tabular">${Math.round(lp.p95_ms || 0)}ms</div>
        </div>
        <div class="metric-tile">
          <div class="metric-tile-label">Peak Latency</div>
          <div class="metric-tile-val tabular">${Math.round(lp.max_ms || 0)}ms</div>
        </div>
      </div>
    `;
  }

  // -------------------- VIEW 3: LEADS, BOOKINGS & KB --------------------
  function setCrmSubtab(tab) {
    state.crm.subtab = tab;
    $("crm-subtabs").querySelectorAll("button").forEach((b) => {
      b.classList.toggle("active", b.getAttribute("data-subtab") === tab);
    });
    ["leads", "bookings", "kb"].forEach((t) => {
      $(`subtab-${t}`).classList.toggle("hidden", t !== tab);
    });
    loadActiveCrmSubtab();
  }

  function loadActiveCrmSubtab() {
    if (state.crm.subtab === "leads") loadLeads();
    else if (state.crm.subtab === "bookings") loadBookings();
    else loadKbDocs();
  }

  async function loadLeads() {
    const params = new URLSearchParams();
    const q = $("leads-search").value.trim();
    const score = $("leads-score-filter").value;
    const stage = $("leads-stage-filter").value;
    if (q) params.set("q", q);
    if (score !== "all") params.set("score", score);
    if (stage !== "all") params.set("stage", stage);

    try {
      const data = await apiFetch(`/api/staff/leads?${params.toString()}`);
      state.crm.leads = data.leads || [];
      $("leads-total-pill").textContent = `${state.crm.leads.length} lead${state.crm.leads.length === 1 ? "" : "s"}`;
      const canWrite = Boolean(state.staff.can_write);

      const tbody = $("leads-table").querySelector("tbody");
      tbody.innerHTML = state.crm.leads.length
        ? state.crm.leads.map((ld) => `
            <tr>
              <td>
                <div style="font-weight:700;">${escapeHtml(ld.contact_name)}</div>
                <div class="mono" style="font-size:0.75rem; color:var(--muted);">${escapeHtml(ld.phone_e164 || "No phone")}</div>
              </td>
              <td>
                <div style="font-weight:600;">${escapeHtml(ld.course_name || "General Inquiry")}</div>
                <div style="font-size:0.74rem; color:var(--muted);">${escapeHtml(ld.course_code || "")}</div>
              </td>
              <td>
                ${canWrite ? `
                  <select class="select" data-crm-lead-score="${escapeHtml(ld.id)}" style="padding:4px 8px; font-size:0.77rem;">
                    ${["hot", "warm", "cold"].map((sc) => `<option value="${sc}" ${ld.score === sc ? "selected" : ""}>${sc.toUpperCase()}</option>`).join("")}
                  </select>
                ` : `<span class="pill pill-${escapeHtml(ld.score)}">${escapeHtml(ld.score.toUpperCase())}</span>`}
              </td>
              <td>
                ${canWrite ? `
                  <select class="select" data-crm-lead-stage="${escapeHtml(ld.id)}" style="padding:4px 8px; font-size:0.77rem;">
                    ${["new", "qualified", "demo_booked", "attended", "enrolled", "lost"].map((st) => `<option value="${st}" ${ld.stage === st ? "selected" : ""}>${formatReason(st)}</option>`).join("")}
                  </select>
                ` : `<span class="pill pill-brand">${escapeHtml(formatReason(ld.stage))}</span>`}
              </td>
              <td style="font-size:0.78rem; color:var(--muted);">
                ${[ld.city, ld.education_level, ld.preferred_time, ld.source ? `via ${ld.source}` : null].filter(Boolean).map(escapeHtml).join(" · ") || "—"}
              </td>
              <td class="tabular" style="white-space:nowrap; color:var(--muted);">${escapeHtml(formatRelativeTime(ld.updated_at || ld.created_at))}</td>
              <td style="text-align:right;">
                ${ld.conversation_id ? `<button type="button" class="btn btn-xs" data-open-conv="${escapeHtml(ld.conversation_id)}">Open Chat</button>` : `<span style="color:var(--muted);">—</span>`}
              </td>
            </tr>
          `).join("")
        : `<tr><td colspan="7" class="empty-cell">No leads match these filters.</td></tr>`;

      tbody.querySelectorAll("[data-open-conv]").forEach((b) => {
        b.addEventListener("click", () => jumpToConversation(b.getAttribute("data-open-conv")));
      });
      tbody.querySelectorAll("[data-crm-lead-stage]").forEach((s) => {
        s.addEventListener("change", () => updateLeadInline(s.getAttribute("data-crm-lead-stage"), { stage: s.value }));
      });
      tbody.querySelectorAll("[data-crm-lead-score]").forEach((s) => {
        s.addEventListener("change", () => updateLeadInline(s.getAttribute("data-crm-lead-score"), { score: s.value }));
      });
    } catch (err) {
      showToast("Failed to load leads", err.message, "error");
    }
  }

  async function loadBookings() {
    const params = new URLSearchParams();
    const st = $("bookings-status-filter").value;
    if (st !== "all") params.set("status", st);
    if ($("bookings-upcoming-only").checked) params.set("upcoming_only", "true");

    try {
      const data = await apiFetch(`/api/staff/bookings?${params.toString()}`);
      state.crm.bookings = data.bookings || [];
      $("bookings-total-pill").textContent = `${state.crm.bookings.length} booking${state.crm.bookings.length === 1 ? "" : "s"}`;
      const canWrite = Boolean(state.staff.can_write);

      const tbody = $("bookings-table").querySelector("tbody");
      tbody.innerHTML = state.crm.bookings.length
        ? state.crm.bookings.map((bk) => {
            const link = safeUrl(bk.meet_link);
            return `
              <tr>
                <td>
                  <div style="font-weight:700;">${escapeHtml(bk.attendee_name)}</div>
                  <div class="mono" style="font-size:0.75rem; color:var(--muted);">${escapeHtml(bk.phone_e164 || "No phone")}</div>
                </td>
                <td><strong>${escapeHtml(bk.course_name)}</strong></td>
                <td class="tabular" style="white-space:nowrap;">${escapeHtml(bk.starts_at_pkt)}</td>
                <td>
                  ${canWrite ? `
                    <select class="select" data-crm-bk-status="${escapeHtml(bk.id)}" style="padding:4px 8px; font-size:0.77rem;">
                      ${["confirmed", "attended", "no_show", "cancelled"].map((s) => `<option value="${s}" ${bk.status === s ? "selected" : ""}>${formatReason(s)}</option>`).join("")}
                    </select>
                  ` : `<span class="pill pill-brand">${escapeHtml(formatReason(bk.status))}</span>`}
                </td>
                <td>
                  ${link ? `<a href="${escapeHtml(link)}" target="_blank" rel="noopener noreferrer" style="font-weight:600;">Join Jitsi</a>` : escapeHtml(bk.campus_address || "On Campus")}
                </td>
                <td style="text-align:right;">
                  ${bk.conversation_id ? `<button type="button" class="btn btn-xs" data-open-conv="${escapeHtml(bk.conversation_id)}">Open Chat</button>` : "—"}
                </td>
              </tr>
            `;
          }).join("")
        : `<tr><td colspan="6" class="empty-cell">No demo bookings found.</td></tr>`;

      tbody.querySelectorAll("[data-open-conv]").forEach((b) => {
        b.addEventListener("click", () => jumpToConversation(b.getAttribute("data-open-conv")));
      });
      tbody.querySelectorAll("[data-crm-bk-status]").forEach((s) => {
        s.addEventListener("change", () => updateBookingInline(s.getAttribute("data-crm-bk-status"), s.value));
      });
    } catch (err) {
      showToast("Failed to load demo bookings", err.message, "error");
    }
  }

  async function loadKbDocs() {
    try {
      const data = await apiFetch("/api/staff/kb");
      state.crm.kbDocs = data.documents || [];
      const tbody = $("kb-table").querySelector("tbody");
      tbody.innerHTML = state.crm.kbDocs.length
        ? state.crm.kbDocs.map((doc) => `
            <tr>
              <td><strong>${escapeHtml(doc.title)}</strong></td>
              <td>${escapeHtml(doc.owner)}</td>
              <td class="tabular">v${doc.version}</td>
              <td><span class="pill ${doc.active ? "pill-bot" : "pill-closed"}">${doc.active ? "Active" : "Inactive"}</span></td>
              <td style="max-width:380px; color:var(--muted); font-size:0.8rem;">${escapeHtml((doc.body || "").slice(0, 140))}${(doc.body || "").length > 140 ? "..." : ""}</td>
            </tr>
          `).join("")
        : `<tr><td colspan="5" class="empty-cell">No Knowledge Base articles yet.</td></tr>`;
    } catch (err) {
      showToast("Failed to load Knowledge Base", err.message, "error");
    }
  }

  // -------------------- VIEW 4: ALERTS FEED --------------------
  async function loadAlerts() {
    try {
      const data = await apiFetch("/api/staff/alerts");
      state.alerts.items = data.alerts || [];
      renderAlerts();
    } catch (err) {
      showToast("Failed to load alerts", err.message, "error");
    }
  }

  function renderAlerts() {
    const el = $("alerts-list");
    const items = state.alerts.items;
    if (!items.length) {
      el.innerHTML = `
        <div class="card">
          <div class="card-body" style="text-align:center; padding:42px 20px; color:var(--muted);">
            <div style="font-weight:700; color:var(--text); margin-bottom:4px;">No recent alerts</div>
            <div>New handoffs, hot leads, and incoming student messages in team-owned chats will appear here live.</div>
          </div>
        </div>
      `;
      return;
    }

    el.innerHTML = items.map((a) => {
      const p = a.payload || {};
      const ev = a.event || "alert";
      const label = ev === "handoff" ? "Referred to Team" : ev === "hot_lead" ? "Hot Lead Captured" : "Student Message";
      const iconCls = ev === "handoff" ? "handoff" : ev === "hot_lead" ? "hot_lead" : "student_message";
      const desc = ev === "handoff"
        ? `${formatReason(p.reason)} — ${p.summary || ""}`
        : ev === "hot_lead"
          ? `${p.name || "Student"} · ${p.course_name || "Course"} (${p.stage || "qualified"})`
          : (p.body || "New message received");

      return `
        <div class="alert-item">
          <div class="alert-item-main">
            <div class="alert-icon ${iconCls}">
              <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="10"/><line x1="12" y1="8" x2="12" y2="12"/><line x1="12" y1="16" x2="12.01" y2="16"/></svg>
            </div>
            <div style="min-width:0;">
              <div style="display:flex; align-items:center; gap:8px; flex-wrap:wrap; margin-bottom:3px;">
                <strong>${escapeHtml(label)}</strong>
                ${p.channel ? `<span class="pill ${p.channel === "whatsapp" ? "pill-whatsapp" : "pill-web"}">${escapeHtml(p.channel)}</span>` : ""}
                <span class="tabular" style="font-size:0.75rem; color:var(--muted);">${escapeHtml(formatRelativeTime(a.created_at))}</span>
              </div>
              <div style="font-size:0.84rem; color:var(--text-secondary);">${escapeHtml(desc)}</div>
            </div>
          </div>
          ${p.conversation_id ? `<button type="button" class="btn btn-sm btn-soft-brand" data-open-conv="${escapeHtml(p.conversation_id)}">Open Chat</button>` : ""}
        </div>
      `;
    }).join("");

    el.querySelectorAll("[data-open-conv]").forEach((btn) => {
      btn.addEventListener("click", () => jumpToConversation(btn.getAttribute("data-open-conv")));
    });
  }

  // -------------------- Event Wiring --------------------
  function wireEvents() {
    // Sidebar nav
    document.querySelectorAll(".nav-item[data-view]").forEach((btn) => {
      btn.addEventListener("click", () => setView(btn.getAttribute("data-view")));
    });
    $("nav-add-kb").addEventListener("click", () => openKbModal());
    $("btn-analytics-add-kb").addEventListener("click", () => openKbModal());
    $("btn-crm-add-kb").addEventListener("click", () => openKbModal());

    // Mobile drawer
    $("btn-mobile-menu").addEventListener("click", openMobileSidebar);
    $("sidebar-backdrop").addEventListener("click", closeMobileSidebar);
    $("btn-mobile-refresh").addEventListener("click", () => setView(state.activeView, { pushHash: false }));
    $("btn-mobile-back").addEventListener("click", () => {
      $("inbox-workspace").classList.remove("mobile-thread-open");
    });

    // Logout
    $("btn-logout").addEventListener("click", async () => {
      try { await apiFetch("/api/staff/logout", { method: "POST" }); } catch (_) {}
      showToast("Signed out", "Session cleared. Close tab or re-authenticate if using Basic Auth.", "info");
      setTimeout(() => { window.location.href = "/"; }, 900);
    });

    // Queue filters & search
    document.querySelectorAll(".filter-tab[data-status]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.queue.status = btn.getAttribute("data-status");
        if (state.queue.status !== "human" && state.queue.status !== "all") {
          state.queue.needsReply = false;
        }
        syncQueueFilterUI();
        loadConversations();
      });
    });

    document.querySelectorAll(".chip[data-channel]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.queue.channel = btn.getAttribute("data-channel");
        syncQueueFilterUI();
        loadConversations();
      });
    });

    $("toggle-needs-reply").addEventListener("click", () => {
      state.queue.needsReply = !state.queue.needsReply;
      if (state.queue.needsReply) state.queue.status = "human";
      syncQueueFilterUI();
      loadConversations();
    });

    $("queue-search").addEventListener("input", (e) => {
      state.queue.search = e.target.value;
      $("queue-search-clear").classList.toggle("hidden", !state.queue.search);
      clearTimeout(state.searchDebounce);
      state.searchDebounce = setTimeout(() => loadConversations(), 220);
    });

    $("queue-search-clear").addEventListener("click", () => {
      state.queue.search = "";
      $("queue-search").value = "";
      $("queue-search-clear").classList.add("hidden");
      loadConversations();
    });

    $("btn-refresh-queue").addEventListener("click", () => {
      loadConversations();
      if (state.queue.selectedId) openConversation(state.queue.selectedId, { preserveScroll: true });
    });

    // Inspector toggle
    const inspectorEl = $("inspector-pane");
    if (!state.queue.inspectorOpen) inspectorEl.classList.add("collapsed");
    $("btn-toggle-inspector").addEventListener("click", () => {
      state.queue.inspectorOpen = !state.queue.inspectorOpen;
      inspectorEl.classList.toggle("collapsed", !state.queue.inspectorOpen);
    });
    $("btn-close-inspector").addEventListener("click", () => {
      state.queue.inspectorOpen = false;
      inspectorEl.classList.add("collapsed");
    });

    // Thread actions
    $("btn-takeover").addEventListener("click", async () => {
      if (!state.queue.selectedId) return;
      try {
        await apiFetch(`/api/staff/conversations/${encodeURIComponent(state.queue.selectedId)}/takeover`, { method: "POST" });
        showToast("Conversation assigned to team", "AI is now paused on this chat.", "success");
        await openConversation(state.queue.selectedId);
        await loadConversations({ silent: true });
      } catch (err) {
        showToast("Takeover failed", err.message, "error");
      }
    });

    $("btn-return-bot").addEventListener("click", async () => {
      if (!state.queue.selectedId) return;
      try {
        await apiFetch(`/api/staff/conversations/${encodeURIComponent(state.queue.selectedId)}/resolve`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ return_to_bot: true }),
        });
        showToast("Returned to AI assistant", "The AI will handle future messages on this thread.", "success");
        await openConversation(state.queue.selectedId);
        await loadConversations({ silent: true });
      } catch (err) {
        showToast("Action failed", err.message, "error");
      }
    });

    $("btn-resolve-open").addEventListener("click", () => {
      if (!state.queue.selectedId) return;
      $("resolve-note").value = "";
      $("resolve-tickets-chk").checked = true;
      openModal("modal-resolve");
      $("resolve-note").focus();
    });

    $("form-resolve").addEventListener("submit", async (e) => {
      e.preventDefault();
      if (!state.queue.selectedId) return;
      const btn = $("btn-confirm-resolve");
      btn.disabled = true;
      try {
        await apiFetch(`/api/staff/conversations/${encodeURIComponent(state.queue.selectedId)}/resolve`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            return_to_bot: false,
            note: $("resolve-note").value.trim() || null,
            resolve_tickets: $("resolve-tickets-chk").checked,
          }),
        });
        closeModal("modal-resolve");
        showToast("Conversation resolved", "Thread closed successfully.", "success");
        await openConversation(state.queue.selectedId);
        await loadConversations({ silent: true });
      } catch (err) {
        showToast("Could not resolve", err.message, "error");
      } finally {
        btn.disabled = false;
      }
    });

    $("btn-referral-add-kb").addEventListener("click", () => {
      const conv = state.queue.detail && state.queue.detail.conversation;
      if (!conv) return;
      openKbModal({
        title: `FAQ: ${formatReason(conv.handoff_reason)}`,
        body: `Escalation context: ${conv.handoff_summary || ""}\n\nOfficial Answer:\n`,
      });
    });

    // Composer
    $("mode-reply-btn").addEventListener("click", () => setComposerMode("reply"));
    $("mode-private-btn").addEventListener("click", () => setComposerMode("private"));

    const ta = $("reply-textarea");
    ta.addEventListener("input", () => {
      ta.dir = isRtl(ta.value) ? "rtl" : "ltr";
      autoGrowTextarea(ta);
      $("composer-char-count").textContent = `${ta.value.length} / 4000`;
    });
    ta.addEventListener("keydown", (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
        e.preventDefault();
        submitReply();
      }
    });
    $("reply-form").addEventListener("submit", submitReply);

    // Quick Templates Popover
    populateTemplates();
    $("btn-templates").addEventListener("click", (e) => {
      e.stopPropagation();
      $("templates-popover").classList.toggle("hidden");
    });
    document.addEventListener("click", (e) => {
      const pop = $("templates-popover");
      if (!pop.classList.contains("hidden") && !pop.contains(e.target) && e.target !== $("btn-templates")) {
        pop.classList.add("hidden");
      }
    });

    // Analytics controls
    $("range-selector").querySelectorAll("button").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.analytics.days = Number(btn.getAttribute("data-days") || 0);
        $("range-selector").querySelectorAll("button").forEach((b) => b.classList.toggle("active", b === btn));
        loadAnalytics();
      });
    });

    $("trend-metric-toggle").querySelectorAll("button").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.analytics.trendMode = btn.getAttribute("data-mode");
        $("trend-metric-toggle").querySelectorAll("button").forEach((b) => b.classList.toggle("active", b === btn));
        if (state.analytics.data) renderTrendChart(state.analytics.data.timeseries || []);
      });
    });

    $("btn-refresh-analytics").addEventListener("click", () => loadAnalytics());
    $("btn-banner-open-queue").addEventListener("click", () => {
      state.queue.status = "human";
      state.queue.needsReply = true;
      syncQueueFilterUI();
      setView("queue");
    });

    // CRM controls
    $("crm-subtabs").querySelectorAll("button").forEach((btn) => {
      btn.addEventListener("click", () => setCrmSubtab(btn.getAttribute("data-subtab")));
    });
    $("btn-refresh-crm").addEventListener("click", () => loadActiveCrmSubtab());
    $("leads-score-filter").addEventListener("change", () => loadLeads());
    $("leads-stage-filter").addEventListener("change", () => loadLeads());
    $("leads-search").addEventListener("input", () => {
      clearTimeout(state.searchDebounce);
      state.searchDebounce = setTimeout(() => loadLeads(), 220);
    });
    $("bookings-status-filter").addEventListener("change", () => loadBookings());
    $("bookings-upcoming-only").addEventListener("change", () => loadBookings());

    // Alerts
    $("btn-refresh-alerts").addEventListener("click", () => loadAlerts());

    // KB Quick-Add Form
    $("form-kb").addEventListener("submit", async (e) => {
      e.preventDefault();
      const btn = $("btn-submit-kb");
      btn.disabled = true;
      btn.textContent = "Indexing...";
      try {
        await apiFetch("/api/staff/kb", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            title: $("kb-title").value.trim(),
            owner: $("kb-owner").value.trim() || null,
            body: $("kb-body").value.trim(),
          }),
        });
        closeModal("modal-kb");
        showToast("Knowledge Base updated", "New article indexed for AI retrieval immediately.", "success");
        if (state.activeView === "leads" && state.crm.subtab === "kb") loadKbDocs();
      } catch (err) {
        showToast("Failed to publish KB article", err.message, "error");
      } finally {
        btn.disabled = false;
        btn.textContent = "Publish to Knowledge Base";
      }
    });

    // Modal close buttons & backdrop/Esc
    document.querySelectorAll("[data-close-modal]").forEach((btn) => {
      btn.addEventListener("click", () => closeModal(btn.getAttribute("data-close-modal")));
    });
    document.querySelectorAll(".modal-backdrop").forEach((bd) => {
      bd.addEventListener("click", (e) => {
        if (e.target === bd) bd.classList.add("hidden");
      });
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        document.querySelectorAll(".modal-backdrop:not(.hidden)").forEach((m) => m.classList.add("hidden"));
        $("templates-popover").classList.add("hidden");
      }
    });

    // Background polling fallback (paused when tab is hidden)
    state.pollTimer = setInterval(() => {
      if (document.hidden) return;
      if (state.activeView === "queue") {
        loadConversations({ silent: true });
        if (state.queue.selectedId) openConversation(state.queue.selectedId, { preserveScroll: true });
      } else if (state.activeView === "analytics") {
        loadAnalytics({ silent: true });
      }
    }, 12000);

    document.addEventListener("visibilitychange", () => {
      if (!document.hidden) {
        if (state.activeView === "queue") loadConversations({ silent: true });
        else if (state.activeView === "analytics") loadAnalytics({ silent: true });
      }
    });

    window.addEventListener("hashchange", () => {
      const nextView = window.location.hash.replace(/^#/, "");
      if (VIEW_TITLES[nextView] && nextView !== state.activeView) {
        setView(nextView, { pushHash: false });
      }
    });

    window.addEventListener("resize", () => {
      $("btn-mobile-back").classList.toggle("hidden", window.innerWidth > 960 || !state.queue.selectedId);
    });
  }

  // -------------------- Bootstrap --------------------
  async function boot() {
    initTheme();
    wireEvents();
    await loadStaffProfile();
    connectStaffWebSocket();

    // Respect hash route, or open Analytics on /dashboard and Team Queue on /staff
    const hashView = window.location.hash.replace(/^#/, "");
    const defaultView = VIEW_TITLES[hashView]
      ? hashView
      : (window.location.pathname === "/dashboard" ? "analytics" : "queue");
    setView(defaultView, { pushHash: false });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
