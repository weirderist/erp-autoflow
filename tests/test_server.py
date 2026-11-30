"""The HTTP layer: runs the whole flow through the same endpoints the GUI uses."""
import time

from fastapi.testclient import TestClient

import make_samples as ms
from conftest import fixture_draft
from erpflow import paths
from erpflow.engine import Engine
from erpflow.server import create_app


def test_api_flow(root):
    ms.build(paths.INBOX, [("a1.pdf", "acme", 1, 12, False), ("a2.pdf", "acme", 2, 14, False)])
    import json, time as t
    from erpflow import claude_cli
    d = fixture_draft("acme")
    eng = Engine(claude_runner=lambda db, s, p, kind="new", proposal_id=None: d)
    time.sleep(2.2)
    c = TestClient(create_app(eng, start_threads=False))
    assert c.get("/").status_code == 200 and c.get("/static/theme.css").status_code == 200
    assert c.post("/api/mode", json={"rehearsal": False}).status_code == 400          # LIVE needs the confirm flag
    eng.scan_inbox(); eng.analyze_pending(5)
    assert c.get("/api/files?status=needs_format").json()
    bid = c.get("/api/batches").json()[0]["id"]
    assert c.post(f"/api/batches/{bid}/start").status_code == 200
    assert c.post(f"/api/batches/{bid}/start").status_code == 400          # already running
    eng.process_proposals()
    p = c.get("/api/proposals").json()[0]
    assert p["status"] == "awaiting_approval"
    full = c.get(f"/api/proposals/{p['id']}").json()
    assert full["values_a"]["header"]["po_number"]
    assert c.post(f"/api/proposals/{p['id']}/approve", json={"choice": "a", "buyer": ""}).status_code == 400
    r = c.post(f"/api/proposals/{p['id']}/approve", json={"choice": "a", "buyer": "ACME Apparel"})
    assert r.status_code == 200
    eng.analyze_pending(5)
    st = c.get("/api/status").json()
    assert st["formats"] and st["run_state"] == "running"
    rows = c.get("/api/files").json()
    assert c.get(f"/api/files/{rows[0]['id']}/pdf").headers["content-type"] == "application/pdf"
    assert c.get("/api/formats").json()[0]["buyer"] == "ACME Apparel"
    assert c.post(f"/api/batches/{bid}/stop").status_code == 200 and c.get("/api/status").json()["run_state"] == "stopped"
    assert c.post(f"/api/batches/{bid}/continue").status_code == 200
    assert c.get("/api/shots/..%2Fx").status_code in (404, 422)
    assert c.get("/mock-erp/").status_code == 200


def test_other_websites_and_hosts_are_refused(root):
    from fastapi.testclient import TestClient
    from erpflow.server import create_app
    from test_batches import prep
    eng = prep(root, [])
    c = TestClient(create_app(eng, start_threads=False))
    assert c.get("/api/status").status_code == 200
    assert c.get("/api/status", headers={"host": "evil.example.com"}).status_code == 403              # DNS rebinding
    r = c.post("/api/mode", json={"rehearsal": False, "confirm": True}, headers={"origin": "http://evil.example.com"})
    assert r.status_code == 403                                                                        # a web page on another site cannot press buttons
    assert c.post("/api/mode", json={"rehearsal": True}, headers={"origin": "http://127.0.0.1:8765"}).status_code == 200


def test_restart_runs_restart_bat_only_when_nothing_is_running(root, monkeypatch):
    import os
    import subprocess
    from fastapi.testclient import TestClient
    from erpflow.server import create_app
    from test_engine import StubClaude, make_engine
    calls = []
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: calls.append(a))
    monkeypatch.setattr(os, "name", "nt")
    eng = make_engine(root, StubClaude())
    with TestClient(create_app(eng, start_threads=False)) as c:
        assert c.post("/api/restart").status_code == 200 and calls and calls[0][0][1] == "/c" and calls[0][0][2].endswith("restart.bat")
        calls.clear()
        monkeypatch.setattr(eng, "run_state", lambda: "running")
        r = c.post("/api/restart")
        assert r.status_code == 400 and "restart" in r.json()["detail"] and not calls


def test_quit_stops_the_program_cleanly_and_is_refused_while_running(root, monkeypatch):
    import threading
    from fastapi.testclient import TestClient
    from erpflow.server import create_app
    from test_engine import StubClaude, make_engine
    eng = make_engine(root, StubClaude())
    app = create_app(eng, start_threads=False)
    app.state.server = type("S", (), {"should_exit": False})()
    timers = []
    monkeypatch.setattr(threading.Timer, "start", lambda self: timers.append(self))
    with TestClient(app) as c:
        monkeypatch.setattr(eng, "run_state", lambda: "running")
        r = c.post("/api/quit")
        assert r.status_code == 400 and "quit" in r.json()["detail"] and not timers
        monkeypatch.setattr(eng, "run_state", lambda: "idle")
        assert c.post("/api/quit").json()["quitting"] is True and len(timers) == 1
        timers[0].function()                                        # what happens 0.8 s later
        assert app.state.server.should_exit is True


def test_after_an_update_the_window_loads_the_new_screen_files(root):
    from fastapi.testclient import TestClient
    from erpflow.server import create_app
    from test_engine import StubClaude, make_engine
    pages = []
    for boot in (1.0, 2.0):                                        # before and after a restart
        eng = make_engine(root, StubClaude())
        eng.boot = boot
        with TestClient(create_app(eng, start_threads=False)) as c:
            pages.append(c.get("/").text)
            assert c.get(f"/static/app.js?v={int(boot * 1000)}").status_code == 200
    assert "/static/app.js?v=1000" in pages[0] and "/static/app.js?v=2000" in pages[1] and "/static/theme.css?v=2000" in pages[1]


def test_dev_claude_opens_in_its_own_window_with_self_repair_off_and_never_during_a_batch(root, monkeypatch):
    import os
    import subprocess

    from fastapi.testclient import TestClient

    from erpflow import paths, settings
    from erpflow.server import create_app
    from test_engine import StubClaude, make_engine
    calls = []
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: calls.append((a, k)))
    monkeypatch.setattr(os, "name", "nt")
    eng = make_engine(root, StubClaude())
    with TestClient(create_app(eng, start_threads=False)) as c:
        monkeypatch.setattr(eng, "run_state", lambda: "running")
        assert c.post("/api/dev-claude").status_code == 400 and not calls
        monkeypatch.setattr(eng, "run_state", lambda: "idle")
        assert c.post("/api/dev-claude").status_code == 200
    assert calls[0][0][0][2].endswith("dev_claude.bat") and calls[0][1]["creationflags"] == 0x10
    assert settings.load()["self_fix"] is False
    bat = (paths.CODE_ROOT / "dev_claude.bat").read_text()
    assert "dangerously" not in bat and "bypass" not in bat and "Read(./.env)" in bat
    assert {"set ERP_PASSWORD=", "set ERP_USER="} <= set(bat.splitlines())          # the ERP login never reaches that window
