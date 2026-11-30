"""Playwright adapter driven by site/erp_adapter.json (or config/erp_adapter.json when there is no site file).

The whole ERP form is described as a list of STEPS in that JSON file, so recording the form with `playwright codegen` and
translating its clicks into steps is all the on-site work. Nothing in this file knows what the ERP looks like.

Steps (every string value is a template, see render()):
  {"do":"goto","url":"..."}                     {"do":"click","selector":"..."}
  {"do":"fill","selector":"..","value":".."}    {"do":"type","selector":"..","value":"..","delay_ms":40}   (real keystrokes, for lookups)
  {"do":"select","selector":"..","value":"..","by":"label|value"}   {"do":"check","selector":".."}   {"do":"press","key":"Enter"}
  {"do":"wait","selector":"..","state":"visible"}   {"do":"sleep","ms":300}   {"do":"expect_text","selector":"..","contains":".."}
  {"do":"capture","selector":"..","attr":"text|value|<html attribute>","as":"erp_ref","regex":"optional (group 1)"}
  {"do":"for_each","over":"lines|sizes","steps":[...]}      inside "lines": {line_no}, {style}, {qty}, ...  inside "sizes": {size_no}, {size_name}, {size_qty}
Any step may have  "if":"{field}"  (runs only when the field is non-empty)  and  "commit":true  (the Save click).
Conditions on the PAGE:  "if_empty":"<selector>" (only when that input/cell is empty: e.g. add a colour only if the ERP left the row blank)
                         "if_visible":"<selector>" (only when it is showing).   "optional":true  (click/wait that may legitimately not happen, e.g. a popup).
Row scoping:  {"do":"click","selector":"text=StyleAdd","in_row":"{po_number}"}  clicks the button inside the table row that contains that text.
Keys after typing:  {"do":"fill",...,"then_press":"Tab"}  (size boxes that take one value at a time).
Row check:  {"do":"expect_row","text":"{po_number}"}  stops THIS file (not the batch) with "order not found" when the list has no such row.
Native browser pop-ups (alert/confirm):  {"do":"dialog","action":"accept"}  once, before the step that opens them.
Colours (one style row holds several colour rows):  {"do":"expect_colours","table":"#tblcolordetails","column":"Color"}  stops the order (a person decides)
  when the colours the ERP shows for the style are not exactly the colours of the order.
  {"do":"fill_grid","table":"..","by":"colours","values":"sizes|rates","row":1,"first_row":1,"input":"..."}  fills the grid row of EACH colour (found by the colour
  text in its first two cells; with one colour and no such text the row number "row" is used), sizes by header text; per-size rates with values=rates.
  "check":true compares what the grid shows instead of typing (used in a stage's "verify" steps).
  {"do":"expect_shown","value":"{style_code}","not_in":"#list"}  the value is visible somewhere (text, a box, a chosen option), outside
  "not_in"; with "in":"boxes" only inside a text box.
  "try":[selectors] on a step: what the screen shows (text, hint text) first; the first visible one is used, "selector" is the last resort.
  "shown_ok":true on select2: nothing to do when a dropdown already shows the value. A stage's "recheck" = how to look afresh later.
Optional on any step: "label" (what the target is called, for messages: "the Edit button"), "timeout_ms" (optional click/wait, expect_* checks).
A stage may carry "verify":[steps that only look] and "missing":"plain message": after its Save the stage counts as saved only when those
steps succeed (repeated for "verify_ms", 8000). A message box after a Save may be absent; if one shows, it must read like "done".
Away from a Save only danger words stop. Every NEEDED value the steps use must be filled in before anything is typed.
In rehearsal mode the step marked commit is NOT executed: the form is screenshotted instead and the record is abandoned.
Templates: {name}  {name|%d/%m/%Y}  {unit_price|.2f}  {env.ERP_USER}  {port}. A name that does not exist is an error (fail closed).
"""
import datetime as dt
import hashlib
import json
import logging
import os
import re
import socket
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlparse

from .. import atomic, paths, settings
from . import autologin
from .base import (STAGE_NAMES, BrowserClosed, Aborted, Adapter, CheckStop, ClaudeWait, EntryResult, ERPError, MissingValue, OrderNotFound,
                   Stopped, StructuralError, compare_values)

log = logging.getLogger("erpflow")

# An ERP message containing one of these is never answered OK ("delet" also matches deleted / deleting). "warning" is deliberately
# not here: many warnings are harmless.
DANGER_WORDS = ("error", "delet", "remov", "overwrit", "discard", "fail", "not saved")
# Directly after a Save click a message is accepted only when it reads like "done" (SAVE_DONE, or the step's "allow" list) and holds
# none of these words. A refusing or unknown message stops the order. No message at all is fine: the stage's "verify" steps look.
SAVE_DENY = re.compile(r"\b(not|fail\w*|error\w*|already|duplicat\w*|exist\w*|invalid\w*|cannot|unable|\w+n't)\b", re.I)
SAVE_DONE = re.compile(r"\b(success\w*|saved|updated|added|inserted|created|loaded|completed|done)\b|has been made", re.I)

# The values the ERP form must be given, by their name in the steps. Each one the adapter uses must be filled in before anything is typed.
# (Description and Certification may be empty. Season and Currency too: the ERP fills them from the style, and a step stops the order if
# it did not.)
NEEDED = {"buyer_label": "Buyer", "ref_no": "Ref No", "po_number": "Buyer PO number", "order_qty": "Order quantity", "unit_label": "Order Unit",
          "po_date": "Order Date and Ref Date", "style_option": "Style", "assort_no": "Assortment No", "ship_date": "Ship Date", "destination": "Destination", "load_port": "Load Port", "qty": "Ship Quantity",
          "allowance": "Allowance", "del_date": "Delivery Date"}

# what the program is doing in a step, for messages a person reads
VERBS = {"click": "pressing", "press": "pressing the key", "fill": "typing into", "type": "typing into", "select": "choosing in",
         "select2": "choosing in", "check": "ticking", "wait": "waiting for", "popup": "waiting for the ERP's message",
         "fill_grid": "filling the size grid", "expect_value": "checking", "expect_text": "checking", "expect_not_text": "checking",
         "expect_colours": "checking the colours", "expect_shown": "looking for", "expect_row": "looking for the order in the list", "capture": "reading",
         "goto": "opening the page"}
ACTIONS = ("goto", "click", "fill", "type", "select", "select2", "check", "press", "fill_grid")
HEALABLE = ("click", "fill", "type", "select", "check")          # steps whose element Claude may point out again
# an element that reads like this is never pressed in place of a step that does not save
SAVING_WORDS = re.compile(r"\b(save|submit|update|delete|remove|confirm|post|approve)\b|^\s*(add|ok)\s*$", re.I)
# the interactive elements of the page, for the stuck handler. Values of text boxes are not listed; password boxes only as "there is one".
OUTLINE_JS = r"""() => [...document.querySelectorAll('input,select,textarea,button,a,[role],[onclick],[title]')].map(e => {
  const t = (e.type || '').toLowerCase(), button = ['button', 'submit', 'reset'].includes(t);
  const seen = !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length) && getComputedStyle(e).visibility !== 'hidden';
  const o = {tag: e.tagName.toLowerCase(), id: e.id, name: e.getAttribute('name'), type: t, role: e.getAttribute('role'), title: e.title,
    text: (button ? e.value : e.tagName === 'INPUT' || e.tagName === 'SELECT' ? '' : e.innerText || '').trim().replace(/\s+/g, ' ').slice(0, 60),
    placeholder: e.getAttribute('placeholder'), cls: String(e.className || '').slice(0, 60), enabled: !e.disabled, visible: seen};
  return Object.fromEntries(Object.entries(o).filter(([, v]) => v !== '' && v !== null));
}).sort((a, b) => b.visible - a.visible).slice(0, 150)"""
ON_SCREEN_JS = r"""e => { const r = e.getBoundingClientRect(); if (!r.width || !r.height || r.bottom <= 0 || r.right <= 0) return false;
  for (let n = e; n; n = n.parentElement) { const s = getComputedStyle(n);
    if (s.visibility === 'hidden' || s.display === 'none' || Number(s.opacity) < 0.05) return false; }
  return true; }"""
FACTS_JS = r"""e => ({id: e.id || '', title: e.title || '', type: (e.getAttribute('type') || '').toLowerCase(),
  text: (['INPUT'].includes(e.tagName) ? (['button', 'submit'].includes((e.type || '').toLowerCase()) ? e.value : '') : e.innerText || '').trim().slice(0, 80)})"""


# The page for a self-repair: what is hidden is marked, so a copy judged without styles or scripts finds what the live page finds.
EVIDENCE_JS = """() => { const live = [...document.querySelectorAll('body *')];
  for (const el of live) { const s = getComputedStyle(el); if (s.display === 'none' || s.visibility === 'hidden') el.setAttribute('data-erp-hidden', '1');
    if (el.matches('input:not([type=password]):not([type=hidden]),textarea,select')) el.setAttribute('data-erp-value', el.value); }
  const copy = document.documentElement.cloneNode(true);
  for (const el of live) { el.removeAttribute('data-erp-hidden'); el.removeAttribute('data-erp-value'); }
  copy.querySelectorAll('script,style,link,iframe,noscript,meta,base').forEach(el => el.remove());
  copy.querySelectorAll('input[type=password],input[type=hidden]').forEach(el => el.removeAttribute('value'));
  return copy.outerHTML; }"""


def _step_key(stage, step):
    return [stage or "", step.get("do"), step.get("label") or step.get("was") or step.get("selector") or step.get("table") or ""]


class _StageSaved(Exception):
    """After a stop, the ERP check showed that the stage is saved: the rest of its steps is not needed."""


def _words(*things):
    """'#btnAdd', 'Add', 'button Add' -> {'add'}: what a button is called, without the usual prefixes."""
    out = set()
    for t in things:
        w = re.sub(r"[^a-z]", "", str(t or "").lower())
        out.add(re.sub(r"^(?:btn|button|cmd|lnk)+", "", w))
    return out - {""}


def _same_button(step, facts):
    """Is the suggested element the one a person would press for this Save? Same text or same id family as the step's own."""
    sel = str(step.get("was") or step.get("selector") or "")
    wanted = _words(step.get("label"), *re.findall(r"#([\w-]+)", sel),
                    *re.findall(r"""(?:has-text\(|title=|text=)['"]?([^'")\]]+)""", sel))
    if re.search(r"delete|remove|cancel|close", f"{facts['id']} {facts['text']} {facts['title']}", re.I):
        return False
    return bool(wanted & _words(facts["id"], facts["text"]))       # (a tooltip alone, such as a "+" titled Add, is not enough)

STEP_TYPES = {"goto", "click", "fill", "type", "select", "check", "press", "wait", "sleep", "expect_text", "expect_row", "capture", "for_each", "dialog", "stage", "select2", "popup", "fill_grid", "expect_value", "expect_not_text", "expect_colours", "expect_shown"}
# is the value shown anywhere on the page: in visible text, a text box or the chosen option of a list? (never inside `not_in`)
SHOWN_JS = r"""([want, skip, boxes]) => {
  const norm = t => String(t || '').replace(/\s+/g, ' ').toLowerCase(), w = norm(want).trim();
  const visible = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length) && getComputedStyle(e).visibility !== 'hidden';
  return [...document.body.querySelectorAll('*')].some(e => {
    if ((skip && e.closest(skip)) || ['SCRIPT', 'STYLE', 'OPTION'].includes(e.tagName) || !visible(e)) return false;
    if (boxes && !['INPUT', 'TEXTAREA'].includes(e.tagName)) return false;
    if (e.tagName === 'SELECT') return [...e.selectedOptions].some(o => norm(o.text).includes(w));
    if (e.tagName === 'INPUT' || e.tagName === 'TEXTAREA') return !['password', 'hidden'].includes(e.type) && norm(e.value).includes(w);
    return [...e.childNodes].some(n => n.nodeType === 3 && norm(n.textContent).includes(w));
  });
}"""
_TPL = re.compile(r"\{([A-Za-z_][\w.]*)(?:\|([^}]*))?\}")


class _Rehearsal(Exception):
    pass


def _walk_steps(steps):
    for st in steps or []:
        yield st
        yield from _walk_steps(st.get("steps"))
        yield from _walk_steps(st.get("verify"))
        yield from _walk_steps(st.get("recheck"))


def _save_clicks(stage):
    return tuple((s.get("selector"), s.get("key")) for s in _walk_steps(stage.get("steps")) if s.get("commit"))


def bring_up_to_date(cfg):
    """A step file made from the first survey of this ERP (same Order Save, no "flow" mark) does not match how the ERP really works after
    the Style: there the shipment is opened from the style's row and ONE Save stores quantities and rates. Those parts are taken from the
    shipped example; the company's own Order and Style steps, address and sign-in stay. -> True when it was changed."""
    if cfg.get("flow") or not (("#btnAdd", None) in _save_clicks_of(cfg) or "#tMbody" in json.dumps(cfg)):   # this ERP's order list
        return False
    shipped = next((c for c in (json.loads(f.read_text(encoding="utf-8")) for f in sorted((paths.CODE_ROOT / "config" / "examples").glob("*.json")))
                    if c.get("flow") and "#tMbody" in json.dumps(c)), None)
    new = shipped and next((s for s in _walk_steps(shipped.get("entry")) if s.get("do") == "stage" and s.get("name") == "shipment"), None)
    loop = next((s for s in _walk_steps(cfg.get("entry")) if s.get("do") == "for_each"
                 and any(x.get("name") == "shipment" for x in s.get("steps", []))), None)
    if not new or not loop:
        return False
    loop["steps"] = [new if s.get("name") == "shipment" else s for s in loop["steps"] if s.get("name") != "rate"]
    ours = {s.get("name"): s for s in _walk_steps(shipped.get("entry")) if s.get("do") == "stage"}
    remove = next((s.get("remove") for s in _walk_steps(shipped.get("entry")) if s.get("do") == "expect_colours"), None)
    for s in _walk_steps(cfg.get("entry")):
        if s.get("do") == "expect_colours" and remove:
            s.setdefault("remove", remove)
        if s.get("do") == "stage" and s.get("name") in ("post", "style"):    # today's way of looking at what was saved
            for key in ("verify", "missing"):
                s[key] = ours[s["name"]][key]
    for s in cfg.get("find_order") or []:
        if s.get("do") == "capture" and "td:nth-child(4)" not in s["selector"]:
            s["selector"] = shipped["find_order"][-1]["selector"]
    cfg["readback"], cfg["flow"] = shipped["readback"], shipped["flow"]
    return True


def _save_clicks_of(cfg):
    return {(s.get("selector"), s.get("key")) for s in _walk_steps(cfg.get("entry")) if s.get("commit")}


def borrow_verify(cfg):
    """A step file copied from an earlier shipped example has no "verify" steps. Take them (they only look, they cannot save) from the
    shipped example whose stage of the same name presses the same Save button. Returns the stages filled in."""
    have, done = {}, []
    for f in sorted((paths.CODE_ROOT / "config" / "examples").glob("*.json")):
        for s in _walk_steps(json.loads(f.read_text(encoding="utf-8")).get("entry")):
            if s.get("do") == "stage" and s.get("verify") and _save_clicks(s):
                have[(s["name"], _save_clicks(s))] = s
    for s in _walk_steps(cfg.get("entry")):
        src = s.get("do") == "stage" and not s.get("verify") and have.get((s.get("name"), _save_clicks(s)))
        if src:
            s["verify"], s["missing"] = src["verify"], src.get("missing")
            if src.get("recheck"):
                s["recheck"] = src["recheck"]
            done.append(s["name"])
    return done


# The order list shows the order number and, inside "Ref No", the style code: its row passed for the style's row, so the program never
# left the list and called an unsaved style saved. The row counts only on a page without the list's own Add button.
STYLE_ROW = 'tr:has(td:text-is("{order_ref}")):has-text("{style_code}")'
OFF_THE_LIST = "body:not(:has(#AddnewOrd-)) "


LEARNED_STEPS = ("click", "fill", "type", "select", "select2", "check", "wait", "fill_grid")


def repairs_file():
    return paths.SITE / "step_repairs.json"


def saved_repairs():
    """This PC's own step repairs (see selffix.py). They are data, they survive updates, and a damaged file counts as none."""
    f = repairs_file()
    if not f.exists():
        return []
    try:
        return list(json.loads(f.read_text(encoding="utf-8"))["changes"])
    except (OSError, ValueError, KeyError, TypeError) as e:
        log.warning("%s cannot be read, so it is not used: %s", f.name, e)
        return []


def _step_lists(cfg):
    """(stage name or "", list of steps) for every list of steps in a step file."""
    def walk(steps, stage):
        yield stage, steps
        for s in steps:
            inner = s.get("name") if s.get("do") == "stage" else stage
            for key in ("steps", "verify", "recheck"):
                if s.get(key):
                    yield from walk(s[key], inner)
    for part in ("find_order", "open_new", "open_existing", "entry"):
        if cfg.get(part):
            yield from walk(cfg[part], "")
    if (cfg.get("readback") or {}).get("steps"):
        yield from walk(cfg["readback"]["steps"], "readback")


def apply_repairs(cfg, changes):
    """{"stage": "shipment", "match": {"do": "click", "label": ".."}, "set": {..}} or {.., "insert": {a step put before the match}}.
    A change whose step no longer exists (an update replaced it) does nothing."""
    for change in changes:
        for stage, steps in list(_step_lists(cfg)):
            if change.get("stage") and stage != change["stage"]:
                continue
            hits = [i for i, s in enumerate(steps) if all(s.get(k) == v for k, v in change["match"].items())]
            for i in reversed(hits):
                if "insert" in change:
                    steps.insert(i, dict(change["insert"]))
                else:
                    steps[i] = {**steps[i], **change["set"]}


def prepare(cfg, repairs=None):
    """A step file as the program RUNS it, whatever its age. The adapter and the update self-check both go through here: a check of the
    file as it lies on disk refused every update on a PC with an older copy. Changes `cfg` and returns the version to write back."""
    if bring_up_to_date(cfg):
        log.info("step file: the shipment and read-back steps are now the program's own (one Save for quantities and rates)")
    source = json.loads(json.dumps(cfg))                  # what a corrected selector is written back into
    borrowed = borrow_verify(cfg)
    if borrowed:
        log.info("step file has no verify steps for %s: using the program's own", ", ".join(borrowed))
    start = '"' + json.dumps(STYLE_ROW)[1:-1]              # at the start of a selector only: any copy of the file, once
    cfg.update(json.loads(json.dumps(cfg).replace(start, '"' + OFF_THE_LIST + start[1:])))
    apply_repairs(cfg, saved_repairs() if repairs is None else repairs)       # never written back into the step file
    return source


def _doing(step):
    """'pressing the Edit button': the step in words. A step may say what its target is called with "label"."""
    do, sel = step.get("do"), str(step.get("selector") or "")
    name = step.get("label")
    if not name:
        m = re.search(r"title=['\"]?(\w+)|has-text\(['\"]([^'\"]+)|^text=(.+)$", sel)
        name = f"the {next(g for g in m.groups() if g)} button" if m else sel
    if do == "capture" and not step.get("label"):
        name = "the ERP's order number" if step.get("as") == "order_ref" else step.get("as")
    if do in ("goto", "popup", "fill_grid", "expect_row", "sleep", "dialog"):
        name = ""
    if step.get("commit"):
        return "pressing SAVE" if str(name).casefold() == "save" else f"pressing Save ({name or sel})"
    return f"{VERBS.get(do, do)} {name}".strip()


def adapter_problems(cfg):
    """Mistakes in an adapter file that would make it unsafe. Used when the adapter loads and by the self-check."""
    out = []
    stages = []

    staged = any(st.get("do") == "stage" for st in _walk_steps(cfg.get("entry")))

    def walk(steps, where, found):
        for i, st in enumerate(steps or []):
            if st.get("do") not in STEP_TYPES:
                out.append(f"{where} step {i + 1}: unknown step type {st.get('do')!r}")
            if st.get("commit"):
                if st.get("do") not in ("click", "press"):
                    out.append(f"{where} step {i + 1}: 'commit' belongs on the Save click or key press, not on a {st.get('do')!r} step")
                if any(k in st for k in ("optional", "if", "if_empty", "if_visible", "if_hidden")):
                    out.append(f"{where} step {i + 1}: a Save click may not be optional or conditional (a step of the order would be skipped silently)")
                if staged and where.startswith("entry") and "/stage" not in where:
                    out.append(f"{where} step {i + 1}: in an ERP that saves in stages every Save click belongs inside a stage")
                found.append(1)
            if st.get("do") == "fill_grid" and ("verify" in where or where.startswith("readback")) and not st.get("check"):
                out.append(f'{where} step {i + 1}: this part only looks: this fill_grid needs "check": true')
            if st.get("do") == "stage":
                inside = list(_walk_steps(st.get("steps")))
                if not st.get("verify") and any(s.get("commit") for s in inside) and any(s.get("do") == "popup" for s in inside):
                    out.append(f"stage {st.get('name')!r} needs \"verify\" steps: the ERP may show no message after Save, so the program "
                               "must be able to look for what was saved")
                looked = []
                walk(st.get("verify"), f"{where}/verify", looked)
                walk(st.get("recheck"), f"{where}/verify", looked)
                if looked:
                    out.append(f"stage {st.get('name')!r}: the verify steps only look: none may be marked commit")
            if st.get("do") == "stage" and not st.get("name"):
                out.append(f"{where} step {i + 1}: a stage needs a name")
            if st.get("do") == "stage":
                stages.append(st.get("name"))
            walk(st.get("steps"), f"{where}/{st.get('do')}", found)

    found = []
    for sec in ("open_new", "entry"):
        walk(cfg.get(sec), sec, found)
    walk((cfg.get("login") or {}).get("steps"), "login", [])
    walk((cfg.get("readback") or {}).get("steps"), "readback", [])
    if not found:
        out.append('no step is marked "commit": true. Mark the Save click: without it practice mode would press the real Save '
                   "and save a real order.")
    if stages:
        for need in ("find_order", "open_existing"):
            if not cfg.get(need):
                out.append(f'the adapter saves in stages but has no "{need}" steps (needed to continue an order that already exists)')
        if "post" not in stages:
            out.append('a staged adapter needs a stage named "post" (the step that creates the order)')
    walk(cfg.get("open_existing"), "open_existing", [])
    fo = []
    walk(cfg.get("find_order"), "find_order", fo)
    if fo:
        out.append("find_order only looks: no step in it may be marked commit")
    looking = ((cfg.get("login") or {}).get("steps") or []) + ((cfg.get("readback") or {}).get("steps") or [])
    if any(st.get("commit") for st in _walk_steps(looking)):
        out.append("a login or read-back step is marked commit")
    return out


def load_env():
    f = paths.ROOT / ".env"
    if f.exists():
        for ln in f.read_text(encoding="utf-8").splitlines():
            ln = ln.strip()
            if ln and not ln.startswith("#") and "=" in ln:
                k, v = ln.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def render(s, ctx, allow_missing=False):
    if not isinstance(s, str):
        return s

    def sub(m):
        name, spec = m.group(1), m.group(2)
        if name.startswith("env."):
            v = os.environ.get(name[4:])
            if v is None:
                if allow_missing:
                    return ""
                raise StructuralError(f"environment variable {name[4:]} is not set (.env)")
            return v
        if name not in ctx:
            if allow_missing:
                return ""
            raise StructuralError(f"template uses {{{name}}} but no such value exists")
        v = ctx[name]
        if v is None:
            return ""
        if spec:
            if spec.startswith("%") and isinstance(v, str):
                try:
                    return dt.date.fromisoformat(v).strftime(spec)
                except ValueError:
                    raise StructuralError(f"{{{name}|{spec}}}: {v!r} is not an ISO date")
            try:
                return format(v, spec)
            except (ValueError, TypeError):
                raise StructuralError(f"{{{name}|{spec}}}: cannot format {v!r}")
        return str(v)

    return _TPL.sub(sub, s)


def _closed(e):
    t = f"{type(e).__name__} {e}".casefold()
    return "targetclosed" in t or "has been closed" in t or "browser closed" in t or "target closed" in t or "connection closed" in t


# What the ERP form shows right now, for the first-entry check. Password and hidden boxes are never read.
FORM_JS = r"""() => {
  const vis = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length), out = [];
  const cell = c => c ? c.innerText.trim().replace(/\s+/g, ' ').slice(0, 40) : '';
  document.querySelectorAll('input, select, textarea').forEach(e => {
    const t = (e.type || '').toLowerCase();
    if (['password', 'hidden', 'button', 'submit', 'file'].includes(t)) return;
    if (!vis(e) && !(e.tagName === 'SELECT' && e.id && document.getElementById('select2-' + e.id + '-container'))) return;
    const v = e.tagName === 'SELECT' ? [...e.selectedOptions].map(o => o.text.trim()).join(', ')
            : (t === 'checkbox' || t === 'radio') ? (e.checked ? 'ticked' : 'not ticked') : e.value;
    const label = (e.labels && e.labels[0] && e.labels[0].innerText.trim()) || e.id || e.name || e.placeholder || t;
    const td = e.closest('td'), table = e.closest('table');
    const grid = td && table ? ' [row ' + cell(td.parentElement.cells[0]) + ' ' + cell(td.parentElement.cells[1]) + ', column ' + cell(table.rows[0].cells[td.cellIndex]) + ']' : '';
    out.push(label.slice(0, 60) + grid + ' = ' + String(v).slice(0, 120));
  });
  return out.join('\n') + '\n--- text on the page ---\n' + document.body.innerText.replace(/\n\s*\n/g, '\n').slice(0, 2500);
}"""


class PlaywrightAdapter(Adapter):
    name = "playwright"
    supports_check = True          # the first order of a format can be checked before each Save
    before_save = None
    note = None                    # set by the engine: every ERP message is written to the Activity log
    last_said = None               # the last ERP message of the order being typed
    _saving = False                # True from a Save click until the next thing the program does
    _confirm = None                # (a stage without "verify") called when the ERP answers its last Save without an error
    _allow = ()                    # the "allow" words of the message step after the last Save
    on_stuck = None                # set by the engine for live entry: info about a stop -> Claude's answer, or None (a person decides)
    on_learn = None                # a message Claude called harmless, confirmed by the ERP check
    tell = None                    # one plain Activity line about what was done with Claude's answer
    on_healed = None               # a selector was corrected and written to the company's step file
    check_note = ""                # something a person should glance at in an order that was entered

    def __init__(self):
        cfg = settings.load()
        self.entry_cfg = cfg["entry"]
        self.port = cfg["port"]
        f = self.file = settings.resolve(self.entry_cfg["adapter_config"])
        if not f.exists():
            raise StructuralError(f"ERP adapter config {f} not found")
        self.cfg = json.loads(f.read_text(encoding="utf-8"))
        self.source = prepare(self.cfg)
        bad = adapter_problems(self.cfg)
        if bad:
            raise StructuralError(f"ERP adapter {f.name} is not safe to run: " + "; ".join(bad))
        self.stage_names = list(dict.fromkeys(s["name"] for s in _walk_steps(self.cfg.get("entry")) if s.get("do") == "stage"))
        self.staged = "post" in json.dumps(self.cfg.get("entry", [])) and any(
            st.get("do") == "stage" for st in _walk_steps(self.cfg.get("entry", [])))
        self.pw = self.ctx = self.page = None
        self.done_steps = set()       # the steps carried out for the order being typed (a repair is judged by them)
        self.timeout = self.entry_cfg["step_timeout_ms"]

    learning = None                   # pages seen while typing the current order; kept only if it goes in

    def reload(self):
        """The step settings changed (a repair): read them again, keeping the signed-in window."""
        cfg = json.loads(self.file.read_text(encoding="utf-8"))
        source = prepare(cfg)
        bad = adapter_problems(cfg)
        if bad:
            raise StructuralError(f"ERP adapter {self.file.name} is not safe to run: " + "; ".join(bad))
        self.cfg, self.source = cfg, source

    # ------------------------------------------------------------ pages learned from orders that went in (selffix.py replays them)
    def _target(self, step, ctx):
        """The element a step acts on."""
        sel = step.get("table") if step.get("do") == "fill_grid" else step.get("selector")
        if step.get("do") == "select2":
            sel = f"{render(sel, ctx)} + .select2-container"
        return self._loc(sel, ctx, step.get("in_row"), step.get("in_row_contains", False)).first

    def _learn(self, step, ctx, st):
        key = tuple(_step_key(st.get("stage"), step))
        name = hashlib.sha1(json.dumps(key).encode()).hexdigest()[:20] + ".json"
        kept = paths.DATA / "erp_pages" / name
        if name in self.learning or kept.exists() and time.time() - kept.stat().st_mtime < 86400:      # once a day is enough
            return
        try:
            target = self._target(step, ctx)
            target.wait_for(state="visible", timeout=800)
            target.evaluate("el => el.setAttribute('data-erp-target', '1')")
            try:
                html = self.page.evaluate(EVIDENCE_JS)
            finally:
                target.evaluate("el => el.removeAttribute('data-erp-target')")
            secret = autologin._value("ERP_PASSWORD")
            if secret:
                html = html.replace(secret, "***")
            values = {k: v for k, v in ctx.items() if isinstance(v, (str, int, float)) and k != "base_url" and "env" not in k}
            if len(html) <= 600000:
                self.learning[name] = {"key": list(key), "html": html, "values": values}
        except Exception as e:                                  # learning never gets in the way of an order
            log.debug("page not learned (%s): %s", key, type(e).__name__)

    def keep_learned(self):
        """Called when the order went in and read back right: what was seen on the way is now known to be good."""
        learned, self.learning = self.learning or {}, None
        folder = paths.DATA / "erp_pages"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            for name, page in learned.items():
                atomic.write_text(folder / name, json.dumps(page, ensure_ascii=False))
        except OSError as e:
            log.warning("the learned pages could not be kept: %s", e)

    # ------------------------------------------------------------ browser
    def start(self):
        load_env()
        from playwright.sync_api import sync_playwright
        self.pw = sync_playwright().start()
        paths.BROWSER_PROFILE.mkdir(parents=True, exist_ok=True)
        tried, last = [], None
        for channel in [self.entry_cfg["browser_channel"], "msedge", "chrome", ""]:
            if channel in tried:
                continue
            tried.append(channel)
            kw = {"channel": channel} if channel else {}
            opts = dict(headless=self.entry_cfg["headless"], viewport={"width": 1366, "height": 900}, **kw)
            try:                                              # with the browser's own sandbox (no "--no-sandbox" banner)
                self.ctx = self.pw.chromium.launch_persistent_context(str(paths.BROWSER_PROFILE), chromium_sandbox=True, **opts)
                break
            except Exception as e:
                last = e
                log.warning("browser %s did not start with its sandbox (%s): starting it once without the sandbox", channel or "built-in", e)
            try:                                              # the one fallback
                self.ctx = self.pw.chromium.launch_persistent_context(str(paths.BROWSER_PROFILE), **opts)
                break
            except Exception as e:      # this browser is not installed: try the next
                last = e
        if self.ctx is None:
            raise StructuralError(f"no browser could be started (tried {tried}): {last}")
        self.page = self.ctx.pages[0] if self.ctx.pages else self.ctx.new_page()
        self.page.set_default_timeout(self.timeout)
        self._login(fresh=True)

    def alive(self):
        try:
            if self.page is None:
                return False
            if self.ctx is not None:
                self.ctx.cookies()      # playwright learns that a person closed the window only while a call is made: make a harmless one
                return not self.page.is_closed() and bool(self.ctx.pages)
            return not self.page.is_closed()
        except Exception:
            return False

    def show(self):
        if self.page is None or not self.alive():
            self.close()
            self.start()
        try:
            self.page.bring_to_front()
        except Exception:
            pass

    def close(self):
        try:
            if self.ctx:
                self.ctx.close()
            if self.pw:
                self.pw.stop()
        except Exception:
            pass
        self.pw = self.ctx = self.page = None

    def _base(self):
        return {"port": self.port, "base_url": render(self.cfg.get("base_url", ""), {"port": self.port})}

    def _login(self, fresh=False):
        try:
            self._sign_in(fresh)
        except Exception as e:
            if _closed(e) or (self.page is not None and not self.alive()):    # a person closed the window: say exactly that
                raise BrowserClosed("the ERP window was closed")
            raise

    def _ensure_open(self):
        if self.page is None or not self.alive():
            self.close()
            self.start()
        else:
            self._login()                       # signed out after the ERP's idle time? sign in again first

    def _sign_in(self, fresh=False):
        lg = self.cfg.get("login")
        if not lg:
            return
        ctx = self._base()
        ok_sel = lg["logged_in"]
        # Opening the login page can sign the person out, so it is the LAST resort: first this page (it may still be loading, or keep the
        # marker in a closed menu), then the page seen after the last sign-in (the ERP itself shows the login page if the session ended).
        if self.page.url != "about:blank" and self._signed_in(ok_sel, 4000):
            return
        home = self._home_page(lg, ctx)
        if home:
            self.page.goto(home)
            if self._signed_in(ok_sel, 5000):
                return
        if not fresh:                           # an open window that is signed out: stop if that keeps happening
            autologin.count_loss()
        login_url = render(lg["url"], ctx)
        self.page.goto(login_url)
        why = None
        if lg.get("auto", True) and not lg.get("steps") and autologin.available():
            try:
                self.page.locator(ok_sel).first.wait_for(state="visible", timeout=2000)
                autologin.signed_in_now()
                return
            except Exception:
                pass
            self._watch_dialogs()
            self._login_dialogs = []
            try:
                ok, why = autologin.sign_in(self.page, lg, login_url, lambda ms: self._signed_in(ok_sel, ms), self._take_login_dialogs)
            finally:
                self._login_dialogs = None
            if ok:
                self._remember_home(lg, ctx)
                autologin.signed_in_now()
                return
            if not lg.get("manual"):
                raise StructuralError(why)
        if lg.get("manual"):
            # nobody's password is stored: a person signs in in the open browser window; the robot waits (up to wait_s) and carries on
            try:
                self.page.locator(ok_sel).first.wait_for(state="visible", timeout=3000)
                return
            except Exception:
                pass
            if getattr(self, "on_need_login", None):
                self.on_need_login(True, why)
            try:
                self.page.locator(ok_sel).first.wait_for(state="visible", timeout=int(lg.get("wait_s", 300)) * 1000)
            except Exception as e:
                if _closed(e):
                    raise BrowserClosed("the ERP window was closed")
                raise StructuralError((why + ". " if why else "") + "the ERP is not signed in: log in in the open browser window, then press Resume "
                                      f"({lg.get('wait_s', 300)} s passed)")
            finally:
                if getattr(self, "on_need_login", None):
                    self.on_need_login(False)
            self._remember_home(lg, ctx)
            autologin.signed_in_now()
            return
        try:
            self.page.locator(ok_sel).first.wait_for(state="visible", timeout=4000)
            return                                      # the saved browser profile is still signed in
        except Exception:
            pass
        self._steps(lg.get("steps", []), dict(ctx), {"rehearsal": True, "committed": False, "abort": None, "vars": {}}, check_commit=False)
        try:
            self.page.locator(ok_sel).first.wait_for(state="visible", timeout=self.timeout)
        except Exception:
            raise StructuralError(f"login did not succeed (could not see {ok_sel})") from None
        self._remember_home(lg, ctx)
        autologin.signed_in_now()

    def _form_text(self):
        try:
            return self.page.evaluate(FORM_JS)
        except Exception:
            return ""

    def _take_login_dialogs(self):
        """Browser pop-ups seen while signing in (collected instead of judged by the order rules)."""
        said, self._login_dialogs = list(self._login_dialogs or []), []
        return said

    def _signed_in(self, ok_sel, ms):
        try:
            self.page.locator(ok_sel).first.wait_for(state="attached", timeout=ms)
            return True
        except Exception as e:
            if _closed(e):
                raise
            return False

    def _home_page(self, lg, ctx):
        """A signed-in page of this ERP: "home_url" of the adapter file, else the one seen after the last sign-in."""
        if lg.get("home_url"):
            return render(lg["home_url"], ctx)
        try:
            url = (paths.DATA / "erp_home.txt").read_text(encoding="utf-8").strip()
        except OSError:
            return None
        base = render(self.cfg.get("base_url", ""), {"port": self.port}, allow_missing=True)
        return url if urlparse(url).netloc and urlparse(url).netloc == urlparse(base).netloc else None

    def _remember_home(self, lg, ctx):
        try:
            self.page.wait_for_load_state("load", timeout=5000)
        except Exception:
            pass
        url = self.page.url
        if url.startswith("http") and urlparse(url).path.rstrip("/") != urlparse(render(lg["url"], ctx)).path.rstrip("/"):
            paths.DATA.mkdir(parents=True, exist_ok=True)
            (paths.DATA / "erp_home.txt").write_text(url, encoding="utf-8")

    # ------------------------------------------------------------ steps
    def _shot(self, tag, label):
        try:
            paths.SHOTS.mkdir(parents=True, exist_ok=True)
            name = f"{tag}-{label}-{int(time.time())}.png"
            self.page.screenshot(path=str(paths.SHOTS / name), full_page=True)
            return name
        except Exception:
            return None

    def _rows(self, text, contains=False):
        """Table rows holding `text`: by default a CELL that equals it exactly (so order 313 never matches 00313); contains=True = substring."""
        if contains:
            return self.page.locator("tr", has_text=text)
        cell = self.page.locator("td,th").filter(has_text=re.compile(r"^\s*" + re.escape(text) + r"\s*$"))
        return self.page.locator("tr").filter(has=cell)

    def _loc(self, sel, ctx, row=None, contains=False):
        loc = self.page.locator(render(sel, ctx))
        if row:
            loc = self._rows(render(row, ctx), contains).locator(render(sel, ctx))
        return loc

    def _cond(self, step, ctx):
        """False when a page condition on the step says: skip it."""
        if "if_empty" in step:
            loc = self._loc(step["if_empty"], ctx).first
            try:
                v = loc.input_value(timeout=1500)
            except Exception:
                try:
                    v = loc.inner_text(timeout=1500)
                except Exception:
                    v = ""                                   # not found: run the step, which then says what it could not find
            if v.strip():
                return False
        if "if_hidden" in step:                                  # run the step only when this element is NOT on the page
            try:
                self._loc(step["if_hidden"], ctx).first.wait_for(state="visible", timeout=1200)
                return False
            except Exception:
                pass
        if "if_visible" in step:
            try:
                self._loc(step["if_visible"], ctx).first.wait_for(state="visible", timeout=1500)
            except Exception:
                return False
        return True

    @staticmethod
    def _unknown_message(text):
        e = StructuralError(f'the ERP showed a pop-up the program does not know: "{text[:200]}"')
        e.ask_person = True                              # never typed again by itself
        e.message_text = text
        return e

    def _watch_dialogs(self):
        """Browser pop-ups (alert / confirm / prompt) on this window and on every window the ERP opens. A text with a danger word stops
        the order and waits for a person; any other pop-up is answered OK and the order goes on. Without this watch they close unseen."""
        ctx = self.page.context
        if getattr(self, "_watched", None) is ctx:
            return
        self._watched, self._expect, self._dialog = ctx, None, None

        def seen(d):
            if d.type == "beforeunload":                 # "leave this page?" while a half-filled form is abandoned
                d.accept()
            elif getattr(self, "_login_dialogs", None) is not None:
                self._login_dialogs.append(d.message or "(empty)")
                d.accept()
            elif getattr(self, "_practice", False) and d.type != "alert" and re.search(r"save|submit|post|updat|confirm", d.message or "", re.I):
                d.dismiss()                              # practice mode never agrees to a question that could save
            elif self._stops(d.message or "", question=d.type != "alert"):   # a danger word wins, also over a "dialog" step: never OK
                self._heard(d.message or "(empty)")
                self._dialog, self._expect = d.message or "(empty)", None
                d.dismiss()                              # stop: nothing is answered, a person reads it
            elif self._expect:                           # a "dialog" step said what to answer
                self._heard(d.message or "(empty)")
                action, self._expect = self._expect, None
                d.accept() if action == "accept" else d.dismiss()
            else:
                self._heard(d.message or "(empty)")
                if d.type == "alert":                    # (a question comes BEFORE saving, so it proves nothing)
                    self._saved_confirmed()
                d.accept()                               # anything else: OK, the order goes on
        for pg in ctx.pages:
            pg.on("dialog", seen)
        ctx.on("page", lambda pg: pg.on("dialog", seen))

    def _check_dialog(self):
        text, self._dialog = getattr(self, "_dialog", None), None
        if text:
            raise self._unknown_message(text)

    def _message_box(self):
        """(text, OK-button selector) of an ERP message box that is on the screen right now, else None."""
        boxes = {(s.get("label_selector", "#AlertlabelFL"), s.get("ok_selector", "#btnOkR"))
                 for sec in ("open_new", "open_existing", "entry", "find_order") for s in _walk_steps(self.cfg.get(sec)) if s.get("do") == "popup"}
        for label, ok in boxes | {("#AlertlabelFL", "#btnOkR")}:
            try:
                if self._showing(label):
                    return " ".join(self.page.locator(label).first.inner_text(timeout=1000).split()), ok
            except Exception:
                continue
        return None

    def _stops(self, text, question=False):
        """The rule for every ERP message. Harmless phrases (Settings page) are always closed with OK. A danger word (DANGER_WORDS, or one
        added on the Settings page) always stops the order. Directly after a Save, a refusing word (SAVE_DENY) also stops, and so does an
        unknown message (not SAVE_DONE, not on the step's "allow" list). Elsewhere anything else, warnings included, is closed with OK."""
        said, known = self._without_harmless(text)
        if self._danger(said):
            return True
        if not self._saving:
            return False
        if SAVE_DENY.search(said):
            return True
        return not question and not known and not (SAVE_DONE.search(said) or any(a and a in said for a in self._allow))

    def _without_harmless(self, text):
        """(the message without the harmless phrases of the Settings page, was there one). A harmless phrase excuses only its own words:
        a danger word elsewhere in the same message still stops."""
        said, known = " ".join(text.split()).casefold().replace("’", "'"), False
        for h in self.cfg.get("harmless_popups", []) + settings.load().get("harmless_popups", []):
            h = " ".join(h.split()).casefold().replace("’", "'")
            if len(h) >= 5 and h in said:                  # shorter phrases would switch every stop off
                said, known = said.replace(h, " "), True
        return said, known

    def _danger(self, said):
        words = list(DANGER_WORDS) + [w for w in self.cfg.get("stop_popups", []) + settings.load().get("stop_popups", []) if w.strip()]
        return any(w.casefold() in said for w in words)

    def _denied(self, text):
        """A message that holds a danger or refusing word: nothing and nobody but a person goes past it."""
        said = self._without_harmless(text)[0]
        return self._danger(said) or bool(SAVE_DENY.search(said))

    def _heard(self, text):
        """An ERP message: its exact words go to the Activity log and, if the order stops, onto the Needs-you card."""
        self.last_said = text[:400]
        if self.note:
            self.note(self.last_said)

    def _saved_confirmed(self):
        """The ERP answered the Save without an error: that stage is saved, whatever happens afterwards."""
        mark, self._confirm = self._confirm, None
        if mark:
            mark()

    def _close_ok_boxes(self):
        """Before every ordinary step: a message box on the screen is closed with OK, or, when it has a danger word, stops the order at
        once (a box that appeared during a wait must never be typed under)."""
        box = self._message_box()
        if not box:
            return
        self._heard(box[0])
        if self._stops(box[0]):
            raise self._unknown_message(box[0])
        self._saved_confirmed()
        self._press_ok(box[1])
        self.page.wait_for_timeout(400)

    def _where(self, step, st):
        """'Shipment stage, pressing the Edit button'"""
        name = step.get("name") if step.get("do") == "stage" else st.get("stage")
        head = f"{STAGE_NAMES.get(name, str(name).capitalize())} stage" if name else st.get("part", "Opening the ERP page")
        return head if step.get("do") == "stage" else f"{head}, {_doing(step)}"

    def _steps(self, steps, ctx, st, check_commit=True):
        self._watch_dialogs()
        for i, step in enumerate(steps):
            try:
                self._step(i, step, ctx, st, check_commit)
            except ERPError as e:
                self._name_place(e, step, st)
                spare = step.get("rates_part") and check_commit and not st["rehearsal"] and not step.get("commit")                     and not getattr(e, "ask_person", False) and not isinstance(e, (Aborted, BrowserClosed, Stopped, ClaudeWait))
                try:
                    if self._can_ask(e, step, st, check_commit) or (spare and self.on_stuck and isinstance(e, OrderNotFound)):
                        e.asked = True                      # asked once, at the innermost step
                        if self._recover(e, i, step, ctx, st, check_commit):
                            continue
                except (BrowserClosed, ClaudeWait):
                    raise
                except ERPError as again:
                    if not spare or getattr(again, "ask_person", False):
                        raise
                    e = again
                if not spare:
                    raise e
                st["skip_rates"] = True                     # the ERP keeps the rates it filled in; the order goes on and is flagged
                said = f" Claude says: {e.claude}" if getattr(e, "claude", None) else ""
                self.check_note = f"the rates could not be set, the ERP kept its own ({e}).{said}"[:600]
                self._say("Rates: " + self.check_note)
        self._check_dialog()

    def _name_place(self, e, step, st):
        if not isinstance(e, (Aborted, BrowserClosed)) and not getattr(e, "where", None):       # the innermost step names the place
            e.where = self._where(step, st)
            e.sig = f"{e.where}|{step.get('selector') or step.get('table') or ''}"
            e.erp_said = self.last_said
            e.step = {k: step.get(k) for k in ("do", "selector", "table", "label")}
            e.step_key = _step_key(st.get("stage"), step)

    # ------------------------------------------------------------ stuck: Claude looks, the program acts
    def _can_ask(self, e, step, st, check_commit):
        """Only a stop during live entry. Not: the emergency stop, a closed window, sign-in, the first-order check, a value the ERP
        does not offer (that is the order's data), the look-ups and the read-back."""
        return bool(self.on_stuck and check_commit and not st["rehearsal"] and step.get("do") != "for_each"
                    and not getattr(e, "asked", False) and not getattr(e, "stop_batch", False)
                    and not isinstance(e, (Aborted, BrowserClosed, CheckStop, ClaudeWait, OrderNotFound, Stopped)))

    def _say(self, text):
        if self.tell:
            self.tell(text)

    def _snapshot(self, e, step, stage, message):
        """What Claude is shown. None = a sign-in page (never sent)."""
        passwords = self.page.locator("input[type=password]")
        for i in range(passwords.count()):
            if passwords.nth(i).is_visible():
                return None
        images = []
        try:
            tall = self.page.evaluate("document.documentElement.scrollHeight") > 4000      # a very long picture cannot be read
            images.append(("image/jpeg", self.page.screenshot(type="jpeg", quality=60, full_page=not tall, mask=[passwords], timeout=8000)))
            box = self._message_box()
            if box:
                label = next(sel for sel in (step.get("label_selector"), "#AlertlabelFL") if sel)
                images.append(("image/png", self.page.locator(label).first.locator("xpath=..").screenshot(timeout=3000)))
        except Exception as ex:
            log.warning("no picture of the ERP page for Claude: %s", type(ex).__name__)
        info = {"stage": STAGE_NAMES.get(stage, stage or "opening the order"), "step": _doing(step),
                "selector": str(step.get("selector") or step.get("table") or ""), "error": str(e)[:600], "message": message or "",
                "page_text": self.page.evaluate("document.body.innerText")[:7000], "elements": self.page.evaluate(OUTLINE_JS)}
        secret = autologin._value("ERP_PASSWORD")
        if secret:
            info = json.loads(json.dumps(info).replace(json.dumps(secret)[1:-1], "***"))
        info["images"] = images
        return info

    def _recover(self, e, i, step, ctx, st, check_commit):
        """Asks about this stop and carries out the answer, if it is one of the few allowed things. True = go on with the next step."""
        stage = step.get("name") if step.get("do") == "stage" else st.get("stage")
        key = (st.get("line_no") or 0, stage)
        pressed = key in st.get("pressed", ())
        try:
            box = self._message_box()
            message = getattr(e, "message_text", None) or (box[0] if box else "")
            if message and self._denied(message):               # a refusing message: only a person
                return False
            info = self._snapshot(e, step, stage, message)
        except Exception as ex:
            log.warning("the stop could not be looked at: %s", type(ex).__name__)
            return False
        if info is None:
            return False
        info["stage_key"] = f"{key[0]}:{stage or 'open'}"
        answer = self.on_stuck(info)                            # may raise ClaudeWait
        if not answer:
            return False
        e.claude = answer["reason"]
        if answer["saved"] == "unknown" or answer["action"] == "ask_person":
            return False
        action, harmless = answer["action"], bool(message) and answer["message_is_harmless"]
        leaf, commit = step.get("do") not in ("stage", "for_each"), bool(step.get("commit"))
        shown = STAGE_NAMES.get(stage, stage or "order").lower()
        try:
            if action == "retry_step" and answer.get("selector") and getattr(e, "nomatch", False):
                return self._heal(e, i, step, ctx, st, check_commit, answer["selector"], shown)
            box = self._message_box()
            if box and (not harmless or self._denied(box[0])):
                return False                                    # a message nobody vouches for stays on the screen
            if action == "retry_step":
                if not leaf or commit:                          # never anything that saves
                    return False
            elif action == "accept_message":
                if not harmless or (commit and not pressed):
                    return False
            elif not pressed:                                   # "check the list" makes sense only after a Save
                return False
            if box:
                self._heard(box[0])
                self._press_ok(box[1])
                self.page.wait_for_timeout(400)
            self._dialog = None
            if pressed and (action != "retry_step" or step.get("do") == "stage"):
                return self._carry_on_if_seen(e, step, ctx, st, key, message if harmless else "", shown)
            self._step(i, step, ctx, st, check_commit)          # once, and never a Save
            self._say(f"Claude: {'the message was harmless, ' if harmless else ''}tried the step again and it worked, carrying on")
            return True
        except (_StageSaved, BrowserClosed, ClaudeWait, _Rehearsal):
            raise
        except ERPError as again:                               # it stopped again: a person, with what Claude said
            self._name_place(again, step, st)
            again.asked, again.claude = True, e.claude
            raise
        except Exception as ex:
            if _closed(ex):
                raise BrowserClosed("the ERP window was closed")
            log.warning("Claude's suggestion could not be carried out: %s: %s", type(ex).__name__, ex)
            return False

    def _carry_on_if_seen(self, e, step, ctx, st, key, harmless_text, shown):
        """After a Save: only the ERP check decides. Seen there = saved, carry on. Not seen = a person; Save is never pressed again."""
        stage = st.get("stage_step") or {}
        if not stage.get("verify"):
            return False
        try:
            self._verify(stage, ctx, st)
        except BrowserClosed:
            raise
        except ERPError:
            self._say(f"Claude's answer was not enough: the program looked in the ERP and does not see the {shown}. A person decides")
            return False
        self._say(f"Claude: {'the message was harmless, ' if harmless_text else ''}the {shown} is in the ERP, carrying on")
        if harmless_text and self.on_learn:
            self.on_learn(harmless_text)
        self._keep_healed(st)
        if step.get("do") == "stage":
            if st.get("hook") and key in st.get("stage_intents", ()):
                st["hook"]("saved", key[0], key[1])
            return True
        raise _StageSaved()

    # ------------------------------------------------------------ self-healing selectors
    def _heal(self, e, i, step, ctx, st, check_commit, suggested, shown):
        """The step's selector found nothing and Claude points at an element. It is used only when it is exactly one visible element
        (inside the same order row, if the step was tied to one); a Save only when it is plainly the same button, and then it counts
        only once the ERP check sees the result."""
        selector = suggested if "visible=true" in suggested else f"{suggested} >> visible=true"
        usable = step.get("do") in HEALABLE and "{" not in suggested
        found = usable and self._loc(selector, ctx, step.get("in_row"), step.get("in_row_contains", False))
        if not usable or found.count() != 1:
            self._say(f"Claude pointed at {suggested!r}, which is not exactly one visible element: not used")
            return False
        element = found.first
        facts = element.evaluate(FACTS_JS)
        if step.get("commit"):
            if not (st.get("stage_step") or {}).get("verify") or not _same_button(step, facts):
                self._say(f"Claude pointed at {suggested!r} for Save, which is not plainly the same button: not used. A person decides")
                return False
        else:
            own = str(step.get("was") or step.get("selector"))
            names_a_save = (SAVING_WORDS.search(facts["text"] or facts["title"]) or SAVING_WORDS.search(f"{facts['text']} {facts['title']}")
                            or _words(facts["id"]) & {"save", "submit", "update", "delete", "remove", "confirm", "post", "approve", "add"})
            meant = SAVING_WORDS.search(f"{own} {step.get('label', '')}")
            if facts["type"] == "submit" or (names_a_save and not meant) or self._is_a_save_button(element, ctx):
                self._say(f"Claude pointed at {suggested!r}, which looks like a Save button: not used. A person decides")
                return False
        original = step.get("was") or step["selector"]
        healed = {**step, "selector": selector, "was": original, "try": None}      # exactly the element Claude pointed at
        change = (f"{(st.get('stage') or '') if step.get('commit') else ''}|{original}", selector)
        if step.get("commit"):
            st.setdefault("heal", []).append(change)             # kept only once the ERP check has seen what was saved
        self._say(f"Claude found the {shown} step's element again ({original} is now {suggested}): trying it")
        self._step(i, healed, ctx, st, check_commit)
        if not step.get("commit"):
            self._keep_selector(*change)
        return True

    def _is_a_save_button(self, element, ctx):
        handle = element.element_handle()
        for s in _walk_steps(self.cfg.get("entry")):
            if not s.get("commit") or not s.get("selector"):
                continue
            for other in self.page.locator(render(s["selector"], ctx, allow_missing=True)).element_handles():
                if handle.evaluate("(a, b) => a === b", other):
                    return True
        return False

    def _keep_healed(self, st):
        for change in st.pop("heal", []):
            self._keep_selector(*change)

    def _keep_selector(self, scoped, selector):
        """Written into this company's own step file (site/, never committed) and used from now on: the same problem is fixed once."""
        self.cfg.setdefault("selector_overrides", {})[scoped] = selector
        own = paths.SITE / Path(self.entry_cfg["adapter_config"]).name
        try:
            data = self.source
            data.setdefault("selector_overrides", {})[scoped] = selector
            paths.SITE.mkdir(parents=True, exist_ok=True)
            atomic.write_text(own, json.dumps(data, indent=1, ensure_ascii=False))
            stage, original = scoped.split("|", 1)
            what = f"the {STAGE_NAMES.get(stage, stage)} Save button" if stage else "the element"
            self._say(f"saved for the next orders: {what} {original} is now {selector.replace(' >> visible=true', '')} (in site/{own.name})")
            if self.on_healed:
                self.on_healed()
        except (OSError, ValueError) as e:
            log.warning("the new selector could not be written to %s: %s", own, e)

    def _can_press(self, step, ctx, st):
        """Before a Save is written down as pressed: can the button be pressed at all? A missing or covered button stops here, with
        nothing marked, so it is never mistaken for 'maybe saved'."""
        loc = self._loc(step["selector"], ctx, step.get("in_row"), step.get("in_row_contains", False)).first
        for again in (False, True):
            try:
                loc.click(trial=True)
                return
            except Exception as e:
                if _closed(e):
                    raise BrowserClosed("the ERP window was closed")
                self._check_dialog()
                if again or not self._message_box():
                    err = StructuralError(f"{self._where(step, st)}, did not find it ({step['selector']}). Save was NOT pressed.")
                    err.nomatch = self._matches(step, ctx) != 1        # none, or several: Claude may say which is meant
                    raise err from None
                self._close_ok_boxes()                       # a harmless message was in the way: OK, then look once more

    def _verify(self, stage, ctx, st):
        """After a Save the ERP may say nothing: look for what was saved. The look-up (it only reads) is repeated for verify_ms."""
        name = STAGE_NAMES.get(stage["name"], stage["name"].capitalize())
        looking = {**st, "stage": None, "verify": None, "abort": None, "part": f"{name} stage, looking for it in the ERP"}
        self._saving, self._confirm = False, None
        end = time.monotonic() + stage.get("verify_ms", 8000) / 1000      # pages load at their own pace (normal step timeout)
        while True:
            try:
                return self._steps(stage["verify"], ctx, looking, check_commit=False)
            except BrowserClosed:
                raise
            except ERPError as e:
                if getattr(e, "ask_person", False):          # the ERP said something that stops the order
                    raise
                if time.monotonic() < end:
                    self.page.wait_for_timeout(500)
                    continue
                missing = stage.get("missing") or f"The {name.lower()} was not found in the ERP after pressing Save"
                err = StructuralError(f"{name} stage: {missing} ({e})")
                err.where, err.sig, err.erp_said = f"{name} stage", f"{name}|verify", self.last_said
                raise err from None

    def _step(self, i, step, ctx, st, check_commit):
            swap = "selector" in step and "was" not in step and self.cfg.get("selector_overrides", {}).get(
                f"{(st.get('stage') or '') if step.get('commit') else ''}|{step['selector']}")      # a Save button: per stage only
            if swap:                                         # an element found again earlier (see _keep_selector)
                step = {**step, "selector": swap, "was": step["selector"]}
            self._check_dialog()
            if step.get("do") != "popup":                    # a "popup" step reads its own expected message
                self._close_ok_boxes()
            if "if" in step and not render(step["if"], ctx).strip():     # a mistyped field name is an error, never a silent skip
                return
            if step.get("rates_part") and st.get("skip_rates"):
                return
            if st["abort"] is not None and st["abort"].is_set() and not st["committed"]:
                raise Aborted()
            if not self._cond(step, ctx):
                return
            do = step["do"]
            if step.get("try"):
                step = self._first_present(step, ctx)
            if self.learning is not None and do in LEARNED_STEPS and not step.get("optional") and step.get("state") != "hidden":
                self._learn(step, ctx, st)
            if do in ACTIONS:                                # the program moves on: the answer to the last Save has been dealt with
                self._saving, self._confirm, self._allow = False, None, ()
            if step.get("commit") and check_commit:
                if st["rehearsal"]:
                    raise _Rehearsal()
                if do == "click":
                    self._can_press(step, ctx, st)
                if self.before_save:                             # first order of a format: it must be approved before this click
                    self.before_save({"stage": st.get("stage"), "line": st.get("line_no"), "form": self._form_text(),
                                      "filled": list(st.get("filled", []))})
                n0, stage = st.get("line_no") or 0, st.get("stage")
                if stage:
                    st.setdefault("pressed", set()).add((n0, stage))
                    st["left"] = st.get("left", 1) - 1
                if st.get("hook"):
                    st["hook"]("intent", n0, stage)           # written to the database BEFORE the Save click: a power cut right now is detectable
                    if stage:
                        st.setdefault("stage_intents", set()).add((n0, stage))
                        if st["left"] <= 0 and not st.get("verify"):       # no way to look: the ERP's "done" settles it
                            hook = st["hook"]
                            self._confirm = lambda: hook("saved", n0, stage)
                    else:
                        st.setdefault("intents", set()).add(n0)
                st["committed"] = True
                self._saving = True
            if check_commit and do in ("fill", "type", "select", "select2", "check", "fill_grid"):     # what the program itself enters
                what = step.get("label") or step.get("selector") or step.get("table")
                value = render(step.get("value", ""), ctx, allow_missing=True)
                if do == "fill_grid":
                    key = "rates" if step.get("values") == "rates" else "sizes"
                    value = {c.get("name"): c.get(key) for c in ctx.get("colours") or []} or ctx.get(key) or ctx.get("rate")
                    what = f"{key} grid"
                st.setdefault("filled", []).append(f"{what} = {value}")
            try:
                if do == "for_each":
                    over = step["over"]
                    src = ctx["lines"] if over == "lines" else ctx.get("sizes")
                    items = list(src.items()) if isinstance(src, dict) else list(src or [])
                    for n, item in enumerate(items, 1):
                        sub = dict(ctx)
                        if over == "lines":
                            if n in st.get("skip", ()):
                                if st.get("hook"):
                                    st["hook"]("skipped", n)              # said out loud: nothing is skipped silently
                                continue                                  # this line is already saved in the ERP
                            if st["abort"] is not None and st["abort"].is_set() and st["committed"]:
                                raise Stopped(f"emergency stop: lines before line {n} are already saved in the ERP, the order is only partly entered")
                            sub.update({k: v for k, v in item.items() if not k.startswith("_")})
                            sub["line_no"] = n
                            st["line_no"] = n
                        else:
                            sub.update({"size_name": item[0], "size_qty": item[1], "size_no": n})
                        self._steps(step["steps"], sub, st, check_commit)
                        if over == "lines":
                            if st.get("hook") and n in st.get("intents", ()):
                                st["hook"]("saved", n)                    # the whole line (Save, popup OK) went through
                            st["line_no"] = None
                elif do == "stage":
                    key = (st.get("line_no") or 0, step["name"])
                    if key in st.get("skip_stages", ()):
                        if st.get("hook"):
                            st["hook"]("skipped", key[0], step["name"])
                        return                                            # this stage is already saved in the ERP
                    if st["abort"] is not None and st["abort"].is_set() and st["committed"]:
                        raise Stopped(f"emergency stop: stage {step['name']!r} of line {key[0]} was not started; what is saved so far stays in the ERP")
                    saves = sum(1 for s in _walk_steps(step["steps"]) if s.get("commit"))
                    st["stage"], st["left"], st["verify"], st["stage_step"] = step["name"], saves, step.get("verify"), step
                    st["filled"] = []
                    seen = False
                    try:
                        self._steps(step["steps"], ctx, st, check_commit)
                    except _StageSaved:
                        seen = True                                       # a stop, then the ERP check saw it: nothing left to do
                    finally:
                        st["stage"] = None
                    if saves and check_commit and not st["rehearsal"] and key not in st.get("pressed", ()):
                        raise StructuralError(f"the {STAGE_NAMES.get(step['name'], step['name'])} stage ended without pressing its Save button")
                    if step.get("verify") and key in st.get("pressed", ()) and not seen:
                        self._verify(step, ctx, st)                       # saved only once it can be SEEN in the ERP
                        self._keep_healed(st)
                    if st.get("hook") and key in st.get("stage_intents", ()):
                        st["hook"]("saved", key[0], step["name"])
                elif do == "goto":
                    self.page.goto(render(step["url"], {**self._base(), **ctx}))
                elif do == "click":
                    loc = self._loc(step["selector"], ctx, step.get("in_row"), step.get("in_row_contains", False)).first
                    if step.get("optional"):
                        try:
                            loc.wait_for(state="visible", timeout=step.get("timeout_ms", 1500))
                        except Exception:
                            return
                    loc.click()
                elif do == "fill":
                    loc = self._loc(step["selector"], ctx, step.get("in_row"), step.get("in_row_contains", False))
                    loc.fill(render(step["value"], ctx))
                    if step.get("then_press"):
                        loc.press(step["then_press"])
                elif do == "expect_row":
                    txt = render(step["text"], ctx)
                    try:
                        self._rows(txt, step.get("contains", False)).first.wait_for(state="visible", timeout=step.get("timeout_ms", 4000))
                    except Exception:
                        raise OrderNotFound(f"the ERP list has no row for {txt!r}")
                elif do == "dialog":
                    self._expect = step.get("action", "accept")
                elif do == "type":
                    loc = self._loc(step["selector"], ctx)
                    loc.fill("")
                    loc.press_sequentially(render(step["value"], ctx), delay=step.get("delay_ms", 40))
                elif do == "select":
                    v = render(step["value"], ctx)
                    loc = self._loc(step["selector"], ctx)
                    loc.select_option(**({"value": v} if step.get("by") == "value" else {"label": v}))
                elif do == "check":
                    self._loc(step["selector"], ctx).check()
                elif do == "press":
                    self.page.keyboard.press(step["key"])
                elif do == "wait":
                    try:
                        self._loc(step["selector"], ctx).first.wait_for(state=step.get("state", "visible"), **({"timeout": 1500} if step.get("optional") else {}))
                    except Exception:
                        if not step.get("optional"):
                            raise
                elif do == "sleep":
                    self.page.wait_for_timeout(int(step["ms"]))
                elif do == "expect_text":
                    txt = self._loc(step["selector"], ctx).inner_text()
                    want = render(step["contains"], ctx)
                    if want.casefold() not in txt.casefold():
                        raise StructuralError(f"expected {want!r} in {step['selector']}, found {txt[:80]!r}")
                elif do == "expect_not_text":                            # also waits: the ERP fills these boxes a moment later
                    bad = render(step["contains"], ctx)

                    def filled():
                        txt = " ".join(self._loc(step["selector"], ctx).first.inner_text().split())
                        if not txt or bad.casefold() in txt.casefold():
                            raise StructuralError(step.get("message") or
                                                  f"{step['selector']} still shows {txt[:80]!r}: the ERP did not fill it, a person must")
                    self._until(filled, step)
                elif do == "capture":
                    cap = self._loc(step["selector"], ctx)
                    if step.get("optional"):                              # absent = "not there", e.g. a search that finds no order
                        try:
                            cap.first.wait_for(state="visible", timeout=step.get("timeout_ms", 2500))
                        except Exception:
                            return
                    if step.get("unique") and cap.count() > 1:
                        raise StructuralError(f"capture {step['as']}: {cap.count()} rows match, expected exactly one")
                    v = self._read(cap.first if step.get("optional") else cap, step.get("attr", "text"))
                    if step.get("regex"):
                        m = re.search(step["regex"], v)
                        if not m:
                            raise StructuralError(f"capture {step['as']}: {v!r} does not match {step['regex']!r}")
                        v = m.group(1) if m.re.groups else m.group(0)
                    ctx[step["as"]] = v.strip()
                    st["vars"][step["as"]] = v.strip()
                    if step["as"] == "order_ref" and st.get("hook") and v.strip():
                        st["hook"]("ref", 0, None, v.strip())            # the ERP's own order number is written down at once
                elif do == "select2":
                    self._select2(step, ctx)
                elif do == "popup":
                    self._popup(step, ctx)
                elif do == "fill_grid":
                    self._fill_grid(step, ctx)
                elif do == "expect_colours":
                    if step.get("remove"):
                        self._remove_extra_colours(step, ctx)
                    self._until(lambda: self._expect_colours(step, ctx), step)
                elif do == "expect_shown":
                    want = render(step["value"], ctx).strip()

                    def shown():
                        if not want or not self.page.evaluate(SHOWN_JS, [want, step.get("not_in"), step.get("in") == "boxes"]):
                            raise StructuralError(f"{want!r} is not shown on the page")
                    self._until(shown, step)
                elif do == "expect_value":
                    want = render(step["equals"], ctx).strip()

                    def same():
                        got = self._loc(step["selector"], ctx).first.input_value().strip()
                        if not self._same_text(got, want, step.get("numeric", False)):
                            raise StructuralError(f"{step['selector']}: the ERP shows {got!r}, the order says {want!r}")
                    self._until(same, step)
                else:
                    raise StructuralError(f"unknown step type {do!r}")
                self.done_steps.add(tuple(_step_key(st.get("stage"), step)))        # really carried out (a skipped step is not here)
            except (Aborted, _Rehearsal, _StageSaved, ERPError):
                raise
            except Exception as e:
                if _closed(e):
                    raise BrowserClosed("the ERP window was closed")
                self._check_dialog()
                box = self._message_box()                    # a message box nobody expected blocks the step: say so, never retry into it
                if box:
                    self._heard(box[0])
                if (box and not self._stops(box[0]) and not step.get("commit") and step.get("_again", 0) < 3
                        and do in ("click", "fill", "type", "select", "check", "wait", "select2")):    # it popped up DURING the step: a click that timed out never reached the page
                    self._press_ok(box[1])
                    self._steps([{**step, "_again": step.get("_again", 0) + 1}], ctx, st, check_commit)     # never a Save
                    return
                if box:
                    raise self._unknown_message(box[0])
                err = StructuralError(self._failure(step, ctx, st, e))
                # the element was not there, there were several, or the one found would not take it: Claude may point at the right one
                err.nomatch = self._matches(step, ctx) != 1 or "Timeout" in type(e).__name__
                raise err from None

    def _failure(self, step, ctx, st, e):
        """'Shipment stage, pressing the Edit button, did not find it (button[title=Edit])'"""
        sel = step.get("selector") or (f"{step['table']} {step.get('input', 'input')}" if step.get("table") else "")
        if "Timeout" in type(e).__name__ and sel:
            there = self._matches(step, ctx)
            what = "it is on the page but could not be used (hidden, covered or switched off)" if there else "did not find it"
        else:
            secret = autologin._value("ERP_PASSWORD")
            said = str(e).replace(secret, "***") if secret else str(e)
            what = f"it did not work ({type(e).__name__}: {said[:200]})"
        shown = render(sel or step.get("url") or "", {**self._base(), **ctx}, allow_missing=True)
        return f"{self._where(step, st)}, {what}" + (f" ({shown})" if shown else "")

    def _first_present(self, step, ctx):
        """"try": other ways to find the same thing. For a box or a button the surveyed name comes first and what the screen shows is the
        fallback; for a Save the words on the button come first. Only elements that are visible count (a box must also accept typing: the
        real shipment screen has a switched-off "Quantity" box beside the one to fill). Typing and Save need exactly ONE; if no way gives
        that, the step's own selector stays, fails with its name, and Claude is asked."""
        key = "table" if step["do"] == "fill_grid" else "selector"
        own, hints = [step[key]] if step.get(key) else [], list(step["try"])
        ways = hints + own if step.get("commit") else own + hints
        typing = step["do"] in ("fill", "type", "select", "check")

        def usable(el):
            try:
                return el.is_visible() and (not typing or el.is_editable())
            except Exception as e:
                if _closed(e):
                    raise
                return False
        end = time.monotonic() + (step.get("timeout_ms", 1500) if step.get("optional") else self.timeout) / 1000
        while True:
            for sel in ways:
                try:
                    found = self._loc(sel, ctx, step.get("in_row"), step.get("in_row_contains", False))
                    n = found.count()
                    good = [k for k in range(min(n, 12)) if usable(found.nth(k))]
                    if good and (len(good) == 1 or not (typing or step.get("commit"))):
                        pick = sel if n == 1 or key == "table" else f"{sel} >> nth={good[0]}"
                        return {**step, key: pick, "was": step.get("was") or step.get(key), "try": None}
                except Exception as e:
                    if _closed(e):
                        raise BrowserClosed("the ERP window was closed")
            if time.monotonic() > end:
                return {**step, "try": None}
            self._check_dialog()
            self._close_ok_boxes()
            self.page.wait_for_timeout(250)

    def _matches(self, step, ctx):
        """How many elements the step's selector finds (None = the step has none, or it cannot be asked)."""
        sel = step.get("selector") or (f"{step['table']} {step.get('input', 'input')}" if step.get("table") else "")
        if not sel:
            return None
        try:
            return self._loc(sel, ctx, step.get("in_row"), step.get("in_row_contains", False)).count()
        except Exception:
            return None

    def _until(self, check, step):
        """Try a check again for a few seconds (the page is still filling itself in); the last failure is the answer."""
        end = time.monotonic() + step.get("timeout_ms", 5000) / 1000
        while True:
            try:
                return check()
            except Exception:
                if time.monotonic() > end:
                    raise
                self.page.wait_for_timeout(250)

    @staticmethod
    def _same_text(a, b, numeric=False):
        if numeric:
            try:
                from decimal import Decimal
                return Decimal(a.replace(",", "")) == Decimal(b.replace(",", ""))
            except Exception:
                return False
        return " ".join(a.split()).casefold() == " ".join(b.split()).casefold()

    def _select2(self, step, ctx):
        """A searchable (select2) dropdown. Picks the option whose text is exactly the wanted one; zero or several matches = a person decides."""
        sel = render(step["selector"], ctx)
        want = render(step["value"], ctx).strip()
        if not want:
            raise StructuralError(f"dropdown {sel}: nothing to choose (the value is empty)")
        pg = self.page
        if step.get("shown_ok"):          # the ERP fills this box in itself (Destination, Port): already right = nothing to do
            exact = re.compile(r"^\W*" + re.escape(want) + r"\s*$", re.I)
            if pg.locator(".select2-selection:visible").filter(has_text=exact).count():
                return
        alts = [render(a, ctx, allow_missing=True).strip() for a in step.get("alt", [])]
        tries = [want] + [a for a in alts if a and a != want]
        for n, w in enumerate(tries):
            pg.locator(f"{sel} + .select2-container .select2-selection").first.click()
            box = pg.locator("input.select2-search__field:visible").first
            box.fill(w)
            pg.wait_for_timeout(step.get("settle_ms", 900))
            opts = pg.locator("li.select2-results__option[role=treeitem]:visible")
            texts = [" ".join(t.split()) for t in opts.all_inner_texts()]
            hits = [i for i, t in enumerate(texts) if t.casefold() == " ".join(w.split()).casefold()]
            if not hits and step.get("contains") and len(texts) == 1:
                hits = [0]
            if len(hits) == 1:
                break
            pg.keyboard.press("Escape")
            if hits or n == len(tries) - 1:                      # several matches, or nothing left to try: a person decides
                msg = f"dropdown {sel}: {len(hits) or 'no'} option matches {' or '.join(map(repr, tries))} ({len(texts)} shown)"
                raise OrderNotFound(msg) if step.get("needs_person", True) else StructuralError(msg)
            pg.wait_for_timeout(300)
        want = w
        opts.nth(hits[0]).click()
        shown = " ".join(pg.locator(f"#select2-{sel.lstrip('#')}-container").first.inner_text().split())
        if not shown or (want.casefold() not in shown.casefold() and shown.casefold() not in want.casefold()):
            raise StructuralError(f"dropdown {sel}: shows {shown!r} after choosing {want!r}")

    def _popup(self, step, ctx):
        """The ERP's message box, judged by _stops(). After a Save there may be none at all (the stage's "verify" steps then look).
        Away from a Save "allow" only documents what the step expects; after a Save it also says which messages mean "done"."""
        label = step.get("label_selector", "#AlertlabelFL")
        ok = step.get("ok_selector", "#btnOkR")
        saving = self._saving
        end = time.monotonic() + step.get("timeout_ms", 4000 if saving else 6000 if not step.get("optional") else 1500) / 1000
        while not self._showing(label) and time.monotonic() < end:
            self.page.wait_for_timeout(200)
        if not self._showing(label):
            if step.get("optional") or saving:               # no message after a Save is never an error: some Saves just close the form
                return
            raise StructuralError("the ERP showed no message after the step, but one was expected")
        text = " ".join(self.page.locator(label).first.inner_text().split())
        self._heard(text)
        expected = [render(a, ctx).casefold() for a in step.get("allow", [])]
        self._allow = expected
        if self._stops(text):                             # a danger word (after Save also a refusing or unknown message): a person decides
            raise self._unknown_message(text)
        if expected and not saving and not any(a in text.casefold() for a in expected):
            self.odd_answers = getattr(self, "odd_answers", []) + [text[:200]]      # kept in the result, so a person can see it
        self._saved_confirmed()                           # right after a Save this is the ERP saying "done"
        self._press_ok(ok)                                # anything else: OK, and the order goes on

    def _showing(self, selector):
        """Really on the screen. This ERP keeps its message box in the page after closing it (slid off the top or faded out)."""
        try:
            loc = self.page.locator(selector).first
            return loc.is_visible() and loc.evaluate(ON_SCREEN_JS, timeout=1000)
        except Exception as e:
            if _closed(e):
                raise BrowserClosed("the ERP window was closed")
            return False

    def _press_ok(self, ok):
        """OK on a message box that was already judged harmless. This must never stop an order: when an ordinary click cannot be made
        (sliding, fading or covered box) the button is pressed from inside the page; a box that stays is met again by the next step."""
        button = self.page.locator(ok).first
        for attempt in (lambda: button.click(timeout=3000), lambda: button.evaluate("e => e.click()", timeout=1000)):
            try:
                attempt()
                break
            except Exception as e:
                if _closed(e):
                    raise BrowserClosed("the ERP window was closed")
                log.warning("the OK button of an ERP message could not be clicked normally: %s", type(e).__name__)
        end = time.monotonic() + 3
        while self._showing(ok) and time.monotonic() < end:
            self.page.wait_for_timeout(200)

    @staticmethod
    def _squeeze(t):
        return re.sub(r"[^a-z0-9]", "", str(t).casefold())

    def _grid_row_labels(self, rows, first_row):
        """[(row index, squeezed text of its first two cells)] for the data rows of a grid."""
        out = []
        for i in range(first_row, rows.count()):
            cells = rows.nth(i).locator("td,th").all_inner_texts()
            out.append((i, [self._squeeze(t) for t in cells[:2] if t.strip()]))
        return out

    def _fill_grid(self, step, ctx):
        """Fills size grid rows, matching each size to its column by the HEADER TEXT, never by position. One row ("row"), or with by=colours the
        row of every colour of the order (found by the colour text; never by position when there are several colours)."""
        pg = self.page
        tbl = pg.locator(render(step["table"], ctx)).first
        inp = step.get("input", "input")
        tbl.locator(inp).first.wait_for(state="visible")          # the grid is drawn a moment after the button that opens it
        rows = tbl.locator("tr")
        heads = [" ".join(t.split()) for t in rows.nth(step.get("header_row", 0)).locator("th,td").all_inner_texts()]
        if step.get("by") != "colours":
            if "value" in step:
                v = render(step["value"], ctx)
                want = {n: v for n in (ctx.get("sizes") or {})}
            else:
                want = {n: (str(int(q)) if float(q) == int(q) else str(q)) for n, q in (ctx.get("sizes") or {}).items()}
            self._fill_row(rows.nth(step["row"]).locator("td"), heads, want, inp, step)
            return
        colours = ctx.get("colours") or [{"name": ctx.get("colour") or "", "sizes": ctx.get("sizes") or {}, "rates": {n: ctx.get("rate") for n in (ctx.get("sizes") or {})}}]
        labels = self._grid_row_labels(rows, step.get("first_row", step.get("row", 1)))
        used = set()
        plan = []
        for c in colours:
            key = self._squeeze(c.get("name"))
            hit = [i for i, lab in labels if key and key in lab]
            if len(hit) == 1:
                idx = hit[0]
            elif not hit and len(colours) == 1 and "row" in step and not any(lab for _, lab in labels):
                idx = step["row"]                                            # a one-colour grid that shows no colour text
            else:
                shown = [lab[0] for _, lab in labels if lab]
                raise OrderNotFound(f"colour {c.get('name')!r} is not (exactly once) a row of the ERP grid (rows: {shown})")
            if idx in used:
                raise OrderNotFound(f"two colours of the order found the same grid row ({c.get('name')!r})")
            used.add(idx)
            src = c["rates"] if step.get("values") == "rates" else c["sizes"]
            want = {n: (str(int(q)) if not isinstance(q, str) and float(q) == int(q) else str(q)) for n, q in src.items()}
            plan.append((idx, want))
        for i, lab in labels:
            if lab and i not in used:
                raise OrderNotFound(f"the ERP grid has a colour row ({lab[0]!r}) that the order does not have")
        if step.get("values") == "rates" and not step.get("check"):       # never type rates into the quantity boxes
            for (idx, _), c in zip(plan, colours):
                cells, same = rows.nth(idx).locator("td"), []
                for n, q in c["sizes"].items():
                    col = [i for i, h in enumerate(heads) if h.casefold() == " ".join(str(n).split()).casefold()]
                    if q and len(col) == 1:
                        same.append(self._same_text(cells.nth(col[0]).locator(inp).first.input_value().strip(), str(int(q)), True))
                if same and all(same):
                    raise StructuralError("the grid still shows the quantities: the RATE view did not open")
        for idx, want in plan:
            self._fill_row(rows.nth(idx).locator("td"), heads, want, inp, step)

    def _fill_row(self, cells, heads, want, inp, step):
        if not want:
            raise StructuralError("the order has no sizes to enter")
        pos = {}
        for n in want:
            idx = [i for i, h in enumerate(heads) if h.casefold() == " ".join(str(n).split()).casefold()]
            if len(idx) != 1:
                raise OrderNotFound(f"size {n!r} is not a column of the ERP grid (columns: {[h for h in heads if h]})")
            pos[n] = idx[0]
        for n, i in pos.items() if not step.get("check") else ():        # "check": true only compares what the ERP shows
            box = cells.nth(i).locator(inp).first
            box.fill(want[n])
            if step.get("then_press"):
                box.press(step["then_press"])
        for i, h in enumerate(heads):                                  # a size column the order does not have must stay empty
            if h and i not in pos.values():
                try:
                    val = cells.nth(i).locator(inp).first.input_value(timeout=800).strip()
                except Exception:
                    continue
                if val not in ("", "0", "0.00"):
                    raise OrderNotFound(f"the ERP grid already shows {val} under size {h!r}, which is not on the order")
        for n, i in pos.items():
            got = cells.nth(i).locator(inp).first.input_value().strip()
            if not self._same_text(got, want[n], True):
                raise StructuralError(f"size {n}: typed {want[n]} but the grid shows {got!r}")

    def _colour_rows(self, step, ctx):
        """([(row index, colour shown)], the rows, the order's colours) of the style's colour table."""
        pg = self.page
        rows = pg.locator(render(step["table"], ctx) + " tr")
        heads = [" ".join(t.split()) for t in rows.first.locator("th,td").all_inner_texts()]
        col = [i for i, h in enumerate(heads) if h.casefold() == step.get("column", "Color").casefold()]
        if len(col) != 1:
            raise StructuralError(f"colour table: no single column named {step.get('column', 'Color')!r} (columns: {heads})")
        have = []
        for i in range(1, rows.count()):
            cell = rows.nth(i).locator("td").nth(col[0])
            t = cell.inner_text().strip()
            if not t:
                try:
                    t = cell.locator("input").first.input_value(timeout=500).strip()
                except Exception:
                    t = ""
            if t:
                have.append((i, t))
        want = [c["name"] for c in (ctx.get("colours") or [{"name": ctx.get("colour") or ""}]) if c.get("name")]
        return have, rows, want

    def _expect_colours(self, step, ctx):
        """The colours the ERP shows for the chosen style must be exactly the order's colours (the style master decides them)."""
        have, _, want = self._colour_rows(step, ctx)
        have = [t for _, t in have]
        if sorted(map(self._squeeze, have)) != sorted(map(self._squeeze, want)):
            raise OrderNotFound(f"the colours of this style in the ERP {have} are not the colours of the order {want}: a person decides")

    def _remove_extra_colours(self, step, ctx):
        """The style master lists colours this order does not have: their rows are taken out of the form (nothing is saved yet), as a
        person does. Only when every colour of the order is there; otherwise nothing is touched and the check below stops the order."""
        def all_there():
            have, rows, want = self._colour_rows(step, ctx)
            shown = {self._squeeze(t) for _, t in have}
            if not want or not {self._squeeze(w) for w in want} <= shown:
                raise OrderNotFound(f"the colours of the order {want} are not all in the ERP's list {[t for _, t in have]}: a person decides")
            wanted = {self._squeeze(w) for w in want}
            extra = [(i, t) for i, t in have if self._squeeze(t) not in wanted]
            return sorted(extra + self._other_articles(ctx, have, rows)), rows
        extra, rows = self._until(all_there, step)
        for i, name in reversed(extra):                    # from the bottom, so the row numbers above stay right
            rows.nth(i).locator(step["remove"]).last.click()
            self.page.wait_for_timeout(500)
            self._check_dialog()
            self._close_ok_boxes()
        if extra:
            self._say("Colours this order does not have were taken off the style form: " + ", ".join(t for _, t in extra))

    def _other_articles(self, ctx, have, rows):
        """The ERP lists several articles of one of the order's colours: the one with the order sheet's article number stays, the others
        go. Unless exactly one row has that number, nothing is removed here and the colour check stops the order."""
        numbers = {self._squeeze(c.get("name")): self._squeeze(c.get("article_no") or "") for c in ctx.get("colours") or []}
        heads = [self._squeeze(t) for t in rows.first.locator("th,td").all_inner_texts()]
        col = [i for i, h in enumerate(heads) if h in ("articalno", "articleno")]            # the ERP spells it "ArticalNo"
        extra = []
        for colour, number in numbers.items():
            same = [(i, t) for i, t in have if self._squeeze(t) == colour]
            if len(same) < 2 or not number or len(col) != 1:
                continue
            mine = [i for i, _ in same if self._squeeze(rows.nth(i).locator("td").nth(col[0]).inner_text()) == number]
            if len(mine) == 1:
                extra += [(i, t) for i, t in same if i != mine[0]]
        return extra

    @staticmethod
    def _read(loc, attr):
        if attr == "text":
            return loc.inner_text()
        if attr == "value":
            return loc.input_value()
        return loc.get_attribute(attr) or ""

    # ------------------------------------------------------------ one record
    def _readback(self, ctx, final=False):
        rb = self.cfg.get("readback")
        if not rb:
            return {}
        self._steps(rb.get("steps", []), ctx, {"rehearsal": False, "committed": True, "abort": None, "vars": {}, "part": "Check after saving"},
                    check_commit=False)
        try:
            out = self._read_values(rb, ctx)
            sizes = (rb.get("lines") or {}).get("sizes")
            if final and sizes and not any(r.get("sizes") for r in out.get("lines", [])):      # nothing to compare is not "different"
                e = StructuralError("Check after saving, the ERP's size list could not be read")
                e.where = e.sig = "Check after saving, reading what the ERP shows"
                raise e
            return out
        except ERPError:
            raise
        except Exception as e:
            if _closed(e):
                raise BrowserClosed("the ERP window was closed")
            err = StructuralError(f"Check after saving, reading what the ERP shows did not work ({type(e).__name__}: {str(e)[:200]})")
            err.where = err.sig = "Check after saving, reading what the ERP shows"
            raise err from None

    def _read_values(self, rb, ctx):
        out = {"header": {}}
        for name, spec in rb.get("header", {}).items():
            out["header"][name] = self._read(self._loc(spec["selector"], ctx), spec.get("attr", "text")).strip()
        ls = rb.get("lines")
        if ls:
            ways = ls["row_selector"] if isinstance(ls["row_selector"], list) else [ls["row_selector"]]
            rows = next((r for r in (self.page.locator(w) for w in ways) if r.count()), self.page.locator(ways[0]))
            out["lines"] = []
            for i in range(rows.count()):
                row, rec = rows.nth(i), {}
                for col, sel in ls.get("cells", {}).items():
                    rec[col] = row.locator(sel).first.inner_text().strip()
                sz = ls.get("sizes")
                if sz:
                    rec["sizes"] = {}
                    els = row.locator(sz["selector"])
                    # shortcut: an order with several colours lists a size once per colour; the rows are added up and the TOTAL per size is
                    # compared (each colour's boxes were checked while typing). Compare per colour once that page of the real ERP is recorded.
                    several = any(len(L.get("colours") or []) > 1 for L in ctx.get("lines", []))
                    for j in range(els.count()):
                        size = els.nth(j).locator(sz["name"]).first.inner_text().strip()
                        qty = self._read(els.nth(j).locator(sz["qty"]).first, sz.get("qty_attr", "text")).strip()
                        if several and size in rec["sizes"]:
                            try:
                                total = Decimal(rec["sizes"][size] or "0") + Decimal(qty or "0")
                                qty = str(int(total) if total == int(total) else total)
                            except InvalidOperation:
                                qty = rec["sizes"][size] + " + " + qty            # not numbers: left visibly wrong
                        rec["sizes"][size] = qty
                out["lines"].append(rec)
        return out

    def reachable(self):
        load_env()
        try:
            base = render(self.cfg.get("base_url", ""), {"port": self.port}, allow_missing=True)
        except ERPError:
            return True
        u = urlparse(base)
        if not u.hostname:
            return True
        try:
            socket.create_connection((u.hostname, u.port or (443 if u.scheme == "https" else 80)), timeout=3).close()
            return True
        except OSError:
            return False

    def stage_saved(self, values, known, line_no, stage_name):
        """Is this stage visible in the ERP, looked up afresh? ("recheck" steps, or "verify"; they only look.) False = not seen, or no way."""
        stage = next((s for s in _walk_steps(self.cfg.get("entry")) if s.get("do") == "stage" and s.get("name") == stage_name), None)
        if not stage or not (stage.get("recheck") or stage.get("verify")):
            return False
        stage = {**stage, "verify": stage.get("recheck") or stage["verify"]}
        self.last_said, self._saving, self._confirm = None, False, None
        self._ensure_open()
        ctx = {**self._base(), **values["header"], **(known or {}), "lines": values["lines"]}
        if line_no:
            ctx.update({k: v for k, v in values["lines"][line_no - 1].items() if not k.startswith("_")}, line_no=line_no)
        st = {"rehearsal": False, "committed": True, "abort": None, "vars": {}, "line_no": line_no or None}
        try:
            self._verify(stage, ctx, st)
        except BrowserClosed:
            raise
        except ERPError:
            return False
        return True

    def find_order(self, values):
        """Looks the purchase order up in the ERP (read-only). None = the adapter has no such steps or the ERP could not be asked."""
        self.last_find_error, self.last_said, self._saving, self._confirm = "", None, False, None
        if not self.cfg.get("find_order"):
            return None
        try:
            self._ensure_open()
        except BrowserClosed:
            raise
        except ERPError as e:
            self.last_find_error = str(e)
            return None
        ctx = dict(self._base())
        ctx.update(values["header"])
        ctx["lines"] = values["lines"]
        st = {"rehearsal": False, "committed": True, "abort": None, "vars": {}, "hook": None, "skip": set(), "line_no": None, "intents": set(),
              "skip_stages": set(), "stage": None, "stage_intents": set(), "part": "Looking for the order in the ERP"}
        try:
            self._steps(self.cfg["find_order"], ctx, st, check_commit=False)
        except BrowserClosed:
            raise
        except ERPError as e:
            self.last_find_error = str(e)
            return None
        except Exception as e:
            self.last_find_error = repr(e)
            return None
        ref = (st["vars"].get("order_ref") or "").strip()
        return {"found": bool(ref), "order_ref": ref or None}

    def peek(self, values, known=None):
        """Lines the ERP already holds for this order, read with the read-back steps. None = cannot tell."""
        if not self.cfg.get("readback"):
            return None
        self._ensure_open()
        ctx = dict(self._base())
        ctx.update(values["header"])
        ctx.update(known or {})
        ctx["lines"] = values["lines"]
        try:
            return self._readback(ctx)
        except BrowserClosed:
            raise
        except ERPError:
            return None

    def missing_values(self, values):
        """[(name in the steps, plain name)] of every value this adapter would type that is empty or not a date."""
        used = {}
        for m in _TPL.finditer(json.dumps([self.cfg.get("open_new"), self.cfg.get("entry")])):
            used[m.group(1)] = used.get(m.group(1)) or str(m.group(2) or "").startswith("%")
        grids = {s.get("values", "sizes") for s in _walk_steps(self.cfg.get("entry")) if s.get("do") == "fill_grid"}
        bad = {}
        for line in values["lines"] or [{}]:
            row = {**values["header"], **line}
            for name, plain in NEEDED.items():
                if name not in used:
                    continue
                v = str("" if row.get(name) is None else row[name]).strip()
                if not v:
                    bad[name] = plain
                elif used[name]:
                    try:
                        dt.date.fromisoformat(v)
                    except ValueError:
                        bad[name] = f"{plain} ('{v[:20]}' is not a date)"
            colours = line.get("colours") or [{"sizes": line.get("sizes"), "rates": None}]
            if grids and not all(c.get("sizes") for c in colours):
                bad["sizes"] = "Size quantities"
            if "rates" in grids and any((c.get("rates") or {}).get(n, row.get("rate")) in (None, "") for c in colours for n in (c.get("sizes") or {})):
                bad["unit_price"] = "Rate (unit price)"
        return list(bad.items())

    def enter(self, values, rehearsal, abort, tag, skip_lines=(), hook=None, skip_stages=(), known=None):
        self._practice, self.odd_answers = bool(rehearsal), []
        self.last_said, self._saving, self._confirm, self.check_note = None, False, None, ""
        self.done_steps = set()
        self.learning = {} if not rehearsal and settings.load().get("self_fix", True) else None
        missing = self.missing_values(values)
        if missing:
            e = MissingValue("this order has no " + ", ".join(plain for _, plain in missing))
            e.fields = [name for name, _ in missing]
            raise e
        self._ensure_open()
        known = dict(known or {})
        ctx = dict(self._base())
        ctx.update(values["header"])
        ctx.update(known)
        ctx["lines"] = values["lines"]
        ctx["total_qty"] = sum(L.get("qty") or 0 for L in values["lines"] if isinstance(L.get("qty"), (int, float)))
        st = {"rehearsal": rehearsal, "committed": False, "abort": abort, "vars": {}, "hook": None if rehearsal else hook,
              "skip": set(skip_lines or ()), "line_no": None, "intents": set(),
              "skip_stages": set(skip_stages or ()), "stage": None, "stage_intents": set()}
        if known.get("order_ref"):
            st["skip_stages"].add((0, "post"))                       # the order exists already: never post it a second time
        try:
            self._steps(self.cfg.get("open_existing" if known.get("order_ref") and self.cfg.get("open_existing") else "open_new", []), ctx, st)
            self._steps(self.cfg["entry"], ctx, st)
            if rehearsal:
                # every step ran and none was the commit step: the Save may have been pressed. Never report this as a harmless rehearsal.
                shot = self._shot(tag, "rehearsal-no-commit")
                e = ERPError("practice run reached the end without stopping at a Save step: the order may really have been saved. "
                             "Check the ERP and mark the Save click with commit:true in the adapter")
                e.screenshot, e.committed = shot, True
                raise e
            if st["hook"] and 0 in st["intents"]:
                st["hook"]("saved", 0)                                   # a single-Save entry: the whole order
        except _Rehearsal:
            shot = self._shot(tag, "rehearsal")
            self._abandon()
            return EntryResult(ok=True, rehearsal=True, committed=False, screenshot=shot,
                               message="rehearsal: form filled, Save not pressed")
        except Aborted:
            self._abandon()
            raise
        except Stopped as e:
            e.screenshot = self._shot(tag, "stopped")
            self._abandon()
            raise
        except ERPError as e:
            shot = self._shot(tag, "error")
            page = None if rehearsal or not isinstance(e, StructuralError) else self._evidence(ctx, st)      # before the page is left
            self._abandon() if not st["committed"] else None
            if isinstance(e, OrderNotFound) and st["committed"]:
                kept = e.__dict__
                e = StructuralError(str(e))                  # "nothing was saved" would be untrue: part of the order is already in the ERP
                e.__dict__.update(kept)
                e.order_data = True                          # not the page's fault: no self-repair
            e.screenshot = shot
            e.committed = st["committed"]
            e.page = page
            raise e
        ref = st["vars"].get("order_ref") or st["vars"].get("erp_ref") or ctx.get("order_ref") or ctx.get("erp_ref")
        ctx["order_ref"] = ref or ctx.get("order_ref", "")
        try:
            readback = self._readback(ctx, final=True)
        except ERPError as e:
            shot = self._shot(tag, "readback-error")
            e.screenshot, e.committed = shot, True
            raise
        shot = self._shot(tag, "saved")
        mism = compare_values(values, readback) if readback else ["no read-back configured: record NOT verified"]
        unchecked = [k for k, v in values["header"].items() if v not in (None, "") and k not in (readback.get("header") or {})] if readback else []
        msg = "saved and verified" if not mism else "READ-BACK MISMATCH"
        if self.odd_answers:
            msg += ". The ERP answered something unexpected, check it: " + " | ".join(self.odd_answers)[:400]
        if not mism and unchecked:
            msg += " (not read back, so not checked: " + ", ".join(unchecked[:12]) + ")"
        return EntryResult(ok=not mism, rehearsal=False, committed=True, erp_ref=ref, readback=readback, mismatches=mism,
                           screenshot=shot, message=msg, check=self.check_note)

    def _evidence(self, ctx, st):
        """The ERP page where entry stopped, for a self-repair (kept in memory). None = a sign-in page, or it cannot be read."""
        try:
            passwords = self.page.locator("input[type=password]")
            if any(passwords.nth(i).is_visible() for i in range(passwords.count())):
                return None
            html = self.page.evaluate(EVIDENCE_JS)
            secret = autologin._value("ERP_PASSWORD")
            if secret:
                html = html.replace(secret, "***")
            values = {**ctx, **(ctx.get("lines") or [{}])[0], **st["vars"]}
            return {"html": html, "screenshot": self.page.screenshot(type="jpeg", quality=60, mask=[passwords], timeout=8000),
                    "values": {k: v for k, v in values.items() if isinstance(v, (str, int, float)) and k != "base_url" and "env" not in k}}
        except Exception as e:
            log.warning("the page could not be kept for a repair: %s", type(e).__name__)
            return None

    def _abandon(self):
        """Leave a half-filled form without saving it."""
        try:                                    # back to a signed-in page, so the next order does not need the login page
            self.page.goto(self._home_page(self.cfg.get("login") or {}, self._base()) or "about:blank")
        except Exception:
            pass
