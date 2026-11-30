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
const STATUS_TEXT = { new: "Waiting to be read", needs_format: "Waiting for a new format", needs_review: "Needs your check", ready: "Ready to enter",
  entering: "Entering now", rehearsed: "Practised (not saved)", entered: "Entered", failed: "Failed", duplicate_file: "Same file again", skipped: "Skipped", error: "Could not be read" };
const PDFKIND = { text: "Typed PDF", scan: "Scanned", mixed: "Partly scanned" };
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
  const n = S.needs.approve + S.needs.stuck + S.needs.review + S.needs.failed;
  $("#needn").textContent = n ? "(" + n + ")" : "";
  const b = $("#banner");
  if (S.erp_login_wait) { b.hidden = false; b.replaceChildren(h("b", {}, "Sign in to the ERP: "), S.erp_login_message || "type your login in the ERP window that opened. The program waits and carries on by itself."); }
  else if (S.last_error) { b.hidden = false; b.replaceChildren(h("b", {}, "Needs your attention: "), human(S.last_error), h("div", { class: "note" }, "Fix the problem (check the ERP), then press Resume or Open ERP.")); }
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

// ------------------------------------------------------------------ restart and quit
const goodbye = text => document.body.replaceChildren(h("p", { style: "padding:40px;font-size:18px" }, text));
async function restartProgram() {
  if (!confirm("Restart the program now?\n\nDo this only when no batch is running. A black window opens: leave it open while you work.")) return;
  const old = S && S.boot;
  try { await api("restart", "POST"); } catch (e) { return fail(e); }
  goodbye("Restarting… this page comes back by itself.");
  for (let i = 0; i < 90; i++) {                    // reload only when the NEW program answers: reloading too early shows an error page
    await new Promise(r => setTimeout(r, 2000));
    try { if ((await api("status")).boot !== old) return location.reload(); } catch (_) {}
  }
  goodbye("The program did not come back. Double-click the ERP Autoflow shortcut (or start.bat). Nothing is lost.");
}
async function quitProgram() {
  if (!confirm("Quit the program?\n\nThe ERP window closes and the program stops. Orders already entered stay in the ERP. Start it again from the desktop shortcut.")) return;
  try { await api("quit", "POST"); goodbye("The program has stopped. You can close this window."); } catch (e) { fail(e); }
}
async function openDevClaude() {
  if (!confirm("Open Dev Claude?\n\nClaude Code opens in a black window, on this PC's Claude login, to work on this program and the ERP with you. " +
    "It asks before it acts and before every Save. Order details it reads go to Claude. Self-repair is switched off.")) return;
  try { await api("dev-claude", "POST"); } catch (e) { return fail(e); }
  alert("Dev Claude is opening. Put the order PDFs in the folder data\\dev_orders, then answer it in the black window.");
}
const programCard = () => h("div", { class: "card" }, h("div", { class: "card-h" }, h("div", { class: "card-t" }, "Program"),
    h("div", { class: "btnrow" }, h("button", { onclick: openDevClaude }, "Open Dev Claude"), h("button", { onclick: restartProgram }, "Restart program"), h("button", { class: "danger", onclick: quitProgram }, "Quit program"))),
  h("p", { class: "note" }, h("b", {}, "Restart"), " stops the program and starts it again with the newest version (use it if something looks stuck). ",
    h("b", {}, "Quit"), " closes the ERP window and stops the program completely. Both are refused while a batch is running: press Pause first."));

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
  for (const [k, t] of [["error", "could not be read"], ["ready", "ready"], ["entering", "entering"], ["new", "being read"], ["needs_format", "waiting for a new format"], ["needs_review", "to check"], ["failed", "failed"], ["skipped", "skipped"], ["duplicate_file", "repeated files"]])
    if (c[k]) bits.push(c[k] + " " + t);
  return bits.join("  ·  ") || "no files";
}
function home() {
  const root = $("#tab-home"), s = S;
  const act_ = s.batches.find(b => ["running", "paused", "stopped"].includes(b.status));
  const queued = s.batches.filter(b => b.status === "queued");
  const rest = s.batches.filter(b => !["running", "paused", "stopped", "queued"].includes(b.status)).slice(0, 6);
  const mode = s.rehearsal
    ? h("button", { class: "primary", onclick: () => goLive() }, "Switch to LIVE (saves in the ERP)")
    : h("button", { onclick: () => act(() => api("mode", "POST", { rehearsal: true })) }, "Switch to practice run (does not save)");
  const cards = [];
  const nd0 = s.needs, needN = nd0.approve + nd0.stuck + nd0.review + nd0.failed;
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
      s.current ? h("div", { class: "note" }, "Now: " + s.current) : null,
      b.pause_reason && st !== "running" ? h("div", { class: "note" }, h("b", {}, "Why it is " + BSTAT[st].toLowerCase() + ": "), human(b.pause_reason)) : null,
      b.needs_you && st === "running" ? h("div", { class: "note" }, b.needs_you + " file(s) are waiting for you under Needs you; the batch carries on with the rest.") : null,
      s.erp_closed_pause ? h("div", { class: "note" }, h("button", { class: "primary", onclick: () => act(() => api("erp/open", "POST")) }, "Open ERP and continue"), "  The ERP window was closed. Nothing was saved for the order that was open.") : null,
      h("div", { class: "btnrow bigbtns mt-s" },
        btn("Pause", "pause", st === "running", "", null, "Only a running batch can be paused"),
        btn("Resume", st === "stopped" ? "continue" : "resume", st !== "running", st !== "running" ? "primary" : "",
          st === "stopped" ? "Resume this batch?\n\nCheck the ERP first: the order that was being typed when you pressed Emergency stop may be half done." : null, "Only a paused or stopped batch can be resumed"),
        btn("Emergency stop", "stop", st === "running" || st === "paused", "danger", "Emergency stop?\n\nThe order being typed is abandoned if Save was not pressed yet.", "Nothing is running"),
        btn("Cancel batch", "cancel", st !== "running", "", "Cancel this batch?\n\nOrders already entered stay in the ERP. The rest of the batch will NOT be entered.", "Pause the batch first"))));
  } else {
    const first = queued[0];
    cards.push(h("div", { class: "card" },
      h("div", { class: "card-h" }, h("div", { class: "card-t" }, "No batch is running")),
      first ? h("p", { class: "mut" }, "Next in the queue: batch " + bname(first.id) + " with " + first.total + " file(s).") : h("p", { class: "mut" }, "Drop PDF files into the inbox folder. Each drop becomes a batch."),
      h("div", { class: "btnrow bigbtns" }, h("button", { class: "primary", disabled: !first, onclick: () => first && batchAct(first.id, "start") }, "Start"),
        h("button", { disabled: true }, "Pause"), h("button", { disabled: true }, "Resume"), h("button", { class: "danger", disabled: true }, "Emergency stop"))));
  }
  cards.push(h("div", { class: "card" }, h("div", { class: "card-h" }, h("div", { class: "card-t" }, "Mode")),
    h("div", { class: "titlerow", id: "modenow" }, h("span", { class: "big" }, s.rehearsal ? "PRACTICE: nothing is saved" : "LIVE: orders are saved in the ERP")),
    s.adapter === "mock" ? h("p", { class: "note" }, "No real ERP is connected on this PC: this is the built-in practice ERP.") : null,
    h("div", { class: "btnrow" }, mode, h("button", { class: s.erp_closed_pause ? "primary" : "", title: "Opens the ERP window (signed in) and carries on if the batch stopped because the window was closed", onclick: () => act(() => api("erp/open", "POST")) }, s.erp_window ? "Show ERP window" : "Open ERP"), h("button", { onclick: () => act(() => api("open-folder/inbox", "POST")) }, "Open inbox folder"), h("button", { onclick: () => act(() => api("rescan", "POST")) }, "Look for new files")),
    h("p", { class: "note" }, "Drop PDFs into the inbox folder: " + s.inbox + ". They move into the queue straight away, one batch per drop.")));

  cards.push(programCard());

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
  if (nd.stuck) needs.push([nd.stuck + " new format(s) Claude could not finish", "check"]);
  if (nd.review) needs.push(["Check " + nd.review + " file(s)", "check"]);
  if (nd.failed) needs.push([nd.failed + " file(s) failed or could not be read", "check"]);
  if (needs.length) cards.splice(1, 0, h("div", { class: "card" }, h("div", { class: "card-t" }, "Waiting for you"), needs.map(([t, to]) => h("div", { class: "item" }, h("span", {}, t), h("button", { onclick: () => show(to) }, "Open")))));
  if (act_) cards.push(formatBar(s));
  root.replaceChildren(...cards);
}
function goLive() {
  if (!confirm("Switch to LIVE?\n\nOrders are SAVED in the ERP from now on. Practised orders are queued to be entered for real.")) return;
  act(async () => {
    const r = await api("mode", "POST", { rehearsal: false, confirm: true });
    if (r.requeued) alert(r.requeued + " practised file(s) are queued to be entered for real. Press Start when you are ready.");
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
    leg.append(h("span", { style: "--c:" + c }, g.label + " " + (g.source ? "(" + (PDFKIND[g.source] || g.source) + ") " : "") + g.done + "/" + g.n + (g.new ? " · not approved" : "")));
  });
  wrap.append(bar, leg, h("p", { class: "note" }, "Solid = text PDF, striped = scanned. The brighter part is already done."));
  return wrap;
}

// ------------------------------------------------------------------ needs you
async function check(force) {
  const root = $("#tab-check");
  if (open && !force) return;
  const props = await api("proposals");
  const files = await api("files?status=needs_review,failed,error");
  const parts = [];
  for (const p of props) parts.push(proposalCard(p));
  parts.push(h("div", { class: "card" }, h("div", { class: "card-t" }, "Files to check (" + files.length + ")"),
    files.length ? files.map(f => h("div", { class: "item" },
      h("div", {}, h("div", { class: "bold" }, f.name), h("div", { class: "mut small" }, (f.buyer || "") + " " + STATUS_TEXT[f.status] + ": " + human(f.reason || ""))),
      h("button", { onclick: () => openFile(f.id) }, "Check"))) : h("p", { class: "mut" }, "Nothing to check.")));
  if (!open) root.replaceChildren(...parts);
}
function proposalCard(p) {
  const kind = { new: "New buyer format", study: "Format learned from the order you entered by hand", variant: "A known buyer changed the layout", repair: "A saved format stopped working" }[p.kind] || "Buyer format";
  const card = h("div", { class: "card" }, h("div", { class: "card-h" }, h("div", { class: "card-t" }, kind), h("span", { class: "mut small" }, p.waiting_files + " file(s) waiting")));
  const src = p.sample ? p.sample.name + " (" + (PDFKIND[p.sample.source_type] || "PDF") + ", " + p.sample.pages + " page(s))" : "";
  const byHand = h("button", { onclick: () => { if (confirm("You will enter the first order of this layout by hand on the review screen (not in the ERP). Continue?")) act(() => api("proposals/" + p.id + "/reject", "POST")); } }, "Enter it by hand instead");
  if (p.status === "awaiting_approval") {
    card.append(h("p", { class: "mut" }, "Look at the sample " + src + " and say whether it was read correctly."), h("button", { class: "primary", onclick: () => openProposal(p.id) }, "Look and decide"));
  } else if (p.status === "needs_paste") {
    card.append(h("p", { class: "mut" }, "Claude could not do this by itself" + (p.error ? ": " + p.error : "") + ". Check the internet and that Claude is signed in, then press Try Claude again."),
      h("div", { class: "btnrow" }, h("button", { class: "primary", onclick: () => act(() => api("proposals/" + p.id + "/again", "POST")) }, "Try Claude again"), byHand));
  } else {
    card.append(h("p", { class: "mut" }, (p.status === "running" ? "Claude is working on it…" : "Claude will look at it while the batch is running.") + (p.error ? " (" + p.error + ")" : "")), byHand);
  }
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
  return h("div", {}, h("dl", {}, Object.entries(ex.header || {}).flatMap(([k, v]) => [h("dt", {}, nice(k)), h("dd", {}, v == null ? "" : String(v))])),
    table(lines.map(L => [L._page, L.style, L.description, L.colour, sizesText(L.sizes), L.qty, L.unit_price, L.line_total]), ["Page", "Style", "Description", "Colour", "Sizes", "Qty", "Price", "Total"]),
    ex.totals && Object.keys(ex.totals).length ? h("p", { class: "note" }, "Totals on the document: " + Object.entries(ex.totals).map(([k, v]) => (k === "total_qty" ? "Quantity" : nice(k)) + " " + v).join(", ")) : null,
    (ex.warnings || []).length ? h("p", { class: "note" }, "Check: " + human(ex.warnings.join("; "))) : null);
}
async function openProposal(pid) {
  open = { type: "proposal", id: pid };
  const p = await api("proposals/" + pid);
  const root = $("#tab-check");
  const back = h("button", { onclick: () => { open = null; render(true); } }, "← Back");
  const buyer = h("input", { type: "text", placeholder: "Buyer / company name", id: "buyer", value: (p.draft_a && p.draft_a.buyer) || "" });
  const sizes = h("input", { type: "text", id: "sizes", style: "width:100%", value: sizeNames(p.values_a).join(", ") });
  const probs = ((p.report && p.report.problems) || {}).a || [];
  const keyDiffs = (p.report && p.report.key_diffs) || [];
  root.replaceChildren(back, h("div", { class: "split" },
    h("div", {}, h("iframe", { src: "/api/files/" + p.sample.id + "/pdf" }), h("a", { href: "/api/files/" + p.sample.id + "/pdf", target: "_blank", class: "small mut" }, "Open the PDF in a new window")),
    h("div", { class: "stack" },
      h("div", { class: "card" }, h("div", { class: "card-t" }, "Is this read correctly?"),
        h("p", { class: "mut small" }, "Compare the values below with the PDF on the left. Approving teaches the program this layout; every later file of this buyer is then read automatically."),
        probs.map(m => h("div", { class: "prob data" }, human(m))),
        p.kind === "study" ? h("p", { class: "note" }, keyDiffs.length ? "This format does NOT read what you typed: " + human(keyDiffs.join("; ")) : "This format reads exactly what you typed.") : null),
      h("div", { class: "card" }, h("div", { class: "card-t" }, "Values read"), valuesView(p.values_a)),
      h("div", { class: "card" }, h("div", { class: "lbl" }, h("label", { for: "buyer" }, "Buyer / company (shown on the format bar)"), buyer),
        h("div", { class: "lbl mt-s" }, h("label", { for: "sizes" }, "Size names on this document, in order (check against the PDF; separate with commas)"), sizes),
        h("div", { class: "btnrow mt-s" },
          h("button", { class: "primary", onclick: () => act(async () => {
            await api("proposals/" + pid + "/approve", "POST", { choice: "a", buyer: buyer.value, sizes: sizes.value.split(",").map(x => x.trim()).filter(Boolean) });
            open = null; }) }, "Approve this format"),
          h("button", { onclick: () => { if (confirm(p.kind === "study" ? "This format is wrong. The waiting files of this layout will be entered by hand on the review screen (not in the ERP). Continue?" : "This format is wrong. You will enter the first order of this layout by hand on the review screen (not in the ERP): the program types it into the ERP for you and learns the layout from what you typed. Continue?")) act(async () => { await api("proposals/" + pid + "/reject", "POST"); open = null; }); } }, "This format is wrong: I will enter it by hand")))))); 
}
function sizeNames(ex) { const seen = []; for (const L of (ex && ex.lines) || []) for (const k of Object.keys(L.sizes || {})) if (!seen.includes(k)) seen.push(k); return seen; }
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
  function toNumber(v) {                  // "1,250" = 1250, "4,50" = 4.5; anything unclear is refused, never guessed
    const t = v.replace(/\s/g, "");
    if (/^-?\d{1,3}(,\d{3})+(\.\d+)?$/.test(t)) return Number(t.replace(/,/g, ""));
    if (/^-?\d+,\d{1,2}$/.test(t)) return Number(t.replace(",", "."));
    return t.includes(",") ? NaN : Number(t);
  }
  function gather() {
    const header = {}; for (const [k, i] of Object.entries(hIn)) if (i.value.trim() !== "" || k in hdr) header[k] = i.value.trim();     // an emptied box really empties the value
    const lines = rows.map(r => {
      const o = { _page: r.L._page, sizes: {} };
      for (const k of lineKeys) { const v = r.cells[k].value.trim(); o[k] = v === "" ? null : NUM[k] ? toNumber(v) : v; if (NUM[k] && v !== "" && Number.isNaN(o[k])) throw new Error("'" + v + "' is not a number (" + nice(k) + ")"); }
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
  const anyway = h("button", { hidden: true, onclick: () => { if (confirm("I have checked every value against the PDF and want to enter it despite the warnings.")) act(() => send("approve", true)); } }, "Approve anyway");
  const showProbs = ps => { probBox.replaceChildren(...ps.map(p => h("div", { class: "prob " + p.kind }, human(p.msg)))); anyway.hidden = !ps.length || ps.some(p => p.kind === "structural"); };
  showProbs(f.problems || []);
  async function send(action, override) {
    const body = { action, override };
    if (action === "approve") body.values = gather();
    const r = await api("files/" + fid + "/review", "POST", body);
    if (r.done) { open = null; return; }
    showProbs(r.problems); throw new Error("Not saved yet. " + r.problems.length + " problem(s) are listed; fix the values, or press 'Approve anyway' (when shown) if you checked them against the PDF.");
  }
  const canReview = ["needs_review", "failed", "rehearsed"].includes(f.status) && !!f.extracted;
  const canReread = ["failed", "skipped", "error"].includes(f.status);
  const stages = f.stages || { saved: [], unsure: [] };
  const waiting = ["needs_review", "failed"].includes(f.status);
  const unsure = waiting ? stages.unsure : [];
  const onlyCarryOn = stages.staged && unsure.length > 0;                    // approving would only come back with the same question
  const shot = (f.entries || []).find(e => !e.ok && e.screenshot);
  const buttons = h("div", { class: "btnrow" },
    unsure.length ? h("button", { class: "primary", onclick: () => { if (confirm("Look in the ERP first. Is this really saved there: " + unsure.join(", ") + "? The program will NOT type it again and carries on with the next step.")) act(async () => { await api("files/" + fid + "/carry-on", "POST"); open = null; }); } }, "It was saved in the ERP, carry on") : null,
    canReview && !onlyCarryOn ? h("button", { class: unsure.length ? "" : "primary", onclick: () => act(() => send("approve", false)) }, waiting && stages.saved.length ? "Carry on (enters only what is missing)" : "Values are correct: approve") : null,
    canReview && !onlyCarryOn ? anyway : null,
    canReview || f.status === "error" ? h("button", { onclick: () => { if (confirm("Skip this file? It will not be entered. You can bring it back later with 'Read again' on the Files page.")) act(() => send("skip", false)); } }, "Skip this file") : null,
    canReread ? h("button", { class: canReview ? "" : "primary", onclick: () => act(async () => { await api("files/" + fid + "/retry", "POST"); open = null; }) }, "Read again") : null);
  root.replaceChildren(h("button", { onclick: () => { open = null; render(true); } }, "← Back"),
    h("div", { class: "split" }, h("div", {}, h("iframe", { src: "/api/files/" + fid + "/pdf" }), h("a", { href: "/api/files/" + fid + "/pdf", target: "_blank", class: "small mut" }, "Open the PDF in a new window")),
      h("div", { class: "stack" },
        h("div", { class: "card" }, h("div", { class: "card-t" }, f.name), h("p", { class: "mut small" }, (f.buyer || "") + " · " + STATUS_TEXT[f.status] + (f.reason ? ": " + human(f.reason) : "")), probBox,
          waiting && (stages.saved.length || unsure.length) ? h("p", { class: "note" }, (stages.saved.length ? "Saved in the ERP: " + stages.saved.join(", ") + ". " : "") + (unsure.length ? "Not sure: " + unsure.join(", ") + "." : "")) : null,
          waiting && shot ? h("p", {}, h("a", { href: "/api/shots/" + shot.screenshot, target: "_blank" }, "Open the picture of the ERP when it stopped")) : null,
          lowc.size ? h("p", { class: "note" }, "Some values came from a scan with low confidence: check them against the PDF.") : null),
        ex.manual ? h("div", { class: "card" }, h("div", { class: "card-t" }, "Enter this order by hand here, not in the ERP"),
          h("p", { class: "mut small" }, "Type the values from the PDF into the boxes below and press approve. The program enters the order into the ERP for you and learns this layout from what you typed, so similar orders need no typing. Typing it in the ERP yourself teaches the program nothing; if you already did, press 'Skip this file'.")) : null,
        !f.extracted ? null : h("div", { class: "card edit" }, h("div", { class: "card-t" }, "Order"), header, h("div", { class: "card-t mt" }, "Lines (sizes as  S:12, M:24)"), grid, canReview ? addLine : null),
        h("div", { class: "card" }, msg, buttons,
          canReview || canReread ? null : h("p", { class: "mut small" }, "Nothing to do here: this file is only shown."),
          f.entries.length ? h("details", { class: "msgs mt-s" }, h("summary", {}, "Entry history"), h("ul", {}, f.entries.map(e => h("li", {}, when(e.ts) + " " + (e.mode === "rehearsal" ? "practice" : "live") + (e.ok ? " ok " : " FAILED ") + (e.erp_ref || "") + " " + human(e.message || ""))))) : null))));
}

// ------------------------------------------------------------------ files, formats, log, claude
async function files(force) {
  if (open) return;
  const root = $("#tab-files"), all = await api("files?limit=1000" + (fileBatch.v ? "&batch=" + encodeURIComponent(fileBatch.v) : ""));
  const bl = await api("batches");
  const sel = h("select", { onchange: e => { fileBatch.v = e.target.value; files(true); } }, h("option", { value: "" }, "All batches"), bl.map(b => h("option", { value: b.id, selected: b.id === fileBatch.v }, bname(b.id))));
  if (!force && document.activeElement && document.activeElement.tagName === "SELECT") return;
  root.replaceChildren(h("div", { class: "card" }, h("div", { class: "card-h" }, h("div", { class: "card-t" }, "Files (" + all.length + ")"), sel),
    h("div", { class: "tw tall" }, h("table", {}, h("thead", {}, h("tr", {}, ["Name", "Batch", "Buyer", "Type", "Status", "Note"].map(c => h("th", { class: "l" }, c)))),
      h("tbody", {}, all.map(f => h("tr", { onclick: () => { open = null; if (["needs_review", "failed", "rehearsed", "ready", "entered", "skipped", "error"].includes(f.status)) { tab = "files"; openFile(f.id); } } },
        h("td", { class: "l" }, f.name), h("td", { class: "l" }, f.batch_id ? bname(f.batch_id) : ""), h("td", { class: "l" }, f.buyer || ""), h("td", { class: "l" }, PDFKIND[f.source_type] || ""), h("td", { class: "l" }, STATUS_TEXT[f.status] || f.status),
        h("td", { class: "l", style: "white-space:normal" }, human(f.reason || "")))))))));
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
      b.archivable ? h("button", { class: "sm", title: "Move this batch's PDFs from the queue folder to the archive folder", onclick: () => { if (confirm("Archive this batch?\n\nIts PDFs move from the queue folder to the archive folder. The history stays.")) act(() => api("batches/" + encodeURIComponent(b.id) + "/archive", "POST")); } }, "Archive") : null));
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
  const delay = inp("number", v.delay_s, { min: 0, max: 60, step: 0.5 }), cap = inp("number", v.max_calls_per_hour, { min: 1, max: 100 });
  const browser = sel(v.browser_channel, [["", "Built-in Chromium"], ["chrome", "Google Chrome"], ["msedge", "Microsoft Edge"]]);
  const hl = h("input", { type: "checkbox", checked: v.headless, onchange: dirty });
  const harmless = h("textarea", { rows: "4", oninput: dirty }, (v.stop_popups || []).join("\n"));
  const okTexts = h("textarea", { rows: "4", oninput: dirty }, (v.harmless_popups || []).join("\n"));
  const row = (label, el, hint) => [h("label", {}, label), el, hint ? h("div", { class: "hint" }, hint) : null];
  const save = () => act(async () => {
    const body = { inbox_dir: inbox.value, delay_s: delay.value, max_calls_per_hour: cap.value, browser_channel: browser.value, headless: hl.checked, stop_popups: harmless.value.split("\n"), harmless_popups: okTexts.value.split("\n"),
      erp: { url: url.value, user: user.value, password: pass.value } };
    await api("settings", "POST", body); open = null;
  });
  const upd = h("div", { class: "card" }, h("div", { class: "card-t" }, "Updates"), h("p", { class: "note" }, "Updates change only the program. Your buyers, formats, ERP login, history and PDFs are never touched, and an update that does not fit this PC's files is undone automatically."));
  const upOut = h("div", { class: "mt-s" });
  api("update").then(u => upd.insertBefore(h("p", { class: "mut small" }, "Installed: version " + u.version + (u.commit ? " (" + u.commit + ", " + u.branch + ")" : "")), upOut)).catch(() => {});
  const comeBack = async (old, message) => {              // wait for the NEW program, then reload this page
    upOut.replaceChildren(h("p", {}, message + " Restarting… this page comes back by itself. Do not close the program."));
    for (let i = 0; i < 90; i++) {
      await new Promise(r => setTimeout(r, 2000));
      try { if ((await api("status")).boot !== old) return location.reload(); } catch (_) {}
    }
    upOut.replaceChildren(h("p", { class: "prob structural" }, "The program did not come back. Double-click the ERP Autoflow shortcut (or start.bat). Nothing is lost."));
  };
  const say = (text, cls) => upOut.replaceChildren(h("p", { class: cls || "" }, text));
  const updateBtn = h("button", { class: "primary", onclick: async () => {
    open = { type: "settings" };            // the page must not redraw over the answer
    updateBtn.disabled = true;
    try {
      say("Looking for a new version…");
      const i = await api("update/check", "POST");
      if (i.up_to_date && i.state === "clean") return say("Already up to date (version " + i.current + ").");
      const replace = i.state !== "clean", news = i.changes.length ? "\n\nWhat is new:\n- " + i.changes.slice(0, 8).join("\n- ") : "";
      const ask = (replace ? "This PC's program files differ from the release. Replace them with version " + i.latest + "? What differs is saved first."
        : "Install version " + i.latest + " now?") + "\n\nThe program restarts by itself. Orders, formats, ERP login and history are kept. The ERP window closes; you may have to sign in again." + news;
      if (!confirm(ask)) return say("Not updated.");
      say("Updating… this can take a few minutes. Do not close the program.");
      const old = S.boot, r = await api("update/apply", "POST", { converge: replace });
      if (r.restarting) await comeBack(old, r.message); else say(r.message);
    } catch (e) { say(e.message, "prob structural"); }
    finally { updateBtn.disabled = false; }
  } }, "Update");
  upd.append(h("div", { class: "btnrow" }, updateBtn), upOut);
  root.replaceChildren(
    h("div", { class: "card" }, h("div", { class: "card-t" }, "ERP login"),
      h("p", { class: "note" }, "Saved on this PC only, in the private .env file. It is never uploaded or shared through git, and the password is never shown again."),
      h("div", { class: "formgrid" }, row("ERP address", url), row("User name", user), row("Password", pass))),
    h("div", { class: "card" }, h("div", { class: "card-t" }, "Folders"),
      h("div", { class: "formgrid" },
        row("Inbox folder", inbox, "Where PDFs are dropped. Now: " + v.inbox_path + ". Run install_shortcuts.bat again after changing it so the Desktop shortcut follows."),
        row("", h("div", { class: "btnrow" }, d.suggested_inbox ? h("button", { onclick: () => { inbox.value = d.suggested_inbox; dirty(); } }, "Use the Desktop (folder ERP Inbox)") : null,
          h("button", { onclick: () => act(() => api("open-folder/inbox", "POST")) }, "Open inbox now"))))),
    h("div", { class: "card" }, h("div", { class: "card-t" }, "Entering"),
      h("div", { class: "formgrid" },
        row("Pause between orders (seconds)", delay, "Slower is gentler on the ERP. 1 to 2 seconds is a good start."),
        row("Browser for the ERP", browser), row("Hide the browser window", hl, "Leave off until the first live order has been watched."),
        row("Most Claude calls per hour", cap, "A safety limit."),
        row("Harmless pop-up texts (one phrase per line)", okTexts, "A message containing one of these is closed with OK even if it has a danger word. At least 5 characters each."),
        row("Extra words that stop the order (one per line)", harmless, "ERP messages saying error, delete, remove, overwrite, discard, fail or not saved already stop the order and show you the exact text. Add other words here. Right after a Save, a message that does not read like done (saved, success, added, updated) also stops it: add its text on the left if it is fine. Every other message, warnings too, is closed with OK."))),
    h("div", { class: "btnrow" }, h("button", { class: "primary", onclick: save }, "Save settings"), h("button", { onclick: () => { open = null; settings(true); } }, "Discard changes")), upd, programCard());
}
async function formats() {
  const root = $("#tab-formats"), fm = await api("formats");
  const url = f => "formats/" + encodeURIComponent(f.format_id);
  const grid = (list, buttons) => h("div", { class: "tw tall" }, h("table", {}, h("thead", {}, h("tr", {}, ["Buyer", "Type", "Version", "Approved", "Files", "First order checked", "Sizes", "Learned rules", ""].map(c => h("th", { class: "l" }, c)))),
    h("tbody", {}, list.map(f => h("tr", {}, h("td", { class: "l" }, f.buyer), h("td", { class: "l" }, PDFKIND[f.source_type] || f.source_type), h("td", { class: "l" }, f.version),
      h("td", { class: "l" }, (f.approved_at || "").replace("T", " ")), h("td", { class: "l" }, f.files),
      h("td", { class: "l", style: "white-space:normal" }, !(f.check && f.check.state) ? "Not yet: Claude checks the first real order" : f.check.state === "passed" ? "Yes, " + f.check.at : "Problem found " + f.check.at + ": " + (f.check.notes || []).slice(-1)[0]), h("td", { class: "l" }, (f.known_sizes || []).join(" ")),
      h("td", { class: "l", style: "white-space:normal" }, (f.rules || []).length ? [f.rules.map(r => nice(r.field) + " like " + r.shape + " (" + r.files + " files)").join("; "), " ",
        h("button", { class: "sm", onclick: () => { if (confirm("Forget the learned rules of this format?")) act(() => api(url(f) + "/rules/reset", "POST", {})); } }, "Forget rules")] : h("span", { class: "mut" }, "none yet")),
      h("td", { class: "l" }, f.builtin ? "" : h("div", { class: "btnrow" }, buttons(f))))))));
  const used = fm.filter(f => !f.retired), gone = fm.filter(f => f.retired);
  root.replaceChildren(
    h("div", { class: "card" }, h("div", { class: "card-t" }, "Buyer formats in use (" + used.length + ")"),
      h("p", { class: "note" }, "Saved on this PC only."),
      used.length ? grid(used, f => h("button", { onclick: () => { if (confirm("Remove the format of " + f.buyer + "?\n\nIt is no longer used, and files waiting with it are read again. It moves to the list below, where you can restore it.")) act(() => api(url(f) + "/retire", "POST", { retired: true })); } }, "Remove"))
        : h("p", { class: "mut" }, "None yet.")),
    gone.length ? h("div", { class: "card" }, h("div", { class: "card-t" }, "Removed formats (" + gone.length + ")"),
      h("p", { class: "note" }, "Not used. Restore one, or delete it for good."),
      grid(gone, f => [h("button", { onclick: () => act(() => api(url(f) + "/retire", "POST", { retired: false })) }, "Restore"),
        h("button", { class: "danger", onclick: () => { if (confirm("Delete the format of " + f.buyer + " permanently?\n\nThis cannot be undone. The history of entered orders stays.")) act(() => api(url(f) + "/delete", "POST")); } }, "Delete permanently")])) : "");
}
async function log() {
  const root = $("#tab-log"), [ev, en] = await Promise.all([api("events?limit=150"), api("entries?limit=60")]);
  root.replaceChildren(
    h("div", { class: "card" }, h("div", { class: "card-t" }, "What happened"), h("div", { class: "tw tall" }, h("table", {}, h("tbody", {}, ev.map(e => h("tr", {}, h("td", { class: "l mut" }, when(e.ts)), h("td", { class: "l lvl-" + e.level }, e.level), h("td", { class: "l", style: "white-space:normal" }, e.msg))))))),
    h("div", { class: "card" }, h("div", { class: "card-t" }, "Entries into the ERP"), h("div", { class: "tw tall" }, h("table", {}, h("thead", {}, h("tr", {}, ["When", "File", "Order", "Mode", "Result", "Reference / note", "Picture"].map(c => h("th", { class: "l" }, c)))),
      h("tbody", {}, en.map(e => h("tr", {}, h("td", { class: "l" }, when(e.ts)), h("td", { class: "l" }, e.name || ""), h("td", { class: "l" }, e.po_key || ""), h("td", { class: "l" }, e.mode === "rehearsal" ? "practice" : "live"), h("td", { class: "l" }, e.ok ? "ok" : "FAILED"),
        h("td", { class: "l", style: "white-space:normal" }, (e.erp_ref || "") + " " + (e.message || "")), h("td", { class: "l" }, e.screenshot ? h("a", { href: "/api/shots/" + e.screenshot, target: "_blank" }, "open") : ""))))))));
}
let selftest = "";                                       // kept, so the answer stays on screen when the page redraws
async function claude(force) {
  if (open && !force) return;
  const root = $("#tab-claude"), u = S.claude;
  root.replaceChildren(h("div", { class: "card" }, h("div", { class: "card-t" }, "Claude"),
    h("p", { class: "mut small" }, "Claude learns new buyer formats and fills in doubtful values with every digit hidden; the program reads the real values from the PDF and checks them. Two things are shown to it unhidden: the first order of a new format before it is saved, and a picture of the ERP page when entry gets stuck (never a sign-in page or password)."),
    h("dl", {}, h("dt", {}, "Installed"), h("dd", {}, u.installed ? "yes" : "NO: install Claude Code on this PC"), h("dt", {}, "Calls in the last hour"), h("dd", {}, u.calls_hour + " of " + u.cap_hour),
      u.blocked_until ? [h("dt", {}, "Paused until"), h("dd", {}, when(u.blocked_until))] : null),
    h("div", { class: "btnrow" }, h("button", { onclick: () => act(async () => { const r = await api("claude/selftest", "POST"); selftest = r.ok ? "Claude is working." : "Claude is NOT working: " + (r.error || "no answer"); }) }, "Test Claude connection (uses 1 call)")),
    h("p", {}, selftest)));
}
refresh().then(() => render(true));
