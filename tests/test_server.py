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
