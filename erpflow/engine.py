"""Engine: the queue logic and the two worker loops.

prep loop   (always on)   find PDFs -> read (text/OCR) -> match a saved format -> extract -> validate -> route.
                          While RUNNING it also asks Claude for recipes of unknown formats.
entry loop  (RUNNING only) takes `ready` files one at a time and enters them into the ERP (rehearsal or live).

File statuses
  new            found, not analysed yet
  needs_format   no approved format reads it yet (a proposal is being prepared / waits for a person)
  needs_review   read, but a person must look (problems, first files of a format, scans with doubtful digits)
  ready          checked, waiting to be entered
  entering       being typed into the ERP right now
  rehearsed      rehearsal done (form filled, not saved)
  entered        saved in the ERP and read back correctly
  failed         the ERP step failed before Save; nothing was saved
  duplicate_file same bytes as another file
  skipped        a person chose to skip it
  error          the PDF could not be read

Safety rules that live here: nothing is entered unless validation passed or a person approved; after any live failure or
read-back mismatch the queue pauses by itself; after a restart a previously running queue comes back PAUSED; a file that was
mid-entry when the program died goes to review (the ERP may already hold it).
"""
import datetime as dt
import json
import re
import logging
import os
import shutil
import threading
import time
import traceback
from pathlib import Path

from . import autofix, envfile, firstcheck, labels, updater, claude_cli, extract as X, fingerprint, localdraft, learn, mapping, paths, pdfread, readers, recipe, rules, selffix, settings, stuck, validate as V
from .db import DB
from .erp import Aborted, BrowserClosed, CheckStop, ERPError, OrderNotFound, Stopped, StructuralError, make_adapter
from .erp.base import STAGE_DONE, STAGE_NAMES, ClaudeWait, MissingValue, compare_values

log = logging.getLogger("erpflow")
ACTIVE_BATCH = ("running", "paused", "stopped")
OPEN_FILE = ("new", "ready", "entering", "needs_format", "needs_review", "failed")      # a batch is complete when no file is in these
ACTIVE_PROPOSAL = ("waiting", "running", "needs_paste", "awaiting_approval")        # "needs_paste" = Claude could not be used: a person presses Try again
MANUAL_HELP = ("ENTER THIS ORDER BY HAND ON THIS SCREEN (not in the ERP). Type the values in the boxes (use 'Add line' for more lines) and press approve: "
               "the program then enters the order into the ERP for you and learns this layout from what you typed, so the next ones of this kind need no typing. "
               "Typing it directly in the ERP teaches the program nothing; if you already did, press 'Skip this file'.")


FIRST_REVIEW = "new format"
CHECKING = "Claude is checking the values…"          # reason of a file whose doubtful values Claude is reading from the PDF right now
WINDOW_CLOSED = "The ERP window was closed"
SKIP_IF_THERE = "Look for this order in the ERP. If it is there, press Skip this file."
RESTORE_NOTE = ("the database was restored from a backup, so the program does not know if this order was already entered in the last "
                "minutes. Look in the ERP: if it is there, Skip this file; if not, approve it.")


class _CopiedButNotRemoved(OSError):
    pass


def _safe_move(src, dest):
    """Copy to a .part name, rename, then delete the original: a power cut never leaves a half-copied PDF under its real name,
    and never loses the original (at worst the file exists twice and the second one is recognised as a duplicate)."""
    part = dest.with_name(dest.name + ".part")
    shutil.copy2(str(src), str(part))
    os.replace(str(part), str(dest))
    for attempt in range(5):                                 # Windows: the original may still be open for a moment
        try:
            os.remove(str(src))
            return
        except OSError:
            time.sleep(0.2)
    raise _CopiedButNotRemoved(str(src))


def _stage_tokens(state):
    """'style=saved;shipment=intent' -> {'style': 'saved', 'shipment': 'intent'}; the plain states 'saved' / 'intent' have no stages."""
    if not state or state in ("saved", "intent"):
        return {}
    return dict(t.split("=", 1) for t in state.split(";") if "=" in t)


def _same_line(line, erp_row):
    """Does this ERP row show this typed line? Only the columns that are read back can be compared; with none in common the answer is NO."""
    common = _comparable(line, erp_row)
    if not common:                      # the ERP shows nothing but sizes (the real one does): equal sizes are the same line
        want = {k: v for k, v in (line.get("sizes") or {}).items() if v not in (None, "", 0)}
        have = erp_row.get("sizes")
        return bool(want and have) and not compare_values({"header": {}, "lines": [{"sizes": want}]}, {"lines": [{"sizes": have}]})
    return not compare_values({"header": {}, "lines": [{k: line[k] for k in common}]}, {"lines": [{k: erp_row[k] for k in common}]})


def _comparable(line, erp_row):
    return [k for k in line if not k.startswith("_") and k != "sizes" and k in erp_row]


def _has_qty(erp_row):
    return any(str(v).strip() not in ("", "0", "0.00") for v in (erp_row.get("sizes") or {}).values())


def _line_key(L):
    from .erp.base import _canon
    out = {}
    for k, v in L.items():
        if k.startswith("_"):
            continue
        out[k] = json.dumps({str(a): _canon(b) for a, b in sorted((v or {}).items())}, sort_keys=True) if isinstance(v, dict) else _canon(v)
    return out


def _stamp(ts):
    return dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S") if ts else ""


class Engine:
    def __init__(self, db=None, adapter_factory=None, claude_runner=None):
        self.last_seen = time.time()          # last time a window asked for the status (see __main__: the program quits when nobody looks and nothing runs)
        paths.ensure_dirs()
        self.db = db or DB()
        self.clean_screenshots()
        self.adapter_factory = adapter_factory or make_adapter
        self.fixer = lambda db, system, prompt, schema: claude_cli.ask_json(db, system, prompt, schema, kind="fix", fast=True)
        self.boot = time.time()              # lets the window see that the program was restarted (after an update)
        self.updating = False                # an update is being installed: nothing may start entering
        self.repairing = None                # the thread of a self-repair in progress
        self.entry_lock = threading.RLock()  # held while an order is entered: a repair is applied only between orders
        self.fix_runner = selffix.run
        self.restart = None                  # set by the server: starts the program again
        self.pages = {}                      # the ERP page where an order stopped, for its repair (memory only)
        self.undo_repair = selffix.undo
        self.reload_steps = False            # a step repair was applied or removed: the adapter reads its steps again
        self.login_wait = False              # the ERP window is waiting for a person to sign in
        self.login_message = None            # why it needs a person (automatic sign-in did not work)
        self.checker = lambda db, system, prompt, schema: claude_cli.ask_json(db, system, prompt, schema, kind="check", fast=True)
        self.stuck_asker = stuck.ask                      # looks at the ERP page when live entry stops, before a person is asked
        self.check_ready = self._claude_not_ready
        self._picked = None                  # the file enter_next is working on
        self._fix_wait = 0                   # Claude's usage limit: when to try the doubtful values again
        self._mine_wanted = False            # a person approved something: look for new rules (in the prep loop, never inside the click)
        self.open_requested = False          # the Open ERP button (the entry thread does the opening: a browser belongs to the thread that made it)
        self.keep_open = False
        self.erp_window = False
        self.claude_runner = claude_runner or claude_cli.run_claude
        self.adapter = None
        self.abort = threading.Event()
        self.stop_threads = threading.Event()
        self.work = threading.RLock()
        self.threads = []
        self.last_error = None
        self.current = None
        self._fmt_sig = None
        try:
            self.ask_all_again()
            self.reread_builtin()
        except Exception:
            pass
        if getattr(self.db, "recovered_from", None):
            self.db.event("error", f"the database was damaged (power cut?) and was restored from {self.db.recovered_from}: check the last orders in the ERP")
        self._recover()
        if getattr(self.db, "damaged", False):
            self._hold_after_restore()
        self._adopt_orphans()
        self._last_backup = 0
        self._undeletable = set()

    # ------------------------------------------------------------------ state
    def active_batch(self):
        return self.db.one("SELECT * FROM batches WHERE status IN ('running','paused','stopped') "
                           "ORDER BY CASE status WHEN 'running' THEN 0 WHEN 'paused' THEN 1 ELSE 2 END LIMIT 1")

    def run_state(self):
        """running | paused | stopped (an emergency-stopped batch) | idle (no batch started)."""
        b = self.active_batch()
        return b["status"] if b else "idle"

    def set_run_state(self, s):
        """Shortcut used by tests: running = resume the active batch or start the oldest waiting one; paused = pause."""
        if s == "running":
            b = self.active_batch()
            if b and b["status"] == "paused":
                self.batch_resume(b["id"])
            elif b and b["status"] == "stopped":
                self.batch_continue(b["id"])
            elif not b:
                q = self.db.one("SELECT id FROM batches WHERE status='queued' ORDER BY created LIMIT 1")
                if q:
                    self.batch_start(q["id"])
        elif s == "paused":
            self.batch_pause()

    # ------------------------------------------------------------------ batches
    def _batch(self, bid):
        b = self.db.one("SELECT * FROM batches WHERE id=?", (bid,))
        if not b:
            raise ValueError("no such batch")
        return b

    def _batch_for_new_file(self, now):
        gap = settings.load()["batch_gap_seconds"]
        b = self.db.one("SELECT id FROM batches WHERE status='queued' AND started IS NULL AND last_added>=? ORDER BY created DESC LIMIT 1", (now - gap,))
        if b:
            return b["id"]
        base = time.strftime("%Y-%m-%d_%H-%M-%S", time.localtime(now))
        bid, n = base, 2
        while self.db.one("SELECT 1 FROM batches WHERE id=?", (bid,)):
            bid, n = f"{base}-{n}", n + 1
        self.db.insert("batches", id=bid, created=now, status="queued", last_added=now)
        (paths.QUEUE / bid).mkdir(parents=True, exist_ok=True)
        self.db.event("info", f"batch {bid} created")
        return bid

    def _not_updating(self):
        if self.updating:
            raise ValueError("the program is being updated: wait until it has restarted")

    def batch_start(self, bid):
        self._not_updating()
        b = self._batch(bid)
        if b["status"] != "queued":
            raise ValueError("only a waiting batch can be started")
        act = self.active_batch()
        if act:
            raise ValueError(f"batch {act['id']} is still {act['status']}: finish it or cancel it first")
        self.last_error = None
        self.abort.clear()
        self.db.update("batches", bid, status="running", started=b["started"] or time.time(), finished=None, pause_reason=None)
        self.db.event("info", f"batch {bid} started")

    def batch_pause(self, bid=None):
        n = self.db.run("UPDATE batches SET status='paused', pause_reason='paused by a person' WHERE status='running'"
                        + (" AND id=?" if bid else ""), (bid,) if bid else ()).rowcount
        if n:
            self.db.event("info", "batch paused (the order being typed is finished first)")
        elif bid:
            raise ValueError("this batch is not running")

    def batch_resume(self, bid=None):
        self._not_updating()
        b = self._batch(bid) if bid else self.active_batch()
        if not b or b["status"] != "paused":
            raise ValueError("this batch is not paused")
        self.last_error = None
        self.abort.clear()
        self.db.kv_set("stopped_in_a_row", None)
        self.db.kv_set("erp_open_tries", None)
        self.db.update("batches", b["id"], status="running", pause_reason=None)
        self.db.event("info", f"batch {b['id']} resumed")

    def batch_stop(self, bid=None):
        """Emergency stop: the form being typed is abandoned if Save was not pressed yet."""
        b = self._batch(bid) if bid else self.active_batch()
        if not b or b["status"] not in ("running", "paused"):
            raise ValueError("no batch is running")
        self.db.update("batches", b["id"], status="stopped", pause_reason="emergency stop")
        self.abort.set()
        self.db.event("warn", f"EMERGENCY STOP on batch {b['id']}")

    def batch_continue(self, bid=None):
        """After an emergency stop: the person has looked at the ERP and wants to carry on."""
        self._not_updating()
        b = self._batch(bid) if bid else self.active_batch()
        if not b or b["status"] != "stopped":
            raise ValueError("this batch was not emergency-stopped")
        self.last_error = None
        self.abort.clear()
        self.db.update("batches", b["id"], status="running", pause_reason=None)
        self.db.event("info", f"batch {b['id']} continued")

    def batch_cancel(self, bid):
        b = self._batch(bid)
        if b["status"] not in ("queued", "paused", "stopped"):
            raise ValueError("a running batch must be paused first" if b["status"] == "running" else "this batch is already finished")
        if self.db.one("SELECT 1 FROM files WHERE batch_id=? AND status='entering'", (bid,)):
            raise ValueError("an order of this batch is being typed right now: wait a moment and try again")
        n = self.db.run("UPDATE files SET status='skipped', reason='batch cancelled', updated=? WHERE batch_id=? AND status IN "
                        "('new','ready','needs_format','needs_review','failed')", (time.time(), bid)).rowcount
        for p in self.db.all("SELECT id, cluster_id, kind FROM proposals WHERE status IN ('waiting','needs_paste') AND sample_file_id IN "
                             "(SELECT id FROM files WHERE batch_id=?)", (bid,)):
            self.db.update("proposals", p["id"], status="cancelled")
            if p["kind"] == "study":
                self.db.kv_set(f"cluster_mode:{p['cluster_id']}", None)
        for c in self.db.all("SELECT DISTINCT cluster_id c FROM files WHERE batch_id=? AND cluster_id IS NOT NULL", (bid,)):
            self._next_by_hand(c["c"])
        self.db.update("batches", bid, status="cancelled", finished=time.time(), pause_reason=None)
        self.db.event("warn", f"batch {bid} cancelled ({n} file(s) not entered)")

    def _finish_batches(self):
        for b in self.db.all("SELECT id FROM batches WHERE status='running'"):
            ph = ",".join("?" * len(OPEN_FILE))
            if not self.db.one(f"SELECT 1 FROM files WHERE batch_id=? AND status IN ({ph}) LIMIT 1", (b["id"], *OPEN_FILE)):
                self.db.update("batches", b["id"], status="completed", finished=time.time())
                self.db.event("info", f"batch {b['id']} completed")

    def rehearsal(self):
        v = self.db.kv_get("rehearsal")
        return settings.load()["entry"]["rehearsal"] if v is None else bool(v)

    def set_rehearsal(self, on):
        self.db.kv_set("rehearsal", bool(on))
        self.db.event("warn" if not on else "info", "mode -> " + ("PRACTICE (nothing is saved)" if on else "LIVE (orders are saved in the ERP)"))

    def live_problem(self):
        """Why LIVE cannot be used on this PC, in plain words; None = it can."""
        entry = settings.load()["entry"]
        if entry["adapter"] != "playwright":
            return None
        try:
            from .erp.dsl import PlaywrightAdapter
            a = PlaywrightAdapter()
        except Exception as e:
            return f"the ERP connection is not set up correctly on this PC ({e})"
        if "{env.ERP_URL}" in a.cfg.get("base_url", "") and not (envfile.summary()["url"] or os.environ.get("ERP_URL")):
            return "the ERP address is missing: enter it on the Settings page"
        return None

    def switch_to_live_once(self):
        """The first start of the version that saves by default: LIVE once, and the first real order is entered alone and checked."""
        if self.db.kv_get("mode_default_live_v1") or settings.load()["entry"]["adapter"] != "playwright":
            return False
        why = self.live_problem()
        if why:
            self.db.kv_set("rehearsal", True)
            self.db.event("warn", f"This PC stays in PRACTICE (nothing is saved): {why}. It switches to LIVE at a start after that is fixed.")
            return False
        self.db.kv_set("rehearsal", False)
        self.db.kv_set("live_verified", None)
        self.db.kv_set("check_first_live", True)
        self.db.kv_set("mode_default_live_v1", True)
        self.db.run("UPDATE batches SET status='paused', pause_reason='the program now SAVES orders in the ERP (LIVE): check, then press Resume' "
                    "WHERE status IN ('running','paused')")
        self.db.event("warn", "NEW: the program is now in LIVE mode, orders are SAVED in the ERP. The first real order is entered alone and the "
                              "batch pauses so you can check it. Orders practised earlier are not entered unless you switch to practice and back to LIVE.")
        return True

    def clean_screenshots(self, days=30):
        n = 0
        for f in paths.SHOTS.glob("*.png"):
            try:
                if time.time() - f.stat().st_mtime > days * 86400:
                    f.unlink()
                    n += 1
            except OSError:
                pass
        return n

    def _recover(self):
        for f in self.db.all("SELECT id FROM files WHERE status='entering'"):
            n = self._saved_note(f["id"], len(json.loads(self.db.one("SELECT extracted_json FROM files WHERE id=?", (f["id"],))["extracted_json"] or "{}").get("lines", [])))
            self.db.set_file(f["id"], "needs_review", reason="the program (or the PC) stopped while this file was being entered. " + n +
                             "Check the ERP for this order, then approve to enter only what is missing.")
            self.db.event("error", "interrupted entry found at start-up", f["id"])
        self.db.run("UPDATE proposals SET status='waiting' WHERE status='running'")
        if self.db.run("UPDATE batches SET status='paused', pause_reason='the program was restarted' WHERE status='running'").rowcount:
            self.db.event("warn", "the program was restarted: the batch is PAUSED, press Resume to continue")
        self._after_repair()

    # After a damaged database was replaced by an older backup (or by an empty one) the program no longer KNOWS which orders it entered
    # in the last minutes (or ever). Every file that could still be typed is therefore held for a person to look at first.
    def _hold_ids(self):
        v = self.db.kv_get("restore_hold")
        return set(v) if isinstance(v, list) else set()

    def _hold_set(self, ids):
        self.db.kv_set("restore_hold", sorted(ids))

    def _hold_after_restore(self):
        ids = self._hold_ids()
        rows = self.db.all("SELECT id, status FROM files WHERE status IN ('new','needs_format','needs_review','ready','entering','failed')")
        for r in rows:
            ids.add(r["id"])
            if r["status"] in ("ready", "entering"):
                self.db.set_file(r["id"], "needs_review", reason=RESTORE_NOTE)
        self._hold_set(ids)
        self.db.run("UPDATE batches SET status='paused', pause_reason='the database was restored from a backup: check the ERP, then approve each order' "
                    "WHERE status='running'")
        self.db.event("error", "database restored: every file that could still be entered was held for a person to check", None)

    def _adopt_orphans(self):
        """After a power cut a PDF can sit in queue/<batch>/ without a database row (moved, but not registered yet): register it now.
        Half-copied *.part files are removed."""
        n = 0
        for part in paths.QUEUE.glob("*/*.part"):
            try:
                part.unlink()
            except OSError:
                pass
        known = {r["path"] for r in self.db.all("SELECT path FROM files")}
        for folder in sorted(p for p in paths.QUEUE.iterdir() if p.is_dir()):
            for pdf in sorted(folder.glob("*.pdf")):
                if str(pdf) in known:
                    continue
                try:
                    sha = pdfread.sha256_of(pdf)
                except OSError:
                    continue
                bid, now = folder.name, time.time()
                b = self.db.one("SELECT id, status FROM batches WHERE id=?", (bid,))
                if not b:
                    self.db.insert("batches", id=bid, created=pdf.stat().st_mtime, status="queued", last_added=now)
                elif b["status"] in ("completed", "cancelled"):
                    self.db.update("batches", bid, status="paused", finished=None, pause_reason="a file was found that was not registered: press Resume")
                dup = self.db.one("SELECT id FROM files WHERE sha256=? AND status NOT IN ('skipped', 'duplicate_file')", (sha,))   # a skipped or cancelled copy does not block the same PDF being dropped again
                row = dict(path=str(pdf), name=pdf.name, sha256=sha, size=pdf.stat().st_size, first_seen=now, updated=now, batch_id=bid)
                if dup:
                    self.db.insert("files", status="duplicate_file", reason=f"identical to file #{dup['id']}", **row)
                else:
                    new_id = self.db.insert("files", status="new", **row)
                    if self.db.kv_get("restore_hold") is not None and isinstance(new_id, int):
                        self._hold_set(self._hold_ids() | {new_id})          # found after a restore: it may already be in the ERP
                n += 1
        if n:
            self.db.event("warn", f"{n} PDF(s) in the queue folder were not registered (the PC stopped in between): registered now")
        return n

    # ------------------------------------------------------------------ inbox
    def scan_inbox(self):
        """Every stable PDF in the inbox is moved at once into queue/<batch id>/ and registered. Returns how many new files."""
        n, bid = 0, None
        for p in sorted(paths.INBOX.rglob("*")):
            if p.suffix.lower() != ".pdf" or not p.is_file():
                continue
            if any(d.resolve() in p.resolve().parents for d in (paths.QUEUE, paths.ARCHIVE, paths.DATA, paths.SITE)):
                continue                                     # never pick up the program's own folders, whatever the inbox is set to
            if time.time() - p.stat().st_mtime < 2:          # still being copied
                continue
            try:
                sha = pdfread.sha256_of(p)
            except OSError:
                continue
            now = time.time()
            bid = bid or self._batch_for_new_file(now)
            made = self._split_batch_pdf(p, sha, bid, now)
            if made is not None:                             # one PDF held several orders: each is now its own file in the queue
                n += made
                self.db.update("batches", bid, last_added=now)
                continue
            dest = paths.QUEUE / bid / p.name
            k = 2
            while dest.exists():
                dest = dest.with_name(f"{p.stem}_{k}{p.suffix}")
                k += 1
            if str(p) in self._undeletable:
                continue                                     # already registered from here; the original could not be removed
            try:
                _safe_move(p, dest)
            except _CopiedButNotRemoved:
                self._undeletable.add(str(p))                # the copy in the queue is complete: register it, leave the original alone
                self.db.event("warn", f"{p.name}: copied to the queue, but the original in the inbox could not be removed (open in another program?). "
                                      "Delete it by hand when closed.")
            except OSError:                                  # locked by another program, disk problem: try again at the next scan
                continue
            dup = self.db.one("SELECT id FROM files WHERE sha256=? AND status NOT IN ('skipped', 'duplicate_file')", (sha,))   # a skipped or cancelled copy does not block the same PDF being dropped again
            row = dict(path=str(dest), name=p.name, sha256=sha, size=dest.stat().st_size, first_seen=now, updated=now, batch_id=bid)
            if dup:
                self.db.insert("files", status="duplicate_file", reason=f"identical to file #{dup['id']}", **row)
            else:
                self.db.insert("files", status="new", **row)
                n += 1
            self.db.update("batches", bid, last_added=now)
        return n

    def _split_batch_pdf(self, p, sha, bid, now):
        """A PDF holding several orders is cut into one PDF per order (named <name>-<PO>.pdf) in the queue, and the original is kept in
        archive/split. -> number of files made, or None when it is a normal single-order PDF (or could not be cut safely: then it stays whole)."""
        if not settings.load().get("builtin_readers", True):
            return None
        made_paths = []
        try:
            if not pdfread.may_hold_several(p):              # nothing is read before Start: only a text PDF of several pages is looked at
                return None
            plan = readers.split_plan(pdfread.load_doc(p, sha))
            if not plan:
                return None
            outs = []
            for po, a, b in plan:
                out = paths.QUEUE / bid / f"{p.stem}-{po}.pdf"
                k = 2
                while out.exists() or out in outs:
                    out = out.with_name(f"{p.stem}-{po}_{k}.pdf")
                    k += 1
                outs.append(out)
            readers.write_parts(p, plan, outs)
            made_paths = outs
            keep = paths.ARCHIVE / "split"
            keep.mkdir(parents=True, exist_ok=True)
            _safe_move(p, keep / f"{int(now)}-{p.name}")
        except Exception as e:                               # anything unexpected: undo, and let the file go through whole (the reader will flag it)
            for q in made_paths:
                q.unlink(missing_ok=True)
            if made_paths:
                self.db.event("warn", f"{p.name}: could not be split into orders ({type(e).__name__}: {e}); left whole")
            return None
        made = 0
        for (po, a, b), out in zip(plan, made_paths):
            psha = pdfread.sha256_of(out)
            dup = self.db.one("SELECT id FROM files WHERE sha256=? AND status NOT IN ('skipped', 'duplicate_file')", (psha,))
            row = dict(path=str(out), name=out.name, sha256=psha, size=out.stat().st_size, first_seen=now, updated=now, batch_id=bid)
            if dup:
                self.db.insert("files", status="duplicate_file", reason=f"identical to file #{dup['id']}", **row)
            else:
                self.db.insert("files", status="new", **row)
                made += 1
        self.db.event("info", f"{p.name}: held {len(plan)} orders, cut into one file per order ({', '.join(po for po, _, _ in plan)}); the original is in archive/split")
        return made

    # ------------------------------------------------------------------ analysis
    def analyze_pending(self, limit=1, started_only=False):
        """Read new files. started_only (the background loop): only the files of a batch a person has STARTED are read, so nothing reaches
        Needs you (or Claude) before the person presses Start."""
        did = 0
        q = ("SELECT f.id FROM files f LEFT JOIN batches b ON b.id=f.batch_id WHERE f.status='new' AND COALESCE(f.reason,'')<>? AND (f.batch_id IS NULL OR b.status='running') ORDER BY f.id LIMIT ?"
             if started_only else "SELECT id FROM files WHERE status='new' AND COALESCE(reason,'')<>? ORDER BY id LIMIT ?")
        for f in self.db.all(q, (CHECKING, limit)):
            with self.work:
                self.analyze_file(f["id"])
            did += 1
        return did

    def _load(self, f):
        return pdfread.load_doc(f["path"], f["sha256"])

    def analyze_file(self, fid):
        try:
            self._analyze_file(fid)
        except Exception:                      # without this the same file would be read again every second, for ever
            self.db.set_file(fid, "error", reason="The program could not process this PDF. Press Read again; if it happens again, enter it in "
                             "the ERP yourself and press Skip this file.")
            self.db.event("error", traceback.format_exc()[-700:], fid)

    def _analyze_file(self, fid):
        f = self.db.one("SELECT * FROM files WHERE id=?", (fid,))
        if not f or f["status"] != "new":
            return
        try:
            doc = self._load(f)
        except pdfread.PdfError as e:
            self.db.set_file(fid, "error", reason=f"This PDF could not be read: {e}. Open it: if it is fine, press Read again; if not, press Skip this file.")
            self.db.event("error", f"{f['name']}: {e}", fid)
            return
        except Exception as e:
            self.db.set_file(fid, "error", reason="This PDF could not be read. Open it: if it is fine, press Read again; if not, press Skip this file.")
            self.db.event("error", traceback.format_exc()[-600:], fid)
            return
        cfg = settings.load()
        built = readers.try_read(doc) if cfg.get("builtin_readers", True) else None
        if built:                                           # a layout the program reads by fixed code: no model, no guessing
            fmt, ex = built
            self.db.set_file(fid, source_type=doc.source_type, pages=len(doc.pages), match_score=1.0)
            self._extract_and_route(fid, doc, fmt, 1.0, ex=ex)
            return
        best, score = fingerprint.best_match(doc, recipe.load_formats())
        self.db.set_file(fid, source_type=doc.source_type, pages=len(doc.pages), match_score=round(score, 3))
        sure = bool(best) and score >= cfg["match_auto"]
        if sure and V.worst(V.validate(X.extract(doc, best, cfg["ocr"]["conf_min"]))) != "structural":
            self._extract_and_route(fid, doc, best, score)
            return
        proven = self._proven(doc, cfg)                # a saved format that demonstrably reads this file: no need to ask Claude
        if proven:
            fmt, s = proven
            self.db.set_file(fid, match_score=round(s, 3))
            self._extract_and_route(fid, doc, fmt, s)
        elif sure:
            self._extract_and_route(fid, doc, best, score)
        else:
            self._to_cluster(fid, doc, best, score)

    def _proven(self, doc, cfg):
        """(format, score) of the saved format that reads this file completely and correctly: its identity words are there, every check
        passes and a total printed on the PDF confirms the figures. Two formats that read it differently prove nothing."""
        found = []
        for r in recipe.load_formats():
            score = fingerprint.match_score(doc, r, moved=True)
            if score < cfg["match_one_agent"]:
                continue
            ex = X.extract(doc, r, cfg["ocr"]["conf_min"])
            totals = ex.get("totals") or {}
            if ex.get("lines") and (totals.get("total_qty") is not None or totals.get("total_amount") is not None) and not V.validate(ex):
                same = json.dumps([ex["header"], [{k: v for k, v in L.items() if not k.startswith("_")} for L in ex["lines"]]],
                                  sort_keys=True, default=str)
                found.append((score, r.version, r.format_id, r, same))
        if not found or len({f[4] for f in found}) > 1:
            return None
        best = max(found, key=lambda f: f[:3])
        return best[3], best[0]

    def _stats(self, format_id):
        r = self.db.one("SELECT * FROM format_stats WHERE format_id=?", (format_id,))
        if not r:
            self.db.insert("format_stats", format_id=format_id, review_remaining=settings.load()["review_first_n"])
            r = self.db.one("SELECT * FROM format_stats WHERE format_id=?", (format_id,))
        r = dict(r)
        r["review_remaining"] = min(r["review_remaining"] or 0, settings.load()["review_first_n"])        # lowering the setting takes effect at once
        return r

    def _learn(self, fid):
        f = self.db.one("SELECT format_id, extracted_json FROM files WHERE id=?", (fid,))
        if f and f["format_id"] and f["extracted_json"]:
            rules.learn(self.db, f["format_id"], fid, json.loads(f["extracted_json"]))

    def _queued_first_reviews(self, format_id, fid):
        """Files of this format already waiting for their 'first files' check count against the quota, so 50 files read at once do not all need checking."""
        return self.db.one("SELECT COUNT(*) n FROM files WHERE format_id=? AND status='needs_review' AND id<>? AND reason LIKE ?",
                           (format_id, fid, FIRST_REVIEW + "%"))["n"]

    def _extract_and_route(self, fid, doc, fmt, score, reviewed=False, ex=None):
        cfg = settings.load()
        if ex is None:
            ex = X.extract(doc, fmt, cfg["ocr"]["conf_min"])
        elif fmt.format_id == readers.PO_SHEET_ID:
            for field, value, rid in learn.apply_rules(self.db, ex):          # rules a person approved fill in what the sheet cannot say
                self.db.event("info", f"{learn.FIELDS[field]} set to \"{value}\" by learned rule #{rid}", fid)
            readers.pack_warning(ex)
        patch = self.db.kv_get(f"autofix_patch:{fid}")
        if patch:                                                  # what Claude read from this PDF (every value was found on the page)
            ex = autofix.apply(ex, patch)
            self.db.event("info", "Claude filled in from the PDF: " + "; ".join(ex["autofixed"]), fid)
        probs = V.validate(ex, db=self.db, file_id=fid, format_id=fmt.format_id)
        verdict = V.worst(probs)
        merr = None if verdict == "structural" else self._mapping_error(fid, ex)
        st = self._stats(fmt.format_id)
        base = dict(format_id=fmt.format_id, buyer=fmt.buyer, match_score=round(score, 3), cluster_id=None,
                    extracted_json=json.dumps(ex), problems_json=json.dumps(probs))
        if self._wants_fix(fid, probs, merr, fmt.format_id):
            self.db.kv_set(f"autofix:{fid}", "pending")
            self.db.set_file(fid, "new", reason=CHECKING, **base)       # the prep loop asks Claude (outside the lock) and reads the file again
            return
        if verdict == "structural":
            self.db.update("format_stats", fmt.format_id, key="format_id", failed=st["failed"] + 1)
            why = labels.humanize("; ".join(p["msg"] for p in probs if p["kind"] == "structural"))[:300]
            builtin = fmt.format_id == readers.PO_SHEET_ID
            self.db.set_file(fid, "needs_review", reason=f"This order could not be read completely: {why}. Open the PDF, type the missing values "
                             "in the form and press Approve.", **base)
            if builtin:                                           # Claude writes a format for this sheet; a person checks it (or enters the order by hand)
                self._to_cluster(fid, doc, None, 0.0, why=f"the built-in reader could not read it completely: {why}")
            else:                                                 # a saved format failed: Claude repairs it
                self._to_cluster(fid, doc, fmt, 1.0, repair=[p["msg"] for p in probs if p["kind"] == "structural"])
        elif verdict == "review" or merr:
            self.db.set_file(fid, "needs_review", reason=self._ask_reason(fid, probs, merr), **base)
        elif not reviewed and st["review_remaining"] - self._queued_first_reviews(fmt.format_id, fid) > 0:
            self.db.set_file(fid, "needs_review", reason=f"{FIRST_REVIEW}: the first {settings.load()['review_first_n']} files are checked by a person "
                             f"({st['review_remaining']} left for this format). Compare the values with the PDF and press Approve.", **base)
        else:
            self.db.set_file(fid, "ready", reason=None, **base)
            self.db.update("format_stats", fmt.format_id, key="format_id", auto_ok=st["auto_ok"] + 1)

    # ------------------------------------------------------------------ Claude reads doubtful values from the PDF
    def _forget_autofix(self, fid):
        """The file is read afresh: Claude may look again, and an old correction is never laid over a new reading."""
        self.db.run("DELETE FROM kv WHERE k IN (?,?)", (f"autofix:{fid}", f"autofix_patch:{fid}"))

    def _mapping_error(self, fid, ex):
        """What the ERP mapping would refuse for this order (found now, while the file is read, instead of when its turn to be typed comes)."""
        try:
            mcfg = mapping.load()
            if not mcfg:
                return None
            f = self.db.one("SELECT path FROM files WHERE id=?", (fid,))
            top, hashes = "", ()
            try:
                top, hashes = mapping.page_info(f["path"])
            except Exception:
                pass
            h, l = json.loads(json.dumps(ex["header"])), json.loads(json.dumps(ex["lines"]))
            mapping.apply(h, l, mcfg, top, hashes)
        except mapping.MappingError as e:
            return str(e)
        except Exception:
            return None
        return None

    @staticmethod
    def _claude_could_fix(probs, merr):
        """Is there anything wrong that Claude is allowed to change? (An Order Unit or a "type it in the ERP" case is for a person.)"""
        for p in probs:
            if p["kind"] not in ("data", "structural"):
                continue
            path = str(p.get("path") or "")
            m = re.match(r"(header|lines)(?:\[\d+\])?\.(\w+)", path)
            if not m or (m.group(1) == "header" and m.group(2) in autofix.HEADER_OK) \
                    or (m.group(1) == "lines" and m.group(2) in autofix.LINE_OK | {"sizes"}):
                return True
        return bool(merr) and "Skip this file" not in merr and "Order Unit" not in merr

    @staticmethod
    def _fix_sig(probs, merr):
        parts = {p["kind"] + ":" + re.sub(r"\[\d+\]", "", str(p.get("path") or "")) for p in probs}
        return "|".join(sorted(parts | ({"mapping:" + re.sub(r"\d+", "9", merr)[:80]} if merr else set())))

    def _wants_fix(self, fid, probs, merr, format_id=None):
        cfg = settings.load()
        return bool(cfg.get("autofix", True) and self.db.kv_get(f"autofix:{fid}") is None
                    and self._claude_could_fix(probs, merr)
                    and (self.db.kv_get(f"autofix_useless:{format_id}") or {}).get(self._fix_sig(probs, merr), 0) < 2)

    def _ask_reason(self, fid, probs, merr):
        bits = [labels.humanize(p["msg"]) for p in probs] + ([labels.humanize(merr)] if merr else [])
        tried = self.db.kv_get(f"autofix:{fid}") in ("done", "skipped")
        head = "Claude looked at the PDF and could not settle this: " if tried else "Please check: "
        todo = SKIP_IF_THERE if any(p["kind"] == "duplicate" for p in probs) else "Open the PDF, type the right value in the form and press Approve."
        return (head + "; ".join(bits))[:420] + ". " + todo

    def process_autofix(self):
        """Files waiting for Claude's check: ask (no lock held, so the screen stays responsive), verify, then read the file again."""
        if time.time() < self._fix_wait:
            return False
        row = self.db.one("SELECT f.* FROM files f LEFT JOIN batches b ON b.id=f.batch_id WHERE f.status='new' AND f.reason=? "
                          "AND (f.batch_id IS NULL OR b.status='running') ORDER BY f.id LIMIT 1", (CHECKING,))
        if not row:
            return False
        fid, patch, state = row["id"], None, "done"
        try:
            doc = self._load(row)
            ex = json.loads(row["extracted_json"])
            probs = json.loads(row["problems_json"] or "[]")
            merr = self._mapping_error(fid, ex)
            wrong = [labels.humanize(p["msg"]) for p in probs] + ([labels.humanize(merr)] if merr else [])
            reply = self.fixer(self.db, autofix.SYSTEM, autofix.prompt_for(doc, ex, wrong), autofix.SCHEMA)
            good, bad = autofix.verified(doc, ex, reply.get("fixes"))
            if bad:
                self.db.event("info", "Claude's answer was partly refused (not on the page): " + "; ".join(bad)[:300], fid)
            if good:
                after = autofix.apply(ex, good)
                p2 = V.validate(after, db=self.db, file_id=fid)
                m2 = self._mapping_error(fid, after)
                before_n, after_n = len(probs) + (1 if merr else 0), len(p2) + (1 if m2 else 0)
                if (V.worst(p2) != "structural" or V.worst(probs) == "structural") and after_n < before_n:
                    patch = good
                else:
                    self.db.event("info", "Claude's corrections did not make the order better, so they were not used", fid)
        except claude_cli.ClaudeCapped as e:                 # only a pause: the file waits, a person is not asked before Claude has tried
            self._fix_wait = max(e.retry_after or 0, time.time() + 60)      # never at once: the prep loop must sleep meanwhile
            self.db.event("warn", f"Claude: {e}; the doubtful values are checked later", fid)
            return False
        except (claude_cli.ClaudeUnavailable, claude_cli.ClaudeError) as e:
            state = "skipped"
            self.db.event("warn", f"Claude could not check the values ({e}): a person will", fid)
        except Exception as e:
            state = "skipped"
            self.db.event("warn", f"checking the values failed: {type(e).__name__}: {e}", fid)
        with self.work:
            cur = self.db.one("SELECT status, reason FROM files WHERE id=?", (fid,))
            if not cur or cur["status"] != "new" or cur["reason"] != CHECKING:
                return True                                   # cancelled or changed while Claude was answering: leave it alone
            self.db.kv_set(f"autofix:{fid}", state)
            if state == "done":                              # Claude answered: remember whether it helped with this kind of problem
                useless = self.db.kv_get(f"autofix_useless:{row['format_id']}") or {}
                sig = self._fix_sig(probs, merr)
                useless[sig] = 0 if patch else useless.get(sig, 0) + 1
                self.db.kv_set(f"autofix_useless:{row['format_id']}", useless)
            self.db.kv_set(f"autofix_patch:{fid}", patch)
            self.db.set_file(fid, "new", reason=None)
            self.analyze_file(fid)
        return True

    # ------------------------------------------------------------------ clusters and proposals
    def _assign_cluster(self, doc):
        cfg = settings.load()
        toks = fingerprint.token_set(doc)
        best, best_s = None, 0.0
        for c in self.db.all("SELECT * FROM clusters WHERE source_type=?", (doc.source_type,)):
            counts = json.loads(c["token_counts"])
            tpl = fingerprint.template_tokens(counts, c["n"])
            sim = fingerprint.jaccard(toks, tpl) if c["n"] < 2 else (len(toks & tpl) / len(tpl) if tpl else 0.0)
            if sim > best_s:
                best, best_s = c, sim
        if best is not None and best_s >= cfg["cluster_jaccard"]:
            counts = json.loads(best["token_counts"])
            for t in toks:
                counts[t] = counts.get(t, 0) + 1
            self.db.update("clusters", best["id"], n=best["n"] + 1, token_counts=json.dumps(counts))
            return best["id"]
        return self.db.insert("clusters", source_type=doc.source_type, n=1, token_counts=json.dumps({t: 1 for t in toks}), created=time.time())

    def _to_cluster(self, fid, doc, best, score, repair=None, why=None):
        cfg = settings.load()
        cid = self._assign_cluster(doc)
        if repair:
            kind, agents, base = "repair", 1, best.format_id
        elif best is not None and score >= cfg["match_one_agent"]:
            kind, agents, base = "variant", 1, best.format_id
        else:
            kind, agents, base = "new", 1, None                       # one agent (the sonnet / medium of the settings) for every format
        why = why or {"new": "unknown format (not seen before)", "variant": f"looks like '{base}' but only {score:.0%} match",
                      "repair": f"saved format '{base}' failed on this document"}[kind]
        mode = self.db.kv_get(f"cluster_mode:{cid}")
        if mode == "tried":                                            # the program already failed to learn this layout twice: enter by hand
            self.db.set_file(fid, cluster_id=cid)
            return self._make_manual(fid)
        if mode in ("manual", "studying") and not repair:
            self.db.set_file(fid, "needs_format", reason="waiting: the program is learning this layout from the first order a person entered by hand",
                             cluster_id=cid)
            return
        if not repair:
            self.db.set_file(fid, "needs_format", reason=why, cluster_id=cid)
        else:
            self.db.set_file(fid, cluster_id=cid)
        cl = self.db.one("SELECT blocked FROM clusters WHERE id=?", (cid,))
        has = self.db.one(f"SELECT id FROM proposals WHERE cluster_id=? AND status IN ({','.join('?' * len(ACTIVE_PROPOSAL))})",
                          (cid, *ACTIVE_PROPOSAL))
        if not has and not cl["blocked"]:
            now = time.time()
            self.db.insert("proposals", cluster_id=cid, kind=kind, base_format=base, agents_needed=agents, status="waiting",
                           sample_file_id=fid, problems_json=json.dumps(repair or []), created=now, updated=now)
            self.db.event("info", f"new format request #{cid}: {why} ({agents} agent{'s' if agents > 1 else ''})", fid)

    def process_proposals(self):
        now = time.time()
        p = self.db.one("SELECT * FROM proposals WHERE status='waiting' AND (retry_after IS NULL OR retry_after<=?) ORDER BY id LIMIT 1", (now,))
        if not p:
            return False
        try:
            self._run_proposal(p["id"])
        except Exception as e:                 # without this it would be tried again every second, or stay "working" for ever
            self.db.update("proposals", p["id"], status="needs_paste", error=f"the program could not prepare this request ({type(e).__name__})",
                           updated=time.time())
            self.db.event("error", traceback.format_exc()[-700:], p["sample_file_id"])
        return True

    def _run_proposal(self, pid):
        p = self.db.one("SELECT * FROM proposals WHERE id=?", (pid,))
        if not p or p["status"] != "waiting":
            return
        sample = self.db.one("SELECT * FROM files WHERE id=?", (p["sample_file_id"],))
        doc = self._load(sample)
        base = recipe.get_format(p["base_format"]) if p["base_format"] else None
        system, prompt = claude_cli.build_request(p["kind"], doc, existing=base, problems=json.loads(p["problems_json"] or "[]"),
                                                   answer=self.db.kv_get(f"study_key:{pid}") if p["kind"] == "study" else None)
        if p["kind"] in ("new", "study") and not p["draft_a"] and settings.load().get("local_draft", True):
            d = localdraft.draft(doc)
            if d:                          # plainly laid out: no Claude call, no tokens. The draft was already proved on the sample.
                with self.work:
                    if not self._still(pid, "waiting"):
                        return
                    self.db.update("proposals", pid, draft_a=json.dumps(d.model_dump()), draft_b=None, agents_needed=1, status="running", error=None, updated=time.time())
                    self.evaluate_proposal(pid)
                row = self.db.one("SELECT report_json, status FROM proposals WHERE id=?", (pid,))
                rep = json.loads(row["report_json"] or "{}")
                rep["local"] = True
                self.db.update("proposals", pid, report_json=json.dumps(rep))
                self.db.event("info", f"format request {pid}: drafted by the built-in reader (Claude not used)")
                return
        slots = ["draft_a", "draft_b"][:p["agents_needed"]]
        with self.work:
            if not self._still(pid, "waiting"):
                return
            self.db.update("proposals", pid, status="running")
        for slot in slots:
            if self.db.one("SELECT * FROM proposals WHERE id=?", (pid,))[slot]:
                continue
            try:
                draft = self.claude_runner(self.db, system, prompt, kind=p["kind"], proposal_id=pid)
                if not self._still(pid, "running"):          # a person decided while Claude was writing
                    return
            except claude_cli.ClaudeCapped as e:
                if not self._still(pid, "running"):
                    return
                self.db.update("proposals", pid, status="waiting", retry_after=max(e.retry_after or 0, time.time() + 60), error=str(e), updated=time.time())
                self.db.event("warn", f"Claude: {e}; will retry later")
                return
            except claude_cli.ClaudeUnavailable as e:
                if not self._still(pid, "running"):
                    return
                self.db.update("proposals", pid, status="needs_paste", error=str(e), updated=time.time())
                self.db.event("warn", f"Claude not usable ({e}): try again, or enter the order by hand")
                return
            except claude_cli.ClaudeError as e:
                if not self._still(pid, "running"):
                    return
                att = p["attempts"] + 1
                p["attempts"] = att
                self.db.update("proposals", pid, attempts=att, error=str(e), updated=time.time(),
                               status="waiting" if att < 3 else "needs_paste", retry_after=time.time() + 30)
                self.db.event("warn", f"Claude call failed (attempt {att}): {e}")
                return
            self.db.update("proposals", pid, **{slot: json.dumps(draft.model_dump())})
        with self.work:
            if self._still(pid, "running"):
                self.evaluate_proposal(pid)

    def _still(self, pid, status):
        return bool(self.db.one("SELECT 1 FROM proposals WHERE id=? AND status=?", (pid, status)))

    def try_again(self, pid):
        """'Try Claude again' after it could not be used (not signed in, repeated failures)."""
        if not self._still(pid, "needs_paste"):
            raise ValueError("this request is not waiting for Claude")
        self.db.kv_set("claude_blocked_until", None)
        self.db.update("proposals", pid, status="waiting", attempts=0, retry_after=None, error=None, updated=time.time())

    def evaluate_proposal(self, pid):
        """Run the draft on the sample PDF, check it, and put it in front of a person."""
        p = self.db.one("SELECT * FROM proposals WHERE id=?", (pid,))
        sample = self.db.one("SELECT * FROM files WHERE id=?", (p["sample_file_id"],))
        doc = self._load(sample)
        cfg = settings.load()
        out, report = {}, {"problems": {}}
        for slot, col in (("a", "draft_a"), ("b", "draft_b")):
            if not p[col]:
                continue
            d = recipe.RecipeDraft.model_validate_json(p[col])
            r = recipe.Recipe(**d.model_dump(), format_id="proposal", source_type=doc.source_type)
            ex = X.extract(doc, r, cfg["ocr"]["conf_min"])
            out[slot] = ex
            report["problems"][slot] = [pr["msg"] for pr in V.validate(ex, db=self.db, file_id=sample["id"])]
        have = len(out)
        if p["kind"] == "study" and "a" in out:
            report["key_diffs"] = self._key_diffs(out["a"], self.db.kv_get(f"study_key:{pid}") or {"header": {}, "lines": []})
        status = "awaiting_approval" if have >= p["agents_needed"] else "needs_paste"
        self.db.update("proposals", pid, status=status, values_a=json.dumps(out.get("a")) if "a" in out else None,
                       values_b=json.dumps(out.get("b")) if "b" in out else None, report_json=json.dumps(report), error=None, updated=time.time())
        self.db.event("info", f"format request {pid} is ready for approval" if status == "awaiting_approval" else f"format request {pid}: Claude gave no usable format")
        if p["kind"] == "study" and status == "awaiting_approval" and not report.get("key_diffs"):
            d = recipe.RecipeDraft.model_validate_json(p["draft_a"])               # it reproduces what a person typed on this very order: that is the proof
            try:
                fid = self.approve_proposal(pid, "a", d.buyer or out["a"]["header"].get("buyer") or "Unknown")
                self.db.event("info", f"format {fid} reproduces the order that was entered by hand: it is used for similar orders (the first {cfg['review_first_n']} are still checked by a person)")
            except Exception as e:
                self.db.event("warn", f"format request {pid} could not be approved automatically: {e}")
        elif status == "awaiting_approval" and p["kind"] != "study":
            self._approve_if_clean(p, report, out)

    def _approve_if_clean(self, p, report, out):
        """A format Claude (or the built-in reader) wrote is used without asking when there is nothing to guide: it reads the sample with
        no problem at all, names the buyer, and the figures are confirmed by a printed total or by Claude's check of the first order
        before it is saved. Anything missing or doubtful goes to a person, as does a second repair of the same layout."""
        cfg = settings.load()
        if not cfg.get("auto_approve_formats", True):
            return
        d = recipe.RecipeDraft.model_validate_json(p["draft_a"])
        ex = out.get("a") or {}
        buyer = (d.buyer or "").strip()
        if not buyer or "[x]" in buyer.lower():
            buyer = str(ex.get("header", {}).get("buyer") or "").strip()
        totals = ex.get("totals") or {}
        confirmed = totals.get("total_qty") is not None or totals.get("total_amount") is not None or cfg.get("first_entry_check", True)
        clean = not any(report["problems"].values())
        if "b" in out:                                        # two drafts: they must read the same
            clean = clean and (ex.get("header"), ex.get("lines")) == (out["b"].get("header"), out["b"].get("lines"))
        if not (buyer and ex.get("lines") and clean and confirmed):
            return
        if p["kind"] == "repair" and not self._first_time(f"auto_repair:{p['cluster_id']}"):
            return
        try:
            fid = self.approve_proposal(p["id"], "a", buyer)
            self.db.event("info", f"format {fid} ({buyer}) read its sample without any problem: approved automatically. It can be removed "
                          "on the Buyer formats page")
        except Exception as e:
            self.db.event("warn", f"format request {p['id']} could not be approved automatically: {e}")

    def approve_proposal(self, pid, choice, buyer, sizes=None):
        with self.work:
            p = self.db.one("SELECT * FROM proposals WHERE id=?", (pid,))
            if not p or p["status"] != "awaiting_approval":
                raise ValueError("this format request is not waiting for approval")
            col = "draft_a" if choice == "a" else "draft_b"
            if not p[col]:
                raise ValueError("that agent has no recipe")
            buyer = (buyer or "").strip()
            if not buyer:
                raise ValueError("the buyer / company name is required")
            sample = self.db.one("SELECT * FROM files WHERE id=?", (p["sample_file_id"],))
            doc = self._load(sample)
            d = recipe.RecipeDraft.model_validate_json(p[col])
            tmp = recipe.Recipe(**d.model_dump(), format_id="proposal", source_type=doc.source_type)
            # size names come from the person's confirmation (an OCR misread such as "Ss" must not be learned as a size)
            if sizes is None:
                sizes = X.size_names(X.extract(doc, tmp, settings.load()["ocr"]["conf_min"]))
            sizes = [s.strip() for s in sizes if s and s.strip()]
            r = recipe.approve_draft(d, buyer, doc.source_type, sample["sha256"], known_sizes=sizes)
            self.db.insert("format_stats", format_id=r.format_id, review_remaining=settings.load()["review_first_n"])
            self.db.update("proposals", pid, status="approved", updated=time.time())
            self.db.event("info", f"format approved: {r.format_id} ({r.buyer})")
            old = recipe.get_format(p["base_format"]) if p["kind"] == "repair" and p["base_format"] else None
            if old and old.format_id != r.format_id:
                old.retired = True
                recipe.save_format(old)
                self.db.event("info", f"format {old.format_id} is replaced by {r.format_id}")
            if p["kind"] == "study":                          # the sample was entered by hand (and perhaps entered already): leave it alone, read the waiting ones
                self.db.kv_set(f"cluster_mode:{p['cluster_id']}", None)
                self.db.update("clusters", p["cluster_id"], blocked=0)
                self.db.run("UPDATE files SET status='new', reason=NULL WHERE cluster_id=? AND status='needs_format'", (p["cluster_id"],))
                return r.format_id
            if sample["status"] not in ("needs_format", "needs_review", "new") or self._line_state(sample["id"]):
                self.db.run("UPDATE files SET status='new', reason=NULL WHERE cluster_id=? AND status='needs_format'", (p["cluster_id"],))
                return r.format_id                        # skipped, entered or partly saved meanwhile: never queued again
            # the sample file was just checked by a person: it skips the first-files review; the others are re-read
            self.db.run("UPDATE files SET status='new', reason=NULL WHERE cluster_id=? AND status='needs_format' AND id<>?", (p["cluster_id"], sample["id"]))
            self.db.set_file(sample["id"], "new", reason=None)
            self._extract_and_route(sample["id"], doc, r, 1.0, reviewed=True)
            self._learn(sample["id"])
            return r.format_id

    def reject_proposal(self, pid):
        """'This format is wrong': nothing is thrown away. The person enters the first order of this layout by hand on the review screen (not in
        the ERP: the program types it into the ERP from there, and learns the layout from what was typed). Then Claude is asked again, this
        time with the typed values as the answer the new format must reproduce."""
        p = self.db.one("SELECT * FROM proposals WHERE id=?", (pid,))
        cid = p["cluster_id"]
        self.db.update("proposals", pid, status="rejected", updated=time.time())
        self.db.update("clusters", cid, blocked=1)
        tried = p["kind"] == "study"                                   # a format learned from a person's own entry was rejected too
        self.db.kv_set(f"cluster_mode:{cid}", "tried" if tried else "manual")
        waiting = self.db.all("SELECT id FROM files WHERE cluster_id=? AND status='needs_format' ORDER BY id", (cid,))
        sample = p["sample_file_id"] if p["sample_file_id"] in [w["id"] for w in waiting] else (waiting[0]["id"] if waiting else None)
        for w in waiting:
            if tried or w["id"] == sample:
                self._make_manual(w["id"])
            else:
                self.db.set_file(w["id"], reason="waiting: the first order of this layout is entered by hand so the program can learn it")
        self.db.event("info", f"format request {pid} rejected: " + ("all its files are entered by hand" if tried else "the first order is entered by hand, then the program studies it"))

    def _make_manual(self, fid):
        """The file goes to Needs you as a form to fill in by hand (whatever the program managed to read stays in it)."""
        f = self.db.one("SELECT * FROM files WHERE id=?", (fid,))
        ex = json.loads(f["extracted_json"]) if f["extracted_json"] else {}
        fc = settings.erp_fields()
        ex.setdefault("header", {})
        ex.setdefault("lines", [])
        ex.setdefault("totals", {})
        ex.setdefault("warnings", [])
        ex.update(manual=True, table_found=True, line_keys=list(fc.get("line", {})),
                  missing=[k for k in fc.get("header", {}) if k not in ex["header"]])
        if not ex["lines"]:
            ex["lines"] = [{"_page": 1, "sizes": {}}]
        self.db.set_file(fid, "needs_review", reason=MANUAL_HELP, extracted_json=json.dumps(ex), problems_json="[]")

    def _next_by_hand(self, cid):
        """A layout waits for ONE order typed by hand. If that file is gone (skipped, cancelled), the next waiting one takes its place."""
        if self.db.kv_get(f"cluster_mode:{cid}") != "manual":
            return
        for r in self.db.all("SELECT extracted_json FROM files WHERE cluster_id=? AND status='needs_review'", (cid,)):
            if json.loads(r["extracted_json"] or "{}").get("manual"):
                return
        nxt = self.db.one("SELECT id FROM files WHERE cluster_id=? AND status='needs_format' ORDER BY id LIMIT 1", (cid,))
        if nxt:
            self._make_manual(nxt["id"])
        else:                                               # none left: the next new order of this layout starts afresh
            self.db.kv_set(f"cluster_mode:{cid}", None)
            self.db.update("clusters", cid, blocked=0)

    def _study(self, fid, cid, ex):
        """An order of a rejected layout was entered by hand and approved: ask Claude for a format that reproduces exactly what was typed."""
        if self.db.kv_get(f"cluster_mode:{cid}") != "manual":
            return
        key = {"header": {k: v for k, v in ex["header"].items() if v not in (None, "")},
               "lines": [{k: L.get(k) for k in ("style", "colour", "qty", "unit_price", "line_total", "sizes") if L.get(k) not in (None, "", {})} for L in ex["lines"]]}
        now = time.time()
        pid = self.db.insert("proposals", cluster_id=cid, kind="study", base_format=None, agents_needed=1, status="waiting",
                             sample_file_id=fid, problems_json="[]", created=now, updated=now)
        self.db.kv_set(f"study_key:{pid}", key)
        self.db.kv_set(f"cluster_mode:{cid}", "studying")
        self.db.event("info", f"format request #{pid}: Claude studies the order that was entered by hand", fid)

    @staticmethod
    def _key_diffs(ex, key):
        """Where a format's reading differs from what a person typed (empty list = the format reproduces it)."""
        def norm(v):
            t = re.sub(r"\s+", " ", str(v if v is not None else "")).strip().lower()
            try:
                return str(float(t.replace(",", "")))
            except ValueError:
                return t
        out = []
        for k, v in key["header"].items():
            if k not in settings.erp_fields().get("header", {}):
                continue
            if norm(ex["header"].get(k)) != norm(v):
                out.append(f"{k}: typed \"{v}\", format reads \"{ex['header'].get(k) or ''}\"")
        if len(ex["lines"]) != len(key["lines"]):
            out.append(f"lines: typed {len(key['lines'])}, format reads {len(ex['lines'])}")
        else:
            for i, (got, want) in enumerate(zip(ex["lines"], key["lines"]), 1):
                for k, v in want.items():
                    g = got.get(k)
                    if (k == "sizes" and {a: int(b) for a, b in (g or {}).items()} != {a: int(b) for a, b in v.items()}) or (k != "sizes" and norm(g) != norm(v)):
                        out.append(f"line {i} {k}: typed \"{v}\", format reads \"{g}\"")
        return out[:12]

    def ask_again(self, cluster_id):
        self.db.update("clusters", cluster_id, blocked=0)
        f = self.db.one("SELECT * FROM files WHERE cluster_id=? AND status='needs_format' ORDER BY id LIMIT 1", (cluster_id,))
        if not f:
            raise ValueError("no waiting files in that group")
        self.db.set_file(f["id"], "new", reason=None)
        self.db.run("UPDATE files SET status='new', reason=NULL WHERE cluster_id=? AND status='needs_format'", (cluster_id,))

    def ask_all_again(self):
        """A rejected layout stays on hold until someone asks again: pressing 'Look for new files' (or restarting the program) does that."""
        n = 0
        for c in self.db.all("SELECT id FROM clusters WHERE blocked=1"):
            if self.db.kv_get(f"cluster_mode:{c['id']}"):
                continue
            try:
                self.ask_again(c["id"])
                n += 1
            except ValueError:
                self.db.update("clusters", c["id"], blocked=0)
        return n

    def reread_builtin(self, force=False):
        """Files waiting (not yet entered) whose layout a built-in reader knows are read again by that reader: it replaces any earlier,
        model-drafted reading of the same sheet."""
        n = 0
        if settings.load()["review_first_n"] == 0:                      # "check the first files of a format" is switched off: those waiting for it go on
            n += self.db.run("UPDATE files SET status='new', reason=NULL WHERE status='needs_review' AND reason LIKE ? AND NOT EXISTS "
                             "(SELECT 1 FROM events WHERE events.file_id=files.id AND msg LIKE 'approved by a person%')", (FIRST_REVIEW + "%",)).rowcount
        if not settings.load().get("builtin_readers", True):
            return n
        for f in self.db.all("SELECT * FROM files WHERE status IN ('needs_format','needs_review','ready')"):
            try:
                if self.db.one("SELECT id FROM events WHERE file_id=? AND msg LIKE 'approved by a person%' LIMIT 1", (f["id"],)):
                    continue                                       # a person has checked (and maybe corrected) this one: never replace it behind their back
                if json.loads(f["extracted_json"] or "{}").get("manual"):
                    continue                                       # a person is typing this one by hand
                if f["format_id"] == readers.PO_SHEET_ID:          # already read by the built-in reader: again only if that reader has been improved (or a rule changed)
                    if not force and (json.loads(f["extracted_json"] or "{}").get("reader") or 0) >= readers.READER_VERSION:
                        continue
                elif not readers.recognises(self._load(f)):
                    continue
                self._forget_autofix(f["id"])
                self.db.set_file(f["id"], "new", reason=None, format_id=None, cluster_id=None, extracted_json=None, problems_json=None)
                n += 1
            except Exception:
                continue
        return n

    def reanalyze_waiting(self):
        """Saved formats changed (git pull, approval): read waiting files again."""
        for p in self.db.all("SELECT id FROM proposals WHERE status='waiting' AND kind<>'study'"):
            self.db.update("proposals", p["id"], status="cancelled")
        n = self.db.run("UPDATE files SET status='new', reason=NULL WHERE status='needs_format'").rowcount
        return n

    def _prune_and_watch_formats(self):
        sig = tuple(sorted((f.name, f.stat().st_mtime) for f in paths.FORMATS.glob("*.json")))
        if self._fmt_sig is not None and sig != self._fmt_sig:
            if self.reanalyze_waiting():
                self.db.event("info", "saved formats changed: waiting files are being read again")
        self._fmt_sig = sig
        self.db.run("UPDATE proposals SET status='cancelled' WHERE status IN ('waiting','needs_paste','awaiting_approval') AND "
                    "kind<>'study' AND NOT EXISTS (SELECT 1 FROM files WHERE (files.cluster_id=proposals.cluster_id AND files.status IN ('needs_format','new')) "
                    "OR (proposals.kind='repair' AND files.id=proposals.sample_file_id AND files.status='needs_review'))")

    # ------------------------------------------------------------------ review
    def review_file(self, fid, action, values=None, override=False):
        """-> list of remaining problems (empty = done). action: approve | skip."""
        with self.work:
            f = self.db.one("SELECT * FROM files WHERE id=?", (fid,))
            if not f or f["status"] not in (("needs_review", "failed", "rehearsed") + (("error",) if action == "skip" else ())):
                raise ValueError("this file is not waiting for review")
            if action == "skip":
                self.db.set_file(fid, "skipped", reason="skipped by a person")
                self.db.kv_set("stopped_in_a_row", [x for x in self.db.kv_get("stopped_in_a_row") or [] if x != fid])
                if f["cluster_id"]:
                    self._next_by_hand(f["cluster_id"])
                return []
            ex = json.loads(f["extracted_json"])
            edited = False
            if values:
                old_lines = ex["lines"]
                for n, v in self._line_state(fid).items():                       # lines already saved (or maybe saved) in the ERP
                    if n and (n > len(values["lines"]) or n > len(old_lines) or _line_key(values["lines"][n - 1]) != _line_key(old_lines[n - 1])):
                        return [{"kind": "structural", "path": f"lines[{n - 1}]",
                                 "msg": f"line {n} is already (or may already be) saved in the ERP: it cannot be changed, moved or deleted here. "
                                        "Change it in the ERP itself, and edit only the lines after it."}]
                ex["header"].update(values.get("header", {}))
                ex["lines"] = values["lines"]
                ex["low_conf"], ex["warnings"] = [], []      # a person has looked at every value
                edited = True
            probs = V.validate(ex, db=self.db, file_id=fid)
            hard = [p for p in probs if p["kind"] == "structural"]
            soft = [p for p in probs if p["kind"] != "structural"]
            if hard or (soft and not override):
                return probs
            merr = self._mapping_error(fid, ex)           # say it here, on the form, not after the file has bounced back
            if merr:
                return [{"kind": "structural", "path": "mapping", "msg": merr}]
            self.db.set_file(fid, "ready", reason=None, extracted_json=json.dumps(ex), problems_json=json.dumps(probs), edited=int(edited))
            self.db.kv_set(f"stuck:{fid}", None)             # a person has looked: Claude may help again
            self.db.kv_set(f"autos:{fid}", None)
            self.db.kv_set(f"lookups:{fid}", None)
            self.db.kv_set(f"wait_until:{fid}", None)
            if self.db.kv_get(f"check_stopped:{fid}"):
                self.db.kv_set(f"person_checked:{fid}", self.db.kv_get(f"check_stopped:{fid}"))
            self._reopen_batch(f["batch_id"])
            if fid in self._hold_ids():
                self._hold_set(self._hold_ids() - {fid})             # a person has checked this order against the ERP
            self.db.run("DELETE FROM line_commits WHERE file_id=? AND line_no=0 AND state IN ('intent','saved')", (fid,))   # whole-order Save: the person looked in the ERP and chose to enter it again
            pend = self.db.kv_get(f"adopt_pending:{fid}")
            if pend:                                              # "this PO is already in the ERP": the person chose to continue that order
                self.db.kv_set(f"adopt_ok:{fid}", pend)
                self.db.kv_set(f"adopt_pending:{fid}", None)
            self._learn(fid)
            if ex.get("manual") and f["cluster_id"]:
                try:
                    self._study(fid, f["cluster_id"], ex)
                except Exception as e:
                    self.db.event("warn", f"could not start studying the hand-entered order: {type(e).__name__}: {e}", fid)
            try:
                learn.record(self.db, fid, ex)
                self._mine_wanted = True
            except Exception as e:                                # learning must never stop an approval
                self.db.event("warn", f"learning from this approval failed: {type(e).__name__}: {e}", fid)
            if f["format_id"]:
                st = self._stats(f["format_id"])
                self.db.update("format_stats", f["format_id"], key="format_id", reviewed_ok=st["reviewed_ok"] + 1,
                               review_remaining=max(0, st["review_remaining"] - 1))
            self.db.event("info", "approved by a person" + (" (values edited)" if edited else "") + (" (overriding warnings)" if soft else ""), fid)
            return []

    def mine_rules(self):
        """Claude works out rules from what people typed. Run by the prep loop: the Approve button never waits for Claude."""
        if not self._mine_wanted:
            return False
        self._mine_wanted = False
        try:
            if settings.load().get("learn_values", True) and learn.mine(self.db):
                self.db.event("info", "a new rule was learned from what people typed and checked against every example; waiting files are read again")
                with self.work:
                    self.reread_builtin(force=True)
        except Exception as e:                               # learning must never stop anything
            self.db.event("warn", f"learning from an approval failed: {type(e).__name__}: {e}")
        return True

    def _reopen_batch(self, bid):
        """A file of a finished or cancelled batch is wanted again: the batch goes back to waiting, so Start picks it up (never a dead end)."""
        self.db.run("UPDATE batches SET status='queued', finished=NULL, pause_reason='files were reopened: press Start' "
                    "WHERE id=? AND status IN ('completed','cancelled')", (bid,))

    def retry_file(self, fid):
        """'Read again': for a file that failed, could not be read, or was skipped."""
        with self.work:
            f = self.db.one("SELECT * FROM files WHERE id=?", (fid,))
            if not f or f["status"] not in ("failed", "error", "skipped"):
                raise ValueError("only failed, unreadable or skipped files can be read again")
            self._forget_autofix(fid)
            self.db.set_file(fid, "new", reason=None)
            self._reopen_batch(f["batch_id"])

    # ------------------------------------------------------------------ buyer formats
    def _format(self, format_id):
        r = next((x for x in recipe.load_formats(include_retired=True) if x.format_id == format_id), None)
        if not r:                                            # only an id of a saved format ever becomes a file name
            raise ValueError("no such buyer format")
        return r

    def retire_format(self, format_id, retired=True):
        """Remove (or restore) a buyer format. Files waiting that were read by a removed format are read again: it is not trusted any more."""
        with self.work:
            r = self._format(format_id)
            r.retired = bool(retired)
            recipe.save_format(r)
            if r.retired:
                self._read_again_without(format_id)
            self.db.event("info", f"format {format_id} {'removed' if r.retired else 'restored'}")

    def delete_format(self, format_id):
        """Delete a REMOVED format for good (only a person does this). The history of entered orders stays."""
        with self.work:
            r = self._format(format_id)
            if not r.retired:
                raise ValueError("remove the buyer format first, then delete it for good")
            self._read_again_without(format_id)
            (paths.FORMATS / f"{r.format_id}.json").unlink()
            self.db.run("DELETE FROM format_stats WHERE format_id=?", (format_id,))
            self.db.run("DELETE FROM field_sigs WHERE format_id=?", (format_id,))
            self.db.run("DELETE FROM kv WHERE k=?", (f"first_entry:{format_id}",))
            self.db.event("warn", f"format {format_id} ({r.buyer}) was deleted for good by a person")

    def _read_again_without(self, format_id):
        for f in self.db.all("SELECT id, extracted_json FROM files WHERE format_id=? AND status IN ('needs_review','ready') AND NOT EXISTS "
                             "(SELECT 1 FROM events WHERE events.file_id=files.id AND msg LIKE 'approved by a person%')", (format_id,)):
            if json.loads(f["extracted_json"] or "{}").get("manual") or self._line_state(f["id"]):
                continue                                     # typed by a person, or partly in the ERP already: left as it is
            self._forget_autofix(f["id"])
            self.db.set_file(f["id"], "new", reason=None, format_id=None, cluster_id=None, extracted_json=None, problems_json=None)

    def requeue_rehearsed(self):
        """After the person switches to LIVE: rehearsed files are entered for real."""
        ids = [r["batch_id"] for r in self.db.all("SELECT DISTINCT batch_id FROM files WHERE status='rehearsed'")]
        n = self.db.run("UPDATE files SET status='ready' WHERE status='rehearsed'").rowcount
        for bid in ids:        # a batch that only finished in practice must be started again, by a person, to enter for real
            self.db.run("UPDATE batches SET status='queued', finished=NULL, pause_reason='practice run done: waiting to be entered for real' "
                        "WHERE id=? AND status='completed'", (bid,))
        return n

    # ------------------------------------------------------------------ entry
    def _pause(self, why, level="error"):
        self.last_error = why
        self.db.run("UPDATE batches SET status='paused', pause_reason=? WHERE status='running'", (str(why)[:300],))
        self.db.event(level, f"queue PAUSED: {why}")

    def _drop_adapter(self):
        try:
            if self.adapter:
                self.adapter.close()
        finally:
            self.adapter = None

    def _open_adapter(self):
        """The ERP adapter, started (window open and signed in). A half-started one is thrown away."""
        if self.adapter is not None and self.reload_steps and hasattr(self.adapter, "reload"):
            self.adapter.reload()
        self.reload_steps = False
        if self.adapter is None:
            a = self.adapter_factory()
            def need_login(on, why=None):
                self.login_wait, self.login_message = on, why if on else None
                if on and why:
                    self.db.event("warn", why)
            a.on_need_login = need_login
            try:
                a.start()
            except Exception:
                try:
                    a.close()
                finally:
                    self.login_wait = False
                raise
            self.adapter = a
        return self.adapter

    def _window_closed(self, fid=None):
        """A person closed the ERP window and nothing of the open order was saved: not an error. The order stays Ready, the batch waits."""
        self._drop_adapter()
        self.db.event("info", "the ERP window was closed before Save: this order will be typed again", fid)
        self._pause(WINDOW_CLOSED + ". Nothing was saved for the order that was open. Press Open ERP and continue.", level="info")
        self.last_error = None

    # ------------------------------------------------------------------ protection against half-saved orders
    def _line_state(self, fid):
        return {r["line_no"]: r["state"] for r in self.db.all("SELECT line_no, state FROM line_commits WHERE file_id=?", (fid,))}

    def _line_hook(self, fid):
        def put(n, state):
            self.db.run("INSERT INTO line_commits(file_id, line_no, state, ts) VALUES(?,?,?,?) "
                        "ON CONFLICT(file_id, line_no) DO UPDATE SET state=excluded.state, ts=excluded.ts", (fid, n, state, time.time()))

        def hook(state, n, stage=None, info=None):
            if state == "ref":                                    # the ERP's own order number, written down the moment it is read
                self.db.kv_set(f"order_ref:{fid}", info)
                return
            if stage:                                             # one step of a multi-step save: "style=saved;shipment=intent"
                cur = self._line_state(fid).get(n)
                toks = _stage_tokens(cur)
                if cur == "saved":
                    return
                toks[stage] = state
                put(n, ";".join(f"{k}={v}" for k, v in toks.items()))
            else:
                put(n, state)
        return hook

    def _entry_hook(self, fid, lines):
        """The hook given to the adapter: the same bookkeeping, plus one plain Activity line per finished stage."""
        inner = self._line_hook(fid)

        def hook(state, n, stage=None, info=None):
            line = f" (line {n})" if n and lines > 1 else ""
            if state == "skipped":
                what = STAGE_NAMES.get(stage, stage) if stage else "the whole line"
                self.db.event("info", f"{what}{line}: already saved in the ERP, not typed again", fid)
                return
            before = _stage_tokens(self._line_state(fid).get(n)).get(stage) if stage else None
            inner(state, n, stage, info)
            if stage and state == "saved" and before != "saved":
                self.db.event("info", STAGE_DONE.get(stage, f"{stage} saved") + line, fid)
                stages = self.db.kv_get(f"stages:{fid}") or []
                if stage == "shipment" and stages and "rate" not in stages:     # one Save in the ERP stores sizes and rates together
                    self.db.event("info", STAGE_DONE["rate"] + line, fid)
        return hook

    def stage_state(self, fid):
        """What the program knows about the steps of this order: {"saved": [...], "unsure": [...]} in plain words.
        unsure = Save was pressed and no clear answer came back."""
        st = self._line_state(fid)
        out = {"saved": [], "unsure": [], "staged": any(_stage_tokens(v) for v in st.values())}
        many = len([n for n in st if n]) > 1
        for n, v in sorted(st.items()):
            line = f" (line {n})" if n and many else ""
            toks = _stage_tokens(v)
            if toks:
                for stage, state in toks.items():
                    out["saved" if state == "saved" else "unsure"].append(STAGE_NAMES.get(stage, stage) + line)
            elif v == "saved":
                out["saved"].append(f"line {n}" if n else "the order")
            elif n:                                          # a whole-order Save ("line 0") is settled by approving, as before
                out["unsure"].append(f"line {n}")
        return out

    def carry_on(self, fid):
        """'It was saved in the ERP, carry on': a person looked in the ERP. The unsure steps count as saved (never typed again) and the
        program continues with the next one."""
        with self.work:
            self._not_updating()
            f = self.db.one("SELECT * FROM files WHERE id=?", (fid,))
            if not f or f["status"] not in ("needs_review", "failed"):
                raise ValueError("this file is not waiting for you")
            unsure = self.stage_state(fid)["unsure"]
            if not unsure:
                raise ValueError("nothing of this order is unsure")
            for n, v in self._line_state(fid).items():
                toks = _stage_tokens(v)
                new = ";".join(f"{k}=saved" for k in toks) if toks else "saved" if n else v
                self.db.run("UPDATE line_commits SET state=?, ts=? WHERE file_id=? AND line_no=?", (new, time.time(), fid, n))
            self.db.set_file(fid, "ready", reason=None)
            self.db.kv_set(f"stuck:{fid}", None)             # a person has looked: Claude may help again
            self.db.kv_set(f"autos:{fid}", None)
            self._reopen_batch(f["batch_id"])
            if fid in self._hold_ids():
                self._hold_set(self._hold_ids() - {fid})
            self.db.event("warn", f"a person confirmed it is saved in the ERP: {', '.join(unsure)}. Carrying on with the next step", fid)
            b = self.db.one("SELECT id, status FROM batches WHERE id=?", (f["batch_id"],))
            if b and b["status"] == "paused":
                self.batch_resume(b["id"])

    # ------------------------------------------------------------------ stuck: Claude looks first
    def _on_stuck(self, fid):
        """What the adapter calls when live entry stops: one Claude call -> its answer, or None (a person decides, as before)."""
        def ask(info):
            if not settings.load().get("claude_stuck_help", True):
                return None
            used = self.db.kv_get(f"stuck:{fid}") or {}
            step = info["stage_key"]
            if step in used:                     # one automatic recovery per step: the second stop is a person's, with what Claude said
                self.db.event("info", f"Claude already helped once at the {info['stage']} step, so a person decides now. Claude said: {used[step]}", fid)
                return {"saved": "unknown", "action": "ask_person", "message_is_harmless": False, "reason": used[step], "selector": ""}
            info["saved"] = ", ".join(self.stage_state(fid)["saved"]) or "nothing yet"
            self.current = "Claude is looking at the ERP page…"
            try:
                answer = self.stuck_asker(self.db, info)
            except claude_cli.ClaudeCapped as e:
                wait = ClaudeWait(f"{info['stage']} stage: waiting for Claude (its usage limit is reached)")
                wait.until = e.retry_after
                raise wait from None
            except Exception as e:                                 # not installed, not signed in, odd answer: exactly as without Claude
                self.db.event("warn", f"Claude could not be asked about this stop ({type(e).__name__}: {str(e)[:200]}): a person decides", fid)
                return None
            used[step] = answer["reason"]
            self.db.kv_set(f"stuck:{fid}", used)
            self.db.event("info", f"Claude looked at the {info['stage']} stop: {answer['reason']} (saved: {answer['saved']}, suggests: "
                          f"{answer['action'].replace('_', ' ')})", fid)
            return answer
        return ask

    def _learn_popup(self, text):
        """A message Claude called harmless AND the ERP check confirmed: closed with OK from now on, without another call."""
        phrase = " ".join(text.split())[:120]
        have = settings.load().get("harmless_popups", [])
        if len(phrase) >= 5 and phrase not in have:
            settings.save_local({"harmless_popups": have + [phrase]})
            self.db.event("info", f'Claude: "{phrase}" is noted as a harmless ERP message (Settings page, Harmless pop-up texts)')

    # ------------------------------------------------------------------ going on without a person
    @staticmethod
    def _autonomous():
        return not settings.load()["entry"]["pause_on_failure"]

    def _order_stopped(self, fid, why):
        """One order needs a person. The batch goes on with the others, unless two in a row stop: then something is wrong with the ERP
        and entering more would only leave more half-entered orders."""
        stopped = [x for x in self.db.kv_get("stopped_in_a_row") or [] if x != fid] + [fid]
        self.db.kv_set("stopped_in_a_row", stopped)
        if not self._autonomous():
            self._pause(why)
        elif len(stopped) >= 2:
            self._pause(f"Two orders in a row stopped, so the batch waits. See Needs you. Last: {why}")

    # ------------------------------------------------------------ self-repair (selffix.py)
    def _want_repair(self, fid, sig, what, error):
        """The order stopped for good on the ERP page: the program repairs itself. The other orders go on meanwhile."""
        page = getattr(error, "page", None)           # the browser is the judge: without its page nothing is repaired
        if not page or getattr(error, "order_data", False) or self.repairing or self.updating or self.db.kv_get("fix_trial") or not selffix.allowed(self.db, sig):
            return
        b = self.active_batch()
        self.pages[fid] = {**page, "step": getattr(error, "step", None), "step_key": getattr(error, "step_key", None)}
        self.db.kv_set("fix_wanted", {"fid": fid, "sig": sig, "what": what,
                                      "paused_by": b["pause_reason"] if b and b["status"] == "paused" else None})

    def repair(self):
        """Starts a wanted repair beside the entry work (testing it takes an hour or more). True = one was started."""
        want = self.db.kv_get("fix_wanted")
        if not want or self.repairing or self.updating:
            return False
        self.db.kv_set("fix_wanted", None)
        want["page"] = self.pages.pop(want["fid"], None)
        if not want["page"]:                            # the program was restarted since: the page is gone
            return False
        self.db.event("warn", "The program is repairing itself in the background; the other orders go on. A change of step settings takes minutes, "
                      "a change of the program an hour or more.", want["fid"])
        self.repairing = threading.Thread(target=self._repair, args=(want,), daemon=True, name="repair")
        self.repairing.start()
        return True

    def _repair(self, want):
        held = []

        def hold():                                     # called when the repair has passed: wait for the order being typed, start no new one
            with self.entry_lock:
                if self.updating:
                    raise selffix.Refused("an update is being installed")
                self.updating = True
                held.append(True)
        restarting = False
        try:
            changed = self.fix_runner(self.db, want, hold=hold)
            b = self.active_batch()
            person = b and (b["status"] == "stopped" or b["status"] == "paused" and b["pause_reason"] != want.get("paused_by"))
            self.db.kv_set("fix_resume", {"fid": want["fid"], "resume": not person})      # never over a person's Pause or Stop
            self.db.kv_set("fix_trial", {"fid": want["fid"], "step": want["page"].get("step_key")})
            if selffix.installed() and selffix.last_kind() == "steps":        # only settings changed: no restart
                self.db.event("warn", f"The program repaired itself ({changed}); the order is tried again", want["fid"])
                self.reload_steps, self.updating = True, False
                self._after_repair()
                return
            self.db.event("warn", f"The program repaired itself ({changed}) and starts again", want["fid"])
            if self.restart:
                restarting = True
                threading.Timer(1.5, self.restart).start()
            else:
                self.db.event("warn", "Restart the program to use the repair", want["fid"])
        except Exception as e:
            self.db.event("warn", f"The program could not repair itself, so this order stays in Needs you: {str(e)[:400]}", want["fid"])
        finally:
            if held and not restarting:
                self.updating = False
            self.repairing = None

    def _judge_trial(self, fid, entered=None):
        """The first try of an order after its repair. entered: True / False = the order was typed to the end and read back right / wrong;
        None = it stopped. The repair stays only if the order went in, or the step that failed before has now been carried out."""
        t = self.db.kv_get("fix_trial")
        if not t or t["fid"] != fid:
            return
        self.db.kv_set("fix_trial", None)
        passed = t.get("step") and tuple(t["step"]) in getattr(self.adapter, "done_steps", ())
        if entered or (entered is None and passed):
            self.db.event("info", "The ERP accepted the program's repair", fid)
            return
        settings_only = selffix.installed() and selffix.last_kind() == "steps"
        try:
            self.undo_repair()
        except Exception as e:
            self._pause(f"The program's repair did not work and could not be removed ({str(e)[:160]}). Press Update.")
            return
        if settings_only:
            self.reload_steps = True
            self.db.event("warn", "The repair did not work on the real ERP: it is removed", fid)
            return
        self.db.event("warn", "The repair did not work on the real ERP: it is removed and the program starts again", fid)
        self.db.kv_set("fix_resume", {"fid": fid, "resume": self.run_state() == "running", "requeue": False})
        if self.restart:
            self.updating = True
            threading.Timer(1.5, self.restart).start()

    def _after_repair(self):
        """First start after a repair: the stopped order is tried again and the work carries on. A Save that was pressed is only looked for."""
        selffix.cleanup()                              # a repair cut off by Quit or a power cut leaves nothing behind
        r = self.db.kv_get("fix_resume")
        if not r:
            return
        self.db.kv_set("fix_resume", None)
        if not selffix.installed() and r.get("requeue", True):
            self.db.kv_set("fix_trial", None)           # an update replaced the repair before it was tried
        fid, state = r["fid"], self.stage_state(r["fid"])
        f = self.db.one("SELECT status, batch_id FROM files WHERE id=?", (fid,))
        if not f:
            return
        if r.get("requeue", True) and f["status"] in ("needs_review", "failed") and (
                not self._line_state(fid) or state["staged"] and not state["unsure"]):
            for k in ("fail_at", "stuck", "autos", "wait_until"):
                self.db.kv_set(f"{k}:{fid}", None)
            self.db.set_file(fid, "ready", reason="the program repaired itself: tried again")
            self._reopen_batch(f["batch_id"])
        if not r["resume"]:
            return
        b = self.active_batch()
        if b and b["status"] == "paused":
            self.batch_resume(b["id"])
        elif not b and self.db.one("SELECT 1 FROM files WHERE batch_id=? AND status='ready'", (f["batch_id"],)):
            self.batch_start(f["batch_id"])

    def _later(self, fid, seconds, why):
        """Tried again by itself, nobody is asked. Nothing saved in the ERP is typed again (a Save that was pressed is only looked for)."""
        until = time.time() + seconds
        self.db.kv_set(f"wait_until:{fid}", until)
        self.db.set_file(fid, "ready", reason=f"{why}. It is tried again by itself after {time.strftime('%H:%M', time.localtime(until))}.")

    def _first_time(self, key, limit=1):
        """True the first `limit` times for this key (cleared when the order goes through or a person acts)."""
        n = (self.db.kv_get(key) or 0) + 1
        self.db.kv_set(key, n)
        return n <= limit

    def _failed_twice(self, fid, sig):
        """True when this order stopped at the very same step the last time too."""
        if not sig:
            return False
        last = self.db.kv_get(f"fail_at:{fid}")
        self.db.kv_set(f"fail_at:{fid}", sig)
        return last == sig

    def _stage_note(self, fid, total, st):
        """'The order is created in the ERP. Style, Shipment and Rates are not entered yet. '"""
        post = _stage_tokens(st.get(0)).get("post")
        text = [{"saved": "The order is created in the ERP.", None: "The order is not created in the ERP yet."}.get(
            post, "The order may or may not be created in the ERP.")]
        groups = {"entered": [], "unsure": [], "todo": []}
        for n in range(1, max(total, 1) + 1):
            toks = _stage_tokens(st.get(n))
            for stage in self.db.kv_get(f"stages:{fid}") or list(STAGE_NAMES):
                if stage == "post":
                    continue
                name = "Rates" if stage == "rate" else STAGE_NAMES.get(stage, stage.capitalize())
                state = "saved" if st.get(n) == "saved" else toks.get(stage)
                groups["entered" if state == "saved" else "unsure" if state else "todo"].append(name + (f" (line {n})" if total > 1 else ""))
        for key, many, one in (("entered", "are entered", "is entered"), ("unsure", "may or may not be saved", "may or may not be saved"),
                               ("todo", "are not entered yet", "is not entered yet")):
            names = groups[key]
            if names:
                listed = ", ".join(names[:-1]) + " and " + names[-1] if len(names) > 1 else names[0]
                text.append(f"{listed} {many if len(names) > 1 or names[0].startswith('Rates') else one}.")
        return " ".join(text) + " "

    def _look_for_order(self, fid, values):
        """A stop with the Order's Save unanswered: look in the ERP's order list, so the card never says 'maybe' about an order that is there."""
        if _stage_tokens(self._line_state(fid).get(0)).get("post") != "intent":
            return
        try:
            look = self.adapter.find_order(values)
        except Exception as e:                                       # looking must never make things worse
            self.db.event("warn", f"could not look for the order in the ERP: {e}", fid)
            return
        if look and look.get("found"):
            self._entry_hook(fid, len(values["lines"]))("saved", 0, "post")
            self.db.kv_set(f"order_ref:{fid}", look["order_ref"])

    def _saved_note(self, fid, total):
        st = self._line_state(fid)
        if any(_stage_tokens(v) for v in st.values()):
            return self._stage_note(fid, total, st)
        saved = sorted(n for n, v in st.items() if v == "saved" and n)       # an ERP that saves line by line (no stages)
        unsure = sorted(n for n, v in st.items() if v == "intent" and n)
        if not saved and not unsure:
            return ""
        t = f"{len(saved)} of {total} line(s) were saved in the ERP before this stopped"
        if unsure:
            t += f"; line(s) {', '.join(map(str, unsure))} may or may not have been saved"
        return t + ". "

    def _resolve_progress(self, row, values):
        """A file that was interrupted earlier. Returns (skip_lines, problem). Pending ('intent') lines are looked up in the ERP:
        present -> saved, absent -> will be typed. problem is a text when a person must look first."""
        fid = row["id"]
        st = self._line_state(fid)
        if not st:
            return set(), None
        if 0 in st:
            return set(), ("an earlier attempt pressed Save for the WHOLE order and was interrupted: check in the ERP whether the order exists "
                           "(delete it there if it is incomplete), then use Skip, or approve to enter it again")
        pending = sorted(n for n, v in st.items() if v == "intent")
        if pending:
            try:
                seen = self._open_adapter().peek(values)
            except BrowserClosed:
                raise
            except Exception as e:
                seen = None
                self.db.event("warn", f"could not look into the ERP: {e}", fid)
            if seen is None or "lines" not in seen:
                return set(), (f"line(s) {', '.join(map(str, pending))} may or may not have been saved before the interruption and the ERP could "
                               "not be asked: check the order in the ERP, then approve again")
            # Every ERP row can account for ONE line only. Lines already known to be saved use up their rows first, then the uncertain
            # lines are matched in order, so two identical-looking lines are not both "found" in a single ERP row.
            rows = list(seen["lines"])

            def take(n):
                if not 1 <= n <= len(values["lines"]):
                    return False
                for i, e in enumerate(rows):
                    if _same_line(values["lines"][n - 1], e):
                        del rows[i]
                        return True
                return False
            for n in sorted(k for k, v in st.items() if v == "saved" and k):
                take(n)
            for n in pending:
                if take(n):
                    self._line_hook(fid)("saved", n)                # it did go through
                    self.db.event("warn", f"line {n} was found in the ERP: not typed again", fid)
                elif any(1 <= n <= len(values["lines"]) and not _comparable(values["lines"][n - 1], e) for e in rows):
                    return set(), (f"line {n} may or may not have been saved, and the ERP shows lines that cannot be matched to it. "
                                   "Check the order in the ERP, finish it there, then press Skip this file")
                else:
                    self.db.run("DELETE FROM line_commits WHERE file_id=? AND line_no=?", (fid, n))
        return {n for n, v in self._line_state(fid).items() if v == "saved" and n}, None

    def _resolve_staged(self, row, values, rehearsal):
        """For an ERP that saves an order in steps (Post Order, then Style, then Shipment per line). Looks the purchase order up in the ERP
        FIRST. Returns (skip_lines, known, skip_stages, problem):
          not in the ERP            -> everything is typed from the start (practice stops at Post Order);
          in the ERP, ours          -> typing carries on from the first step that is not there (the order is never posted twice);
          in the ERP, not ours      -> a person decides (Skip, or continue that order);
          practice on an existing order -> the Post Order step is skipped, so Style and Shipment can be practised."""
        fid = row["id"]
        ad = self.adapter
        st = self._line_state(fid)
        ref = self.db.kv_get(f"order_ref:{fid}")
        ours = bool(st) or bool(ref)
        look = ad.find_order(values)
        if look is None:
            if rehearsal:
                return set(), {}, set(), None
            return set(), {}, set(), ("the ERP could not be asked whether this purchase order already exists" +
                                      (", and an earlier attempt may have created it" if ours else "") +
                                      (f" ({ad.last_find_error[:600]})" if getattr(ad, "last_find_error", "") else "") +
                                      ": check the ERP, then approve to try again")
        if not look["found"]:
            if rehearsal:
                return set(), {}, set(), None
            if st:                                      # a Save was pressed for this order before: it is never posted again by itself
                return set(), {}, set(), ("Save was pressed for this order before, but searching the ERP does not find it. Look in the ERP. "
                                          "If the order is not there, create it there by hand, then press 'It was saved in the ERP, carry on' "
                                          "(or press Skip this file).")
            self.db.kv_set(f"order_ref:{fid}", None)
            return set(), {}, set(), None
        eref = look["order_ref"]
        if not rehearsal and not ours and self.db.kv_get(f"adopt_ok:{fid}") != eref:
            self.db.kv_set(f"adopt_pending:{fid}", eref)
            return set(), {}, set(), (f"this purchase order is ALREADY in the ERP as {eref}, but this program did not enter it. Look at it in the ERP. "
                                      "Skip this file, or approve it to continue that order with the lines and sizes that are missing")
        known = {"order_ref": eref}
        if not rehearsal:
            self._line_hook(fid)("saved", 0, "post")
            self.db.kv_set(f"order_ref:{fid}", eref)
        try:
            seen = ad.peek(values, known)
        except BrowserClosed:
            raise
        except Exception:
            seen = None
        readable = seen is not None and "lines" in seen
        if not readable and not rehearsal and self.db.kv_get(f"adopt_ok:{fid}") == eref:
            return set(), known, set(), ("the order exists in the ERP (this program did not create it) and its lines could not be read: "
                                         "finish it in the ERP, then press Skip this file")
        # An order this program created: what the ERP shows settles what it can; for the rest the program's own notes decide, because every
        # Save is written down before it is pressed. A step whose Save was pressed is never typed again (unless the ERP shows it is not there).
        rows = list(seen["lines"]) if readable else []
        skip_lines, skip_stages, unsure = set(), {(0, "post")}, []
        # tried again by itself: nobody was asked yet, so the program first looks in the ERP for the unsure steps
        waited = not rehearsal and hasattr(ad, "stage_saved") and self.db.kv_get(f"wait_until:{fid}")
        for n, line in enumerate(values["lines"], 1):
            if st.get(n) == "saved":
                skip_lines.add(n)
                continue
            toks = _stage_tokens(st.get(n))
            idx = next((i for i, e in enumerate(rows) if _same_line(line, e)), None)
            blind = [e for e in rows if not _comparable(line, e)]           # rows that show sizes only
            if idx is None and blind and any(_has_qty(e) for e in blind):
                return set(), known, set(), (f"the ERP already shows size quantities for this order that differ from line {n} of the PDF: "
                                             "correct the order in the ERP, then press Skip this file")
            if idx is not None:
                erow = rows.pop(idx)
                want = {k: v for k, v in (line.get("sizes") or {}).items() if v not in (None, "", 0)}
                have = erow.get("sizes")
                if want and have is None:
                    return set(), known, set(), (f"line {n} is in the ERP but its sizes cannot be read back: finish the order in the ERP, "
                                                 "then press Skip this file")
                if want and have:
                    if compare_values({"header": {}, "lines": [{"sizes": want}]}, {"lines": [{"sizes": have}]}):
                        return set(), known, set(), (f"line {n} is in the ERP with DIFFERENT sizes than the PDF: correct it in the ERP, "
                                                     "then press Skip this file")
                    toks.update(style="saved", shipment="saved")      # style and shipment are both there; a later step (rate) is not skipped
                else:
                    toks["style"] = "saved"                           # the style is there ...
                    toks.pop("shipment", None)                        # ... and the ERP shows it has no shipment yet
            if waited:
                for k in [k for k, v in toks.items() if v == "intent"]:
                    if ad.stage_saved(values, known, n, k):
                        toks[k] = "saved"
                        self.db.event("info", f"{STAGE_NAMES.get(k, k)} (line {n}) was found in the ERP: not typed again", fid)
            if toks and not rehearsal:
                self.db.run("INSERT INTO line_commits(file_id, line_no, state, ts) VALUES(?,?,?,?) ON CONFLICT(file_id, line_no) DO "
                            "UPDATE SET state=excluded.state, ts=excluded.ts",
                            (fid, n, ";".join(f"{k}={v}" for k, v in toks.items()), time.time()))
            skip_stages |={(n, k) for k, v in toks.items() if v == "saved"}
            unsure += [f"{STAGE_NAMES.get(k, k)} (line {n})" for k, v in toks.items() if v != "saved"]
            if st.get(n) == "intent":
                unsure.append(f"line {n}")
        if unsure and not rehearsal:
            return set(), known, set(), (f"{', '.join(unsure)} may or may not be saved in the ERP (Save was pressed, no clear answer). Look at "
                                         f"order {eref} in the ERP. If it is there, press 'It was saved in the ERP, carry on' (if it is not, add "
                                         "it there by hand first). Otherwise press Skip this file.")
        return skip_lines, known, skip_stages, None

    def _adapter_sig(self):
        f = settings.resolve(settings.load()["entry"]["adapter_config"])
        try:
            st = f.stat()
            return f"{f.name}:{st.st_size}:{int(st.st_mtime)}"
        except OSError:
            return "none"

    def _wait_for_erp(self):
        """Before every order: is the ERP reachable? Waits up to entry.network_wait_s; True = go ahead. Nothing is touched while it is down."""
        probe = self.adapter
        if probe is None:
            try:
                probe = self.adapter_factory()
            except Exception:
                return True
        if probe.reachable():
            return True
        limit = settings.load()["entry"].get("network_wait_s", 300)
        t0 = time.time()
        self.db.event("warn", "the ERP cannot be reached: waiting for the network")
        try:
            while time.time() - t0 < limit:
                self.current = "waiting for the ERP network…"
                if self.stop_threads.wait(5) or self.run_state() != "running":
                    return False
                if probe.reachable():
                    self.db.event("info", "the ERP is reachable again")
                    return True
        finally:
            self.current = None
        if self._autonomous():                      # nothing is typed while it is down: simply look again
            self.stop_threads.wait(5)
            return False
        self._pause("The ERP cannot be reached (network or server down). Nothing was entered. Press Resume when it is back.")
        return False

    def enter_next(self):
        with self.entry_lock:
            if self.updating:
                return False
            return self._enter_guarded()

    def _enter_guarded(self):
        self._picked = None
        try:
            return self._enter_next()
        except Exception as e:
            f = self._picked and self.db.one("SELECT status, name FROM files WHERE id=?", (self._picked,))
            if not f or f["status"] not in ("ready", "entering"):
                raise
            self.db.set_file(self._picked, "needs_review", reason=f"The program could not enter this order ({type(e).__name__}). "
                             + ("Look in the ERP whether it is there. " if f["status"] == "entering" else "Nothing was typed. ")
                             + "Press Approve to try once more, or Skip this file.")
            self.db.event("error", traceback.format_exc()[-700:], self._picked)
            self._drop_adapter()
            self._order_stopped(self._picked, f"{f['name']} could not be entered: see Needs you")
            return True

    def _healed(self):
        """The program corrected one selector of the step file and saw the result in the ERP: that is no new ERP setup, so the batch
        does not pause again to have the first order checked by eye."""
        if self.db.kv_get("live_verified"):
            self.db.kv_set("live_verified", self._adapter_sig())

    def _claude_busy_until(self):
        """When Claude can be asked again, if it is at its usage limit now; else None."""
        until, cap = self.db.kv_get("claude_blocked_until"), settings.load()["claude"]["max_calls_per_hour"]
        if until and until > time.time():
            return until
        return time.time() + 600 if claude_cli.calls_last_hour(self.db) > max(cap - 5, 0) else None

    def _claude_not_ready(self):
        if not claude_cli.find_binary():
            return "Claude was not found on this PC."
        until, cap = self.db.kv_get("claude_blocked_until"), settings.load()["claude"]["max_calls_per_hour"]
        if (until and until > time.time()) or claude_cli.calls_last_hour(self.db) > max(cap - 5, 0):
            return "Claude's usage limit is reached for now."
        return None

    def _before_save(self, row, values, first):
        """Called by the adapter before every Save of the first order of a format. Returns only when Claude says the form is right."""
        def check(snapshot):
            try:
                notes = firstcheck.record(self.db, first["key"]).get("notes", [])
                prompt = firstcheck.prompt_for(self._load(row), values, snapshot, notes)
                reply = self.checker(self.db, firstcheck.SYSTEM, prompt, firstcheck.SCHEMA)
                ok = reply["ok"] is True and not reply.get("problems")
            except Exception as e:
                err = CheckStop(f"Claude could not check this first order ({type(e).__name__}: {str(e)[:200]})")
                raise err
            if not ok:
                err = CheckStop("Claude found a problem before Save: " + "; ".join(reply.get("problems") or ["the form does not match the PDF"])[:600])
                err.report, err.ask_person = reply, True
                raise err
            first["checked"] += 1
            self.db.event("info", f"Claude checked the first order of this format before Save ({snapshot.get('stage') or 'order'}): correct", row["id"])
        return check

    def _check_stopped(self, row, values, first, e, committed):
        """Claude said stop (or could not be asked). Keep its instructions with the format; the order goes back to a person."""
        fid = row["id"]
        saved = ("ERP problem AFTER Save: " + self._saved_note(fid, len(values["lines"]))) if committed else ""
        if e.report is None:
            if self._autonomous() and not committed and self._claude_busy_until():       # at the usage limit: wait, ask nobody
                self._later(fid, max(self._claude_busy_until() - time.time(), 60), "Waiting for Claude (usage limit) to check this order")
                return True
            if committed:
                self.db.set_file(fid, "needs_review", reason=saved + f"{e}. Check the ERP, then approve to enter only what is missing.")
            else:
                self.db.set_file(fid, "ready", reason=None)
            self._pause(f"{e}. " + ("Check the ERP. " if committed else "Nothing was saved. ") + "Press Resume when Claude is available.")
            return True
        rep = e.report
        how = str(rep.get("instructions") or "")[:700]
        firstcheck.note(self.db, first["key"], "problems found", f"{e} How to enter it: {how}")
        self.db.kv_set(f"check_stopped:{fid}", first["key"])          # a person's Approve now means: I have looked, save it
        fixed = []
        try:
            doc = self._load(row)
            ex = json.loads(row["extracted_json"])
            good, _ = autofix.verified(doc, ex, rep.get("corrections"))          # only values really printed on the PDF
            if good:
                after = autofix.apply(ex, good)
                fixed = after["autofixed"]
                self.db.set_file(fid, extracted_json=json.dumps(after))
            fmt = recipe.get_format(row["format_id"]) if rep.get("pdf_reading_wrong") and row["format_id"] and not committed else None
            if fmt:                                      # the saved format misreads: Claude rewrites it (a person approves it once)
                self._to_cluster(fid, doc, fmt, 1.0, repair=[str(x) for x in rep.get("problems", [])][:8] + [how])
        except Exception:
            self.db.event("warn", "Claude's corrections could not be used: " + traceback.format_exc()[-300:], fid)
        self.db.set_file(fid, "needs_review", reason=saved + f"{e}. How to enter it properly: {how} "
                         + (f"Already corrected on this form: {'; '.join(fixed)[:300]}. " if fixed else "")
                         + "If you have checked it and it is right, press Approve: it is then saved without asking Claude again. Otherwise "
                         "correct the values first, or enter it in the ERP and press Skip this file.")
        self._order_stopped(fid, f"{row['name']}: Claude stopped the first order of this format. See Needs you.")
        return True

    def _enter_next(self):
        ready = self.db.all("SELECT f.* FROM files f JOIN batches b ON b.id=f.batch_id WHERE f.status='ready' AND b.status='running' "
                            "ORDER BY f.id")
        row = next((r for r in ready if (self.db.kv_get(f"wait_until:{r['id']}") or 0) <= time.time()), None)
        if not row:
            self._finish_batches()                      # (an order waiting to be tried again is still Ready: its batch stays open)
            return False
        fid = self._picked = row["id"]
        ex = json.loads(row["extracted_json"])
        values = {"header": ex["header"], "lines": ex["lines"]}
        try:
            mcfg = mapping.load()
            top, hashes = "", ()
            if mcfg:
                try:
                    top, hashes = mapping.page_info(row["path"])
                except Exception as ee:
                    self.db.event("warn", f"could not read the letterhead/logo: {ee}", fid)
            values["header"], values["lines"] = mapping.apply(ex["header"], ex["lines"], mcfg, top, hashes)
        except mapping.MappingError as e:
            msg = labels.humanize(str(e))
            self.db.set_file(fid, "needs_review", reason=msg if "Skip this file" in msg else msg + ". Type the right value in the form and press Approve.")
            return True
        rehearsal = self.rehearsal()
        po_key = V.po_key(ex["header"])
        if not rehearsal and fid in self._hold_ids():
            self.db.set_file(fid, "needs_review", reason=RESTORE_NOTE)
            return True
        if not rehearsal:
            dup = V.already_in_erp(self.db, po_key, fid) if po_key else None
            if dup:
                self.db.set_file(fid, "needs_review", reason=f"this purchase order was already entered, or Save was pressed for it (file #{dup}): "
                                 "it may be in the ERP. " + SKIP_IF_THERE)
                return True
        if self.adapter is not None and not self.adapter.alive():
            self._drop_adapter()                                    # the window was closed since the last order: a fresh one opens below
            self.db.event("info", "the ERP window had been closed: opening it again")
        if not self._wait_for_erp():
            return True                                             # the file stays 'ready'; the batch is paused (or the person paused it)
        skip, known, skip_stages, problem = set(), {}, set(), None
        try:
            self._open_adapter().note = lambda text: self.db.event("info", f'ERP message: "{text}"', fid)
            if getattr(self.adapter, "staged", False):
                skip, known, skip_stages, problem = self._resolve_staged(row, values, rehearsal)
            elif not rehearsal:
                skip, problem = self._resolve_progress(row, values)
        except BrowserClosed:
            self._window_closed(fid)
            return True
        except Exception as e:                                      # not signed in, no browser, server error: the order waits, a person is told
            self._drop_adapter()
            self.db.event("warn", f"the ERP could not be opened: {e}", fid)
            if self._autonomous() and not getattr(e, "stop_batch", False) and self._first_time("erp_open_tries", 3):
                self._later(fid, 60, f"The ERP could not be opened, nothing was typed ({str(e)[:200]})")
                return True
            self._pause(f"{e}. Nothing was typed. Sign in with Open ERP, then press Resume." if getattr(e, "stop_batch", False)
                        else f"The ERP could not be opened, nothing was typed. Press Open ERP, sign in, then press Resume. ({e})")
            return True
        if problem:                                     # this file only: the window (and the sign-in) stays for the next one
            hiccup = problem.startswith("the ERP could not be asked")          # a slow list: looked at again before anyone is asked
            if self._autonomous() and hiccup and self._first_time(f"lookups:{fid}", 2):
                self._later(fid, 60, problem.split(":")[0])
                return True
            self.db.set_file(fid, "needs_review", reason=problem)
            if self._failed_twice(fid, "lookup:" + problem[:200]):
                self._pause(f"{row['name']} stopped twice in a row for the same reason. See Needs you: {problem[:200]}")
            elif self._autonomous() and (hiccup or self._line_state(fid)):
                self._order_stopped(fid, f"{row['name']}: {problem[:200]}")
            return True
        first = person = None
        if not rehearsal and getattr(self.adapter, "supports_check", False) and settings.load().get("first_entry_check", True):
            k = firstcheck.key(row["format_id"], row["cluster_id"], values["header"])
            if self.db.kv_get(f"person_checked:{fid}") == k:           # stopped by the check, then approved by a person
                person = k
            elif not firstcheck.passed(self.db, k):
                why = self.check_ready()
                if why and self._autonomous() and self._claude_busy_until():
                    self._later(fid, max(self._claude_busy_until() - time.time(), 60),
                                "Waiting for Claude (usage limit) to check this first order of its format. Nothing was typed")
                    return True
                if why:
                    self._pause(f"{why} This is the first order of its format, so Claude must check it before it is saved. Nothing was typed. "
                                "Press Resume later.", level="warn")
                    return True
                first = {"key": k, "checked": 0}
        # Claim the file in ONE statement that also checks the batch is still running: a Stop, Pause or Cancel pressed while the ERP was
        # being looked at (above) is never undone. The stop flag is NOT cleared here; only Start / Resume / Continue clear it.
        claimed = self.db.run("UPDATE files SET status='entering', reason=NULL, updated=? WHERE id=? AND status='ready' AND "
                              "EXISTS (SELECT 1 FROM batches WHERE batches.id=files.batch_id AND batches.status='running')",
                              (time.time(), fid)).rowcount
        if not claimed or self.abort.is_set():
            if claimed:
                self.db.set_file(fid, "ready", reason=None)
            self._drop_adapter()
            self.stop_threads.wait(0.5)
            return True
        self.current = row["name"]
        if getattr(self.adapter, "stage_names", None):
            self.db.kv_set(f"stages:{fid}", self.adapter.stage_names)          # so a message can say what is still to be done
        rec = dict(file_id=fid, po_key=po_key, mode="rehearsal" if rehearsal else "live", ts=time.time(), ok=0, committed=0)
        self.db.kv_set(f"wait_until:{fid}", None)
        try:
            ad = self._open_adapter()
            ad.on_stuck = None if rehearsal else self._on_stuck(fid)
            ad.on_learn = self._learn_popup
            ad.on_healed = self._healed
            ad.tell = lambda text: self.db.event("info", text, fid)
            if first:
                self._open_adapter().before_save = self._before_save(row, values, first)
            res = self._open_adapter().enter(values, rehearsal, self.abort, f"f{fid}", skip_lines=skip,
                                             hook=None if rehearsal else self._entry_hook(fid, len(values["lines"])),
                                             skip_stages=skip_stages, known=known)
        except Aborted:
            if not rehearsal and self._line_state(fid):         # an earlier attempt saved something: never "nothing was saved"
                self.db.set_file(fid, "needs_review", reason="emergency stop: this order is partly in the ERP from an earlier attempt. Look at "
                                 "it there, then press Carry on or Skip this file.")
            else:
                self.db.set_file(fid, "ready", reason="emergency stop pressed before Save: nothing was saved")
            self._drop_adapter()
            return True
        except MissingValue as e:                               # found before anything was typed
            keys = {"season_no": "season", "currency_label": "currency", "del_date": "ship_date"}
            ex["missing"] = sorted(set(ex.get("missing") or []) | {keys.get(k, k) for k in e.fields})
            self.db.set_file(fid, "needs_review", extracted_json=json.dumps(ex), reason=f"Nothing was typed: {e}. Type it on this form (or add "
                             f"it to this buyer's mapping file), then press Approve; or press Skip this file. "
                             f"{self._saved_note(fid, len(values['lines']))}".strip())
            self.db.event("warn", str(e), fid)
            return True
        except Stopped as e:                                    # emergency stop between two lines: the order is partly in the ERP
            rec["committed"] = 1
            self.db.insert("entries", message=str(e)[:500], screenshot=getattr(e, "screenshot", None), **rec)
            self.db.set_file(fid, "needs_review", reason=self._saved_note(fid, len(values["lines"])) +
                             "Look at the order in the ERP, then approve this file to enter ONLY the remaining lines.")
            self.db.event("warn", f"emergency stop mid-order: {e}", fid)
            self._drop_adapter()
            return True
        except ERPError as e:
            committed = getattr(e, "committed", False)
            # was a Save of this order pressed, now OR in an earlier attempt? Then it is never typed again by itself.
            touched = not rehearsal and (bool(committed) or bool(self._line_state(fid)))
            if isinstance(e, ClaudeWait):                          # not a person's job: tried again by itself when Claude is free
                self.db.insert("entries", message=str(e)[:500], screenshot=getattr(e, "screenshot", None),
                               **{**rec, "committed": int(bool(committed))})
                self._later(fid, max(e.until - time.time(), 60), str(e))
                self.db.event("warn", str(e), fid)
                return True
            if isinstance(e, BrowserClosed) and not touched:       # a person closed the window: nothing was saved, nothing is wrong
                self.db.set_file(fid, "ready", reason=None)
                self._window_closed(fid)
                return True
            if isinstance(e, CheckStop):
                self.db.insert("entries", message=str(e)[:500], screenshot=getattr(e, "screenshot", None),
                               **{**rec, "committed": int(bool(committed))})
                self.db.event("warn", str(e), fid)
                return self._check_stopped(row, values, first, e, touched)
            if getattr(e, "stop_batch", False) and not touched:
                self.db.set_file(fid, "ready", reason=None)
                self.db.event("error", str(e), fid)
                self._drop_adapter()
                self._pause(f"{e}. Nothing was saved. Sign in with Open ERP, then press Resume.")
                return True
            rec["committed"] = int(bool(committed) and not rehearsal)
            self.db.insert("entries", message=str(e)[:500], screenshot=getattr(e, "screenshot", None), **rec)
            where, said = getattr(e, "where", None), getattr(e, "erp_said", None)
            what = (str(e) if not where or str(e).startswith(where) else f"{where}: {e}").rstrip(". ")
            if said and said not in what:
                what += f'. Last message from the ERP: "{said}"'
            if getattr(e, "claude", None):
                what += f". Claude says: {e.claude.rstrip('. ')}"
            twice = self._failed_twice(fid, getattr(e, "sig", None))
            # a mechanical stop (nothing refused, Claude did not hand it to a person): worth one more look without asking anyone
            plain = self._autonomous() and not twice and not isinstance(e, BrowserClosed) and not getattr(e, "stop_batch", False) \
                and not getattr(e, "ask_person", False) and not getattr(e, "claude", None)
            stuck_for_good = True
            if touched:
                if not isinstance(e, BrowserClosed):
                    self._look_for_order(fid, values)
                state = self.stage_state(fid)
                if state["staged"] and state["unsure"]:
                    todo = (f"Look in the ERP: if {', '.join(state['unsure'])} is there, press 'It was saved in the ERP, carry on'; "
                            "otherwise press Skip this file.")
                else:
                    todo = ("Check the ERP for this order, then press Carry on (approve) to enter only what is missing, "
                            "or Skip this file.")
                # every Save went through and was seen; only the final comparison could not be done: one glance, and the others go on
                unread = str(where or "").startswith("Check after saving") and not state["unsure"] and self._autonomous()
                if unread:
                    stuck_for_good, twice = False, False
                    self.db.set_file(fid, "needs_review", reason="ENTERED IN THE ERP, NOT CHECKED: every step was saved, but the program "
                                     f"could not read the order back to compare it ({what[:300]}). Look at the order once in the ERP; "
                                     "if it is right, press Skip this file.")
                elif plain and state["staged"] and self._first_time(f"autos:{fid}"):      # only where each saved step is known
                    stuck_for_good = False
                    self._later(fid, 60, f"{what}. {self._saved_note(fid, len(values['lines']))}".strip(" ."))
                else:
                    self.db.set_file(fid, "needs_review", reason=f"ERP problem AFTER Save: {what}. "
                                     f"{self._saved_note(fid, len(values['lines']))}{todo}")
            elif isinstance(e, OrderNotFound):                  # this file only: nothing was saved, the batch carries on
                stuck_for_good = False
                self.db.set_file(fid, "needs_review", reason=f"The ERP did not accept this order: {what}. Nothing was entered. Check that value "
                                 "in the ERP and on this form, then press Approve; or type the order in the ERP yourself and press Skip this file.")
            elif getattr(e, "ask_person", False):                      # a pop-up: a person reads it first, nothing is retried by itself
                self.db.set_file(fid, "needs_review", reason=f"{what}. Nothing was saved. Read the message in the ERP: if it is harmless, press "
                                 "Approve to try again; if not, press Skip this file.")
            elif twice:
                self.db.set_file(fid, "needs_review", reason=f"{what}. This happened twice in a row, so it is not tried again by itself. Nothing "
                                 "was saved. Look at the ERP, then press Approve to try again, or Skip this file.")
            elif self.db.one("SELECT COUNT(*) n FROM entries WHERE file_id=? AND ok=0 AND mode=?", (fid, rec["mode"]))["n"] <= 2:
                # nothing was saved (network blip, slow page): tried again, by itself or when the person presses Resume
                stuck_for_good = False
                if self._autonomous():
                    self._later(fid, 60, f"Nothing was saved ({what[:240]})")
                else:
                    self.db.set_file(fid, "ready", reason=f"nothing was saved; it will be tried once more when you press Resume ({what[:240]})")
            else:
                self.db.set_file(fid, "failed", reason="Nothing was saved, three times. Look at the ERP window for what is wrong, then press Approve to "
                                 f"try again, or Skip this file. ({what[:240]})")
            self.db.event("error", f"entry failed: {what}", fid)
            if isinstance(e, BrowserClosed):                    # otherwise the window stays open: closing it would mean signing in again
                self._drop_adapter()
            if twice:                                           # the loop guard: stop the batch, whatever the settings say
                self._pause(f"{row['name']} stopped twice at the same step. {what}")
            elif isinstance(e, BrowserClosed) or getattr(e, "stop_batch", False):    # the window or the sign-in: only a person
                self._pause(f"{row['name']}: {what}")
            elif stuck_for_good:
                self._order_stopped(fid, f"{row['name']}: {what}")
            elif (touched or not isinstance(e, OrderNotFound)) and not self._autonomous():      # (the older behaviour: pause)
                self._pause(f"{row['name']}: {what}")
            if not isinstance(e, BrowserClosed) and not getattr(e, "stop_batch", False):
                self._judge_trial(fid)
            # stopped for good, and the page (not the order's data, the sign-in or an ERP message) is what stopped it
            if (stuck_for_good and not rehearsal and where and isinstance(e, StructuralError) and not getattr(e, "stop_batch", False)
                    and not getattr(e, "ask_person", False)):
                self._want_repair(fid, getattr(e, "sig", None) or where, what, e)
            return True
        except Exception as e:                                  # unknown state of the ERP page: assume the worst
            rec["committed"] = int(not rehearsal)
            self.db.insert("entries", message=f"{type(e).__name__}: {e}"[:500], **rec)
            self.db.set_file(fid, "failed" if rehearsal else "needs_review",
                             reason=f"unexpected error ({type(e).__name__}: {e}); " + ("" if rehearsal else self._saved_note(fid, len(values["lines"])) + "check the ERP before entering it again"))
            self.db.event("error", traceback.format_exc()[-800:], fid)
            self._drop_adapter()
            self._order_stopped(fid, f"unexpected error on {row['name']}: {e}")
            return True
        finally:
            self.current = None
            if first and self.adapter is not None:
                self.adapter.before_save = None
        rec.update(committed=int(bool(res.committed) and not rehearsal), erp_ref=res.erp_ref, typed_json=json.dumps(values), readback_json=json.dumps(res.readback),
                   screenshot=res.screenshot, message=res.message)
        self.db.kv_set(f"fail_at:{fid}", None)                # it got through: earlier stops no longer count
        self.db.kv_set(f"stuck:{fid}", None)
        self.db.kv_set(f"autos:{fid}", None)
        if not rehearsal:
            if res.ok and hasattr(self.adapter, "keep_learned"):
                self.adapter.keep_learned()                  # pages of an order that went in: later repairs must work on them
            self._judge_trial(fid, entered=bool(res.ok))
        self.db.kv_set(f"lookups:{fid}", None)
        self.db.kv_set("erp_open_tries", None)
        if res.rehearsal or res.ok:
            self.db.kv_set("stopped_in_a_row", None)
        if res.rehearsal:
            self.db.insert("entries", **{**rec, "ok": 1})
            self.db.set_file(fid, "rehearsed", reason=None)
            self._learn(fid)
        elif res.ok and res.check:                          # entered; a person glances at it; the batch goes on
            self.db.insert("entries", **{**rec, "ok": 1})
            self.db.set_file(fid, "needs_review", reason=f"ENTERED IN THE ERP, CHECK THE RATES (order {res.erp_ref}): {res.check} "
                             "Correct them in the ERP if needed, then press Skip this file.")
        elif res.ok:
            self.db.insert("entries", **{**rec, "ok": 1})
            self.db.set_file(fid, "entered", reason=f"ERP reference {res.erp_ref}" if res.erp_ref else None)
            if person:
                firstcheck.note(self.db, person, "passed", "the first order was checked and approved by a person")
            if first and first["checked"]:
                firstcheck.note(self.db, first["key"], "passed")
                self.db.event("info", "this format is noted as checked: its next orders are entered without the check", fid)
            self._learn(fid)
            sig = self._adapter_sig()
            if (settings.load()["entry"].get("pause_after_first_live", True) or self.db.kv_get("check_first_live")) and self.db.kv_get("live_verified") != sig:
                self.db.kv_set("live_verified", sig)
                self.db.kv_set("check_first_live", False)
                self._pause(f"The first real order with this ERP setup ({row['name']}) is entered. Practice mode cannot test everything "
                            "(for example lines 2 and later), so open it in the ERP and check it by eye, then press Resume.")
        else:
            self.db.insert("entries", **{**rec, "ok": 0, "message": "; ".join(res.mismatches)[:900]})
            self.db.set_file(fid, "needs_review", reason="READ-BACK MISMATCH: the ERP record differs from what was typed. Open the order in the ERP, "
                             "correct it there, then press Skip this file. " + labels.humanize("; ".join(res.mismatches))[:400])
            self._pause(f"read-back mismatch on {row['name']}: the record in the ERP may be wrong")
        time.sleep(settings.load()["entry"]["delay_s"])
        return True

    # ------------------------------------------------------------------ threads
    def _prep_loop(self):
        last_scan = last_watch = 0
        while not self.stop_threads.is_set():
            did = False
            try:
                if time.time() - self._last_backup > 1800:
                    self._last_backup = time.time()
                    self.db.backup()
                if time.time() - last_scan > 5:
                    self.scan_inbox()
                    last_scan = time.time()
                if time.time() - last_watch > 10:
                    self._prune_and_watch_formats()
                    last_watch = time.time()
                did = bool(self.analyze_pending(1, started_only=True))
                did = self.process_autofix() or did
                did = self.mine_rules() or did
                if self.run_state() == "running":
                    did = self.process_proposals() or did
            except Exception:
                self.db.event("error", "prep loop: " + traceback.format_exc()[-700:])
            if not did:
                self.stop_threads.wait(1.0)

    def open_erp(self):
        """The Open ERP button. Only a flag is set here: the entry thread opens the window."""
        self.open_requested = True

    def _tend_window(self):
        a = self.adapter
        if a is not None and not a.alive():
            self._drop_adapter()
            self.keep_open = False
            self.db.event("info", "the ERP window was closed")
        if self.open_requested:
            self.open_requested = False
            try:
                self._open_adapter().show()
                self.keep_open = True
                self.last_error = None
                b = self.active_batch()
                if b and b["status"] == "paused" and str(b["pause_reason"] or "").startswith(WINDOW_CLOSED):
                    self.batch_resume()
            except BrowserClosed:
                self._drop_adapter()
                self.db.event("info", "the ERP window was closed while it was opening")
            except Exception as e:
                self._drop_adapter()
                self.last_error = f"the ERP window could not be opened: {e}"
                self.db.event("error", self.last_error)
        self.erp_window = self.adapter is not None

    def _entry_loop(self):
        while not self.stop_threads.is_set():
            did = False
            try:
                self._tend_window()
                did = self.repair() or self.enter_next()
                if not did and self.adapter is not None and self.run_state() not in ("running", "paused") and not self.keep_open:
                    self._drop_adapter()                        # a paused batch keeps its window: nobody has to sign in again
            except Exception:
                self.db.event("error", "entry loop: " + traceback.format_exc()[-700:])
                self._pause("internal error in the entry loop (see Log)")
            if not did:
                self.stop_threads.wait(1.0)
        self._drop_adapter()                    # closed by the thread that opened it, so the browser saves its sign-in profile properly

    def start_threads(self):
        for fn in (self._prep_loop, self._entry_loop):
            t = threading.Thread(target=fn, daemon=True, name=fn.__name__)
            t.start()
            self.threads.append(t)

    def shutdown(self):
        self.stop_threads.set()
        self.abort.set()
        for t in self.threads:
            t.join(timeout=5)
        self._drop_adapter()

    # ------------------------------------------------------------------ history, export, tidy-up
    def batch_rows(self, bid=None):
        """One row per PDF (of one batch, or of all) for the CSV report: what was read, what happened, and the ERP reference."""
        q = ("SELECT f.id, f.batch_id, f.name, f.status, f.reason, f.buyer, f.format_id, f.extracted_json, f.first_seen, f.updated, "
             "b.created FROM files f LEFT JOIN batches b ON b.id=f.batch_id ")
        rows = self.db.all(q + ("WHERE f.batch_id=? " if bid else "") + "ORDER BY b.created DESC, f.id", (bid,) if bid else ())
        out = []
        for r in rows:
            ex = json.loads(r["extracted_json"]) if r["extracted_json"] else {}
            h = ex.get("header", {})
            e = self.db.one("SELECT mode, ok, erp_ref, message, ts FROM entries WHERE file_id=? ORDER BY id DESC LIMIT 1", (r["id"],))
            lines = ex.get("lines", [])
            qty = sum((ln.get("qty") or 0) for ln in lines if isinstance(ln.get("qty"), (int, float)))
            out.append({
                "batch": r["batch_id"], "batch_created": _stamp(r["created"]), "file": r["name"], "status": r["status"],
                "buyer": h.get("buyer") or r["buyer"] or "", "po_number": h.get("po_number", ""), "lines": len(lines), "total_qty": qty,
                "entered_as": (("practice" if e["mode"] == "rehearsal" else "live") if e else ""), "entered_ok": ("" if not e else ("yes" if e["ok"] else "no")),
                "erp_ref": (e or {}).get("erp_ref") or "", "entered_at": _stamp(e["ts"]) if e else "",
                "note": (r["reason"] or (e or {}).get("message") or "")[:300],
            })
        return out

    def batch_csv(self, bid=None):
        import csv
        import io
        rows = self.batch_rows(bid)
        buf = io.StringIO()
        cols = ["batch", "batch_created", "file", "status", "buyer", "po_number", "lines", "total_qty", "entered_as", "entered_ok", "erp_ref", "entered_at", "note"]
        w = csv.DictWriter(buf, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)
        return "\ufeff" + buf.getvalue()           # BOM: Excel opens it with the right characters

    def history(self):
        """Finished batches grouped by the day and hour they were created: [{day, hours:[{hour, batches:[...]}]}], newest first."""
        days = {}
        for b in self.batch_list():
            if b["status"] in ("queued",) or b["status"] in ACTIVE_BATCH:
                continue
            t = dt.datetime.fromtimestamp(b["created"])
            d = days.setdefault(t.strftime("%Y-%m-%d"), {})
            d.setdefault(t.strftime("%H:00"), []).append(b)
        return [{"day": day, "hours": [{"hour": h, "batches": bs} for h, bs in sorted(hs.items(), reverse=True)]}
                for day, hs in sorted(days.items(), reverse=True)]

    def batches_cancel_waiting(self):
        """Cancel every batch that is waiting in the queue (not the one that is running or paused)."""
        n = 0
        for b in self.db.all("SELECT id FROM batches WHERE status='queued'"):
            try:
                self.batch_cancel(b["id"])
                n += 1
            except ValueError:
                pass
        return n

    def batch_archive(self, bid):
        """Move the PDFs of a finished batch from queue/<id> to archive/<id> (records stay in the history)."""
        b = self._batch(bid)
        if b["status"] not in ("completed", "cancelled"):
            raise ValueError("only a finished or cancelled batch can be archived")
        dest = paths.ARCHIVE / bid
        dest.mkdir(parents=True, exist_ok=True)
        n = 0
        for f in self.db.all("SELECT id, path FROM files WHERE batch_id=?", (bid,)):
            src = Path(f["path"])
            if src.exists() and src.parent != dest:
                target = dest / src.name
                k = 2
                while target.exists():
                    target = dest / f"{src.stem}_{k}{src.suffix}"
                    k += 1
                shutil.move(str(src), str(target))
                self.db.update("files", f["id"], path=str(target))
                n += 1
        try:
            (paths.QUEUE / bid).rmdir()
        except OSError:
            pass
        self.db.event("info", f"batch {bid} archived ({n} PDF(s) moved to archive)")
        return n

    def batches_archive_finished(self):
        n = 0
        for b in self.db.all("SELECT id FROM batches WHERE status IN ('completed','cancelled')"):
            if (paths.QUEUE / b["id"]).exists():
                self.batch_archive(b["id"])
                n += 1
        return n

    # ------------------------------------------------------------------ views for the GUI
    def batch_list(self, limit=None):
        """Batches with their file counts. Order: the active one, waiting ones (oldest first), then finished ones (newest first)."""
        per = {}
        for r in self.db.all("SELECT batch_id, status, COUNT(*) n FROM files GROUP BY batch_id, status"):
            per.setdefault(r["batch_id"], {})[r["status"]] = r["n"]
        out = []
        for b in self.db.all("SELECT * FROM batches ORDER BY created DESC"):
            c = per.get(b["id"], {})
            b["counts"] = c
            b["total"] = sum(v for k, v in c.items() if k not in ("duplicate_file", "skipped"))
            b["done"] = c.get("entered", 0) + c.get("rehearsed", 0)
            b["practised"] = c.get("rehearsed", 0)
            b["needs_you"] = c.get("needs_review", 0) + c.get("failed", 0) + c.get("error", 0)
            b["archivable"] = b["status"] in ("completed", "cancelled") and (paths.QUEUE / b["id"]).exists()
            out.append(b)
        rank = {"running": 0, "paused": 0, "stopped": 0, "queued": 1}
        waiting = sorted([b for b in out if b["status"] == "queued"], key=lambda b: b["created"])
        act = [b for b in out if b["status"] in ACTIVE_BATCH]
        rest = [b for b in out if b["status"] not in ACTIVE_BATCH and b["status"] != "queued"]
        res = act + waiting + rest
        return res[:limit] if limit else res

    def status(self):
        act = self.active_batch()
        scope = act["id"] if act else None
        where, args = ("WHERE batch_id=?", (scope,)) if scope else ("WHERE 0", ())
        counts = {r["status"]: r["n"] for r in self.db.all(f"SELECT status, COUNT(*) n FROM files {where} GROUP BY status", args)}
        groups = {}
        for r in self.db.all("SELECT format_id, cluster_id, source_type, buyer, status, COUNT(*) n FROM files " + where +
                             " GROUP BY format_id, cluster_id, source_type, buyer, status", args):
            if r["status"] in ("duplicate_file", "skipped"):
                continue
            if r["format_id"]:
                key, label = "f:" + r["format_id"], r["buyer"] or r["format_id"]
            elif r["cluster_id"]:
                key, label = f"c:{r['cluster_id']}", f"New format #{r['cluster_id']} (not approved yet)"
            else:
                key, label = "u", "Not read yet"
            g = groups.setdefault(key, {"key": key, "label": label, "source": r["source_type"], "n": 0, "done": 0, "new": r["format_id"] is None})
            g["n"] += r["n"]
            g["done"] += r["n"] if r["status"] in ("entered", "rehearsed") else 0
        total = sum(v for k, v in counts.items() if k not in ("duplicate_file", "skipped"))
        done = counts.get("entered", 0) + counts.get("rehearsed", 0)
        allc = self.db.counts_by_status()
        pc = {r["status"]: r["n"] for r in self.db.all("SELECT status, COUNT(*) n FROM proposals GROUP BY status")}
        return {
            "run_state": self.run_state(), "active_batch": scope, "rehearsal": self.rehearsal(), "adapter": settings.load()["entry"]["adapter"],
            "batches": self.batch_list(40),
            "counts": counts, "total": total, "done": done, "entered": counts.get("entered", 0),
            "formats": sorted(groups.values(), key=lambda g: -g["n"]),
            "needs": {"approve": pc.get("awaiting_approval", 0), "stuck": pc.get("needs_paste", 0), "review": allc.get("needs_review", 0),
                      "failed": allc.get("failed", 0) + allc.get("error", 0), "waiting_claude": pc.get("waiting", 0) + pc.get("running", 0)},
            "erp_window": self.erp_window, "erp_login_wait": self.login_wait, "erp_login_message": self.login_message, "boot": self.boot, "erp_closed_pause": bool(act and act["status"] == "paused" and str(act["pause_reason"] or "").startswith(WINDOW_CLOSED)),
            "claude": claude_cli.usage_summary(self.db), "last_error": self.last_error, "current": self.current,
            "inbox": str(paths.INBOX), "queue": str(paths.QUEUE), "version": updater.version(),
        }
