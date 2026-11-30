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
        assert (work / "PAGE.html").read_text(encoding="utf-8") == PAGE and (work / "PAGE.jpg").read_bytes() == b"jpg"
        f = work / name
        f.write_text(f.read_text(encoding="utf-8").replace(old, new, 1) if old else new, encoding="utf-8")
    return claude


HARMLESS = edits(selffix.DRIVER, "def load_env():", "def load_env():                      # (a repair)")
PAGE = ("<html><head></head><body><button id=\"shipTab\">SHIPMENT INFO</button><button title=\"ShipAdd\">+</button>"
        "<button title=\"ShipAdd\">+</button><div data-erp-hidden=\"1\"><button id=\"ghost\">x</button></div>"
        "<script>document.body.innerHTML = ''</script></body></html>")
WANT = {"fid": 1, "sig": "shipment|x", "what": "Shipment stage: not found", "page": {"html": PAGE, "screenshot": b"jpg"}}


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


# ------------------------------------------------------------------ the real page is the judge
SHIP = {"do": "click", "selector": "#addship", "label": "the SHIPMENT INFO button"}


def ship_cfg(*ways, selector="#addship"):
    return {"a.json": {"entry": [{**SHIP, "selector": selector, "try": list(ways)}]}}


@pytest.mark.parametrize("text, why", [
    ("#shipTab", None),
    ("button[title=ShipAdd]:visible", None),
    ("#addship:visible", None),                                          # a name the program already used
    ("#shipmentButton", "uses #shipmentButton"),
    ("[title='Ship Menu']", "title=Ship Menu"),
])
def test_a_repair_may_not_invent_names_the_page_does_not_have(text, why):
    if why:
        with pytest.raises(selffix.Refused, match=why):
            selffix.check_grounded(["#addship"], ["#addship", text], PAGE)
    else:
        selffix.check_grounded(["#addship"], ["#addship", text], PAGE)


def test_the_saved_page_is_judged_without_its_scripts_and_hidden_things_do_not_count(root):
    change_settings(entry={"browser_channel": ""})
    assert selffix._on_page(PAGE, ["#shipTab", "button[title=ShipAdd]", "#ghost", "#nowhere", "text=SHIPMENT INFO", "###"]) == [1, 2, 0, 0, 1, 0]


@pytest.mark.parametrize("way, why", [("#shipTab", None), ("button[title=ShipAdd]", "exactly one thing"), ("#ghost", "exactly one thing")])
def test_a_changed_failing_step_must_find_exactly_one_thing_on_the_real_page(root, tmp_path, way, why):
    change_settings(entry={"browser_channel": ""})
    (tmp_path / "erpflow" / "erp").mkdir(parents=True)
    (tmp_path / selffix.DRIVER).write_text("x = 1\n", encoding="utf-8")
    want = {"page": {"html": PAGE, "step": SHIP, "values": {}}}
    old, new = ship_cfg(), ship_cfg(selector=way)
    if why:
        with pytest.raises(selffix.Refused, match=why):
            selffix.judge(want, tmp_path, tmp_path, old, new)
    else:
        selffix.judge(want, tmp_path, tmp_path, old, new)


def test_without_the_page_nothing_is_repaired(root, pc):
    with pytest.raises(selffix.Refused, match="no copy of the ERP page"):
        selffix.run(db_of(root), {**WANT, "page": None}, root=pc, claude=lambda *a: pytest.fail("never asked"))


def test_an_undone_repair_brings_back_what_was_there_before(root, pc):
    db = db_of(root)
    selffix.run(db, WANT, root=pc, claude=HARMLESS, tests=lambda *a: None)
    first = (pc / selffix.DRIVER).read_text(encoding="utf-8")
    again = edits(selffix.DRIVER, "def render(", "def render(")

    def second(db_, work, prompt):
        f = work / selffix.DRIVER
        f.write_text(f.read_text(encoding="utf-8").replace("def render(s, ctx, allow_missing=False):",
                                                           "def render(s, ctx, allow_missing=False):      # (second)"), encoding="utf-8")
    selffix.run(db, {**WANT, "sig": "other"}, root=pc, claude=second, tests=lambda *a: None)
    assert "(second)" in (pc / selffix.DRIVER).read_text(encoding="utf-8")
    selffix.undo(pc)
    assert (pc / selffix.DRIVER).read_text(encoding="utf-8") == first and selffix.only_repair(pc)
    selffix.undo(pc)
    assert changed(pc) == []


# ------------------------------------------------------------------ in the batch
def paged(name="Edit"):
    e = step_error(name)
    e.page = {"html": PAGE}
    e.step_key = ["shipment", "click", f"the {name} button"]
    return e


def on_trial(root, monkeypatch, then, done=()):
    """A repaired program starts again and types the order; `then` is what the ERP does."""
    from erpflow import engine
    eng = stuck_twice(root)
    monkeypatch.setattr(engine.threading, "Timer", lambda s, f: type("T", (), {"start": lambda self: f()})())
    eng.fix_runner = lambda db, want, hold: hold() or "1 file"
    finish(eng)
    selffix.folder().mkdir(parents=True, exist_ok=True)
    selffix.patch_file().write_text("a repair", encoding="utf-8")
    again = Engine(eng.db)
    again.undone, again.restarts = [], []
    again.undo_repair = lambda: again.undone.append(1)
    again.restart = lambda: again.restarts.append(1)
    ad = Scripted(then)
    ad.done_steps = set(done)
    run(again, ad, turns=1)
    return again


def test_a_repair_stays_when_the_order_goes_in(root, monkeypatch):
    eng = on_trial(root, monkeypatch, "ok")
    assert the_file(eng)["status"] == "entered" and eng.undone == [] and not eng.db.kv_get("fix_trial")


def test_a_repair_stays_when_the_failed_step_is_now_carried_out(root, monkeypatch):
    eng = on_trial(root, monkeypatch, (paged("Next"), None), done=[("shipment", "click", "the Edit button")])
    assert eng.undone == [] and eng.restarts == []


def test_a_repair_that_still_stops_at_the_same_step_is_removed(root, monkeypatch):
    eng = on_trial(root, monkeypatch, (paged(), None))
    assert eng.undone == [1] and eng.restarts == [1] and eng.updating and not eng.db.kv_get("fix_wanted")
    last = Engine(eng.db)
    assert not last.db.kv_get("fix_resume") and not last.db.kv_get("fix_trial")


def test_an_order_whose_value_the_erp_does_not_offer_never_asks_for_a_repair(root):
    eng = autonomous(root, files=(("a1.pdf", "acme", 1, 4, False),))
    change_settings(self_fix=True)
    first, second = paged(), paged()
    first.order_data = second.order_data = True
    ad = Scripted((first, None), (second, None))
    run(eng, ad, turns=4)
    later_is_now(eng)
    run(eng, ad, turns=1)
    assert not eng.db.kv_get("fix_wanted")


def test_a_stop_without_the_page_never_asks_for_a_repair(root):
    eng = autonomous(root, files=(("a1.pdf", "acme", 1, 4, False),))
    change_settings(self_fix=True)
    ad = Scripted((step_error(), None), (step_error(), None))
    run(eng, ad, turns=4)
    later_is_now(eng)
    run(eng, ad, turns=1)
    assert not eng.db.kv_get("fix_wanted")


def stuck_twice(root):
    """One order stops at the same page step twice; self-repair is on (the shipped default)."""
    eng = autonomous(root, files=(("a1.pdf", "acme", 1, 4, False),))
    change_settings(self_fix=True)
    eng.restarts = []
    eng.restart = lambda: eng.restarts.append(1)
    ad = Scripted((paged(), None), (paged(), None))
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
    ad = Scripted((paged("A"), "style"), "ok", "ok", "ok", (paged("B"), None))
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


def test_the_kept_page_has_no_hidden_or_password_values_and_judges_like_the_live_one(root):
    from playwright.sync_api import sync_playwright

    from erpflow.erp.dsl import PlaywrightAdapter
    change_settings(entry={"browser_channel": ""})
    a = PlaywrightAdapter()
    live = ("<style>.off{display:none}</style><input type=hidden name=token value=TOKEN123><div class=off><button id=ghost>x</button></div>"
            "<button id=shipTab>SHIPMENT INFO</button><input id=qty><div class=off><input type=password value=PASS123></div><script>1</script>")
    with sync_playwright() as p:
        browser = p.chromium.launch()
        a.page = browser.new_page()
        a.page.set_content(live)
        a.page.fill("#qty", "40")
        kept = a._evidence({"order_ref": "ERP-1", "base_url": "http://erp.example.org", "lines": [{"style_code": "ST100"}]}, {"vars": {}})
        assert "data-erp" not in a.page.content()                                  # the live page is left as it was
        a.page.set_content("<input type=password>")
        assert a._evidence({}, {"vars": {}}) is None                               # a sign-in page is never kept
        browser.close()
    assert "TOKEN123" not in kept["html"] and "PASS123" not in kept["html"] and "<script" not in kept["html"]
    assert 'data-erp-value="40"' in kept["html"] and kept["values"] == {"order_ref": "ERP-1", "style_code": "ST100"}
    assert selffix._on_page(kept["html"], ["#ghost", "#shipTab"]) == [0, 1]


# ------------------------------------------------------------------ repairs of this PC's own step settings
FAILED_STEP = {"do": "click", "label": "the SHIPMENT INFO button", "selector": "#addship"}


def match(label, do="click", **more):
    return {"stage": "shipment", "match": {"do": do, "label": label}, **more}


TO_THE_TAB = match("the SHIPMENT INFO button", set={"selector": "#shipTab"})


def says(*changes, also=None):
    def claude(db, work, prompt):
        assert "changes" in json.loads((work / selffix.REPAIR).read_text(encoding="utf-8"))
        (work / selffix.REPAIR).write_text(json.dumps({"changes": list(changes)}), encoding="utf-8")
        if also:
            also(db, work, prompt)
    return claude


@pytest.fixture
def real_steps(root):
    from erpflow.erp.dsl import repairs_file
    cfg = next(f.read_text(encoding="utf-8") for f in sorted((CODE / "config" / "examples").glob("*.json"))
               if "#btnPivotRate" in f.read_text(encoding="utf-8"))
    (paths.CONFIG / "erp_adapter.json").write_text(cfg, encoding="utf-8")
    change_settings(entry={"browser_channel": ""})
    return repairs_file()


def step_repair(root, pc, claude):
    want = {**WANT, "page": {**WANT["page"], "step": FAILED_STEP}}
    return selffix.run(db_of(root), want, root=pc, claude=claude, tests=lambda *a: pytest.fail("settings need no test run"))


def shipment_info_selector():
    from erpflow.erp.dsl import PlaywrightAdapter, _walk_steps
    a = PlaywrightAdapter()
    return {s["selector"] for s in _walk_steps(a.cfg["entry"]) if s.get("label") == "the SHIPMENT INFO button"}


def test_a_step_repair_is_data_on_this_pc_quick_to_apply_kept_over_updates_and_removable(root, pc, real_steps):
    assert shipment_info_selector() == {"#addship"}
    said = step_repair(root, pc, says(TO_THE_TAB))
    assert "1 change" in said and selffix.installed() and selffix.last_kind() == "steps"
    assert changed(pc) == [] and real_steps.exists() and shipment_info_selector() == {"#shipTab"}
    assert "#addship" in (paths.CONFIG / "erp_adapter.json").read_text(encoding="utf-8")      # the step file itself is untouched
    assert selffix.revert(pc) is None and real_steps.exists()                                 # an update takes only code repairs out
    selffix.undo(pc)
    assert not real_steps.exists() and not selffix.installed() and shipment_info_selector() == {"#addship"}


@pytest.mark.parametrize("change, why", [
    (match("SAVE", set={"selector": "#shipTab"}), "a Save step"),
    (match("Quantity", "fill", set={"value": "{order_qty}"}), "may set only"),
    (match("Quantity", "fill", set={"if_hidden": "body"}), "what is typed"),
    (match("the SHIPMENT INFO button", set={"optional": True}), "may set only"),
    (match("the SHIPMENT INFO button", set={"selector": "#madeUp"}), "which the ERP page does not have"),
    (match("the SHIPMENT INFO button", set={"selector": "button[title=ShipAdd]"}), "exactly one thing"),
    (match("the SHIPMENT INFO button", insert={"do": "click", "selector": "#btnAdd"}), "looks like Save"),
    (match("the SHIPMENT INFO button", insert={"do": "fill", "selector": "#shipTab"}), "may be inserted"),
    (match("the SHIPMENT INFO button", insert={"do": "click", "selector": "#shipTab", "commit": True}), "may be inserted"),
    (match("no such step", set={"selector": "#shipTab"}), "matches no step"),
    ({"stage": "shipment", "match": {"do": "click"}, "set": {"selector": "#shipTab"}}, "which step"),
])
def test_a_step_repair_that_touches_saving_typing_or_invents_things_is_refused(root, pc, real_steps, change, why):
    with pytest.raises(selffix.Refused, match=why):
        step_repair(root, pc, says(change))
    assert not real_steps.exists() and not selffix.installed()


@pytest.mark.parametrize("box, why", [("#qty", "into the box of Quantity"), ("#other", None)])
def test_a_repair_may_not_move_a_value_into_another_values_box(root, box, why):
    change_settings(entry={"browser_channel": ""})
    page = "<html><head></head><body><input id=qty><input id=allow><input id=other></body></html>"

    def fill(label, sel, value):
        return {"do": "fill", "label": label, "selector": sel, "value": value}
    old = {"entry": [fill("Quantity", "#qty", "{qty}"), fill("Allowance", "#allow", "{allowance}")]}
    new = {"entry": [old["entry"][0], fill("Allowance", box, "{allowance}")]}
    if why:
        with pytest.raises(selffix.Refused, match=why):
            selffix.check_boxes({"page": {"html": page}}, old, new)
    else:
        selffix.check_boxes({"page": {"html": page}}, old, new)


def test_a_repair_changes_either_the_program_or_the_settings(root, pc, real_steps):
    with pytest.raises(selffix.Refused, match="both"):
        step_repair(root, pc, says(TO_THE_TAB, also=HARMLESS))
    assert changed(pc) == [] and not real_steps.exists()


def test_a_damaged_repairs_file_is_ignored_and_a_repair_for_a_gone_step_does_nothing(root, real_steps):
    real_steps.parent.mkdir(parents=True, exist_ok=True)
    real_steps.write_text("{broken", encoding="utf-8")
    assert shipment_info_selector() == {"#addship"}
    real_steps.write_text(json.dumps({"changes": [match("a step an update removed", set={"selector": "#x"})]}), encoding="utf-8")
    assert shipment_info_selector() == {"#addship"}


def test_a_running_adapter_reads_a_step_repair_without_a_restart(root, real_steps):
    from erpflow.erp.dsl import PlaywrightAdapter, _walk_steps
    a = PlaywrightAdapter()
    real_steps.parent.mkdir(parents=True, exist_ok=True)
    real_steps.write_text(json.dumps({"changes": [TO_THE_TAB]}), encoding="utf-8")
    a.reload()
    assert "#shipTab" in [s.get("selector") for s in _walk_steps(a.cfg["entry"])]
    assert "#shipTab" not in json.dumps(a.source)                                    # never written back into the step file


def settings_fix(db, want, hold):
    hold()
    selffix.folder().mkdir(parents=True, exist_ok=True)
    selffix.record().write_text(json.dumps({"kind": "steps", "before": None}), encoding="utf-8")
    return "step settings: 1 change(s)"


def test_after_a_step_repair_the_order_is_tried_at_once_and_a_failing_repair_is_removed_without_a_restart(root):
    eng = stuck_twice(root)
    eng.fix_runner = settings_fix
    finish(eng)
    assert eng.restarts == [] and not eng.updating and eng.reload_steps
    assert the_file(eng)["status"] == "ready" and eng.run_state() == "running"
    undone, ad = [], Scripted((paged(), None))
    eng.adapter = None                      # the real one reads the steps again; this stand-in is swapped
    eng.undo_repair = lambda: undone.append(1)
    run(eng, ad, turns=1)
    assert undone == [1] and eng.restarts == [] and not eng.updating and eng.reload_steps and not eng.db.kv_get("fix_trial")


def test_pages_are_kept_from_an_order_that_went_in(root):
    eng = autonomous(root, files=(("a1.pdf", "acme", 1, 4, False),))
    kept = []
    ad = Scripted("ok")
    ad.keep_learned = lambda: kept.append(1)
    run(eng, ad, turns=1)
    assert kept == [1]
