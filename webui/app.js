"use strict";
/* ERP Autoflow GUI. Plain JS, no libraries. All text from PDFs is inserted with textContent (never innerHTML). */
const $ = (s, r = document) => r.querySelector(s);
function h(tag, attrs, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === false || v == null) continue;
    if (k === "class") e.className = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (k === "value") e.value = v;
    else e.setAttribute(k, v === true ? "" : v);
  }
  for (const c of kids.flat()) if (c != null && c !== false) e.append(c.nodeType ? c : document.createTextNode(String(c)));
  return e;
}
async function api(path, method = "GET", body) {
  const r = await fetch("/api/" + path, { method, headers: body ? { "Content-Type": "application/json" } : {}, body: body ? JSON.stringify(body) : undefined });
  const t = await r.text();
  let j = null; try { j = JSON.parse(t); } catch (_) {}
  if (!r.ok) throw new Error((j && j.detail) ? (typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail)) : (t || r.statusText));
  return j;
}
const when = ts => ts ? new Date(ts * 1000).toLocaleString() : "";
const BSTAT = { queued: "Waiting in queue", running: "Running", paused: "Paused", stopped: "Emergency stopped", completed: "Completed", cancelled: "Cancelled" };
const STATE = { idle: "No batch running", stopped: "Emergency stopped", paused: "Paused", running: "Running" };
const bname = id => id.slice(0, 10) + " " + id.slice(11, 19).replace(/-/g, ":") + (id.length > 19 ? " (" + id.slice(20) + ")" : "");
const fileBatch = { v: "" };
const TITLES = { home: "Home", check: "Needs you", batches: "History", files: "Files", formats: "Buyer formats", settings: "Settings", log: "Activity log", claude: "Claude" };
const STATUS_TEXT = { new: "Waiting to be read", needs_format: "New format: waiting for approval", needs_review: "Needs your check", ready: "Ready to enter",
  entering: "Entering now", rehearsed: "Rehearsed (not saved)", entered: "Entered", failed: "Failed", duplicate_file: "Same file again", skipped: "Skipped", error: "Error" };
const LABELS = {"po_number": "PO Number", "po_date": "PO Date", "ship_date": "Ship Date", "del_date": "Delivery Date", "season": "Season", "buyer": "Buyer", "brand_text": "Brand (as printed)", "brand_name": "Brand", "brand_code": "Brand Code", "currency": "Currency", "terms": "Terms", "order_kind": "Order Type", "call_order": "Call Order", "total_amount": "Total Amount", "unit_label": "Order Unit", "description": "Description", "certification": "Certification", "ref_no": "Ref No", "destination": "Destination", "load_port": "Load Port", "assort_no": "Assortment No", "allowance": "Allowance", "style": "Style", "style_code": "Style No", "style_text": "Style (as printed)", "article": "Article", "article_no": "Article No", "colour": "Colour", "qty": "Quantity", "unit_price": "Unit Price", "line_total": "Line Total", "price_by_size": "Price by Size", "sizes": "Sizes", "rate": "Rate"};
const nice = k => { k = String(k).split(".").pop(); return LABELS[k] || k.replace(/_/g, " ").replace(/\b\w/g, c => c.toUpperCase()); };
const human = t => String(t == null ? "" : t).replace(/lines\[(\d+)\]\.([a-z_]+)/g, (m, n, k) => "line " + (+n + 1) + " " + nice(k)).replace(/(?:header|lines?)\.([a-z_]+)/g, (m, k) => nice(k))
  .replace(/(^|[^A-Za-z])([a-z]+(?:_[a-z]+)+)(?![A-Za-z])/g, (m, a, k) => a + nice(k));
let tick = 0, S = null, tab = "home", busy = false, open = null;   // open = {type, id} being worked on: the page does not refresh over it

// ------------------------------------------------------------------ tabs and refresh
$("#tabs").addEventListener("click", e => { const b = e.target.closest("button"); if (b) show(b.dataset.tab); });
function show(t) {
  tab = t; open = null;
  $("#pagetitle").textContent = TITLES[t] || t;
  document.querySelectorAll("#tabs button").forEach(b => b.classList.toggle("on", b.dataset.tab === t));
  document.querySelectorAll("main > section").forEach(s => s.hidden = s.id !== "tab-" + t);
  render(true);
}
async function refresh() {
  try { S = await api("status"); } catch (e) { S = null; }
  renderTop();
  tick++;
  if (!open && (tab === "home" || tick % 5 === 0)) render(false);
}
function renderTop() {
  const p = $("#runpill");
  if (!S) { p.textContent = "Not connected"; p.className = "pill"; return; }
  p.textContent = STATE[S.run_state] || S.run_state; p.className = "pill " + (S.run_state === "running" ? "running" : (S.run_state === "paused" || S.run_state === "stopped") ? "idle" : "");
  const m = $("#modepill"); m.textContent = S.rehearsal ? "Practice run: nothing is saved in the ERP" : "LIVE: records are saved in the ERP"; m.className = "pill-s " + (S.rehearsal ? "" : "livemode");
  $("#sub").textContent = S.version ? "version " + S.version : "";
  const n = S.needs.approve + S.needs.paste + S.needs.review + S.needs.failed;
  $("#needn").textContent = n ? "(" + n + ")" : "";
  const b = $("#banner");
  if (S.last_error) { b.hidden = false; b.replaceChildren(h("b", {}, "The queue stopped: "), S.last_error, h("div", { class: "note" }, "Fix the problem (or check the ERP), then press Resume.")); }
  else b.hidden = true;
}
function render(force) {
  if (!S) return;
  const f = { home, check, batches, files, formats, settings, log, claude }[tab];
  if (f) f(force);
}
setInterval(refresh, 2000);

function fail(e) { alert(e.message || String(e)); }
async function act(fn) { if (busy) return; busy = true; try { await fn(); } catch (e) { fail(e); } finally { busy = false; await refresh(); render(true); } }

// ------------------------------------------------------------------ home
async function batchAct(id, action, ask) {
  if (ask && !confirm(ask)) return;
  await act(() => api("batches/" + encodeURIComponent(id) + "/" + action, "POST"));
}
function tile(k, v, sub, warn) { return h("div", { class: "tile" + (warn ? " warn" : "") }, h("div", { class: "k" }, k), h("div", { class: "v" }, v), h("div", { class: "s" }, sub)); }
function when2(ts) { return ts ? new Date(ts * 1000).toLocaleString([], { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : ""; }
function batchCounts(b) {
  const c = b.counts || {}, bits = [];
  if (b.done) bits.push(b.done + (S.rehearsal || b.practised ? " practised" : " entered"));
  for (const [k, t] of [["ready", "ready"], ["entering", "entering"], ["new", "being read"], ["needs_format", "new format to approve"], ["needs_review", "to check"], ["failed", "failed"], ["skipped", "skipped"], ["duplicate_file", "repeated files"]])
    if (c[k]) bits.push(c[k] + " " + t);
  return bits.join("  ·  ") || "no files";
}
function home() {
  const root = $("#tab-home"), s = S;
  const act_ = s.batches.find(b => ["running", "paused", "stopped"].includes(b.status));
  const queued = s.batches.filter(b => b.status === "queued");
  const rest = s.batches.filter(b => !["running", "paused", "stopped", "queued"].includes(b.status)).slice(0, 6);
  const mode = s.rehearsal
    ? h("button", { onclick: () => goLive() }, "Switch to LIVE (save in ERP)…")
    : h("button", { onclick: () => act(() => api("mode", "POST", { rehearsal: true })) }, "Back to practice run");
  const cards = [];
  const nd0 = s.needs, needN = nd0.approve + nd0.paste + nd0.review + nd0.failed;
  cards.push(h("div", { class: "tiles" },
    tile("Batch", act_ ? BSTAT[act_.status] : "None running", act_ ? bname(act_.id) : "drop PDFs in the inbox", false),
    tile("Done in this batch", act_ ? act_.done + " / " + act_.total : "–", s.rehearsal ? "practised, not saved" : "entered in the ERP", false),
    tile("Waiting in queue", String(queued.length), queued.length ? queued.reduce((a, b) => a + b.total, 0) + " file(s)" : "nothing waiting", false),
    tile("Needs you", String(needN), needN ? "open the Needs you page" : "all clear", needN > 0)));

  // the batch being worked on
  if (act_) {
    const b = act_, st = b.status, pct = b.total ? Math.round(100 * b.done / b.total) : 0;
    const btn = (label, action, on, cls, ask, why) => h("button", { class: cls || "", disabled: !on, title: on ? "" : why, onclick: () => batchAct(b.id, action, ask) }, label);
    cards.push(h("div", { class: "card" },
      h("div", { class: "card-h" },
        h("div", {}, h("div", { class: "card-t" }, "Batch " + bname(b.id)), h("div", { class: "mut small" }, "Created " + when2(b.created) + (b.started ? "  ·  Started " + when2(b.started) : ""))),
        h("span", { class: "pill " + (st === "running" ? "running" : "idle") }, BSTAT[st])),
      h("div", { class: "titlerow" }, h("span", { class: "big" }, b.done + " / " + b.total), h("span", { class: "mut" }, (s.rehearsal ? "practised" : "entered") + " (" + pct + "%)")),
      h("div", { class: "bar mt-s" }, h("i", { class: "done", style: "width:" + pct + "%" })),
      h("div", { class: "counts" }, batchCounts(b)),
      s.current ? h("div", { class: "note" }, "Now entering: " + s.current) : null,
      b.pause_reason && st !== "running" ? h("div", { class: "note" }, h("b", {}, "Why it is " + BSTAT[st].toLowerCase() + ": "), b.pause_reason) : null,
      b.needs_you && st === "running" ? h("div", { class: "note" }, b.needs_you + " file(s) are waiting for you under Needs you; the batch carries on with the rest.") : null,
      s.erp_closed_pause ? h("div", { class: "note" }, h("button", { class: "primary", onclick: () => act(() => api("erp/open", "POST")) }, "Open ERP and continue"), "  The ERP window was closed. Nothing was saved for the order that was open.") : null,
      h("div", { class: "btnrow bigbtns mt-s" },
        btn("Pause", "pause", st === "running", "", null, "Only a running batch can be paused"),
        btn("Resume", "resume", st === "paused", st === "paused" ? "primary" : "", null, "Only a paused batch can be resumed"),
        btn("Continue", "continue", st === "stopped", st === "stopped" ? "primary" : "", "Continue this batch?\n\nCheck the ERP first: the order that was being typed when you pressed Emergency stop may be half done.", "Only after an emergency stop"),
        btn("Emergency stop", "stop", st === "running" || st === "paused", "danger", "Emergency stop?\n\nThe order being typed is abandoned if Save was not pressed yet.", "Nothing is running"),
        btn("Cancel batch", "cancel", st !== "running", "", "Cancel this batch?\n\nOrders already entered stay in the ERP. The rest of the batch will NOT be entered.", "Pause the batch first"))));
  } else {
    const first = queued[0];
    cards.push(h("div", { class: "card" },
      h("div", { class: "card-h" }, h("div", { class: "card-t" }, "No batch is running")),
      first ? h("p", { class: "mut" }, "Next in the queue: batch " + bname(first.id) + " with " + first.total + " file(s).") : h("p", { class: "mut" }, "Drop PDF files into the inbox folder. Each drop becomes a batch."),
      h("div", { class: "btnrow bigbtns" }, h("button", { class: "primary", disabled: !first, onclick: () => first && batchAct(first.id, "start") }, "Start"),
        h("button", { disabled: true }, "Pause"), h("button", { disabled: true }, "Resume"), h("button", { disabled: true }, "Continue"), h("button", { class: "danger", disabled: true }, "Emergency stop"))));
  }
  cards.push(h("div", { class: "card" }, h("div", { class: "card-h" }, h("div", { class: "card-t" }, "Mode"),
    h("div", { class: "btnrow" }, mode, h("button", { class: s.erp_closed_pause ? "primary" : "", title: "Opens the ERP window (signed in) and carries on if the batch stopped because the window was closed", onclick: () => act(() => api("erp/open", "POST")) }, s.erp_window ? "Show ERP window" : "Open ERP"), h("button", { onclick: () => act(() => api("open-folder/inbox", "POST")) }, "Open inbox folder"), h("button", { onclick: () => act(() => api("rescan", "POST")) }, "Look for new files"))),
    h("p", { class: "note" }, "Drop PDFs into the inbox folder: " + s.inbox + ". They move into the queue straight away, one batch per drop.")));

  // waiting batches
  cards.push(h("div", { class: "card" }, h("div", { class: "card-h" }, h("div", { class: "card-t" }, "Queue (" + queued.length + " waiting)"), h("div", { class: "btnrow" }, h("span", { class: "mut small" }, "one batch runs at a time"),
      queued.length > 1 ? h("button", { class: "sm", onclick: () => { if (confirm("Cancel all " + queued.length + " waiting batches?\n\nTheir files will not be entered. The running batch is not touched.")) act(() => api("queue/cancel-waiting", "POST")); } }, "Cancel all waiting") : null)),
    queued.length ? queued.map((b, i) => h("div", { class: "item" },
      h("div", {}, h("div", { class: "bold" }, "Batch " + bname(b.id)), h("div", { class: "mut small" }, "Created " + when2(b.created) + "  ·  " + b.total + " file(s)" + (b.practised ? "  ·  practised, not saved yet" : ""))),
      h("div", { class: "btnrow" }, h("span", { class: "pill" }, BSTAT.queued),
        h("button", { class: i === 0 && !act_ ? "primary" : "", disabled: !!act_, title: act_ ? "Finish or cancel the current batch first" : "", onclick: () => batchAct(b.id, "start") }, "Start"),
        h("button", { onclick: () => batchAct(b.id, "cancel", "Cancel batch " + bname(b.id) + "? Its files will not be entered.") }, "Cancel")))) : h("p", { class: "mut" }, "Nothing waiting.")));

  if (rest.length) cards.push(h("div", { class: "card" }, h("div", { class: "card-h" }, h("div", { class: "card-t" }, "Recent batches"), h("button", { onclick: () => show("batches") }, "All batches")),
    rest.map(b => h("div", { class: "item" }, h("div", {}, h("div", { class: "bold" }, bname(b.id)), h("div", { class: "mut small" }, batchCounts(b))), h("span", { class: "pill" }, BSTAT[b.status])))));

  const nd = s.needs, needs = [];
  if (nd.approve) needs.push(["Approve " + nd.approve + " new format(s)", "check"]);
  if (nd.paste) needs.push([nd.paste + " format request(s) need a copy/paste step", "check"]);
  if (nd.review) needs.push(["Check " + nd.review + " file(s)", "check"]);
  if (nd.failed) needs.push([nd.failed + " file(s) failed", "check"]);
  if (needs.length) cards.splice(1, 0, h("div", { class: "card" }, h("div", { class: "card-t" }, "Waiting for you"), needs.map(([t, to]) => h("div", { class: "item" }, h("span", {}, t), h("button", { onclick: () => show(to) }, "Open")))));
  if (act_) cards.push(formatBar(s));
  root.replaceChildren(...cards);
}
function goLive() {
  const pending = (S.counts.rehearsed || 0);
  if (!confirm("Switch to LIVE?\n\nFrom now on every file is SAVED in the ERP.\nOnly do this after the rehearsal looked right.")) return;
  act(async () => {
    const requeue = pending && confirm(pending + " rehearsed file(s) were not saved yet. Enter them for real now?\n\nOK = yes, enter them.  Cancel = leave them alone.");
    await api("mode", "POST", { rehearsal: false, confirm: true, requeue: !!requeue });
  });
}
function formatBar(s) {
  const tot = s.formats.reduce((a, g) => a + g.n, 0) || 1;
  const idx = {}; let k = 0;
  const wrap = h("div", { class: "card" }, h("div", { class: "card-h" }, h("div", { class: "card-t" }, "Formats in this batch"), h("span", { class: "mut small" }, s.formats.length + " format(s) seen")));
  if (!s.formats.length) { wrap.append(h("p", { class: "mut" }, "No files read yet.")); return wrap; }
  const bar = h("div", { class: "fbar" }), leg = h("div", { class: "fleg" });
  s.formats.forEach((g, i) => {
    const c = "var(--chart-" + (i % 8 + 1) + ")";
    const seg = h("i", { class: g.source === "text" ? "" : "scan", style: "width:" + (100 * g.n / tot) + "%;--c:" + c, title: g.label + ": " + g.done + " of " + g.n }, h("b", { style: "width:" + (100 * g.done / g.n) + "%" }));
    bar.append(seg);
    leg.append(h("span", { style: "--c:" + c }, g.label + " " + (g.source ? "(" + g.source + ") " : "") + g.done + "/" + g.n + (g.new ? " · not approved" : "")));
  });
  wrap.append(bar, leg, h("p", { class: "note" }, "Solid = text PDF, striped = scanned. The brighter part is already done."));
  return wrap;
}

// ------------------------------------------------------------------ needs you
async function check(force) {
  const root = $("#tab-check");
  if (open && !force) return;
  const props = await api("proposals");
  const files = await api("files?status=needs_review,failed");
  const parts = [];
  for (const p of props) parts.push(proposalCard(p));
  parts.push(h("div", { class: "card" }, h("div", { class: "card-t" }, "Files to check (" + files.length + ")"),
    files.length ? files.map(f => h("div", { class: "item" },
      h("div", {}, h("div", { class: "bold" }, f.name), h("div", { class: "mut small" }, (f.buyer || "") + " " + STATUS_TEXT[f.status] + ": " + human(f.reason || ""))),
      h("button", { onclick: () => openFile(f.id) }, "Check"))) : h("p", { class: "mut" }, "Nothing to check.")));
  if (!open) root.replaceChildren(...parts);
}
function proposalCard(p) {
  const kind = { new: "New buyer format", study: "Format learned from the order you entered by hand", variant: "Changed layout (variant of " + p.base_format + ")", repair: "Repair of " + p.base_format }[p.kind] || p.kind;
  const card = h("div", { class: "card" }, h("div", { class: "card-h" }, h("div", { class: "card-t" }, kind + " · request #" + p.id), h("span", { class: "mut small" }, p.waiting_files + " file(s) waiting")));
  const src = p.sample ? p.sample.name + " (" + p.sample.source_type + ", " + p.sample.pages + " page(s))" : "";
  if (p.status === "awaiting_approval") {
    card.append(h("p", { class: "mut" }, "Sample file: " + src), h("button", { class: "primary", onclick: () => openProposal(p.id) }, "Look and decide"));
  } else if (p.status === "needs_paste") {
    card.append(h("p", { class: "mut" }, p.error ? "Claude could not be used automatically: " + p.error : "Waiting for Claude's reply."), h("button", { class: "primary", onclick: () => openProposal(p.id) }, "Copy and paste step"));
  } else {
    card.append(h("p", { class: "mut" }, (p.status === "running" ? "Claude is working on it…" : "Waiting for its turn") + (p.error ? " (" + p.error + ")" : "")));
  }
  if (p.status !== "awaiting_approval") card.append(h("button", { class: "sm", onclick: () => { if (confirm("Do not wait for Claude: you will enter the first order of this layout by hand on the review screen (not in the ERP).")) act(() => api("proposals/" + p.id + "/reject", "POST")); } }, "Enter it by hand instead"));
  return card;
}
function table(rows, cols) {
  return h("div", { class: "tw" }, h("table", {}, h("thead", {}, h("tr", {}, cols.map(c => h("th", { class: "l" }, c)))),
    h("tbody", {}, rows.map(r => h("tr", {}, r.map(v => h("td", { class: "l" }, v == null ? "" : String(v))))))));
}
function sizesText(o) { return Object.entries(o || {}).map(([k, v]) => k + ":" + v).join(", "); }
function valuesView(ex) {
  if (!ex) return h("p", { class: "mut" }, "(no values)");
  const lines = ex.lines || [];
  return h("div", {}, h("dl", {}, Object.entries(ex.header || {}).flatMap(([k, v]) => [h("dt", {}, k), h("dd", {}, String(v))])),
    table(lines.map(L => [L._page, L.style, L.description, L.colour, sizesText(L.sizes), L.qty, L.unit_price, L.line_total]), ["Page", "Style", "Description", "Colour", "Sizes", "Qty", "Price", "Total"]),
    ex.totals && Object.keys(ex.totals).length ? h("p", { class: "note" }, "Totals on the document: " + JSON.stringify(ex.totals)) : null,
    (ex.warnings || []).length ? h("p", { class: "note" }, "Warnings: " + ex.warnings.join("; ")) : null);
}
async function openProposal(pid) {
  open = { type: "proposal", id: pid };
  const p = await api("proposals/" + pid);
  const root = $("#tab-check");
  const back = h("button", { onclick: () => { open = null; render(true); } }, "← Back");
  if (p.status === "needs_paste") return pasteView(p, root, back);
  const two = p.agents_needed > 1;
  const buyer = h("input", { type: "text", placeholder: "Buyer / company name", id: "buyer", value: (p.draft_a && p.draft_a.buyer) || "" });
  let choice = "a";
  const first = p.values_a || p.values_b;
  const sizes = h("input", { type: "text", id: "sizes", style: "width:100%", value: sizeNames(first).join(", ") });
  const diffs = (p.report && p.report.diffs) || [];
  const probs = (p.report && p.report.problems) || {};
  const keyDiffs = (p.report && p.report.key_diffs) || [];
  const pickers = two ? h("div", { class: "seg" }, ["a", "b"].map(s => h("label", { class: "chk" }, h("input", { type: "radio", name: "ch", checked: s === "a", onchange: () => choice = s }), "Use reading " + s.toUpperCase()))) : null;
  const probView = Object.entries(probs).flatMap(([slot, l]) => l.map(m => h("div", { class: "prob data" }, (two ? "Reading " + slot.toUpperCase() + ": " : "") + m)));
  root.replaceChildren(back, h("div", { class: "split" },
    h("div", {}, h("iframe", { src: "/api/files/" + p.sample.id + "/pdf" }), h("a", { href: "/api/files/" + p.sample.id + "/pdf", target: "_blank", class: "small mut" }, "Open the PDF in a new window")),
    h("div", { class: "stack" },
      h("div", { class: "card" }, h("div", { class: "card-t" }, "Is this read correctly?"),
        h("p", { class: "mut small" }, "Compare the values below with the PDF on the left. Approving teaches the program this layout; every later file of this buyer is then read automatically."),
        p.local ? h("p", { class: "note" }, "Read by the built-in reader: Claude was not used for this format. The reading was already checked (sizes add up, totals match).") : null,
        probView, p.kind === "study" ? h("p", { class: "note" }, keyDiffs.length ? "This format does NOT reproduce what you typed: " + keyDiffs.join("; ") : "This format reproduces exactly what you typed.") : null, two ? h("p", { class: "note" }, diffs.length ? "The two readings DISAGREE on " + diffs.length + " value(s): " + diffs.slice(0, 8).join("; ") : "The two independent readings agree.") : null,
        pickers),
      h("div", { class: "card" }, h("div", { class: "card-t" }, two ? "Reading A" : "Values read"), valuesView(p.values_a)),
      two ? h("div", { class: "card" }, h("div", { class: "card-t" }, "Reading B"), valuesView(p.values_b)) : null,
      h("div", { class: "card" }, h("div", { class: "lbl" }, h("label", { for: "buyer" }, "Buyer / company (shown on the format bar)"), buyer),
        h("div", { class: "lbl mt-s" }, h("label", { for: "sizes" }, "Size names on this document, in order (check against the PDF; separate with commas)"), sizes),
        h("div", { class: "btnrow mt-s" },
          h("button", { class: "primary", onclick: () => act(async () => {
            await api("proposals/" + pid + "/approve", "POST", { choice, buyer: buyer.value, sizes: sizes.value.split(",").map(x => x.trim()).filter(Boolean) });
            open = null; }) }, "Approve this format"),
          h("button", { onclick: () => { if (confirm(p.kind === "study" ? "This format is wrong. The waiting files of this layout will be entered by hand on the review screen (not in the ERP). Continue?" : "This format is wrong. You will enter the first order of this layout by hand on the review screen (not in the ERP): the program types it into the ERP for you and learns the layout from what you typed. Continue?")) act(async () => { await api("proposals/" + pid + "/reject", "POST"); open = null; }); } }, "This format is wrong: I will enter it by hand")))))); 
}
function sizeNames(ex) { const seen = []; for (const L of (ex && ex.lines) || []) for (const k of Object.keys(L.sizes || {})) if (!seen.includes(k)) seen.push(k); return seen; }
function pasteView(p, root, back) {
  const slots = p.agents_needed > 1 ? ["a", "b"] : ["a"];
  const boxes = slots.map(s => ({ s, ta: h("textarea", { placeholder: "Paste Claude's JSON reply here" }), done: s === "a" ? p.has_a : p.has_b }));
  root.replaceChildren(back, h("div", { class: "card" }, h("div", { class: "card-t" }, "Copy and paste step (request #" + p.id + ")"),
    p.error ? h("p", { class: "mut" }, p.error) : null,
    h("p", { class: "mut small" }, "1. Copy the request below.  2. Paste it into a normal Claude chat" + (slots.length > 1 ? " (two separate chats, one per box)" : "") + ".  3. Paste the answer in the box."),
    h("textarea", { readonly: true, id: "req" }, p.request_text || ""),
    h("div", { class: "btnrow mt-s" }, h("button", { onclick: () => { $("#req").select(); document.execCommand("copy"); } }, "Copy request")),
    boxes.map(b => h("div", { class: "mt" }, h("div", { class: "bold" }, "Reply " + b.s.toUpperCase() + (b.done ? " (received)" : "")), b.ta,
      h("div", { class: "btnrow mt-s" }, h("button", { class: "primary", onclick: () => act(async () => { await api("proposals/" + p.id + "/paste", "POST", { slot: b.s, text: b.ta.value }); open = null; }) }, "Use this reply"))))));
}

// ------------------------------------------------------------------ file review
async function openFile(fid) {
  open = { type: "file", id: fid };
  const f = await api("files/" + fid);
  const root = $("#tab-check") && tab === "check" ? $("#tab-check") : $("#tab-" + tab);
  const ex = f.extracted || { header: {}, lines: [] };
  const flagged = new Set((f.problems || []).map(p => p.field));
  const lowc = new Set((ex.low_conf || []).map(String));
  const hdr = {}, lineKeys = [];
  for (const k of Object.keys(ex.header || {})) hdr[k] = ex.header[k];
  for (const k of ex.line_keys || []) if (!lineKeys.includes(k)) lineKeys.push(k);
  for (const L of ex.lines) for (const k of Object.keys(L)) if (k !== "_page" && k !== "sizes" && !lineKeys.includes(k)) lineKeys.push(k);
  const hIn = {};
  const header = h("div", { class: "grid3" }, Object.keys(hdr).map(k => {
    hIn[k] = h("input", { type: "text", value: hdr[k] == null ? "" : String(hdr[k]), class: flagged.has("header." + k) ? "flag" : "" });
    return h("div", { class: "lbl" }, h("label", {}, nice(k)), hIn[k]);
  }));
  const EXTRA = { unit_label: "Order Unit (empty = PCS)", description: "Description (empty = none)", certification: "Certification (empty = none)" };
  let choices = {}; try { choices = await (await fetch("/api/choices")).json(); } catch (e) { /* suggestions are optional */ }
  Object.entries(EXTRA).forEach(([k, label]) => {                                  // details the program cannot always fill: the person may; the program learns from it
    if (k in hIn) return;
    hIn[k] = h("input", { type: "text", value: "", placeholder: "type here if needed", list: "dl_" + k });
    header.append(h("datalist", { id: "dl_" + k }, (choices[k] || []).map(v => h("option", { value: v }))));
    header.append(h("div", { class: "lbl" }, h("label", {}, label), hIn[k]));
  });
  const missing = (ex.missing || []).filter(k => !(k in hdr) && !(k in EXTRA));
  missing.forEach(k => { hIn[k] = h("input", { type: "text", value: "", class: "flag" }); header.append(h("div", { class: "lbl" }, h("label", {}, nice(k) + " (not found: type it)"), hIn[k])); });
  const rows = [];
  const mkRow = (L, i) => {
    const r = { L, i, cells: {}, sz: h("input", { type: "text", value: sizesText(L.sizes), class: flagged.has("lines[" + i + "].qty") || flagged.has("lines[" + i + "].sizes") ? "flag" : "" }) };
    r.tr = h("tr", {}, h("td", {}, L._page || ""), lineKeys.map(k => {
      r.cells[k] = h("input", { type: "text", value: L[k] == null ? "" : String(L[k]), class: flagged.has("lines[" + i + "]." + k) ? "flag" : "" });
      return h("td", {}, r.cells[k]);
    }), h("td", {}, r.sz));
    return r;
  };
  ex.lines.forEach((L, i) => rows.push(mkRow(L, i)));
  const tbody = h("tbody", {}, rows.map(r => r.tr));
  const grid = h("div", { class: "tw tall edit" }, h("table", {}, h("thead", {}, h("tr", {}, h("th", { class: "l" }, "Pg"), lineKeys.map(k => h("th", { class: "l" }, nice(k))), h("th", { class: "l" }, "sizes"))), tbody));
  const addLine = ex.manual ? h("button", { class: "sm", onclick: () => { const r = mkRow({ _page: 1, sizes: {} }, rows.length); rows.push(r); tbody.append(r.tr); } }, "Add line") : null;
  const NUM = { qty: "int", unit_price: "num", line_total: "num" };
  function gather() {
    const header = {}; for (const [k, i] of Object.entries(hIn)) if (i.value.trim() !== "") header[k] = i.value.trim();
    const lines = rows.map(r => {
      const o = { _page: r.L._page, sizes: {} };
      for (const k of lineKeys) { const v = r.cells[k].value.trim(); o[k] = v === "" ? null : NUM[k] ? Number(v.replace(/,/g, "")) : v; if (NUM[k] && v !== "" && Number.isNaN(o[k])) throw new Error("'" + v + "' is not a number (" + k + ")"); }
      for (const part of r.sz.value.split(",").map(x => x.trim()).filter(Boolean)) {
        const m = part.match(/^(.+?)\s*[:=]\s*(-?\d+)$/); if (!m) throw new Error("size entry '" + part + "' must look like M:12");
        o.sizes[m[1].trim()] = Number(m[2]);
      }
      return o;
    });
    return { header, lines };
  }
  const msg = h("div", { id: "msg" });
  const probBox = h("div", {});
  const showProbs = ps => probBox.replaceChildren(...ps.map(p => h("div", { class: "prob " + p.kind }, human(p.msg))));
  showProbs(f.problems || []);
  async function send(action, override) {
    const body = { action, override };
    if (action === "approve") body.values = gather();
    const r = await api("files/" + fid + "/review", "POST", body);
    if (r.done) { open = null; return; }
    showProbs(r.problems); throw new Error("Not saved yet. " + r.problems.length + " problem(s) are listed; fix the values or use 'Approve anyway' if you checked them against the PDF.");
  }
  const hard = (f.problems || []).some(p => p.kind === "structural");
  root.replaceChildren(h("button", { onclick: () => { open = null; render(true); } }, "← Back"),
    h("div", { class: "split" }, h("div", {}, h("iframe", { src: "/api/files/" + fid + "/pdf" }), h("a", { href: "/api/files/" + fid + "/pdf", target: "_blank", class: "small mut" }, "Open the PDF in a new window")),
      h("div", { class: "stack" },
        h("div", { class: "card" }, h("div", { class: "card-t" }, f.name), h("p", { class: "mut small" }, (f.buyer || "") + " · " + STATUS_TEXT[f.status] + (f.reason ? ": " + human(f.reason) : "")), probBox,
          lowc.size ? h("p", { class: "note" }, "Some values came from a scan with low confidence: check them against the PDF.") : null),
        ex.manual ? h("div", { class: "card" }, h("div", { class: "card-t" }, "Enter this order by hand here, not in the ERP"),
          h("p", { class: "mut small" }, "Type the values from the PDF into the boxes below and press approve. The program enters the order into the ERP for you and learns this layout from what you typed, so similar orders need no typing. Typing it in the ERP yourself teaches the program nothing; if you already did, press 'Skip this file'.")) : null,
        h("div", { class: "card edit" }, h("div", { class: "card-t" }, "Header"), header, h("div", { class: "card-t mt" }, "Lines (sizes as  S:12, M:24)"), grid, addLine),
        h("div", { class: "card" }, msg, h("div", { class: "btnrow" },
          h("button", { class: "primary", onclick: () => act(() => send("approve", false)) }, "Values are correct: approve"),
          hard ? null : h("button", { onclick: () => { if (confirm("I have checked every value against the PDF and want to enter it despite the warnings.")) act(() => send("approve", true)); } }, "Approve anyway"),
          h("button", { onclick: () => act(() => send("skip", false)) }, "Skip this file"),
          ["failed", "skipped"].includes(f.status) ? h("button", { onclick: () => act(async () => { await api("files/" + fid + "/retry", "POST"); open = null; }) }, "Read again") : null),
          f.entries.length ? h("details", { class: "msgs mt-s" }, h("summary", {}, "Entry history"), h("ul", {}, f.entries.map(e => h("li", {}, when(e.ts) + " " + e.mode + (e.ok ? " ok " : " FAILED ") + (e.erp_ref || "") + " " + (e.message || ""))))) : null))));
}

// ------------------------------------------------------------------ files, formats, log, claude
async function files(force) {
  if (open) return;
  const root = $("#tab-files"), all = await api("files?limit=1000" + (fileBatch.v ? "&batch=" + encodeURIComponent(fileBatch.v) : ""));
  const bl = await api("batches");
  const sel = h("select", { onchange: e => { fileBatch.v = e.target.value; files(true); } }, h("option", { value: "" }, "All batches"), bl.map(b => h("option", { value: b.id, selected: b.id === fileBatch.v }, bname(b.id))));
  if (!force && document.activeElement && document.activeElement.tagName === "SELECT") return;
  root.replaceChildren(h("div", { class: "card" }, h("div", { class: "card-h" }, h("div", { class: "card-t" }, "Files (" + all.length + ")"), sel),
    h("div", { class: "tw tall" }, h("table", {}, h("thead", {}, h("tr", {}, ["Name", "Batch", "Buyer", "Type", "Status", "Match", "Note"].map(c => h("th", { class: "l" }, c)))),
      h("tbody", {}, all.map(f => h("tr", { onclick: () => { open = null; if (["needs_review", "failed", "rehearsed", "ready", "entered", "skipped"].includes(f.status)) { tab = "files"; openFile(f.id); } } },
        h("td", { class: "l" }, f.name), h("td", { class: "l" }, f.batch_id ? bname(f.batch_id) : ""), h("td", { class: "l" }, f.buyer || ""), h("td", { class: "l" }, f.source_type || ""), h("td", { class: "l" }, STATUS_TEXT[f.status] || f.status),
        h("td", { class: "l" }, f.match_score != null ? Math.round(f.match_score * 100) + "%" : ""), h("td", { class: "l" }, f.reason || ""))))))));
}
function dayLabel(d) {
  const t = new Date(); const iso = x => x.getFullYear() + "-" + String(x.getMonth() + 1).padStart(2, "0") + "-" + String(x.getDate()).padStart(2, "0");
  const y = new Date(Date.now() - 864e5);
  return d === iso(t) ? "Today" : d === iso(y) ? "Yesterday" : new Date(d + "T00:00:00").toLocaleDateString([], { weekday: "long", day: "numeric", month: "long", year: "numeric" });
}
async function batches() {
  const root = $("#tab-batches"), hd = (await api("history")).days;
  const live = S.batches.filter(b => ["running", "paused", "stopped", "queued"].includes(b.status));
  const row = b => h("div", { class: "item" },
    h("div", {}, h("div", { class: "bold" }, "Batch " + bname(b.id)), h("div", { class: "mut small" }, "Created " + when2(b.created) + (b.finished ? "  ·  finished " + when2(b.finished) : "") + "  ·  " + batchCounts(b))),
    h("div", { class: "btnrow" }, h("span", { class: "pill" }, BSTAT[b.status]),
      h("button", { class: "sm", onclick: () => { fileBatch.v = b.id; show("files"); } }, "Files"),
      h("a", { class: "btn sm", href: "/api/batches/" + encodeURIComponent(b.id) + "/export.csv", download: "" }, "Export CSV"),
      ["completed", "cancelled"].includes(b.status) ? h("button", { class: "sm", title: "Move this batch's PDFs from the queue folder to the archive folder", onclick: () => { if (confirm("Archive this batch?\n\nIts PDFs move from the queue folder to the archive folder. The history stays.")) act(() => api("batches/" + encodeURIComponent(b.id) + "/archive", "POST")); } }, "Archive") : null));
  const parts = [h("div", { class: "card" }, h("div", { class: "card-h" }, h("div", { class: "card-t" }, "History of batches"),
    h("div", { class: "btnrow" }, h("a", { class: "btn", href: "/api/history.csv", download: "" }, "Export everything (CSV)"),
      h("button", { onclick: () => { if (confirm("Archive all finished batches?\n\nTheir PDFs move out of the queue folder into the archive folder. Nothing is deleted and the history stays.")) act(() => api("queue/archive-finished", "POST")); } }, "Archive finished batches"),
      h("button", { onclick: () => act(() => api("open-folder/archive", "POST")) }, "Open archive folder"))),
    h("p", { class: "note" }, "Batches are grouped by the day and hour they were created (the drop of PDFs). The CSV report lists every file with what was read and what happened to it."))];
  if (live.length) parts.push(h("div", { class: "card" }, h("div", { class: "card-t" }, "In progress and waiting"), live.map(row)));
  if (!hd.length && !live.length) parts.push(h("div", { class: "card" }, h("p", { class: "mut" }, "No batches yet.")));
  for (const d of hd) parts.push(h("div", { class: "stack" }, h("div", { class: "hist-day" }, dayLabel(d.day)),
    h("div", { class: "card" }, d.hours.map(hr => [h("div", { class: "hist-hour" }, hr.hour + " – " + String((+hr.hour.slice(0, 2) + 1) % 24).padStart(2, "0") + ":00"), hr.batches.map(row)]))));
  root.replaceChildren(...parts);
}
// ------------------------------------------------------------------ settings
async function settings(force) {
  if (open && !force) return;
  const root = $("#tab-settings"), v = await api("settings"), d = await api("desktop");
  const dirty = () => { open = { type: "settings" }; };
  const inp = (type, val, extra) => { const i = h("input", { type, value: val == null ? "" : String(val), oninput: dirty, ...(extra || {}) }); return i; };
  const sel = (val, opts) => { const e = h("select", { onchange: dirty }, opts.map(([k, t]) => h("option", { value: k, selected: k === val }, t))); return e; };
  const url = inp("text", v.erp.url, { placeholder: "http://… address of the ERP" }), user = inp("text", v.erp.user, { autocomplete: "off" }),
    pass = inp("password", "", { placeholder: v.erp.password_set ? "saved: leave empty to keep it" : "", autocomplete: "new-password" });
  const inbox = inp("text", v.inbox_dir, { placeholder: "empty = the inbox folder inside the program folder" });
  const delay = inp("number", v.delay_s, { min: 0, max: 60, step: 0.5 }), gap = inp("number", v.batch_gap_seconds, { min: 5, max: 3600 }), firstn = inp("number", v.review_first_n, { min: 0, max: 50 });
  const cap = inp("number", v.max_calls_per_hour, { min: 1, max: 100 });
  const cmode = sel(v.claude_mode, [["auto", "Automatic (the program calls Claude)"], ["paste", "Copy and paste (I paste Claude's reply)"]]);
  const browser = sel(v.browser_channel, [["", "Built-in Chromium"], ["chrome", "Google Chrome"], ["msedge", "Microsoft Edge"]]);
  const ld = h("input", { type: "checkbox", checked: v.local_draft, onchange: dirty }), lr = h("input", { type: "checkbox", checked: v.learn_rules, onchange: dirty });
  const hl = h("input", { type: "checkbox", checked: v.headless, onchange: dirty });
  const row = (label, el, hint) => [h("label", {}, label), el, hint ? h("div", { class: "hint" }, hint) : null];
  const save = () => act(async () => {
    const body = { inbox_dir: inbox.value, delay_s: delay.value, batch_gap_seconds: gap.value, review_first_n: firstn.value, max_calls_per_hour: cap.value, claude_mode: cmode.value,
      browser_channel: browser.value, headless: hl.checked, local_draft: ld.checked, learn_rules: lr.checked, erp: { url: url.value, user: user.value, password: pass.value } };
    await api("settings", "POST", body); open = null;
  });
  const upd = h("div", { class: "card" }, h("div", { class: "card-t" }, "Updates"), h("p", { class: "note" }, "Updates change only the program. Your buyers, formats, ERP login, history and PDFs are never touched, and an update that does not fit this PC's files is undone automatically."));
  const upOut = h("div", { class: "mt-s" });
  api("update").then(u => upd.insertBefore(h("p", { class: "mut small" }, "Installed: version " + u.version + (u.commit ? " (" + u.commit + ", " + u.branch + ")" : "")), upOut)).catch(() => {});
  const doApply = async converge => {
    upOut.replaceChildren(h("p", { class: "mut" }, "Updating… the program restarts by itself."));
    try { const r = await api("update/apply", "POST", { converge }); upOut.replaceChildren(h("p", {}, r.message + (r.restarting ? " Restarting…" : ""))); if (r.restarting) setTimeout(() => location.reload(), 9000); }
    catch (e) {
      let needs = false; try { needs = JSON.parse(e.message).converge_needed; } catch (_) {}
      upOut.replaceChildren(h("p", { class: "prob structural" }, e.message));
    }
  };
  const applyBtn = (converge) => h("button", { class: "primary", onclick: async () => {
    if (converge && !confirm("Replace this PC's program version with the latest release?\n\nWhat differs on this PC is saved first. Your buyers, formats, settings and history are not touched.")) return;
    if (!converge && !confirm("Update now? The program restarts. Do this only when no batch is running.")) return;
    try { await doApply(converge); } catch (e) { fail(e); } }, }, converge ? "Replace with the latest release" : "Update now");
  const checkBtn = h("button", { onclick: async () => {
    upOut.replaceChildren(h("p", { class: "mut" }, "Checking…"));
    try {
      const i = await api("update/check", "POST");
      if (i.up_to_date && i.state === "clean") upOut.replaceChildren(h("p", {}, "Up to date (version " + i.current + ")."));
      else upOut.replaceChildren(h("p", {}, i.state === "clean" ? "Version " + i.latest + " is available (you have " + i.current + ")." : "This PC differs from the release (" + i.state.replace("_", " ") + "). Version " + i.latest + " is the release."),
        i.changes.length ? h("ul", {}, i.changes.map(c => h("li", {}, c))) : null, applyBtn(i.state !== "clean"));
    } catch (e) { upOut.replaceChildren(h("p", { class: "prob structural" }, e.message)); } } }, "Check for updates");
  upd.append(h("div", { class: "btnrow" }, checkBtn), upOut);
  root.replaceChildren(
    h("div", { class: "card" }, h("div", { class: "card-t" }, "ERP login"),
      h("p", { class: "note" }, "Saved on this PC only, in the private .env file. It is never uploaded or shared through git, and the password is never shown again."),
      h("div", { class: "formgrid" }, row("ERP address", url), row("User name", user), row("Password", pass))),
    h("div", { class: "card" }, h("div", { class: "card-t" }, "Folders"),
      h("div", { class: "formgrid" },
        row("Inbox folder", inbox, "Where PDFs are dropped. Now: " + v.inbox_path + ". Run install_shortcuts.bat again after changing it so the Desktop shortcut follows."),
        row("", h("div", { class: "btnrow" }, d.suggested_inbox ? h("button", { onclick: () => { inbox.value = d.suggested_inbox; dirty(); } }, "Use the Desktop (folder ERP Inbox)") : null,
          h("button", { onclick: () => act(() => api("open-folder/inbox", "POST")) }, "Open inbox now"))))),
    h("div", { class: "card" }, h("div", { class: "card-t" }, "Batches and entering"),
      h("div", { class: "formgrid" },
        row("Pause between orders (s)", delay, "Slower is gentler on the ERP. 1 to 2 seconds is a good start."),
        row("PDFs belong to one batch if they arrive within (s)", gap, "A copy of many files takes a while: files arriving within this time of each other stay together."),
        row("Check the first N files of a new format", firstn, "After a format is approved, this many later files are still shown to you before entering."),
        row("Browser for the ERP", browser), row("Hide the browser window", hl, "Leave off until the first live order has been watched."))),
    h("div", { class: "card" }, h("div", { class: "card-t" }, "Claude and the built-in reader"),
      h("div", { class: "formgrid" },
        row("How Claude is used", cmode), row("Most Claude calls per hour", cap, "A safety limit. Claude is only used to learn a new buyer format."),
        row("Read simple PDFs without Claude", ld, "Plainly laid-out text PDFs are learned locally. You still approve every format."),
        row("Learn value shapes", lr, "After enough files, a value like the PO number that always looks the same is checked automatically; a different shape sends the file to you."))),
    h("div", { class: "btnrow" }, h("button", { class: "primary", onclick: save }, "Save settings"), h("button", { onclick: () => { open = null; settings(true); } }, "Discard changes")), upd);
}
async function formats() {
  const root = $("#tab-formats"), fm = await api("formats");
  root.replaceChildren(h("div", { class: "card" }, h("div", { class: "card-t" }, "Approved formats (" + fm.filter(f => !f.retired).length + ")"),
    h("p", { class: "note" }, "Formats are saved in the 'formats' folder and shared through git. A retired format is never matched again."),
    h("div", { class: "tw tall" }, h("table", {}, h("thead", {}, h("tr", {}, ["Buyer", "Type", "Ver", "Approved", "Files", "To check", "Sizes", "Learned rules", ""].map(c => h("th", { class: "l" }, c)))),
      h("tbody", {}, fm.map(f => h("tr", {}, h("td", { class: "l" }, f.buyer + (f.retired ? " (retired)" : "")), h("td", { class: "l" }, f.source_type), h("td", { class: "l" }, f.version),
        h("td", { class: "l" }, f.approved_at || ""), h("td", { class: "l" }, f.files), h("td", { class: "l" }, f.review_remaining ?? ""), h("td", { class: "l" }, (f.known_sizes || []).join(" ")),
        h("td", { class: "l", style: "white-space:normal" }, (f.rules || []).length ? [(f.rules || []).map(r => r.field.replace("header.", "").replace("line.", "") + ": " + r.shape + " (" + r.files + " files)").join("; "), " ",
          h("button", { onclick: () => { if (confirm("Forget the learned rules of this format?")) act(() => api("formats/" + f.format_id + "/rules/reset", "POST", {})); } }, "Forget")] : h("span", { class: "mut" }, "none yet")),
        h("td", { class: "l" }, h("button", { onclick: () => act(() => api("formats/" + f.format_id + "/retire", "POST", { retired: !f.retired })) }, f.retired ? "Restore" : "Retire")))))))));
}
async function log() {
  const root = $("#tab-log"), [ev, en] = await Promise.all([api("events?limit=150"), api("entries?limit=60")]);
  root.replaceChildren(
    h("div", { class: "card" }, h("div", { class: "card-t" }, "What happened"), h("div", { class: "tw tall" }, h("table", {}, h("tbody", {}, ev.map(e => h("tr", {}, h("td", { class: "l mut" }, when(e.ts)), h("td", { class: "l lvl-" + e.level }, e.level), h("td", { class: "l", style: "white-space:normal" }, e.msg))))))),
    h("div", { class: "card" }, h("div", { class: "card-t" }, "Entries into the ERP"), h("div", { class: "tw tall" }, h("table", {}, h("thead", {}, h("tr", {}, ["When", "File", "Order", "Mode", "Result", "Reference / note", "Picture"].map(c => h("th", { class: "l" }, c)))),
      h("tbody", {}, en.map(e => h("tr", {}, h("td", { class: "l" }, when(e.ts)), h("td", { class: "l" }, e.name || ""), h("td", { class: "l" }, e.po_key || ""), h("td", { class: "l" }, e.mode), h("td", { class: "l" }, e.ok ? "ok" : "FAILED"),
        h("td", { class: "l", style: "white-space:normal" }, (e.erp_ref || "") + " " + (e.message || "")), h("td", { class: "l" }, e.screenshot ? h("a", { href: "/api/shots/" + e.screenshot, target: "_blank" }, "open") : ""))))))));
}
async function claude(force) {
  if (open && !force) return;
  const root = $("#tab-claude"), u = S.claude;
  const out = h("pre", { id: "stout" }, "");
  root.replaceChildren(h("div", { class: "card" }, h("div", { class: "card-t" }, "Claude (used only to learn new formats)"),
    h("p", { class: "mut small" }, "Claude never reads order values. It sees masked text of one sample file per new format and returns a reading recipe. No replies in prose are ever used."),
    h("dl", {}, h("dt", {}, "Installed"), h("dd", {}, u.installed ? "yes" : "NO: install Claude Code on this PC"), h("dt", {}, "Calls in the last hour"), h("dd", {}, u.calls_hour + " of " + u.cap_hour),
      h("dt", {}, "Tokens in, last 24 h"), h("dd", {}, u.input_tokens_24h), h("dt", {}, "Tokens out, last 24 h"), h("dd", {}, u.output_tokens_24h),
      u.blocked_until ? [h("dt", {}, "Paused until"), h("dd", {}, when(u.blocked_until))] : null),
    h("div", { class: "btnrow" }, h("button", { onclick: () => act(async () => { out.textContent = "Testing (about 10 s)…"; const r = await api("claude/selftest", "POST"); out.textContent = JSON.stringify(r, null, 2); }) }, "Test Claude connection (uses 1 call)")),
    out));
}
refresh().then(() => render(true));
