"""Claude checks the first order of every format before each Save, once; and nothing repeats the same work for ever."""
import json
import time

import pytest

from erpflow import claude_cli, firstcheck, paths, recipe, settings
from erpflow.erp.base import Adapter, CheckStop, EntryResult, StructuralError
from test_audit_fixes import one_ready, the_file
from test_engine import StubClaude, drop, make_engine, settle

TWO = (("a1.pdf", "acme", 1, 4, False), ("a2.pdf", "acme", 2, 4, False))
GOOD = {"ok": True, "problems": [], "instructions": "", "pdf_reading_wrong": False, "corrections": []}


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(time, "time", lambda t=time.time: t() + 5)


class Erp(Adapter):
    """Saves in two steps and asks for approval before each, like the browser adapter."""
    supports_check = True
    before_save = None

    def __init__(self):
        self.saves = []

    def enter(self, values, rehearsal, abort, tag, **kw):
        committed = False
        for stage in ("post", "style"):
            if rehearsal:
                break
            try:
                if self.before_save:
                    self.before_save({"stage": stage, "form": "Qty = 5"})
            except CheckStop as e:
                e.committed = committed
                raise
            self.saves.append((values["header"]["po_number"], stage))
            committed = True
        return EntryResult(ok=True, rehearsal=rehearsal, committed=committed, erp_ref="X", readback={}, mismatches=[], message="saved")


def checking(root, replies, files=TWO):
    """An engine whose next orders go to a checking ERP; `replies` are Claude's answers in order."""
    cfg = json.loads((paths.CONFIG / "settings.json").read_text())
    cfg["first_entry_check"] = True
    (paths.CONFIG / "settings.json").write_text(json.dumps(cfg))
    settings._cache.update(mtime=None, value=None, root=None)
    eng = one_ready(root, files)
    erp, asked = Erp(), []

    def checker(db, system, prompt, schema):
        asked.append(prompt)
        r = replies[min(len(asked) - 1, len(replies) - 1)]
        if isinstance(r, Exception):
            raise r
        return r
    eng.adapter_factory, eng.checker, eng.check_ready = lambda: erp, checker, lambda: None
    return eng, erp, asked


def statuses(eng):
    return [r["status"] for r in eng.db.all("SELECT status FROM files ORDER BY id")]


def one_format():
    return recipe.load_formats()[0].format_id


def test_the_first_order_is_checked_before_every_save_and_never_again(root):
    eng, erp, asked = checking(root, [GOOD])
    eng.enter_next()
    eng.enter_next()
    assert statuses(eng) == ["entered", "entered"] and len(erp.saves) == 4
    assert len(asked) == 2                                                    # two Saves of the first order; none for the second
    assert firstcheck.passed(eng.db, one_format()) and "VALUES BEING ENTERED" in asked[0] and "Qty = 5" in asked[0]
    from fastapi.testclient import TestClient
    from erpflow.server import create_app
    with TestClient(create_app(eng, start_threads=False)) as c:
        assert c.get("/api/formats").json()[0]["check"]["state"] == "passed"


def test_a_problem_stops_before_save_and_keeps_the_instructions(root):
    bad = {"ok": False, "problems": ["quantity differs"], "instructions": "Type the quantity from the Total column.",
           "pdf_reading_wrong": False, "corrections": [{"where": "header", "field": "po_number", "value": "NOT-ON-THE-PAGE-1"}]}
    eng, erp, asked = checking(root, [bad])
    before = json.loads(the_file(eng)["extracted_json"])["header"]["po_number"]
    eng.enter_next()
    f = the_file(eng)
    assert erp.saves == [] and f["status"] == "needs_review" and eng.run_state() == "paused"
    assert "quantity differs" in f["reason"] and "Total column" in f["reason"]
    assert json.loads(f["extracted_json"])["header"]["po_number"] == before        # a correction that is not on the PDF is not used
    rec = firstcheck.record(eng.db, one_format())
    assert rec["state"] == "problems found" and "Total column" in rec["notes"][0]
    for _ in range(3):                                                             # nothing is retried by itself
        eng.enter_next()
    assert len(asked) == 1 and erp.saves == []
    eng.batch_resume()
    eng.enter_next()                                                               # the next order of the format is checked too, with the note
    assert len(asked) == 2 and "Total column" in asked[1]


def test_a_problem_at_a_later_save_is_reported_as_after_save(root):
    eng, erp, asked = checking(root, [GOOD, {**GOOD, "ok": False, "problems": ["wrong colour"], "pdf_reading_wrong": True}])
    eng.enter_next()
    f = the_file(eng)
    assert len(erp.saves) == 1 and f["status"] == "needs_review" and "AFTER Save" in f["reason"]
    assert not eng.db.all("SELECT * FROM proposals WHERE kind='repair'")          # partly saved: no re-reading of this order
    for _ in range(3):
        eng.enter_next()
    assert len(erp.saves) == 1 and not firstcheck.passed(eng.db, one_format())


@pytest.mark.parametrize("reply", [claude_cli.ClaudeUnavailable("not signed in"), {"nonsense": 1}])
def test_when_claude_cannot_answer_nothing_is_saved_and_the_order_waits(root, reply):
    eng, erp, asked = checking(root, [reply])
    eng.enter_next()
    assert erp.saves == [] and the_file(eng)["status"] == "ready" and eng.run_state() == "paused"
    assert "Claude could not check" in eng.active_batch()["pause_reason"]


def test_a_usage_limit_pauses_before_anything_is_typed(root):
    eng, erp, asked = checking(root, [GOOD])
    eng.check_ready = lambda: "Claude's usage limit is reached for now."
    eng.enter_next()
    assert erp.saves == [] and asked == [] and the_file(eng)["status"] == "ready" and "usage limit" in eng.active_batch()["pause_reason"]
    assert eng.enter_next() is False


def test_practice_never_asks_and_does_not_note_the_format(root):
    eng, erp, asked = checking(root, [GOOD])
    eng.set_rehearsal(True)
    eng.enter_next()
    assert asked == [] and not firstcheck.passed(eng.db, one_format())


def test_a_misread_pdf_asks_claude_to_rewrite_the_format_and_the_request_survives(root):
    eng, erp, asked = checking(root, [{**GOOD, "ok": False, "problems": ["style misread"], "pdf_reading_wrong": True}], TWO[:1])
    eng.enter_next()
    (p,) = eng.db.all("SELECT * FROM proposals WHERE kind='repair'")
    eng._prune_and_watch_formats()
    eng._prune_and_watch_formats()
    assert eng.db.one("SELECT status FROM proposals WHERE id=?", (p["id"],))["status"] == "waiting"
    old = p["base_format"]
    eng.db.update("proposals", p["id"], status="awaiting_approval", draft_a=json.dumps(StubClaude()(None, "", "").model_dump()))
    new = eng.approve_proposal(p["id"], "a", "ACME Apparel")
    assert new != old and [r.format_id for r in recipe.load_formats()] == [new]      # the broken one is replaced, not repaired again
    assert not firstcheck.passed(eng.db, new)


def test_approving_a_format_never_queues_a_skipped_order_again(root):
    eng, erp, asked = checking(root, [{**GOOD, "ok": False, "problems": ["x"], "pdf_reading_wrong": True}], TWO[:1])
    eng.enter_next()
    (p,) = eng.db.all("SELECT * FROM proposals WHERE kind='repair'")
    eng.review_file(the_file(eng)["id"], "skip")
    eng.db.update("proposals", p["id"], status="awaiting_approval", draft_a=json.dumps(StubClaude()(None, "", "").model_dump()))
    eng.approve_proposal(p["id"], "a", "ACME Apparel")
    assert the_file(eng)["status"] == "skipped"


# ------------------------------------------------------------------ in the browser: no click until it is approved
def test_the_browser_asks_before_the_save_click_and_never_reads_password_boxes(root):
    pw = pytest.importorskip("playwright.sync_api")
    from erpflow.erp.dsl import PlaywrightAdapter
    a = PlaywrightAdapter()
    seen = []
    with pw.sync_playwright() as p:
        b = p.chromium.launch()
        a.page = b.new_page()
        a.page.set_content("<label for=q>Quantity</label><input id=q value=12><input type=password value=donotread><input type=hidden value=hid>"
                           "<table><tr><th>Color</th><th>38</th></tr><tr><td>Black</td><td><input value=7></td></tr></table>"
                           "<button id=save onclick='window.saved=1'>Save</button>")
        step = [{"do": "click", "selector": "#save", "commit": True}]
        st = {"rehearsal": False, "committed": False, "abort": None, "vars": {}}

        def refuse(snapshot):
            seen.append(snapshot["form"])
            raise CheckStop("no")
        a.before_save = refuse
        with pytest.raises(CheckStop):
            a._steps(step, {}, st)
        assert a.page.evaluate("window.saved || 0") == 0 and st["committed"] is False
        form = seen[0]
        assert "Quantity = 12" in form and "column 38] = 7" in form and "donotread" not in form and "= hid" not in form
        a.before_save = lambda s: None
        a._steps(step, {}, st)
        assert a.page.evaluate("window.saved") == 1
        b.close()


# ------------------------------------------------------------------ nothing repeats for ever
def test_a_pdf_that_crashes_the_reader_is_not_read_again_and_again(root, monkeypatch):
    drop([("a1.pdf", "acme", 1, 4, False)])
    eng = make_engine(root)
    eng.scan_inbox()
    calls = []

    def crash(*a, **k):
        calls.append(1)
        raise RuntimeError("boom")
    monkeypatch.setattr("erpflow.fingerprint.best_match", crash)
    for _ in range(4):
        eng.analyze_pending(5)
    assert len(calls) == 1 and the_file(eng)["status"] == "error"


def test_a_format_request_that_crashes_waits_for_a_person(root, monkeypatch):
    drop([("a1.pdf", "acme", 1, 4, False)])
    eng = make_engine(root)
    settle(eng)
    eng.set_run_state("running")

    def crash(*a, **k):
        raise RuntimeError("boom")
    monkeypatch.setattr(claude_cli, "build_request", crash)
    assert eng.process_proposals() is True and eng.process_proposals() is False
    assert eng.db.one("SELECT status FROM proposals")["status"] == "needs_paste"


def test_an_order_that_cannot_be_prepared_goes_to_a_person_once(root, monkeypatch):
    eng = one_ready(root, TWO)

    def crash(*a, **k):
        raise RuntimeError("boom")
    monkeypatch.setattr("erpflow.validate.po_key", crash)
    assert eng.enter_next() is True
    assert statuses(eng) == ["needs_review", "ready"] and eng.run_state() == "paused"


def test_an_entry_that_keeps_failing_before_save_stops_after_three_tries(root):
    class Fails(Adapter):
        def enter(self, *a, **kw):
            raise StructuralError("page changed")
    eng = one_ready(root)
    eng.adapter_factory = Fails
    for _ in range(6):
        eng.set_run_state("running")
        eng.enter_next()
    assert the_file(eng)["status"] == "failed"                                      # three tries in all, then a person
    assert eng.db.one("SELECT COUNT(*) n FROM entries")["n"] == 3


def test_after_a_stop_a_persons_approval_saves_without_asking_again(root):
    bad = {**GOOD, "ok": False, "problems": ["a box the ERP fills differs"]}
    eng, erp, asked = checking(root, [bad])
    eng.enter_next()
    assert "without asking Claude again" in the_file(eng)["reason"] and erp.saves == []
    assert eng.review_file(the_file(eng)["id"], "approve", override=True) == []
    eng.batch_resume()
    eng.enter_next()
    eng.enter_next()
    assert statuses(eng) == ["entered", "entered"] and len(asked) == 1 and firstcheck.passed(eng.db, one_format())


def test_claude_is_told_which_boxes_the_program_filled_and_to_judge_only_those(root):
    import make_samples as ms
    from erpflow import pdfread
    ms.build(paths.INBOX, [("a1.pdf", "acme", 1, 3, False)])
    prompt = firstcheck.prompt_for(pdfread.read_pdf(paths.INBOX / "a1.pdf"), {"header": {}, "lines": []},
                                   {"stage": "style", "form": "Rate = 6.34", "filled": ["Style = ST1", "Season = 155"]}, [])
    assert "(judge only these)\n- Style = ST1\n- Season = 155" in prompt
    assert "NOT in the list is never a reason to stop" in firstcheck.SYSTEM
