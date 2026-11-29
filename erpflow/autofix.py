"""Claude fills in what the program could not read, BEFORE a person is asked.

Claude is shown the (masked) page text, the values read so far and what is wrong. It answers with small corrections only. The PC then
checks every correction against the real PDF text (a value that is not on the page is thrown away) and keeps the corrections only if the
order has fewer problems afterwards. Nothing Claude says reaches the ERP without passing both checks.
"""
import datetime as dt
import json
import re
from decimal import Decimal, InvalidOperation

from . import labels, mask
from .extract import parse_date, parse_number

HEADER_OK = {"po_number", "po_date", "ship_date", "season", "currency", "terms", "order_kind", "call_order", "total_amount",
             "brand_text", "brand_name", "buyer"}
LINE_OK = {"style", "colour", "qty", "unit_price", "line_total", "price_by_size"}
DATES = {"po_date", "ship_date"}
DATE_FORMATS = ("%d.%m.%Y", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%y", "%d/%m/%y", "%Y-%m-%d", "%d %b %Y", "%d-%b-%Y", "%b %d, %Y")
NUMERIC = {"qty", "unit_price", "line_total", "total_amount"}

SYSTEM = ("You correct data that a program read from a purchase-order PDF. You are given the page text with word positions, the values read so far "
          "and what is wrong with them. Answer with the smallest set of corrections. Rules: only values that are printed on the page; never "
          "calculate, guess or invent; dates as YYYY-MM-DD; numbers without thousands separators; if you cannot read a value from the page, "
          "leave it out. An empty list is a correct answer. Every digit is hidden from you and shown as 9: for a value that has digits, answer "
          "with the text exactly as shown (with the 9s) and give x and y of its first word as printed in the page text; the program reads the "
          "real characters there.")
SCHEMA = {"type": "object", "additionalProperties": False, "required": ["fixes", "note"], "properties": {
    "note": {"type": "string"},
    "fixes": {"type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["where", "field", "value"], "properties": {
        "where": {"type": "string", "enum": ["header", "line", "size"]},
        "line": {"type": "integer", "description": "line number, 1 = first line (line and size only)"},
        "field": {"type": "string", "description": "header/line field name; for size: the size name"},
        "value": {"type": "string"}, "x": {"type": "number"}, "y": {"type": "number"}}}}}}


def prompt_for(doc, ex, problems):
    shown = {"header": {k: v for k, v in ex["header"].items() if v not in (None, "")},
             "lines": [{k: v for k, v in L.items() if k not in ("_page", "raw")} for L in ex["lines"][:25]]}
    return ("PAGE TEXT\n" + mask.render_doc(doc, max_pages=3) + "\n\nVALUES READ SO FAR\n"
            + mask.hide_digits(mask.mask_text(json.dumps(shown, ensure_ascii=False, default=str)))
            + "\n\nWHAT IS WRONG\n" + "\n".join("- " + mask.hide_digits(mask.mask_text(p)) for p in problems)
            + "\n\nAllowed header fields: " + ", ".join(sorted(HEADER_OK)) + ". Allowed line fields: " + ", ".join(sorted(LINE_OK))
            + ". Use where=size with field = the size name to correct one size quantity of a line.")


def _blob(doc):
    return " ".join(w.t for p in doc.pages for w in p.words)


def _num(s):
    try:
        return Decimal(re.sub(r"[,\s]", "", str(s)))
    except InvalidOperation:
        return None


def on_page(field, value, blob):
    """Is this value really printed in the PDF text? (dates in any usual notation, numbers ignoring separators)"""
    v = str(value).strip()
    if not v:
        return False
    low = blob.casefold()
    if field in DATES:
        try:
            d = dt.date.fromisoformat(v)
        except ValueError:
            return False
        return any(d.strftime(f).casefold() in low for f in DATE_FORMATS)
    if field in NUMERIC or field.isdigit() or re.fullmatch(r"-?[\d.,]+", v):
        want = _num(v)
        if want is None:
            return False
        return any(_num(t) == want for t in re.findall(r"-?\d[\d.,]*\d|\d", blob))
    return re.sub(r"\s+", " ", v).casefold() in re.sub(r"\s+", " ", low)


def _read_at(doc, field, shown, x, y):
    """The real text at the place Claude points to, only when it looks exactly like what Claude saw. None = not there, or not clear."""
    words, found = shown.split(), set()
    hidden = lambda s: re.sub(r"\d", "9", s)
    for page in doc.pages:
        for line in page.lines:
            if abs(line.cy - y) > 0.006:
                continue
            for i, w in enumerate(line.words):
                text = " ".join(t.t for t in line.words[i:i + len(words)])
                if abs(w.x0 - x) <= 0.015 and hidden(text) == hidden(shown):
                    found.add(text)
    if len(found) != 1:
        return None
    real = found.pop()
    if field in DATES:
        return parse_date(real, DATE_FORMATS)
    if field in NUMERIC or field.isdigit():
        n = parse_number(real)
        return None if n is None else str(n)
    return real


def verified(doc, ex, fixes):
    """-> (list of fixes whose value is on the page and whose target exists, list of reasons for the others)"""
    blob, good, bad = _blob(doc), [], []
    for f in fixes or []:
        w, field, val = f.get("where"), str(f.get("field") or ""), str(f.get("value") or "").strip()
        n = int(f.get("line") or 0)
        placed = False
        if re.search(r"\d", val) and f.get("x") is not None and f.get("y") is not None:      # Claude saw digits as 9: the PC reads the real value there
            real = _read_at(doc, "0" if w == "size" else field, val, float(f["x"]), float(f["y"]))
            val, placed = (real, True) if real else (val, False)
        ok_target = ((w == "header" and field in HEADER_OK) or (w == "line" and field in LINE_OK and 1 <= n <= len(ex["lines"]))
                     or (w == "size" and 1 <= n <= len(ex["lines"]) and field))
        if not ok_target:
            bad.append(f"{w} {field}: not something Claude may change")
        elif not placed and set(re.findall(r"\d", val)) == {"9"}:      # that is the hidden form Claude saw, with no place to read it from
            bad.append(f"{labels.nice(field)} = {val}: Claude did not say where it is printed")
        elif not placed and not on_page(field, val, blob):
            bad.append(f"{labels.nice(field)} = {val}: not found on the page")
        else:
            good.append({"where": w, "line": n, "field": field, "value": val})
    return good, bad


def apply(ex, fixes):
    """A copy of ex with the corrections in it (the original is not touched)."""
    ex = json.loads(json.dumps(ex))
    for f in fixes:
        w, field, val = f["where"], f["field"], f["value"]
        if w == "header":
            ex["header"][field] = float(_num(val)) if field in NUMERIC and _num(val) is not None else val
        else:
            L = ex["lines"][f["line"] - 1]
            if w == "size":
                n = _num(val)
                if n is not None:
                    L.setdefault("sizes", {})[field] = int(n)
            elif field == "qty":
                L["qty"] = int(_num(val)) if _num(val) is not None else val
            elif field in ("unit_price", "line_total"):
                L[field] = float(_num(val)) if _num(val) is not None else val
            else:
                L[field] = val
    if any(f["where"] == "size" for f in fixes):
        for L in ex["lines"]:
            if L.get("sizes") and L.get("qty") is None:
                L["qty"] = sum(L["sizes"].values())
    ex["warnings"] = list(ex.get("warnings") or [])
    ex["autofixed"] = [describe(f) for f in fixes]
    return ex


def describe(f):
    where = "" if f["where"] == "header" else f"line {f['line']}: "
    return f"{where}{labels.nice(f['field'])} = {f['value']}"
