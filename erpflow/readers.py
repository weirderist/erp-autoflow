"""Built-in readers: layouts the program knows by heart, read locally with no model involved.

Why: a model-drafted recipe has to guess where every value sits and sometimes guesses wrong (a PO number "not found" although it is
printed in plain sight). A layout that is the same for every file of a buyer group is better read by fixed, tested code.

A built-in reader never guesses. Every value comes from a printed label or a fixed shape; anything unclear becomes a warning or a
missing field, so the normal checks send the file to a person. The result has exactly the shape extract.extract returns, so
validation, review, mapping and entry treat it like any other reading.

Layout "po-sheet" (one buyer group, several brands, text PDFs, 2+ pages):
  title line (order / block order / call order), letterhead + "PO Number" label with the number just under it,
  "Season order date ..." row, "Delivery Date Fix" with the date under it, then one block per colour:
  "Item Group supplier item specification ..." row (style code), "SIZE ... Unit Price CUR quantity EAN" rows, "Total quantity of items: N";
  the last page has "items quantity of total orders total amount in:EUR" with the three totals under it.
"""
import re
from dataclasses import dataclass

from .extract import parse_date, parse_number
from .pdfread import norm

PO_SHEET_ID = "builtin-po-sheet"
READER_VERSION = 4          # raise when the reader changes: waiting files read by an older version are read again

DATE_FORMATS = ["%d-%m-%Y", "%d.%m.%Y", "%d/%m/%Y"]
_DATE = r"\d{2}[-./]\d{2}[-./]\d{4}"
_SEASON_ROW = re.compile(rf"(?<![\w/])(\d{{2,4}}\s?/\s?[A-Za-z]{{2}}\s?\d{{2}})\s+({_DATE})(?!\d)")
_PO9 = re.compile(r"(?<![\d.,/-])(\d{9})(?![\d])")
_PO_LOOSE = re.compile(r"(?<![\d.,/-])(\d{8,10})(?![\d])")
_STYLE_ROW = re.compile(r"^\s*(\d{2}\.\d\.\d{2})\s+(\S+)\s*(.*)$")
_TOTALS_ROW = re.compile(r"(?<![\d.,])(\d{1,3})\s+(\d{1,7})\s+(\d{1,9}[.,]\d{2})(?![\d])")
_TOTAL_QTY = re.compile(r"total\s+quantity\s+of\s+items\D{0,5}(\d[\d.,]*)", re.I)
_CUR = re.compile(r"^[A-Z]{3}$")
_PRICE = re.compile(r"^\d+[.,]\d+$")


@dataclass
class BuiltinFormat:
    format_id: str
    buyer: str = ""


def _int(s):
    """A whole quantity, with or without thousands separators ('1.200', '1,200', '1200')."""
    d = re.sub(r"(?<=\d)[.,](?=\d{3}(?!\d))", "", str(s))
    return int(d) if re.fullmatch(r"\d+", d) else parse_number(d)


def _squash(s):
    return re.sub(r"\s+", " ", s).strip()


def _lines(doc):
    """[(page_no, text)] for every non-empty visual line, in reading order."""
    out = []
    for pg in doc.pages:
        for ln in pg.lines:
            t = _squash(ln.text)
            if t:
                out.append((pg.n, t))
    return out


def _has(text, *needles):
    t = norm_text(text)
    return all(n in t for n in needles)


def norm_text(s):
    return " ".join(norm(w) for w in s.split() if norm(w))


def recognises(doc):
    """True when the document is a text PDF of this layout (its fixed label words are all present on page 1)."""
    if doc.source_type != "text" or not doc.pages:
        return False
    t = norm_text(" ".join(ln.text for ln in doc.pages[0].lines))
    return all(k in t for k in ("po number", "delivery date fix", "supplier item specification", "season order date",
                                "total quantity of items"))


def _first_date(text):
    m = re.search(_DATE, text)
    return m.group(0) if m else None


def _po_numbers(lines, page):
    """Candidates for the PO number: the 9-digit number printed under/after each 'PO Number' label on one page."""
    pl = [t for p, t in lines if p == page]
    found = []
    for i, t in enumerate(pl):
        m = re.search(r"po\s*number", t, re.I)
        if not m:
            continue
        window = [t[m.end():]] + pl[i + 1:i + 3]
        got = None
        for part in window:
            mm = _PO9.search(part)
            if mm:
                got = mm.group(1)
                break
        if got:
            found.append(got)
    return found


def _po_fallback(lines):
    """No number next to the label: the only 8-10 digit number in the top quarter of page 1 (flagged for a person to look at)."""
    top = [t for p, t in lines if p == 1][:14]
    cands = {m.group(1) for t in top for m in _PO_LOOSE.finditer(t)}
    return cands.pop() if len(cands) == 1 else None


def _parse_size_row(text):
    """'<size> [<supplier size>] <price> <CUR> <qty> <EAN>' -> (size, price, cur, qty) or None."""
    toks = text.split()
    for k, tk in enumerate(toks):
        if _CUR.match(tk) and k >= 2 and k + 1 < len(toks) and _PRICE.match(toks[k - 1]) and re.fullmatch(r"\d+(?:[.,]\d{3})*", toks[k + 1]):
            size = toks[0] if k - 1 >= 1 else None
            if size is None:
                return None
            return size, parse_number(toks[k - 1]), tk, _int(toks[k + 1])
    return None


def read_po_sheet(doc):
    """-> extraction dict (same shape as extract.extract)."""
    lines = _lines(doc)
    out = {"header": {}, "raw": {}, "lines": [], "totals": {}, "warnings": [], "missing": [], "low_conf": [], "ignored": [],
           "table_found": False, "pages": len(doc.pages), "source_type": doc.source_type, "known_sizes": [],
           "reader": READER_VERSION}
    h, raw, warn = out["header"], out["raw"], out["warnings"]
    p1 = [t for p, t in lines if p == 1]

    # ---- title, brand text
    kinds = ("order", "call order", "block order", "repeat order", "repeatorder", "initial order", "initialorder")
    title = next((norm_text(t) for t in p1[:4] if norm_text(t) in kinds), norm_text(p1[0]) if p1 else "")
    h["order_kind"] = title
    h["call_order"] = title.startswith("call order")
    head = next((t for t in p1[:6] if re.search(r"po\s*number", t, re.I)), p1[1] if len(p1) > 1 else None)
    if head:
        letter = re.split(r"\b(?:block\s+|call\s+)?order\s+(?:NO|EO|Nr)\b", head, maxsplit=1, flags=re.I)[0]
        h["brand_text"] = _squash(letter)
        h["buyer"] = h["brand_text"]
        # the brand's own name: what stands before "a brand of the <group>" (other brands name their group in the letterhead too)
        h["brand_name"] = _squash(re.split(r"\s*-?\s*a brand of\b", h["brand_text"], maxsplit=1, flags=re.I)[0])
    if not h.get("buyer"):
        out["missing"].append("header.buyer")

    # ---- PO number
    cands = _po_numbers(lines, 1)
    if cands:
        h["po_number"] = cands[0]
        raw["header.po_number"] = cands[0]
        if len(set(cands)) > 1:
            warn.append(f"header.po_number: several different numbers under 'PO Number' on page 1 ({sorted(set(cands))})")
    else:
        fb = _po_fallback(lines)
        if fb:
            h["po_number"] = fb
            raw["header.po_number"] = fb
            warn.append(f"header.po_number: not next to the 'PO Number' label; took the only long number at the top of the page ({fb}): check it")
        else:
            h["po_number"] = None
            out["missing"].append("header.po_number")
    later = [c for pg in sorted({p for p, _ in lines if p > 1}) for c in _po_numbers(lines, pg)]
    if h.get("po_number") and later and any(c != h["po_number"] for c in later):
        warn.append(f"header.po_number: page 1 says {h['po_number']} but a later page says {sorted(set(later))}")

    # ---- season and order date
    m = None
    for t in p1:
        m = _SEASON_ROW.search(t)
        if m:
            break
    if m:
        h["season"] = _squash(m.group(1))
        raw["header.season"] = m.group(1)
        h["po_date"] = parse_date(m.group(2).replace("/", "-").replace(".", "-"), DATE_FORMATS)
        raw["header.po_date"] = m.group(2)
        if not h["po_date"]:
            warn.append(f"header.po_date: bad date (read {m.group(2)!r})")
    else:
        h["po_date"] = None
        out["missing"] += ["header.po_date", "header.season"]

    # ---- delivery date (fix)
    ship = None
    for i, t in enumerate(p1):
        mm = re.search(r"delivery\s+date\s+fix", t, re.I)
        if mm:
            ship = _first_date(t[mm.end():]) or next((d for d in (_first_date(x) for x in p1[i + 1:i + 3]) if d), None)
            break
    if ship:
        raw["header.ship_date"] = ship
        h["ship_date"] = parse_date(ship.replace("/", "-").replace(".", "-"), DATE_FORMATS)
        if not h["ship_date"]:
            warn.append(f"header.ship_date: bad date (read {ship!r})")
    else:
        h["ship_date"] = None
        out["missing"].append("header.ship_date")

    # ---- shipment terms (as printed)
    for i, t in enumerate(p1):
        if _has(t, "mode of shipment", "terms of delivery"):
            if i + 1 < len(p1):
                h["terms"] = p1[i + 1]
                raw["header.terms"] = p1[i + 1]
            break

    # ---- colour blocks
    blocks, cur, in_sizes, pending_article, want_article = [], None, False, None, False
    ev, collecting = [], False                             # the item text of every colour block: what rules learned from people are matched against
    for pg, t in lines:
        nt = norm_text(t)
        if collecting and not in_sizes and "unit price" not in nt and not ("item group" in nt and "supplier item specification" in nt) \
                and not ("item no" in nt and "item specification" in nt):
            ev.append(t)
        if want_article:                                   # the row under "Item no. item specification ...": its first token is the article number
            want_article = False
            ma = re.match(r"\s*(\d{5,8})\b", t)
            pending_article = ma.group(1) if ma else None
            continue
        if "item no" in nt and "item specification" in nt and "item group" not in nt:
            want_article = True
            collecting = True
            continue
        if "item group" in nt and "supplier item specification" in nt:
            cur = {"page": pg, "article": pending_article, "style_text": None, "sizes": {}, "prices": {}, "cur": set(), "total": None, "rows": 0}
            blocks.append(cur)
            in_sizes = False
            cur["await_style"] = True
            continue
        if cur is not None and cur.pop("await_style", False):
            ms = _STYLE_ROW.match(t)
            if ms:
                cur["style"] = ms.group(2)
                rest = ms.group(3)
                rest = re.sub(r"\s+A:\s.*$", "", rest)
                rest = re.sub(r"\s+\d{6,12}\s*$", "", rest)
                cur["colour"] = _squash(rest)
            else:
                warn.append(f"lines[{len(blocks) - 1}].style: the item row did not look as expected ({t[:60]!r})")
            continue
        if cur is not None and "unit price" in nt and "quantity" in nt and "cur" in nt.split():
            in_sizes = True
            collecting = False
            out["table_found"] = True
            continue
        mt = _TOTAL_QTY.search(t)
        if mt and cur is not None:
            cur["total"] = _int(mt.group(1))
            in_sizes = False
            continue
        if in_sizes and cur is not None:
            row = _parse_size_row(t)
            if row:
                size, price, curcode, qty = row
                if size in cur["sizes"]:
                    warn.append(f"lines[{len(blocks) - 1}].sizes: size {size} appears twice")
                else:
                    cur["sizes"][size] = qty
                    cur["prices"][size] = price
                cur["cur"].add(curcode)
                cur["rows"] += 1
            elif len(t.split()) >= 3:
                out["ignored"].append(f"page {pg}: {t[:70]}")

    # ---- page-2 totals: "items  quantity of total orders  total amount in:EUR" and the three numbers under it
    tot_qty = tot_amt = n_items = None
    for i, (pg, t) in enumerate(lines):
        if re.search(r"total\s+amount\s+in", t, re.I):
            mm = None
            for _, x in lines[i:i + 4]:
                mm = _TOTALS_ROW.search(x)
                if mm:
                    break
            if mm:
                n_items, tot_qty, tot_amt = int(mm.group(1)), _int(mm.group(2)), parse_number(mm.group(3))
                raw["totals.total_amount"] = mm.group(0)
            cm = re.search(r"total\s+amount\s+in\s*:?\s*([A-Z]{3})", t)
            if cm:
                h["currency"] = cm.group(1)
            break

    # ---- lines
    all_cur = set()
    for k, b in enumerate(blocks):
        sizes = b["sizes"]
        all_cur |= b["cur"]
        if not sizes:
            warn.append(f"lines[{k}].sizes: no size rows found in colour block {k + 1}")
            continue
        qty = sum(sizes.values())
        if b["total"] is not None and b["total"] != qty:
            warn.append(f"lines[{k}].qty: the sizes add up to {qty} but 'Total quantity of items' says {b['total']}")
        if b["total"] is None:
            warn.append(f"lines[{k}].qty: no 'Total quantity of items' found for colour block {k + 1}")
        prices = {p for p in b["prices"].values() if p is not None}
        L = {"_page": b["page"], "style": b.get("style"), "article_no": b.get("article"), "colour": b.get("colour", ""), "sizes": sizes, "qty": qty}
        if prices:
            L["line_total"] = round(sum(sizes[s] * (b["prices"][s] or 0) for s in sizes), 2)
            if len(prices) > 1:
                L["unit_price"] = round(L["line_total"] / qty, 4)          # weighted average; the per-size prices are shown as text
                L["price_by_size"] = ", ".join(f"{s}: {b['prices'][s]}" for s in sizes)
                if any(b["prices"][s] is None for s in sizes):
                    warn.append(f"lines[{k}].unit_price: some sizes have a price and some have none: check the prices by size")
            else:
                L["unit_price"] = b["prices"][next(iter(sizes))]
        out["lines"].append(L)
    if not blocks:
        out["table_found"] = False
    if len(all_cur) == 1:
        h.setdefault("currency", next(iter(all_cur)))
        if h["currency"] != next(iter(all_cur)):
            warn.append(f"header.currency: rows say {next(iter(all_cur))} but the total says {h['currency']}")
    elif len(all_cur) > 1:
        warn.append(f"header.currency: more than one currency in the size rows ({sorted(all_cur)})")

    # ---- document totals
    if tot_amt is not None:
        out["totals"]["total_amount"] = tot_amt
        h["total_amount"] = tot_amt
    else:
        out["missing"].append("totals.total_amount")
    if tot_qty is not None:
        out["totals"]["total_qty"] = tot_qty
    else:
        sums = [b["total"] for b in blocks if b["total"] is not None]
        if sums and len(sums) == len(blocks):
            out["totals"]["total_qty"] = sum(sums)
    if n_items is not None and n_items != len(blocks):
        warn.append(f"lines: the document says {n_items} item(s) but {len(blocks)} colour block(s) were read")
    out["header"] = {k: v for k, v in h.items()}
    out["evidence"] = {"text": " | ".join(ev)[:6000], "kind": title}
    return out


_PACK_HINT = re.compile(r"\b(?:\d+\s*[- ]?\s*(?:er\s*)?pack\w*|pack(?:s|ung|ungen)?\b|doppelpack|multipack|\d+\s*[- ]?\s*er\b|set of \d+|"
                        r"\d+\s*(?:pcs|st[uü]ck|stk)\.?\s*(?:set|pack\w*))", re.I)


def pack_warning(ex):
    """The item text talks about a pack or set and nobody has set the Order Unit: a person must say what to enter (and the program learns from it)."""
    h = ex.get("header") or {}
    if str(h.get("unit_label") or "").strip():
        return
    m = _PACK_HINT.search((ex.get("evidence") or {}).get("text") or "")
    if m:
        ex.setdefault("warnings", []).append(
            f"header.unit_label: the item text mentions a pack or set (\"{m.group(0)}\"): fill in the Order Unit (leave empty for PCS), the program learns from it")


def try_read(doc):
    """-> (BuiltinFormat, extraction) when a built-in reader recognises the document, else None."""
    try:
        if recognises(doc):
            ex = read_po_sheet(doc)
            return BuiltinFormat(PO_SHEET_ID, "Order sheet group"), ex
    except Exception:
        return None            # a reader bug must never stop a file: it falls back to the normal path
    return None


# ------------------------------------------------------------------ several orders in one PDF
def split_plan(doc):
    """A PDF that holds several purchase orders one after another (each order is 2+ pages, and every page repeats the PO number under
    its 'PO Number' label). -> [(po_number, first_page, last_page)] counting pages from 1, or None when the PDF is one order or the
    pages cannot be assigned safely."""
    if not recognises(doc):
        return None
    lines = _lines(doc)
    segs = []
    for pg in doc.pages:
        cands = set(_po_numbers(lines, pg.n))
        if len(cands) > 1:
            return None                              # two numbers on one page: not safe to cut
        po = next(iter(cands)) if cands else None
        if po and segs and segs[-1][0] == po:
            segs[-1][2] = pg.n
        elif po:
            segs.append([po, pg.n, pg.n])
        elif segs:
            segs[-1][2] = pg.n                       # a continuation page without a number belongs to the order before it
        else:
            segs.append([None, pg.n, pg.n])          # leading page(s) without a number: joined to the first order below
    if segs and segs[0][0] is None:
        if len(segs) < 2:
            return None
        segs[1][1] = segs[0][1]
        segs = segs[1:]
    pos = [x[0] for x in segs]
    if len(segs) < 2 or len(set(pos)) != len(pos):
        return None                                  # one order, or the same PO twice (not contiguous): leave the file whole
    return [tuple(x) for x in segs]


def write_parts(src_path, plan, out_paths):
    """Write each (po, first, last) page range of src_path to its own PDF."""
    import pypdfium2 as pdfium

    src = pdfium.PdfDocument(str(src_path))
    try:
        for (po, a, b), out in zip(plan, out_paths):
            new = pdfium.PdfDocument.new()
            try:
                new.import_pages(src, list(range(a - 1, b)))
                new.save(str(out))
            finally:
                new.close()
    finally:
        src.close()
