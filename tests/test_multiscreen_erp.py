"""The multi-screen flow reported for the real ERP, rehearsed on Mock ERP 2: order list -> StyleAdd, colour row sometimes pre-filled,
size boxes that only count after Tab, a popup that needs OK, and an order the ERP does not have."""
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


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(time, "time", lambda t=time.time: t() + 5)


def test_multiscreen_like_flow(root):
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    cfg = json.loads((paths.CONFIG / "settings.json").read_text())
    cfg.update(port=port, entry={"adapter": "playwright", "rehearsal": False, "delay_s": 0, "headless": True, "pause_after_first_live": False, "browser_channel": "", "step_timeout_ms": 6000})
    (paths.CONFIG / "settings.json").write_text(json.dumps(cfg)); settings._cache.update(mtime=None, value=None, root=None)
    shutil.copy(CODE / "config" / "examples" / "multiscreen_like.json", paths.CONFIG / "erp_adapter.json")
    truth = ms.build(paths.INBOX, [("a1.pdf", "acme", 1, 3, False), ("a2.pdf", "acme", 2, 3, False), ("a3.pdf", "acme", 3, 3, False)])
    eng = prep(root, [])
    eng.scan_inbox()
    while eng.analyze_pending(5):
        pass
    srv = uvicorn.Server(uvicorn.Config(create_app(eng, start_threads=False), host="127.0.0.1", port=port, log_level="error"))
    th = threading.Thread(target=srv.run, daemon=True); th.start()
    while not srv.started:
        time.sleep(0.05)
    try:
        po = {n: t["head"]["po_number"] for n, t in truth.items()}
        post(port, "/mock-erp2/api/orders", {"no": po["a1.pdf"], "prefill": False})        # colour row empty: the script must add it
        post(port, "/mock-erp2/api/orders", {"no": po["a2.pdf"], "prefill": True})         # ERP fills the colour row itself: leave it
        post(port, "/mock-erp2/api/orders", {"no": "ACM-200099", "prefill": False})        # a similar number must not be confused
        approve_all(eng)                                                                   # a3.pdf has no order in the ERP
        for _ in range(8):
            eng.enter_next()
        eng._drop_adapter()
        rows = {r["name"]: r for r in eng.db.all("SELECT name, status, reason FROM files")}
        assert rows["a1.pdf"]["status"] == "entered" and rows["a2.pdf"]["status"] == "entered", rows
        assert rows["a3.pdf"]["status"] == "needs_review" and "no row" in rows["a3.pdf"]["reason"], rows
        assert eng.run_state() == "running"                                                # a missing order does not pause the batch
        recs = json.loads((paths.DATA / "mock_erp2.json").read_text())["styles"]
        a1 = [r for r in recs if r["order"] == po["a1.pdf"]]
        a2 = [r for r in recs if r["order"] == po["a2.pdf"]]
        assert [r["style"] for r in a1] == [L["style"] for L in truth["a1.pdf"]["lines"]]
        assert [r["sizes"] for r in a1] == [L["sizes"] for L in truth["a1.pdf"]["lines"]]      # every size box was committed with Tab
        assert all(r["colour"] for r in a1) and a1[0]["colour"] == truth["a1.pdf"]["lines"][0]["colour"]
        assert all(r["colour"] == po["a2.pdf"] for r in a2)                                 # the ERP's own colour was left alone
        assert not [r for r in recs if r["order"] == po["a3.pdf"]]
    finally:
        srv.should_exit = True; th.join(timeout=10); eng._drop_adapter()
