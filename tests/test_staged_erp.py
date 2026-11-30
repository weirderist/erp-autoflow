"""Three-step ERP (Post Order -> Style -> Shipment) rehearsed on Mock ERP 3: power cuts between the steps, an order the ERP already has,
and practice mode stopping before anything is saved."""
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
from erpflow.server import create_app
from test_batches import approve_all, prep

pytest.importorskip("playwright.sync_api")


def post(port, path, body):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", json.dumps(body).encode(), {"Content-Type": "application/json"})
    return urllib.request.urlopen(req).read()


def erp3():
    f = paths.DATA / "mock_erp3.json"
    return json.loads(f.read_text()) if f.exists() else {"orders": [], "styles": [], "ships": []}


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(time, "time", lambda t=time.time: t() + 5)


@pytest.fixture
def site(root):
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    state = {}

    def start(rehearsal=False, files=(("a1.pdf", "acme", 1, 3, False),)):
        cfg = json.loads((paths.CONFIG / "settings.json").read_text())
        cfg.update(port=port, entry={"adapter": "playwright", "rehearsal": rehearsal, "delay_s": 0, "headless": True,
                                     "pause_after_first_live": False, "browser_channel": "", "step_timeout_ms": 6000, "pause_on_failure": True})
        (paths.CONFIG / "settings.json").write_text(json.dumps(cfg)); settings._cache.update(mtime=None, value=None, root=None)
        shutil.copy(CODE / "config" / "examples" / "threescreen_like.json", paths.CONFIG / "erp_adapter.json")
        truth = ms.build(paths.INBOX, list(files))
        eng = prep(root, [])
        eng.scan_inbox()
        while eng.analyze_pending(5):
            pass
        srv = uvicorn.Server(uvicorn.Config(create_app(eng, start_threads=False), host="127.0.0.1", port=port, log_level="error"))
        th = threading.Thread(target=srv.run, daemon=True); th.start()
        while not srv.started:
            time.sleep(0.05)
        state.update(srv=srv, th=th, eng=eng)
        return eng, truth, port

    yield start
    if state:
        state["srv"].should_exit = True; state["th"].join(timeout=10); state["eng"]._drop_adapter()


def run(eng, n=6):
    for _ in range(n):
        eng.enter_next()
    eng._drop_adapter()


def status(eng, name="a1.pdf"):
    return eng.db.one("SELECT status, reason FROM files WHERE name=?", (name,))


def test_full_three_step_flow(site):
    eng, truth, port = site()
    approve_all(eng)
    run(eng)
    assert status(eng)["status"] == "entered", (status(eng), getattr(eng.adapter, "last_find_error", None))
    d = erp3(); t = truth["a1.pdf"]
    assert len(d["orders"]) == 1 and d["orders"][0]["po"] == t["head"]["po_number"]
    assert [s["style"] for s in d["styles"]] == [L["style"] for L in t["lines"]]
    assert [s["sizes"] for s in d["ships"]] == [L["sizes"] for L in t["lines"]]


def resume(eng):
    f = eng.db.one("SELECT id FROM files WHERE name='a1.pdf'")
    eng.review_file(f["id"], "approve")
    b = eng.active_batch()
    if b and b["status"] == "paused":
        eng.batch_resume(b["id"])
    run(eng, 8)


def test_power_cut_after_post_does_not_post_twice(site):
    eng, truth, port = site()
    approve_all(eng)
    post(port, "/mock-erp3/api/chaos", {"mode": "drop_after", "after": 0})      # Post Order lands in the ERP, the answer is lost
    run(eng, 3)
    assert len(erp3()["orders"]) == 1 and not erp3()["styles"]
    assert status(eng)["status"] == "needs_review", status(eng)
    post(port, "/mock-erp3/api/chaos", {"mode": "", "after": 0})
    resume(eng)
    d = erp3()
    assert status(eng)["status"] == "entered", status(eng)
    assert len(d["orders"]) == 1, d["orders"]                                  # never a second order for the same PO
    assert [s["style"] for s in d["styles"]] == [L["style"] for L in truth["a1.pdf"]["lines"]]


def test_failure_between_style_and_shipment_resumes_at_shipment(site):
    eng, truth, port = site()
    approve_all(eng)
    post(port, "/mock-erp3/api/chaos", {"mode": "drop_before", "after": 2})     # Post and the first Style are saved, the first Shipment is not
    run(eng, 3)
    d = erp3()
    assert len(d["orders"]) == 1 and len(d["styles"]) == 1 and not d["ships"], d
    post(port, "/mock-erp3/api/chaos", {"mode": "", "after": 0})
    resume(eng)
    d = erp3(); t = truth["a1.pdf"]
    assert status(eng)["status"] == "entered", status(eng)
    assert len(d["orders"]) == 1
    assert [s["style"] for s in d["styles"]] == [L["style"] for L in t["lines"]]   # the first Style was not typed again
    assert [s["sizes"] for s in d["ships"]] == [L["sizes"] for L in t["lines"]]


def test_order_already_in_erp_but_not_ours_needs_review(site):
    eng, truth, port = site()
    po = truth["a1.pdf"]["head"]["po_number"]
    post(port, "/mock-erp3/api/seed", {"po": po, "buyer": "x"})
    approve_all(eng)
    run(eng)
    st = status(eng)
    assert st["status"] == "needs_review", st
    assert len(erp3()["orders"]) == 1 and not erp3()["styles"]                 # nothing was added to somebody else's order


def test_practice_on_new_order_creates_nothing(site):
    eng, truth, port = site(rehearsal=True)
    approve_all(eng)
    run(eng)
    d = erp3()
    assert not d["orders"] and not d["styles"] and not d["ships"], d


def test_approving_an_existing_order_continues_it_without_posting(site):
    eng, truth, port = site()
    po = truth["a1.pdf"]["head"]["po_number"]
    post(port, "/mock-erp3/api/seed", {"po": po, "buyer": "x"})
    approve_all(eng)
    run(eng, 3)
    assert status(eng)["status"] == "needs_review", status(eng)
    resume(eng)                                       # the person says: continue that order
    d = erp3()
    assert len(d["orders"]) == 1                      # Post Order was skipped
    assert status(eng)["status"] == "entered", status(eng)
    assert [s["style"] for s in d["styles"]] == [L["style"] for L in truth["a1.pdf"]["lines"]]


def test_practice_on_an_existing_order_adds_nothing(site):
    eng, truth, port = site(rehearsal=True)
    post(port, "/mock-erp3/api/seed", {"po": truth["a1.pdf"]["head"]["po_number"], "buyer": "x"})
    approve_all(eng)
    run(eng, 4)
    d = erp3()
    assert len(d["orders"]) == 1 and not d["styles"] and not d["ships"], d
