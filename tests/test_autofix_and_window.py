"""Claude fills doubtful values from the PDF before a person is asked; a closed ERP window is no error."""
import json
import time

import pytest

import make_samples as ms
from erpflow import autofix, claude_cli, labels, paths
from erpflow.engine import CHECKING, WINDOW_CLOSED
from erpflow.erp import BrowserClosed
from erpflow.erp.base import Adapter, EntryResult
from test_engine import make_engine, settle


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(time, "time", lambda t=time.time: t() + 5)


class Doc:
    class P:
        def __init__(self, texts):
            self.n, self.source = 1, "text"
            self.words = [type("W", (), {"t": t})() for t in texts]
    def __init__(self, *texts):
        self.pages = [Doc.P(texts)]


def test_a_value_must_really_be_on_the_page():
    doc = Doc("PO", "Number", "4500123", "Ship", "12.03.2026", "Qty", "1,250", "Navy")
    assert autofix.on_page("po_number", "4500123", " ".join(w.t for w in doc.pages[0].words))
    blob = " ".join(w.t for w in doc.pages[0].words)
    assert autofix.on_page("ship_date", "2026-03-12", blob)                  # printed as 12.03.2026
    assert autofix.on_page("qty", "1250", blob)                              # printed with a thousands comma
    assert not autofix.on_page("qty", "1251", blob) and not autofix.on_page("ship_date", "2026-03-13", blob)
    ex = {"header": {}, "lines": [{"qty": 1}]}
    good, bad = autofix.verified(doc, ex, [{"where": "line", "line": 1, "field": "qty", "value": "1250"},
                                           {"where": "line", "line": 1, "field": "qty", "value": "7"},
                                           {"where": "header", "field": "del_date", "value": "2026-03-12"},
                                           {"where": "line", "line": 5, "field": "qty", "value": "1250"}])
    assert [g["value"] for g in good] == ["1250"] and len(bad) == 3


def test_corrections_are_applied_to_a_copy_with_the_right_types():
    ex = {"header": {"po_number": None}, "lines": [{"qty": 5, "sizes": {"M": 5}, "unit_price": 1.0}]}
    out = autofix.apply(ex, [{"where": "header", "line": 0, "field": "po_number", "value": "4500123"},
                             {"where": "line", "line": 1, "field": "unit_price", "value": "4.5"},
                             {"where": "size", "line": 1, "field": "L", "value": "7"}])
    assert ex["header"]["po_number"] is None                                  # the original is untouched
    assert out["header"]["po_number"] == "4500123" and out["lines"][0]["unit_price"] == 4.5 and out["lines"][0]["sizes"] == {"M": 5, "L": 7}
    assert out["autofixed"][0] == "PO Number = 4500123"


def test_messages_use_plain_names():
    assert labels.humanize("required header field 'po_number' not found; lines[1].unit_price is empty; ship_date") == \
        "required header field 'PO Number' not found; line 2 Unit Price is empty; Ship Date"


def prepared(root, monkeypatch, fixer):
    from erpflow import settings
    cfg = json.loads((paths.CONFIG / "settings.json").read_text())
    cfg["review_first_n"] = 0
    cfg["autofix"] = True
    (paths.CONFIG / "settings.json").write_text(json.dumps(cfg))
    settings._cache.update(mtime=None, value=None, root=None)
    ms.build(paths.INBOX, [("a1.pdf", "acme", 1, 4, False), ("a2.pdf", "acme", 2, 4, False)])
    eng = make_engine(root)
    settle(eng)
    eng.set_run_state("running")
    while eng.process_proposals():
        pass
    for p in eng.db.all("SELECT * FROM proposals WHERE status='awaiting_approval'"):
        eng.approve_proposal(p["id"], "a", "ACME Apparel")
    # the ERP mapping refuses this order until something was corrected
    monkeypatch.setattr(eng, "_mapping_error", lambda fid, ex: None if ex.get("autofixed") else "the mapping needs 'po_number' but the PDF did not give it")
    eng.fixer = fixer
    settle(eng)
    return eng


def po_of(eng):
    return json.loads(eng.db.one("SELECT extracted_json FROM files WHERE name='a2.pdf'")["extracted_json"])["header"]["po_number"]


def test_claude_fills_it_and_nobody_is_asked(root, monkeypatch):
    seen = {}

    def fixer(db, system, prompt, schema):
        seen["prompt"] = prompt
        return {"note": "", "fixes": [{"where": "header", "field": "po_number", "value": po}]}
    po = "?"
    eng = prepared(root, monkeypatch, fixer)
    f = eng.db.one("SELECT * FROM files WHERE name='a2.pdf'")
    assert f["status"] == "new" and f["reason"] == CHECKING                  # waiting for Claude, not for a person
    po = po_of(eng)
    assert eng.process_autofix() is True
    f = eng.db.one("SELECT * FROM files WHERE name='a2.pdf'")
    assert f["status"] == "ready" and "PO Number" in seen["prompt"]
    assert any("Claude filled in" in e["msg"] for e in eng.db.all("SELECT msg FROM events"))


def test_a_value_that_is_not_on_the_page_is_never_used(root, monkeypatch):
    eng = prepared(root, monkeypatch, lambda *a: {"note": "", "fixes": [{"where": "header", "field": "po_number", "value": "99999999"}]})
    eng.process_autofix()
    f = eng.db.one("SELECT * FROM files WHERE name='a2.pdf'")
    assert f["status"] == "needs_review" and f["reason"].startswith("Claude looked at the PDF and could not settle this")
    assert "PO Number" in f["reason"] and "po_number" not in f["reason"] and f["reason"].endswith("press Approve.")


def test_if_claude_cannot_be_reached_the_person_is_asked_once(root, monkeypatch):
    def down(*a):
        raise claude_cli.ClaudeUnavailable("not installed")
    eng = prepared(root, monkeypatch, down)
    eng.process_autofix()
    assert eng.db.one("SELECT status FROM files WHERE name='a2.pdf'")["status"] == "needs_review"
    assert eng.process_autofix() is False                                    # no second attempt


# ---------------------------------------------------------------- the ERP window
class ClosingAdapter(Adapter):
    name = "closing"
    closed_once = False
    window = True

    def alive(self):
        return self.window

    def enter(self, values, rehearsal, abort, tag, **kw):
        if not ClosingAdapter.closed_once:
            ClosingAdapter.closed_once = True
            e = BrowserClosed("the ERP window was closed")
            e.committed = False
            raise e
        return EntryResult(ok=True, rehearsal=False, committed=True, erp_ref="X1", readback={}, mismatches=[], message="saved")


def test_closing_the_window_pauses_politely_and_open_erp_carries_on(root, monkeypatch):
    ClosingAdapter.closed_once = False
    eng = prepared(root, monkeypatch, lambda *a: {"note": "", "fixes": []})
    monkeypatch.setattr(eng, "_mapping_error", lambda fid, ex: None)
    eng.fixer = lambda *a: {"note": "", "fixes": []}
    eng.db.run("UPDATE files SET status='new', reason=NULL")
    settle(eng)
    eng.adapter_factory = ClosingAdapter
    eng.set_rehearsal(False)
    fid = eng.db.one("SELECT id FROM files WHERE status='ready'")["id"]
    assert eng.enter_next() is True
    b = eng.db.one("SELECT * FROM batches")
    assert b["status"] == "paused" and b["pause_reason"].startswith(WINDOW_CLOSED)
    assert eng.db.one("SELECT status FROM files WHERE id=?", (fid,))["status"] == "ready"      # nothing lost, nothing marked as failed
    assert eng.status()["erp_closed_pause"] is True and eng.last_error is None
    eng.open_erp()
    eng._tend_window()                                                       # what the entry thread does within a second
    assert eng.db.one("SELECT status FROM batches")["status"] == "running" and eng.keep_open and eng.status()["erp_window"] is True
    assert eng.enter_next() is True
    assert eng.db.one("SELECT status FROM files WHERE id=?", (fid,))["status"] == "entered"
