"""Learned value shapes: "this buyer's PO number always looks like AAA-99999".

For every format and every code-like field (PO number, style code ...) the program remembers the SHAPE of each value a person
approved or that was entered: letters -> A, digits -> 9, punctuation kept. A rule becomes active only when
  * at least `rule_min_files` files agree, and
  * ALL of them have the same single shape.
If the buyer ever uses two shapes (a person approved a different-looking value) the rule switches itself off: when in doubt it is ignored.
An active rule never blocks anything by itself: a value that breaks it sends the file to "Needs you" with a plain explanation.
Free text (descriptions, addresses, anything with spaces), numbers and dates are never given rules.
"""
import re

from . import settings

CODE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9\-_/.#]*$")
ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SKIP_HEADER = {"buyer"}


def sig(v):
    return re.sub(r"[A-Za-z]", "A", re.sub(r"\d", "9", str(v)))


def _eligible(v):
    return isinstance(v, str) and 1 <= len(v) <= 30 and bool(CODE.match(v)) and not ISO_DATE.match(v)


def observations(ex):
    """-> {field: set(signature)} for one extraction. A free-text value contributes the marker '?', which keeps that field rule-less."""
    out = {}

    def add(name, v):
        if v in (None, "") or isinstance(v, (int, float)) or (isinstance(v, str) and ISO_DATE.match(v)):
            return
        out.setdefault(name, set()).add(sig(v) if _eligible(v) else "?")
    for k, v in (ex.get("header") or {}).items():
        if k not in SKIP_HEADER:
            add("header." + k, v)
    for L in ex.get("lines") or []:
        for k, v in L.items():
            if k not in ("sizes", "_page"):
                add("line." + k, v)
    return out


def learn(db, format_id, file_id, ex):
    if not format_id or not settings.load().get("learn_rules", True):
        return
    if db.one("SELECT 1 FROM rule_learned WHERE file_id=?", (file_id,)):
        return
    for field, sigs in observations(ex).items():
        for s in sigs:
            db.run("INSERT INTO field_sigs(format_id, field, sig, files) VALUES(?,?,?,1) "
                   "ON CONFLICT(format_id, field, sig) DO UPDATE SET files=files+1", (format_id, field, s))
    db.run("INSERT OR IGNORE INTO rule_learned(file_id) VALUES(?)", (file_id,))


def active_rules(db, format_id):
    """-> {field: {"sig": ..., "files": n}} only for fields where every observation has the same single shape."""
    need = settings.load().get("rule_min_files", 5)
    by = {}
    for r in db.all("SELECT field, sig, files FROM field_sigs WHERE format_id=?", (format_id,)):
        by.setdefault(r["field"], []).append(r)
    out = {}
    for field, rows in by.items():
        if len(rows) == 1 and rows[0]["sig"] != "?" and rows[0]["files"] >= need:
            out[field] = {"sig": rows[0]["sig"], "files": rows[0]["files"]}
    return out


def check(db, format_id, ex):
    """-> list of problems (kind 'data') for values that break an active rule."""
    if not format_id:
        return []
    rules, probs = active_rules(db, format_id), []

    def bad(path, name, v, rule):
        probs.append(dict(kind="data", field=path, msg=f"{name} '{v}' does not look like this buyer's other orders (they all look like {rule['sig']}, "
                          f"seen in {rule['files']} files). Check it against the PDF."))
    for k, v in (ex.get("header") or {}).items():
        r = rules.get("header." + k)
        if r and v not in (None, "") and (not _eligible(str(v)) or sig(v) != r["sig"]):
            bad("header." + k, k, v, r)
    for i, L in enumerate(ex.get("lines") or []):
        for k, v in L.items():
            r = rules.get("line." + k)
            if r and v not in (None, "") and not isinstance(v, (int, float, dict)) and (not _eligible(str(v)) or sig(v) != r["sig"]):
                bad(f"lines[{i}].{k}", k, v, r)
    return probs


def describe(db, format_id):
    return [dict(field=f, shape=r["sig"], files=r["files"]) for f, r in sorted(active_rules(db, format_id).items())]


def reset(db, format_id, field=None):
    if field:
        db.run("DELETE FROM field_sigs WHERE format_id=? AND field=?", (format_id, field))
    else:
        db.run("DELETE FROM field_sigs WHERE format_id=?", (format_id,))
