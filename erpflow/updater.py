"""Updates from the public repository, without a login and without touching company data.

Only files tracked by git change. site/, data/, .env, inbox/, queue/, archive/ are never part of the repository, so an update cannot
touch buyers, formats, the ERP login, history or the database. The PC follows ONE branch (default "release") which the developer
moves forward only when a version has been tested; fast-forward only, so the PC can never end up with a mixed or merged state.

  python -m erpflow.updater check | apply | rollback        (also used by update.bat / rollback.bat and the Settings page)
"""
import json
import os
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
    return {"available": head != remote or state != "clean", "state": state,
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


def _pip(root, run=subprocess.run):
    r = run([sys.executable, "-m", "pip", "install", "-r", "requirements.txt", "--disable-pip-version-check"], cwd=root, capture_output=True, text=True, timeout=900)
    if r.returncode != 0:
        raise UpdateError("installing the new packages failed: " + (r.stderr or r.stdout)[-300:])


def _preserve(root, ts):
    """Before this PC is brought back in line with the release: keep whatever differs, so nothing is ever lost.
    Edited program files -> data/local_changes/<ts>.patch ; own commits -> branch local-backup-<ts>."""
    kept = []
    if _dirty(root):
        d = paths.DATA / "local_changes"
        d.mkdir(parents=True, exist_ok=True)
        patch = d / f"{ts}.patch"
        patch.write_text(_git(root, "diff", "HEAD"), encoding="utf-8")
        kept.append(str(patch))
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
    old = _git(root, "rev-parse", "HEAD")
    back_to = cur_branch_name(root, old)
    ts = time.strftime("%Y%m%d-%H%M%S")
    if db is not None:
        try:
            (paths.DATA / "backups").mkdir(parents=True, exist_ok=True)
            import sqlite3
            tgt = sqlite3.connect(str(paths.DATA / "backups" / f"pre-update-{ts}.db"))
            with db.lock:
                db.conn.backup(tgt)
            tgt.close()
        except Exception as e:                       # a failed backup must stop the update: the database is the one irreplaceable thing
            raise UpdateError(f"could not back up the database first, nothing was changed: {e}")
    kept = _preserve(root, ts) if info["state"] != "clean" else []
    try:
        if info["state"] == "clean":
            _git(root, "merge", "--ff-only", f"{REMOTE}/{branch}")
        else:
            _git(root, "checkout", "-f", "-B", branch, f"{REMOTE}/{branch}")
        changed = _git(root, "diff", "--name-only", old, "HEAD").splitlines()
        if any(c.startswith("requirements") for c in changed):
            pip(root)
        if selfcheck:
            selfcheck()
        else:
            r = subprocess.run([sys.executable, "-m", "erpflow.selfcheck"], cwd=root, capture_output=True, text=True, timeout=180)
            if r.returncode != 0:
                raise UpdateError((r.stdout + r.stderr).strip()[-400:])
    except Exception as e:
        try:
            _git(root, "checkout", "-f", "-B", back_to, old)
        except UpdateError:
            _git(root, "reset", "--hard", old)
        raise UpdateError(f"update undone, the old version is back. Reason: {e}")
    h = _history(); h.append({"from": old, "to": _git(root, "rev-parse", "HEAD"), "ts": time.time(), "version": version(root), "kept": kept}); _save_history(h)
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


def rollback(root=None, busy=lambda: None):
    root = Path(root or paths.CODE_ROOT)
    why = busy()
    if why:
        raise UpdateError(why)
    h = _history()
    if not h:
        raise UpdateError("there is no earlier version recorded on this PC")
    if _dirty(root):
        raise UpdateError("program files were changed on this PC: nothing was changed")
    last = h.pop()
    _git(root, "reset", "--hard", last["from"])
    _save_history(h)
    return {"version": version(root), "message": f"Back to version {version(root)}. (Do not update again until the developer says so.)"}


def main(argv=None):
    argv = argv or sys.argv[1:]
    cmd = argv[0] if argv else "check"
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
            print(rollback(busy=busy)["message"])
        else:
            print("usage: python -m erpflow.updater check|apply|rollback")
            return 2
        return 0
    except UpdateError as e:
        print("NOT DONE:", e)
        if e.converge_needed:
            print("To replace this PC's version with the release anyway (what differs is saved first), run:  update.bat --converge")
        return 1


if __name__ == "__main__":
    sys.exit(main())
