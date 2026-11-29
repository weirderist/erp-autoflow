"""Learning from what people type on the review screen, and cutting a PDF that holds several orders."""
import json

import pytest
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from erpflow import claude_cli, learn, paths, pdfread, readers
from erpflow.db import DB
from erpflow.engine import Engine


def _ex(text, brand="Sieh an!", **typed):
    return {"header": {"brand_name": brand, **typed}, "evidence": {"text": text}, "lines": [], "warnings": []}


def _approve(db, n, text, brand="Sieh an!", **typed):
    fid = db.insert("files", status="ready", path=f"/x/{n}.pdf", name=f"{n}.pdf", sha256=f"h{n}", size=1, first_seen=0, updated=0, batch_id=None)
    learn.record(db, fid, _ex(text, brand=brand, **typed))
    return fid


def _claude(*rules, seen=None):
    """A stand-in for Claude: always proposes these rules (and records the prompts it was sent)."""
    def ask(prompt):
        if seen is not None:
            seen.append(prompt)
        return [dict(r) for r in rules]
    return ask


def _rules(db, status=None):
    return db.all("SELECT * FROM learned_rules" + (f" WHERE status='{status}'" if status else ""))


def test_constant_rule_is_kept_only_after_three_approvals_and_checked_by_the_pc(root):
    db = DB()
    asked = []
    for i in range(2):
        _approve(db, i, f"d shirt style {i}", description="Jersey Dress")
    assert learn.mine(db, _claude(seen=asked)) == 0 and asked == []              # two are not enough: Claude is not even asked
    _approve(db, 2, "d hose style 2", description="Jersey Dress")
    rule = {"kind": "constant", "trigger": "", "value": "Jersey Dress"}
    assert learn.mine(db, _claude(rule, seen=asked)) == 1 and len(asked) == 1
    (r,) = _rules(db)
    assert (r["kind"], r["value"], r["status"]) == ("constant", "Jersey Dress", "active")
    ex = _ex("d shirt")
    assert learn.apply_rules(db, ex)[0][:2] == ("description", "Jersey Dress") and ex["header"]["description"] == "Jersey Dress"
    assert learn.apply_rules(db, _ex("d shirt", brand="Josef Witt GmbH")) == []   # another brand's habits are not this brand's
    typed = _ex("d shirt", description="polo")
    learn.apply_rules(db, typed)
    assert typed["header"]["description"] == "polo"                              # what a person typed always wins


def test_phrase_rule_is_kept_and_a_rule_that_fires_on_the_wrong_order_is_rejected_with_the_reason(root):
    db = DB()
    for i in range(3):
        _approve(db, i, f"nachhaltigkeit cotton made in africa hip grundmaterial style{i}", certification="CMIA HIP")
    for i in range(3, 6):
        _approve(db, i, f"nachhaltigkeit keine nachhaltigkeit grundmaterial style{i}", certification="")
    wrong = {"kind": "contains", "trigger": "nachhaltigkeit", "value": "CMIA HIP"}       # the word is on every order
    right = {"kind": "contains", "trigger": "Cotton made in Africa!", "value": "CMIA HIP"}
    assert learn.mine(db, _claude(wrong, right)) == 1
    (bad,) = _rules(db, "rejected")
    assert "would fill" in json.loads(bad["examples_json"])[0]["reason"]
    (good,) = _rules(db, "active")
    assert good["trigger"] == "cotton made in africa"
    yes, no = _ex("x cotton made in africa hip y"), _ex("x keine nachhaltigkeit y")
    assert learn.apply_rules(db, yes) and yes["header"]["certification"] == "CMIA HIP"
    assert learn.apply_rules(db, no) == [] and not no["header"].get("certification")


def test_number_rule_reads_the_pack_size_and_a_broken_regex_is_rejected(root):
    db = DB()
    for i, n in enumerate((2, 3, 5)):
        _approve(db, i, f"item text {n}-pack of tops style{i}", unit_label=f"{n} Pack")
    for i in range(3, 6):
        _approve(db, i, f"item text tops style{i}", unit_label="")
    good = {"kind": "template", "trigger": r"(\d+) pack", "value": "{n} Pack"}
    broken = {"kind": "template", "trigger": r"(\d+", "value": "{n} Pack"}
    assert learn.mine(db, _claude(broken, good)) == 1
    assert len(_rules(db, "rejected")) == 1
    ex = _ex("item text 4 pack of tops")
    learn.apply_rules(db, ex)
    assert ex["header"]["unit_label"] == "4 Pack"
    plain = _ex("item text tops")
    learn.apply_rules(db, plain)
    assert not plain["header"].get("unit_label")


def test_failed_rules_are_shown_to_claude_next_time_and_conflicting_examples_give_no_rule(root):
    db = DB()
    for i in range(3):
        _approve(db, i, "same text for all", description="A")
    _approve(db, 3, "same text for all", description="B")
    seen = []
    assert learn.mine(db, _claude({"kind": "constant", "trigger": "", "value": "A"}, seen=seen)) == 0
    assert _rules(db, "active") == [] and len(_rules(db, "rejected")) == 1
    for i in range(4, 7):
        _approve(db, i, f"other {i}", description="A")
    learn.mine(db, _claude(seen=seen))
    assert len(seen) == 2 and "REJECTED because" in seen[1]                     # Claude is told what went wrong
    learn.mine(db, _claude(seen=seen))
    assert len(seen) == 2                                                       # not asked again until 3 more approvals


def test_a_kept_rule_stops_when_a_later_approval_disagrees(root):
    db = DB()
    for i in range(3):
        _approve(db, i, f"t{i}", description="Jersey Dress")
    assert learn.mine(db, _claude({"kind": "constant", "trigger": "", "value": "Jersey Dress"})) == 1
    _approve(db, 3, "t3", description="Polo")
    learn.retire(db)
    assert _rules(db, "active") == [] and len(_rules(db, "stale")) == 1
    assert learn.apply_rules(db, _ex("t9")) == []


def test_claude_being_unavailable_leaves_everything_as_it_was(root):
    db = DB()
    for i in range(3):
        _approve(db, i, f"t{i}", description="Jersey Dress")

    def down(prompt):
        raise claude_cli.ClaudeUnavailable("not installed")
    with pytest.raises(claude_cli.ClaudeUnavailable):
        learn.mine(db, down)
    assert _rules(db) == []


def test_the_request_to_claude_is_masked_and_uses_the_stronger_model(root):
    db = DB()
    (root / "site").mkdir(exist_ok=True)
    (root / "site" / "mask_terms.txt").write_text("Secret Buyer GmbH\n", encoding="utf-8")
    for i in range(3):
        _approve(db, i, f"secret buyer gmbh text {i}", description="Jersey Dress")
    seen = []
    learn.mine(db, _claude(seen=seen))
    assert "secret buyer" not in seen[0].lower()
    cmd = claude_cli.command({"model": "sonnet", "effort": "medium"}, learn.SCHEMA, learn.SYSTEM, "opus", "high")
    assert cmd[cmd.index("--model") + 1] == "opus" and cmd[cmd.index("--effort") + 1] == "high"


def test_pack_wording_in_the_item_text_goes_to_a_person_until_a_rule_exists():
    ex = {"header": {}, "evidence": {"text": "1.1 Text fuer Werbung 3-ER PACKUNG 1X MELIERT"}, "warnings": []}
    readers.pack_warning(ex)
    assert any("unit_label" in w for w in ex["warnings"])
    ex = {"header": {"unit_label": "3 Pack"}, "evidence": {"text": "3-ER PACKUNG"}, "warnings": []}
    readers.pack_warning(ex)
    assert not ex["warnings"]
    ex = {"header": {}, "evidence": {"text": "1.3 Details Material SINGLE JERSEY Nachhaltigkeit KEINE NACHHALTIGKEIT"}, "warnings": []}
    readers.pack_warning(ex)
    assert not ex["warnings"]


def test_mapping_uses_the_unit_a_person_typed():
    from erpflow import mapping
    cfg = {"brands": {"s": {"match": ["sie"], "code": "SIE", "buyer": "SIEHAN"}}, "defaults": {"unit": "PCS"}, "pack_hint_regex": "-"}
    H = {"po_number": "611", "brand_text": "sie", "unit_label": "3 Pack"}
    h, _ = mapping.apply(H, [{"style": "A-B", "qty": 5, "unit_price": 1.0, "colour": "GREY-NAVY"}], cfg)
    assert h["unit_label"] == "3 Pack"


# ------------------------------------------------------------------ several orders in one PDF
def _pdf(path, pages):
    c = canvas.Canvas(str(path), pagesize=A4)
    for lines in pages:
        y = 800
        for t in lines:
            c.setFont("Helvetica", 9)
            c.drawString(40, y, t)
            y -= 13
        c.showPage()
    c.save()


def _po_pages(po, first=True):
    head = ["order", "Letterhead brand order NO / repeatorder PO Number", po, "Season order date page", "123/HW 26 05-03-2026 1/2",
            "Delivery Date Fix", "30-09-2026", "mode of shipment terms of delivery place of delivery"]
    tail = ["item Group supplier item specification", "12.3.45 STYLE-" + po, "SIZE Unit Price CUR quantity", "38 38 9.50 EUR 10 4012345678901",
            "Total quantity of items: 10", "supplier item specification", "total amount in:EUR", "1 10 95.00"]
    return [head + tail, ["order", "delivery address order NO / repeatorder PO Number", "Group Town " + po, "Delivery Date Fix", "30-09-2026"]]


def test_one_pdf_with_several_orders_is_cut_into_one_file_per_order(root):
    pdf = paths.INBOX / "batch.pdf"
    pages = []
    for po in ("111111111", "222222222", "333333333"):
        pages += _po_pages(po)
    _pdf(pdf, pages)
    import os, time
    os.utime(pdf, (time.time() - 10, time.time() - 10))
    doc = pdfread.read_pdf(pdf)
    assert readers.split_plan(doc) == [("111111111", 1, 2), ("222222222", 3, 4), ("333333333", 5, 6)]
    eng = Engine(db=DB())
    assert eng.scan_inbox() == 3
    names = sorted(r["name"] for r in eng.db.all("SELECT name FROM files WHERE status='new'"))
    assert names == ["batch-111111111.pdf", "batch-222222222.pdf", "batch-333333333.pdf"]
    assert not pdf.exists() and list((paths.ARCHIVE / "split").glob("*batch.pdf"))
    one = pdfread.read_pdf(paths.QUEUE / eng.db.one("SELECT batch_id FROM files LIMIT 1")["batch_id"] / "batch-222222222.pdf")
    assert len(one.pages) == 2 and "222222222" in " ".join(w.t for w in one.pages[0].words)


def test_a_single_order_pdf_and_odd_pdfs_are_left_whole(root):
    _pdf(paths.INBOX / "one.pdf", _po_pages("444444444"))
    pages = _po_pages("555555555") + _po_pages("666666666") + _po_pages("555555555")      # the same PO twice, not together: not safe to cut
    _pdf(paths.INBOX / "odd.pdf", pages)
    import os, time
    for f in paths.INBOX.glob("*.pdf"):
        os.utime(f, (time.time() - 10, time.time() - 10))
    assert readers.split_plan(pdfread.read_pdf(paths.INBOX / "one.pdf")) is None
    assert readers.split_plan(pdfread.read_pdf(paths.INBOX / "odd.pdf")) is None
    eng = Engine(db=DB())
    assert eng.scan_inbox() == 2
    assert sorted(r["name"] for r in eng.db.all("SELECT name FROM files")) == ["odd.pdf", "one.pdf"]


def test_engine_flags_a_pack_sheet_then_fills_the_unit_from_a_checked_rule(root, monkeypatch):
    from test_readers import _block, _doc, _foot, _head

    eng = Engine(db=DB())
    blk = [x.replace("9.9 Nachhaltigkeit, Marke - EIGENMARKE", "1.1 Text 3-ER PACKUNG 1X MELIERT Inhalt PACKUNG (3 STUECK)") for x in _block()]
    d = _doc(_head() + blk, _foot())
    monkeypatch.setattr(Engine, "_load", lambda self, f: d)
    f1 = eng.db.insert("files", status="new", path=str(root / "a.pdf"), name="a.pdf", sha256="a1", size=1, first_seen=0, updated=0, batch_id=None)
    (root / "a.pdf").write_bytes(b"%PDF")
    eng.analyze_file(f1)
    f = eng.db.one("SELECT * FROM files WHERE id=?", (f1,))
    assert f["status"] == "needs_review" and "Order Unit" in f["reason"]
    for i in range(3):
        _approve(eng.db, 100 + i, f"x 3 er packung y{i}", brand="LETTERHEAD brand", unit_label="3 Pack")
    for i in range(3):
        _approve(eng.db, 200 + i, f"x ohne wort y{i}", brand="LETTERHEAD brand", unit_label="")
    assert learn.mine(eng.db, _claude({"kind": "contains", "trigger": "3 er packung", "value": "3 Pack"})) == 1
    f2 = eng.db.insert("files", status="new", path=str(root / "b.pdf"), name="b.pdf", sha256="b2", size=1, first_seen=0, updated=0, batch_id=None)
    (root / "b.pdf").write_bytes(b"%PDF")
    eng.analyze_file(f2)
    ex = json.loads(eng.db.one("SELECT extracted_json FROM files WHERE id=?", (f2,))["extracted_json"])
    assert ex["header"]["unit_label"] == "3 Pack" and not any("unit_label" in w for w in ex.get("warnings", []))
