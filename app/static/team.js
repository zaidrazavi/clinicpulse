// ClinicPulse lead desk. State comes from the API; every change anyone makes arrives over the
// /api/stream Server-Sent Events channel, so all open tabs and teammates stay in sync without refreshing.
// All lead content is untrusted patient text: it is only ever set with textContent (see el()).
(() => {
  const S = { me: null, leads: new Map(), team: [], stats: null, filter: "open", q: "", selected: null, view: "leads", connected: false };
  const STATUSES = ["new", "contacted", "booked", "lost", "spam"];
  const isAdmin = () => S.me && (S.me.role === "owner" || S.me.role === "admin");
  const initials = (n) => n.split(/\s+/).filter(Boolean).slice(0, 2).map((w) => w[0].toUpperCase()).join("");

  // ---------------------------------------------------------------- boot
  (async function boot() {
    try { S.me = await api("/api/me"); }
    catch (e) { location.replace(e.status === 401 ? "/login" + location.hash : "/login"); return; }
    document.body.hidden = false;
    $("me-name").textContent = S.me.name;
    $("me-role").textContent = S.me.role;
    $("me-avatar").textContent = initials(S.me.name);
    if (!isAdmin()) document.querySelector('[data-view="settings"]').hidden = true;
    await Promise.all([loadLeads(), loadTeam(), loadStats()]);
    const m = location.hash.match(/^#lead-(\d+)$/);
    if (m) select(Number(m[1]));
    connect();
  })();

  async function loadLeads() {
    const rows = await api("/api/leads?limit=500");
    S.leads = new Map(rows.map((l) => [l.id, l]));
    renderList();
  }
  async function loadTeam() { S.team = await api("/api/team"); renderAssign(); if (S.view === "team") renderTeam(); }
  let statsTimer = null;
  function loadStatsSoon() { clearTimeout(statsTimer); statsTimer = setTimeout(loadStats, 250); }
  async function loadStats() { S.stats = await api("/api/stats"); renderKpis(); if (S.view === "insights") renderInsights(); }

  // ---------------------------------------------------------------- live sync
  let es = null;
  function connect() {
    es = new EventSource("/api/stream");
    es.addEventListener("hello", () => {
      const wasDown = S.connected === null; // reconnect after a drop: catch up on anything missed
      setLive(true);
      if (wasDown) { loadLeads(); loadStats(); loadTeam(); if (S.selected) select(S.selected, true); }
    });
    es.onerror = async () => {
      setLive(false);
      S.connected = null;
      try { await api("/api/me"); } catch (e) { if (e.status === 401) { es.close(); location.replace("/login"); } }
    };
    es.addEventListener("lead.created", (ev) => {
      const l = JSON.parse(ev.data);
      S.leads.set(l.id, l);
      renderList(l.id);
      loadStatsSoon();
      toast(l);
    });
    es.addEventListener("lead.updated", (ev) => {
      const l = JSON.parse(ev.data);
      S.leads.set(l.id, l);
      renderList();
      if (S.selected === l.id) renderDetailFields(l);
      loadStatsSoon();
    });
    es.addEventListener("lead.event", (ev) => {
      const e = JSON.parse(ev.data);
      if (S.selected === e.lead_id) appendEvent(e, true);
    });
    es.addEventListener("leads.reload", () => { loadLeads(); loadStats(); if (S.selected && !S.leads.has(S.selected)) clearDetail(); });
    es.addEventListener("team.updated", loadTeam);
    es.addEventListener("settings.updated", () => { if (S.view === "settings") loadSettings(); });
  }
  function setLive(on) {
    S.connected = on;
    $("live").classList.toggle("is-on", on);
    $("live").classList.toggle("is-off", !on);
    $("live-text").textContent = on ? "Live" : "Reconnecting…";
  }

  // ---------------------------------------------------------------- toasts
  function toast(l) {
    if (l.is_spam) return;
    const urgent = l.urgency === "emergency" || l.urgency === "high";
    const t = el("div", { class: `toast${urgent ? " toast--urgent" : ""}`, role: "status",
      onclick: () => { switchView("leads"); select(l.id); t.remove(); } },
      `New ${l.urgency === "emergency" ? "EMERGENCY " : ""}enquiry from ${l.name}`, el("small", { text: `${l.treatment} · intent ${l.intent_score}/100` }));
    $("toasts").append(t);
    setTimeout(() => t.remove(), urgent ? 15000 : 7000);
    if (document.hidden) document.title = `(${openCount()}) Lead desk · ClinicPulse`;
  }
  document.addEventListener("visibilitychange", () => { if (!document.hidden) document.title = "Lead desk · ClinicPulse"; });

  // ---------------------------------------------------------------- views
  document.querySelectorAll("#tabs button").forEach((b) => b.addEventListener("click", () => switchView(b.dataset.view)));
  function switchView(v) {
    S.view = v;
    document.querySelectorAll("#tabs button").forEach((b) => b.classList.toggle("is-active", b.dataset.view === v));
    document.querySelectorAll("main .view").forEach((s) => (s.hidden = s.dataset.view !== v));
    if (v === "insights") renderInsights();
    if (v === "settings") loadSettings();
    if (v === "team") renderTeam();
  }

  // ---------------------------------------------------------------- KPIs
  const openCount = () => [...S.leads.values()].filter((l) => !l.is_spam && l.status === "new").length;
  function kpi(label, value, sub, cls) { return el("div", { class: `kpi ${cls}` }, el("span", { class: "label", text: label }), el("b", { text: String(value) }), el("small", { text: sub })); }
  function renderKpis() {
    const s = S.stats; if (!s) return;
    const conv = s.total - s.spam > 0 ? Math.round((s.booked / (s.total - s.spam)) * 100) : 0;
    const cards = [
      kpi("Waiting for reply", s.open, "new, not spam", "c-blue"),
      kpi("Urgent", s.urgent, "high or emergency", "c-brown"),
      kpi("Hot leads", s.hot, "intent 70+", "c-violet"),
      kpi("Booked", s.booked, `${conv}% of real enquiries`, "c-green"),
      kpi("Avg. triage time", dur(s.avg_latency_ms || 0), s.total_cost_usd ? `${money(s.total_cost_usd)} AI cost total` : "rules engine, no AI cost", "kpi--plain"),
    ];
    $("kpis").replaceChildren(...cards);
    $("kpis2").replaceChildren(...cards.map((c) => c.cloneNode(true)));
    const n = openCount();
    $("open-count").textContent = n ? String(n) : "";
  }

  // ---------------------------------------------------------------- list
  document.querySelectorAll("#filters button").forEach((b) => b.addEventListener("click", () => {
    S.filter = b.dataset.f;
    document.querySelectorAll("#filters button").forEach((x) => x.classList.toggle("is-active", x === b));
    renderList();
  }));
  $("search").addEventListener("input", (e) => { S.q = e.target.value.trim().toLowerCase(); renderList(); });

  function matches(l) {
    const f = S.filter;
    if (f === "spam") { if (!l.is_spam) return false; }
    else if (l.is_spam && f !== "all") return false;
    if (f === "open" && l.status !== "new") return false;
    if (f === "urgent" && !(l.urgency === "high" || l.urgency === "emergency")) return false;
    if (f === "hot" && l.intent_score < 70) return false;
    if (f === "mine" && l.assigned_to !== S.me.id) return false;
    if (f === "booked" && l.status !== "booked") return false;
    if (S.q) {
      const hay = `${l.name} ${l.treatment} ${l.message} ${l.ref} ${l.email || ""} ${l.phone || ""}`.toLowerCase();
      if (!hay.includes(S.q)) return false;
    }
    return true;
  }
  const URG_ORDER = { emergency: 0, high: 1, medium: 2, low: 3 };
  function renderList(newId) {
    const rows = [...S.leads.values()].filter(matches).sort((a, b) =>
      (S.filter === "urgent" ? URG_ORDER[a.urgency] - URG_ORDER[b.urgency] : 0) || b.created_at.localeCompare(a.created_at) || b.id - a.id);
    const list = $("list");
    if (!rows.length) {
      list.replaceChildren(el("div", { class: "list__empty", text: S.leads.size ? "Nothing here. Try another filter." :
        "No enquiries yet. Share your website, or add sample enquiries in Settings." }));
    } else {
      list.replaceChildren(...rows.map((l) => el("button", {
        class: `item${l.id === S.selected ? " is-active" : ""}${l.id === newId ? " is-new" : ""}`, "data-id": l.id, onclick: () => select(l.id) },
        el("div", { class: "item__top" }, el("span", { class: "item__name", text: l.name }), el("span", { class: "item__time", text: timeAgo(l.created_at) })),
        el("div", { class: "item__sum", text: l.summary }),
        el("div", { class: "item__tags" }, ...tags(l, true)))));
    }
    renderKpis();
  }
  function tags(l, compact) {
    const t = [];
    if (l.is_demo) t.push(el("span", { class: "tag tag--demo", text: "Sample" }));
    if (l.is_spam) t.push(el("span", { class: "tag tag--spam", text: "Spam" }));
    else {
      t.push(el("span", { class: `tag tag--${l.urgency}`, text: l.urgency }));
      if (l.intent_score >= 70) t.push(el("span", { class: "tag tag--hot", text: `Hot ${l.intent_score}` }));
      t.push(el("span", { class: "tag", text: l.treatment }));
    }
    t.push(el("span", { class: "tag tag--status", text: l.status }));
    if (l.assigned_name) t.push(el("span", { class: "tag", text: `@ ${l.assigned_name.split(" ")[0]}` }));
    if (!compact) t.push(el("span", { class: "tag", text: l.source }));
    return t;
  }
  setInterval(() => document.querySelectorAll(".item").forEach((n) => {
    const l = S.leads.get(Number(n.dataset.id)); if (l) n.querySelector(".item__time").textContent = timeAgo(l.created_at);
  }), 30000);

  // ---------------------------------------------------------------- detail
  async function select(id, quiet) {
    S.selected = id;
    if (!quiet) history.replaceState(null, "", `#lead-${id}`);
    document.querySelectorAll(".item").forEach((n) => n.classList.toggle("is-active", Number(n.dataset.id) === id));
    let full;
    try { full = await api(`/api/leads/${id}`); } catch { return clearDetail(); }
    if (S.selected !== id) return;
    S.leads.set(id, Object.assign(S.leads.get(id) || {}, full));
    $("detail-empty").hidden = true; $("detail-body").hidden = false;
    renderDetailFields(full);
    $("d-reply").value = full.reply_draft;
    updateReplyLinks(full);
    $("d-timeline").replaceChildren();
    full.events.forEach((e) => appendEvent(e, false));
    renderAgent(full.agent_draft, full.is_spam);
    renderTrace(full, full.llm_calls || []);
    if (matchMedia("(max-width: 991px)").matches) $("detail").scrollIntoView({ behavior: "smooth", block: "start" });
  }
  function clearDetail() {
    S.selected = null;
    $("detail-empty").hidden = false; $("detail-body").hidden = true;
    history.replaceState(null, "", location.pathname);
  }
  function renderDetailFields(l) {
    $("d-ref").textContent = `${l.ref} · ${l.source}`;
    $("d-name").textContent = l.name;
    const contact = [l.email, l.phone].filter(Boolean).join(" · ");
    $("d-meta").textContent = `${contact || "No contact details"} · received ${new Date(l.created_at).toLocaleString()}`;
    $("d-badges").replaceChildren(...tags(l, false));
    $("d-message").textContent = l.message;
    $("d-treatment").textContent = l.treatment;
    $("d-meter").style.width = `${l.intent_score}%`;
    $("d-intent").textContent = `${l.intent_score}/100`;
    $("d-lang").textContent = l.language;
    $("d-summary").textContent = l.summary;
    $("d-next").textContent = l.next_action;
    $("d-engine").textContent = `${l.engine} · ${dur(l.latency_ms)}${l.cost_usd ? ` · ${money(l.cost_usd)}` : ""}`;
    $("d-status").replaceChildren(...STATUSES.map((s) => el("button", { class: s === l.status ? "is-active" : "", text: s,
      onclick: () => patch(l.id, { status: s }) })));
    const sel = $("d-assign");
    sel.value = l.assigned_to ? String(l.assigned_to) : "";
  }
  function renderAssign() {
    const sel = $("d-assign");
    sel.replaceChildren(el("option", { value: "", text: "Unassigned" }),
      ...S.team.filter((u) => u.active).map((u) => el("option", { value: String(u.id), text: u.id === S.me.id ? `${u.name} (me)` : u.name })));
    const l = S.selected && S.leads.get(S.selected);
    if (l) sel.value = l.assigned_to ? String(l.assigned_to) : "";
  }
  $("d-assign").addEventListener("change", (e) => {
    const v = e.target.value;
    patch(S.selected, v ? { assigned_to: Number(v) } : { unassign: true });
  });
  async function patch(id, body) {
    try { const l = await api(`/api/leads/${id}`, { method: "PATCH", body: JSON.stringify(body) }); S.leads.set(l.id, l); renderList(); renderDetailFields(l); }
    catch (e) { alert(e.message); }
  }

  // ---------------------------------------------------------------- follow-up agent + AI trace
  function renderAgent(d, isSpam) {
    $("d-agent").hidden = !!isSpam;
    $("d-agent-btn").textContent = d ? "Redraft" : "Draft grounded follow-up";
    $("d-agent-out").hidden = !d;
    if (!d) return;
    const passed = d.checks.filter((c) => c.ok).length;
    $("d-agent-meta").textContent = `${d.engine} · ${passed}/${d.checks.length} safety checks passed · ${dur(d.latency_ms)}`
      + `${d.cost_usd ? ` · ${money(d.cost_usd)}` : ""} · ${timeAgo(d.created_at)}`;
    $("d-agent-reply").textContent = d.reply;
    $("d-agent-checks").replaceChildren(...d.checks.map((c) => el("li", { class: c.ok ? "" : "is-bad" },
      el("span", {}, c.name.replace(/_/g, " "), c.detail ? el("small", { text: c.detail }) : null))));
    $("d-agent-cites").replaceChildren(...(d.citations.length ? d.citations.map((c) => el("span", { text: c }))
      : [el("span", { class: "muted", text: "none" })]));
    $("d-agent-tools").replaceChildren(...d.tool_calls.map((t) => el("li", {
      text: `${t.tool}(${Object.values(t.input).join(", ")}) → ${t.result_ids ? t.result_ids.join(", ") : (t.result || []).length + " free slots"}` })));
    $("d-agent-blocked").hidden = !d.blocked;
    $("d-agent-blocked-text").textContent = d.blocked_draft || "";
  }
  function renderTrace(l, calls) {
    const flags = (l.red_flags || "").split(",").filter(Boolean);
    $("d-flags").replaceChildren(...(flags.length ? flags.map((f) => el("span", { class: "flag", text: f.replace(/_/g, " ") }))
      : [el("span", { class: "muted", text: "none" })]));
    $("d-route").textContent = l.route || "—";
    $("d-prompt").textContent = l.prompt_version || "— (no model call)";
    const spend = calls.reduce((a, c) => a + c.cost_usd, 0);
    $("d-trace-sum").textContent = `${calls.length} model call${calls.length === 1 ? "" : "s"}${spend ? ` · ${money(spend)}` : ""}`
      + `${flags.length ? ` · red flag: ${flags.join(", ")}` : ""}`;
    $("d-calls").replaceChildren(...(calls.length ? calls.map((c) => el("tr", {},
      el("td", { text: c.step }), el("td", { class: "mono", text: c.engine }), el("td", { text: `${c.tokens_in} / ${c.tokens_out}` }),
      el("td", { text: money(c.cost_usd) }), el("td", { text: dur(c.latency_ms) }),
      el("td", { class: c.ok ? "" : "bad", text: c.ok ? "ok" : (c.error || "failed") })))
      : [el("tr", {}, el("td", { colspan: "6", class: "muted", text: "Triaged by the rules engine — no model calls." }))]));
  }
  $("d-agent-btn").addEventListener("click", async () => {
    const id = S.selected;
    if (!id) return;
    const btn = $("d-agent-btn");
    btn.disabled = true; btn.textContent = "Drafting…";
    try {
      const d = await api(`/api/leads/${id}/agent-draft`, { method: "POST" });
      if (S.selected === id) { renderAgent(d, false); renderTrace(S.leads.get(id) || {}, d.llm_calls || []); }
    } catch (e) { alert(e.message); }
    finally { btn.disabled = false; if (S.selected === id && btn.textContent === "Drafting…") btn.textContent = "Redraft"; }
  });
  $("d-agent-use").addEventListener("click", () => {
    const l = S.leads.get(S.selected);
    $("d-reply").value = $("d-agent-reply").textContent;
    if (l) updateReplyLinks(l);
    $("d-reply").focus();
  });

  const EVENT_LABEL = { created: "Enquiry received", note: "Note", status: "Status changed", assigned: "Assignment",
    reply_copied: "Reply", whatsapp_opened: "Reply", email_opened: "Reply", called: "Call", agent_draft: "AI agent" };
  function appendEvent(e, isNew) {
    const tl = $("d-timeline");
    if (tl.querySelector(`[data-eid="${e.id}"]`)) return;
    const who = e.user_name || (e.type === "created" ? "Website" : "System");
    tl.append(el("li", { class: `t-${e.type}${isNew ? " is-new" : ""}`, "data-eid": e.id },
      el("div", {}, el("span", { class: "t-body", text: e.type === "created" ? "Enquiry received and triaged" : e.body }),
        el("small", { text: `${EVENT_LABEL[e.type] || e.type} · ${who} · ${timeAgo(e.created_at)}` }))));
    tl.scrollTop = tl.scrollHeight;
  }
  $("d-note").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const body = $("d-note-text").value.trim();
    if (!body || !S.selected) return;
    try { const e = await api(`/api/leads/${S.selected}/notes`, { method: "POST", body: JSON.stringify({ body }) }); $("d-note-text").value = ""; appendEvent(e, true); }
    catch (e) { alert(e.message); }
  });

  // reply actions (the draft is never sent automatically; a human opens WhatsApp/email and presses send)
  function updateReplyLinks(l) {
    const text = $("d-reply").value;
    const digits = (l.phone || "").replace(/[^\d]/g, "");
    const wa = $("d-wa"), mail = $("d-mail"), call = $("d-call");
    wa.hidden = !digits; call.hidden = !digits; mail.hidden = !l.email;
    if (digits) { wa.href = `https://wa.me/${digits}?text=${encodeURIComponent(text)}`; call.href = `tel:+${digits}`; }
    if (l.email) mail.href = `mailto:${encodeURIComponent(l.email)}?subject=${encodeURIComponent("Your enquiry " + l.ref)}&body=${encodeURIComponent(text)}`;
  }
  $("d-reply").addEventListener("input", () => { const l = S.leads.get(S.selected); if (l) updateReplyLinks(l); });
  const logActivity = (type) => S.selected && api(`/api/leads/${S.selected}/activity`, { method: "POST", body: JSON.stringify({ type }) })
    .then((e) => appendEvent(e, true)).catch(() => {});
  $("d-wa").addEventListener("click", () => logActivity("whatsapp_opened"));
  $("d-mail").addEventListener("click", () => logActivity("email_opened"));
  $("d-call").addEventListener("click", () => logActivity("called"));
  $("d-copy").addEventListener("click", async () => {
    try { await navigator.clipboard.writeText($("d-reply").value); $("d-copy").textContent = "Copied"; setTimeout(() => ($("d-copy").textContent = "Copy"), 1500); logActivity("reply_copied"); }
    catch { $("d-reply").select(); }
  });

  // ---------------------------------------------------------------- insights
  function bars(target, rows, key, color) {
    const max = Math.max(1, ...rows.map((r) => r.n));
    $(target).replaceChildren(...(rows.length ? rows.map((r) => el("div", { class: "bar" }, el("span", { text: r[key] }),
      el("div", { class: "bar__track" }, el("div", { class: "bar__fill", style: `width:${(r.n / max) * 100}%;background:${color}` })),
      el("span", { text: String(r.n) }))) : [el("p", { class: "muted", text: "No data yet." })]));
  }
  function renderInsights() {
    if (!S.stats) return;
    bars("bars-treatment", S.stats.by_treatment, "treatment", "var(--blue)");
    bars("bars-source", S.stats.by_source, "source", "var(--violet)");
    loadAiUsage();
  }
  async function loadAiUsage() {
    let u;
    try { u = await api("/api/ai/usage"); } catch { return; }
    $("ai-engines").textContent = `Triage engine: ${u.triage_engine} · Follow-up agent: ${u.agent_engine}`;
    $("ai-by-engine").replaceChildren(...(u.by_engine.length ? u.by_engine.map((r) => el("tr", {},
      el("td", { class: "mono", text: r.engine }), el("td", { text: String(r.calls) }),
      el("td", { class: r.failures ? "bad" : "", text: String(r.failures) }), el("td", { text: money(r.cost_usd || 0) }),
      el("td", { text: dur(r.avg_latency_ms || 0) })))
      : [el("tr", {}, el("td", { colspan: "5", class: "muted", text: "No model calls yet — leads are triaged by the rules engine." }))]));
    bars("ai-routes", u.routes.map((r) => ({ route: r.route, n: r.leads })), "route", "var(--green)");
  }

  // ---------------------------------------------------------------- settings
  async function loadSettings() {
    if (!isAdmin()) return;
    const [c, i] = await Promise.all([api("/api/settings/clinic"), api("/api/integrations")]);
    if (!$("clinic-form").contains(document.activeElement)) {
      $("c-name").value = c.name; $("c-city").value = c.city; $("c-services").value = c.services.join("\n");
      $("c-tone").value = c.tone; $("c-booking").value = c.booking_link;
    }
    $("i-url").value = i.webhook_url;
    $("i-secret").value = i.webhook_secret || "Not set: add WEBHOOK_SECRET in your hosting settings";
    $("i-engine").textContent = `Triage engine: ${i.engine}${i.slack ? " · Slack alerts on" : ""}`;
  }
  $("clinic-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    $("c-err").textContent = ""; $("c-saved").textContent = "";
    try {
      await api("/api/settings/clinic", { method: "PUT", body: JSON.stringify({
        name: $("c-name").value.trim(), city: $("c-city").value.trim(), tone: $("c-tone").value.trim(),
        booking_link: $("c-booking").value.trim(), services: $("c-services").value.split("\n").map((x) => x.trim()).filter(Boolean) }) });
      $("c-saved").textContent = "Saved. Your website is updated.";
    } catch (ex) { $("c-err").textContent = ex.message; }
  });
  $("demo-add").addEventListener("click", async () => { const r = await api("/api/demo/seed", { method: "POST" }); $("demo-msg").textContent = `Added ${r.added} sample enquiries.`; });
  $("demo-clear").addEventListener("click", async () => {
    if (!confirm("Remove all sample enquiries? Real enquiries are not touched.")) return;
    const r = await api("/api/demo", { method: "DELETE" }); $("demo-msg").textContent = `Removed ${r.removed} sample enquiries.`;
  });

  // ---------------------------------------------------------------- team
  function renderTeam() {
    $("member-form").hidden = !isAdmin();
    $("members").replaceChildren(...S.team.map((u) => {
      const actions = el("div", { class: "member__actions" });
      if (isAdmin() && u.role !== "owner" && u.id !== S.me.id) {
        const role = el("select", { class: "select", "aria-label": `Role for ${u.name}`,
          onchange: (e) => memberPatch(u.id, { role: e.target.value }) },
          el("option", { value: "staff", text: "Staff" }), el("option", { value: "admin", text: "Admin" }));
        role.value = u.role;
        actions.append(role, el("button", { class: "link", text: u.active ? "Deactivate" : "Reactivate",
          onclick: () => memberPatch(u.id, { active: !u.active }) }));
      } else actions.append(el("span", { class: "tag", text: u.role }));
      return el("div", { class: `member${u.active ? "" : " is-inactive"}` }, el("span", { class: "avatar", text: initials(u.name) }),
        el("div", {}, el("b", { text: u.name + (u.id === S.me.id ? " (you)" : "") }),
          el("small", { text: `${u.email} · ${u.last_login_at ? "last seen " + timeAgo(u.last_login_at) : "never signed in"}` })), actions);
    }));
  }
  async function memberPatch(id, body) { try { await api(`/api/team/${id}`, { method: "PATCH", body: JSON.stringify(body) }); await loadTeam(); } catch (e) { alert(e.message); } }
  $("member-form").addEventListener("submit", async (e) => {
    e.preventDefault(); $("m-err").textContent = "";
    try {
      await api("/api/team", { method: "POST", body: JSON.stringify({ name: $("m-name").value.trim(), email: $("m-email").value.trim(),
        role: $("m-role").value, password: $("m-password").value }) });
      e.target.reset(); await loadTeam();
    } catch (ex) { $("m-err").textContent = ex.message; }
  });
  $("pw-form").addEventListener("submit", async (e) => {
    e.preventDefault(); $("pw-err").textContent = "";
    try {
      await api("/api/me/password", { method: "POST", body: JSON.stringify({ current: $("pw-current").value, new: $("pw-new").value }) });
      location.replace("/login");
    } catch (ex) { $("pw-err").textContent = ex.message; }
  });

  $("logout").addEventListener("click", async () => { es?.close(); await api("/api/auth/logout", { method: "POST" }).catch(() => {}); location.replace("/login"); });
})();
