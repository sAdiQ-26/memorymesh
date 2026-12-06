// MemoryMesh UI: one static page, no build step. Talks to the FastAPI app that serves it.

const $ = (id) => document.getElementById(id);
const esc = (value) => String(value ?? "").replace(/[&<>"']/g,
  (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const when = (iso) => {
  if (!iso) return "now";
  return iso.slice(11, 16) === "00:00" || iso.length <= 10 ? iso.slice(0, 10)
    : iso.slice(0, 16).replace("T", " ");
};
const pct = (x) => `${Math.round(x * 100)}%`;
const scopeText = (ctx) => Object.entries(ctx || {}).map(([k, v]) => `${k}=${v}`).join(", ");

const STATUS_COLOURS = {
  active: "#2e9e5b", superseded: "#9aa3ad", refined: "#4a90d9", contested: "#e0572f",
  rejected: "#b3261e", retracted: "#c9ced6", stale: "#e6a700",
};
const STATUS_HELP = {
  active: "believed and current", superseded: "was true, replaced by a newer value",
  refined: "true, but a more specific claim exists", contested: "in an unresolved conflict",
  rejected: "stored but never believed", retracted: "lost a resolved conflict",
  stale: "depends on something that changed",
};
const EDGE_COLOURS = {
  SUPERSEDES: "#5b6672", REFINES: "#4a90d9", CONTRADICTS: "#e0572f", COEXISTS_WITH: "#2e9e5b",
  DEPENDS_ON: "#e6a700", DERIVED_FROM: "#8a63d2", SUPPORTS: "#c3c9d1", ABOUT: "#c3c9d1",
};
const EXAMPLES = [
  "What Python version does Server A use?",
  "What Python version did Server A use as of March 2025?",
  "What did the system believe on May 1 about Server A's Python version?",
  "Show the history of Server A's Python version",
  "Which Postgres version does Orders DB run in production?",
  "Where is Alice's office?",
  "Which team does Bob work in?",
  "Does Server A support legacy-auth-lib?",
];

let cy = null;
let clockNow = null;   // the API's "today" (ISO date), from /health
let travel = null;     // {subject, predicate, context, start} for the time slider
const DAY = 86400000;
const isoDay = (ms) => new Date(ms).toISOString().slice(0, 10);

// Which memory the page shows. "real" sends no header, and the server then always uses
// the real workspace. Only after "Load demo scenario" does the page send the demo header.
let workspace = "real";

async function api(path, options = {}) {
  const headers = { "Content-Type": "application/json" };
  if (workspace === "demo") headers["X-MemoryMesh-Workspace"] = "demo";
  const response = await fetch(path, { ...options, headers });
  const body = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = body && body.detail;
    throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail || body));
  }
  return body;
}

const pill = (status) => `<span class="pill ${esc(status)}">${esc(status)}</span>`;
const bar = (x) => `<div class="bar" title="${pct(x)}"><div style="width:${pct(x)}"></div></div>`;
const claimLink = (id) => `<a href="#" data-claim="${id}">#${id}</a>`;

function showTab(name) {
  document.querySelectorAll("#tabs button").forEach(
    (b) => b.classList.toggle("active", b.dataset.tab === name));
  document.querySelectorAll(".tab-body").forEach(
    (el) => el.classList.toggle("hidden", el.id !== `tab-${name}`));
}

// ---- graph -----------------------------------------------------------------

function graphStyle() {
  return [
    { selector: "node", style: {
      label: "data(label)", "font-size": 10, "text-wrap": "wrap", "text-max-width": 120,
      "text-valign": "bottom", "text-margin-y": 4, color: "#1c2430" } },
    { selector: 'node[kind="entity"]', style: {
      shape: "round-rectangle", "background-color": "#1c2430", color: "#fff",
      "text-valign": "center", "text-margin-y": 0, "font-size": 12, "font-weight": 600,
      width: (n) => Math.max(70, n.data("label").length * 8 + 20), height: 30 } },
    { selector: 'node[kind="source"]', style: {
      shape: "diamond", "background-color": "#8a63d2", width: 22, height: 22 } },
    { selector: 'node[kind="claim"]', style: {
      "background-color": (n) => STATUS_COLOURS[n.data("display_status")] || "#999",
      width: (n) => 18 + 22 * n.data("confidence"),
      height: (n) => 18 + 22 * n.data("confidence") } },
    { selector: 'node[display_status="rejected"], node[display_status="retracted"]', style: {
      "background-opacity": 0.25, "border-width": 2, "border-style": "dashed",
      "border-color": (n) => STATUS_COLOURS[n.data("display_status")] } },
    { selector: "node:selected", style: { "border-width": 3, "border-color": "#2456c9",
      "border-style": "solid" } },
    { selector: "edge", style: {
      width: 1.5, "curve-style": "bezier", "target-arrow-shape": "triangle",
      "line-color": (e) => EDGE_COLOURS[e.data("type")] || "#999",
      "target-arrow-color": (e) => EDGE_COLOURS[e.data("type")] || "#999",
      label: (e) => (e.data("type") === "ABOUT" || e.data("type") === "SUPPORTS"
        ? "" : e.data("type").toLowerCase().replace("_", " ")),
      "font-size": 8, color: "#66707d", "text-rotation": "autorotate",
      "text-background-color": "#f5f6f8", "text-background-opacity": 1 } },
    { selector: 'edge[type="CONTRADICTS"]', style: { "line-style": "dashed", width: 2.5 } },
    { selector: 'edge[type="DEPENDS_ON"]', style: { "line-style": "dotted", width: 2.5 } },
    { selector: 'edge[type="ABOUT"]', style: { "target-arrow-shape": "none", width: 1 } },
  ];
}

async function loadGraph() {
  const data = await api("/graph");
  const showSources = $("show-sources").checked;
  const showInactive = $("show-inactive").checked;
  const inactive = new Set(["superseded", "rejected", "retracted", "refined"]);
  const nodes = data.nodes.filter((n) => {
    if (n.data.kind === "source") return showSources;
    if (n.data.kind === "claim") return showInactive || !inactive.has(n.data.display_status);
    return true;
  });
  const ids = new Set(nodes.map((n) => n.data.id));
  const edges = data.edges.filter((e) => ids.has(e.data.source) && ids.has(e.data.target));
  $("graph-empty").classList.toggle("hidden", data.nodes.length > 0);

  if (typeof cytoscape === "undefined") {
    $("graph").innerHTML = '<p class="hint" style="padding:16px">The graph library ' +
      "(Cytoscape.js, loaded from a CDN) is not available. The panels on the right still work.</p>";
    return;
  }
  if (!cy) {
    cy = cytoscape({ container: $("graph"), style: graphStyle(), wheelSensitivity: 0.3 });
    cy.on("tap", "node", (event) => {
      const node = event.target.data();
      if (node.kind === "claim") showClaim(node.ref);
      if (node.kind === "entity") showEntity(node.ref);
    });
  }
  cy.elements().remove();
  cy.add([...nodes, ...edges]);
  runLayout();
}

function runLayout() {
  if (!cy) return;
  cy.layout({ name: "cose", animate: false, padding: 30, nodeRepulsion: () => 40000,
              idealEdgeLength: () => 110, nodeOverlap: 30, componentSpacing: 90 }).run();
}

function renderLegend() {
  $("legend").innerHTML = Object.entries(STATUS_COLOURS).map(([status, colour]) =>
    `<span title="${esc(STATUS_HELP[status])}"><i class="dot" style="background:${colour}"></i>` +
    `${status}</span>`).join("");
}

// ---- claim and entity detail -------------------------------------------------

async function showClaim(id) {
  showTab("detail");
  const d = await api(`/claims/${id}`);
  const c = d.claim;
  const display = c.is_stale && ["active", "superseded", "refined", "contested"].includes(c.status)
    ? "stale" : c.status;
  const scope = scopeText(c.context);
  const delta = (log) => {
    const before = log.confidence_before[c.id], after = log.confidence_after[c.id];
    if (after === undefined || before === after) return "";
    return before === undefined ? `confidence set to ${after.toFixed(2)}`
      : `confidence ${before.toFixed(2)} → ${after.toFixed(2)}`;
  };
  $("tab-detail").innerHTML = `
    <div class="meta">Claim #${c.id} · ${esc(c.subject)} · <code>${esc(c.predicate)}</code></div>
    <div class="value">${esc(c.value)} ${pill(display)}
      ${display === "stale" ? pill(c.status) : ""}</div>
    <div class="meta">valid ${when(c.valid_from)} to ${when(c.valid_to)}
      ${scope ? ` · scope ${esc(scope)}` : ""} · learned ${when(c.recorded_at)}</div>
    <div class="row" style="align-items:center;margin-top:6px">
      <span class="meta" style="flex:0 0 auto">stored confidence ${c.confidence.toFixed(2)}</span>
      ${bar(c.confidence)}</div>
    ${c.is_stale ? `<div class="note warn"><b>Stale:</b> ${esc(c.stale_reason)}</div>` : ""}
    ${c.rejection_reason
      ? `<div class="note rejected"><b>Rejected:</b> ${esc(c.rejection_reason)}</div>` : ""}

    <h3>Provenance (${d.evidence.length} piece${d.evidence.length === 1 ? "" : "s"} of evidence)</h3>
    <table><tr><th>Source</th><th>Reliability</th><th>Said</th><th>Learned</th></tr>
      ${d.evidence.map((e) => `<tr><td>${esc(e.source.name)}<div class="meta">${esc(e.source.kind)}
        </div></td><td>${e.source.reliability.toFixed(2)}<div class="meta">× extraction
        ${e.extraction_confidence.toFixed(2)}</div></td><td>“${esc(e.raw_text)}”</td>
        <td>${when(e.recorded_at)}</td></tr>`).join("")}</table>

    <h3>Decision history</h3>
    ${d.decisions.map((log) => `<div class="card">
        <span class="pill action">${esc(log.action)}</span> <code>${esc(log.rule)}</code>
        <span class="meta">· ${when(log.recorded_at)}</span>
        <div>${esc(log.reason)}</div><div class="meta">${delta(log)}</div></div>`).join("")}

    <h3>Revisions (what the system believed about this claim, over time)</h3>
    <table><tr><th>Recorded</th><th>Status</th><th>Valid</th><th>Conf.</th></tr>
      ${d.revisions.map((r) => `<tr><td>${when(r.recorded_at)}</td>
        <td>${pill(r.status)}${r.is_stale ? " " + pill("stale") : ""}</td>
        <td>${when(r.valid_from)} to ${when(r.valid_to)}</td>
        <td>${r.confidence.toFixed(2)}</td></tr>`).join("")}</table>

    <h3>Connections</h3>
    ${d.lineage.length > 1 ? `<div>Timeline: ${d.lineage.map(claimLink).join(" → ")}</div>` : ""}
    ${d.dependencies.map((dep) => `<div>Depends on: ${esc(dep.on_entity)}
      <code>${esc(dep.on_predicate)} ${esc(dep.operator)} ${esc(dep.value)}</code></div>`).join("")}
    ${d.dependents.length
      ? `<div>Claims that rest on this one: ${d.dependents.map(claimLink).join(", ")}</div>` : ""}
    ${d.edges.filter((e) => e.src_kind === "claim" && e.dst_kind === "claim").map((e) =>
      `<div class="meta">${claimLink(e.src_id)} ${esc(e.type)} ${claimLink(e.dst_id)}</div>`)
      .join("")}`;
  if (cy) { cy.elements().unselect(); cy.getElementById(`claim:${id}`).select(); }
}

async function showEntity(id) {
  showTab("detail");
  const data = await api(`/entities/${id}/timeline`);
  const entity = data.entity;
  const rows = data.timeline.map((t) => `<tr class="clickable" data-claim="${t.claim_id}">
    <td><code>${esc(t.predicate)}</code>${Object.keys(t.context).length
      ? `<div class="meta">${esc(scopeText(t.context))}</div>` : ""}</td>
    <td><b>${esc(t.value)}</b></td><td>${when(t.valid_from)} to ${when(t.valid_to)}</td>
    <td>${pill(t.is_stale && t.status !== "rejected" && t.status !== "retracted"
      ? "stale" : t.status)}</td><td>${t.confidence.toFixed(2)}</td></tr>`).join("");
  $("tab-detail").innerHTML = `
    <div class="meta">Entity #${entity.id} · ${esc(entity.type)}</div>
    <div class="value">${esc(entity.canonical_name)}</div>
    <div class="meta">${entity.aliases.length ? `also known as ${esc(entity.aliases.join(", "))}` : ""}
      ${entity.exists_from ? ` · exists since ${when(entity.exists_from)}` : ""}</div>
    <h3>Everything recorded about it</h3>
    <table><tr><th>Predicate</th><th>Value</th><th>Valid</th><th>Status</th><th>Conf.</th></tr>
      ${rows}</table>`;
}

// ---- ask ---------------------------------------------------------------------

function answerCard(a) {
  if (!a.found) return `<div class="card"><div class="hint">${esc(a.text)}</div></div>`;
  const item = (i, big) => `
    <div class="${big ? "value" : ""}">${esc(i.value)} ${pill(i.is_stale ? "stale" : i.status)}</div>
    <div class="meta">valid ${when(i.valid_from)} to ${when(i.valid_to)}
      ${scopeText(i.context) ? ` · scope ${esc(scopeText(i.context))}` : ""}
      · confidence ${i.confidence.toFixed(2)}
      · ${i.sources.map((s) => esc(s.name)).join(", ")}</div>`;
  return `<div class="card clickable" data-claim="${a.answer.claim_id}">
    <div class="meta">${esc(a.subject)} · <code>${esc(a.predicate)}</code>
      · as of ${when(a.as_of_valid_time)}${a.as_of_record_time
        ? `, using only what was known on ${when(a.as_of_record_time)}` : ""}</div>
    ${item(a.answer, true)}
    ${a.alternatives.map((i) => `<div style="margin-top:6px">${item(i, false)}</div>`).join("")}
    ${a.open_conflicts.map((c) => `<div class="note conflict">Unresolved conflict: another
      claim says <b>${esc(c.other_value)}</b> (${esc(c.other_sources.join(", "))}).</div>`).join("")}
    ${a.answer.is_stale ? `<div class="note warn">Flagged stale:
      ${esc(a.answer.stale_reason)}</div>` : ""}
    ${a.rejected_challenges.map((r) => `<div class="note rejected">Not believed:
      ${esc(r)}</div>`).join("")}
    ${uncertaintyNote(a.uncertainty)}
    ${a.answer.evidence.map((e) => `<div class="meta evidence">“${esc(e.quote)}” · ${esc(e.source)}
      ${e.hedged ? " · hedged" : ""}</div>`).join("")}
  </div>`;
}

// Conflicts and staleness have their own notes above; the rest of the reasons go here.
function uncertaintyNote(reasons) {
  const rest = (reasons || []).filter((r) => !r.startsWith("unresolved conflict")
    && !r.startsWith("flagged stale"));
  return rest.length ? `<div class="note warn">Uncertain: ${esc(rest.join("; "))}.</div>` : "";
}

async function ask(question) {
  $("question").value = question;
  const out = $("ask-result");
  try {
    const r = await api(`/query?q=${encodeURIComponent(question)}`);
    const p = r.parsed;
    const scope = scopeText(p.context || {});
    let html = `<div class="meta" style="margin-bottom:8px">Read as a <b>${esc(r.question_type)}</b>
      question: subject <b>${esc(p.subject || "unknown")}</b>, predicate
      <code>${esc(p.predicate || "any")}</code>${scope ? `, scope <b>${esc(scope)}</b>` : ""},
      valid time <b>${p.as_of_valid_time ? when(p.as_of_valid_time) : "now"}</b>,
      knowledge as of <b>${p.as_of_record_time ? when(p.as_of_record_time) : "today"}</b></div>`;
    if (r.abstained) {
      html += `<div class="note warn">No answer: ${esc(r.abstain_reason ||
        "nothing in memory answers that question")}</div>`;
    } else if (p.mode === "history") {
      html += `<table><tr><th>Value</th><th>Valid</th><th>Status</th><th>Conf.</th>
        <th>Sources</th></tr>${r.history.map((t) => `<tr class="clickable"
        data-claim="${t.claim_id}"><td><b>${esc(t.value)}</b></td>
        <td>${when(t.valid_from)} to ${when(t.valid_to)}</td><td>${pill(t.status)}</td>
        <td>${t.confidence.toFixed(2)}</td><td>${esc(t.sources.join(", "))}</td></tr>`).join("")}
        </table>`;
      if (!r.history.length) html += '<p class="hint">Nothing recorded.</p>';
    } else {
      html += r.answers.map(answerCard).join("") ||
        '<p class="hint">Nothing in memory matches that question.</p>';
    }
    out.innerHTML = html;
    await setupTimeTravel(p);
  } catch (error) {
    out.innerHTML = `<p class="error">${esc(error.message)}</p>`;
  }
}

// ---- time slider ---------------------------------------------------------------

async function setupTimeTravel(parsed) {
  const panel = $("time-travel");
  travel = null;
  panel.classList.add("hidden");
  if (!parsed.subject || !parsed.predicate || parsed.mode === "history" || !clockNow) return;
  const entities = await api("/entities");
  const entity = entities.find((e) => e.canonical_name === parsed.subject);
  if (!entity) return;
  const data = await api(`/entities/${entity.id}/timeline?predicate=` +
    encodeURIComponent(parsed.predicate));
  if (!data.timeline.length) return;
  const starts = data.timeline.flatMap((t) => [t.valid_from, t.recorded_at])
    .map((iso) => Date.parse(iso.slice(0, 10)));
  const start = Math.min(...starts);
  const end = Date.parse(clockNow);
  if (!(end > start)) return;
  const asked = parsed.as_of_record_time || parsed.as_of_valid_time;
  const range = $("tt-range");
  range.max = String(Math.round((end - start) / DAY));
  range.value = asked ? String(Math.round((Date.parse(asked.slice(0, 10)) - start) / DAY))
    : range.max;
  $("tt-record").checked = Boolean(parsed.as_of_record_time);
  $("tt-marks").innerHTML = [...new Set(data.timeline
    .filter((t) => !["rejected", "retracted"].includes(t.status))
    .flatMap((t) => [t.valid_from, t.valid_to]).filter(Boolean)
    .map((iso) => Math.round((Date.parse(iso.slice(0, 10)) - start) / DAY)))]
    .map((d) => `<option value="${d}"></option>`).join("");
  travel = { subject: parsed.subject, predicate: parsed.predicate,
             context: parsed.context || {}, start };
  $("tt-date").textContent = isoDay(start + Number(range.value) * DAY);
  panel.classList.remove("hidden");
}

let travelTimer = null;
async function timeTravel() {
  if (!travel) return;
  const day = isoDay(travel.start + Number($("tt-range").value) * DAY);
  const known = $("tt-record").checked;
  $("tt-date").textContent = day;
  const params = new URLSearchParams({ subject: travel.subject, predicate: travel.predicate,
                                       as_of_valid_time: day });
  if (known) params.set("as_of_record_time", day);
  const scope = scopeText(travel.context);
  if (scope) params.set("context", scope);
  try {
    const r = await api(`/query?${params}`);
    $("ask-result").innerHTML = `<div class="meta" style="margin-bottom:8px">Time slider:
      ${esc(travel.subject)} · <code>${esc(travel.predicate)}</code> · valid on <b>${day}</b>,
      knowledge as of <b>${known ? day : "today"}</b></div>` +
      (r.answers.map(answerCard).join("") || '<p class="hint">Nothing known.</p>');
  } catch (error) {
    $("ask-result").innerHTML = `<p class="error">${esc(error.message)}</p>`;
  }
}
const scheduleTimeTravel = () => {
  clearTimeout(travelTimer);
  travelTimer = setTimeout(timeTravel, 120);
};

// ---- conflicts, decisions ------------------------------------------------------

async function loadConflicts() {
  const conflicts = await api("/conflicts?status=all");
  const open = conflicts.filter((c) => c.status === "open");
  $("conflict-count").textContent = open.length || "";
  const side = (label, c) => `<div>${label}: ${claimLink(c.id)} <b>${esc(c.value)}</b>
    <span class="meta">from ${esc(c.source.name)} (reliability ${c.source.reliability.toFixed(2)}),
    confidence ${c.confidence.toFixed(2)}</span></div>`;
  $("tab-conflicts").innerHTML = conflicts.length ? conflicts.map((c) => `<div class="card">
      <div class="meta">Conflict #${c.id} · ${esc(c.claim_a.subject)} ·
        <code>${esc(c.claim_a.predicate)}</code> · detected ${when(c.detected_at)}
        ${c.status === "open" ? pill("contested") : `<span class="pill action">resolved</span>`}</div>
      ${side("A (existing)", c.claim_a)}${side("B (incoming)", c.claim_b)}
      ${c.status === "open" ? `<div class="actions">
          <button data-resolve="${c.id}" data-how="keep_a">Keep A</button>
          <button data-resolve="${c.id}" data-how="keep_b">Keep B</button>
          <button data-resolve="${c.id}" data-how="keep_both">Both are true</button></div>`
        : `<div class="meta">resolved ${when(c.resolved_at)}: ${esc(c.resolution)}</div>`}
    </div>`).join("") : '<p class="hint">No conflicts recorded.</p>';
}

async function loadDecisions() {
  const logs = await api("/decisions?limit=200");
  $("tab-decisions").innerHTML = logs.length ? `<p class="hint">Audit log, newest first.
    Every change to memory writes one row.</p>` + logs.map((log) => `<div class="card">
      <span class="pill action">${esc(log.action)}</span> <code>${esc(log.rule)}</code>
      <span class="meta">· ${when(log.recorded_at)}
        ${log.new_claim_id ? ` · new claim ${claimLink(log.new_claim_id)}` : ""}</span>
      ${log.input_text ? `<div class="meta">“${esc(log.input_text)}”</div>` : ""}
      <div>${esc(log.reason)}</div>
      ${log.action === "UNPARSED" ? `<button type="button" data-retry="${log.id}">Retry</button>`
        : ""}</div>`).join("") : '<p class="hint">No decisions yet.</p>';
}

// ---- demo ----------------------------------------------------------------------

function renderDemo(report) {
  $("tab-demo").innerHTML = `
    <div class="note ${report.passed ? "ok" : "bad"}">${report.checks_passed} of
      ${report.checks_total} expectations met. Simulated today: ${esc(report.now)}.</div>
    ${report.steps.map((s) => `<div class="card">
      <div class="meta">Step ${s.index} · case ${s.case} · ${esc(s.title)}</div>
      <div>${s.kind === "ingest" ? `<span class="meta">${esc(s.source)}, ${esc(s.recorded_at)}:</span>
        “${esc(s.text)}”` : `<b>Q:</b> ${esc(s.text)}`}</div>
      <div><span class="pill action">${esc(s.outcome)}</span></div>
      ${s.details.map((line) => `<div class="meta">${esc(line)}</div>`).join("")}
      ${s.checks.map(([text, ok]) => `<div class="meta">${ok ? "✓" : "✗ MISMATCH:"}
        ${esc(text)}</div>`).join("")}</div>`).join("")}`;
}

// ---- wiring --------------------------------------------------------------------

async function refresh() {
  const health = await api("/health");
  const demo = health.workspace === "demo";
  $("workspace").textContent = demo ? "Demo data (in memory)" : "Your data";
  $("workspace").classList.toggle("demo", demo);
  $("run-demo").classList.toggle("hidden", demo);
  $("exit-demo").classList.toggle("hidden", !demo);
  clockNow = health.clock.now.slice(0, 10);
  $("clock").textContent = (health.clock.simulated ? "Simulated today: " : "Today: ") +
    clockNow;
  $("extractor").textContent = `extractor: ${health.extractor}`;
  await Promise.all([loadGraph(), loadConflicts(), loadDecisions()]);
}

async function busy(button, work) {
  button.disabled = true;
  try { await work(); } catch (error) { alert(error.message); } finally { button.disabled = false; }
}

document.addEventListener("click", (event) => {
  const claim = event.target.closest("[data-claim]");
  if (claim) { event.preventDefault(); showClaim(Number(claim.dataset.claim)); return; }
  const retry = event.target.closest("[data-retry]");
  if (retry) { busy(retry, () => retrySegment(retry)); return; }
  const resolve = event.target.closest("[data-resolve]");
  if (resolve) {
    busy(resolve, async () => {
      await api(`/conflicts/${resolve.dataset.resolve}/resolve`, {
        method: "POST", body: JSON.stringify({ resolution: resolve.dataset.how }) });
      await refresh();
    });
  }
});

$("tabs").addEventListener("click", (event) => {
  const button = event.target.closest("button[data-tab]");
  if (button) showTab(button.dataset.tab);
});
$("ask-form").addEventListener("submit", (event) => {
  event.preventDefault();
  if ($("question").value.trim()) ask($("question").value.trim());
});
$("examples").innerHTML = EXAMPLES.map((q) => `<button type="button">${esc(q)}</button>`).join("");
$("examples").addEventListener("click", (event) => {
  if (event.target.tagName === "BUTTON") ask(event.target.textContent);
});
$("show-sources").addEventListener("change", loadGraph);
$("show-inactive").addEventListener("change", loadGraph);
$("relayout").addEventListener("click", runLayout);

function clearPanels() {
  travel = null;
  $("time-travel").classList.add("hidden");
  $("ask-result").innerHTML = "";
  $("tab-detail").innerHTML = '<p class="hint">Click a claim or an entity in the graph.</p>';
  $("tab-demo").innerHTML = '<p class="hint">Load the demo scenario to see each statement ' +
    "and the decision it led to.</p>";
}

$("run-demo").addEventListener("click", (event) => busy(event.target, async () => {
  const report = await api("/demo/run", { method: "POST" });   // demo workspace only
  workspace = "demo";
  clearPanels();
  renderDemo(report);
  await refresh();
  showTab("demo");
}));
$("exit-demo").addEventListener("click", (event) => busy(event.target, async () => {
  await api("/demo/reset", { method: "POST" });   // empties the demo workspace only
  workspace = "real";
  clearPanels();
  await refresh();
}));

$("add-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const context = {};
  for (const part of $("add-context").value.split(",")) {
    const [key, value] = part.split("=").map((s) => s && s.trim());
    if (key && value) context[key] = value;
  }
  const body = {
    text: $("add-text").value, context,
    source: { name: $("add-source").value.trim(), kind: $("add-kind").value },
  };
  if ($("add-event").value) body.event_time = `${$("add-event").value}T00:00:00`;
  const out = $("add-result");
  try {
    const response = await api("/ingest", { method: "POST", body: JSON.stringify(body) });
    out.innerHTML = renderIngest(response);
    await refresh();
  } catch (error) {
    out.innerHTML = `<p class="error">${esc(error.message)}</p>`;
  }
});

// One card per claim or segment. Segments that were not understood keep their text in
// the audit log and can be retried here, as they were or edited.
function renderIngest(response) {
  const s = response.summary;
  const banner = !s.not_understood ? "" : `<div class="note warn">
    <b>${s.partial ? "Partially stored" : "Nothing stored"}:</b> ${s.not_understood} of
    ${s.segments} segment${s.segments === 1 ? "" : "s"} not understood. Edit and retry below;
    the original text stays in the Decisions log.</div>`;
  return banner + response.results.map((r) => {
    const failed = r.outcome === "unparsed" || r.outcome === "ambiguous";
    const seg = r.segment && r.segment.of > 1
      ? `segment ${r.segment.index} of ${r.segment.of}: ` : "";
    return `<div class="card">
      <span class="pill outcome ${esc(r.outcome)}">${esc(r.outcome)}</span>
      <span class="pill action">${esc(r.decision.action)}</span>
      <code>${esc(r.decision.rule)}</code>
      ${r.extraction_method && !failed ? ` · extracted by ${esc(r.extraction_method)}` : ""}
      ${r.claim_id ? ` · claim ${claimLink(r.claim_id)}` : ""}
      ${r.segment ? `<div class="meta">${seg}“${esc(r.segment.text)}”</div>` : ""}
      <div>${esc(r.decision.reason)}</div>
      ${failed ? `<div class="retry"><input data-retry-text="${r.decision.id}"
        value="${esc(r.segment ? r.segment.text : "")}">
        <button type="button" data-retry="${r.decision.id}">Retry</button></div>` : ""}
      ${r.follow_ups.map((f) => `<div class="note warn"><b>${esc(f.action)}:</b>
        ${esc(f.reason)}</div>`).join("")}</div>`;
  }).join("");
}

async function retrySegment(button) {
  const id = button.dataset.retry;
  const input = document.querySelector(`[data-retry-text="${id}"]`);
  const body = input ? { text: input.value } : {};
  const response = await api(`/ingest/retry/${id}`, { method: "POST", body: JSON.stringify(body) });
  $("add-result").innerHTML = renderIngest(response);
  showTab("add");
  await refresh();
}

$("tt-range").addEventListener("input", scheduleTimeTravel);
$("tt-record").addEventListener("change", timeTravel);

renderLegend();
refresh().catch((error) => { $("clock").textContent = `API error: ${error.message}`; });
