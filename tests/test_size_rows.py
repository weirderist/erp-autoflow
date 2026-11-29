"""Order sheets whose size table has ONE ROW PER SIZE (size, price, quantity); style and colour sit in the header block."""
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from erpflow import pdfread, recipe as R, extract as X

W, H = A4


def make(path, sizes, price=4.5, two_pages=False):
    c = canvas.Canvas(str(path), pagesize=A4)

    def s(x, y, t, b=False):
        c.setFont("Helvetica-Bold" if b else "Helvetica", 9); c.drawString(x, H - y, t)
    s(40, 60, "PO Number", True); s(120, 60, "700012345")
    s(40, 90, "Style code", True); s(120, 90, "WSA9S99-DUMP-ARLIND-123")
    s(40, 110, "Colour", True); s(120, 110, "Ecru")
    y = 200
    for t, x in [("SIZE", 100), ("Unit Price", 300), ("quantity", 450)]:
        s(x, y, t, True)
    for k, (sz, q) in enumerate(sizes.items()):
        if two_pages and k == 2:
            c.showPage(); s(40, 60, "PO Number", True); s(120, 60, "700012345"); y = 120
            for t, x in [("SIZE", 100), ("Unit Price", 300), ("quantity", 450)]:
                s(x, y, t, True)
        y += 16
        s(100, y, sz); s(300, y, f"{price:.2f}"); s(450, y, str(q))
    s(300, y + 30, "Total quantity of items:"); s(450, y + 30, str(sum(sizes.values())))
    c.save()


def rule(**kw):
    t = dict(header_anchor=["SIZE", "quantity"], columns={"size": [0.1, 0.3], "unit_price": [0.45, 0.65], "qty": [0.7, 0.9]},
             mode="size_rows", size_column="size", stop_labels=["Total"], from_header={"style": "style_code", "colour": "colour"})
    t.update(kw)
    return R.Recipe(buyer="x", format_id="t", source_type="text",
                    labels=[R.Label(t="PO Number", x=.07, y=.07), R.Label(t="Style code", x=.07, y=.1), R.Label(t="Colour", x=.07, y=.13)],
                    fields={"po_number": R.FieldRule(label="PO Number"), "style_code": R.FieldRule(label="Style code"),
                            "colour": R.FieldRule(label="Colour")},
                    table=R.TableRule(**t))


def test_one_row_per_size_becomes_one_line(tmp_path):
    sizes = {"34": 12, "36": 30, "38": 30, "40": 18, "42": 6}
    make(tmp_path / "a.pdf", sizes)
    ex = X.extract(pdfread.read_pdf(tmp_path / "a.pdf"), rule(), 80)
    assert ex["header"]["po_number"] == "700012345"
    assert len(ex["lines"]) == 1, ex
    L = ex["lines"][0]
    assert L["sizes"] == sizes and L["qty"] == 96 and L["unit_price"] == 4.5
    assert L["style"] == "WSA9S99-DUMP-ARLIND-123" and L["colour"] == "Ecru"
    assert not ex["warnings"], ex["warnings"]


def test_size_table_continuing_on_a_second_page(tmp_path):
    sizes = {"34": 12, "36": 30, "38": 30, "40": 18}
    make(tmp_path / "b.pdf", sizes, two_pages=True)
    ex = X.extract(pdfread.read_pdf(tmp_path / "b.pdf"), rule(), 80)
    assert ex["lines"][0]["sizes"] == sizes


def test_size_rows_recipe_needs_size_and_qty_columns():
    import pytest
    with pytest.raises(Exception):
        rule(columns={"size": [0.1, 0.3]})
