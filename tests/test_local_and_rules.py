"""Claude-free drafting of plainly laid out PDFs, and the learned field rules."""
import json
import time

import pytest

import make_samples as ms
from erpflow import localdraft, paths, pdfread, rules, settings
from erpflow.engine import Engine
from test_engine import make_engine, settle


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(time, "time", lambda t=time.time: t() + 5)


def enable_local(root, extra=None):
    cfg = json.loads((paths.CONFIG / "settings.json").read_text())
    cfg["local_draft"] = True
    cfg.update(extra or {})
    (paths.CONFIG / "settings.json").write_text(json.dumps(cfg))
    settings._cache.update(mtime=None, value=None, root=None)


def test_draft_reads_what_the_truth_says(root):
    enable_local(root)
    truth = ms.build(paths.INBOX, [("a.pdf", "acme", 1, 12, False), ("n.pdf", "northwind", 2, 60, False)])
    from erpflow import extract as X, recipe as R
    for name in truth:
        doc = pdfread.read_pdf(paths.INBOX / name)
        d = localdraft.draft(doc)
        assert d is not None, name
        ex = X.extract(doc, R.Recipe(**d.model_dump(), format_id="x", source_type="text"), 80)
        o = truth[name]
        assert ex["header"]["po_number"] == o["head"]["po_number"] and ex["header"]["terms"] == o["head"]["terms"]
        assert [L["style"] for L in ex["lines"]] == [L["style"] for L in o["lines"]]
        assert [L["sizes"] for L in ex["lines"]] == [L["sizes"] for L in o["lines"]]
        assert [L["qty"] for L in ex["lines"]] == [L["qty"] for L in o["lines"]]
        assert [L["line_total"] for L in ex["lines"]] == [L["line_total"] for L in o["lines"]]
        assert ex["totals"]["total_qty"] == o["total_qty"]


def test_scans_and_junk_are_left_to_claude(root):
    enable_local(root)
    ms.build(paths.INBOX, [("s.pdf", "acme", 3, 10, True)])
    assert localdraft.draft(pdfread.read_pdf(paths.INBOX / "s.pdf")) is None
    assert localdraft.draft(pdfread.read_pdf(next(iter(paths.INBOX.glob("s.pdf"))))) is None
    settings._cache.update(mtime=None, value=None, root=None)
    cfg = json.loads((paths.CONFIG / "settings.json").read_text()); cfg["local_draft"] = False
    (paths.CONFIG / "settings.json").write_text(json.dumps(cfg)); settings._cache.update(mtime=None, value=None, root=None)
    ms.build(paths.INBOX, [("a.pdf", "acme", 1, 12, False)])
    assert localdraft.draft(pdfread.read_pdf(paths.INBOX / "a.pdf")) is None          # switched off in settings


def test_engine_uses_no_claude_for_a_plain_text_pdf(root):
    enable_local(root)
    ms.build(paths.INBOX, [("a1.pdf", "acme", 1, 12, False), ("a2.pdf", "acme", 2, 14, False)])
    calls = []

    def runner(*a, **k):
        calls.append(1)
        raise AssertionError("Claude must not be called")
    eng = make_engine(root); eng.claude_runner = runner
    settle(eng)
    eng.set_run_state("running")
    while eng.process_proposals():
        pass
    p = eng.db.one("SELECT * FROM proposals")
    assert p["status"] == "awaiting_approval" and p["agents_needed"] == 1 and not calls
    assert json.loads(p["report_json"])["local"] is True and p["draft_a"] and not p["draft_b"]
    fid = eng.approve_proposal(p["id"], "a", "Acme Apparel")
    settle(eng)
    assert eng.db.counts_by_status().get("needs_review", 0) + eng.db.counts_by_status().get("ready", 0) == 2


def test_rules_learn_one_shape_and_flag_a_stranger(root):
    enable_local(root, {"rule_min_files": 3, "review_first_n": 0})
    files = [(f"a{i}.pdf", "acme", i, 6, False) for i in range(1, 6)]
    ms.build(paths.INBOX, files)
    eng = make_engine(root); settle(eng)
    eng.set_run_state("running")
    while eng.process_proposals():
        pass
    for p in eng.db.all("SELECT * FROM proposals WHERE status='awaiting_approval'"):
        eng.approve_proposal(p["id"], "a", "Acme Apparel")
    settle(eng)
    for _ in range(5):
        eng.enter_next()
    fmt = eng.db.one("SELECT format_id FROM files WHERE format_id IS NOT NULL")["format_id"]
    act = rules.active_rules(eng.db, fmt)
    assert act["header.po_number"]["sig"] == "AAA-99999" and "header.terms" not in act and "line.description" not in act
    assert rules.check(eng.db, fmt, {"header": {"po_number": "ACM-2001"}, "lines": []})[0]["kind"] == "data"
    assert rules.check(eng.db, fmt, {"header": {"po_number": "ACM-20001"}, "lines": []}) == []
    # a person approves a differently shaped value once: the rule switches itself off
    rules.learn(eng.db, fmt, 9999, {"header": {"po_number": "ACM-2001"}, "lines": []})
    assert "header.po_number" not in rules.active_rules(eng.db, fmt)
    assert rules.check(eng.db, fmt, {"header": {"po_number": "XYZ-1"}, "lines": []}) == []


def test_rules_never_cover_free_text_numbers_or_dates(root):
    ob = rules.observations({"header": {"po_number": "12345678", "po_date": "2026-03-02", "ship_to": "ACME DC, Rotterdam NL", "buyer": "ACME"},
                             "lines": [{"style": "ST-1013", "colour": "Off White", "qty": 276, "sizes": {"S": 1}}]})
    assert ob["header.po_number"] == {"99999999"} and ob["line.style"] == {"AA-9999"} and ob["line.colour"] == {"?"} and ob["header.ship_to"] == {"?"}
    assert "header.po_date" not in ob and "line.qty" not in ob and "header.buyer" not in ob


def test_site_hints_reach_the_claude_prompt_masked(root):
    from erpflow import claude_cli, paths, pdfread
    (paths.SITE).mkdir(parents=True, exist_ok=True)
    (paths.SITE / "claude_hints.md").write_text("po_number is 123456789 after the label PO Number", encoding="utf-8")
    ms.build(paths.INBOX, [("h.pdf", "acme", 3, 10, False)])
    doc = pdfread.read_pdf(paths.INBOX / "h.pdf")
    _, user = claude_cli.build_request("new", doc)
    assert "NOTES FROM THE PERSON" in user and "123456789" not in user and "PO Number" in user


def test_rejected_layout_is_asked_again_on_request(root):
    eng = Engine(claude_runner=lambda *a, **k: None)
    cid = eng.db.insert("clusters", source_type="text", n=1, token_counts="{}", created=time.time())
    eng.db.update("clusters", cid, blocked=1)
    assert eng.ask_all_again() == 0                       # no waiting file: just unblocked
    assert eng.db.one("SELECT blocked FROM clusters WHERE id=?", (cid,))["blocked"] == 0
