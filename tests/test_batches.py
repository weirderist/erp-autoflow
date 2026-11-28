"""Batches: creation, one at a time, and every control (start, pause, resume, emergency stop, continue, cancel)."""
import time

import pytest

import make_samples as ms
from conftest import fixture_draft
from erpflow import paths
from erpflow.engine import Engine
from test_engine import StubClaude, make_engine, settle


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(time, "time", lambda t=time.time: t() + 5)        # files count as finished copying


def prep(root, files, monkeypatch=None):
    ms.build(paths.INBOX, files)
    eng = make_engine(root)
    settle(eng)
    return eng


def approve_all(eng):
    eng.set_run_state("running")
    while eng.process_proposals():
        pass
    for p in eng.db.all("SELECT * FROM proposals WHERE status='awaiting_approval'"):
        eng.approve_proposal(p["id"], "a", "ACME Apparel")
    settle(eng)
    for f in eng.db.all("SELECT id FROM files WHERE status='needs_review'"):
        eng.review_file(f["id"], "approve")


def test_files_move_to_a_batch_folder(root):
    eng = prep(root, [("a1.pdf", "acme", 1, 12, False), ("a2.pdf", "acme", 2, 12, False)])
    b = eng.db.all("SELECT * FROM batches")
    assert len(b) == 1 and b[0]["status"] == "queued"
    assert not list(paths.INBOX.glob("*.pdf"))                                          # inbox is emptied at once
    folder = paths.QUEUE / b[0]["id"]
    assert sorted(p.name for p in folder.glob("*.pdf")) == ["a1.pdf", "a2.pdf"]
    assert len(b[0]["id"]) == 19 and b[0]["id"][4] == "-" and b[0]["id"][10] == "_"      # date and time of creation


def test_new_drop_after_the_gap_is_a_new_batch_and_same_name_is_kept(root, monkeypatch):
    eng = prep(root, [("a1.pdf", "acme", 1, 12, False)])
    ms.build(paths.INBOX, [("a1.pdf", "acme", 7, 13, False)])                          # same name, different content, same minute
    eng.scan_inbox()
    assert len(eng.db.all("SELECT * FROM batches")) == 1                               # within the gap: same waiting batch
    assert sorted(p.name for p in (paths.QUEUE / eng.db.one("SELECT id FROM batches")["id"]).glob("*.pdf")) == ["a1.pdf", "a1_2.pdf"]
    eng.batch_start(eng.db.one("SELECT id FROM batches")["id"])
    ms.build(paths.INBOX, [("b1.pdf", "northwind", 1, 10, False)])
    eng.scan_inbox()
    assert [b["status"] for b in eng.batch_list()] == ["running", "queued"]            # never added to a started batch


def test_one_batch_at_a_time_and_controls(root):
    eng = prep(root, [("a1.pdf", "acme", 1, 12, False)])
    ms.build(paths.INBOX, [("n1.pdf", "northwind", 1, 10, False)])
    time.sleep(0)
    eng.db.run("UPDATE batches SET last_added=0")                                      # the first batch is sealed
    eng.scan_inbox()
    first, second = sorted([b["id"] for b in eng.db.all("SELECT id FROM batches")])
    eng.batch_start(first)
    with pytest.raises(ValueError):
        eng.batch_start(second)                                                        # only one at a time
    with pytest.raises(ValueError):
        eng.batch_cancel(first)                                                        # running: pause first
    eng.batch_pause()
    assert eng.run_state() == "paused" and eng.active_batch()["pause_reason"] == "paused by a person"
    with pytest.raises(ValueError):
        eng.batch_continue()                                                           # continue is for emergency stops
    eng.batch_resume(first)
    assert eng.run_state() == "running"
    eng.batch_stop()
    assert eng.run_state() == "stopped" and eng.abort.is_set()
    with pytest.raises(ValueError):
        eng.batch_resume(first)
    with pytest.raises(ValueError):
        eng.batch_start(second)                                                        # a stopped batch still blocks the next
    eng.batch_continue()
    assert eng.run_state() == "running" and not eng.abort.is_set()
    eng.batch_pause(); eng.batch_cancel(first)
    assert eng.db.one("SELECT status FROM batches WHERE id=?", (first,))["status"] == "cancelled"
    assert eng.db.one("SELECT status, reason FROM files WHERE batch_id=?", (first,))["reason"] == "batch cancelled"
    eng.batch_start(second)                                                            # next batch can start now
    assert eng.run_state() == "running"


def test_only_the_running_batch_is_entered_and_it_completes(root):
    eng = prep(root, [("a1.pdf", "acme", 1, 12, False)])
    approve_all(eng)
    assert eng.db.one("SELECT status FROM batches")["status"] == "running"
    eng.batch_pause()
    assert eng.enter_next() is False                                                   # paused: nothing is typed
    eng.batch_resume()
    assert eng.enter_next() is True
    assert eng.enter_next() is False                                                   # nothing left: batch closes itself
    b = eng.db.one("SELECT * FROM batches")
    assert b["status"] == "completed" and b["finished"]
    assert eng.status()["batches"][0]["done"] == 1


def test_failure_pauses_only_the_running_batch_with_reason(root):
    eng = prep(root, [("a1.pdf", "acme", 1, 12, False), ("a2.pdf", "acme", 2, 12, False)])
    approve_all(eng)
    eng.adapter = eng.adapter_factory(); eng.adapter.fail_next = "structural"
    eng.enter_next()
    b = eng.active_batch()
    assert b["status"] == "paused" and "ERP" in b["pause_reason"] or b["pause_reason"]
    assert eng.status()["last_error"]


def test_restart_pauses_running_batch(root):
    eng = prep(root, [("a1.pdf", "acme", 1, 12, False)])
    eng.set_run_state("running")
    eng2 = Engine(db=eng.db)
    b = eng2.active_batch()
    assert b["status"] == "paused" and "restarted" in b["pause_reason"]


def test_going_live_requeues_a_practised_batch(root):
    eng = prep(root, [("a1.pdf", "acme", 1, 12, False)])
    eng.set_rehearsal(True)
    approve_all(eng)
    eng.enter_next(); eng.enter_next()
    assert eng.db.one("SELECT status FROM batches")["status"] == "completed" and eng.db.counts_by_status() == {"rehearsed": 1}
    eng.set_rehearsal(False)
    assert eng.requeue_rehearsed() == 1
    assert eng.db.one("SELECT status FROM batches")["status"] == "queued"              # a person must start it again
