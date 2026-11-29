"""Learning from what people type on the review screen.

When a person approves a file they may fill in details the program could not (Order Unit, Description, Certification). Each approval is
stored together with the item text of the PDF it came from. Once there are enough approvals, Claude (the stronger model, one small request)
is shown those examples and proposes rules. Claude never decides on an order: the PC TESTS every proposed rule against all stored examples
and keeps it only if it is right on every one of them. A rule that fails is stored as rejected together with the reason, and the reason is
sent to Claude with the next request so it can correct itself. Nothing needs a person's approval; the value a rule fills in shows on the
review form and a person's own value always wins.

Three kinds of rule (all scoped to one brand, because a brand's habits are not another's):
  constant  every approved order of this brand has the same value (for example Description "Jersey Dress")
  contains  the value appears exactly when the item text contains a phrase (Certification "CMIA HIP" when it says "cotton made in africa")
  template  the value carries a number written in the item text, found by a regex with one group ("2-pack" -> "2 Pack")

A rule is kept only when it never fills an order differently from what a person typed, and fires on at least MIN_EXAMPLES approvals.
A kept rule stops by itself (status 'stale') as soon as a later approval disagrees with it.
"""
import json
import re
import time

from . import claude_cli, mask

FIELDS = {"unit_label": "Order Unit", "description": "Description", "certification": "Certification"}
MIN_EXAMPLES = 3            # approvals a rule must fire on (and the number of approvals before Claude is asked)
ASK_EVERY = 3               # ask again only after this many new approvals of the same field and brand
MAX_EXAMPLES = 30


def norm(s):
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", str(s or "").lower())).strip()


def brand_key(header):
    return re.sub(r"[^a-z0-9]", "", str(header.get("brand_name") or header.get("brand_text") or "").lower())[:40]


def _has(text, phrase):
    return f" {phrase} " in f" {text} "


# ------------------------------------------------------------------ recording
def record(db, file_id, ex):
    """Store what a person approved for each learnable field, with the PDF's item text. Only files whose reader gave evidence take part."""
    ev = norm((ex.get("evidence") or {}).get("text"))
    if not ev:
        return
    h, brand = ex.get("header") or {}, brand_key(ex.get("header") or {})
    for f in FIELDS:
        db.run("DELETE FROM hand_values WHERE file_id=? AND field=?", (file_id, f))
        db.insert("hand_values", file_id=file_id, field=f, value=str(h.get(f) or "").strip(), evidence=ev, brand=brand, ts=time.time())


# ------------------------------------------------------------------ mining
def _contradicted(rule, rows):
    """An approved order that the rule would have filled differently (or that has no value at all)."""
    return next((r for r in rows if _fire(rule, r["evidence"]) not in (None, "", r["value"])), None)


def check(rule, rows):
    """-> None when the rule is right on every example, else the reason in plain words."""
    if rule["kind"] not in ("constant", "contains", "template") or not rule["value"].strip():
        return "unknown kind or empty value"
    if rule["kind"] == "contains":
        rule["trigger"] = norm(rule["trigger"])
        if not rule["trigger"]:
            return "empty phrase"
    if rule["kind"] == "template":
        try:
            if re.compile(rule["trigger"]).groups != 1 or "{n}" not in rule["value"]:
                return "a template needs a regex with exactly one group and {n} in the value"
        except re.error:
            return "the regex is not valid"
    if rule["kind"] == "constant":
        rule["trigger"] = ""
    bad = _contradicted(rule, rows)
    if bad:
        return f"it would fill \"{_fire(rule, bad['evidence'])}\" on an order a person typed as \"{bad['value']}\" (text: {bad['evidence'][:120]})"
    fired = sum(1 for r in rows if _fire(rule, r["evidence"]) == r["value"])
    if fired < MIN_EXAMPLES:
        return f"it fits only {fired} of the examples (at least {MIN_EXAMPLES} needed)"
    return None


def retire(db):
    """A rule stops (status 'stale') as soon as an approved order disagrees with it: a rule with exceptions is not a rule."""
    n = 0
    for rule in db.all("SELECT * FROM learned_rules WHERE status='active'"):
        rows = db.all("SELECT * FROM hand_values WHERE field=? AND brand=?", (rule["field"], rule["brand"]))
        if _contradicted(rule, rows):
            db.update("learned_rules", rule["id"], status="stale")
            db.kv_set(f"learn_seen:{rule['field']}:{rule['brand']}", None)          # ask again at the next approval
            db.event("warn", f"rule #{rule['id']} ({describe(rule)}) was stopped: an approved order disagrees with it")
            n += 1
    return n


SYSTEM = ("You find rules in how people fill in purchase-order entry forms. Reply with ONE JSON object that matches the supplied schema "
          "and nothing else. Never invent values. Prefer no rule over an uncertain rule.")
SCHEMA = {"type": "object", "properties": {"rules": {"type": "array", "items": {"type": "object", "properties": {
    "kind": {"type": "string", "enum": ["constant", "contains", "template"]},
    "trigger": {"type": "string"}, "value": {"type": "string"}}, "required": ["kind", "trigger", "value"]}}}, "required": ["rules"]}


def build_prompt(field, rows, failed):
    ex = "\n".join(f"{i + 1}. typed: {r['value'] or '(left empty)'}\n   item text: {mask.hide_digits(mask.mask_text(r['evidence']))[:700]}"
                   for i, r in enumerate(rows[-MAX_EXAMPLES:]))
    why = lambda r: mask.hide_digits(mask.mask_text(json.loads(r['examples_json'] or '[{}]')[0].get('reason', '')))     # reasons quote item text
    bad = "".join(f"- {r['kind']} / trigger \"{r['trigger']}\" / value \"{r['value']}\": REJECTED because {why(r)}\n"
                  for r in failed[-6:])
    return (f"A person typed the form field \"{FIELDS[field]}\" by hand for these purchase orders of ONE brand. For each, you see the value "
            f"they typed and the item text of the PDF (lower case, punctuation removed, every digit shown as 9: use a template with \\d+ for a number, never a phrase with 9).\n\n{ex}\n\n"
            "Find rules that predict the typed value from the item text. Kinds:\n"
            "- constant: the same value for every order (trigger empty).\n"
            "- contains: the value is used exactly when the item text contains a phrase (1 to 5 words, lower case, no punctuation).\n"
            "- template: the value contains a number that is written in the item text; trigger is a regex with ONE capture group for that "
            "number, value uses {n} for it (for example trigger \"(\\d+) pack\", value \"{n} Pack\").\n"
            "A rule is checked by a program against every example: it must never give a different value from the one typed, and must "
            "fit at least 3 of them. Give only rules you are sure of, none if the examples do not show a pattern. Do not use words that "
            "appear on orders with a different typed value. Use values exactly as typed.\n"
            + (f"\nEarlier proposals that failed:\n{bad}" if bad else ""))


def mine(db, ask=None):
    """Ask Claude for rules where enough new approvals have come in; keep only the rules the PC proves right. -> rules newly kept."""
    retire(db)
    ask = ask or (lambda prompt: claude_cli.ask_json(db, SYSTEM, prompt, SCHEMA)["rules"])
    kept = 0
    for g in db.all("SELECT field, brand, COUNT(*) n, SUM(value<>'') filled FROM hand_values GROUP BY field, brand HAVING n>=?", (MIN_EXAMPLES,)):
        field, brand = g["field"], g["brand"]
        key = f"learn_seen:{field}:{brand}"
        seen = db.kv_get(key)
        if not g["filled"] or (seen is not None and g["n"] < seen + ASK_EVERY):
            continue
        rows = db.all("SELECT * FROM hand_values WHERE field=? AND brand=? ORDER BY ts", (field, brand))
        known = db.all("SELECT * FROM learned_rules WHERE field=? AND brand=?", (field, brand))
        failed = [r for r in known if r["status"] == "rejected"]
        proposals = ask(build_prompt(field, rows, failed))
        db.kv_set(key, g["n"])
        for p in proposals[:5]:
            rule = {"field": field, "brand": brand, "kind": str(p.get("kind")), "trigger": str(p.get("trigger") or ""), "value": str(p.get("value") or "").strip()}
            reason = check(rule, rows)
            if any((r["kind"], r["trigger"], r["value"]) == (rule["kind"], rule["trigger"], rule["value"]) and r["status"] in ("active", "stale") for r in known):
                continue
            if reason:
                db.insert("learned_rules", **rule, support=0, against=0, examples_json=json.dumps([{"reason": reason}]), status="rejected", created=time.time())
                continue
            n = sum(1 for r in rows if _fire(rule, r["evidence"]) == r["value"])
            ex = [{"file_id": r["file_id"], "value": r["value"], "text": r["evidence"][:240]} for r in rows if _fire(rule, r["evidence"]) == r["value"]][:4]
            db.insert("learned_rules", **rule, support=n, against=0, examples_json=json.dumps(ex), status="active", created=time.time())
            kept += 1
    return kept


def _fire(rule, ev):
    if rule["kind"] == "constant":
        return rule["value"]
    if rule["kind"] == "contains":
        return rule["value"] if _has(ev, rule["trigger"]) else None
    m = re.search(rule["trigger"], ev)
    return rule["value"].replace("{n}", m.group(1)) if m else None


def apply_rules(db, ex):
    """Fill empty learnable header fields from the rules that passed the check. -> [(field, value, rule_id)]."""
    h = ex.setdefault("header", {})
    ev = norm((ex.get("evidence") or {}).get("text"))
    if not ev:
        return []
    brand, done = brand_key(h), []
    for f in FIELDS:
        if str(h.get(f) or "").strip():
            continue
        hits = {}
        for r in db.all("SELECT * FROM learned_rules WHERE status='active' AND field=? AND brand=?", (f, brand)):
            v = _fire(r, ev)
            if v:
                hits[r["id"]] = v
        if len(set(hits.values())) == 1:
            rid = next(iter(hits))
            h[f] = hits[rid]
            ex.setdefault("evidence", {}).setdefault("rules", {})[f] = rid
            done.append((f, hits[rid], rid))
        elif hits:
            ex.setdefault("warnings", []).append(f"{FIELDS[f]}: learned rules disagree ({sorted(set(hits.values()))}): choose it yourself")
    return done


def describe(r):
    what = FIELDS.get(r["field"], r["field"])
    val = r["value"]
    if r["kind"] == "constant":
        return f"{what} is always \"{val}\" for this brand"
    if r["kind"] == "contains":
        return f"when the item text contains \"{r['trigger']}\": {what} = \"{val}\""
    return f"when the item text has a number before or after a word (like \"2 pack\"): {what} = \"{val}\" with that number"
