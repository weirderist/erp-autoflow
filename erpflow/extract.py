"""Extraction engine: applies a Recipe to a parsed Doc. Pure and deterministic: same PDF + same recipe = same values.

Header fields are found by their printed label (value to the right of it or below it). The line-item table is cut into
columns by the recipe's x-ranges (page fractions); size quantities are matched to the size names read from the REAL header
row of that PDF, so numeric sizes (28, 30, 32) work even though the recipe was written from masked text.

Anything unclear is reported (warnings / low_conf / missing), never guessed.
"""
import datetime as dt
import re

import regex

from .fingerprint import _eq, _pages_for
from .pdfread import norm

RX_TIMEOUT = 0.5      # seconds a recipe regex may run: patterns come from a model


def _lt(text):
    return [norm(w) for w in text.split() if norm(w)]


def _starts(toks, k, lt, fuzzy):
    if not lt or k + len(lt) > len(toks):
        return False
    return all(_eq(toks[k + j], lt[j], fuzzy) for j in range(len(lt)))


def _rx(pattern, text):
    try:
        return regex.search(pattern, text, timeout=RX_TIMEOUT)
    except TimeoutError:
        return None


def parse_number(s):
    s = re.sub(r"[^\d,.\-]", "", str(s))
    if not re.search(r"\d", s):
        return None
    if "," in s and "." in s:
        s = s.replace(".", "").replace(",", ".") if s.rfind(",") > s.rfind(".") else s.replace(",", "")
    elif "," in s:
        parts = s.split(",")
        s = s.replace(",", "") if len(parts) > 1 and len(parts[-1]) == 3 else s.replace(",", ".")
    try:
        f = float(s)
    except ValueError:
        return None
    return int(f) if f.is_integer() else f


def parse_date(s, formats):
    s = re.sub(r"\s+", " ", s.strip())
    for f in formats or ["%Y-%m-%d"]:
        try:
            return dt.datetime.strptime(s, f).date().isoformat()
        except ValueError:
            continue
    return None


def _min_conf(words):
    c = [w.conf for w in words if w.conf is not None]
    return min(c) if c else None


class _Ctx:
    def __init__(self, doc, recipe, conf_min):
        self.doc = doc
        self.fuzzy = doc.source_type != "text"
        self.conf_min = conf_min
        labs = [lab.t for lab in recipe.labels] + [r.label for r in recipe.fields.values()] \
            + [r.label for r in recipe.totals.values()] + list(recipe.table.header_anchor)
        seen, self.stop = set(), []
        for t in labs:
            lt = tuple(_lt(t))
            if lt and lt not in seen:
                seen.add(lt)
                self.stop.append(list(lt))


def _find_label(page, lt, fuzzy):
    for li, line in enumerate(page.lines):
        toks = [norm(w.t) for w in line.words]
        for i in range(len(toks) - len(lt) + 1):
            if _starts(toks, i, lt, fuzzy):
                yield li, i, i + len(lt)


def _value_right(line, i1, ctx, own):
    toks = [norm(w.t) for w in line.words]
    out = []
    for k in range(i1, len(line.words)):
        if any(s != own and _starts(toks, k, s, ctx.fuzzy) for s in ctx.stop):
            break
        out.append(line.words[k])
    while out and not norm(out[0].t):          # a lone ":" or "-" between label and value
        out.pop(0)
    return [out]


def _value_below(page, li, i0, i1, ctx, own, nlines):
    line = page.lines[li]
    toks = [norm(w.t) for w in line.words]
    x_lo = line.words[i0].x0 - 0.02
    x_hi = 1.01
    for k in range(i1, len(line.words)):
        if any(s != own and _starts(toks, k, s, ctx.fuzzy) for s in ctx.stop):
            x_hi = line.words[k].x0 - 0.005
            break
    got = []
    for L in page.lines[li + 1:]:
        if L.cy - line.cy > 0.08:
            break
        ws = [w for w in L.words if x_lo <= w.x0 < x_hi]
        if ws:
            got.append(ws)
        if len(got) >= nlines:
            break
    return got


def _field(doc, rule, ctx):
    """-> (value, raw_text, min_conf, problem). problem: None | label_not_found | pattern_no_match | bad_date | bad_number"""
    own = _lt(rule.label)
    problem, first_raw = "label_not_found", None
    for pg in _pages_for(doc, rule.page):
        for li, i0, i1 in _find_label(pg, own, ctx.fuzzy):
            line = pg.lines[li]
            groups = _value_right(line, i1, ctx, own) if rule.where == "right" else _value_below(pg, li, i0, i1, ctx, own, rule.lines)
            words = [w for g in groups for w in g]
            text = ", ".join(" ".join(w.t for w in g) for g in groups if g).strip()
            if not text:
                continue
            first_raw = first_raw or text
            raw = text
            if rule.pattern:
                m = _rx(rule.pattern, text)
                if not m:
                    problem = "pattern_no_match"
                    continue
                raw = (m.group(1) if m.re.groups else m.group(0)).strip()
            conf = _min_conf(words)
            if rule.type == "date":
                v = parse_date(raw, rule.date_formats)
                return v, raw, conf, (None if v else "bad_date")
            if rule.type == "number":
                v = parse_number(raw)
                return v, raw, conf, (None if v is not None else "bad_number")
            return raw, raw, conf, None
    return None, first_raw, None, problem


# ------------------------------------------------------------------------- table
def _line_has_all(line, anchors, fuzzy):
    toks = [norm(w.t) for w in line.words]
    return all(any(_starts(toks, k, a, fuzzy) for k in range(len(toks))) for a in anchors if a)


def _size_header(line, rng):
    sizes = [(w.t.strip(), w.cx) for w in line.words if rng[0] <= w.cx < rng[1]]
    return sizes


def _assign(line, rule):
    cells, size_words = {}, []
    for w in line.words:
        if rule.size_range and rule.size_range[0] <= w.cx < rule.size_range[1]:
            size_words.append(w)
            continue
        for col, (a, b) in rule.columns.items():
            if a <= w.cx < b:
                cells.setdefault(col, []).append(w)
                break
    return cells, size_words


def _nearest_size(hdr, cx):
    if not hdr:
        return None
    centers = sorted(c for _, c in hdr)
    gaps = [b - a for a, b in zip(centers, centers[1:])]
    tol = 0.6 * min(gaps) if gaps else 0.05
    name, c = min(hdr, key=lambda s: abs(s[1] - cx))
    return name if abs(c - cx) <= tol else None


def _table_size_rows(doc, rule, ctx, out):
    """One row per size (size, price, quantity); the whole table is ONE line item. Style/colour come from the header fields."""
    anchors = [_lt(a) for a in rule.header_anchor]
    stop = [_lt(s) for s in rule.stop_labels]
    sizes, prices, started, ended, first_page = {}, [], False, False, None
    for pg in doc.pages:
        hi = next((i for i, L in enumerate(pg.lines) if _line_has_all(L, anchors, ctx.fuzzy)), None)
        if hi is None:
            if not started:
                continue
            start = 0
        else:
            started, start = True, hi + 1
        for line in pg.lines[start:]:
            toks = [norm(w.t) for w in line.words]
            if any(_starts(toks, 0, s, ctx.fuzzy) for s in stop):
                ended = True
                break
            if _line_has_all(line, anchors, ctx.fuzzy):
                continue
            cells, _ = _assign(line, rule)
            size = " ".join(w.t for w in cells.get(rule.size_column, [])).strip()
            qty = parse_number(" ".join(w.t for w in cells.get("qty", [])))
            ok = bool(size) and qty is not None and (not rule.row_start_pattern or _rx(rule.row_start_pattern, size))
            if not ok:
                if len(line.words) >= 3:
                    out["ignored"].append(f"page {pg.n}: {line.text[:70]}")
                continue
            first_page = first_page or pg.n
            path = "lines[0].sizes"
            if size in sizes:
                out["warnings"].append(f"{path}: size {size} appears twice")
            else:
                sizes[size] = qty
            if "unit_price" in cells:
                pr = parse_number(" ".join(w.t for w in cells["unit_price"]))
                if pr is not None:
                    prices.append(pr)
            for col in ("qty", rule.size_column):
                c = _min_conf(cells.get(col, []))
                if c is not None and c < ctx.conf_min:
                    out["low_conf"].append(f"{path}.{size}")
        if ended:
            break
    out["table_found"] = started
    if not sizes:
        out["lines"] = []
        return
    line = {"_page": first_page, "sizes": sizes, "qty": sum(sizes.values())}
    if prices:
        if len(set(prices)) > 1:
            out["warnings"].append(f"lines[0].unit_price: the price differs between sizes ({sorted(set(prices))})")
        line["unit_price"] = prices[0]
    for k, hk in rule.from_header.items():
        line[k] = out["header"].get(hk)
        if line[k] in (None, ""):
            out["warnings"].append(f"lines[0].{k}: header field {hk!r} is empty")
    out["lines"] = [line]


def _table(doc, rule, ctx, out):
    if rule.mode == "size_rows":
        return _table_size_rows(doc, rule, ctx, out)
    anchors = [_lt(a) for a in rule.header_anchor]
    stop = [_lt(s) for s in rule.stop_labels]
    rows, started, hdr, ended = [], False, [], False
    last_cy = None
    for pg in doc.pages:
        hi = next((i for i, L in enumerate(pg.lines) if _line_has_all(L, anchors, ctx.fuzzy)), None)
        if hi is None:
            if not started:
                continue
            start = 0
            out["warnings"].append(f"page {pg.n}: table header row not found; treated as continuation")
        else:
            started, start = True, hi + 1
            if rule.size_range:
                hdr = _size_header(pg.lines[hi], rule.size_range) or hdr
        last_cy = None
        for line in pg.lines[start:]:
            toks = [norm(w.t) for w in line.words]
            if any(_starts(toks, 0, s, ctx.fuzzy) for s in stop):          # the totals row starts with its label
                ended = True
                break
            if _line_has_all(line, anchors, ctx.fuzzy):          # repeated header inside the table
                continue
            cells, size_words = _assign(line, rule)
            key = " ".join(w.t for w in cells.get(rule.key_column, [])).strip()
            is_row = bool(key) and (not rule.row_start_pattern or _rx(rule.row_start_pattern, key))
            if is_row:
                row = {"_page": pg.n, "sizes": {}}
                for col, ws in cells.items():
                    text = " ".join(w.t for w in ws).strip()
                    if col in rule.number_columns:
                        n = parse_number(text)
                        if n is None and text:
                            out["warnings"].append(f"lines[{len(rows)}].{col}: {text!r} is not a number")
                        row[col] = n if n is not None else (text or None)
                    else:
                        row[col] = text
                    c = _min_conf(ws)
                    if c is not None and c < ctx.conf_min:
                        out["low_conf"].append(f"lines[{len(rows)}].{col}")
                for w in size_words:
                    n = parse_number(w.t)
                    name = _nearest_size(hdr, w.cx)
                    path = f"lines[{len(rows)}].sizes"
                    if n is None:
                        out["warnings"].append(f"{path}: {w.t!r} is not a number")
                    elif name is None:
                        out["warnings"].append(f"{path}: quantity {n} is not under any size column")
                    elif name in row["sizes"]:
                        out["warnings"].append(f"{path}: two numbers under size {name}")
                    else:
                        row["sizes"][name] = n
                    if w.conf is not None and w.conf < ctx.conf_min:
                        out["low_conf"].append(f"{path}.{name or w.t}")
                rows.append(row)
                last_cy = line.cy
            elif not key and rows and last_cy is not None and line.cy - last_cy <= 0.035 and not size_words \
                    and all(c not in rule.number_columns for c in cells):
                for col, ws in cells.items():                       # wrapped description etc.
                    rows[-1][col] = (rows[-1].get(col, "") + " " + " ".join(w.t for w in ws)).strip()
                last_cy = line.cy
            elif len(line.words) >= 3:
                out["ignored"].append(f"page {pg.n}: {line.text[:70]}")
        if ended:
            break
    out["table_found"] = started
    out["lines"] = rows


# ------------------------------------------------------------------------- main entry
def extract(doc, recipe, conf_min=80):
    ctx = _Ctx(doc, recipe, conf_min)
    out = {"header": {}, "raw": {}, "lines": [], "totals": {}, "warnings": [], "missing": [],
           "low_conf": [], "ignored": [], "table_found": False, "pages": len(doc.pages),
           "source_type": doc.source_type, "known_sizes": list(getattr(recipe, "known_sizes", []))}
    for group, rules in (("header", recipe.fields), ("totals", recipe.totals)):
        for name, rule in rules.items():
            v, raw, conf, problem = _field(doc, rule, ctx)
            out[group][name] = v
            if raw is not None:
                out["raw"][f"{group}.{name}"] = raw
            if problem == "label_not_found":
                out["missing"].append(f"{group}.{name}")
            elif problem:
                out["warnings"].append(f"{group}.{name}: {problem.replace('_', ' ')} (read {raw!r})")
            if conf is not None and conf < conf_min:
                out["low_conf"].append(f"{group}.{name}")
    out["header"].setdefault("buyer", recipe.buyer)
    _table(doc, recipe.table, ctx, out)
    return out


def size_names(ex):
    """All size names an extraction shows (used to remember a format's sizes at approval)."""
    return sorted({k for L in ex["lines"] for k in (L.get("sizes") or {})})


def diff_extractions(a, b):
    """Field-by-field differences between two extractions of the same PDF (used for the 2-agent cross-check)."""
    d = []
    for grp in ("header", "totals"):
        for k in sorted(set(a[grp]) | set(b[grp])):
            if a[grp].get(k) != b[grp].get(k):
                d.append(f"{grp}.{k}: A={a[grp].get(k)!r}  B={b[grp].get(k)!r}")
    if len(a["lines"]) != len(b["lines"]):
        d.append(f"number of line items: A={len(a['lines'])}  B={len(b['lines'])}")
    for i, (x, y) in enumerate(zip(a["lines"], b["lines"])):
        for k in sorted((set(x) | set(y)) - {"_page"}):
            if x.get(k) != y.get(k):
                d.append(f"lines[{i}].{k}: A={x.get(k)!r}  B={y.get(k)!r}")
    return d
