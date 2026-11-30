"""End to end: real server, real headless browser on the GUI, and the Playwright adapter filling the practice ERP page."""
import json
import socket
import threading
import time

import pytest
import uvicorn

import make_samples as ms
from conftest import fixture_draft
from erpflow import paths, settings
from erpflow.engine import Engine
from erpflow.server import create_app

pw = pytest.importorskip("playwright.sync_api")


def free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


def test_gui_and_playwright_adapter(root):
    port = free_port()
    (paths.CONFIG / "settings.json").write_text(json.dumps({"port": port, "review_first_n": 1, "local_draft": False,
        "auto_approve_formats": False, "claude_stuck_help": False,          # this test is about approving by hand, with no Claude
        "entry": {
        "adapter": "playwright", "rehearsal": False, "delay_s": 0, "headless": True, "pause_after_first_live": False, "browser_channel": ""}}))
    settings._cache.update(mtime=None, value=None, root=None)
    ms.build(paths.INBOX, [("a1.pdf", "acme", 1, 12, False), ("a2.pdf", "acme", 2, 14, False), ("a3.pdf", "acme", 3, 13, False)])
    time.sleep(2.2)
    d = fixture_draft("acme")
    eng = Engine(claude_runner=lambda db, s, p, kind="new", proposal_id=None: d)
    eng.db.kv_set("mode_default_live_v1", True)          # a PC that has already made the one-time switch to LIVE
    eng.check_ready, eng.checker = (lambda: None), (lambda *a: {"ok": True, "problems": []})      # Claude's first-order check
    srv = uvicorn.Server(uvicorn.Config(create_app(eng), host="127.0.0.1", port=port, log_level="error"))
    t = threading.Thread(target=srv.run, daemon=True); t.start()
    while not srv.started:
        time.sleep(0.05)
    try:
        with pw.sync_playwright() as p:
            b = p.chromium.launch(); pg = b.new_page(viewport={"width": 1280, "height": 900})
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            dialogs = []
            pg.on("dialog", lambda dlg: (dialogs.append(dlg.message), dlg.accept()))
            pg.goto(f"http://127.0.0.1:{port}/")
            pg.wait_for_selector("#runpill")
            assert "REHEARSAL" in pg.inner_text("#modepill") or "LIVE" in pg.inner_text("#modepill")
            pg.click("text=Start")
            pg.click("#tabs button[data-tab=check]")
            pg.wait_for_selector("text=Look and decide", timeout=30000)
            pg.click("text=Look and decide")
            pg.wait_for_selector("#buyer")
            assert pg.input_value("#buyer") == "ACME Apparel" and "XS" in pg.input_value("#sizes")
            pg.screenshot(path=str(paths.DATA / "gui_approve.png"))
            pg.click("text=Approve this format")
            deadline = time.time() + 60
            while time.time() < deadline:
                c = eng.db.counts_by_status()
                if c.get("entered", 0) + c.get("needs_review", 0) + c.get("ready", 0) + c.get("entering", 0) >= 3:
                    break
                time.sleep(0.5)
            c = eng.db.counts_by_status()
            assert sum(c.get(k, 0) for k in ("entered", "needs_review", "ready", "entering")) == 3 and c.get("needs_review", 0) == 1, c
            pg.click("#tabs button[data-tab=home]")
            pg.wait_for_selector(".fbar")
            pg.screenshot(path=str(paths.DATA / "gui_home.png"))
            # review one waiting file through the GUI, if any
            if c.get("needs_review"):
                pg.click("#tabs button[data-tab=check]")
                pg.wait_for_selector("text=Files to check")
                pg.click("button:has-text('Check')")
                pg.wait_for_selector("iframe")
                pg.screenshot(path=str(paths.DATA / "gui_review.png"))
                pg.click("text=Values are correct: approve")
                try:
                    pg.wait_for_selector("text=Nothing to check", timeout=15000)
                except Exception:
                    pg.screenshot(path="/tmp/fail.png"); pytest.fail(f"review not accepted: dialogs={dialogs} page={pg.inner_text('main')[-900:]!r} files={eng.db.all('SELECT name,status,reason,problems_json FROM files')}")
            for tabname in ("files", "formats", "log", "claude"):
                pg.click(f"#tabs button[data-tab={tabname}]"); pg.wait_for_timeout(400)
            assert not errors, errors
            b.close()
        deadline = time.time() + 40
        while time.time() < deadline and eng.db.counts_by_status().get("entered", 0) < 3:
            time.sleep(0.5)
        assert eng.db.counts_by_status().get("entered", 0) == 3, (eng.db.counts_by_status(), dialogs, eng.db.all("SELECT name,status,reason,problems_json FROM files WHERE status<>'entered'"))
        rec = json.loads((paths.DATA / "mock_erp.json").read_text())
        assert len(rec) == 3
    finally:
        srv.should_exit = True
        t.join(timeout=10)
        eng.shutdown()
