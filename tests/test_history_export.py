"""Batch CSV report, history grouped by day and hour, clearing the waiting queue, archiving finished batches."""
import csv
import io
import time

import pytest
from fastapi.testclient import TestClient

import make_samples as ms
from erpflow import paths
from erpflow.server import create_app
from test_batches import approve_all, prep


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(time, "time", lambda t=time.time: t() + 5)


def test_export_history_clear_archive(root):
    eng = prep(root, [("a1.pdf", "acme", 1, 12, False), ("a2.pdf", "acme", 2, 12, False)])
    bid = eng.db.one("SELECT id FROM batches")["id"]
    approve_all(eng)
    for _ in range(6):
        eng.enter_next()
    eng._finish_batches()
    assert eng.db.one("SELECT status FROM batches WHERE id=?", (bid,))["status"] == "completed"
    # a second batch left waiting
    eng.db.run("UPDATE batches SET last_added=0")
    ms.build(paths.INBOX, [("n1.pdf", "northwind", 1, 10, False)])
    eng.scan_inbox()
    c = TestClient(create_app(eng, start_threads=False))
    r = c.get(f"/api/batches/{bid}/export.csv")
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    rows = list(csv.DictReader(io.StringIO(r.text.lstrip("﻿"))))
    assert [x["file"] for x in rows] == ["a1.pdf", "a2.pdf"]
    assert all(x["status"] == "entered" and x["entered_as"] == "live" and x["erp_ref"] and x["po_number"] and int(x["total_qty"]) > 0 for x in rows)
    assert len(list(csv.DictReader(io.StringIO(c.get("/api/history.csv").text.lstrip("﻿"))))) == 3
    h = c.get("/api/history").json()["days"]
    assert len(h) == 1 and h[0]["hours"][0]["batches"][0]["id"] == bid and h[0]["hours"][0]["hour"].endswith(":00")
    # clear the waiting queue
    assert c.post("/api/queue/cancel-waiting").json() == {"cancelled": 1}
    # archive the finished one
    assert (paths.QUEUE / bid).exists()
    assert c.post("/api/queue/archive-finished").json()["archived"] >= 1
    assert not list((paths.QUEUE / bid).glob("*.pdf")) and sorted(p.name for p in (paths.ARCHIVE / bid).glob("*.pdf")) == ["a1.pdf", "a2.pdf"]
    fid = eng.db.one("SELECT id FROM files WHERE name='a1.pdf'")["id"]
    assert c.get(f"/api/files/{fid}/pdf").status_code == 200                      # the viewer still finds the archived PDF
    assert c.post(f"/api/batches/{bid}/archive").status_code == 200               # idempotent
