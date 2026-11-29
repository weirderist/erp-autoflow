"""A rejected format is not thrown away: the order is entered by hand on the review screen, Claude studies it, and similar orders use the result."""
import json
import time

from test_engine import StubClaude, drop, make_engine, settle

from erpflow import paths


def _setup(root, monkeypatch, files):
    monkeypatch.setattr(time, "time", lambda t=time.time: t() + 5)
    drop(files)
    eng = make_engine(root, StubClaude())
    settle(eng)
    eng.set_run_state("running")
    eng.process_proposals()
    (p,) = eng.db.all("SELECT * FROM proposals")
    assert p["status"] == "awaiting_approval" and p["agents_needed"] == 1
    return eng, p


def _by_hand(eng, p, mutate=None):
    """The person rejects the format and types the first order as the PDF says (what the sample's reading shows, optionally changed)."""
    typed = json.loads(p["values_a"])
    eng.reject_proposal(p["id"])
    f = eng.db.one("SELECT * FROM files WHERE id=?", (p["sample_file_id"],))
    ex = json.loads(f["extracted_json"])
    assert f["status"] == "needs_review" and ex["manual"] and "ON THIS SCREEN (not in the ERP)" in f["reason"] and ex["line_keys"]
    values = {"header": dict(typed["header"]), "lines": [dict(L) for L in typed["lines"]]}
    if mutate:
        mutate(values)
    return f, eng.review_file(f["id"], "approve", values=values)


def test_rejecting_a_format_sends_the_first_order_to_be_entered_by_hand_then_the_format_is_studied_and_used(root, monkeypatch):
    eng, p = _setup(root, monkeypatch, [("a1.pdf", "acme", 1, 12, False), ("a2.pdf", "acme", 2, 45, False)])
    assert eng.db.one("SELECT COUNT(*) n FROM files WHERE status='needs_format'")["n"] == 2
    f, remaining = _by_hand(eng, p)
    assert remaining == []
    other = eng.db.one("SELECT * FROM files WHERE id<>? ", (f["id"],))
    assert other["status"] == "needs_format" and "entered by hand" in other["reason"]         # waits, is not trashed
    (study,) = eng.db.all("SELECT * FROM proposals WHERE kind='study'")
    assert study["status"] == "waiting" and eng.db.kv_get(f"study_key:{study['id']}")["header"]["po_number"]
    eng.process_proposals()
    study = eng.db.one("SELECT * FROM proposals WHERE id=?", (study["id"],))
    assert study["status"] == "approved", json.loads(study["report_json"]).get("key_diffs")   # reproduced what was typed: used at once
    assert any(paths.FORMATS.glob("*.json"))
    assert eng.db.one("SELECT status FROM files WHERE id=?", (f["id"],))["status"] == "ready"   # the hand-entered order was not re-read or re-queued
    settle(eng)
    o = eng.db.one("SELECT * FROM files WHERE id=?", (other["id"],))
    assert o["status"] in ("needs_review", "ready") and o["format_id"]                          # the similar order is read by the studied format


def test_a_study_that_does_not_reproduce_the_typed_values_is_shown_with_the_differences_and_a_second_rejection_means_hand_entry(root, monkeypatch):
    eng, p = _setup(root, monkeypatch, [("a1.pdf", "acme", 1, 12, False), ("a2.pdf", "acme", 2, 45, False), ("a3.pdf", "acme", 3, 20, False)])

    def change(v):
        v["header"]["po_number"] = "TYPED-DIFFERENTLY"
    f, remaining = _by_hand(eng, p, change)
    assert remaining == []
    eng.process_proposals()
    study = eng.db.one("SELECT * FROM proposals WHERE kind='study'")
    assert study["status"] == "awaiting_approval"
    diffs = json.loads(study["report_json"])["key_diffs"]
    assert diffs and "po_number" in diffs[0]
    eng.reject_proposal(study["id"])
    rest = eng.db.all("SELECT * FROM files WHERE id<>?", (f["id"],))
    assert rest and all(r["status"] == "needs_review" and json.loads(r["extracted_json"])["manual"] for r in rest)
    assert eng.db.kv_get(f"cluster_mode:{study['cluster_id']}") == "tried"
    assert eng.ask_all_again() == 0                      # a restart does not undo the hand-entry state


def test_enter_by_hand_instead_of_waiting_for_claude(root, monkeypatch):
    monkeypatch.setattr(time, "time", lambda t=time.time: t() + 5)
    drop([("a1.pdf", "acme", 1, 12, False)])
    eng = make_engine(root, StubClaude())
    settle(eng)
    (p,) = eng.db.all("SELECT * FROM proposals")
    assert p["status"] == "waiting"
    eng.reject_proposal(p["id"])
    f = eng.db.one("SELECT * FROM files")
    assert f["status"] == "needs_review" and json.loads(f["extracted_json"])["manual"]
    assert eng.db.one("SELECT COUNT(*) n FROM proposals WHERE status='waiting'")["n"] == 0
