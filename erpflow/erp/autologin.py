"""Signing in with the saved ERP user name and password (.env), with strict loop protection.

Rules:
  * only on the ERP's own login page (same server as the ERP address), only when the signed-in marker is not there;
  * the password is read from .env at the moment of typing, only into a password box, and never printed, logged or put in a message;
  * at most TRIES attempts per sign-in, COOLDOWN_S apart, PER_HOUR per hour for the whole program;
  * a login error on the screen: one attempt only, and no further automatic attempt until .env is changed;
  * whatever fails, a person can still sign in by hand.
"""
import json
import os
import re
import time
from urllib.parse import urlparse

from .. import envfile, paths
from .base import StructuralError

TRIES = 2            # automatic attempts per sign-in
COOLDOWN_S = 20      # between two automatic attempts
PER_HOUR = 6         # automatic attempts per hour, whole program
QUICK_S = 60         # signed out sooner than this after signing in ...
QUICK_LIMIT = 2      # ... this many times in a row: stop
RESULT_S = 10        # how long to wait for the signed-in page after pressing the button

MANUAL = "Automatic sign-in did not work. Sign in in the ERP window, then press Resume"
REFUSED = "The ERP refused the saved user name or password"
KEEPS = "The ERP keeps signing this account out. Is it open on another PC or browser?"
BAD = re.compile(r"invalid|incorrect|wrong|not match|does ?n[o']t match|mismatch|locked|blocked|disabled|denied|failed|not valid|not found|"
                 r"does not exist|unauthori[sz]ed", re.I)
ERROR_BOXES = ".validation-summary-errors, .field-validation-error, .alert-danger, .text-danger, [role=alert]"

# Finds the three fields without guessing names: the one visible password box, the last visible text box before it, and the form's button.
DETECT_JS = r"""() => {
  const vis = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length) && getComputedStyle(e).visibility !== 'hidden';
  document.querySelectorAll('[data-erpflow]').forEach(e => e.removeAttribute('data-erpflow'));
  const pws = [...document.querySelectorAll('input[type=password]')].filter(vis);
  if (pws.length !== 1) return false;
  const pw = pws[0], scope = pw.form || document;
  const all = [...scope.querySelectorAll('input')];
  const users = all.slice(0, all.indexOf(pw)).filter(e => vis(e) && ['text', 'email', ''].includes((e.getAttribute('type') || '').toLowerCase()));
  const user = users[users.length - 1];
  const label = e => (e.innerText || e.value || e.title || '').trim(), words = /log ?-?in|sign ?-?in|submit/i;
  const buttons = [...scope.querySelectorAll('button, input[type=submit], input[type=button]')].filter(vis);
  const button = buttons.find(b => b.type === 'submit' && words.test(label(b))) || buttons.find(b => words.test(label(b))) || buttons.find(b => b.type === 'submit');
  if (!user || !button) return false;
  user.setAttribute('data-erpflow', 'user'); pw.setAttribute('data-erpflow', 'password'); button.setAttribute('data-erpflow', 'button');
  return true;
}"""


class SignInStop(StructuralError):
    """Signing in must not go on: the batch stops and the person reads why."""
    stop_batch = True


def _file():
    return paths.DATA / "erp_login.json"


def load_state():
    try:
        s = json.loads(_file().read_text(encoding="utf-8"))
        return s if isinstance(s, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(s):
    paths.DATA.mkdir(parents=True, exist_ok=True)
    _file().write_text(json.dumps(s), encoding="utf-8")


def _env_stamp():
    """Changes when the saved login changes (the password itself is not looked at)."""
    try:
        st = (paths.ROOT / ".env").stat()
        return f"{st.st_mtime_ns}:{st.st_size}"
    except OSError:
        return "none"


def _value(key):
    return envfile.read().get(key) or os.environ.get(key, "")


def available():
    return bool(_value("ERP_USER") and _value("ERP_PASSWORD"))


def signed_in_now():
    s = load_state()
    s["ok_at"] = time.time()
    save_state(s)


def count_loss():
    """Called when an open ERP window turns out to be signed out. Stops everything when that keeps happening right after signing in."""
    s = load_state()
    quick = s.get("quick", 0) + 1 if time.time() - s.get("ok_at", 0) < QUICK_S else 0
    s["quick"] = quick
    if quick >= QUICK_LIMIT:
        s["quick"], s["ok_at"] = 0, 0
        save_state(s)
        raise SignInStop(KEEPS)
    save_state(s)


def on_login_page(url, login_url):
    cur, want = urlparse(url), urlparse(login_url)
    if cur.netloc != want.netloc or cur.scheme != want.scheme:          # the password is only ever typed on the ERP's own server
        return False
    path = cur.path.rstrip("/").lower()
    return path == want.path.rstrip("/").lower() or "login" in path


def _lines(page):
    try:
        return {" ".join(x.split()) for x in page.locator("body").inner_text(timeout=2000).splitlines() if x.strip()}
    except Exception:
        return set()


def _error_shown(page, lg):
    """The text of a visible login error box, if any."""
    try:
        boxes = page.locator(lg.get("error_selector") or ERROR_BOXES)
        for i in range(boxes.count()):
            b = boxes.nth(i)
            if b.is_visible():
                text = " ".join(b.inner_text().split())
                if text and (lg.get("error_selector") or BAD.search(text)):
                    return text
    except Exception:
        pass
    return None


def _fields(page, lg):
    explicit = [lg.get("user_selector"), lg.get("password_selector"), lg.get("button_selector")]
    if not all(explicit) and not page.evaluate(DETECT_JS):
        return None
    user, pw, button = (page.locator(sel or f"[data-erpflow={name}]").first
                        for sel, name in zip(explicit, ("user", "password", "button")))
    if pw.count() != 1 or (pw.get_attribute("type") or "").lower() != "password":      # never type the password where it would be visible
        return None
    return user, pw, button


def _refuse():
    state = load_state()
    state["refused"] = _env_stamp()
    save_state(state)
    raise SignInStop(REFUSED)


def sign_in(page, lg, login_url, signed_in, dialogs):
    """-> (True, None) signed in, or (False, why a person must sign in). Raises SignInStop when the ERP refused the login.
    signed_in(ms) tells whether the signed-in marker shows; dialogs() returns the browser pop-up texts seen since the last call."""
    if load_state().get("refused") == _env_stamp():
        return False, REFUSED + ". Correct them on the Settings page, or sign in in the ERP window"
    for _ in range(TRIES):
        state = load_state()
        recent = [t for t in state.get("tries", []) if time.time() - t < 3600]
        if len(recent) >= PER_HOUR:
            return False, MANUAL + f" (already {PER_HOUR} automatic sign-ins in the last hour)"
        wait = COOLDOWN_S - (time.time() - recent[-1]) if recent else 0
        if wait > 0:
            page.wait_for_timeout(int(wait * 1000))
            if signed_in(300):                                    # a person did it meanwhile
                return True, None
        if not on_login_page(page.url, login_url):
            page.goto(login_url)
            if signed_in(3000):
                return True, None
        if not on_login_page(page.url, login_url):
            break
        found = _fields(page, lg)
        if not found:
            break
        if _error_shown(page, lg):                                # an error is already on the screen: do not type into it again
            _refuse()
        user, pw, button = found
        before = _lines(page)
        dialogs()
        state["tries"] = recent + [time.time()]
        save_state(state)
        try:
            user.fill(_value("ERP_USER"))
            pw.fill(_value("ERP_PASSWORD"))                       # read at the moment of typing, kept nowhere
            button.click()
        except Exception:
            if page.is_closed():
                raise RuntimeError("the ERP window was closed") from None      # the original text could quote what was typed
            continue
        end = time.monotonic() + RESULT_S
        while True:
            if signed_in(500):
                return True, None
            said = dialogs()
            if said or any(BAD.search(x) for x in _lines(page) - before) or _error_shown(page, lg):
                _refuse()
            if time.monotonic() > end:
                break
    return False, MANUAL
