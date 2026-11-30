"""Updates from the public repository, without a login and without touching company data.

Only files tracked by git change. site/, data/, .env, inbox/, queue/, archive/ are never part of the repository, so an update cannot
touch buyers, formats, the ERP login, history or the database. The PC follows ONE branch (default "release") which the developer
moves forward only when a version has been tested; fast-forward only, so the PC can never end up with a mixed or merged state.

  python -m erpflow.updater check | apply | rollback        (also used by update.bat / rollback.bat and the Settings page)
"""
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from . import paths

BRANCH = "release"
REMOTE = "origin"


class UpdateError(Exception):
    def __init__(self, msg, converge_needed=False):
        super().__init__(msg)
        self.converge_needed = converge_needed


def _git(root, *args, timeout=60):
    try:
        r = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, encoding="utf-8", errors="ignore", timeout=timeout)
    except FileNotFoundError:
        raise UpdateError("git is not installed on this PC (install Git for Windows)")
    except subprocess.TimeoutExpired:
        raise UpdateError("git did not answer in time (network?)")
    if r.returncode != 0:
        raise UpdateError((r.stderr or r.stdout).strip()[:300] or f"git {args[0]} failed")
    return r.stdout.strip()


def _git_bytes(root, *args, timeout=120):
    """stdout of a git command as raw bytes (a patch must be saved exactly, not decoded and re-encoded)."""
    try:
        r = subprocess.run(["git", *args], cwd=root, capture_output=True, timeout=timeout)
    except (FileNotFoundError, subprocess.TimeoutExpired) as e:
        raise UpdateError(f"git failed: {e}")
    if r.returncode != 0:
        raise UpdateError((r.stderr or b"").decode("utf-8", "replace").strip()[:300] or f"git {args[0]} failed")
    return r.stdout


def signers_file():
    return paths.SITE / "allowed_signers"


def verify_release(root, ref):
    """Optional protection against a stolen GitHub account: when site/allowed_signers exists, the newest commit of the release branch
    must be signed by one of those keys (git SSH signing, see docs/RELEASING.md). No file = not checked (reported, never silent)."""
    f = signers_file()
    if not f.exists():
        return "not checked"
    try:
        _git(root, "-c", "gpg.format=ssh", "-c", f"gpg.ssh.allowedSignersFile={f}", "verify-commit", ref)
        return "signed"
    except UpdateError as e:
        raise UpdateError(f"the newest release is NOT signed by a trusted key, so it was not installed ({e})")


def _schema_at(root, rev):
    """SCHEMA_VERSION of the program as it was at git revision `rev` (None when it cannot be told)."""
    try:
        m = re.search(r"^SCHEMA_VERSION\s*=\s*(\d+)", _git(root, "show", f"{rev}:erpflow/db.py"), re.M)
        return int(m.group(1)) if m else None
    except UpdateError:
        return None


def _stored_schema():
    f = paths.DATA / "queue.db"
    if not f.exists():
        return None
    try:
        c = sqlite3.connect(f"file:{f.as_posix()}?mode=ro", uri=True, timeout=10)
        try:
            r = c.execute("SELECT v FROM kv WHERE k='schema_version'").fetchone()
            return int(json.loads(r[0])) if r else None
        finally:
            c.close()
    except (sqlite3.DatabaseError, ValueError):
        return None


def _requirements_changed(root, a, b):
    try:
        return _git(root, "diff", "--name-only", a, b, "--", "requirements.txt") != ""
    except UpdateError:
        return False


def version(root=None):
    root = Path(root or paths.CODE_ROOT)
    f = root / "VERSION"
    return f.read_text(encoding="utf-8").strip() if f.exists() else "unknown"


def current(root=None):
    root = Path(root or paths.CODE_ROOT)
    out = {"version": version(root), "commit": "", "branch": "", "is_git": (root / ".git").exists()}
    if out["is_git"]:
        try:
            out["commit"] = _git(root, "rev-parse", "--short", "HEAD")
            out["branch"] = _git(root, "rev-parse", "--abbrev-ref", "HEAD")
        except UpdateError:
            pass
    return out


def check(root=None, branch=BRANCH):
    """Fetch and compare. -> {available, current, latest, changes:[...]}"""
    root = Path(root or paths.CODE_ROOT)
    if not (root / ".git").exists():
        raise UpdateError("this copy was not installed with git, so it cannot update itself")
    _git(root, "fetch", "--quiet", REMOTE, branch, timeout=90)
    head, remote = _git(root, "rev-parse", "HEAD"), _git(root, "rev-parse", f"{REMOTE}/{branch}")
    behind = int(_git(root, "rev-list", "--count", f"HEAD..{REMOTE}/{branch}"))
    ahead = int(_git(root, "rev-list", "--count", f"{REMOTE}/{branch}..HEAD"))
    try:
        latest = _git(root, "show", f"{REMOTE}/{branch}:VERSION")
    except UpdateError:
        latest = "?"
    cur_branch = _git(root, "rev-parse", "--abbrev-ref", "HEAD")
    state = ("diverged" if ahead and behind else "ahead" if ahead else "other_branch" if cur_branch != branch else "dirty" if _dirty(root) else "clean")
    changes = _git(root, "log", "--format=%s", "-n", "15", f"HEAD..{REMOTE}/{branch}").splitlines() if behind else []
    if state == "dirty":
        from . import selffix
        state = "clean" if selffix.only_repair(root) else state          # the program's own repair is not "files changed on this PC"
    return {"available": head != remote or state != "clean", "state": state, "signature": "required" if signers_file().exists() else "not checked",
            
            "diverged": ahead > 0 and behind > 0, "behind": behind, "ahead": ahead,
            "current": version(root), "latest": latest, "changes": changes, "up_to_date": head == remote}


def _dirty(root):
    return _git(root, "status", "--porcelain", "--untracked-files=no")


def _history_file():
    return paths.DATA / "update_history.json"


def _history():
    f = _history_file()
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else []


def _save_history(h):
    from . import atomic
    paths.DATA.mkdir(parents=True, exist_ok=True)
    atomic.write_text(_history_file(), json.dumps(h[-20:], indent=1))


def _python():
    """The console python: under pythonw (desktop shortcut) a child started with it gets one hidden console that ITS children share,
    so nothing flashes."""
    exe = Path(sys.executable)
    twin = exe.with_name("python.exe")
    return str(twin) if exe.name.lower() == "pythonw.exe" and twin.exists() else str(exe)


def _pip(root, run=subprocess.run):
    r = run([_python(), "-m", "pip", "install", "-r", "requirements.txt", "--disable-pip-version-check"], cwd=root, capture_output=True, text=True, timeout=900)
    if r.returncode != 0:
        raise UpdateError("installing the new packages failed: " + (r.stderr or r.stdout)[-300:])


def _preserve(root, ts):
    """Before this PC is brought back in line with the release: keep whatever differs, so nothing is ever lost.
    Edited program files -> data/local_changes/<ts>.patch ; own commits -> branch local-backup-<ts>."""
    kept = []
    d = paths.DATA / "local_changes"
    if _dirty(root):
        d.mkdir(parents=True, exist_ok=True)
        patch = d / f"{ts}.patch"
        patch.write_bytes(_git_bytes(root, "diff", "--binary", "HEAD"))          # bytes in, bytes out: line endings and odd characters survive
        kept.append(str(patch))
    extra = [x for x in _git_bytes(root, "ls-files", "--others", "--exclude-standard", "-z").decode("utf-8", "replace").split("\0") if x]
    if extra:                                                                       # new files that git does not track yet
        for x in extra:
            src, dst = Path(root) / x, d / f"{ts}-untracked" / x
            if src.is_file():
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
        kept.append(str(d / f"{ts}-untracked"))
    try:
        _git(root, "branch", f"local-backup-{ts}", "HEAD")
        kept.append(f"branch local-backup-{ts}")
    except UpdateError:
        pass
    return kept


def apply(root=None, busy=lambda: None, db=None, branch=BRANCH, pip=_pip, selfcheck=None, converge=False):
    """Bring this PC to the latest tested release. Fast-forward when the PC is a clean older release; if it differs in any other way
    (edited program files, own commits, another branch) it is converged to the release ONLY when converge=True, after saving what differed."""
    root = Path(root or paths.CODE_ROOT)
    why = busy()
    if why:
        raise UpdateError(why)
    info = check(root, branch)
    if info["up_to_date"] and info["state"] == "clean":
        return {"updated": False, "version": info["current"], "message": "Already up to date."}
    if info["state"] != "clean" and not converge:
        what = {"dirty": "program files were changed on this PC", "ahead": "this PC has versions that are not in the release",
                "diverged": "this PC and the release have both changed", "other_branch": f"this PC is not on the '{branch}' branch"}[info["state"]]
        raise UpdateError(f"{what}. Replacing this PC's version with the release is possible; what differs is saved first and nothing of your own data "
                          "(buyers, formats, ERP login, history) is touched.", converge_needed=True)
    sig = verify_release(root, f"{REMOTE}/{branch}")
    old = _git(root, "rev-parse", "HEAD")
    back_to = cur_branch_name(root, old)
    ts = time.strftime("%Y%m%d-%H%M%S")
    db_backup = None
    if db is not None:
        try:
            (paths.DATA / "backups").mkdir(parents=True, exist_ok=True)
            import sqlite3
            tgt = sqlite3.connect(str(paths.DATA / "backups" / f"pre-update-{ts}.db"))
            with db.lock:
                db.conn.backup(tgt)
            tgt.close()
            db_backup = str(paths.DATA / "backups" / f"pre-update-{ts}.db")
        except Exception as e:                       # a failed backup must stop the update: the database is the one irreplaceable thing
            raise UpdateError(f"could not back up the database first, nothing was changed: {e}")
    from . import selffix
    repair = selffix.revert(root)                    # the release replaces a repair; put back below if the update is undone
    kept = _preserve(root, ts) if info["state"] != "clean" else []
    new_reqs = False
    try:
        if info["state"] == "clean":
            _git(root, "merge", "--ff-only", f"{REMOTE}/{branch}")
        else:
            _git(root, "checkout", "-f", "-B", branch, f"{REMOTE}/{branch}")
        changed = _git(root, "diff", "--name-only", old, "HEAD").splitlines()
        new_reqs = any(c.startswith("requirements") for c in changed)
        if new_reqs:
            pip(root)
        if selfcheck:
            selfcheck()
        else:
            r = subprocess.run([_python(), "-m", "erpflow.selfcheck"], cwd=root, capture_output=True, text=True, timeout=180)
            if r.returncode != 0:
                raise UpdateError((r.stdout + r.stderr).strip()[-400:])
    except Exception as e:
        try:
            _git(root, "checkout", "-f", "-B", back_to, old)
        except UpdateError:
            _git(root, "reset", "--hard", old)
        warn = ""
        try:                                              # packages installed for the new version are put back to what the old version needs
            if new_reqs:
                pip(root)
        except Exception as pe:
            warn = f" (could not reinstall the old packages: {pe})"
        selffix.reapply(root, repair)
        raise UpdateError(f"update undone, the old version is back. Reason: {e}{warn}")
    h = _history(); h.append({"from": old, "to": _git(root, "rev-parse", "HEAD"), "ts": time.time(), "version": version(root), "kept": kept, "db_backup": db_backup, "signature": sig}); _save_history(h)
    msg = f"Updated to version {version(root)}."
    if kept:
        msg += " What differed on this PC was saved: " + "; ".join(kept) + "."
    return {"updated": True, "version": version(root), "message": msg, "kept": kept}


def cur_branch_name(root, commit):
    """The branch to return to when an update is undone: the one that was checked out, else the release branch."""
    try:
        b = _git(root, "rev-parse", "--abbrev-ref", "HEAD")
        return b if b != "HEAD" else BRANCH
    except UpdateError:
        return BRANCH


def _copy_db(src, dst):
    """Through sqlite, not by deleting files: on Windows an open database cannot be deleted, and the newest rows sit in its -wal file."""
    a, b = sqlite3.connect(str(src)), sqlite3.connect(str(dst))
    try:
        a.backup(b)
    finally:
        a.close()
        b.close()


def rollback(root=None, busy=lambda: None, restore_data=False, pip=_pip):
    """Back to the version before the last update. If that update changed the DATA format, the older program could not read this PC's
    data: that is refused unless restore_data=True, which puts back the database as it was just before the update (orders entered since
    then are NOT in it; the current database is kept aside)."""
    root = Path(root or paths.CODE_ROOT)
    why = busy()
    if why:
        raise UpdateError(why)
    h = _history()
    if not h:
        raise UpdateError("there is no earlier version recorded on this PC")
    from . import selffix
    selffix.revert(root)
    if _dirty(root):
        raise UpdateError("program files were changed on this PC: nothing was changed")
    last = h[-1]
    stored, older = _stored_schema(), _schema_at(root, last["from"])
    restore_from = None
    if stored is not None and older is not None and stored > older:
        bk = last.get("db_backup")
        if not restore_data:
            raise UpdateError("the last update changed how data is stored, so the older version could not read this PC's data. "
                              "Going back is only possible by also putting back the data as it was before the update, which loses everything "
                              "entered since. If you really want that: rollback.bat --restore-data (the current data is kept aside).")
        if not bk or not Path(bk).exists():
            raise UpdateError("the data from before the update is not available any more, so going back is not possible. Nothing was changed.")
        restore_from = Path(bk)
    old_reqs = _requirements_changed(root, last["from"], "HEAD")
    if restore_from:
        db = paths.DATA / "queue.db"
        aside = paths.DATA / f"queue-before-rollback-{time.strftime('%Y%m%d-%H%M%S')}.db"
        _copy_db(db, aside)
        _copy_db(restore_from, db)
    _git(root, "reset", "--hard", last["from"])
    h.pop()
    _save_history(h)
    note = ""
    if old_reqs:                                             # the packages of the newer version are replaced by what this version needs
        try:
            pip(root)
        except Exception as e:
            note = f" The old packages could not be reinstalled ({e}): run setup.bat."
    return {"version": version(root), "message": f"Back to version {version(root)}. (Do not update again until the developer says so.)" + note +
            (f" The data from before the update was put back; the newer data is in {aside.name}." if restore_from else "")}


def ask_to_quit(port):
    """Ask a running ERP Autoflow to close properly. -> None (closed, or not running) or why it must not be stopped now."""
    import urllib.error
    import urllib.request
    try:
        urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{port}/api/quit", data=b""), timeout=5).close()
    except urllib.error.HTTPError as e:
        if e.code in (400, 409):
            return json.loads(e.read().decode("utf-8", "replace")).get("detail", "a batch is running")
        try:                                   # an older running version has no /api/quit: ask what it is doing instead
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status", timeout=5) as r:
                st = json.load(r)
            if st.get("run_state") == "running" or st.get("current"):
                return "A batch is running: press Pause and wait until the current order is finished, then try again."
        except (OSError, ValueError):
            pass
    except OSError:
        pass                                   # nothing answers: not running (or frozen), restart.bat stops what is left
    return None


def main(argv=None):
    argv = argv or sys.argv[1:]
    cmd = argv[0] if argv else "check"
    if cmd == "quit":                          # restart.bat: no database is opened here
        from . import settings
        why = ask_to_quit(settings.load()["port"])
        if why:
            print("NOT RESTARTED:", why)
            print("(Only if the program is frozen:  restart.bat force)")
        return 1 if why else 0
    from .db import DB
    paths.ensure_dirs()
    db = DB()

    def busy():
        if db.one("SELECT 1 FROM batches WHERE status='running'") or db.one("SELECT 1 FROM files WHERE status='entering'"):
            return "A batch is running or an order is being entered: stop it first (Pause), then update."
        import socket
        from . import settings
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", settings.load()["port"])) == 0:
                return "ERP Autoflow is open. Close its window (wait one minute until it has quit), then update."
        return None
    try:
        if cmd == "check":
            i = check()
            print(f"This PC: version {i['current']}.  Latest: {i['latest']}.  " + ("Update available:\n  - " + "\n  - ".join(i["changes"]) if i["available"] else "Up to date."))
        elif cmd == "apply":
            print(apply(busy=busy, db=db, converge="--converge" in argv)["message"])
        elif cmd == "rollback":
            print(rollback(busy=busy, restore_data="--restore-data" in argv)["message"])
        else:
            print("usage: python -m erpflow.updater check|apply|rollback|quit")
            return 2
        return 0
    except UpdateError as e:
        print("NOT DONE:", e)
        if e.converge_needed:
            print("To replace this PC's version with the release anyway (what differs is saved first), run:  update.bat --converge")
        return 1


if __name__ == "__main__":
    sys.exit(main())
