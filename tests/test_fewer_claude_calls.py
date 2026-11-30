"""Claude is only asked when it is really needed: saved formats are proven on this PC, and pointless questions are not repeated."""
import time

import pytest

import make_samples as ms
from conftest import fixture_draft
from erpflow import fingerprint, firstcheck, paths, pdfread, readers, recipe
from test_autofix_and_window import prepared
from test_engine import StubClaude, make_engine, settle

LIMITS = {"match_one_agent": 0.9, "ocr": {"conf_min": 80}}


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(time, "time", lambda t=time.time: t() + 5)


def build_and_save(change=None, long_lines=30):
    """An approved ACME format that also remembers where the 'Total' under the table stood on a SHORT order; then a long order arrives."""
    ms.build(paths.INBOX, [("short.pdf", "acme", 1, 3, False)])
    doc = pdfread.read_pdf(paths.INBOX / "short.pdf")
    line, word = next((L, w) for L in doc.pages[-1].lines for w in L.words if w.t == "Total")
    d = fixture_draft("acme").model_dump()
    d["labels"].append({"t": "Total", "x": round(word.x0, 3), "y": round(line.cy, 3), "page": "last", "identity": False})
    if change:
        change(d)
    r = recipe.approve_draft(recipe.RecipeDraft.model_validate(d), "ACME Apparel", "text", None)
    (paths.INBOX / "short.pdf").unlink()
    ms.build(paths.INBOX, [("long.pdf", "acme", 2, long_lines, False)])
    return r


def long_doc():
    return pdfread.read_pdf(paths.INBOX / "long.pdf")


def test_a_longer_order_whose_lower_labels_moved_is_read_without_claude(root):
    r = build_and_save()
    assert fingerprint.match_score(long_doc(), r) < 0.98            # before: counted as a changed layout, one more Claude call
    eng = make_engine(root, StubClaude())
    settle(eng)
    f = eng.db.one("SELECT * FROM files")
    assert f["format_id"] == r.format_id and f["status"] in ("ready", "needs_review")
    assert eng.db.all("SELECT * FROM proposals") == []


def test_without_a_printed_total_to_confirm_it_claude_is_still_asked(root):
    build_and_save(lambda d: d.update(totals={}))
    eng = make_engine(root, StubClaude())
    settle(eng)
    assert eng.db.one("SELECT status FROM files")["status"] == "needs_format" and len(eng.db.all("SELECT * FROM proposals")) == 1


def test_two_formats_that_read_a_file_differently_prove_nothing(root):
    first = build_and_save()
    d = first.model_dump(include=set(recipe.RecipeDraft.model_fields))
    d["fields"]["terms"] = {"label": "Ship To", "where": "right"}      # reads another value as the terms
    eng = make_engine(root, StubClaude())
    assert eng._proven(long_doc(), LIMITS)[0].format_id == first.format_id
    recipe.approve_draft(recipe.RecipeDraft.model_validate(d), "ACME Apparel", "text", None)
    assert eng._proven(long_doc(), LIMITS) is None


def test_another_buyers_sheet_is_never_proven_by_this_format(root):
    build_and_save()
    ms.build(paths.INBOX, [("other.pdf", "northwind", 3, 5, False)])
    assert make_engine(root, StubClaude())._proven(pdfread.read_pdf(paths.INBOX / "other.pdf"), LIMITS) is None


def data(path):
    return [{"kind": "data", "path": path, "msg": "x"}]


def test_claude_is_not_asked_about_things_it_cannot_change(root):
    eng = make_engine(root)
    assert eng._claude_could_fix(data("header.po_number"), None) and eng._claude_could_fix(data("lines[0].qty"), None)
    assert eng._claude_could_fix([], "no unit price for style X")
    assert not eng._claude_could_fix(data("header.unit_label"), None)
    assert not eng._claude_could_fix([], "this is a pack order: fill in the Order Unit box")
    assert not eng._claude_could_fix([], "2 different styles in one order: type this order in the ERP yourself, then press Skip this file")


def test_after_two_answers_that_did_not_help_the_same_problem_goes_straight_to_a_person(root, monkeypatch):
    eng = prepared(root, monkeypatch, lambda *a: {"note": "", "fixes": []})
    assert eng.process_autofix() is True
    f = eng.db.one("SELECT * FROM files WHERE name='a2.pdf'")
    key = f"autofix_useless:{f['format_id']}"
    assert list(eng.db.kv_get(key).values()) == [1]
    problem = "the mapping needs 'po_number' but the PDF did not give it"
    for count, asked in ((1, True), (2, False)):
        eng.db.kv_set(key, {eng._fix_sig([], problem): count})
        assert eng._wants_fix(12345, [], problem, f["format_id"]) is asked


def test_a_failed_format_request_is_not_asked_again_by_every_re_read(root):
    eng = make_engine(root, StubClaude())
    pid = eng.db.insert("proposals", cluster_id=1, kind="new", status="needs_paste", sample_file_id=1, agents_needed=1)
    eng.db.insert("files", path="x", name="x", status="needs_format", cluster_id=1, first_seen=0)
    eng.reanalyze_waiting()
    eng._prune_and_watch_formats()
    assert eng.db.one("SELECT status FROM proposals WHERE id=?", (pid,))["status"] == "needs_paste"


def test_one_brand_written_two_ways_is_checked_once(root):
    a = firstcheck.key(readers.PO_SHEET_ID, None, {"brand_name": "Sieh an!"})
    assert a == firstcheck.key(readers.PO_SHEET_ID, None, {"brand_name": "SIEH AN"}) == f"{readers.PO_SHEET_ID}|siehan"
    assert firstcheck.key("acme-text-v1", 3, {}) == "acme-text-v1"
