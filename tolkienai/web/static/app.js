// TolkienAI web face (Slice 3). Dreamed by Tolkien · Coded by Muse & Claude.
//
// One page, no build step, no libraries. Everything the service sends is put
// on the page as TEXT (textContent) — never as HTML — so nothing a brain, a
// command or a web page says can become markup or script here.
"use strict";

(function () {
  const TOKEN_KEY = "tolkienai.token", SESSION_KEY = "tolkienai.session", BRAIN_KEY = "tolkienai.brain",
        ONBOARDING_KEY = "tolkienai.onboardingSeen";
  const $ = (id) => document.getElementById(id);
  const state = { token: localStorage.getItem(TOKEN_KEY) || "", tab: "chat", busy: false, brains: {},
                  lastCounter: null, usage: null, oldestSeq: 0, timers: [] };

  // ---------------------------------------------------------------- helpers
  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }
  function clear(node) { while (node.firstChild) node.removeChild(node.firstChild); }
  function n(value) { return Number(value || 0).toLocaleString("en-US"); }
  function money(value) { return "$" + Number(value || 0).toFixed(2); }

  class ApiError extends Error {
    constructor(status, body) {
      super((body && body.error) || ("The service answered " + status));
      this.status = status; this.code = body && body.code; this.body = body || {};
    }
  }

  async function api(method, path, body) {
    const headers = {};
    if (state.token) headers["Authorization"] = "Bearer " + state.token;
    if (body !== undefined) headers["Content-Type"] = "application/json";
    let response;
    try {
      response = await fetch(path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body),
                                     cache: "no-store", credentials: "omit" });
    } catch (err) {
      setConn("no answer from the service", "bad");
      throw new ApiError(0, { error: "No answer from the service. Is this device on the tailnet?", code: "offline" });
    }
    let data = null;
    try { data = await response.json(); } catch (err) { data = null; }
    if (!response.ok) {
      if (response.status === 401 && path !== "/api/v1/pair") showPairing();
      throw new ApiError(response.status, data);
    }
    return data;
  }

  function setConn(text, kind) {
    const pill = $("conn");
    pill.textContent = text;
    pill.className = "pill" + (kind ? " " + kind : "");
  }

  // ---------------------------------------------------------------- pairing
  function showPairing() {
    state.token = "";
    localStorage.removeItem(TOKEN_KEY);
    $("main").hidden = true;
    $("pair").hidden = false;
    $("alert").hidden = true;
    setConn("not paired", "bad");
    $("counter").textContent = "Token counter: pair this browser to see it.";
  }

  // A QR code opens this page as /?code=XXXX-XXXX&name=...: fill the form in, but never submit it.
  function prefillPairing() {
    const query = new URLSearchParams(window.location.search);
    const code = (query.get("code") || "").trim();
    const name = (query.get("name") || "").trim();
    if (!code && !name) return;
    if (code) $("pair-code").value = code.slice(0, 12);
    if (name) $("pair-name").value = name.slice(0, 40);
    if (code) $("pair-help").textContent = "The code came from the QR code. Tap Pair to finish; it works once, for ten minutes.";
  }

  async function pair(event) {
    event.preventDefault();
    $("pair-error").textContent = "";
    try {
      const made = await api("POST", "/api/v1/pair", {
        code: $("pair-code").value, device_name: $("pair-name").value || "Browser", platform: "web" });
      state.token = made.token;
      localStorage.setItem(TOKEN_KEY, made.token);
      $("pair-code").value = "";
      start();
    } catch (err) {
      $("pair-error").textContent = err.message;
    }
  }

  async function unpair() {
    if (!window.confirm("Unpair this browser? Its token stops working at once.")) return;
    try { await api("DELETE", "/api/v1/pair"); } catch (err) { /* already gone is fine */ }
    showPairing();
  }

  // ---------------------------------------------------------------- tabs
  function showTab(name) {
    state.tab = name;
    for (const button of $("tabs").querySelectorAll("button")) button.classList.toggle("on", button.dataset.tab === name);
    for (const section of document.querySelectorAll(".tab")) section.hidden = section.id !== "tab-" + name;
    if (name === "approvals") loadApprovals();
    if (name === "usage") loadUsage();
    if (name === "audit") loadAudit(false);
    if (name === "status") loadStatus();
  }

  // ---------------------------------------------------------------- token counter (always visible)
  function bucketLine(b) {
    if (!b) return "nothing yet";
    return "in " + n(b.input_tokens) + " · out " + n(b.output_tokens) + " · total " + n(b.total_tokens) +
           " · " + n(b.turns) + " turn(s)" + (b.est_cost_usd ? " · est. " + money(b.est_cost_usd) : "") +
           (b.turns_usage_unknown ? " · " + n(b.turns_usage_unknown) + " turn(s) unreported" : "");
  }

  function renderCounter() {
    const box = $("counter");
    clear(box);
    const add = (label, text) => { box.appendChild(el("b", null, label)); box.appendChild(document.createTextNode(" " + text + "   ")); };
    const view = state.lastCounter;
    if (view) {
      const turn = view.turn;
      add("this turn (" + turn.brain + "):", turn.usage_known
        ? "in " + n(turn.input_tokens) + " · out " + n(turn.output_tokens) + " · total " + n(turn.total_tokens) +
          (turn.est_cost_usd ? " · est. " + money(turn.est_cost_usd) : "")
        : "usage not reported by the brain (counted as unknown, not guessed)");
      add("session:", bucketLine(view.session));
    } else if (state.usage) {
      const session = (state.usage.sessions || {})[$("session").value];
      add("session:", session ? bucketLine(session.total) : "no turns yet");
    }
    if (state.usage) {
      add("since last reset:", bucketLine(state.usage.since_reset.total));
      add("all time:", bucketLine(state.usage.all_time.total));
    }
    if (!box.firstChild) box.textContent = "Token counter: no turns yet.";
  }

  // ---------------------------------------------------------------- chat
  function addMessage(role, text, extra) {
    const bubble = el("div", "msg " + role, text);
    if (extra) for (const item of extra) bubble.appendChild(el("span", item.cls || "meta", item.text));
    $("messages").appendChild(bubble);
    bubble.scrollIntoView({ block: "end" });
    return bubble;
  }

  function replyExtras(reply) {
    const extra = [];
    for (const tool of reply.tools_used || reply.tools || []) extra.push({ text: "[tool] " + tool.status + " · " + tool.action });
    if (reply.note) extra.push({ cls: "warn", text: "Note: " + reply.note });
    if (reply.switched_to) extra.push({ cls: "warn", text: "Switched to " + reply.switched_to + "." });
    if (reply.reminder) extra.push({ cls: "warn", text: reply.reminder.text +
      (reply.reminder.switch_options && reply.reminder.switch_options.length
        ? " (Pick " + reply.reminder.switch_options.join(" or ") + " in the Brain list to switch back.)" : "") });
    if (reply.status && reply.status !== "complete") extra.push({ cls: "warn", text: "Status: " + reply.status });
    if (reply.brain) extra.push({ text: reply.brain + (reply.model ? " (" + reply.model + ")" : "") });
    return extra;
  }

  async function loadHistory() {
    clear($("messages"));
    state.lastCounter = null;
    try {
      const data = await api("GET", "/api/v1/chat/history?limit=60&session_id=" + encodeURIComponent($("session").value));
      for (const message of data.messages) {
        addMessage(message.role === "user" ? "user" : "assistant", message.text,
                   message.role === "user" ? null : replyExtras(message));
      }
    } catch (err) {
      if (err.status !== 401) addMessage("assistant failed", err.message);
    }
    renderCounter();
  }

  async function sendChat(text, confirmWarning) {
    if (state.busy) return;
    state.busy = true;
    $("chat-send").disabled = true;
    const waiting = addMessage("assistant pending", "Thinking… (if it asks for something that needs your yes, it will show under Approvals)");
    const fast = window.setInterval(loadApprovals, 2000);       // a turn may be waiting on you
    try {
      const body = { session_id: $("session").value, text, brain: $("brain").value || undefined };
      if (confirmWarning) body.confirm_warning = true;
      const reply = await api("POST", "/api/v1/chat", body);
      waiting.remove();
      addMessage("assistant", reply.text, replyExtras(reply));
      state.lastCounter = reply.counter;
      loadUsageQuiet();
    } catch (err) {
      waiting.remove();
      const bubble = addMessage("assistant failed", err.message,
        err.body.owner_action ? [{ cls: "warn", text: "What to do: " + err.body.owner_action }] : null);
      if (err.body.needs_confirmation && err.body.warning) {
        bubble.appendChild(el("span", "warn", "⚠ " + err.body.warning));
        const yes = el("button", "danger", "I understand — send it to this brain");
        yes.type = "button";
        yes.addEventListener("click", () => { yes.disabled = true; sendChat(text, true); });
        bubble.appendChild(yes);
      }
    } finally {
      window.clearInterval(fast);
      state.busy = false;
      $("chat-send").disabled = false;
      loadApprovals();
      renderCounter();
    }
  }

  function onChatSubmit(event) {
    event.preventDefault();
    const box = $("chat-text");
    const text = box.value.trim();
    if (!text || state.busy) return;
    addMessage("user", text);
    box.value = "";
    sendChat(text, false);
  }

  // ---------------------------------------------------------------- approvals
  function approvalCard(req, now) {
    const pending = req.status === "pending";
    const card = el("div", "approval" + (pending ? "" : " closed"));
    const left = Math.max(0, Math.floor(req.expires_epoch - now));
    card.appendChild(el("strong", null, pending
      ? "Waiting for you — " + Math.floor(left / 60) + ":" + String(left % 60).padStart(2, "0") + " left, then it counts as NO"
      : req.status.toUpperCase() + (req.decided_by ? " by " + req.decided_by : "")));
    card.appendChild(el("div", "muted", req.kind === "command" ? "It wants to run exactly this command line:"
      : req.kind === "build_merge" ? "A build is asking to be merged:" : "It wants to do exactly this (" + req.kind + "):"));
    card.appendChild(el("pre", "action", req.action));
    const list = el("dl");
    const row = (label, value) => { if (value) { list.appendChild(el("dt", null, label)); list.appendChild(el("dd", null, value)); } };
    row("Why it needs you", req.why_asked);
    row("How it would run", req.effects);
    row("Agent's stated reason (unverified)", req.agent_reason);
    row("Asked", req.created_at + " · conversation " + (req.session || "-") + " · door " + (req.door || "-") +
        (req.brain ? " · " + req.brain : ""));
    if (!pending) row("Closed", (req.decided_at || "") + (req.decision_note ? " — " + req.decision_note : ""));
    row("Request id", req.id);
    card.appendChild(list);
    if (pending) {
      const buttons = el("div", "buttons");
      const yes = el("button", "yes", "✅ Approve — run it once");
      const no = el("button", "no", "❌ Deny");
      yes.type = no.type = "button";
      if (req.kind === "build_merge") {
        yes.textContent = "✅ Approve — merge, commit and restart";
        buttons.appendChild(el("span", "muted", "Yes merges this build into the live repo, commits it and restarts the service " +
          "(it rolls back if the service does not come back healthy). Expect this page to lose the connection for a few seconds. " +
          "Read the diff first: tolkienai builds " + (req.job_id || "<id>") + " --diff"));
      }
      const decide = async (verb) => {
        yes.disabled = no.disabled = true;
        try {
          const done = await api("POST", "/api/v1/approvals/" + encodeURIComponent(req.id) + "/" + verb, { note: "" });
          if (done.merge) window.alert(done.merge.note);
        } catch (err) { window.alert(err.message); }
        loadApprovals();
      };
      yes.addEventListener("click", () => decide("approve"));
      no.addEventListener("click", () => decide("deny"));
      buttons.prepend(yes, no);
      card.appendChild(buttons);
    }
    return card;
  }

  async function loadApprovals() {
    if (!state.token) return;
    let data;
    try { data = await api("GET", "/api/v1/approvals?include_closed=" + ($("show-closed").checked ? "true" : "false")); }
    catch (err) { return; }
    const now = Date.now() / 1000;
    const pending = data.approvals.filter((r) => r.status === "pending");
    const closed = data.approvals.filter((r) => r.status !== "pending").reverse().slice(0, 40);
    $("badge").hidden = pending.length === 0;
    $("badge").textContent = String(pending.length);
    $("alert").hidden = pending.length === 0 || state.tab === "approvals";
    $("alert-text").textContent = pending.length + " action" + (pending.length === 1 ? " is" : "s are") +
      " waiting for your yes or no. Nothing runs until you decide.";
    document.title = (pending.length ? "(" + pending.length + ") " : "") + "TolkienAI";
    const box = $("approvals");
    clear(box);
    if (!pending.length) box.appendChild(el("p", "muted", "Nothing is waiting for you."));
    for (const req of pending) box.appendChild(approvalCard(req, now));
    const old = $("approvals-closed");
    clear(old);
    for (const req of closed) old.appendChild(approvalCard(req, now));
  }

  // ---------------------------------------------------------------- usage
  function usageTable(title, rows) {
    const wrap = el("div");
    wrap.appendChild(el("h3", null, title));
    const table = el("table");
    const head = el("tr");
    for (const [label, cls] of [["", ""], ["Turns", "num"], ["Input", "num"], ["Output", "num"], ["Total", "num"],
                                 ["Est. cost", "num"], ["Unreported turns", "num"]]) head.appendChild(el("th", cls, label));
    table.appendChild(head);
    for (const [label, b] of rows) {
      const tr = el("tr");
      tr.appendChild(el("td", null, label));
      for (const value of [n(b.turns), n(b.input_tokens), n(b.output_tokens), n(b.total_tokens), money(b.est_cost_usd),
                           n(b.turns_usage_unknown)]) tr.appendChild(el("td", "num", value));
      table.appendChild(tr);
    }
    if (!rows.length) { const tr = el("tr"); const td = el("td", "muted", "nothing yet"); td.colSpan = 7; tr.appendChild(td); table.appendChild(tr); }
    const scroll = el("div", "scroll");
    scroll.appendChild(table);
    wrap.appendChild(scroll);
    return wrap;
  }

  function renderUsage() {
    const usage = state.usage, box = $("usage");
    clear(box);
    if (!usage) return;
    const label = (name) => name + (usage.brains && usage.brains[name] && usage.brains[name].metered ? " (metered)" : "");
    const since = usage.since_reset;
    box.appendChild(usageTable("Since last reset (" + (since.reset_at || "never reset") + ")",
      [["all brains", since.total]].concat(Object.entries(since.brains).map(([k, v]) => [label(k), v]))));
    box.appendChild(usageTable("All time",
      [["all brains", usage.all_time.total]].concat(Object.entries(usage.all_time.brains || {}).map(([k, v]) => [label(k), v]))));
    const sessions = [];
    for (const [sid, s] of Object.entries(usage.sessions)) {
      sessions.push(["conversation " + sid, s.total]);
      for (const [brain, b] of Object.entries(s.brains || {})) sessions.push(["    " + label(brain), b]);
    }
    box.appendChild(usageTable("Conversations", sessions));
    if (usage.builder) {
      const t = usage.builder.total;
      box.appendChild(el("h3", null, "Builder (Claude subscription — counted apart, never mixed into the brain counter)"));
      box.appendChild(el("p", "mono", n(t.runs) + " run(s) · in " + n(t.input_tokens) + " · out " + n(t.output_tokens) +
        " · cache read " + n(t.cache_read_input_tokens) + " · cache write " + n(t.cache_creation_input_tokens)));
    }
    box.appendChild(el("p", "muted", "Counter file on the server: " + usage.file));
  }

  async function loadUsageQuiet() {
    try { state.usage = await api("GET", "/api/v1/usage"); } catch (err) { return; }
    renderCounter();
    if (state.tab === "usage") renderUsage();
  }
  const loadUsage = loadUsageQuiet;

  async function resetUsage() {
    if (window.prompt("This clears the “since last reset” counters. All-time totals and history are kept.\nType RESET to do it.") !== "RESET") return;
    try { await api("POST", "/api/v1/usage/reset", { confirm: "RESET" }); } catch (err) { window.alert(err.message); }
    loadUsage();
  }

  // ---------------------------------------------------------------- audit log
  const AUDIT_SKIP = new Set(["seq", "ts", "event", "action"]);

  function auditRow(record) {
    const tr = el("tr");
    tr.appendChild(el("td", "num", record.seq));
    tr.appendChild(el("td", "mono", String(record.ts || "").replace("T", " ").replace("Z", "")));
    tr.appendChild(el("td", null, record.event));
    tr.appendChild(el("td", "wrap", record.action || ""));
    const details = Object.entries(record).filter(([k]) => !AUDIT_SKIP.has(k))
      .map(([k, v]) => k + "=" + (typeof v === "object" ? JSON.stringify(v) : v)).join(" · ");
    tr.appendChild(el("td", "wrap", details));
    return tr;
  }

  async function loadAudit(older) {
    let path = "/api/v1/audit?limit=100";
    if (older && state.oldestSeq > 1) path += "&before=" + state.oldestSeq;
    let data;
    try { data = await api("GET", path); } catch (err) { $("audit-info").textContent = err.message; return; }
    const body = $("audit").querySelector("tbody");
    if (!older) clear(body);
    const rows = data.records.slice().reverse();                 // newest first
    for (const record of rows) body.appendChild(auditRow(record));
    if (data.records.length) state.oldestSeq = data.records[0].seq;
    $("audit-older").disabled = !data.records.length || state.oldestSeq <= 1;
    $("audit-info").textContent = n(data.total) + " record(s) in " + data.file + " — every tool call, request, decision and result. Newest first.";
  }

  async function verifyAudit() {
    $("audit-info").textContent = "Checking…";
    try {
      const data = await api("GET", "/api/v1/audit?limit=1&verify=1");
      $("audit-info").textContent = (data.chain.ok ? "OK — " : "PROBLEM — ") + data.chain.detail;
    } catch (err) { $("audit-info").textContent = err.message; }
  }

  // ---------------------------------------------------------------- status
  function fillBrains(status) {
    state.brains = status.brains;
    const select = $("brain");
    const wanted = select.value || localStorage.getItem(BRAIN_KEY) || status.default_brain;
    clear(select);
    for (const [name, brain] of Object.entries(status.brains)) {
      const option = el("option", null, name + (name === status.default_brain ? " (default)" : "") +
        (brain.state === "ready" ? "" : " — " + brain.state));
      option.value = name;
      select.appendChild(option);
    }
    select.value = status.brains[wanted] ? wanted : status.default_brain;
    showBrainState();
  }

  function showBrainState() {
    const brain = state.brains[$("brain").value];
    $("brain-state").textContent = !brain ? "" : brain.state === "ready" ? brain.label + " · ready"
      : brain.state + (brain.detail ? " — " + brain.detail : "") + (brain.owner_action ? " · To fix: " + brain.owner_action : "");
  }

  async function loadStatus() {
    let status, nodes = { nodes: [] }, me = null;
    try { status = await api("GET", "/api/status"); } catch (err) { return; }
    setConn("connected · v" + status.version, "ok");
    fillBrains(status);
    if (state.tab !== "status") return;
    try { nodes = await api("GET", "/api/v1/nodes"); me = (await api("GET", "/api/v1/me")).node; } catch (err) { /* shown below */ }
    const box = $("status");
    clear(box);
    box.appendChild(el("h3", null, "Service"));
    box.appendChild(el("p", "mono", "version " + status.version + " · pid " + status.pid + " · started " + status.started_at));
    box.appendChild(el("h3", null, "Brains"));
    for (const [name, brain] of Object.entries(status.brains)) {
      const line = el("p");
      line.appendChild(el("strong", null, name + (name === status.default_brain ? " (default)" : "") + ": "));
      line.appendChild(el("span", brain.state === "ready" ? "state-ready" : "state-other", brain.state));
      line.appendChild(document.createTextNode(" — " + brain.label + (brain.model ? " · " + brain.model : "") +
        (brain.detail ? " · " + brain.detail : "")));
      if (brain.owner_action) line.appendChild(el("span", "muted", "  To fix: " + brain.owner_action));
      box.appendChild(line);
    }
    box.appendChild(el("h3", null, "Command leash"));
    const policy = status.policy;
    box.appendChild(el("p", null, "Policy " + policy.command_policy + " · command execution " +
      (policy.command_execution_enabled ? "on" : "off") + " · " + policy.allowlisted_forms +
      " approved exact command form(s) run without asking; everything else needs your yes · " +
      status.approvals_pending + " waiting now." + (policy.allowlist_problem ? " PROBLEM: " + policy.allowlist_problem : "")));
    box.appendChild(el("p", "muted", "Tools: " + status.tools.join(", ")));
    box.appendChild(el("h3", null, "Doors"));
    box.appendChild(el("p", null, Object.entries(status.doors).map(([k, v]) => k + ": " + (v ? "on" : "off")).join(" · ")));
    box.appendChild(el("h3", null, "Paired devices"));
    for (const node of nodes.nodes) {
      box.appendChild(el("p", "mono", node.id + " · " + node.name + " · " + node.platform + " · " + node.capabilities.join(",") +
        " · last seen " + (node.last_seen_at || "never") + (me && me.id === node.id ? "  ← this browser" : "")));
    }
    box.appendChild(el("p", "muted", "Pair or remove devices on the server: tolkienai pair --name NAME · tolkienai unpair ID"));
    box.appendChild(el("h3", null, "Builds (TolkienAI commissioning Claude to build itself)"));
    let builds = { builds: [] };
    try { builds = await api("GET", "/api/v1/builds?limit=10"); } catch (err) { /* shown as none */ }
    if (!builds.builds.length) box.appendChild(el("p", "muted", "No builds yet. One is started on the server: tolkienai build <prompt-file>"));
    for (const build of builds.builds.slice().reverse()) {
      box.appendChild(el("p", "mono", build.id + " · " + build.status + (build.failing_check ? " (" + build.failing_check + ")" : "") +
        " · merge: " + (build.merge || "nothing waiting") + (build.diff_stat ? " · " + build.diff_stat : "") +
        (build.tests ? " · tests " + build.tests.passed + "/" + build.tests.ran : "") +
        (build.usage ? " · out " + n(build.usage.output_tokens) + " tokens" +
          (build.usage_source === "transcript" ? " (at least; counted from the transcript)" : "") : "")));
    }
  }

  // ---------------------------------------------------------------- start
  function every(ms, fn) { state.timers.push(window.setInterval(() => { if (state.token && !document.hidden) fn(); }, ms)); }

  async function start() {
    if (!state.token) { showPairing(); return; }
    $("pair").hidden = true;
    $("main").hidden = false;
    $("session").value = localStorage.getItem(SESSION_KEY) || "web";
    await loadStatus();
    if (!state.token) return;                                   // the token was refused
    await loadHistory();
    loadUsageQuiet();
    loadApprovals();
    if (!state.timers.length) {
      every(5000, loadApprovals);
      every(20000, loadUsageQuiet);
      every(30000, loadStatus);
    }
  }

  // ---------------------------------------------------------------- onboarding (first visit only)
  // One video, one role here: the launch graphic and the walkthrough in one. Muted, click-to-play
  // if the browser blocks autoplay, a skip button, and no video at all (page works the same without
  // it) on any failure. Never shown twice.
  function dismissOnboarding() {
    const video = $("onboarding-video");
    try { video.pause(); } catch (err) { /* ignore */ }
    $("onboarding").hidden = true;
    localStorage.setItem(ONBOARDING_KEY, "1");
  }

  function showOnboarding() {
    const overlay = $("onboarding"), video = $("onboarding-video"), play = $("onboarding-play");
    overlay.hidden = false;
    video.addEventListener("ended", dismissOnboarding);
    video.addEventListener("error", dismissOnboarding);          // missing/broken file: page works without it
    play.addEventListener("click", () => { play.hidden = true; video.play().catch(dismissOnboarding); });
    $("onboarding-skip").addEventListener("click", dismissOnboarding);
    const started = video.play();
    if (started && typeof started.catch === "function") {
      started.catch(() => { play.hidden = false; });              // autoplay blocked: offer click-to-play
    }
  }

  function maybeShowOnboarding() {
    if (localStorage.getItem(ONBOARDING_KEY)) return;
    showOnboarding();
  }

  $("pair-form").addEventListener("submit", pair);
  prefillPairing();
  maybeShowOnboarding();
  $("chat-form").addEventListener("submit", onChatSubmit);
  $("chat-text").addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) { event.preventDefault(); $("chat-form").requestSubmit(); }
  });
  $("tabs").addEventListener("click", (event) => { const b = event.target.closest("button[data-tab]"); if (b) showTab(b.dataset.tab); });
  $("alert-open").addEventListener("click", () => showTab("approvals"));
  $("show-closed").addEventListener("change", loadApprovals);
  $("usage-reset").addEventListener("click", resetUsage);
  $("audit-refresh").addEventListener("click", () => loadAudit(false));
  $("audit-older").addEventListener("click", () => loadAudit(true));
  $("audit-verify").addEventListener("click", verifyAudit);
  $("unpair").addEventListener("click", unpair);
  $("brain").addEventListener("change", () => { localStorage.setItem(BRAIN_KEY, $("brain").value); showBrainState(); });
  $("session").addEventListener("change", () => {
    const name = $("session").value.trim() || "web";
    $("session").value = name;
    localStorage.setItem(SESSION_KEY, name);
    loadHistory();
  });
  start();
})();
