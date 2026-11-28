"""Synthetic buyer PDFs for tests: two different layouts, multi-page orders, and a scanned copy.

These imitate the *kinds* of layout differences expected (label beside value vs label above value, letter vs numeric
sizes, wrapped descriptions, repeated headers). Real buyer PDFs will differ: look at them first thing on site.
"""
import random
from pathlib import Path

from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

W, H = A4
DESCS = ["Cotton Polo Shirt", "Fleece Hoodie", "Denim Jacket", "Rib Tank Top", "Jogger Pants", "Linen Shirt"]
COLOURS = ["Navy", "Black", "Olive Green", "Off White", "Sky Blue"]


def make_order(seed, n_lines, kind):
    r = random.Random(seed)
    sizes = ["XS", "S", "M", "L", "XL"] if kind == "acme" else ["28", "30", "32", "34", "36"]
    lines = []
    for i in range(n_lines):
        sz = {s: r.choice([0, 12, 24, 36, 48, 60, 72]) for s in sizes}
        sz = {k: v for k, v in sz.items() if v} or {sizes[0]: 12}
        qty = sum(sz.values())
        price = round(r.uniform(3, 18), 2)
        pre = "ST" if kind == "acme" else "NW"
        lines.append({"style": f"{pre}-{1000 + seed * 13 + i * 7}", "description": r.choice(DESCS), "colour": r.choice(COLOURS),
                      "sizes": sz, "qty": qty, "unit_price": price, "line_total": round(qty * price, 2),
                      "wrap": "(Short Sleeve)" if (i % 5 == 2 and kind == "acme") else ""})
    if kind == "acme":
        head = {"po_number": f"ACM-{20000 + seed}", "po_date": f"{(seed % 27) + 1:02d}/03/2026", "ship_date": f"{(seed % 27) + 1:02d}/05/2026",
                "terms": "Net 60 days", "ship_to": "ACME DC, Rotterdam NL"}
    else:
        head = {"po_number": f"NW/26/{900 + seed}", "po_date": f"{(seed % 27) + 1:02d}-Mar-2026", "ship_date": f"{(seed % 27) + 1:02d}-May-2026",
                "terms": "60 days LC", "ship_to": "Northwind Stores, Leeds UK"}
    return {"kind": kind, "head": head, "lines": lines, "sizes": sizes,
            "total_qty": sum(L["qty"] for L in lines), "total_amount": round(sum(L["line_total"] for L in lines), 2)}


def _s(c, x, y, t, size=9, bold=False):
    c.setFont("Helvetica-Bold" if bold else "Helvetica", size)
    c.drawString(x, H - y, t)


def acme_pdf(path, o):
    c = canvas.Canvas(str(path), pagesize=A4)
    XS = [285, 315, 345, 375, 405]

    def table_header(y):
        for t, x in [("Style", 40), ("Description", 95), ("Colour", 205), ("Qty", 440), ("Unit Price", 480), ("Amount", 535)]:
            _s(c, x, y, t, 9, True)
        for s, x in zip(o["sizes"], XS):
            _s(c, x, y, s, 9, True)

    _s(c, 40, 50, "ACME APPAREL CO", 16, True)
    _s(c, 400, 50, "PURCHASE ORDER", 14, True)
    h = o["head"]
    _s(c, 40, 100, "PO No:", 9, True); _s(c, 100, 100, h["po_number"])
    _s(c, 320, 100, "PO Date:", 9, True); _s(c, 385, 100, h["po_date"])
    _s(c, 40, 120, "Ship Date:", 9, True); _s(c, 100, 120, h["ship_date"])
    _s(c, 320, 120, "Terms:", 9, True); _s(c, 385, 120, h["terms"])
    _s(c, 40, 140, "Ship To:", 9, True); _s(c, 100, 140, h["ship_to"])
    y, page, pages_total = 190, 1, 1 + max(0, (len(o["lines"]) - 30 + 39) // 40)
    table_header(y)
    y += 20
    for L in o["lines"]:
        if y > 760:
            _s(c, 500, 810, f"Page {page} of {pages_total}", 8)
            c.showPage(); page += 1
            y = 60
            table_header(y); y += 20
        _s(c, 40, y, L["style"]); _s(c, 95, y, L["description"]); _s(c, 205, y, L["colour"])
        for s, x in zip(o["sizes"], XS):
            if s in L["sizes"]:
                _s(c, x, y, str(L["sizes"][s]))
        _s(c, 440, y, str(L["qty"])); _s(c, 480, y, f"{L['unit_price']:.2f}"); _s(c, 535, y, f"{L['line_total']:,.2f}")
        if L["wrap"]:
            _s(c, 95, y + 9, L["wrap"], 8)
        y += 16
    y += 6
    _s(c, 40, y, "Total", 9, True); _s(c, 440, y, str(o["total_qty"]), 9, True); _s(c, 535, y, f"{o['total_amount']:,.2f}", 9, True)
    _s(c, 500, 810, f"Page {page} of {pages_total}", 8)
    c.save()


def northwind_pdf(path, o):
    c = canvas.Canvas(str(path), pagesize=A4)
    XS = [300, 330, 360, 390, 420]
    h = o["head"]
    _s(c, 40, 45, "Northwind Garments Pvt Ltd", 15, True)
    _s(c, 380, 45, "ORDER CONFIRMATION", 11, True)
    for t, x in [("Order Number", 40), ("Order Date", 250), ("Delivery", 430)]:
        _s(c, x, 100, t, 8, True)
    _s(c, 40, 114, h["po_number"]); _s(c, 250, 114, h["po_date"]); _s(c, 430, 114, h["ship_date"])
    _s(c, 40, 150, "Payment Terms", 8, True); _s(c, 250, 150, "Deliver To", 8, True)
    _s(c, 40, 164, h["terms"]); _s(c, 250, 164, h["ship_to"].split(",")[0]); _s(c, 250, 178, h["ship_to"].split(",")[1].strip())

    def table_header(y):
        for t, x in [("Item Code", 40), ("Item Description", 100), ("Shade", 230), ("Total Pcs", 455), ("Rate", 505), ("Value", 545)]:
            _s(c, x, y, t, 9, True)
        for s, x in zip(o["sizes"], XS):
            _s(c, x, y, s, 9, True)

    y = 220
    table_header(y); y += 20
    for L in o["lines"]:
        if y > 770:
            _s(c, 40, 810, "Northwind Garments - Confidential", 7)
            c.showPage(); y = 60; table_header(y); y += 20
        _s(c, 40, y, L["style"]); _s(c, 100, y, L["description"]); _s(c, 230, y, L["colour"])
        for s, x in zip(o["sizes"], XS):
            if s in L["sizes"]:
                _s(c, x, y, str(L["sizes"][s]))
        _s(c, 455, y, str(L["qty"])); _s(c, 505, y, f"{L['unit_price']:.2f}"); _s(c, 545, y, f"{L['line_total']:,.2f}")
        y += 15
    y += 8
    _s(c, 40, y, "Grand Total", 9, True); _s(c, 455, y, str(o["total_qty"]), 9, True); _s(c, 545, y, f"{o['total_amount']:,.2f}", 9, True)
    _s(c, 40, 810, "Northwind Garments - Confidential", 7)
    c.save()


def to_scan(src, dst, dpi=200):
    """Rasterise every page and rebuild an image-only PDF (what a scanner produces)."""
    import pdfplumber
    from reportlab.lib.utils import ImageReader
    c = canvas.Canvas(str(dst), pagesize=A4)
    with pdfplumber.open(str(src)) as pdf:
        for p in pdf.pages:
            img = p.to_image(resolution=dpi).original.convert("L")
            c.drawImage(ImageReader(img), 0, 0, width=W, height=H)
            c.showPage()
    c.save()


def build(folder, spec):
    """spec: list of (filename, kind, seed, n_lines, scan?) -> {filename: order}"""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    truth = {}
    for name, kind, seed, n, scan in spec:
        o = make_order(seed, n, kind)
        tmp = folder / (name + ".tmp.pdf") if scan else folder / name
        (acme_pdf if kind == "acme" else northwind_pdf)(tmp, o)
        if scan:
            to_scan(tmp, folder / name)
            tmp.unlink()
        truth[name] = o
    return truth
