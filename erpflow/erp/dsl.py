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
In rehearsal mode the step marked commit is NOT executed: the form is screenshotted instead and the record is abandoned.
Templates: {name}  {name|%d/%m/%Y}  {unit_price|.2f}  {env.ERP_USER}  {port}. A name that does not exist is an error (fail closed).
"""
import datetime as dt
import json
import logging
import os
import re
import socket
import time
from decimal import Decimal, InvalidOperation
from urllib.parse import urlparse

from .. import paths, settings
from . import autologin
from .base import BrowserClosed, Aborted, Adapter, EntryResult, ERPError, OrderNotFound, Stopped, StructuralError, compare_values

log = logging.getLogger("erpflow")

# An ERP message containing one of these is never answered OK ("delet" also matches deleted / deleting). "warning" is deliberately
# not here: many warnings are harmless.
DANGER_WORDS = ("error", "delet", "remov", "overwrit", "discard", "fail", "not saved")

STEP_TYPES = {"goto", "click", "fill", "type", "select", "check", "press", "wait", "sleep", "expect_text", "expect_row", "capture", "for_each", "dialog", "stage", "select2", "popup", "fill_grid", "expect_value", "expect_not_text", "expect_colours"}
_TPL = re.compile(r"\{([A-Za-z_][\w.]*)(?:\|([^}]*))?\}")


class _Rehearsal(Exception):
    pass


def _walk_steps(steps):
    for st in steps or []:
        yield st
        yield from _walk_steps(st.get("steps"))


def adapter_problems(cfg):
    """Mistakes in an adapter file that would make it unsafe. Used when the adapter loads and by the self-check."""
    out = []
    stages = []

    def walk(steps, where, found):
        for i, st in enumerate(steps or []):
            if st.get("do") not in STEP_TYPES:
                out.append(f"{where} step {i + 1}: unknown step type {st.get('do')!r}")
            if st.get("commit"):
                if st.get("do") not in ("click", "press"):
                    out.append(f"{where} step {i + 1}: 'commit' belongs on the Save click or key press, not on a {st.get('do')!r} step")
                found.append(1)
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
    if any(st.get("commit") for sec in ("login", "readback") for st in ((cfg.get(sec) or {}).get("steps") or [])):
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

    def __init__(self):
        cfg = settings.load()
        self.entry_cfg = cfg["entry"]
        self.port = cfg["port"]
        f = settings.resolve(self.entry_cfg["adapter_config"])
        if not f.exists():
            raise StructuralError(f"ERP adapter config {f} not found")
        self.cfg = json.loads(f.read_text(encoding="utf-8"))
        bad = adapter_problems(self.cfg)
        if bad:
            raise StructuralError(f"ERP adapter {f.name} is not safe to run: " + "; ".join(bad))
        self.staged = "post" in json.dumps(self.cfg.get("entry", [])) and any(
            st.get("do") == "stage" for st in _walk_steps(self.cfg.get("entry", [])))
        self.pw = self.ctx = self.page = None
        self.timeout = self.entry_cfg["step_timeout_ms"]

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
                v = loc.inner_text(timeout=1500)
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
            elif self._stops(d.message or ""):          # a danger word wins, also over a "dialog" step: never OK
                self._dialog, self._expect = d.message or "(empty)", None
                d.dismiss()                              # stop: nothing is answered, a person reads it
            elif self._expect:                           # a "dialog" step said what to answer
                action, self._expect = self._expect, None
                d.accept() if action == "accept" else d.dismiss()
            else:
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
                loc = self.page.locator(label).first
                if loc.is_visible():
                    return " ".join(loc.inner_text().split()), ok
            except Exception:
                continue
        return None

    def _stops(self, text):
        """The rule for every ERP message: a text with a danger word (DANGER_WORDS, or one the company added on the Settings page) stops
        the order and waits for a person. Anything else, warnings included, is closed with OK and the order goes on."""
        said = " ".join(text.split()).casefold()
        cfg = settings.load()
        harmless = self.cfg.get("harmless_popups", []) + cfg.get("harmless_popups", [])
        if any(len(h.strip()) >= 5 and h.strip().casefold() in said for h in harmless):     # shorter phrases would switch every stop off
            return False
        words = list(DANGER_WORDS) + [w for w in self.cfg.get("stop_popups", []) + cfg.get("stop_popups", []) if w.strip()]
        return any(w.casefold() in said for w in words)

    def _close_ok_boxes(self):
        """Before every ordinary step: a message box on the screen is closed with OK, or, when it has a danger word, stops the order at
        once (a box that appeared during a wait must never be typed under)."""
        box = self._message_box()
        if not box:
            return
        if self._stops(box[0]):
            raise self._unknown_message(box[0])
        self.page.locator(box[1]).first.click()
        self.page.wait_for_timeout(400)

    def _steps(self, steps, ctx, st, check_commit=True):
        self._watch_dialogs()
        for i, step in enumerate(steps):
            self._check_dialog()
            if step.get("do") != "popup":                    # a "popup" step reads its own expected message
                self._close_ok_boxes()
            if "if" in step and not render(step["if"], ctx).strip():     # a mistyped field name is an error, never a silent skip
                continue
            if st["abort"] is not None and st["abort"].is_set() and not st["committed"]:
                raise Aborted()
            if not self._cond(step, ctx):
                continue
            do = step["do"]
            if step.get("commit") and check_commit:
                if st["rehearsal"]:
                    raise _Rehearsal()
                if self.before_save:                             # first order of a format: it must be approved before this click
                    self.before_save({"stage": st.get("stage"), "line": st.get("line_no"), "form": self._form_text()})
                if st.get("hook"):
                    n0 = st.get("line_no") or 0
                    st["hook"]("intent", n0, st.get("stage"))           # written to the database BEFORE the Save click: a power cut right now is detectable
                    if st.get("stage"):
                        st.setdefault("stage_intents", set()).add((n0, st["stage"]))
                    else:
                        st.setdefault("intents", set()).add(n0)
                st["committed"] = True
            try:
                if do == "for_each":
                    over = step["over"]
                    src = ctx["lines"] if over == "lines" else ctx.get("sizes")
                    items = list(src.items()) if isinstance(src, dict) else list(src or [])
                    for n, item in enumerate(items, 1):
                        sub = dict(ctx)
                        if over == "lines":
                            if n in st.get("skip", ()):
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
                        continue                                          # this stage is already saved in the ERP
                    if st["abort"] is not None and st["abort"].is_set() and st["committed"]:
                        raise Stopped(f"emergency stop: stage {step['name']!r} of line {key[0]} was not started; what is saved so far stays in the ERP")
                    st["stage"] = step["name"]
                    try:
                        self._steps(step["steps"], ctx, st, check_commit)
                    finally:
                        st["stage"] = None
                    if st.get("hook") and key in st.get("stage_intents", ()):
                        st["hook"]("saved", key[0], step["name"])
                elif do == "goto":
                    self.page.goto(render(step["url"], {**self._base(), **ctx}))
                elif do == "click":
                    loc = self._loc(step["selector"], ctx, step.get("in_row"), step.get("in_row_contains", False)).first
                    if step.get("optional"):
                        try:
                            loc.wait_for(state="visible", timeout=1500)
                        except Exception:
                            continue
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
                elif do == "expect_not_text":
                    txt = self._loc(step["selector"], ctx).first.inner_text()
                    bad = render(step["contains"], ctx)
                    if bad.casefold() in txt.casefold():
                        raise StructuralError(step.get("message") or f"{step['selector']} still shows {txt[:80]!r}: the ERP did not fill it, a person must")
                elif do == "capture":
                    cap = self._loc(step["selector"], ctx)
                    if step.get("optional"):                              # absent = "not there", e.g. a search that finds no order
                        try:
                            cap.first.wait_for(state="visible", timeout=step.get("timeout_ms", 2500))
                        except Exception:
                            continue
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
                    self._expect_colours(step, ctx)
                elif do == "expect_value":
                    got = self._loc(step["selector"], ctx).first.input_value().strip()
                    want = render(step["equals"], ctx).strip()
                    if not self._same_text(got, want, step.get("numeric", False)):
                        raise StructuralError(f"{step['selector']}: the ERP shows {got!r}, the order says {want!r}")
                else:
                    raise StructuralError(f"unknown step type {do!r}")
            except (Aborted, _Rehearsal, ERPError):
                raise
            except Exception as e:
                if _closed(e):
                    raise BrowserClosed("the ERP window was closed")
                self._check_dialog()
                box = self._message_box()                    # a message box nobody expected blocks the step: say so, never retry into it
                if (box and not self._stops(box[0]) and not step.get("commit") and not step.get("_again")
                        and do in ("click", "fill", "type", "select", "check", "wait", "select2")):    # it popped up DURING the step: a click that timed out never reached the page
                    self.page.locator(box[1]).first.click()
                    self._steps([{**step, "_again": True}], ctx, st, check_commit)                    # once; never a Save
                    continue
                if box:
                    raise self._unknown_message(box[0])
                secret = autologin._value("ERP_PASSWORD")
                said = str(e).replace(secret, "***") if secret else str(e)
                raise StructuralError(f"step {i + 1} ({do} {step.get('selector', step.get('url', ''))}): {type(e).__name__}: {said[:200]}") from None

        self._check_dialog()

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
        """The ERP's message box. A text with a danger word stops the order with the text shown; any other text is closed with OK and
        the order goes on. "allow" is no longer a stop: it only documents what the step expects."""
        label = step.get("label_selector", "#AlertlabelFL")
        ok = step.get("ok_selector", "#btnOkR")
        try:
            self.page.locator(label).first.wait_for(state="visible", timeout=step.get("timeout_ms", 6000 if not step.get("optional") else 1500))
        except Exception:
            if step.get("optional"):
                return
            raise StructuralError("the ERP showed no message after the step, but one was expected")
        text = " ".join(self.page.locator(label).first.inner_text().split())
        if self._stops(text):                             # a danger word: a person decides
            raise self._unknown_message(text)
        expected = [render(a, ctx).casefold() for a in step.get("allow", [])]
        if expected and not any(a in text.casefold() for a in expected):
            self.odd_answers = getattr(self, "odd_answers", []) + [text[:200]]      # kept in the result, so a person can see it
        self.page.locator(ok).first.click()               # anything else: OK, and the order goes on
        self.page.locator(label).first.wait_for(state="hidden", timeout=4000)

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
        rows = tbl.locator("tr")
        heads = [" ".join(t.split()) for t in rows.nth(step.get("header_row", 0)).locator("th,td").all_inner_texts()]
        inp = step.get("input", "input")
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
        for n, i in pos.items():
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

    def _expect_colours(self, step, ctx):
        """The colours the ERP shows for the chosen style must be exactly the order's colours (the style master decides them)."""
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
                have.append(t)
        want = [c["name"] for c in (ctx.get("colours") or [{"name": ctx.get("colour") or ""}]) if c.get("name")]
        if sorted(map(self._squeeze, have)) != sorted(map(self._squeeze, want)):
            raise OrderNotFound(f"the colours of this style in the ERP {have} are not the colours of the order {want}: a person decides")

    @staticmethod
    def _read(loc, attr):
        if attr == "text":
            return loc.inner_text()
        if attr == "value":
            return loc.input_value()
        return loc.get_attribute(attr) or ""

    # ------------------------------------------------------------ one record
    def _readback(self, ctx):
        rb = self.cfg.get("readback")
        if not rb:
            return {}
        self._steps(rb.get("steps", []), ctx, {"rehearsal": False, "committed": True, "abort": None, "vars": {}}, check_commit=False)
        out = {"header": {}}
        for name, spec in rb.get("header", {}).items():
            out["header"][name] = self._read(self._loc(spec["selector"], ctx), spec.get("attr", "text")).strip()
        ls = rb.get("lines")
        if ls:
            rows = self.page.locator(ls["row_selector"])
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

    def find_order(self, values):
        """Looks the purchase order up in the ERP (read-only). None = the adapter has no such steps or the ERP could not be asked."""
        self.last_find_error = ""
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
              "skip_stages": set(), "stage": None, "stage_intents": set()}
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

    def enter(self, values, rehearsal, abort, tag, skip_lines=(), hook=None, skip_stages=(), known=None):
        self._practice, self.odd_answers = bool(rehearsal), []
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
            self._abandon() if not st["committed"] else None
            if isinstance(e, OrderNotFound) and st["committed"]:
                e = StructuralError(str(e))                  # "nothing was saved" would be untrue: part of the order is already in the ERP
            e.screenshot = shot
            e.committed = st["committed"]
            raise e
        ref = st["vars"].get("order_ref") or st["vars"].get("erp_ref") or ctx.get("order_ref") or ctx.get("erp_ref")
        ctx["order_ref"] = ref or ctx.get("order_ref", "")
        try:
            readback = self._readback(ctx)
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
                           screenshot=shot, message=msg)

    def _abandon(self):
        """Leave a half-filled form without saving it."""
        try:                                    # back to a signed-in page, so the next order does not need the login page
            self.page.goto(self._home_page(self.cfg.get("login") or {}, self._base()) or "about:blank")
        except Exception:
            pass
