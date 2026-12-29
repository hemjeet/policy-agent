(() => {
  const SESSION_KEY = "policy_agent_session";
  const THEME_KEY = "policy_agent_theme";

  const TOOL_META = {
    route_intent: { color: "#818cf8", kicker: "Intent Router", defaultLabel: "Routing request with Jev" },
    check_claim_status: { color: "#38bdf8", kicker: "Claims Tool", defaultLabel: "Checking your claim status" },
    get_policy_info: { color: "#34d399", kicker: "Policy Tool", defaultLabel: "Looking up policy details" },
    get_customer_info: { color: "#fbbf24", kicker: "Profile Tool", defaultLabel: "Fetching customer profile" },
    search_knowledge_base: { color: "#a78bfa", kicker: "Knowledge Base", defaultLabel: "Searching policy handbook" },
    semantic_cache: { color: "#34d399", kicker: "Fast Cache", defaultLabel: "Semantic cache hit" },
  };

  const els = {
    loginView: document.getElementById("loginView"),
    chatView: document.getElementById("chatView"),
    otpForm: document.getElementById("otpForm"),
    verifyForm: document.getElementById("verifyForm"),
    phoneInput: document.getElementById("phoneInput"),
    otpInput: document.getElementById("otpInput"),
    sendOtpBtn: document.getElementById("sendOtpBtn"),
    verifyBtn: document.getElementById("verifyBtn"),
    loginStatus: document.getElementById("loginStatus"),
    userAvatar: document.getElementById("userAvatar"),
    userNameText: document.getElementById("userNameText"),
    themeBtn: document.getElementById("themeBtn"),
    themeIconSun: document.getElementById("themeIconSun"),
    themeIconMoon: document.getElementById("themeIconMoon"),
    newChatBtn: document.getElementById("newChatBtn"),
    logoutBtn: document.getElementById("logoutBtn"),
    chatScroll: document.getElementById("chatScroll"),
    welcomeState: document.getElementById("welcomeState"),
    welcomeTitle: document.getElementById("welcomeTitle"),
    messagesList: document.getElementById("messagesList"),
    chatForm: document.getElementById("chatForm"),
    msgInput: document.getElementById("msgInput"),
    sendBtn: document.getElementById("sendBtn"),
    sendIcon: document.getElementById("sendIcon"),
    stopIcon: document.getElementById("stopIcon"),
    threadReadout: document.getElementById("threadReadout"),
  };

  let session = loadSession();
  let threadId = makeUuid();
  let activeAbort = null;

  function makeUuid() {
    if (crypto && typeof crypto.randomUUID === "function") return crypto.randomUUID();
    return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, (c) => {
      const r = (Math.random() * 16) | 0;
      return (c === "x" ? r : (r & 0x3) | 0x8).toString(16);
    });
  }

  function loadSession() {
    try {
      const raw = sessionStorage.getItem(SESSION_KEY);
      return raw ? JSON.parse(raw) : null;
    } catch {
      return null;
    }
  }

  function saveSession(next) {
    session = next;
    try {
      if (next) sessionStorage.setItem(SESSION_KEY, JSON.stringify(next));
      else sessionStorage.removeItem(SESSION_KEY);
    } catch {
      /* ignore storage errors */
    }
  }

  // ── Theme ────────────────────────────────────────────────────────
  function applyTheme(theme) {
    document.documentElement.setAttribute("data-theme", theme);
    els.themeIconSun.classList.toggle("hidden", theme === "light");
    els.themeIconMoon.classList.toggle("hidden", theme === "dark");
    try {
      localStorage.setItem(THEME_KEY, theme);
    } catch {
      /* ignore */
    }
  }

  const savedTheme = (() => {
    try { return localStorage.getItem(THEME_KEY) || "dark"; } catch { return "dark"; }
  })();
  applyTheme(savedTheme);

  els.themeBtn.addEventListener("click", () => {
    const cur = document.documentElement.getAttribute("data-theme") || "dark";
    applyTheme(cur === "dark" ? "light" : "dark");
  });

  // ── Views ────────────────────────────────────────────────────────
  function showStatus(msg, kind) {
    els.loginStatus.textContent = msg;
    els.loginStatus.className = `status-banner ${kind}`;
    els.loginStatus.classList.remove("hidden");
  }

  function syncAuthView() {
    const authed = Boolean(session && session.token);
    els.loginView.classList.toggle("hidden", authed);
    els.chatView.classList.toggle("hidden", !authed);

    if (authed) {
      const name = session.name || "Customer";
      els.userNameText.textContent = name;
      els.userAvatar.textContent = name.trim().charAt(0).toUpperCase() || "C";
      els.welcomeTitle.textContent = `Hi ${name.split(" ")[0]}, how can I help today?`;
      els.threadReadout.textContent = `Thread ${threadId.slice(0, 8)}`;
      els.msgInput.focus();
    }
  }

  function resetChat() {
    if (activeAbort) {
      activeAbort.abort();
      activeAbort = null;
    }
    threadId = makeUuid();
    els.messagesList.innerHTML = "";
    els.welcomeState.classList.remove("hidden");
    els.threadReadout.textContent = `Thread ${threadId.slice(0, 8)}`;
  }

  // ── Safe Markdown Renderer ───────────────────────────────────────
  function escapeHtml(text) {
    return String(text)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function formatInline(escaped) {
    return escaped
      .replace(/`([^`]+)`/g, "<code>$1</code>")
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
      .replace(/\*([^*\n]+)\*/g, "<em>$1</em>");
  }

  function renderMarkdown(raw) {
    const safe = escapeHtml(raw || "");
    const codeBlocks = [];
    const withPlaceholders = safe.replace(/```[\w-]*\n([\s\S]*?)```/g, (_, code) => {
      const idx = codeBlocks.length;
      codeBlocks.push(`<pre><code>${code.trimEnd()}</code></pre>`);
      return `\n@@CODEBLOCK_${idx}@@\n`;
    });

    const lines = withPlaceholders.split("\n");
    const out = [];
    let i = 0;

    while (i < lines.length) {
      const line = lines[i];

      if (/^@@CODEBLOCK_(\d+)@@$/.test(line.trim())) {
        const idx = Number(line.trim().match(/^@@CODEBLOCK_(\d+)@@$/)[1]);
        out.push(codeBlocks[idx]);
        i++;
        continue;
      }

      // Markdown table
      if (line.trim().startsWith("|") && i + 1 < lines.length && /^\s*\|[\s:-]+\|/.test(lines[i + 1])) {
        const headers = line.trim().slice(1, -1).split("|").map((c) => `<th>${formatInline(c.trim())}</th>`);
        i += 2;
        const rows = [];
        while (i < lines.length && lines[i].trim().startsWith("|")) {
          const cells = lines[i].trim().slice(1, -1).split("|").map((c) => `<td>${formatInline(c.trim())}</td>`);
          rows.push(`<tr>${cells.join("")}</tr>`);
          i++;
        }
        out.push(`<table><thead><tr>${headers.join("")}</tr></thead><tbody>${rows.join("")}</tbody></table>`);
        continue;
      }

      // Headings
      const hMatch = line.match(/^(#{1,3})\s+(.+)$/);
      if (hMatch) {
        const level = Math.min(hMatch[1].length + 1, 4);
        out.push(`<h${level}>${formatInline(hMatch[2])}</h${level}>`);
        i++;
        continue;
      }

      // Unordered list
      if (/^\s*[-*]\s+/.test(line)) {
        const items = [];
        while (i < lines.length && /^\s*[-*]\s+/.test(lines[i])) {
          items.push(`<li>${formatInline(lines[i].replace(/^\s*[-*]\s+/, ""))}</li>`);
          i++;
        }
        out.push(`<ul>${items.join("")}</ul>`);
        continue;
      }

      // Ordered list
      if (/^\s*\d+\.\s+/.test(line)) {
        const items = [];
        while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
          items.push(`<li>${formatInline(lines[i].replace(/^\s*\d+\.\s+/, ""))}</li>`);
          i++;
        }
        out.push(`<ol>${items.join("")}</ol>`);
        continue;
      }

      if (!line.trim()) {
        i++;
        continue;
      }

      const para = [formatInline(line)];
      i++;
      while (
        i < lines.length &&
        lines[i].trim() &&
        !/^(#{1,3}\s|[-*]\s|\d+\.\s|\||@@CODEBLOCK_)/.test(lines[i].trim())
      ) {
        para.push(formatInline(lines[i]));
        i++;
      }
      out.push(`<p>${para.join("<br>")}</p>`);
    }

    return out.join("");
  }

  // ── Orbital Tool Widget Controller ───────────────────────────────
  function toolIconSvg(toolName) {
    if (toolName === "check_claim_status") {
      return '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M9 11l3 3L22 4"/><path d="M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11"/></svg>';
    }
    if (toolName === "get_policy_info") {
      return '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg>';
    }
    if (toolName === "search_knowledge_base") {
      return '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="11" cy="11" r="8"/><path d="M21 21l-4.35-4.35"/></svg>';
    }
    if (toolName === "semantic_cache") {
      return '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"/></svg>';
    }
    return '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06A1.65 1.65 0 0 0 4.68 15a1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9c.26.604.852.997 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/></svg>';
  }

  function createAssistantTurn() {
    const row = document.createElement("div");
    row.className = "msg-row assistant";

    row.innerHTML = `
      <div class="msg-avatar-ai">AI</div>
      <div class="msg-ai-col">
        <div class="orbital-card">
          <div class="orbital-visual" aria-hidden="true">
            <span class="orb-halo"></span>
            <svg class="orb-ring-outer" viewBox="0 0 82 82" fill="none">
              <circle cx="41" cy="41" r="37" stroke="currentColor" stroke-width="1.8" stroke-dasharray="10 6" opacity="0.6" style="color: var(--orb-color)" />
            </svg>
            <svg class="orb-ring-inner" viewBox="0 0 82 82" fill="none">
              <circle cx="41" cy="41" r="25" stroke="currentColor" stroke-width="2" stroke-dasharray="28 18" opacity="0.9" style="color: var(--orb-color)" />
            </svg>
            <span class="orb-sat-1"></span>
            <span class="orb-sat-2"></span>
            <div class="orb-core">${toolIconSvg("route_intent")}</div>
          </div>
          <div class="orbital-meta">
            <div class="orbital-top">
              <div class="orbital-badge-row">
                <span class="orbital-kicker">Intent Router</span>
                <span class="tool-code-pill">route_intent</span>
              </div>
              <span class="orbital-timer">0.00s</span>
            </div>
            <div class="orbital-label">Routing request with Jev</div>
            <div class="orbital-preamble hidden"></div>
            <div class="stage-pills"></div>
          </div>
        </div>

        <div class="trace-summary hidden">
          <button type="button" class="trace-toggle">
            <span class="trace-dot"></span>
            <span class="trace-title">Completed</span>
            <span class="trace-caret">Show step ▾</span>
          </button>
          <div class="trace-details hidden"></div>
        </div>

        <div class="msg-bubble-ai md-body streaming hidden"></div>
      </div>
    `;

    els.messagesList.appendChild(row);

    const card = row.querySelector(".orbital-card");
    const core = row.querySelector(".orb-core");
    const kicker = row.querySelector(".orbital-kicker");
    const codePill = row.querySelector(".tool-code-pill");
    const labelEl = row.querySelector(".orbital-label");
    const preambleEl = row.querySelector(".orbital-preamble");
    const timerEl = row.querySelector(".orbital-timer");
    const stagePillsEl = row.querySelector(".stage-pills");
    const traceSummary = row.querySelector(".trace-summary");
    const traceToggle = row.querySelector(".trace-toggle");
    const traceTitle = row.querySelector(".trace-title");
    const traceCaret = row.querySelector(".trace-caret");
    const traceDetails = row.querySelector(".trace-details");
    const bubble = row.querySelector(".msg-bubble-ai");

    traceToggle.addEventListener("click", () => {
      const hidden = traceDetails.classList.toggle("hidden");
      traceCaret.textContent = hidden ? "Show step ▾" : "Hide step ▴";
    });

    const startTime = performance.now();
    const stages = [];
    const preambles = [];
    let collapsed = false;
    let rawText = "";
    let timerId = null;

    function startTimer() {
      if (timerId !== null) return;
      timerId = setInterval(() => {
        const secs = ((performance.now() - startTime) / 1000).toFixed(2);
        timerEl.textContent = `${secs}s`;
      }, 60);
    }

    function stopTimer() {
      if (timerId !== null) {
        clearInterval(timerId);
        timerId = null;
      }
    }

    startTimer();

    function pillsHtml() {
      return stages
        .map((s) => {
          const prefix = s.status === "done" ? "✓ " : "● ";
          const cls = s.status === "done" ? "done" : "active";
          return `<span class="stage-pill ${cls}">${escapeHtml(prefix + s.text)}</span>`;
        })
        .join("");
    }

    function renderTraceDetails() {
      const preambleHtml = preambles
        .map((p) => `<div class="trace-preamble">Agent note: <em>"${escapeHtml(p)}"</em></div>`)
        .join("");
      traceDetails.innerHTML = `${preambleHtml}<div class="trace-pills-row">${pillsHtml()}</div>`;
    }

    function setOrbVisual(key, customLabel) {
      const meta = TOOL_META[key] || {
        color: "#38bdf8",
        kicker: "Tool Call",
        defaultLabel: `Running ${key}`,
      };
      card.style.setProperty("--orb-color", meta.color);
      core.innerHTML = toolIconSvg(key);
      kicker.textContent = meta.kicker;
      codePill.textContent = key;
      labelEl.textContent = customLabel || meta.defaultLabel;
    }

    function updateTraceTitle() {
      const totalSecs = ((performance.now() - startTime) / 1000).toFixed(2);
      const summaryText = stages.map((s) => s.text).join(" → ") || "Response";
      traceTitle.textContent = `${summaryText} · ${totalSecs}s`;
    }

    function upsertStage(id, text, status) {
      const existing = stages.find((s) => s.id === id);
      if (existing) {
        existing.text = text;
        existing.status = status;
      } else {
        stages.push({ id, text, status });
      }
      stagePillsEl.innerHTML = pillsHtml();
      if (collapsed) {
        renderTraceDetails();
        updateTraceTitle();
      }
    }

    function expandForToolCall() {
      if (rawText.trim()) {
        preambles.push(rawText.trim());
        rawText = "";
        bubble.innerHTML = "";
        bubble.classList.add("hidden", "streaming");
        preambleEl.textContent = `"${preambles[preambles.length - 1]}"`;
        preambleEl.classList.remove("hidden");
      }
      if (collapsed) {
        collapsed = false;
        traceSummary.classList.add("hidden");
        card.classList.remove("hidden");
        startTimer();
      }
    }

    function collapseToTrace() {
      if (collapsed) return;
      collapsed = true;
      stopTimer();
      card.classList.add("hidden");
      stages.forEach((s) => { s.status = "done"; });
      renderTraceDetails();
      updateTraceTitle();
      traceSummary.classList.remove("hidden");
    }

    return {
      handleEvent(evt) {
        if (evt.event === "stage" && evt.stage === "route_intent") {
          if (evt.status === "start") {
            setOrbVisual("route_intent", evt.label);
            upsertStage("route_intent", "Jev Router", "active");
          } else {
            const label = evt.intent ? `Jev (${evt.intent})` : "Jev Router";
            upsertStage("route_intent", label, "done");
          }
        } else if (evt.event === "stage" && evt.stage === "semantic_cache") {
          setOrbVisual("semantic_cache", evt.label);
          upsertStage("semantic_cache", "Semantic Cache Hit", "done");
        } else if (evt.event === "tool_start") {
          expandForToolCall();
          setOrbVisual(evt.tool, evt.label);
          upsertStage(`tool:${evt.tool}`, evt.tool, "active");
        } else if (evt.event === "tool_end") {
          upsertStage(`tool:${evt.tool}`, evt.tool, "done");
        }
      },
      appendContent(piece) {
        if (!collapsed) collapseToTrace();
        bubble.classList.remove("hidden");
        rawText += piece;
        bubble.innerHTML = renderMarkdown(rawText);
      },
      finish(errorMsg) {
        collapseToTrace();
        bubble.classList.remove("streaming", "hidden");
        if (errorMsg) {
          bubble.innerHTML = `<p style="color:var(--danger)">${escapeHtml(errorMsg)}</p>`;
          return;
        }
        if (!rawText) {
          bubble.innerHTML = "<p>No response received.</p>";
          return;
        }
        const actions = document.createElement("div");
        actions.className = "msg-actions";
        const copyBtn = document.createElement("button");
        copyBtn.type = "button";
        copyBtn.className = "copy-btn";
        copyBtn.textContent = "Copy response";
        copyBtn.addEventListener("click", async () => {
          try {
            await navigator.clipboard.writeText(rawText);
            copyBtn.textContent = "Copied!";
            setTimeout(() => { copyBtn.textContent = "Copy response"; }, 1600);
          } catch {
            copyBtn.textContent = "Copy failed";
          }
        });
        actions.appendChild(copyBtn);
        bubble.appendChild(actions);
      },
    };
  }

  function appendUserBubble(text) {
    const row = document.createElement("div");
    row.className = "msg-row user";
    const div = document.createElement("div");
    div.className = "msg-bubble-user";
    div.textContent = text;
    row.appendChild(div);
    els.messagesList.appendChild(row);
  }

  function scrollToBottom() {
    els.chatScroll.scrollTop = els.chatScroll.scrollHeight;
  }

  function setStreamingUi(streaming) {
    els.sendBtn.classList.toggle("is-streaming", streaming);
    els.sendIcon.classList.toggle("hidden", streaming);
    els.stopIcon.classList.toggle("hidden", !streaming);
    els.sendBtn.title = streaming ? "Stop generating" : "Send message";
  }

  // ── Send & Stream ────────────────────────────────────────────────
  async function sendMessage(text) {
    const trimmed = text.trim();
    if (!trimmed || !session || !session.token) return;

    els.welcomeState.classList.add("hidden");
    appendUserBubble(trimmed);
    const turn = createAssistantTurn();
    scrollToBottom();

    const controller = new AbortController();
    activeAbort = controller;
    setStreamingUi(true);

    try {
      const resp = await fetch("/chat/stream", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "Authorization": `Bearer ${session.token}`,
        },
        body: JSON.stringify({ message: trimmed, thread_id: threadId }),
        signal: controller.signal,
      });

      if (resp.status === 401) {
        turn.finish("Session expired. Please sign in again.");
        saveSession(null);
        syncAuthView();
        showStatus("Your session expired. Please sign in again.", "error");
        return;
      }

      if (!resp.ok || !resp.body) {
        const errText = await resp.text();
        turn.finish(`API Error (${resp.status}): ${errText.slice(0, 200)}`);
        return;
      }

      const reader = resp.body.getReader();
      const decoder = new TextDecoder("utf-8");
      let buffer = "";
      let streamErr = null;

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split("\n");
        buffer = lines.pop() || "";

        for (const rawLine of lines) {
          const line = rawLine.trimEnd();
          if (!line.startsWith("data: ")) continue;
          const dataStr = line.slice(6);
          if (dataStr === "[DONE]") break;
          let parsed;
          try {
            parsed = JSON.parse(dataStr);
          } catch {
            continue;
          }
          if (parsed.error) {
            streamErr = parsed.error;
            break;
          }
          if (parsed.event) {
            turn.handleEvent(parsed);
            scrollToBottom();
          }
          if (parsed.content) {
            turn.appendContent(parsed.content);
            scrollToBottom();
          }
        }
        if (streamErr) break;
      }

      turn.finish(streamErr);
    } catch (err) {
      if (err && err.name === "AbortError") {
        turn.finish(null);
      } else {
        turn.finish(`Connection error: ${(err && err.message) || "Unable to reach server"}`);
      }
    } finally {
      activeAbort = null;
      setStreamingUi(false);
      scrollToBottom();
    }
  }

  // ── Auth Handlers ────────────────────────────────────────────────
  document.querySelectorAll(".chip-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      els.phoneInput.value = btn.dataset.phone || "";
      els.phoneInput.focus();
    });
  });

  els.otpForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const phone = els.phoneInput.value.trim();
    if (!phone) return;

    els.sendOtpBtn.disabled = true;
    try {
      const resp = await fetch("/auth/send-otp", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ phone }),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        showStatus(data.detail || `Failed (${resp.status})`, "error");
        return;
      }
      els.verifyForm.classList.remove("hidden");
      if (data.demo_otp) {
        els.otpInput.value = data.demo_otp;
        showStatus(`OTP sent (Demo OTP auto-filled: ${data.demo_otp})`, "success");
      } else {
        els.otpInput.value = "";
        showStatus("OTP sent to your registered phone number.", "success");
      }
      els.otpInput.focus();
    } catch {
      showStatus("Unable to connect to authentication service.", "error");
    } finally {
      els.sendOtpBtn.disabled = false;
    }
  });

  els.verifyForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const phone = els.phoneInput.value.trim();
    const otp = els.otpInput.value.trim();
    if (!phone || !otp) return;

    els.verifyBtn.disabled = true;
    try {
      const resp = await fetch("/auth/verify-otp", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ phone, otp }),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        showStatus(data.detail || "Invalid or expired OTP.", "error");
        return;
      }
      saveSession({
        token: data.access_token,
        name: data.customer_name || "Customer",
        phone,
      });
      els.loginStatus.classList.add("hidden");
      resetChat();
      syncAuthView();
    } catch {
      showStatus("Verification failed due to a network error.", "error");
    } finally {
      els.verifyBtn.disabled = false;
    }
  });

  // ── Composer & Actions ───────────────────────────────────────────
  els.msgInput.addEventListener("input", () => {
    els.msgInput.style.height = "auto";
    els.msgInput.style.height = `${Math.min(els.msgInput.scrollHeight, 150)}px`;
  });

  els.msgInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      els.chatForm.requestSubmit();
    }
  });

  els.chatForm.addEventListener("submit", (e) => {
    e.preventDefault();
    if (activeAbort) {
      activeAbort.abort();
      return;
    }
    const text = els.msgInput.value;
    if (!text.trim()) return;
    els.msgInput.value = "";
    els.msgInput.style.height = "auto";
    sendMessage(text);
  });

  document.querySelectorAll(".starter-card").forEach((card) => {
    card.addEventListener("click", () => {
      const prompt = card.dataset.prompt;
      if (prompt) sendMessage(prompt);
    });
  });

  els.newChatBtn.addEventListener("click", resetChat);
  els.logoutBtn.addEventListener("click", () => {
    if (activeAbort) activeAbort.abort();
    saveSession(null);
    els.verifyForm.classList.add("hidden");
    els.otpInput.value = "";
    els.loginStatus.classList.add("hidden");
    syncAuthView();
  });

  syncAuthView();
})();
