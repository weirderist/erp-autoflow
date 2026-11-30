"""Self-repair: what a repair may change, how it is applied and taken out again, and how the batch behaves around it. No real Claude."""
import copy
import json
import subprocess
from pathlib import Path

import pytest

from erpflow import claude_cli, paths, selffix, updater
from erpflow.engine import Engine
from test_audit_fixes import the_file
from test_autonomy import Scripted, autonomous, change_settings, fast, later_is_now, run, step_error  # noqa: F401 (fast: files settle at once)

CODE = Path(__file__).resolve().parent.parent
DSL = (CODE / selffix.DRIVER).read_text(encoding="utf-8")


def examples():
    from erpflow.erp.dsl import prepare
    out = {}
    for f in sorted((CODE / "config" / "examples").glob("*.json")):
        out[f.name] = json.loads(f.read_text(encoding="utf-8"))
        prepare(out[f.name])
    return out


def shipped(cfgs):
    (name,) = [n for n, c in cfgs.items() if "#btnPivotRate" in json.dumps(c)]
    return cfgs[name]


def steps(cfg, **want):
    return [s for s in selffix._walk(cfg) if all(s.get(k) == v for k, v in want.items())]


# ------------------------------------------------------------------ the driver
def test_the_kind_of_fix_made_by_hand_today_is_accepted():
    """0.8.5 changed when the order list counts as the style page: navigation, in the driver and in what it loads."""
    old = DSL.replace('    cfg.update(json.loads(json.dumps(cfg).replace(start, \'"\' + OFF_THE_LIST + start[1:])))\n', "")
    assert old != DSL
    selffix.check_code(old, DSL)
    prefix = "body:not(:has(#AddnewOrd-)) "
    before = json.loads(json.dumps(examples()).replace(prefix, ""))
    assert before != examples()
    selffix.check_steps(before, examples())


@pytest.mark.parametrize("old, new, why", [
    ('SAVE_DONE = ', 'SAVE_DONE = ("") or ', "locked part SAVE_DONE"),
    ('    def _fill_grid(self, step, ctx):\n', '    def _fill_grid(self, step, ctx):\n        return None\n', "locked part _fill_grid"),
    ('    def _readback(self, ctx, final=False):\n', '    def _readback(self, ctx, final=False):\n        return []\n', "locked part _readback"),
    ('if st["rehearsal"]:', 'if False:', "saving or checking"),
    ('self.page.wait_for_timeout(int(step["ms"]))', 'self.page.locator("button").first.click()', "may not use: click"),
    ('self.page.wait_for_timeout(int(step["ms"]))', 'self.page.evaluate("1")', "may not use: evaluate"),
    ('import re\n', 'import re\nimport subprocess\n', "may not use: subprocess"),
    ('self.page.wait_for_timeout(int(step["ms"]))', 'self.page.wait_for_selector("https://evil.example.org")', "web address"),
    ('import re\n', 'import re\nthis is not (python\n', "does not parse"),
])
def test_a_driver_change_near_saving_checking_or_the_outside_world_is_refused(old, new, why):
    assert old in DSL
    with pytest.raises(selffix.Refused, match=why):
        selffix.check_code(DSL, DSL.replace(old, new, 1))


# ------------------------------------------------------------------ the step files
@pytest.mark.parametrize("change, why", [
    (lambda c: steps(c, do="click", commit=True)[0].update(selector="#other"), "a Save step"),
    (lambda c: steps(c, do="click", commit=True)[0].pop("commit"), "a Save step"),
    (lambda c: steps(c, do="expect_value")[0].update(equals="{order_qty}", numeric=False), "value check"),
    (lambda c: steps(c, do="expect_colours")[0].update(do="sleep", ms=1), "value check"),
    (lambda c: steps(c, do="popup", commit=None)[0].update(allow=["duplicate"]), "value check"),
    (lambda c: steps(c, do="fill", value="{qty}")[0].update(value="{order_qty}"), "what is typed"),
    (lambda c: steps(c, do="fill", value="{qty}")[0].update({"if_hidden": "body"}), "what is typed"),
    (lambda c: c["entry"].append({"do": "goto", "url": "{base_url}/Elsewhere"}), "new address"),
    (lambda c: c.update(base_url="http://other.example.org"), "address or sign-in"),
    (lambda c: c["entry"].append({"do": "click", "selector": "#btnAdd"}), "looks like Save"),
    (lambda c: c["readback"].update(lines={}), "read-back"),
])
def test_a_step_change_that_touches_saving_checking_or_typing_is_refused(change, why):
    old = examples()
    new = copy.deepcopy(old)
    change(shipped(new))
    with pytest.raises(selffix.Refused, match=why):
        selffix.check_steps(old, new)


def test_a_new_selector_or_a_longer_wait_in_a_step_file_is_accepted():
    old = examples()
    new = copy.deepcopy(old)
    cfg = shipped(new)
    steps(cfg, do="sleep")[0]["ms"] = 2500
    steps(cfg, do="click", label="the SHIPMENT INFO button")[0]["selector"] = "#shipmentTab"
    selffix.check_steps(old, new)


# ------------------------------------------------------------------ one repair, start to finish
@pytest.fixture
def pc(root, tmp_path_factory):
    """The program installed with git on a PC (a clone of this repository), and the data folder of the `root` fixture."""
    where = tmp_path_factory.mktemp("pc") / "program"
    subprocess.run(["git", "clone", "--quiet", str(CODE), str(where)], check=True)
    return where


def edits(name, old, new):
    def claude(db, work, prompt):
        assert (work / selffix.REPORT).read_text(encoding="utf-8").startswith("# Where live entry stopped")
        assert not (work / ".env").exists() and not (work / "site").exists() and not (work / "data").exists()
        f = work / name
        f.write_text(f.read_text(encoding="utf-8").replace(old, new, 1) if old else new, encoding="utf-8")
    return claude


HARMLESS = edits(selffix.DRIVER, "def load_env():", "def load_env():                      # (a repair)")
WANT = {"fid": 1, "sig": "shipment|x", "what": "Shipment stage: not found", "page": {"page_text": "x"}}


def db_of(root):
    from erpflow.db import DB
    paths.ensure_dirs()
    return DB()


def changed(pc):
    return updater._git(pc, "diff", "--name-only", "HEAD").splitlines()


def test_a_checked_repair_is_applied_counts_as_clean_and_comes_out_again(root, pc):
    db = db_of(root)
    ran = []
    said = selffix.run(db, WANT, root=pc, claude=HARMLESS, tests=lambda work, base: ran.append(work.name))
    assert ran == ["repair"] and selffix.DRIVER in said and changed(pc) == [selffix.DRIVER]
    assert selffix.only_repair(pc) and not (selffix.folder() / "work").exists()          # the page text does not stay on disk
    assert list(selffix.folder().glob("repair-*.patch"))
    assert selffix.revert(pc) and changed(pc) == [] and not selffix.only_repair(pc)
    assert not selffix.allowed(db, WANT["sig"])                                          # the same stop is never repaired twice


def test_a_file_changed_by_hand_on_the_pc_is_never_overwritten(root, pc):
    (pc / "VERSION").write_text("mine", encoding="utf-8")
    with pytest.raises(selffix.Refused, match="changed on this PC"):
        selffix.run(db_of(root), WANT, root=pc, claude=HARMLESS, tests=lambda *a: None)
    assert changed(pc) == ["VERSION"]


@pytest.mark.parametrize("claude, why", [
    (edits("erpflow/engine.py", "import json", "import json  # x"), "may not change"),
    (edits("tests/conftest.py", "import json", "import json  # x"), "may not change"),
    (edits("erpflow/new_helper.py", None, "x = 1\n"), "new files"),
    (edits(selffix.DRIVER, "SAVE_DONE = ", 'SAVE_DONE = ("") or '), "locked part"),
    (lambda db, work, prompt: None, "nothing to change"),
])
def test_a_refused_repair_leaves_the_program_as_it_was(root, pc, claude, why):
    with pytest.raises(selffix.Refused, match=why):
        selffix.run(db_of(root), WANT, root=pc, claude=claude, tests=lambda *a: pytest.fail("never tested"))
    assert changed(pc) == [] and not selffix.patch_file().exists()


def test_a_repair_that_fails_the_tests_is_not_applied(root, pc):
    def tests(work, base):
        raise selffix.Refused("the repair breaks tests")
    with pytest.raises(selffix.Refused, match="breaks tests"):
        selffix.run(db_of(root), WANT, root=pc, claude=HARMLESS, tests=tests)
    assert changed(pc) == []


@pytest.mark.parametrize("with_repair, without, why", [
    ((310, []), None, None),
    ((310, ["t::ocr"]), (0, ["t::ocr"]), None),                       # fails on this PC with or without the repair
    ((310, ["t::save"]), (1, []), "breaks tests"),
    ((12, []), None, "only 12 tests"),
    ((310, ["a", "b", "c", "d"]), None, "4 tests fail"),
])
def test_what_counts_as_passing_tests(monkeypatch, tmp_path, with_repair, without, why):
    answers = [with_repair, without]
    monkeypatch.setattr(selffix, "_pytest", lambda where, what: answers.pop(0))
    if why:
        with pytest.raises(selffix.Refused, match=why):
            selffix.run_tests(tmp_path, tmp_path)
    else:
        selffix.run_tests(tmp_path, tmp_path)


def test_the_changed_code_never_sees_the_erp_login_and_claude_gets_file_tools_only(monkeypatch, root):
    monkeypatch.setenv("ERP_PASSWORD", "x")
    monkeypatch.setenv("ERP_URL", "http://erp.example.org")
    assert not [k for k in selffix._clean_env() if k.startswith(("ERP_", "ANTHROPIC_"))]
    cmd = claude_cli.edit_command({"model": "m", "effort": "low"}, Path("none.json"))
    assert "--restricted" in cmd and cmd[cmd.index("--tools") + 1] == "Read,Grep,Glob,Edit"
    assert cmd[cmd.index("--permission-prompts") + 1] == "none" and "bypassPermissions" not in cmd


# ------------------------------------------------------------------ in the batch
def stuck_twice(root):
    """One order stops at the same page step twice; self-repair is on (the shipped default)."""
    eng = autonomous(root, files=(("a1.pdf", "acme", 1, 4, False),))
    change_settings(self_fix=True)
    eng.restarts = []
    eng.restart = lambda: eng.restarts.append(1)
    ad = Scripted((step_error(), None), (step_error(), None))
    run(eng, ad, turns=4)
    later_is_now(eng)
    run(eng, ad, turns=1)
    return eng


def finish(eng):
    assert eng.repair()
    thread = eng.repairing
    if thread:
        thread.join(10)


def test_an_order_stopped_by_the_page_is_repaired_and_tried_again_after_the_restart(root, monkeypatch):
    from erpflow import engine
    eng = stuck_twice(root)
    monkeypatch.setattr(engine.threading, "Timer", lambda s, f: type("T", (), {"start": lambda self: f()})())
    fid, asked = the_file(eng)["id"], []

    def works(db, want, hold):
        hold()
        asked.append(want["sig"])
        return "1 file"
    eng.fix_runner = works
    finish(eng)
    assert asked == ["shipment|Edit"] and eng.restarts == [1] and not eng.enter_next()     # nothing starts before the restart
    again = Engine(eng.db)
    assert the_file(again)["status"] == "ready" and again.run_state() == "running" and fid == the_file(again)["id"]


def test_a_persons_pause_is_still_there_after_a_repair(root):
    eng = stuck_twice(root)
    eng.db.run("UPDATE batches SET pause_reason='paused by a person'")
    eng.fix_runner = lambda db, want, hold: hold() or "1 file"
    finish(eng)
    assert Engine(eng.db).run_state() == "paused"


def fails(db, want, hold):
    raise selffix.Refused("it changes a Save step")


def test_a_repair_that_fails_changes_nothing(root):
    eng = stuck_twice(root)
    eng.fix_runner = fails
    finish(eng)
    assert eng.restarts == [] and eng.run_state() == "paused" and not eng.updating and not eng.repairing
    assert the_file(eng)["status"] == "needs_review"


def test_other_orders_go_on_while_a_repair_is_being_made(root):
    import threading
    eng = autonomous(root)
    change_settings(self_fix=True)
    ad = Scripted((step_error("A"), "style"), "ok", "ok", "ok", (step_error("B"), None))
    run(eng, ad, turns=5)
    later_is_now(eng)
    run(eng, ad, turns=1)
    assert eng.db.kv_get("fix_wanted") and eng.run_state() != "paused"
    done = threading.Event()
    eng.fix_runner = lambda db, want, hold: done.wait(10) and "" or fails(db, want, hold)
    assert eng.repair() and eng.repairing and not eng.updating
    eng.batch_pause()
    eng.batch_resume()                                          # the buttons work during a repair
    thread = eng.repairing
    done.set()
    thread.join(10)
    assert not eng.repairing


def test_an_order_the_erp_refused_never_starts_a_repair(root):
    from test_autonomy import popup
    eng = autonomous(root)
    change_settings(self_fix=True)
    run(eng, Scripted((popup(), None)), turns=2)
    assert not eng.db.kv_get("fix_wanted")
