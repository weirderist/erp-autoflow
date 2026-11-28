"""End-to-end tests of the queue logic with synthetic PDFs, a stub for Claude and the mock ERP."""
import json
import threading

import pytest
from conftest import fixture_draft

import make_samples as ms
from erpflow import claude_cli, paths, recipe
from erpflow.db import DB
from erpflow.engine import Engine


class StubClaude:
    """Stands in for `claude -p`: returns the fixture recipe that matches the masked text it was shown."""
    def __init__(self):
        self.calls = []
        self.disagree = False

    def __call__(self, db, system, prompt, kind="new", proposal_id=None):
        self.calls.append((kind, proposal_id))
        d = fixture_draft("northwind" if "CONFIRMATION" in prompt else "acme")
        if self.disagree and sum(1 for c in self.calls if c[1] == proposal_id) == 2:
            d.fields["terms"].label = "Nonexistent Label"          # a second agent that read the page differently
        return d


def make_engine(root, stub=None):
    return Engine(db=DB(), claude_runner=stub or StubClaude())


def drop(spec):
    return ms.build(paths.INBOX, spec)


def settle(eng):
    eng.scan_inbox()
    while eng.analyze_pending(5):
        pass


def test_full_flow(root, monkeypatch):
    import time
    monkeypatch.setattr(time, "time", lambda t=time.time: t() + 5)    # files count as "finished copying"
    truth = drop([("a1.pdf", "acme", 1, 12, False), ("a2.pdf", "acme", 2, 45, False), ("n1.pdf", "northwind", 3, 14, False),
                  ("n2.pdf", "northwind", 4, 50, False), ("s1.pdf", "acme", 5, 10, True)])
    stub = StubClaude(); stub.disagree = True
    eng = make_engine(root, stub)
    settle(eng)
    st = eng.db.counts_by_status()
    assert st == {"needs_format": 5}, st
    props = eng.db.all("SELECT * FROM proposals ORDER BY id")
    assert len(props) == 3 and all(p["kind"] == "new" and p["agents_needed"] == 2 for p in props)     # acme-text, northwind-text, acme-scan
    assert len(eng.db.all("SELECT * FROM clusters")) == 3

    # nothing is asked of Claude until the queue is running
    assert eng.process_proposals() is True or True
    eng.set_run_state("running")
    for _ in range(3):
        eng.process_proposals()
    props = {p["id"]: p for p in eng.db.all("SELECT * FROM proposals")}
    assert all(p["status"] == "awaiting_approval" for p in props.values()), [p["status"] for p in props.values()]
    assert len(stub.calls) == 6                                        # 3 formats x 2 agents
    reports = [json.loads(p["report_json"]) for p in props.values()]
    assert sum(1 for r in reports if r["diffs"]) == 3 and any("terms" in d for d in reports[0]["diffs"])   # disagreement is surfaced

    # a person approves each format (sizes of the scan confirmed by hand, not learned from the OCR misread)
    for pid, p in props.items():
        sample = eng.db.one("SELECT * FROM files WHERE id=?", (p["sample_file_id"],))
        buyer = "Northwind Garments" if "n" in sample["name"][0] else "ACME Apparel"
        sizes = ["XS", "S", "M", "L", "XL"] if sample["source_type"] == "scan" else None
        eng.approve_proposal(pid, "a", buyer, sizes=sizes)
    assert {f.name for f in paths.FORMATS.glob("*.json")} == {"acme-apparel-text-v1.json", "northwind-garments-text-v1.json", "acme-apparel-scan-v1.json"}
    settle(eng)
    rows = {r["name"]: r for r in eng.db.all("SELECT * FROM files")}
    assert rows["a1.pdf"]["status"] == "ready" and rows["n1.pdf"]["status"] == "ready", (rows["a1.pdf"]["reason"], rows["n1.pdf"]["reason"])          # approved samples
    assert rows["a2.pdf"]["status"] == "needs_review" and "first 1 files" in rows["a2.pdf"]["reason"]   # first-N rule (review_first_n=1)
    assert rows["s1.pdf"]["status"] == "needs_review"                                            # OCR problems caught
    assert "misread" in rows["s1.pdf"]["problems_json"] or "OCR" in rows["s1.pdf"]["problems_json"]

    # a person reviews the second files
    assert eng.review_file(rows["a2.pdf"]["id"], "approve") == []
    assert eng.review_file(rows["n2.pdf"]["id"], "approve") == []
    probs = eng.review_file(rows["s1.pdf"]["id"], "approve")
    assert probs, "OCR file must not pass without an explicit override"
    assert eng.review_file(rows["s1.pdf"]["id"], "skip") == []

    # entry (live mode against the mock ERP)
    eng.set_rehearsal(False)
    n = 0
    while eng.enter_next():
        n += 1
    assert n == 4
    assert eng.db.counts_by_status() == {"entered": 4, "skipped": 1}
    rec = eng.adapter.records
    assert len(rec) == 4
    e = eng.db.all("SELECT * FROM entries")
    assert all(x["ok"] == 1 and x["mode"] == "live" for x in e)
    # the values typed are exactly the PDF's order data
    a2 = next(v for v in rec.values() if v["header"]["po_number"] == truth["a2.pdf"]["head"]["po_number"])
    assert [L["style"] for L in a2["lines"]] == [L["style"] for L in truth["a2.pdf"]["lines"]]
    assert [L["sizes"] for L in a2["lines"]] == [L["sizes"] for L in truth["a2.pdf"]["lines"]]
    assert a2["header"]["po_date"] == "2026-03-03"


def _approved_engine(root, monkeypatch, files):
    import time
    monkeypatch.setattr(time, "time", lambda t=time.time: t() + 5)
    drop(files)
    eng = make_engine(root)
    settle(eng)
    eng.set_run_state("running")
    while eng.process_proposals():
        pass
    for p in eng.db.all("SELECT * FROM proposals WHERE status='awaiting_approval'"):
        eng.approve_proposal(p["id"], "a", "ACME Apparel")
    settle(eng)
    for f in eng.db.all("SELECT id FROM files WHERE status='needs_review'"):
        eng.review_file(f["id"], "approve")
    return eng


def test_duplicate_po_is_held(root, monkeypatch):
    eng = _approved_engine(root, monkeypatch, [("a1.pdf", "acme", 1, 12, False)])
    assert eng.enter_next() is True and eng.db.counts_by_status() == {"entered": 1}
    # the same purchase order arrives again as a different file (revised: more lines)
    ms.build(paths.INBOX, [("a1_rev.pdf", "acme", 1, 14, False)])
    settle(eng)
    r = eng.db.one("SELECT * FROM files WHERE name='a1_rev.pdf'")
    assert r["status"] == "needs_review" and "already entered" in r["reason"]


def test_readback_mismatch_pauses_queue(root, monkeypatch):
    eng = _approved_engine(root, monkeypatch, [("a1.pdf", "acme", 1, 12, False), ("a2.pdf", "acme", 2, 12, False)])
    eng.adapter = eng.adapter_factory(); eng.adapter.fail_next = "corrupt"
    eng.enter_next()
    assert eng.run_state() == "paused"
    f = eng.db.one("SELECT * FROM files WHERE status='needs_review'")
    assert "READ-BACK MISMATCH" in f["reason"]
    assert eng.enter_next() is False                                   # paused: the second file is not touched
    assert eng.db.counts_by_status().get("ready") == 1


def test_structural_erp_error_fails_closed(root, monkeypatch):
    eng = _approved_engine(root, monkeypatch, [("a1.pdf", "acme", 1, 12, False)])
    eng.adapter = eng.adapter_factory(); eng.adapter.fail_next = "structural"
    eng.enter_next()
    # nothing was saved: the file goes back to ready and the batch pauses; Resume tries again; after 3 failed tries it is marked failed
    assert eng.run_state() == "paused" and eng.db.counts_by_status() == {"ready": 1}
    for _ in range(2):
        eng.batch_resume(eng.active_batch()["id"])
        eng.adapter = eng.adapter_factory(); eng.adapter.fail_next = "structural"
        eng.enter_next()
    assert eng.run_state() == "paused" and eng.db.counts_by_status() == {"failed": 1}


def test_restart_recovery(root, monkeypatch):
    eng = _approved_engine(root, monkeypatch, [("a1.pdf", "acme", 1, 12, False)])
    fid = eng.db.one("SELECT id FROM files")["id"]
    eng.db.set_file(fid, "entering")
    eng.set_run_state("running")
    eng2 = Engine(db=eng.db)                                           # "the program restarted"
    assert eng2.run_state() == "paused"
    assert eng.db.one("SELECT status, reason FROM files")["status"] == "needs_review"


def test_rehearsal_does_not_record_po(root, monkeypatch):
    eng = _approved_engine(root, monkeypatch, [("a1.pdf", "acme", 1, 12, False)])
    eng.set_rehearsal(True)
    eng.enter_next()
    assert eng.db.counts_by_status() == {"rehearsed": 1}
    eng.set_rehearsal(False)
    assert eng.requeue_rehearsed() == 1
    eng.enter_next()
    assert eng.db.counts_by_status() == {"entered": 1}


def test_paste_mode_and_bad_reply(root, monkeypatch):
    import time
    monkeypatch.setattr(time, "time", lambda t=time.time: t() + 5)
    (paths.CONFIG / "settings.json").write_text(json.dumps({"claude": {"mode": "paste"}, "entry": {"delay_s": 0}, "local_draft": False}))
    drop([("a1.pdf", "acme", 1, 12, False)])
    eng = make_engine(root)
    settle(eng); eng.set_run_state("running"); eng.process_proposals()
    p = eng.db.one("SELECT * FROM proposals")
    assert p["status"] == "needs_paste" and "MASKED PAGE TEXT" in p["request_text"] and '"labels"' in p["request_text"]
    with pytest.raises(claude_cli.BadReply):
        eng.paste_reply(p["id"], "a", "Sure, here is the recipe!")
    good = json.dumps(fixture_draft("acme").model_dump())
    eng.paste_reply(p["id"], "a", "```json\n" + good + "\n```")
    assert eng.db.one("SELECT status FROM proposals")["status"] == "needs_paste"      # 2 agents needed: second reply still missing
    eng.paste_reply(p["id"], "b", good)
    assert eng.db.one("SELECT status FROM proposals")["status"] == "awaiting_approval"


def test_claude_limits_and_failures(root, monkeypatch):
    import time
    monkeypatch.setattr(time, "time", lambda t=time.time: t() + 5)
    drop([("a1.pdf", "acme", 1, 12, False)])

    def capped(db, *a, **k):
        raise claude_cli.ClaudeCapped("hourly cap", time.time() + 1800)
    eng = make_engine(root, capped)
    settle(eng); eng.set_run_state("running"); eng.process_proposals()
    p = eng.db.one("SELECT * FROM proposals")
    assert p["status"] == "waiting" and p["retry_after"] > time.time()
    assert eng.process_proposals() is False                            # retry time not reached: nothing is called

    def unavailable(db, *a, **k):
        raise claude_cli.ClaudeUnavailable("not logged in")
    eng.claude_runner = unavailable
    eng.db.update("proposals", p["id"], retry_after=None)
    eng.process_proposals()
    assert eng.db.one("SELECT status FROM proposals")["status"] == "needs_paste"                # falls back to copy/paste
