"""Built-in drafter: writes a recipe WITHOUT Claude when a text PDF is plainly laid out.

It looks for the usual printed labels ("PO No", "Order Date", "Ship To" ...) and a line-item header row ("Style", "Colour", sizes,
"Qty", "Price", "Amount" ...), builds a RecipeDraft from their positions, and then PROVES it: the draft is applied to the sample and
must read cleanly (sizes add up to each quantity, quantity x price = line total, the printed total matches the sum, every required
header field present, dates parse, what was read equals what was seen). Anything less returns None and the normal Claude path takes
over. The person still approves every format, exactly as for a recipe written by Claude.
Scans are never drafted here: OCR noise needs the stricter path.
"""
import re

from . import extract as X
from . import recipe as R
from . import settings
from . import validate as V

HEADER_SYN = {
    "po_number": ["purchase order number", "purchase order no", "order number", "order no", "po number", "po no", "po #", "order #", "po ref", "order ref"],
    "po_date": ["purchase order date", "order date", "po date", "date of order"],
    "ship_date": ["delivery date", "ship date", "ship by", "ex-factory date", "ex factory date", "shipment date", "due date", "delivery"],
    "terms": ["payment terms", "terms of payment", "terms"],
    "ship_to": ["deliver to", "ship to", "delivery address", "consignee"],
}
COL_SYN = {
    "style": ["item code", "style no", "style number", "style", "article no", "article", "sku", "item no", "item"],
    "description": ["item description", "description", "desc"],
    "colour": ["colour", "color", "shade", "colourway"],
    "qty": ["total qty", "total pcs", "quantity", "qty", "pcs"],
    "unit_price": ["unit price", "price", "rate"],
    "line_total": ["line total", "amount", "value", "total"],
}
TEXT_COLS = ("style", "description", "colour")
SIZE_WORD = re.compile(r"^(XXS|XS|S|M|L|XL|XXL|XXXL|2XL|3XL|4XL|OS|\d{1,3})$", re.I)
TOTAL_START = ("grand total", "sub total", "subtotal", "order total", "totals", "total")
DATE_FORMATS = ["%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%d-%b-%Y", "%d %b %Y", "%d %B %Y", "%d/%m/%y", "%d-%m-%y",
                "%Y-%m-%d", "%m/%d/%Y", "%b %d, %Y", "%B %d, %Y"]
GAP = 0.05          # horizontal gap that separates two cells of the same printed line


def _n(t):
    return t.strip().lower().rstrip(":.,;")


def _phrases(syn):
    return sorted(((p, p.split()) for p in syn), key=lambda x: -len(x[1]))


def _match_at(words, i, toks):
    if i + len(toks) > len(words):
        return False
    return all(_n(words[i + k].t) == toks[k] for k in range(len(toks)))


def _segments(line):
    segs, cur = [], [line.words[0]]
    for a, b in zip(line.words, line.words[1:]):
        if b.x0 - a.x1 > GAP:
            segs.append(cur); cur = []
        cur.append(b)
    segs.append(cur)
    return segs


def _txt(ws):
    return " ".join(w.t for w in ws)


def _find_header_labels(page):
    """-> {field: dict(line_idx, i0, i1, words, label, x, y)} the first (top-most) occurrence of each field's label."""
    found, claimed = {}, set()
    cands = [(f, p, t) for f, syn in HEADER_SYN.items() for p, t in _phrases(syn)]
    cands.sort(key=lambda c: -len(c[2]))
    for li, line in enumerate(page.lines):
        ws = line.words
        for i in range(len(ws)):
            for f, p, toks in cands:
                if (li, i) in claimed or not _match_at(ws, i, toks):
                    continue
                if f in found:
                    continue
                for k in range(len(toks)):
                    claimed.add((li, i + k))
                found[f] = dict(li=li, i0=i, i1=i + len(toks), label=_txt(ws[i:i + len(toks)]).rstrip(":"), x=ws[i].x0, y=ws[i].y0)
    return found


def _value_right(page, lab, all_labels):
    ws = page.lines[lab["li"]].words
    stops = sorted(o["i0"] for o in all_labels.values() if o["li"] == lab["li"] and o["i0"] >= lab["i1"])
    end = stops[0] if stops else len(ws)
    out, prev = [], None
    for w in ws[lab["i1"]:end]:
        if prev is not None and w.x0 - prev.x1 > GAP:
            break
        out.append(w); prev = w
    return out


def _value_below(page, lab, all_labels, hdr_cy):
    out, cy, lines = [], page.lines[lab["li"]].cy, 0
    for li in range(lab["li"] + 1, len(page.lines)):
        L = page.lines[li]
        if L.cy - cy > 0.03 or (hdr_cy is not None and L.cy >= hdr_cy - 0.005) or lines >= 6:
            break
        seg = [w for w in L.words if abs(w.x0 - lab["x"]) < 0.02]
        if not seg:
            break
        # take the cell that starts at the label's x
        first = L.words.index(seg[0])
        cell, prev = [], L.words[first]
        for w in L.words[first:]:
            if w.x0 - prev.x1 > GAP:
                break
            cell.append(w); prev = w
        out.append(cell); cy = L.cy; lines += 1
    return out


def _date_formats(value):
    ok = []
    for f in DATE_FORMATS:
        if X.parse_date(value, [f]):
            ok.append(f)
    return ok


def _header_row(page):
    """-> (line_idx, cells) where cells = [dict(col, x0, x1, text)] for the table header row, or None."""
    cands = [(c, p, t) for c, syn in COL_SYN.items() for p, t in _phrases(syn)]
    cands.sort(key=lambda c: -len(c[2]))
    for li, line in enumerate(page.lines):
        ws, used, cells = line.words, set(), []
        for i in range(len(ws)):
            if i in used:
                continue
            for c, p, toks in cands:
                if any(c == x["col"] for x in cells) or not _match_at(ws, i, toks) or any(i + k in used for k in range(len(toks))):
                    continue
                used.update(range(i, i + len(toks)))
                cells.append(dict(col=c, x0=ws[i].x0, x1=ws[i + len(toks) - 1].x1, text=_txt(ws[i:i + len(toks)]), y=ws[i].y0))
                break
        cols = {c["col"] for c in cells}
        if {"style", "qty"} <= cols and len(cols) >= 4:
            sizes = [dict(col="size", x0=w.x0, x1=w.x1, text=w.t, y=w.y0) for k, w in enumerate(ws) if k not in used and SIZE_WORD.match(w.t.strip())]
            qx = next(c["x0"] for c in cells if c["col"] == "qty")
            first_text = max((c["x1"] for c in cells if c["col"] in TEXT_COLS), default=0)
            sizes = [s for s in sizes if first_text - 0.01 <= s["x0"] < qx]
            if len(sizes) >= 2:
                return li, sorted(cells + sizes, key=lambda c: c["x0"])
    return None


def _ranges(cells):
    cols, size_cells = {}, [c for c in cells if c["col"] == "size"]
    items = []                       # merge the size cells into one block
    seen_size = False
    for c in cells:
        if c["col"] == "size":
            if seen_size:
                items[-1]["x1"] = c["x1"]
                continue
            seen_size = True
            items.append(dict(col="sizes", x0=c["x0"], x1=c["x1"]))
        else:
            items.append(dict(col=c["col"], x0=c["x0"], x1=c["x1"]))
    bounds = []
    for a, b in zip(items, items[1:]):
        bounds.append(b["x0"] - 0.012 if a["col"] in TEXT_COLS else (a["x1"] + b["x0"]) / 2)
    starts = [max(0.0, items[0]["x0"] - 0.02)] + bounds
    ends = bounds + [1.0]
    size_range = None
    for it, a, b in zip(items, starts, ends):
        a, b = round(a, 3), round(b, 3)
        if b <= a:
            return None, None
        if it["col"] == "sizes":
            size_range = [a, b]
        else:
            cols[it["col"]] = [a, b]
    return cols, size_range


def _shape_pattern(values):
    shapes = set()
    for v in values:
        s = re.sub(r"[A-Za-z]+", "\x01", re.sub(r"\d+", "\x02", v))
        shapes.add(s)
    if len(shapes) != 1:
        return None
    s = shapes.pop()
    upper = all(v == v.upper() for v in values)
    out = "".join(re.escape(ch) if ch not in "\x01\x02" else ("[A-Z]+" if upper else "[A-Za-z]+") if ch == "\x01" else r"\d+" for ch in s)
    return "^" + out + "$"


def draft(doc):
    """-> RecipeDraft proven on `doc`, or None (then Claude is asked)."""
    cfg = settings.load()
    if not cfg.get("local_draft", True) or doc.source_type != "text" or not doc.pages:
        return None
    try:
        return _draft(doc, cfg)
    except Exception:
        return None                    # a drafter bug must never get in the way: the normal path takes over


def _draft(doc, cfg):
    page = doc.pages[0]
    labs = _find_header_labels(page)
    hdr = _header_row(page)
    if not hdr or "po_number" not in labs or "po_date" not in labs:
        return None
    hli, cells = hdr
    hdr_cy = page.lines[hli].cy
    labs = {f: l for f, l in labs.items() if page.lines[l["li"]].cy < hdr_cy}
    if "po_number" not in labs or "po_date" not in labs:
        return None

    fields, seen = {}, {}
    for f, lab in labs.items():
        right = _value_right(page, lab, labs)
        if right:
            where, lines, val = "right", 1, _txt(right)
        else:
            below = _value_below(page, lab, labs, hdr_cy)
            if not below:
                if f in ("po_number", "po_date"):
                    return None
                continue                     # an optional field with no value on this sample: left out
            where, lines, val = "below", max(1, len(below)), " ".join(_txt(c) for c in below)
        rule = dict(label=lab["label"], where=where)
        if where == "below" and lines > 1:
            rule["lines"] = lines
        if f in ("po_date", "ship_date"):
            fm = _date_formats(val)
            if not fm:
                return None
            rule.update(type="date", date_formats=fm[:3])
        fields[f] = rule
        seen[f] = val
    if len(fields) < 3:
        return None

    cols, size_range = _ranges(cells)
    if not cols or "qty" not in cols or "style" not in cols:
        return None
    anchors = [next(c["text"] for c in cells if c["col"] == "style"), next(c["text"] for c in cells if c["col"] in ("colour", "qty"))]
    # the end of the table: a line that starts with "total"
    stop = None
    for pg in doc.pages:
        for L in pg.lines:
            low = " ".join(_n(w.t) for w in L.words[:2])
            for t in TOTAL_START:
                if low.startswith(t) and L.cy > hdr_cy if pg is page else low.startswith(t):
                    stop = " ".join(w.t for w in L.words[:len(t.split())])
                    break
            if stop:
                break
        if stop:
            break

    # identity labels: the page's heading text above the first field
    top_cy = min(page.lines[l["li"]].cy for l in labs.values())
    ident = []
    for L in page.lines:
        if L.cy >= top_cy - 0.02:
            break
        for seg in _segments(L):
            t = _txt(seg)
            if re.search(r"\d", t) or not re.search(r"[A-Za-z]{3}", t):
                continue
            ident.append(R.Label(t=t, x=round(seg[0].x0, 3), y=round(seg[0].y0, 3), page="first", identity=True))
    if not ident:
        return None                       # without a heading nothing tells this buyer apart from another
    labels = ident[:3] + [R.Label(t=l["label"], x=round(l["x"], 3), y=round(l["y"], 3)) for l in labs.values()] \
        + [R.Label(t=c["text"], x=round(c["x0"], 3), y=round(c["y"], 3)) for c in cells if c["col"] in ("style", "description", "colour", "unit_price", "line_total")]

    base = dict(buyer=_buyer_name(ident[0].t), labels=labels,
                fields={k: R.FieldRule(**v) for k, v in fields.items()},
                table=R.TableRule(header_anchor=anchors, columns=cols, size_range=size_range, key_column="style",
                                  stop_labels=[stop] if stop else []))
    d = R.RecipeDraft(**base)
    raw = _raw(doc, d, cfg)                          # first pass without a row pattern: footers may sneak in, real rows have a quantity and sizes
    real = [L["style"] for L in raw["lines"] if L.get("style") and L.get("qty") is not None and L.get("sizes")]
    pat = _shape_pattern(real) if real else None
    if pat:
        d.table.row_start_pattern = pat
    ex = _prove(doc, d, cfg, seen)
    if not ex and pat:
        d.table.row_start_pattern = None
        ex = _prove(doc, d, cfg, seen)
    if not ex:
        return None
    total = sum(L["qty"] for L in ex["lines"])
    if stop:
        d.totals = {"total_qty": R.FieldRule(label=stop, where="right", page="last", pattern=r"^\s*(\d[\d,]*)", type="number")}
        ex3 = _prove(doc, d, cfg, seen)
        if not ex3 or ex3["totals"].get("total_qty") != total:
            d.totals = {}
            if not _prove(doc, d, cfg, seen):
                return None
    return d


def _buyer_name(t):
    t = t.strip()
    t = t.title() if t.isupper() else t
    return re.sub(r"\s+(Co|Pvt Ltd|Ltd|Inc|Llc)\.?$", "", t, flags=re.I).strip() or t


def _flat(t):
    return re.sub(r"[\s,]+", " ", str(t)).strip()


def _raw(doc, d, cfg):
    r = R.Recipe(**d.model_dump(), format_id="proposal", source_type="text")
    return X.extract(doc, r, cfg["ocr"]["conf_min"])


def _prove(doc, d, cfg, seen):
    ex = _raw(doc, d, cfg)
    if V.validate(ex, db=None, file_id=None) or len(ex["lines"]) < 2 or ex["warnings"] or ex["missing"]:
        return None
    if any(L.get("qty") is None or not L.get("sizes") for L in ex["lines"]):
        return None
    for f, val in seen.items():                               # what was read must equal what was seen
        got = ex["header"].get(f)
        if got in (None, ""):
            return None
        if d.fields[f].type != "date" and _flat(got) != _flat(val):
            return None
    return ex
