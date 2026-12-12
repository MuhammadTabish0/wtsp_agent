/**
 * ICL Technologies — Admissions & Student Support Operations Dashboard
 * Handles: Bento Analytics (Hero Barcode, Smooth Wave Chart, PKT Heatmap,
 * Self-Serve Ring, Funnel, Channel Donut), 3-Pane Team Queue, CRM, Live Sync,
 * and Website Demo Integration Snippets.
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
      username: "Admin",
      role: "viewer",
      can_write: false,
      institute_name: "ICL Technologies",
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
      composerMode: "reply",
      inspectorOpen: window.innerWidth > 1100,
    },
    analytics: {
      days: 0,
      trendMode: "conversations",
      data: null,
    },
    crm: {
      subtab: "leads",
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
    return /^https?:\/\//i.test(s) ? s : "";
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

  function smoothPath(pts) {
    if (!pts.length) return "";
    if (pts.length === 1) return `M${pts[0][0].toFixed(1)},${pts[0][1].toFixed(1)}`;
    let d = `M${pts[0][0].toFixed(1)},${pts[0][1].toFixed(1)}`;
    for (let i = 0; i < pts.length - 1; i++) {
      const p0 = pts[i === 0 ? 0 : i - 1];
      const p1 = pts[i];
      const p2 = pts[i + 1];
      const p3 = pts[i + 2 < pts.length ? i + 2 : pts.length - 1];
      const cp1x = p1[0] + (p2[0] - p0[0]) / 6;
      const cp1y = p1[1] + (p2[1] - p0[1]) / 6;
      const cp2x = p2[0] - (p3[0] - p1[0]) / 6;
      const cp2y = p2[1] - (p3[1] - p1[1]) / 6;
      d += ` C${cp1x.toFixed(1)},${cp1y.toFixed(1)} ${cp2x.toFixed(1)},${cp2y.toFixed(1)} ${p2[0].toFixed(1)},${p2[1].toFixed(1)}`;
    }
    return d;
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

  // -------------------- Toasts & Clipboard --------------------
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
        ${action ? `<button type="button" class="btn btn-xs btn-lime toast-action-btn">${escapeHtml(action.label)}</button>` : ""}
        <button type="button" class="btn btn-icon-sm btn-ghost toast-close-btn" style="color:#b9bdb1;" aria-label="Dismiss">&times;</button>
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
    setTimeout(() => { if (el.parentNode) el.remove(); }, action ? 8000 : 4500);
  }

  async function copyToClipboard(text, label = "Copied") {
    try {
      await navigator.clipboard.writeText(text);
      showToast(label, "", "success");
    } catch (_) {
      showToast("Copy manually from the code box", "", "warn");
    }
  }

  // -------------------- Theme (ICL Light / Obsidian Dark) --------------------
  function initTheme() {
    const saved = localStorage.getItem("icl_dashboard_theme");
    applyTheme(saved === "dark" ? "dark" : "light");
    $("btn-theme").addEventListener("click", () => {
      const next = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
      applyTheme(next);
      localStorage.setItem("icl_dashboard_theme", next);
      if (state.analytics.data && state.activeView === "analytics") {
        renderTrendChart(state.analytics.data.timeseries || []);
      }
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

  // -------------------- Navigation --------------------
  const VALID_VIEWS = new Set(["analytics", "queue", "leads", "alerts", "integrate"]);

  function setView(viewName, { pushHash = true } = {}) {
    if (!VALID_VIEWS.has(viewName)) viewName = "analytics";
    state.activeView = viewName;

    document.querySelectorAll(".nav-pill[data-view]").forEach((btn) => {
      btn.classList.toggle("active", btn.getAttribute("data-view") === viewName);
    });
    VALID_VIEWS.forEach((v) => {
      const pane = $(`view-${v}`);
      if (pane) pane.classList.toggle("hidden", v !== viewName);
    });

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
    } else if (viewName === "integrate") {
      populateIntegrationSnippets();
    }
  }

  function jumpToConversation(convId) {
    if (!convId) return;
    setView("queue");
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
      $("brand-institute").textContent = me.institute_name || "ICL Technologies";
      $("brand-assistant").textContent = `${me.assistant_name || "AI"} · Live Agent`;
      $("staff-avatar").textContent = initials(me.username);
      $("staff-username").textContent = me.username;
      $("greeting-username").textContent = me.username.charAt(0).toUpperCase() + me.username.slice(1);
      $("staff-role").textContent = me.can_write ? `${me.role}` : `${me.role} (read-only)`;

      if (!me.can_write) {
        $("btn-hero-add-kb").classList.add("hidden");
        $("btn-analytics-add-kb").classList.add("hidden");
        $("btn-crm-add-kb").classList.add("hidden");
      }
    } catch (err) {
      showToast("Session check failed", err.message, "error");
    }
  }

  // -------------------- WebSocket Live Sync --------------------
  function setLiveStatus(mode, text) {
    $("live-dot").className = "live-dot" + (mode === "live" ? "" : " polling");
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
        setLiveStatus("live", "Live");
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

      ws.onerror = () => setLiveStatus("polling", "Auto-sync");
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
        showToast("New message in assigned chat", (alert.payload.body || "").slice(0, 100), "info", action);
      } else if (alert.event === "hot_lead") {
        showToast(
          "Hot admissions lead captured",
          `${alert.payload.name || "Student"} · ${alert.payload.course_name || "Course inquiry"}`,
          "success",
          action
        );
      }

      loadConversations({ silent: true });
      if (convId && convId === state.queue.selectedId) {
        openConversation(convId, { preserveScroll: true });
      }
      if (state.activeView === "analytics") loadAnalytics({ silent: true });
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

  // -------------------- VIEW 1: ANALYTICS BENTO DASHBOARD --------------------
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

    // Topbar badges
    const waitBadge = $("badge-waiting");
    const waiting = snap.human_waiting || 0;
    waitBadge.textContent = waiting > 99 ? "99+" : String(waiting);
    waitBadge.classList.toggle("hidden", waiting <= 0);

    const hotBadge = $("badge-hot-leads");
    const hotCnt = snap.hot_leads || 0;
    hotBadge.textContent = hotCnt > 99 ? "99+" : String(hotCnt);
    hotBadge.classList.toggle("hidden", hotCnt <= 0);

    const periodLabel = d.period_days ? `Last ${d.period_days} days` : "All time";
    $("analytics-subtitle").textContent = `${periodLabel} · Updated ${formatClockTime(d.generated_at) || "just now"} · ${formatNumber(c.total_ai_replies)} AI replies at $0.00`;

    // Pending Referrals Banner
    const banner = $("analytics-waiting-banner");
    if (waiting > 0 || (snap.open_tickets || 0) > 0) {
      banner.classList.remove("hidden");
      $("banner-waiting-title").textContent = waiting > 0
        ? `${waiting} referred student${waiting > 1 ? "s are" : " is"} waiting for a team reply right now`
        : `${snap.open_tickets} open support ticket${snap.open_tickets > 1 ? "s" : ""} need review`;
      $("banner-waiting-sub").textContent = `${snap.human_total || 0} team-owned chats · ${snap.open_tickets || 0} open tickets · ${snap.upcoming_demos || 0} upcoming demo classes`;
    } else {
      banner.classList.add("hidden");
    }

    // HERO BAND (Reference Image 1 inspired)
    const totalConvs = f.conversations || 0;
    const handedOff = q.handed_off_conversations || 0;
    const aiResolved = Math.max(0, totalConvs - handedOff);
    const selfServePct = q.self_serve_rate_pct || 0;

    $("hero-conv-total").textContent = formatNumber(totalConvs);
    $("hero-selfserve-pill").textContent = `${selfServePct}% AI Self-Serve`;
    $("hero-subline").textContent = `WhatsApp: ${formatNumber(ch.whatsapp)} · Website: ${formatNumber(ch.web)} · Avg speed: ${Math.round(q.avg_reply_latency_ms || 0)}ms`;

    // Segmented Barcode Breakdown (Solid ICL Lime + Vertical Ticks)
    const seg1 = Math.max(2, aiResolved || 1);
    const seg2 = Math.max(2, f.leads || 1);
    const seg3 = Math.max(1.5, handedOff || 1);
    const makeTicks = (n) => Array.from({ length: n }, () => `<span class="barcode-tick"></span>`).join("");

    $("hero-barcode").innerHTML = `
      <div class="barcode-grid" style="--seg-1:${seg1}fr; --seg-2:${seg2}fr; --seg-3:${seg3}fr;">
        <div class="barcode-col">
          <div class="barcode-val tabular">${formatNumber(aiResolved)}</div>
          <div class="barcode-meta"><strong>${selfServePct}%</strong> AI Resolved</div>
          <div class="barcode-solid" title="${aiResolved} conversations handled automatically by AI"></div>
        </div>
        <div class="barcode-col">
          <div class="barcode-val tabular">${formatNumber(f.leads)} <span style="font-size:0.78rem; color:var(--muted); font-weight:600;">/ ${formatNumber(f.demos_booked)} demos</span></div>
          <div class="barcode-meta"><strong>${f.lead_conversion_pct || 0}%</strong> Leads Captured</div>
          <div class="barcode-ticks" title="${f.leads || 0} leads captured">${makeTicks(18)}</div>
        </div>
        <div class="barcode-col">
          <div class="barcode-val tabular">${formatNumber(handedOff)}</div>
          <div class="barcode-meta"><strong>${q.handoff_rate_pct || 0}%</strong> Referred to Team</div>
          <div class="barcode-ticks subtle" title="${handedOff} referred to team">${makeTicks(9)}</div>
        </div>
      </div>
      <div class="barcode-footer">
        <span>${d.timeseries && d.timeseries.length ? escapeHtml(d.timeseries[0].label) : "Start"}</span>
        <span class="pill pill-closed">Target: &lt; 25% handoff · &lt; 15s reply</span>
        <span>${d.timeseries && d.timeseries.length ? escapeHtml(d.timeseries[d.timeseries.length - 1].label) : "Today"}</span>
      </div>
    `;

    // Bento Row 1
    renderTrendChart(d.timeseries || []);
    renderHeatmap(d.activity_heatmap);
    renderRecentReferrals(d.recent_handoffs || []);

    // Bento Row 2
    renderSelfServeRing(selfServePct, aiResolved, totalConvs, waiting);
    renderFunnel(f);
    renderChannelDonut(ch, snap);
    renderCourseDemand(br);

    // Bento Row 3 & 4
    renderQuotaLatency(c, q);
    renderProvidersTable(c.providers || []);
    renderHandoffReasons(q.handoff_reasons || []);
    renderUnansweredTable(q.recent_unanswered || []);
  }

  function renderTrendChart(series) {
    const wrap = $("trend-chart-wrap");
    const legend = $("trend-chart-legend");
    if (!series.length) {
      wrap.innerHTML = `<div style="padding:48px 16px; text-align:center; color:var(--muted);">No daily activity recorded yet.</div>`;
      legend.innerHTML = "";
      return;
    }

    const isDark = document.documentElement.getAttribute("data-theme") === "dark";
    const limeStroke = isDark ? "#b8e36a" : "#659617";
    const secondaryStroke = isDark ? "#8f9387" : "#0e0f0c";

    const mode = state.analytics.trendMode;
    let s1 = { key: "conversations", label: "Conversations", color: limeStroke };
    let s2 = { key: "handoffs", label: "Team Referrals", color: secondaryStroke };
    if (mode === "leads") {
      s1 = { key: "leads", label: "Leads Captured", color: limeStroke };
      s2 = { key: "bookings", label: "Demos Booked", color: secondaryStroke };
    } else if (mode === "messages") {
      s1 = { key: "messages", label: "Messages", color: limeStroke };
      s2 = null;
    }

    const W = 440;
    const H = 205;
    const padL = 28;
    const padR = 12;
    const padT = 16;
    const padB = 28;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;

    const maxVal = Math.max(4, ...series.map((d) => Math.max(d[s1.key] || 0, s2 ? (d[s2.key] || 0) : 0)));
    const yTicks = 4;
    const yStep = Math.ceil(maxVal / yTicks);
    const yMax = yStep * yTicks;

    const n = series.length;
    const xPos = (i) => padL + (n === 1 ? plotW / 2 : (i / (n - 1)) * plotW);
    const yPos = (v) => padT + plotH - ((v || 0) / yMax) * plotH;

    let gridSvg = "";
    for (let t = 0; t <= yTicks; t++) {
      const val = t * yStep;
      const y = yPos(val);
      gridSvg += `
        <line x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}" stroke="var(--border)" stroke-dasharray="${t === 0 ? "" : "3 4"}" />
        <text x="${padL - 6}" y="${y + 3.5}" text-anchor="end" fill="var(--muted)" font-size="10" class="tabular">${val}</text>
      `;
    }

    const pts1 = series.map((d, i) => [xPos(i), yPos(d[s1.key])]);
    const line1 = smoothPath(pts1);
    const area1 = `${line1} L${pts1[pts1.length - 1][0].toFixed(1)},${(padT + plotH).toFixed(1)} L${pts1[0][0].toFixed(1)},${(padT + plotH).toFixed(1)} Z`;

    let line2Svg = "";
    if (s2) {
      const pts2 = series.map((d, i) => [xPos(i), yPos(d[s2.key])]);
      const line2 = smoothPath(pts2);
      line2Svg = `<path d="${line2}" fill="none" stroke="${s2.color}" stroke-width="1.8" stroke-dasharray="4 4" opacity="0.68" />`;
    }

    const labelEvery = Math.max(1, Math.ceil(n / 6));
    const xLabels = series.map((d, i) => {
      if (i % labelEvery !== 0 && i !== n - 1) return "";
      return `<text x="${xPos(i).toFixed(1)}" y="${H - 7}" text-anchor="middle" fill="var(--muted)" font-size="10">${escapeHtml(d.label)}</text>`;
    }).join("");

    const colW = plotW / Math.max(n, 1);
    const hitCols = series.map((d, i) => {
      const x = Math.max(padL, xPos(i) - colW / 2);
      return `<rect class="trend-hit" data-idx="${i}" x="${x.toFixed(1)}" y="${padT}" width="${colW.toFixed(1)}" height="${plotH}" fill="transparent" style="cursor:crosshair;" />`;
    }).join("");

    wrap.innerHTML = `
      <svg class="chart-svg" viewBox="0 0 ${W} ${H}" role="img" aria-label="Daily activity wave chart">
        <defs>
          <linearGradient id="iclWaveGrad" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stop-color="${s1.color}" stop-opacity="0.34" />
            <stop offset="100%" stop-color="${s1.color}" stop-opacity="0.01" />
          </linearGradient>
        </defs>
        ${gridSvg}
        <path d="${area1}" fill="url(#iclWaveGrad)" />
        ${line2Svg}
        <path d="${line1}" fill="none" stroke="${s1.color}" stroke-width="2.5" stroke-linecap="round" />
        <line id="trend-hover-line" x1="0" y1="${padT}" x2="0" y2="${padT + plotH}" stroke="var(--muted-light)" stroke-dasharray="3 3" opacity="0" />
        <circle id="trend-hover-dot" cx="0" cy="0" r="4.5" fill="var(--surface)" stroke="${s1.color}" stroke-width="2.5" opacity="0" />
        ${xLabels}
        ${hitCols}
      </svg>
      <div class="chart-tooltip hidden" id="trend-tooltip"></div>
    `;

    legend.innerHTML = `
      <span class="legend-item"><span class="legend-swatch" style="background:${s1.color};"></span>${escapeHtml(s1.label)}</span>
      ${s2 ? `<span class="legend-item"><span class="legend-swatch" style="background:${s2.color}; opacity:0.7;"></span>${escapeHtml(s2.label)}</span>` : ""}
    `;

    const tooltip = $("trend-tooltip");
    const hoverLine = $("trend-hover-line");
    const hoverDot = $("trend-hover-dot");

    wrap.querySelectorAll(".trend-hit").forEach((rect) => {
      rect.addEventListener("mouseenter", () => {
        const idx = Number(rect.getAttribute("data-idx"));
        const pt = series[idx];
        const xSvg = xPos(idx);
        const ySvg = yPos(pt[s1.key]);
        hoverLine.setAttribute("x1", xSvg);
        hoverLine.setAttribute("x2", xSvg);
        hoverLine.setAttribute("opacity", "1");
        hoverDot.setAttribute("cx", xSvg);
        hoverDot.setAttribute("cy", ySvg);
        hoverDot.setAttribute("opacity", "1");

        tooltip.innerHTML = `
          <div class="chart-tooltip-date">${escapeHtml(pt.label)}</div>
          <div class="chart-tooltip-row"><span>${escapeHtml(s1.label)}</span><strong class="tabular">${pt[s1.key]}</strong></div>
          ${s2 ? `<div class="chart-tooltip-row"><span>${escapeHtml(s2.label)}</span><strong class="tabular">${pt[s2.key]}</strong></div>` : ""}
        `;
        tooltip.classList.remove("hidden");
        const pctX = xSvg / W;
        const leftPx = pctX > 0.62 ? Math.max(6, wrap.clientWidth * pctX - 150) : Math.min(wrap.clientWidth - 150, wrap.clientWidth * pctX + 12);
        tooltip.style.left = `${leftPx}px`;
        tooltip.style.top = "10px";
      });
    });

    wrap.addEventListener("mouseleave", () => {
      hoverLine.setAttribute("opacity", "0");
      hoverDot.setAttribute("opacity", "0");
      tooltip.classList.add("hidden");
    });
  }

  function renderHeatmap(hm) {
    const el = $("heatmap-body");
    if (!hm || !hm.matrix) {
      el.innerHTML = `<div style="color:var(--muted); padding:28px 0; text-align:center;">No message timing data yet.</div>`;
      return;
    }
    const days = hm.days || ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
    const slots = hm.slots || ["9am", "12pm", "3pm", "6pm", "9pm", "Late"];
    const matrix = hm.matrix;
    const maxV = Math.max(1, hm.max || 0);

    let peakVal = 0;
    let peakLabel = "—";
    for (let r = 0; r < matrix.length; r++) {
      for (let c = 0; c < matrix[r].length; c++) {
        if (matrix[r][c] > peakVal) {
          peakVal = matrix[r][c];
          peakLabel = `${days[c]} ${slots[r]}`;
        }
      }
    }
    $("heatmap-peak-pill").textContent = peakVal > 0 ? `Peak: ${peakLabel}` : "No activity";

    const levelFor = (val) => {
      if (!val) return 0;
      const ratio = val / maxV;
      if (ratio >= 0.78) return 4;
      if (ratio >= 0.5) return 3;
      if (ratio >= 0.24) return 2;
      return 1;
    };

    const headerHtml = `<div class="heatmap-days"><span></span>${days.map((d) => `<span>${escapeHtml(d)}</span>`).join("")}</div>`;
    const rowsHtml = slots.map((slot, r) => `
      <div class="heatmap-row">
        <span class="heatmap-slot-label">${escapeHtml(slot)}</span>
        ${days.map((day, c) => {
          const v = (matrix[r] && matrix[r][c]) || 0;
          return `<div class="heatmap-cell" data-level="${levelFor(v)}" title="${escapeHtml(day)} · ${escapeHtml(slot)} PKT: ${v} message${v === 1 ? "" : "s"}"></div>`;
        }).join("")}
      </div>
    `).join("");

    el.innerHTML = `
      <div class="heatmap-wrap">
        ${headerHtml}
        ${rowsHtml}
        <div class="heatmap-legend">
          <span>Less</span>
          <span class="sw" style="background:var(--hm-0);"></span>
          <span class="sw" style="background:var(--hm-1);"></span>
          <span class="sw" style="background:var(--hm-2);"></span>
          <span class="sw" style="background:var(--hm-3);"></span>
          <span class="sw" style="background:var(--hm-4);"></span>
          <span>More</span>
        </div>
      </div>
    `;
  }

  function renderRecentReferrals(items) {
    const el = $("recent-referrals-body");
    if (!items.length) {
      el.innerHTML = `
        <div style="margin:auto; text-align:center; color:var(--muted); padding:28px 10px;">
          <div style="font-weight:700; color:var(--text); margin-bottom:4px;">All clear</div>
          <div style="font-size:0.82rem;">No conversations have been escalated to your team in this period.</div>
        </div>
      `;
      return;
    }

    el.innerHTML = `<div class="feed-list">${items.slice(0, 6).map((item) => {
      const dotColor = item.status === "human" ? "var(--coral)" : item.status === "bot" ? "var(--lime-deep)" : "var(--muted)";
      return `
        <div class="feed-row" data-open-conv="${escapeHtml(item.conversation_id)}" role="button" tabindex="0">
          <div style="min-width:0;">
            <div class="feed-name">${escapeHtml(item.contact_name)}</div>
            <div style="font-size:0.71rem; color:var(--muted);">${escapeHtml(item.channel === "whatsapp" ? "WhatsApp" : "Website")} · ${escapeHtml(item.status)}</div>
          </div>
          <span class="feed-cat" title="${escapeHtml(item.summary || item.reason)}">
            <span class="dot" style="background:${dotColor};"></span>
            ${escapeHtml(formatReason(item.reason))}
          </span>
          <div class="feed-right">
            <div class="feed-time tabular">${escapeHtml(formatRelativeTime(item.created_at))}</div>
          </div>
        </div>
      `;
    }).join("")}</div>`;

    el.querySelectorAll("[data-open-conv]").forEach((row) => {
      row.addEventListener("click", () => jumpToConversation(row.getAttribute("data-open-conv")));
    });
  }

  function renderSelfServeRing(pct, aiResolved, totalConvs, waiting) {
    const r = 64;
    const circ = 2 * Math.PI * r;
    const clamped = Math.max(0, Math.min(100, Number(pct || 0)));
    const dash = (clamped / 100) * circ;

    $("selfserve-ring-body").innerHTML = `
      <div class="ring-svg-wrap">
        <svg viewBox="0 0 160 160" width="162" height="162" aria-label="AI self-serve rate gauge">
          <circle cx="80" cy="80" r="${r}" fill="none" stroke="var(--surface-subtle)" stroke-width="14" />
          <circle cx="80" cy="80" r="${r}" fill="none" stroke="var(--lime)" stroke-width="14"
            stroke-linecap="round"
            stroke-dasharray="${dash.toFixed(1)} ${circ.toFixed(1)}"
            transform="rotate(-90 80 80)" />
        </svg>
        <div class="ring-center">
          <span class="ring-pct tabular">${Math.round(clamped)}%</span>
          <span class="ring-label">Self-Served</span>
        </div>
      </div>
      <div style="font-size:0.82rem; color:var(--muted); max-width:240px;">
        <strong style="color:var(--text);">${formatNumber(aiResolved)}</strong> of <strong style="color:var(--text);">${formatNumber(totalConvs)}</strong> conversations handled by AI without human intervention.
      </div>
      <button type="button" class="btn btn-primary btn-sm" id="btn-ring-review">
        ${waiting > 0 ? `Answer ${waiting} Waiting Chat${waiting > 1 ? "s" : ""}` : "Inspect Team Queue"}
      </button>
    `;

    $("btn-ring-review").addEventListener("click", () => {
      state.queue.status = waiting > 0 ? "human" : "all";
      state.queue.needsReply = waiting > 0;
      syncQueueFilterUI();
      setView("queue");
    });
  }

  function renderFunnel(f) {
    const base = Math.max(1, f.conversations || 0);
    const steps = [
      { label: "Conversations Started", count: f.conversations || 0, pct: f.conversations ? 100 : 0, color: "var(--dark)" },
      { label: "Leads Captured", count: f.leads || 0, pct: f.lead_conversion_pct || 0, color: "var(--lime)" },
      { label: "Demo Classes Booked", count: f.demos_booked || 0, pct: f.demo_booking_pct || 0, color: "#88c229" },
      { label: "Demos Attended", count: f.attended || 0, pct: f.attendance_pct || 0, color: "#4e7512" },
      { label: "Students Enrolled", count: f.enrolled || 0, pct: f.enrolment_pct || 0, color: "#15803d" },
    ];
    if (document.documentElement.getAttribute("data-theme") === "dark") {
      steps[0].color = "#f6f7f2";
    }

    $("funnel-bars").innerHTML = steps.map((st) => {
      const widthPct = f.conversations ? Math.max(st.count > 0 ? 7 : 0, Math.round((st.count / base) * 100)) : 0;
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
    const r = 52;
    const circ = 2 * Math.PI * r;
    const waLen = total ? (wa / total) * circ : 0;
    const webLen = total ? (web / total) * circ : 0;
    const waPct = total ? Math.round((wa / total) * 100) : 0;
    const webPct = total ? 100 - waPct : 0;

    $("channel-donut-body").innerHTML = `
      <div class="donut-wrap">
        <div class="donut-svg-box">
          <svg viewBox="0 0 136 136" width="140" height="140" aria-label="Channel split donut">
            <circle cx="68" cy="68" r="${r}" fill="none" stroke="var(--surface-subtle)" stroke-width="17" />
            ${total > 0 ? `
              <circle cx="68" cy="68" r="${r}" fill="none" stroke="#b8e36a" stroke-width="17"
                stroke-dasharray="${waLen.toFixed(1)} ${circ.toFixed(1)}" transform="rotate(-90 68 68)" />
              <circle cx="68" cy="68" r="${r}" fill="none" stroke="var(--text)" stroke-width="17"
                stroke-dasharray="${webLen.toFixed(1)} ${circ.toFixed(1)}"
                stroke-dashoffset="-${waLen.toFixed(1)}" transform="rotate(-90 68 68)" />
            ` : ""}
          </svg>
          <div class="donut-center">
            <span class="donut-total tabular">${formatNumber(total)}</span>
            <span class="donut-caption">Total</span>
          </div>
        </div>
        <div class="donut-stats">
          <div class="donut-stat-row">
            <span class="legend-item"><span class="legend-swatch" style="background:#b8e36a;"></span>WhatsApp</span>
            <strong class="tabular">${formatNumber(wa)} (${waPct}%)</strong>
          </div>
          <div class="donut-stat-row">
            <span class="legend-item"><span class="legend-swatch" style="background:var(--text);"></span>Website</span>
            <strong class="tabular">${formatNumber(web)} (${webPct}%)</strong>
          </div>
          <div style="display:flex; gap:5px; flex-wrap:wrap; margin-top:4px;">
            <span class="pill pill-human tabular">Team ${snap.human_total || 0}</span>
            <span class="pill pill-bot tabular">AI ${snap.bot_active || 0}</span>
            <span class="pill pill-closed tabular">Done ${snap.closed || 0}</span>
          </div>
        </div>
      </div>
    `;
  }

  function renderCourseDemand(br) {
    const el = $("course-demand-body");
    const courses = Object.entries(br.leads_by_course || {}).sort((a, b) => b[1] - a[1]).slice(0, 4);
    const scores = br.leads_by_score || { hot: 0, warm: 0, cold: 0 };

    const scoreRow = `
      <div style="display:flex; gap:6px; flex-wrap:wrap; margin-bottom:10px;">
        <span class="pill pill-hot tabular">Hot ${formatNumber(scores.hot)}</span>
        <span class="pill pill-warm tabular">Warm ${formatNumber(scores.warm)}</span>
        <span class="pill pill-cold tabular">Cold ${formatNumber(scores.cold)}</span>
      </div>
    `;
    if (!courses.length) {
      el.innerHTML = scoreRow + `<div style="color:var(--muted); font-size:0.8rem;">No course-specific leads captured yet.</div>`;
      return;
    }
    const maxCnt = Math.max(1, ...courses.map(([, cnt]) => cnt));
    el.innerHTML = scoreRow + `<div class="bar-list">${courses.map(([name, cnt]) => {
      const pct = Math.max(10, Math.round((cnt / maxCnt) * 100));
      return `
        <div class="bar-row">
          <div class="bar-row-head">
            <span class="bar-row-label" title="${escapeHtml(name)}">${escapeHtml(name)}</span>
            <span class="bar-row-val tabular">${formatNumber(cnt)}</span>
          </div>
          <div class="bar-track">
            <div class="bar-fill" style="width:${pct}%; background:var(--lime);"></div>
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
        <span>Tokens processed: <strong class="tabular" style="color:var(--text);">${formatNumber((c.total_input_tokens || 0) + (c.total_output_tokens || 0))}</strong></span>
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
          <div class="metric-tile-label">Peak</div>
          <div class="metric-tile-val tabular">${Math.round(lp.max_ms || 0)}ms</div>
        </div>
      </div>
    `;
  }

  function renderProvidersTable(providers) {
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
  }

  function renderHandoffReasons(reasons) {
    const el = $("handoff-reasons-body");
    if (!reasons.length) {
      el.innerHTML = `<div style="color:var(--muted); font-size:0.84rem; padding:24px 0;">No human referrals recorded in this period.</div>`;
      return;
    }
    const maxCnt = Math.max(1, ...reasons.map((r) => r.count || 0));
    el.innerHTML = `<div class="bar-list">${reasons.map((r) => {
      const pct = Math.max(10, Math.round((r.count / maxCnt) * 100));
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

  function renderUnansweredTable(unanswered) {
    const canWrite = Boolean(state.staff.can_write);
    const tbody = $("unanswered-table").querySelector("tbody");
    tbody.innerHTML = unanswered.length
      ? unanswered.map((u, idx) => `
          <tr>
            <td>
              <div style="font-weight:700;">${escapeHtml(u.contact_name || "Student")}</div>
              <span class="pill ${u.channel === "whatsapp" ? "pill-whatsapp" : "pill-web"}" style="margin-top:2px;">${escapeHtml(u.channel || "chat")}</span>
            </td>
            <td><span class="pill pill-human">${escapeHtml(formatReason(u.reason))}</span></td>
            <td style="max-width:340px;">${escapeHtml(u.summary || "No summary logged.")}</td>
            <td class="tabular" style="white-space:nowrap; color:var(--muted);">${escapeHtml(formatRelativeTime(u.created_at))}</td>
            <td style="text-align:right; white-space:nowrap;">
              <button type="button" class="btn btn-xs" data-open-conv="${escapeHtml(u.conversation_id)}">Open Chat</button>
              ${canWrite ? `<button type="button" class="btn btn-xs btn-soft-lime" data-kb-from-unanswered="${idx}" style="margin-left:4px;">+ Add to KB</button>` : ""}
            </td>
          </tr>
        `).join("")
      : `<tr><td colspan="5" class="empty-cell">No unanswered questions logged — your Knowledge Base is covering student queries cleanly.</td></tr>`;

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

  // -------------------- VIEW 2: TEAM QUEUE --------------------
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
        $("queue-list").innerHTML = `<div style="padding:20px; text-align:center; color:var(--coral-text);">${escapeHtml(err.message)}</div>`;
      }
    }
  }

  function updateQueueCounts() {
    const c = state.queue.counts;
    $("cnt-all").textContent = formatNumber(c.all);
    $("cnt-human").textContent = formatNumber(c.human);
    $("cnt-bot").textContent = formatNumber(c.bot);
    $("cnt-closed").textContent = formatNumber(c.closed);
    $("cnt-needs-reply").textContent = formatNumber(c.needs_reply);

    const waiting = c.needs_reply || 0;
    const badge = $("badge-waiting");
    badge.textContent = waiting > 99 ? "99+" : String(waiting);
    badge.classList.toggle("hidden", waiting <= 0);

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
          <div style="font-size:0.82rem;">No conversations match this filter.</div>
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
      if (c.lead_score === "hot") extraPills.push(`<span class="pill pill-hot">Hot Lead</span>`);
      if (c.open_tickets_count > 0) extraPills.push(`<span class="pill pill-open">${c.open_tickets_count} Ticket${c.open_tickets_count > 1 ? "s" : ""}</span>`);

      const preview = c.last_message || (c.handoff_summary ? `[Summary] ${c.handoff_summary}` : "No messages yet");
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
            <div class="conv-tags">${statusPill}${extraPills.join("")}</div>
            <div class="conv-preview${isRtl(preview) ? " rtl" : ""}">${escapeHtml(preview)}</div>
          </div>
        </div>
      `;
    }).join("");

    listEl.querySelectorAll(".conv-card").forEach((el) => {
      const id = el.getAttribute("data-id");
      el.addEventListener("click", () => openConversation(id));
      el.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") { e.preventDefault(); openConversation(id); }
      });
    });
  }

  async function openConversation(convId, { preserveScroll = false } = {}) {
    const isSame = state.queue.selectedId === convId;
    const prevDetail = isSame ? state.queue.detail : null;
    state.queue.selectedId = convId;

    document.querySelectorAll(".conv-card").forEach((el) => {
      el.classList.toggle("selected", el.getAttribute("data-id") === convId);
    });

    $("inbox-workspace").classList.add("mobile-thread-open");
    $("btn-mobile-back").classList.toggle("hidden", window.innerWidth > 900);

    try {
      const data = await apiFetch(`/api/staff/conversations/${encodeURIComponent(convId)}`);
      state.queue.detail = data;

      const prevSig = prevDetail
        ? `${prevDetail.conversation.status}|${prevDetail.messages.length}|${prevDetail.messages.length ? prevDetail.messages[prevDetail.messages.length - 1].id : 0}`
        : "";
      const nextSig = `${data.conversation.status}|${data.messages.length}|${data.messages.length ? data.messages[data.messages.length - 1].id : 0}`;
      if (!preserveScroll || prevSig !== nextSig) {
        renderThreadDetail(data, { preserveScroll });
      }

      const inspectorFocused = $("inspector-pane").contains(document.activeElement);
      const prevInsp = prevDetail ? JSON.stringify([prevDetail.contact, prevDetail.tickets, prevDetail.leads, prevDetail.bookings, prevDetail.enrolments]) : "";
      const nextInsp = JSON.stringify([data.contact, data.tickets, data.leads, data.bookings, data.enrolments]);
      if (!preserveScroll || (!inspectorFocused && prevInsp !== nextInsp)) {
        renderInspector(data);
      }
    } catch (err) {
      if (!preserveScroll) showToast("Failed to load conversation", err.message, "error");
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
    chPill.className = conv.channel === "whatsapp" ? "pill pill-whatsapp" : "pill pill-web";
    chPill.textContent = conv.channel === "whatsapp" ? "WhatsApp" : "Website Chat";

    const sub = [];
    if (contact.phone_e164) sub.push(`${contact.phone_e164} (${contact.phone_verified ? "Verified" : "Unverified"})`);
    else if (contact.wa_bsuid) sub.push(`WhatsApp ID: ${contact.wa_bsuid}`);
    else sub.push("Web visitor");
    if (contact.email) sub.push(contact.email);
    if (contact.opted_out) sub.push("OPTED OUT");
    $("detail-subtitle").textContent = sub.join(" · ");

    const canWrite = Boolean(state.staff.can_write);
    $("viewer-readonly-pill").classList.toggle("hidden", canWrite);
    $("btn-takeover").classList.toggle("hidden", !canWrite || conv.status === "human");
    $("btn-takeover").textContent = conv.status === "closed" ? "Reopen (Team)" : "Take Over (Pause AI)";
    $("btn-return-bot").classList.toggle("hidden", !canWrite || conv.status === "bot");
    $("btn-resolve-open").classList.toggle("hidden", !canWrite || conv.status === "closed");

    $("composer-wrap").classList.toggle("hidden", !canWrite);
    const destPill = $("composer-channel-dest");
    if (state.queue.composerMode === "private") {
      destPill.className = "pill pill-human";
      destPill.textContent = "Internal Note Only";
    } else if (conv.channel === "whatsapp") {
      destPill.className = "pill pill-whatsapp";
      destPill.textContent = "Sends via WhatsApp";
    } else {
      destPill.className = "pill pill-web";
      destPill.textContent = "Sends to Website Live Chat";
    }
    $("composer-optout-warn").classList.toggle("hidden", !contact.opted_out);

    const refCard = $("referral-card");
    if (conv.handoff_reason || conv.handoff_summary) {
      refCard.classList.remove("hidden");
      $("referral-reason-pill").textContent = formatReason(conv.handoff_reason);
      $("referral-summary-text").textContent = conv.handoff_summary || "No summary recorded.";
      $("btn-referral-add-kb").classList.toggle("hidden", !canWrite);
    } else {
      refCard.classList.add("hidden");
    }

    const threadEl = $("messages-scroll");
    const wasNearBottom = threadEl.scrollHeight - threadEl.scrollTop - threadEl.clientHeight < 80;
    const msgs = data.messages || [];

    if (!msgs.length) {
      threadEl.innerHTML = `<div style="margin:auto; color:var(--muted);">No messages yet.</div>`;
    } else {
      let lastDay = "";
      const html = [];
      for (const m of msgs) {
        const dayLabel = formatDateHeading(m.created_at);
        if (dayLabel && dayLabel !== lastDay) {
          lastDay = dayLabel;
          html.push(`<div class="date-divider">${escapeHtml(dayLabel)}</div>`);
        }

        const isSys = m.sender === "system" && !String(m.body || "").startsWith("[AI Handoff") && !String(m.body || "").startsWith("[Web Handoff");
        const rowCls = m.is_private
          ? (isSys ? "system" : "private")
          : (m.sender === "student" ? "student" : m.sender === "staff" ? "staff" : "ai");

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
            <div class="msg-bubble${isRtl(m.body) ? " rtl" : ""}">${escapeHtml(m.body)}</div>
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

    const profileRows = [
      ["Name", escapeHtml(c.full_name || "Student")],
      [
        "Phone",
        c.phone_e164
          ? `<span class="mono" style="font-size:0.76rem;">${escapeHtml(c.phone_e164)}</span> <span class="pill ${c.phone_verified ? "pill-bot" : "pill-closed"}">${c.phone_verified ? "Verified" : "Unverified"}</span>`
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
            : `<span class="pill pill-closed">Transactional</span>`,
      ],
    ];
    $("inspector-profile").innerHTML = profileRows.map(([k, v]) => `
      <div class="profile-row">
        <span class="profile-row-label">${k}</span>
        <span class="profile-row-val">${v}</span>
      </div>
    `).join("");

    // Tickets
    const tickets = data.tickets || [];
    $("inspector-tickets-count").textContent = String(tickets.length);
    $("inspector-tickets").innerHTML = tickets.length
      ? tickets.map((tk) => {
          const isOpen = tk.status === "open" || tk.status === "in_progress";
          return `
            <div class="mini-card">
              <div class="mini-card-head">
                <span>${escapeHtml(formatReason(tk.category))}</span>
                <span class="pill ${isOpen ? "pill-open" : "pill-resolved"}">${escapeHtml(tk.status)}</span>
              </div>
              <div class="mini-card-meta">${escapeHtml(tk.summary)}</div>
              <div class="inline-controls" style="justify-content:space-between;">
                <span class="mini-card-meta tabular">${escapeHtml(formatRelativeTime(tk.created_at))}</span>
                ${canWrite ? `<button type="button" class="btn btn-xs ${isOpen ? "btn-soft-lime" : ""}" data-ticket-toggle="${escapeHtml(tk.id)}" data-next-status="${isOpen ? "resolved" : "open"}">${isOpen ? "Mark Resolved" : "Reopen"}</button>` : ""}
              </div>
            </div>
          `;
        }).join("")
      : `<div class="mini-card-meta">No tickets raised for this chat.</div>`;

    $("inspector-tickets").querySelectorAll("[data-ticket-toggle]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await apiFetch(`/api/staff/tickets/${encodeURIComponent(btn.getAttribute("data-ticket-toggle"))}`, {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ status: btn.getAttribute("data-next-status") }),
          });
          showToast("Ticket updated", "", "success");
          await openConversation(state.queue.selectedId, { preserveScroll: true });
          loadConversations({ silent: true });
        } catch (err) {
          showToast("Ticket update failed", err.message, "error");
        }
      });
    });

    // Leads
    const leads = data.leads || [];
    $("inspector-leads-count").textContent = String(leads.length);
    $("inspector-leads").innerHTML = leads.length
      ? leads.map((ld) => `
          <div class="mini-card">
            <div class="mini-card-head">
              <span>${escapeHtml(ld.course_name || "General Inquiry")}</span>
              <span class="pill pill-${escapeHtml(ld.score || "cold")}">${escapeHtml((ld.score || "cold").toUpperCase())}</span>
            </div>
            <div class="mini-card-meta">${[ld.city, ld.education_level, ld.preferred_time, ld.source ? `via ${ld.source}` : null].filter(Boolean).map(escapeHtml).join(" · ") || "No extra details"}</div>
            ${canWrite ? `
              <div class="inline-controls">
                <select class="select" data-lead-stage="${escapeHtml(ld.id)}" aria-label="Lead stage">
                  ${["new", "qualified", "demo_booked", "attended", "enrolled", "lost"].map((st) => `<option value="${st}" ${ld.stage === st ? "selected" : ""}>${formatReason(st)}</option>`).join("")}
                </select>
                <select class="select" data-lead-score="${escapeHtml(ld.id)}" aria-label="Lead score" style="max-width:90px;">
                  ${["hot", "warm", "cold"].map((sc) => `<option value="${sc}" ${(ld.score || "cold") === sc ? "selected" : ""}>${sc.toUpperCase()}</option>`).join("")}
                </select>
              </div>
            ` : `<div class="mini-card-meta">Stage: <strong>${escapeHtml(formatReason(ld.stage))}</strong></div>`}
          </div>
        `).join("")
      : `<div class="mini-card-meta">No admissions lead captured yet.</div>`;

    $("inspector-leads").querySelectorAll("[data-lead-stage]").forEach((sel) => {
      sel.addEventListener("change", () => updateLeadInline(sel.getAttribute("data-lead-stage"), { stage: sel.value }));
    });
    $("inspector-leads").querySelectorAll("[data-lead-score]").forEach((sel) => {
      sel.addEventListener("change", () => updateLeadInline(sel.getAttribute("data-lead-score"), { score: sel.value }));
    });

    // Bookings
    const bookings = data.bookings || [];
    $("inspector-bookings-count").textContent = String(bookings.length);
    $("inspector-bookings").innerHTML = bookings.length
      ? bookings.map((bk) => {
          const link = safeUrl(bk.meet_link);
          return `
            <div class="mini-card">
              <div class="mini-card-head">
                <span>${escapeHtml(bk.course_name)}</span>
                <span class="pill ${bk.status === "attended" ? "pill-bot" : bk.status === "confirmed" ? "pill-lime" : "pill-closed"}">${escapeHtml(formatReason(bk.status))}</span>
              </div>
              <div class="mini-card-meta tabular">${escapeHtml(bk.starts_at_pkt)}</div>
              <div class="inline-controls">
                ${canWrite ? `
                  <select class="select" data-booking-status="${escapeHtml(bk.id)}" aria-label="Booking status">
                    ${["confirmed", "attended", "no_show", "cancelled"].map((st) => `<option value="${st}" ${bk.status === st ? "selected" : ""}>${formatReason(st)}</option>`).join("")}
                  </select>
                ` : ""}
                ${link ? `<button type="button" class="btn btn-xs" data-copy-link="${escapeHtml(link)}">Copy Jitsi</button>` : ""}
              </div>
            </div>
          `;
        }).join("")
      : `<div class="mini-card-meta">No demo classes booked yet.</div>`;

    $("inspector-bookings").querySelectorAll("[data-booking-status]").forEach((sel) => {
      sel.addEventListener("change", () => updateBookingInline(sel.getAttribute("data-booking-status"), sel.value));
    });
    $("inspector-bookings").querySelectorAll("[data-copy-link]").forEach((btn) => {
      btn.addEventListener("click", () => copyToClipboard(btn.getAttribute("data-copy-link"), "Meeting link copied"));
    });

    // Enrolments
    const enrolments = data.enrolments || [];
    $("inspector-enrolments-section").classList.toggle("hidden", enrolments.length === 0);
    if (enrolments.length) {
      $("inspector-enrolments").innerHTML = enrolments.map((enr) => `
        <div class="mini-card">
          <div class="mini-card-head">
            <span class="mono">${escapeHtml(enr.student_code)}</span>
            <span class="pill pill-bot">${escapeHtml(enr.status)}</span>
          </div>
          <div class="mini-card-meta">${escapeHtml(enr.course_name)} · ${escapeHtml(enr.batch_name || "")}</div>
          <div class="mini-card-meta">${escapeHtml(enr.schedule || "")}</div>
          <div class="mini-card-meta tabular">Fee due: <strong>PKR ${formatNumber(enr.fee_due)}</strong></div>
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
      showToast("Lead updated", "", "success");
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
      showToast("Demo booking updated", "", "success");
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
    const orig = btn.textContent;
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
        showToast("Saved, but channel delivery failed", res.delivery.error || "Check WAHA connection.", "warn");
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
      btn.textContent = orig;
    }
  }

  // -------------------- VIEW 3: CRM (LEADS / BOOKINGS / KB) --------------------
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
                <div class="mono" style="font-size:0.74rem; color:var(--muted);">${escapeHtml(ld.phone_e164 || "No phone")}</div>
              </td>
              <td>
                <div style="font-weight:600;">${escapeHtml(ld.course_name || "General Inquiry")}</div>
                <div style="font-size:0.73rem; color:var(--muted);">${escapeHtml(ld.course_code || "")}</div>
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
                ` : `<span class="pill pill-bot">${escapeHtml(formatReason(ld.stage))}</span>`}
              </td>
              <td style="font-size:0.78rem; color:var(--muted);">${[ld.city, ld.education_level, ld.preferred_time, ld.source ? `via ${ld.source}` : null].filter(Boolean).map(escapeHtml).join(" · ") || "—"}</td>
              <td class="tabular" style="white-space:nowrap; color:var(--muted);">${escapeHtml(formatRelativeTime(ld.updated_at || ld.created_at))}</td>
              <td style="text-align:right;">
                ${ld.conversation_id ? `<button type="button" class="btn btn-xs" data-open-conv="${escapeHtml(ld.conversation_id)}">Open Chat</button>` : "—"}
              </td>
            </tr>
          `).join("")
        : `<tr><td colspan="7" class="empty-cell">No leads match these filters.</td></tr>`;

      tbody.querySelectorAll("[data-open-conv]").forEach((b) => b.addEventListener("click", () => jumpToConversation(b.getAttribute("data-open-conv"))));
      tbody.querySelectorAll("[data-crm-lead-stage]").forEach((s) => s.addEventListener("change", () => updateLeadInline(s.getAttribute("data-crm-lead-stage"), { stage: s.value })));
      tbody.querySelectorAll("[data-crm-lead-score]").forEach((s) => s.addEventListener("change", () => updateLeadInline(s.getAttribute("data-crm-lead-score"), { score: s.value })));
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
                  <div class="mono" style="font-size:0.74rem; color:var(--muted);">${escapeHtml(bk.phone_e164 || "No phone")}</div>
                </td>
                <td><strong>${escapeHtml(bk.course_name)}</strong></td>
                <td class="tabular" style="white-space:nowrap;">${escapeHtml(bk.starts_at_pkt)}</td>
                <td>
                  ${canWrite ? `
                    <select class="select" data-crm-bk-status="${escapeHtml(bk.id)}" style="padding:4px 8px; font-size:0.77rem;">
                      ${["confirmed", "attended", "no_show", "cancelled"].map((s) => `<option value="${s}" ${bk.status === s ? "selected" : ""}>${formatReason(s)}</option>`).join("")}
                    </select>
                  ` : `<span class="pill pill-bot">${escapeHtml(formatReason(bk.status))}</span>`}
                </td>
                <td>${link ? `<a href="${escapeHtml(link)}" target="_blank" rel="noopener noreferrer" style="font-weight:700;">Join Jitsi</a>` : escapeHtml(bk.campus_address || "On Campus")}</td>
                <td style="text-align:right;">
                  ${bk.conversation_id ? `<button type="button" class="btn btn-xs" data-open-conv="${escapeHtml(bk.conversation_id)}">Open Chat</button>` : "—"}
                </td>
              </tr>
            `;
          }).join("")
        : `<tr><td colspan="6" class="empty-cell">No demo bookings found.</td></tr>`;

      tbody.querySelectorAll("[data-open-conv]").forEach((b) => b.addEventListener("click", () => jumpToConversation(b.getAttribute("data-open-conv"))));
      tbody.querySelectorAll("[data-crm-bk-status]").forEach((s) => s.addEventListener("change", () => updateBookingInline(s.getAttribute("data-crm-bk-status"), s.value)));
    } catch (err) {
      showToast("Failed to load bookings", err.message, "error");
    }
  }

  async function loadKbDocs() {
    try {
      const data = await apiFetch("/api/staff/kb");
      state.crm.kbDocs = data.documents || [];
      $("kb-table").querySelector("tbody").innerHTML = state.crm.kbDocs.length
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

  // -------------------- VIEW 4: ALERTS --------------------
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
      el.innerHTML = `<div class="card"><div class="card-body" style="text-align:center; padding:42px 20px; color:var(--muted);"><div style="font-weight:700; color:var(--text); margin-bottom:4px;">No recent alerts</div><div>New team referrals, hot leads, and incoming student messages appear here live.</div></div></div>`;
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
          ${p.conversation_id ? `<button type="button" class="btn btn-sm btn-soft-lime" data-open-conv="${escapeHtml(p.conversation_id)}">Open Chat</button>` : ""}
        </div>
      `;
    }).join("");

    el.querySelectorAll("[data-open-conv]").forEach((btn) => {
      btn.addEventListener("click", () => jumpToConversation(btn.getAttribute("data-open-conv")));
    });
  }

  // -------------------- VIEW 5: INTEGRATE DEMO SNIPPETS --------------------
  function populateIntegrationSnippets() {
    const base = window.location.origin;

    $("snippet-iframe").textContent = `<iframe
  src="${base}/embed/chat"
  title="ICL AI Admissions & Support Demo"
  style="width:100%; height:560px; border:1px solid #dcdfd3; border-radius:24px; background:#eef0e8;"
  allow="clipboard-write"
></iframe>`;

    $("snippet-script").textContent = `// In Next.js app/layout.tsx (next/script)
import Script from "next/script";

<Script
  src="${base}/static/widget.js"
  data-api-base="${base}"
  strategy="afterInteractive"
/>`;

    $("snippet-api").textContent = `const API = process.env.NEXT_PUBLIC_AGENT_API_URL || "${base}";

// 1. Start a live chat session
const { conversation_id, welcome_message, quick_replies } = await fetch(\`\${API}/api/chat/session\`, {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify({ preferred_language: "en", source: "icl-website-demo" }),
}).then((r) => r.json());

// 2. Send a message and receive the live AI reply
const { reply, status, handed_off } = await fetch(\`\${API}/api/chat/message\`, {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify({ conversation_id, message: "Python course fee?" }),
}).then((r) => r.json());

// 3. Connect WebSocket for live human team replies from /staff
const ws = new WebSocket(\`\${API.replace(/^http/, "ws")}/ws/chat/\${conversation_id}\`);
ws.onmessage = (ev) => console.log("Live event:", JSON.parse(ev.data));

// 4. Optional: 1-click "Talk to a person" button
await fetch(\`\${API}/api/chat/handoff\`, {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify({ conversation_id, reason: "website_demo_request" }),
});`;
  }

  // -------------------- Event Wiring --------------------
  function wireEvents() {
    document.querySelectorAll(".nav-pill[data-view]").forEach((btn) => {
      btn.addEventListener("click", () => setView(btn.getAttribute("data-view")));
    });

    $("btn-hero-open-queue").addEventListener("click", () => setView("queue"));
    $("btn-card-view-queue").addEventListener("click", () => {
      state.queue.status = "human";
      state.queue.needsReply = false;
      syncQueueFilterUI();
      setView("queue");
    });
    $("btn-hero-add-kb").addEventListener("click", () => openKbModal());
    $("btn-analytics-add-kb").addEventListener("click", () => openKbModal());
    $("btn-crm-add-kb").addEventListener("click", () => openKbModal());

    $("btn-logout").addEventListener("click", async () => {
      try { await apiFetch("/api/staff/logout", { method: "POST" }); } catch (_) {}
      showToast("Signed out", "Session cleared.", "info");
      setTimeout(() => { window.location.href = "/"; }, 800);
    });

    // Queue controls
    document.querySelectorAll(".filter-tab[data-status]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.queue.status = btn.getAttribute("data-status");
        if (state.queue.status !== "human" && state.queue.status !== "all") state.queue.needsReply = false;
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

    $("btn-mobile-back").addEventListener("click", () => {
      $("inbox-workspace").classList.remove("mobile-thread-open");
    });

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

    $("btn-takeover").addEventListener("click", async () => {
      if (!state.queue.selectedId) return;
      try {
        await apiFetch(`/api/staff/conversations/${encodeURIComponent(state.queue.selectedId)}/takeover`, { method: "POST" });
        showToast("Conversation assigned to team", "AI is now paused on this thread.", "success");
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
        showToast("Returned to AI assistant", "", "success");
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
        showToast("Conversation resolved", "", "success");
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
      if ((e.ctrlKey || e.metaKey) && e.key === "Enter") { e.preventDefault(); submitReply(); }
    });
    $("reply-form").addEventListener("submit", submitReply);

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
    $("crm-subtabs").querySelectorAll("button").forEach((btn) => btn.addEventListener("click", () => setCrmSubtab(btn.getAttribute("data-subtab"))));
    $("btn-refresh-crm").addEventListener("click", () => loadActiveCrmSubtab());
    $("leads-score-filter").addEventListener("change", () => loadLeads());
    $("leads-stage-filter").addEventListener("change", () => loadLeads());
    $("leads-search").addEventListener("input", () => {
      clearTimeout(state.searchDebounce);
      state.searchDebounce = setTimeout(() => loadLeads(), 220);
    });
    $("bookings-status-filter").addEventListener("change", () => loadBookings());
    $("bookings-upcoming-only").addEventListener("change", () => loadBookings());

    // Alerts & Integration Copy buttons
    $("btn-refresh-alerts").addEventListener("click", () => loadAlerts());
    $("btn-copy-iframe").addEventListener("click", () => copyToClipboard($("snippet-iframe").textContent, "Iframe snippet copied"));
    $("btn-copy-script").addEventListener("click", () => copyToClipboard($("snippet-script").textContent, "Widget script copied"));
    $("btn-copy-api").addEventListener("click", () => copyToClipboard($("snippet-api").textContent, "API example copied"));

    // KB Form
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
        showToast("Knowledge Base updated", "Indexed immediately for AI retrieval.", "success");
        if (state.activeView === "leads" && state.crm.subtab === "kb") loadKbDocs();
      } catch (err) {
        showToast("Failed to publish KB article", err.message, "error");
      } finally {
        btn.disabled = false;
        btn.textContent = "Publish to Knowledge Base";
      }
    });

    // Modals & Global listeners
    document.querySelectorAll("[data-close-modal]").forEach((btn) => {
      btn.addEventListener("click", () => closeModal(btn.getAttribute("data-close-modal")));
    });
    document.querySelectorAll(".modal-backdrop").forEach((bd) => {
      bd.addEventListener("click", (e) => { if (e.target === bd) bd.classList.add("hidden"); });
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        document.querySelectorAll(".modal-backdrop:not(.hidden)").forEach((m) => m.classList.add("hidden"));
        $("templates-popover").classList.add("hidden");
      }
    });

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
      const next = window.location.hash.replace(/^#/, "");
      if (VALID_VIEWS.has(next) && next !== state.activeView) setView(next, { pushHash: false });
    });

    window.addEventListener("resize", () => {
      $("btn-mobile-back").classList.toggle("hidden", window.innerWidth > 900 || !state.queue.selectedId);
    });
  }

  // -------------------- Bootstrap --------------------
  async function boot() {
    initTheme();
    wireEvents();
    await loadStaffProfile();
    connectStaffWebSocket();

    const hashView = window.location.hash.replace(/^#/, "");
    const defaultView = VALID_VIEWS.has(hashView)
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
