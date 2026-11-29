"""The built-in reader of the purchase-order sheet layout (synthetic text; no real buyer data)."""
from erpflow import readers, validate as V
from erpflow.pdfread import Doc, Page, Word


def _doc(*pages):
    out = []
    for n, lines in enumerate(pages, 1):
        words = []
        for i, t in enumerate(lines):
            for j, tok in enumerate(t.split()):
                x = 0.05 + 0.012 * j
                words.append(Word(tok, x, 0.02 + i * 0.016, x + 0.01, 0.03 + i * 0.016))
        out.append(Page(n=n, source="text", words=words))
    return Doc(sha256="x", pages=out)


def _head(title="order", po="123456789", season="123/HW 26", date="05-03-2026", ship="30-09-2026", kind="order NO / repeatorder"):
    return [title,
            f"LETTERHEAD brand a brand of the group * Street 12 * D - 12345 Town i. d. Opf. {kind} PO Number",
            po, "SUPPLIER CO", "This document has to be confirmed within 5", "workdays.", "advised by B2B",
            "123, Town Season order date page Seller Code buying dept. Buyer Contact",
            f"{season} {date} 1/2 12345 12.03.26 SOMEONE", "IN 123456 Town telephone:", "+49 (123) 456-7890", "fax:",
            "ILN: 1234567890123", "Delivery Date Fix", ship, "delivery address", "Group - Town Str. 9c 12345 Town",
            "mode of shipment terms of delivery place of delivery", "Sea FOB Indien",
            "VPS, 30 DAYS, 3.0%, 5 DAYS, 2.0%"]


def _block(style="WSA5S26-PAU-DAJAK-123", colour="Black-Mint Leisure Trousers", rows=(("38", "9.50", 120), ("40", "9.50", 240)), total=None):
    L = ["Item no. item specification item packaging Modell", "123456 D-HOSE Folding F-standard 123456",
         "Item Group supplier item specification Reference Discount",
         f"12.3.45 {style} {colour} 123456789 A: 1234-5678 0%", "item description", "9.9 Nachhaltigkeit, Marke - EIGENMARKE", "Enclosures",
         "SIZE Group size Supplier size Unit Price CUR quantity EAN"]
    for s, p, q in rows:
        L.append(f"{s} {s} {p} EUR {q} 4012345678901")
    L.append(f"Total quantity of items: {total if total is not None else sum(q for _, _, q in rows)}")
    return L


def _foot(po="123456789", items=1, qty=360, amt="3420.00"):
    return ["delivery address order NO / repeatorder PO Number", f"Group - Town Str. 9c 12345 Town {po}", "Delivery Date Fix", "30-09-2026",
            "Season order date page Seller Code buying dept. Buyer Contact", "123/HW 26 05-03-2026 2/2 12345 12.03.26 SOMEONE",
            "Attention! This order is based on our General Terms and Conditions of Purchase, the items quantity of total orders total amount in:EUR",
            f"Packaging-, Labelling- and Shipping Specification, the supplier agreement and the {items} {qty} {amt}",
            "Code of Conduct"]


def test_single_colour_sheet_is_read_completely():
    d = _doc(_head() + _block(), _foot())
    assert readers.recognises(d)
    fmt, ex = readers.try_read(d)
    h = ex["header"]
    assert (h["po_number"], h["po_date"], h["ship_date"], h["season"], h["currency"]) == ("123456789", "2026-03-05", "2026-09-30", "123/HW 26", "EUR")
    assert h["call_order"] is False and h["total_amount"] == 3420.0
    (L,) = ex["lines"]
    assert L["style"] == "WSA5S26-PAU-DAJAK-123" and L["qty"] == 360 and L["sizes"] == {"38": 120, "40": 240} and L["unit_price"] == 9.5
    assert ex["totals"]["total_qty"] == 360 and not ex["warnings"] and not ex["missing"]
    assert V.worst(V.validate(ex)) == "ok"


def test_po_number_found_whatever_follows_the_label():
    for kind, po_line in (("call order NO Block /", "123456789"), ("block order NO / repeatorder", "123456789")):
        head = _head(title="call order", kind=kind)
        head[2] = po_line
        head.insert(3, "repeatorder ex bloc")
        d = _doc(head + _block(), _foot())
        assert readers.try_read(d)[1]["header"]["po_number"] == "123456789"
        assert readers.try_read(d)[1]["header"]["call_order"] is True


def test_po_number_on_same_line_as_label_and_fallback():
    head = _head()
    head[1] = head[1] + " 123456789"
    del head[2]
    ex = readers.read_po_sheet(_doc(head + _block(), _foot()))
    assert ex["header"]["po_number"] == "123456789"
    head = _head()
    head[1] = head[1].replace("PO Number", "")        # label unreadable: the only long number at the top is taken, but flagged
    ex = readers.read_po_sheet(_doc(head + _block(), _foot()))
    assert ex["header"]["po_number"] == "123456789" and any("po_number" in w for w in ex["warnings"])


def test_two_colour_blocks_across_pages_and_totals_cross_check():
    p1 = _head() + _block()
    p2 = _foot(items=2, qty=600, amt="5700.00")[:4] + _block(style="WSA5S26-PAU-DAJAK-456", colour="Fuchsia-Black Leisure Trousers",
                                                           rows=(("38", "9.50", 100), ("40", "9.50", 140))) + _foot(items=2, qty=600, amt="5700.00")[4:]
    ex = readers.read_po_sheet(_doc(p1, p2))
    assert [L["style"] for L in ex["lines"]] == ["WSA5S26-PAU-DAJAK-123", "WSA5S26-PAU-DAJAK-456"]
    assert ex["totals"]["total_qty"] == 600 and not ex["warnings"]
    assert V.worst(V.validate(ex)) == "ok"


def test_wrong_totals_and_price_by_size_become_problems():
    ex = readers.read_po_sheet(_doc(_head() + _block(rows=(("38", "9.50", 120), ("40", "10.00", 240))), _foot(qty=360, amt="3420.00")))
    assert ex["lines"][0]["price_by_size"] == "38: 9.5, 40: 10"
    assert not any("price differs" in w for w in ex["warnings"])           # per-size prices are entered by the program now: no reason to stop
    ex = readers.read_po_sheet(_doc(_head() + _block(total=999), _foot()))
    assert any("add up" in w for w in ex["warnings"])
    ex = readers.read_po_sheet(_doc(_head() + _block(), _foot(qty=400)))
    assert V.worst(V.validate(ex)) == "review"


def test_missing_po_number_is_structural_not_a_guess():
    head = _head()
    head[2] = "SOMETHING ELSE"
    head[1] = head[1].replace("PO Number", "PO Number")
    d = _doc(head + _block(), _foot(po="x"))
    ex = readers.read_po_sheet(d)
    assert ex["header"]["po_number"] is None
    assert V.worst(V.validate(ex)) == "structural"


def test_other_documents_are_not_claimed():
    d = _doc(["INVOICE 55", "Total 10"])
    assert not readers.recognises(d) and readers.try_read(d) is None
    scan = Doc(sha256="y", pages=[Page(n=1, source="scan", words=[Word("PO", 0, 0, .1, .1, 90)])])
    assert not readers.recognises(scan)


def test_size_names_with_slash_and_thousands_quantities():
    rows = (("XS", "9.50", 1200), ("S/M", "9.50", 800))
    ex = readers.read_po_sheet(_doc(_head() + _block(rows=rows, total="2.000"), _foot(qty="2.000", amt="19000.00")))
    assert ex["lines"][0]["sizes"] == {"XS": 1200, "S/M": 800} and ex["lines"][0]["qty"] == 2000 and not ex["warnings"]


def test_engine_reads_sheet_without_claude_and_replaces_old_reading(root, monkeypatch):
    import json
    import make_samples as ms
    from erpflow.db import DB
    from erpflow.engine import Engine
    from test_engine import StubClaude

    calls = []
    stub = StubClaude()
    eng = Engine(db=DB(), claude_runner=lambda *a, **k: calls.append(a) or stub(*a, **k))
    d = _doc(_head() + _block(), _foot())
    pdf = root / "sheet.pdf"
    pdf.write_bytes(b"%PDF-1.4 stub")
    fid = eng.db.insert("files", status="new", path=str(pdf), name="sheet.pdf", sha256="s1", size=10, first_seen=0, updated=0, batch_id=None)
    monkeypatch.setattr(Engine, "_load", lambda self, f: d)
    eng.analyze_file(fid)
    f = eng.db.one("SELECT * FROM files WHERE id=?", (fid,))
    ex = json.loads(f["extracted_json"])
    assert f["format_id"] == readers.PO_SHEET_ID and ex["header"]["po_number"] == "123456789" and f["status"] in ("ready", "needs_review")
    assert not calls
    # a file an earlier model-drafted format had read wrongly is read again by the built-in reader
    eng.db.set_file(fid, "needs_review", reason="old", format_id="some-old-format", extracted_json=json.dumps({"header": {"po_number": None}}))
    assert eng.reread_builtin() == 1
    eng.analyze_file(fid)
    assert json.loads(eng.db.one("SELECT extracted_json FROM files WHERE id=?", (fid,))["extracted_json"])["header"]["po_number"] == "123456789"


def test_brand_name_is_the_part_before_a_brand_of():
    head = _head()
    head[1] = head[1].replace("LETTERHEAD brand a brand of the group * Street 12 * D - 12345 Town i. d. Opf.", "Sieh an! - a brand of the Witt group * Street 12 * Town")
    ex = readers.read_po_sheet(_doc(head + _block(), _foot()))
    assert ex["header"]["brand_name"] == "Sieh an!"
    ex = readers.read_po_sheet(_doc(_head() + _block(), _foot()))
    assert ex["header"]["brand_name"].startswith("LETTERHEAD brand")


def test_article_number_per_colour_block():
    ex = readers.read_po_sheet(_doc(_head() + _block(), _foot()))
    assert ex["lines"][0]["article_no"] == "123456"


def test_title_not_on_the_first_line_and_thousands_in_row_quantity():
    head = ["LOGO WORDS"] + _head(title="call order")
    rows = (("38", "9.50", 1), ("40", "9.50", 1))
    blk = _block(rows=rows)
    blk = [x.replace("38 38 9.50 EUR 1 ", "38 38 9.50 EUR 1.200 ").replace("40 40 9.50 EUR 1 ", "40 40 9.50 EUR 800 ") for x in blk]
    blk = [("Total quantity of items: 2.000" if x.startswith("Total quantity") else x) for x in blk]
    ex = readers.read_po_sheet(_doc(head + blk, _foot(qty="2.000", amt="19000.00")))
    assert ex["header"]["call_order"] is True and ex["header"]["po_number"] == "123456789"
    assert ex["lines"][0]["sizes"] == {"38": 1200, "40": 800}, ex["warnings"]


def test_unreadable_builtin_sheets_go_to_claude_as_a_new_format_request(root, monkeypatch):
    from erpflow.db import DB
    from erpflow.engine import Engine
    from test_engine import StubClaude

    eng = Engine(db=DB(), claude_runner=StubClaude())
    head = _head()
    head[2] = "NOT A NUMBER"
    d = _doc(head + _block(), _foot(po="x"))
    monkeypatch.setattr(Engine, "_load", lambda self, f: d)
    pdf = root / "bad.pdf"
    pdf.write_bytes(b"%PDF-1.4 stub")
    fid = eng.db.insert("files", status="new", path=str(pdf), name=pdf.name, sha256="b1", size=10, first_seen=0, updated=0, batch_id=None)
    eng.analyze_file(fid)
    f = eng.db.one("SELECT * FROM files WHERE id=?", (fid,))
    assert f["status"] == "needs_format" and "built-in reader" in f["reason"]
    (p,) = eng.db.all("SELECT * FROM proposals")
    assert p["kind"] == "new" and p["agents_needed"] == 1 and p["status"] == "waiting"
