"""Power cuts, network outages, emergency stops in the middle of an order, on the multi-screen Mock ERP 2 (every style line is its own Save).
The rule under test: an order is never typed twice, never left unnoticed half-saved, and no progress is lost."""
import json
import shutil
import socket
import threading
import time
import urllib.request

import pytest
import uvicorn

import make_samples as ms
from conftest import CODE
from erpflow import paths, settings
from erpflow.engine import Engine
from erpflow.server import create_app
from test_batches import approve_all, prep


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(time, "time", lambda t=time.time: t() + 5)


def post(port, path, body):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", json.dumps(body).encode(), {"Content-Type": "application/json"})
    return urllib.request.urlopen(req).read()


@pytest.fixture
def world(root):
    pytest.importorskip("playwright.sync_api")
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    cfg = json.loads((paths.CONFIG / "settings.json").read_text())
    cfg.update(port=port, entry={"adapter": "playwright", "rehearsal": False, "delay_s": 0, "headless": True, "pause_after_first_live": False, "browser_channel": "",
                                 "step_timeout_ms": 2500, "network_wait_s": 1, "pause_on_failure": True})
    (paths.CONFIG / "settings.json").write_text(json.dumps(cfg)); settings._cache.update(mtime=None, value=None, root=None)
    shutil.copy(CODE / "config" / "examples" / "multiscreen_like.json", paths.CONFIG / "erp_adapter.json")
    truth = ms.build(paths.INBOX, [("a1.pdf", "acme", 1, 4, False)])
    eng = prep(root, [])
    eng.scan_inbox()
    while eng.analyze_pending(5):
        pass
    srv = uvicorn.Server(uvicorn.Config(create_app(eng, start_threads=False), host="127.0.0.1", port=port, log_level="error"))
    th = threading.Thread(target=srv.run, daemon=True); th.start()
    while not srv.started:
        time.sleep(0.05)
    po = truth["a1.pdf"]["head"]["po_number"]
    post(port, "/mock-erp2/api/orders", {"no": po, "prefill": False})
    approve_all(eng)
    erp_lines = lambda: [r["style"] for r in json.loads((paths.DATA / "mock_erp2.json").read_text())["styles"] if r["order"] == po]
    yield eng, port, truth["a1.pdf"], erp_lines
    srv.should_exit = True; th.join(timeout=10); eng._drop_adapter()


def file_row(eng):
    return eng.db.one("SELECT id, status, reason FROM files WHERE name='a1.pdf'")


def run_until_idle(eng, n=6):
    for _ in range(n):
        eng.enter_next()
    eng._drop_adapter()


def test_network_drops_mid_order_then_resume_enters_only_the_rest(world):
    eng, port, t, erp_lines = world
    post(port, "/mock-erp2/api/chaos", {"mode": "drop_before", "after": 2})         # lines 1-2 are saved, then the network dies
    run_until_idle(eng, 1)
    f = file_row(eng)
    assert f["status"] == "needs_review" and "2 of 4 line(s)" in f["reason"], f
    assert eng.run_state() == "paused"
    assert erp_lines() == [L["style"] for L in t["lines"][:2]]                       # exactly the two saved lines, nothing doubled
    assert {r["line_no"]: r["state"] for r in eng.db.all("SELECT * FROM line_commits")} == {1: "saved", 2: "saved", 3: "intent"}
    # the network is back; the person looks in the ERP, approves; the program asks the ERP about line 3 first
    post(port, "/mock-erp2/api/chaos", {"mode": "", "after": 0})
    eng.review_file(f["id"], "approve")
    eng.batch_resume(eng.active_batch()["id"])
    run_until_idle(eng)
    assert file_row(eng)["status"] == "entered", file_row(eng)
    assert erp_lines() == [L["style"] for L in t["lines"]]                          # all four, once each, in order


def test_save_landed_but_the_answer_was_lost(world):
    """The ERP saved line 3 but the program never saw the confirmation (power cut / dropped connection right after Save)."""
    eng, port, t, erp_lines = world
    post(port, "/mock-erp2/api/chaos", {"mode": "drop_after", "after": 2})
    run_until_idle(eng, 1)
    assert len(erp_lines()) == 3 and file_row(eng)["status"] == "needs_review"
    post(port, "/mock-erp2/api/chaos", {"mode": "", "after": 0})
    eng.review_file(file_row(eng)["id"], "approve")
    eng.batch_resume(eng.active_batch()["id"])
    run_until_idle(eng)
    assert file_row(eng)["status"] == "entered"
    assert erp_lines() == [L["style"] for L in t["lines"]]                          # line 3 was FOUND in the ERP, not typed a second time


def test_power_cut_between_the_save_intent_and_the_save(world):
    """Simulated by an engine restart: the file is 'entering' with an intent row for line 2 and the ERP has line 1 only."""
    eng, port, t, erp_lines = world
    post(port, "/mock-erp2/api/chaos", {"mode": "drop_before", "after": 1})
    run_until_idle(eng, 1)
    post(port, "/mock-erp2/api/chaos", {"mode": "", "after": 0})
    fid = file_row(eng)["id"]
    eng.db.set_file(fid, "entering")                                                # as if the PC died while it was typing
    eng.set_run_state("running")
    eng2 = Engine(db=eng.db)                                                        # the program is started again
    f = file_row(eng)
    assert f["status"] == "needs_review" and "stopped" in f["reason"] and "1 of 4" in f["reason"], f
    assert eng2.run_state() == "paused"
    eng2.review_file(fid, "approve")
    eng2.batch_resume(eng2.active_batch()["id"])
    run_until_idle(eng2)
    assert file_row(eng)["status"] == "entered" and erp_lines() == [L["style"] for L in t["lines"]]
    eng2._drop_adapter()


def test_emergency_stop_between_lines_keeps_progress(world):
    eng, port, t, erp_lines = world
    # press Emergency stop the moment the second line is reported saved
    base_hook = eng._line_hook

    def hook_factory(fid):
        h = base_hook(fid)

        def hook(state, n, stage=None, info=None):
            h(state, n, stage, info)
            if state == "saved" and n == 2 and stage is None:
                eng.batch_stop()                       # the real button: batch -> stopped AND the stop flag
        return hook
    eng._line_hook = hook_factory
    run_until_idle(eng, 1)
    f = file_row(eng)
    assert f["status"] == "needs_review" and "2 of 4 line(s)" in f["reason"], f
    assert erp_lines() == [L["style"] for L in t["lines"][:2]]
    eng._line_hook = base_hook
    assert eng.run_state() == "stopped"
    eng.batch_continue()
    eng.review_file(f["id"], "approve")
    run_until_idle(eng)
    assert file_row(eng)["status"] == "entered" and erp_lines() == [L["style"] for L in t["lines"]]


def test_outage_at_the_save_click_goes_to_a_person_and_nothing_is_lost(world):
    eng, port, t, erp_lines = world
    post(port, "/mock-erp2/api/chaos", {"mode": "drop_before", "after": 0})        # the very first Save fails: nothing reaches the ERP
    run_until_idle(eng, 1)
    f = file_row(eng)
    assert erp_lines() == [] and eng.run_state() == "paused"
    assert f["status"] == "needs_review"                                              # a Save was attempted: a person looks first, nothing was lost
    post(port, "/mock-erp2/api/chaos", {"mode": "", "after": 0})
    eng.review_file(f["id"], "approve")
    eng.batch_resume(eng.active_batch()["id"])
    run_until_idle(eng)
    assert file_row(eng)["status"] == "entered" and erp_lines() == [L["style"] for L in t["lines"]]


def test_erp_unreachable_before_the_order_pauses_without_touching_it(world, monkeypatch):
    eng, port, t, erp_lines = world
    from erpflow.erp import dsl
    monkeypatch.setattr(dsl.PlaywrightAdapter, "reachable", lambda self: False)
    eng.enter_next()
    f = file_row(eng)
    assert f["status"] == "ready" and eng.run_state() == "paused" and "cannot be reached" in eng.active_batch()["pause_reason"]
    assert erp_lines() == []
    monkeypatch.undo()
    eng.batch_resume(eng.active_batch()["id"])
    run_until_idle(eng)
    assert file_row(eng)["status"] == "entered"
    assert eng.db.one("SELECT COUNT(*) n FROM entries WHERE ok=0")["n"] == 0        # the outage never became a failed entry


def test_orphan_pdf_in_the_queue_is_registered_after_a_power_cut(root):
    eng = prep(root, [("a1.pdf", "acme", 1, 4, False)])
    bid = eng.db.one("SELECT id FROM batches")["id"]
    eng.db.run("DELETE FROM files")                                                # the PC died after the move, before the row was written
    (paths.QUEUE / bid / "a1.pdf.part").write_bytes(b"half a file")                # and another copy was cut in the middle
    eng2 = Engine(db=eng.db)
    assert [r["name"] for r in eng.db.all("SELECT name FROM files")] == ["a1.pdf"]
    assert not list((paths.QUEUE / bid).glob("*.part"))
    assert eng.db.one("SELECT status FROM files")["status"] == "new"
    eng2.shutdown()


def test_damaged_database_is_replaced_by_the_newest_backup(root):
    eng = prep(root, [("a1.pdf", "acme", 1, 4, False)])
    path = eng.db.path
    eng.db.backup()
    eng.db.conn.close()
    for ext in ("-wal", "-shm"):
        try:
            import os; os.remove(path + ext)
        except OSError:
            pass
    with open(path, "r+b") as f:                                                   # a torn write: garbage in the middle of the file
        f.seek(2048); f.write(b"\x00garbage" * 400)
    from erpflow.db import DB
    db2 = DB()
    assert db2.recovered_from and db2.one("SELECT COUNT(*) n FROM files")["n"] == 1
    assert (paths.DATA / "queue.db.damaged").exists()
