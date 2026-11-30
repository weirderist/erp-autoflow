"""The default behaviour (pause_on_failure off): one stuck order never stops the others, what can safely wait is retried by itself, and
the batch pauses only when going on would be wrong. A step whose Save was pressed is still never typed again."""
import json
import time

import pytest

import make_samples as ms
from conftest import fixture_draft
from erpflow import paths, recipe, settings
from erpflow.erp.base import Adapter, EntryResult, OrderNotFound, StructuralError
from test_audit_fixes import one_ready
from test_engine import make_engine, settle

FOUR = tuple((f"a{n}.pdf", "acme", n, 4, False) for n in range(1, 5))


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(time, "time", lambda t=time.time: t() + 5)


def change_settings(**top):
    cfg = json.loads((paths.CONFIG / "settings.json").read_text())
    cfg["entry"].update(top.pop("entry", {}))
    cfg.update(top)
    (paths.CONFIG / "settings.json").write_text(json.dumps(cfg))
    settings._cache.update(mtime=None, value=None, root=None)


def autonomous(root, files=FOUR, **entry):
    cfg = json.loads((paths.CONFIG / "settings.json").read_text())
    cfg["entry"].pop("pause_on_failure", None)                 # the shipped default
    (paths.CONFIG / "settings.json").write_text(json.dumps(cfg))
    change_settings(entry=entry)
    assert settings.load()["entry"]["pause_on_failure"] is False
    return one_ready(root, files)


class Scripted(Adapter):
    """Answers each enter() call with the next item: "ok", or (error, stage it pressed Save for first, or None)."""

    staged = True

    def __init__(self, *steps):
        self.steps, self.calls, self.posted = list(steps), [], set()

    def find_order(self, values):
        return {"found": values["header"]["po_number"] in self.posted, "order_ref": "X"}

    def enter(self, values, rehearsal, abort, tag, hook=None, **kw):
        step = self.steps.pop(0) if self.steps else "ok"
        self.calls.append(values["header"]["po_number"])
        if step == "ok":
            return EntryResult(ok=True, rehearsal=False, committed=True, erp_ref="X", readback={}, mismatches=[], message="saved")
        error, save = step
        if save and hook:
            self.posted.add(values["header"]["po_number"])
            hook("intent", 0, save)
            hook("saved", 0, save)
            error.committed = True
        raise error


def popup(n=1):
    e = StructuralError(f'the ERP showed a pop-up the program does not know: "Duplicate {n}"')
    e.ask_person = True
    return e


def step_error(name="Edit"):
    e = StructuralError(f"Shipment stage, pressing the {name} button, did not find it")
    e.where, e.sig = f"Shipment stage, pressing the {name} button", f"shipment|{name}"
    return e


def run(eng, adapter, turns=8):
    eng.adapter_factory = lambda: adapter
    for _ in range(turns):
        eng.enter_next()
    return [r["status"] for r in eng.db.all("SELECT status FROM files ORDER BY id")]


def later_is_now(eng):
    for r in eng.db.all("SELECT id FROM files"):
        if eng.db.kv_get(f"wait_until:{r['id']}"):
            eng.db.kv_set(f"wait_until:{r['id']}", time.time() - 1)


def reason(eng):
    return eng.db.one("SELECT reason FROM files ORDER BY id")["reason"]


def test_one_stuck_order_does_not_stop_the_others(root):
    eng = autonomous(root)
    assert run(eng, Scripted((popup(), None))) == ["needs_review", "entered", "entered", "entered"]
    assert eng.run_state() != "paused"


def test_two_stuck_orders_in_a_row_pause_the_batch(root):
    eng = autonomous(root)
    ad = Scripted((popup(1), None), (popup(2), None))
    assert run(eng, ad) == ["needs_review", "needs_review", "ready", "ready"]
    assert eng.run_state() == "paused" and "Two orders in a row" in eng.active_batch()["pause_reason"]
    eng.batch_resume()
    assert run(eng, ad)[2:] == ["entered", "entered"]


def test_a_stuck_order_between_good_ones_is_not_a_row(root):
    eng = autonomous(root)
    assert run(eng, Scripted((popup(1), None), "ok", (popup(2), None))) == ["needs_review", "entered", "needs_review", "entered"]
    assert eng.run_state() != "paused"


def test_a_stop_before_any_save_is_tried_again_by_itself_and_others_go_on_meanwhile(root):
    eng = autonomous(root, FOUR[:2])
    ad = Scripted((step_error(), None))
    assert run(eng, ad, 3) == ["ready", "entered"] and eng.run_state() == "running"
    assert "tried again by itself" in reason(eng)
    later_is_now(eng)
    assert run(eng, ad, 2) == ["entered", "entered"] and len(ad.calls) == 3


def test_a_half_entered_order_is_continued_once_by_itself(root):
    eng = autonomous(root, FOUR[:1])
    ad = Scripted((step_error("Edit"), "post"))
    assert run(eng, ad, 2) == ["ready"] and len(ad.calls) == 1 and eng.run_state() == "running"
    assert "The order is created in the ERP" in reason(eng)
    later_is_now(eng)
    assert run(eng, ad, 2) == ["entered"] and len(ad.calls) == 2


def test_only_once_then_it_is_a_persons_even_when_the_step_differs(root):
    eng = autonomous(root, FOUR[:1])
    ad = Scripted((step_error("Edit"), "post"), (step_error("FILL"), "style"))
    run(eng, ad, 2)
    later_is_now(eng)
    assert run(eng, ad, 2) == ["needs_review"]
    later_is_now(eng)
    assert run(eng, ad, 2) == ["needs_review"] and len(ad.calls) == 2


def test_the_same_step_twice_still_stops_the_batch(root):
    eng = autonomous(root, FOUR[:1])
    ad = Scripted((step_error(), None), (step_error(), None))
    run(eng, ad, 2)
    later_is_now(eng)
    assert run(eng, ad, 3) == ["needs_review"] and eng.run_state() == "paused" and "twice" in eng.active_batch()["pause_reason"]
    assert len(ad.calls) == 2


def test_a_line_by_line_erp_is_never_continued_without_a_person(root):
    eng = autonomous(root, FOUR[:1])
    e = step_error()
    e.committed = True

    class Lines(Scripted):
        staged = False

        def enter(self, values, rehearsal, abort, tag, hook=None, **kw):
            self.calls.append(1)
            hook("intent", 1)
            raise e
    ad = Lines()
    assert run(eng, ad, 3) == ["needs_review"] and len(ad.calls) == 1


def test_a_refusing_message_after_a_save_is_never_retried(root):
    eng = autonomous(root, FOUR[:2])
    ad = Scripted((popup(), "post"))
    assert run(eng, ad) == ["needs_review", "entered"] and len(ad.calls) == 2


def test_a_value_the_erp_does_not_offer_goes_to_a_person_and_the_batch_goes_on(root):
    eng = autonomous(root)
    ad = Scripted((OrderNotFound("no such buyer"), None), (OrderNotFound("no such buyer"), None))
    assert run(eng, ad) == ["needs_review", "needs_review", "entered", "entered"] and eng.run_state() != "paused"


def test_at_claudes_limit_the_first_order_of_a_format_waits_instead_of_pausing(root):
    eng = autonomous(root, FOUR[:1])
    change_settings(first_entry_check=True)

    class Checking(Scripted):
        supports_check = True
    eng.db.kv_set("claude_blocked_until", time.time() + 900)
    eng.check_ready = lambda: "Claude's usage limit is reached for now."
    ad = Checking()
    assert run(eng, ad, 3) == ["ready"] and ad.calls == [] and eng.run_state() == "running"
    assert "Waiting for Claude" in reason(eng)
    eng.check_ready = lambda: "Claude was not found on this PC."       # that one only a person can fix
    eng.db.kv_set("claude_blocked_until", None)
    later_is_now(eng)
    run(eng, ad, 1)
    assert eng.run_state() == "paused"


def test_an_erp_that_cannot_be_opened_is_tried_three_times_before_a_person_is_asked(root):
    eng = autonomous(root, FOUR[:1])

    class Down(Adapter):
        def start(self):
            raise StructuralError("the page did not load")
    eng.adapter_factory = Down
    for n in range(4):
        assert eng.run_state() == "running", n
        eng.enter_next()
        later_is_now(eng)
    assert eng.run_state() == "paused" and eng.db.one("SELECT status FROM files")["status"] == "ready"


def test_an_order_list_that_cannot_be_read_is_tried_again_twice_before_a_person(root):
    eng = autonomous(root, FOUR[:1])

    class Slow(Scripted):
        def find_order(self, values):
            return None
    ad = Slow()
    for expected in ("ready", "ready", "needs_review"):
        assert run(eng, ad, 1) == [expected], reason(eng)
        assert eng.run_state() == "running"
        later_is_now(eng)
    assert ad.calls == []


def test_a_sign_in_problem_pauses_at_once(root):
    eng = autonomous(root, FOUR[:1])

    class SignedOut(Adapter):
        def start(self):
            e = StructuralError("The ERP refused the saved user name or password")
            e.stop_batch = True
            raise e
    eng.adapter_factory = SignedOut
    eng.enter_next()
    assert eng.run_state() == "paused"


def test_an_unreachable_erp_is_simply_waited_for(root):
    eng = autonomous(root, FOUR[:1], network_wait_s=0)

    class Offline(Scripted):
        up = False

        def reachable(self):
            return Offline.up
    ad = Offline()
    eng.stop_threads.wait = lambda s=None: False
    assert run(eng, ad, 3) == ["ready"] and eng.run_state() == "running" and ad.calls == []
    Offline.up = True
    assert run(eng, ad, 1) == ["entered"]


def test_a_correction_the_program_made_itself_does_not_pause_for_another_first_order_check(root):
    eng = autonomous(root, FOUR[:1])
    eng.db.kv_set("live_verified", "an older signature")
    eng._healed()
    assert eng.db.kv_get("live_verified") == eng._adapter_sig()
    eng.db.kv_set("live_verified", None)                       # never checked by a person yet: that check still happens
    eng._healed()
    assert eng.db.kv_get("live_verified") is None


# ------------------------------------------------------------------ new formats approve themselves when nothing is doubtful
def ask_for_format(root, change=None, **settings_):
    """A new buyer layout arrives; the stand-in for Claude writes its format (optionally spoiled by `change`)."""
    ms.build(paths.INBOX, [("a1.pdf", "acme", 1, 4, False), ("a2.pdf", "acme", 2, 4, False)])
    change_settings(auto_approve_formats=True, review_first_n=0, **settings_)           # 0 = the shipped default

    def claude(db, system, prompt, **kw):
        d = fixture_draft("acme").model_dump()
        if change:
            change(d)
        return recipe.RecipeDraft.model_validate(d)
    eng = make_engine(root, claude)
    settle(eng)
    eng.set_run_state("running")
    while eng.process_proposals():
        pass
    settle(eng)
    return eng


def test_a_format_that_reads_cleanly_is_used_without_asking(root):
    eng = ask_for_format(root)
    assert eng.db.one("SELECT status FROM proposals")["status"] == "approved" and len(recipe.load_formats()) == 1
    assert [r["status"] for r in eng.db.all("SELECT status FROM files ORDER BY id")] == ["ready", "ready"]
    assert any("approved automatically" in r["msg"] for r in eng.db.all("SELECT msg FROM events"))


def test_a_format_with_missing_buyer_information_waits_for_a_person(root):
    eng = ask_for_format(root, change=lambda d: d["fields"].pop("po_number"))
    assert eng.db.one("SELECT status FROM proposals")["status"] == "awaiting_approval" and recipe.load_formats() == []


def test_without_any_printed_total_or_first_order_check_a_person_approves(root):
    eng = ask_for_format(root, change=lambda d: d.update(totals={}), first_entry_check=False)
    assert eng.db.one("SELECT status FROM proposals")["status"] == "awaiting_approval"


def test_a_second_repair_of_the_same_layout_is_a_persons(root):
    eng = ask_for_format(root)
    p = dict(eng.db.one("SELECT * FROM proposals"))
    report, out = {"problems": {"a": []}}, {"a": {"header": {"buyer": "ACME"}, "lines": [{}], "totals": {"total_qty": 1}}}
    tried = []
    eng.approve_proposal = lambda *a: tried.append(a) or "x"
    p.update(kind="repair")
    eng._approve_if_clean(p, report, out)
    eng._approve_if_clean(p, report, out)
    assert len(tried) == 1
