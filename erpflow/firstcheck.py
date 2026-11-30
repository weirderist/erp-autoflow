"""The first real order of every format is checked by Claude before each Save.

The program types the order. Before every Save click of that first order, Claude is shown the PDF's text, the values being entered and what
the ERP form shows right now, and answers: save, or stop. A stop keeps Claude's instructions with the format, so they are there for the
person and for every later request about that format. Once an order of a format has been checked and entered, that format is never checked again.

What Claude sees here: the REAL digits of that one order (they have to be compared). Names listed in mask_terms stay hidden. Password and
hidden boxes are never read from the page.
"""
import json
import re
import time

from . import mask, readers

SYSTEM = ("You check one purchase order that a program is about to SAVE in an ERP. You get the PDF text, the values the program is entering, "
          "the list of boxes the program filled before THIS Save, and what the ERP form shows now. Judge ONLY the boxes in that list: say "
          "ok=true when each of them agrees with the PDF and with the values being entered and sits in the right box. The order is saved "
          "in several steps, and the ERP fills many boxes itself from its own master data (for example its rate, exchange rate, entry date, "
          "article number, repeat tick, colour list). A box that is NOT in the list is never a reason to stop, whether it is empty, "
          "different from the PDF or unticked; sizes, quantities and rates are entered in a later step unless the list holds them. Only for "
          "a listed box that is wrong, or that you cannot tell: ok=false, list the problems, and write short plain instructions for a person who is not "
          "technical on how to enter it properly. Set pdf_reading_wrong=true when the program misread the PDF; then give corrections "
          "using only values printed on the PDF (dates as YYYY-MM-DD).")
SCHEMA = {"type": "object", "additionalProperties": False, "required": ["ok", "problems", "instructions", "pdf_reading_wrong", "corrections"],
          "properties": {
              "ok": {"type": "boolean"}, "problems": {"type": "array", "items": {"type": "string"}}, "instructions": {"type": "string"},
              "pdf_reading_wrong": {"type": "boolean"},
              "corrections": {"type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["where", "field", "value"],
                              "properties": {"where": {"type": "string", "enum": ["header", "line", "size"]}, "line": {"type": "integer"},
                                             "field": {"type": "string"}, "value": {"type": "string"}}}}}}


def key(format_id, cluster_id, header):
    """What counts as one format. The built-in sheet reader serves several brands, so there it is one per brand."""
    if format_id == readers.PO_SHEET_ID:
        brand = str(header.get("brand") or header.get("brand_name") or "").lower()
        return f"{format_id}|{re.sub(r'[^a-z0-9]', '', brand)}"       # "Sieh an!" and "SIEH AN" are one brand, checked once
    return format_id or f"hand-typed-layout-{cluster_id}"


def record(db, k):
    return db.kv_get(f"first_entry:{k}") or {}


def passed(db, k):
    return record(db, k).get("state") == "passed"


def note(db, k, state, text=None):
    r = record(db, k)
    r["state"], r["at"] = state, time.strftime("%Y-%m-%d %H:%M")
    if text:
        r["notes"] = (r.get("notes", []) + [text[:600]])[-10:]
    db.kv_set(f"first_entry:{k}", r)


def prompt_for(doc, values, snapshot, notes):
    pages = "\n".join(ln.text for p in doc.pages[:3] for ln in p.lines[:150])
    shown = {"header": values.get("header", {}), "lines": [{k: v for k, v in L.items() if not k.startswith("_")} for L in values.get("lines", [])[:25]]}
    text = ("PDF TEXT\n" + pages[:9000]
            + "\n\nVALUES BEING ENTERED\n" + json.dumps(shown, ensure_ascii=False, default=str)[:5000]
            + "\n\nBOXES THE PROGRAM FILLED BEFORE THIS SAVE (judge only these)\n- " + "\n- ".join(snapshot.get("filled") or ["(not known)"])[:3000]
            + f"\n\nERP STEP ABOUT TO BE SAVED: {snapshot.get('stage') or 'the order'}"
            + (f" (line {snapshot['line']})" if snapshot.get("line") else "")
            + "\n\nWHAT THE ERP FORM SHOWS NOW\n" + str(snapshot.get("form", ""))[:7000]
            + ("\n\nEARLIER NOTES ABOUT THIS FORMAT\n- " + "\n- ".join(notes) if notes else ""))
    return mask.mask_text(text)
