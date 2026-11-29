"""Updates through git. The PC only ever follows the tested `release` branch. Whatever state the PC is in, an update either ends with the
exact release (what differed is saved first) or is undone completely; the company's own files and data are never touched."""
import shutil
import subprocess

import pytest

from erpflow import paths, updater
from erpflow.db import DB

pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="git not installed")


def git(cwd, *a):
    r = subprocess.run(["git", "-c", "user.email=a@example.com", "-c", "user.name=t", *a], cwd=cwd, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


@pytest.fixture
def pair(root, tmp_path):
    origin, dev, pc = tmp_path / "origin.git", tmp_path / "dev", tmp_path / "pc"
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True)
    subprocess.run(["git", "clone", "-q", str(origin), str(dev)], check=True, capture_output=True)
    git(dev, "checkout", "-q", "-b", "release")
    (dev / "VERSION").write_text("1.0.0\n"); (dev / "requirements.txt").write_text("fastapi\n"); (dev / "app.py").write_text("print(1)\n")
    (dev / "erpflow").mkdir(); (dev / "erpflow" / "db.py").write_text("SCHEMA_VERSION = 3\n")
    git(dev, "add", "-A"); git(dev, "commit", "-qm", "v1"); git(dev, "push", "-q", "origin", "release")
    r = subprocess.run(["git", "clone", "-q", "-c", "core.autocrlf=false", "-b", "release", str(origin), str(pc)],   # the test PC's own
                       capture_output=True, text=True)                                                                  # git setting must not change bytes
    assert r.returncode == 0, r.stderr

    def publish(version, extra=None):
        (dev / "VERSION").write_text(version + "\n")
        for k, v in (extra or {}).items():
            (dev / k).parent.mkdir(parents=True, exist_ok=True)
            (dev / k).write_text(v)
        git(dev, "add", "-A"); git(dev, "commit", "-qm", f"release {version}"); git(dev, "push", "-q", "origin", "release")
    return dev, pc, publish


def ok():
    return None


def test_check_apply_and_rollback(pair):
    dev, pc, publish = pair
    assert updater.check(pc)["up_to_date"]
    publish("1.1.0")
    info = updater.check(pc)
    assert info["available"] and info["latest"] == "1.1.0" and info["changes"] == ["release 1.1.0"] and info["state"] == "clean"
    pips = []
    assert updater.apply(pc, pip=lambda r: pips.append(1), selfcheck=ok)["updated"] and updater.version(pc) == "1.1.0" and not pips
    assert updater.apply(pc, selfcheck=ok)["updated"] is False
    publish("1.2.0", {"requirements.txt": "fastapi\nnewpkg\n"})
    updater.apply(pc, pip=lambda r: pips.append(1), selfcheck=ok)
    assert pips == [1] and updater.version(pc) == "1.2.0"                                # new packages are installed only when they changed
    assert updater.rollback(pc)["version"] == "1.1.0" and updater.version(pc) == "1.1.0"


def test_a_batch_in_progress_blocks_the_update(pair):
    dev, pc, publish = pair
    publish("1.1.0")
    with pytest.raises(updater.UpdateError, match="batch is running"):
        updater.apply(pc, busy=lambda: "A batch is running", selfcheck=ok)
    assert updater.version(pc) == "1.0.0"


def test_edited_program_file_is_saved_then_replaced(pair):
    """Somebody edited a program file on the PC. The update asks, saves the edit as a patch, and ends with the exact release: no conflict possible."""
    dev, pc, publish = pair
    publish("1.1.0", {"app.py": "print(2)\n"})
    (pc / "app.py").write_text("print('my hotfix')\n")
    assert updater.check(pc)["state"] == "dirty"
    with pytest.raises(updater.UpdateError) as e:
        updater.apply(pc, selfcheck=ok)
    assert e.value.converge_needed and (pc / "app.py").read_text() == "print('my hotfix')\n"      # nothing changed without a yes
    res = updater.apply(pc, selfcheck=ok, converge=True)
    assert (pc / "app.py").read_text() == "print(2)\n" and updater.version(pc) == "1.1.0"
    patch = next((paths.DATA / "local_changes").glob("*.patch"))
    assert "my hotfix" in patch.read_text() and res["kept"]                                      # the edit is not lost


def test_pc_on_a_different_newer_or_other_branch_converges(pair):
    dev, pc, publish = pair
    publish("1.1.0")
    git(pc, "checkout", "-q", "-b", "main-copy")                                                   # e.g. somebody ran git checkout main
    (pc / "extra.py").write_text("x = 1\n"); git(pc, "add", "extra.py"); git(pc, "commit", "-qm", "local work")
    assert updater.check(pc)["state"] in ("other_branch", "diverged", "ahead")
    with pytest.raises(updater.UpdateError) as e:
        updater.apply(pc, selfcheck=ok)
    assert e.value.converge_needed
    updater.apply(pc, selfcheck=ok, converge=True)
    assert git(pc, "rev-parse", "--abbrev-ref", "HEAD") == "release" and updater.version(pc) == "1.1.0" and not (pc / "extra.py").exists()
    assert "local-backup" in git(pc, "branch")                                                    # the local commit is kept in a branch
    # own commits on the release branch itself (ahead / diverged)
    (pc / "more.py").write_text("y = 1\n"); git(pc, "add", "more.py"); git(pc, "commit", "-qm", "ahead")
    publish("1.2.0")
    assert updater.check(pc)["state"] == "diverged"
    updater.apply(pc, selfcheck=ok, converge=True)
    assert updater.version(pc) == "1.2.0" and not (pc / "more.py").exists()


def test_failed_check_undoes_the_update_and_company_data_survives(pair):
    dev, pc, publish = pair
    (pc / "site").mkdir(); (pc / "site" / "denylist.txt").write_text("secret buyer\n"); (pc / ".env").write_text("ERP_PASSWORD=x\n")     # untracked company data
    publish("1.1.0")

    def broken():
        raise RuntimeError("adapter uses a step this version does not know")
    with pytest.raises(updater.UpdateError, match="undone"):
        updater.apply(pc, selfcheck=broken)
    assert updater.version(pc) == "1.0.0" and git(pc, "rev-parse", "--abbrev-ref", "HEAD") == "release"
    updater.apply(pc, selfcheck=ok)
    assert updater.version(pc) == "1.1.0"
    assert (pc / "site" / "denylist.txt").read_text() == "secret buyer\n" and (pc / ".env").read_text() == "ERP_PASSWORD=x\n"


def test_database_is_backed_up_before_updating(pair, root):
    dev, pc, publish = pair
    db = DB(); db.event("info", "x")
    publish("1.1.0")
    updater.apply(pc, db=db, selfcheck=ok)
    assert list((paths.DATA / "backups").glob("pre-update-*.db"))


def test_data_from_a_newer_program_is_refused(root):
    from erpflow import db as dbm
    d = DB(); d.kv_set("schema_version", dbm.SCHEMA_VERSION + 1); d.conn.close()
    with pytest.raises(dbm.DataNewerThanProgram):
        DB()


def test_selfcheck_finds_unknown_steps_and_bad_formats(root):
    import json
    from erpflow import selfcheck
    assert selfcheck.problems() == []
    (paths.SITE).mkdir(parents=True, exist_ok=True)
    (paths.SITE / "erp_adapter.json").write_text(json.dumps({"entry": [{"do": "teleport"}, {"do": "for_each", "over": "lines", "steps": [{"do": "warp"}]}]}))
    (paths.FORMATS).mkdir(parents=True, exist_ok=True)
    (paths.FORMATS / "broken-v1.json").write_text("{not json")
    ps = selfcheck.problems()
    assert any("teleport" in p for p in ps) and any("warp" in p for p in ps) and any("broken-v1" in p for p in ps)


def test_update_endpoints(pair, root):
    from fastapi.testclient import TestClient
    from erpflow.server import create_app
    from test_batches import prep
    dev, pc, publish = pair
    eng = prep(root, [])
    app = create_app(eng, start_threads=False)
    app.state.restart = lambda: None
    c = TestClient(app)
    real = paths.CODE_ROOT
    paths.CODE_ROOT = pc
    try:
        publish("1.1.0")
        assert c.post("/api/update/check").json()["available"]
        eng.set_run_state("running")
        assert c.post("/api/update/apply").status_code == 400                                  # not while a batch runs
    finally:
        paths.CODE_ROOT = real
