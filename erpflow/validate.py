"""Checks on an extraction. Nothing is entered into the ERP unless these pass (or a person has reviewed the values).

Problem kinds decide where a file goes:
  structural  the format did not read properly (required header field absent, no line items): the FORMAT may be wrong
  data        the numbers do not add up / dates are inconsistent: the PDF or the reading may be wrong -> a person looks
  ocr         a value from a scan is below the confidence limit -> a person looks
  duplicate   this purchase order was already entered or is already in the queue -> a person looks
"""
import json
import re

from . import labels, settings


def po_key(header, cfg=None):
    keys = (cfg or settings.load())["duplicate_key"]
    parts = [re.sub(r"\s+", " ", str(header.get(k) or "")).strip().casefold() for k in keys]
    return "|".join(parts) if all(parts) else None


def _p(kind, path, msg):
    return {"kind": kind, "path": path, "msg": msg}


def validate(ex, fields_cfg=None, db=None, file_id=None, format_id=None):
    """-> list of problems (empty = clean). ex is the dict from extract.extract (or a reviewed copy of it)."""
    cfg = settings.load()
    fc = fields_cfg if fields_cfg is not None else settings.erp_fields()
    probs = []
    h, lines = ex["header"], ex["lines"]

    for name, spec in fc.get("header", {}).items():
        if spec.get("required") and h.get(name) in (None, ""):
            probs.append(_p("structural", f"header.{name}", f"{labels.nice(name)} was not found on the PDF"))
    if not ex.get("table_found"):
        probs.append(_p("structural", "lines", "the table of order lines was not found"))
    elif not lines:
        probs.append(_p("structural", "lines", "no order lines were found"))

    for name, spec in fc.get("line", {}).items():
        if not spec.get("required"):
            continue
        absent = [i for i, L in enumerate(lines) if L.get(name) in (None, "")]
        if lines and len(absent) == len(lines):
            probs.append(_p("structural", f"lines.{name}", f"{labels.nice(name)} is empty on every line"))
        else:
            for i in absent:
                probs.append(_p("data", f"lines[{i}].{name}", f"line {i + 1}: {labels.nice(name)} is empty"))

    for i, L in enumerate(lines):
        qty = L.get("qty")
        if qty is not None and not isinstance(qty, (int, float)):
            probs.append(_p("data", f"lines[{i}].qty", f"quantity {qty!r} is not a number"))
            continue
        sizes = L.get("sizes") or {}
        if fc.get("sizes_required") and lines and not sizes:
            probs.append(_p("data", f"lines[{i}].sizes", "no size quantities found"))
        if sizes and qty is not None and sum(sizes.values()) != qty:
            probs.append(_p("data", f"lines[{i}].qty", f"sizes add up to {sum(sizes.values())} but the line quantity is {qty}"))
        up, lt = L.get("unit_price"), L.get("line_total")
        if all(isinstance(x, (int, float)) for x in (qty, up, lt)) and abs(qty * up - lt) > max(0.02, 0.005 * abs(lt)):
            probs.append(_p("data", f"lines[{i}].line_total", f"{qty} x {up} = {qty * up:.2f} but the line total is {lt}"))

    if ex.get("source_type") != "text" and ex.get("known_sizes"):
        known = set(ex["known_sizes"])
        bad = sorted({k for L in lines for k in (L.get("sizes") or {}) if k not in known})
        if bad:
            probs.append(_p("ocr", "lines.sizes", f"size name(s) {bad} not among this format's known sizes {sorted(known)}: likely an OCR misread"))

    tq = ex.get("totals", {}).get("total_qty")
    if tq is not None and lines and all(isinstance(L.get("qty"), (int, float)) for L in lines):
        s = sum(L["qty"] for L in lines)
        if s != tq:
            probs.append(_p("data", "totals.total_qty", f"line quantities add up to {s} but the document total is {tq}"))
    ta = ex.get("totals", {}).get("total_amount")
    if ta is not None and lines and all(isinstance(L.get("line_total"), (int, float)) for L in lines):
        s = sum(L["line_total"] for L in lines)
        if abs(s - ta) > max(0.05, 0.005 * abs(ta)):
            probs.append(_p("data", "totals.total_amount", f"line totals add up to {s:.2f} but the document total is {ta}"))

    po, sh = h.get("po_date"), h.get("ship_date")
    if po and sh and sh < po:
        probs.append(_p("data", "header.ship_date", f"ship date {sh} is before the PO date {po}"))

    for w in ex.get("warnings", []):
        probs.append(_p("data", w.split(":")[0], w))
    for path in ex.get("low_conf", []):
        probs.append(_p("ocr", path, f"{path}: hard to read on the scan (OCR); compare with the PDF"))

    if db is not None:
        key = po_key(h, cfg)
        if key:
            done = already_in_erp(db, key, file_id, cfg)
            if done:
                probs.append(_p("duplicate", "header.po_number", f"this purchase order was already entered, or Save was pressed for it (file #{done}): it may be in the ERP"))
            else:
                q = queued_twin(db, key, h, file_id, cfg)
                if q:
                    probs.append(_p("duplicate", "header.po_number", f"same purchase order is already in the queue (file #{q})"))
    if db is not None:
        fid = format_id
        if not fid and file_id:
            r = db.one("SELECT format_id FROM files WHERE id=?", (file_id,))
            fid = r and r["format_id"]
        if fid:
            from . import rules
            probs.extend(rules.check(db, fid, ex))
    return probs


def already_in_erp(db, key, file_id, cfg=None):
    """File id of ANOTHER file whose Save was pressed (live) for this purchase order, even when its read-back failed or it was
    interrupted: the order may exist in the ERP. None = no such file."""
    r = db.one("SELECT file_id FROM entries WHERE po_key=? AND mode='live' AND (ok=1 OR committed=1) AND file_id IS NOT ? LIMIT 1", (key, file_id))
    if r:
        return r["file_id"]
    for row in db.all("SELECT DISTINCT f.id, f.extracted_json FROM line_commits lc JOIN files f ON f.id=lc.file_id WHERE f.id IS NOT ?", (file_id,)):
        try:
            if po_key(json.loads(row["extracted_json"])["header"], cfg) == key:
                return row["id"]              # a Save was started for it (power cut or crash before the result was written)
        except Exception:
            continue
    return None


def queued_twin(db, key, h, file_id, cfg=None):
    """Another file in the queue (ready / being entered / entered) with the same PO key. Every candidate is checked, not just the first."""
    like = "%" + str(h.get("po_number")).replace("%", "") + "%"
    for q in db.all("SELECT id, extracted_json FROM files WHERE id IS NOT ? AND status IN ('ready','entering','entered') AND extracted_json LIKE ?", (file_id, like)):
        try:
            if po_key(json.loads(q["extracted_json"])["header"], cfg) == key:
                return q["id"]
        except Exception:
            continue
    return None


def worst(probs):
    """Where does a problem list send a file? 'ok' | 'structural' | 'review'."""
    if not probs:
        return "ok"
    return "structural" if any(p["kind"] == "structural" for p in probs) else "review"
