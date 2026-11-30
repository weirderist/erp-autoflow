"""Claude calls. Formats, doubtful values and learned rules get MASKED text; the first-order check (firstcheck.py) and the stuck handler
(stuck.py, with a screenshot) see real data. Claude only ever answers JSON: it never acts.

Asked with `claude -p` on this PC's Claude login (Pro/Max subscription, no API key, no per-token bill).

Every call is:  one prompt in, one JSON reply out. Tools off, no MCP servers, no slash commands, no session saved,
custom short system prompt, run from an empty folder, memory / CLAUDE.md / git context switched off, JSON checked against the
recipe schema. A reply that is not valid JSON in that shape is rejected, so prose can never enter the pipeline.
ANTHROPIC_API_KEY is removed from the child's environment: in -p mode a present key ALWAYS wins over the subscription login.
Calls are counted per hour (max_calls_per_hour) and every call's token usage is logged.
"""
import base64
import json
import os
import re
import shutil
import subprocess
import time

from pydantic import ValidationError

from . import mask, paths, settings
from .recipe import RecipeDraft, draft_schema

SYSTEM = ("You write layout recipes for purchase-order PDFs. Reply with ONE JSON object that matches the supplied schema "
          "and nothing else: no prose, no explanation, no markdown, no code fences. Never invent values or positions.")

EXAMPLE = """{"buyer":"Example Trading Co","labels":[{"t":"EXAMPLE TRADING CO","x":0.06,"y":0.05,"page":"first","identity":true},
{"t":"Order No","x":0.06,"y":0.12,"page":"first"},{"t":"Style","x":0.06,"y":0.30,"page":"first"},{"t":"Qty","x":0.70,"y":0.30,"page":"first"}],
"fields":{"po_number":{"label":"Order No","where":"right","pattern":"([A-Z]{2}\\\\d+)","type":"text"},
"po_date":{"label":"Date","where":"right","type":"date","date_formats":["%d/%m/%Y"]}},
"table":{"header_anchor":["Style","Qty"],"columns":{"style":[0.05,0.15],"description":[0.15,0.45],"colour":[0.45,0.55],"qty":[0.80,0.88],"unit_price":[0.88,0.94],"line_total":[0.94,1.0]},
"size_range":[0.55,0.80],"key_column":"style","row_start_pattern":"^[A-Z]{2}-\\\\d+$","stop_labels":["Total"]},
"totals":{"total_qty":{"label":"Total","where":"right","page":"last","pattern":"^\\\\s*(\\\\d[\\\\d,]*)","type":"number"}}}"""


class ClaudeError(Exception):
    pass


class ClaudeUnavailable(ClaudeError):
    """CLI missing or not logged in."""


class ClaudeCapped(ClaudeError):
    """Hourly cap or usage limit reached: wait, then retry automatically."""

    def __init__(self, msg, retry_after):
        super().__init__(msg)
        self.retry_after = retry_after


class BadReply(ClaudeError):
    pass


# ------------------------------------------------------------------ the request text
def build_request(kind, doc, existing=None, problems=None, answer=None):
    """-> (system_prompt, user_prompt). kind: new | variant | repair | study (answer = what a person typed for this very document)."""
    cfg = settings.load()
    fields = settings.erp_fields()
    head = ", ".join(fields.get("header", {})) or "po_number, po_date, ship_date, terms, ship_to"
    cols = ", ".join(fields.get("line", {})) or "style, description, colour, qty, unit_price, line_total"
    text = mask.render_doc(doc, cfg["claude"]["max_pages_in_prompt"])
    p = [
        "Write a layout recipe (JSON) for ONE buyer's purchase-order template, from the masked page text below.",
        "",
        "HOW TO READ THE TEXT",
        "- Every digit is replaced by 9 and some names by [X]. Each line is: y<fraction from page top> | x:text x:text ...",
        "- x and y are fractions of page width and height (0,0 = top-left). Keep all positions as such fractions.",
        "- Size names that are numbers appear as 99; give only the size_range for the size columns, the program reads the real names.",
        "- Day/month order of dates is hidden; list the most likely strptime format first (a person confirms it).",
        "",
        "WHAT TO RETURN",
        "- labels: 8-16 FIXED words or phrases printed on every order of this template (field names, column headings, the buyer's own "
        "name or logo text). Give the x,y of the first word as seen. Set identity=true on 2-4 that only this template prints. "
        "Never use order-specific values as labels.",
        f"- fields: header values keyed by name. Use these names when the field exists: {head}. 'label' is the printed label text; "
        "where='right' if the value follows on the same line, 'below' if it sits under the label (use lines=N for multi-line values). "
        "'pattern' is a regex with ONE capture group that matches only the value's shape (digits appear as 9 here, write \\d).",
        f"- table.columns: x-ranges [from,to] covering each column's VALUES, non-overlapping, using these names when present: {cols}. "
        "table.header_anchor: 2-3 header words that identify the header row. table.size_range: x-range holding the size columns "
        "(omit if sizes are not columns). table.key_column: the column that is filled on every real line-item row (usually style). "
        "table.row_start_pattern: regex that column's text must match. table.stop_labels: the first words of the totals row. "
        "SPECIAL CASE: if the table has ONE ROW PER SIZE (columns like size, price, quantity) and the style/colour are printed above it, "
        "set table.mode='size_rows', table.size_column (the column holding the size), columns for size/qty/unit_price, and "
        "table.from_header = {line field: header field name} (e.g. {\"style\": \"style_code\", \"colour\": \"colour\"}); "
        "define those header fields in 'fields' too. Leave mode at 'items' otherwise.",
        "- totals: e.g. total_qty from the totals row (label, where, page='last', pattern, type='number').",
        "- Do not add keys that are not in the schema.",
        "",
        "EXAMPLE OF THE SHAPE (a different, invented template):",
        EXAMPLE,
    ]
    if kind in ("variant", "repair") and existing is not None:
        p += ["", "AN EXISTING RECIPE FOR A SIMILAR TEMPLATE (adjust it to the page below; keep what still fits):",
              mask.mask_text(json.dumps({**existing.model_dump(include=set(RecipeDraft.model_fields)), "buyer": "[X]"}, separators=(",", ":")),
                             extra=(existing.buyer,))]       # the saved recipe holds the real buyer name and heading words: hide them like the page text
    if kind == "study" and answer:
        typed = mask.mask_text(re.sub(r"\d", "9", json.dumps(answer, ensure_ascii=False, separators=(",", ":"))))
        p += ["", "A PERSON TYPED THE CORRECT VALUES FOR THIS VERY DOCUMENT BY HAND (digits are shown as 9 and names hidden, like the page text). "
              "An earlier recipe for this layout was wrong. Write a recipe that makes the program read exactly these values (same number of "
              "lines, same sizes per line) from the page below:", typed]
    if kind == "repair" and problems:
        p += ["", "THE EXISTING RECIPE FAILED ON THIS DOCUMENT WITH:"] + [f"- {mask.hide_digits(mask.mask_text(x))}" for x in problems[:8]]
    hints = settings.resolve("config/claude_hints.md")
    if hints.exists() and hints.read_text(encoding="utf-8").strip():     # this company's own notes about its buyers' sheets (site/, never committed)
        p += ["", "NOTES FROM THE PERSON WHO KNOWS THESE ORDERS (they win over your own guess):",
              re.sub(r"(?<!\\)\d", "9", mask.mask_text(hints.read_text(encoding="utf-8").strip()[:3000]))]
    p += ["", "MASKED PAGE TEXT", text]
    return SYSTEM, "\n".join(p)


# ------------------------------------------------------------------ reply handling
def parse_reply(text):
    """Text (the CLI 'result' field) -> RecipeDraft. Raises BadReply."""
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t, flags=re.S)
    a, b = t.find("{"), t.rfind("}")
    if a < 0 or b <= a:
        raise BadReply("the reply contains no JSON object")
    try:
        data = json.loads(t[a:b + 1])
    except json.JSONDecodeError as e:
        raise BadReply(f"the reply is not valid JSON ({e})") from e
    return draft_from_obj(data)


def draft_from_obj(data):
    try:
        return RecipeDraft.model_validate(data)
    except ValidationError as e:
        first = "; ".join(f"{'.'.join(str(x) for x in err['loc'])}: {err['msg']}" for err in e.errors()[:4])
        raise BadReply(f"the recipe does not fit the schema: {first}") from e


# ------------------------------------------------------------------ the automatic call
def find_binary():
    """Path of the claude executable. On Windows prefer the native claude.exe: an npm claude.cmd shim re-parses the
    command line with cmd.exe, which mangles the JSON arguments."""
    name = settings.load()["claude"]["binary"]
    if os.path.isabs(name):                          # an exact path is used as given, never searched for
        return name if os.path.exists(name) else None
    if os.name == "nt" and not name.lower().endswith((".exe", ".cmd", ".bat")):
        found = shutil.which(name + ".exe")
        if found:
            return found
    return shutil.which(name)


def calls_last_hour(db):
    r = db.one("SELECT COUNT(*) n FROM claude_calls WHERE ts > ?", (time.time() - 3600,))
    return r["n"]


def usage_summary(db):
    cfg = settings.load()["claude"]
    day = time.time() - 86400
    r = db.one("SELECT COUNT(*) n, COALESCE(SUM(input_tokens+cache_read+cache_write),0) i, COALESCE(SUM(output_tokens),0) o "
               "FROM claude_calls WHERE ts > ?", (day,))
    return {"calls_hour": calls_last_hour(db), "cap_hour": cfg["max_calls_per_hour"],
            "calls_24h": r["n"], "input_tokens_24h": r["i"], "output_tokens_24h": r["o"],
            "blocked_until": db.kv_get("claude_blocked_until"), "installed": bool(find_binary())}


def _child_env():
    env = dict(os.environ)
    for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        env.pop(k, None)                                   # -p would use the key instead of the subscription login
    env.update({"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1", "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1",
                "CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS": "1", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"})
    return env


def command(cfg, schema=None, system=SYSTEM, model=None, effort=None):
    schema = json.dumps(schema or draft_schema(), separators=(",", ":"))
    paths.CLAUDE_CWD.mkdir(parents=True, exist_ok=True)
    empty_mcp = paths.CLAUDE_CWD / "no_mcp.json"
    empty_mcp.write_text('{"mcpServers":{}}', encoding="utf-8")
    return [find_binary(), "-p", "--model", model or cfg["model"], "--effort", effort or cfg["effort"],
            "--output-format", "json", "--json-schema", schema, "--system-prompt", system,
            "--tools", "", "--strict-mcp-config", "--mcp-config", str(empty_mcp),
            "--disable-slash-commands", "--no-session-persistence"]


def run_claude(db, system, prompt, kind="new", proposal_id=None):
    """One `claude -p` call -> RecipeDraft. Logs usage. Raises ClaudeUnavailable / ClaudeCapped / BadReply."""
    return _call(db, system, prompt, kind, proposal_id, lambda obj: draft_from_obj(obj["structured_output"]) if obj.get("structured_output")
                 else parse_reply(str(obj.get("result") or "")))


def ask_json(db, system, prompt, schema, kind="learn", fast=False, images=()):
    """One `claude -p` call that must answer with a JSON object of `schema` -> dict. Same limits, logging and safety flags as above;
    uses the stronger model / effort of the settings (claude.learn_model, claude.learn_effort). images = [(media type, bytes)]."""
    cfg = settings.load()["claude"]

    def parse(obj):
        so = obj.get("structured_output")
        if isinstance(so, dict):
            return so
        t = re.sub(r"^```(?:json)?\s*|\s*```$", "", str(obj.get("result") or "").strip(), flags=re.S)
        try:
            data = json.loads(t[t.index("{"):t.rindex("}") + 1])
        except ValueError:
            raise BadReply("the reply was not a JSON object")
        return data
    model, effort = (cfg["model"], cfg["effort"]) if fast else (cfg.get("learn_model"), cfg.get("learn_effort"))      # fast = the everyday Sonnet of the formats
    return _call(db, system, prompt, kind, None, parse, schema=schema, model=model, effort=effort, images=images)


def edit_command(cfg, empty_mcp):
    """The ONE call with tools: file tools only, confined to the working folder; no commands, no web, no settings, nobody to widen it."""
    return [find_binary(), "-p", "--model", cfg.get("learn_model") or cfg["model"], "--effort", cfg.get("learn_effort") or cfg["effort"],
            "--output-format", "json", "--restricted", "--tools", "Read,Grep,Glob,Edit", "--permission-mode", "acceptEdits",
            "--permission-prompts", "none", "--strict-mcp-config", "--mcp-config", str(empty_mcp),
            "--disable-slash-commands", "--no-session-persistence"]


def edit_code(db, folder, prompt):
    """Self-repair (selffix.py): Claude edits files in `folder`, a throw-away copy of the program. Its words are not used."""
    return _call(db, None, prompt, "selffix", None, lambda obj: None, folder=folder)


def _with_images(cmd, prompt, images):
    """Pictures go in as one stream-json user message on stdin (tools stay off, nothing is written to disk)."""
    cmd[cmd.index("--output-format") + 1] = "stream-json"
    cmd += ["--input-format", "stream-json", "--verbose"]
    content = [{"type": "text", "text": prompt}]
    content += [{"type": "image", "source": {"type": "base64", "media_type": kind, "data": base64.b64encode(data).decode()}}
                for kind, data in images]
    return cmd, json.dumps({"type": "user", "message": {"role": "user", "content": content}}) + "\n"


def _result_line(out):
    """The "result" message of a stream-json reply (one JSON object per line)."""
    for line in reversed(out.splitlines()):
        try:
            o = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(o, dict) and o.get("type") == "result":
            return o
    return None


def _call(db, system, prompt, kind, proposal_id, parse, schema=None, model=None, effort=None, images=(), folder=None):
    cfg = settings.load()["claude"]
    if not find_binary():
        raise ClaudeUnavailable("Claude Code is not installed on this PC (command 'claude' not found)")
    now = time.time()
    blocked = db.kv_get("claude_blocked_until")
    if blocked and blocked > now:
        raise ClaudeCapped("Claude usage limit was reached earlier", blocked)
    if calls_last_hour(db) >= cfg["max_calls_per_hour"]:
        oldest = db.one("SELECT MIN(ts) t FROM claude_calls WHERE ts > ?", (now - 3600,))["t"] or now
        raise ClaudeCapped(f"hourly cap of {cfg['max_calls_per_hour']} Claude calls reached", oldest + 3600)

    paths.CLAUDE_CWD.mkdir(parents=True, exist_ok=True)
    cmd = command(cfg, schema, system, model, effort)
    timeout, cwd = cfg["timeout_s"], str(paths.CLAUDE_CWD)
    if folder:
        cmd = edit_command(cfg, paths.CLAUDE_CWD / "no_mcp.json")
        timeout, cwd = 1800, str(folder)
    if images:
        cmd, prompt = _with_images(cmd, prompt, images)
    t0 = time.time()
    rec = dict(ts=t0, proposal_id=proposal_id, kind=kind, ok=0, input_tokens=0, output_tokens=0, cache_read=0,
               cache_write=0, cost_usd=0.0, seconds=0.0, error=None)
    try:
        cp = subprocess.run(cmd, input=prompt, capture_output=True, text=True, encoding="utf-8", errors="replace",
                            timeout=timeout, cwd=cwd, env=_child_env())
    except subprocess.TimeoutExpired:
        rec.update(seconds=time.time() - t0, error="timeout")
        db.insert("claude_calls", **rec)
        raise ClaudeError(f"claude did not answer within {timeout} s")
    rec["seconds"] = time.time() - t0
    out, err = (cp.stdout or "").strip(), (cp.stderr or "").strip()
    try:
        obj = _result_line(out) if images else json.loads(out) if out else None
    except json.JSONDecodeError:
        obj = None
    if isinstance(obj, list):                      # some versions emit the whole message list
        obj = next((m for m in reversed(obj) if isinstance(m, dict) and m.get("type") == "result"), None)
    if isinstance(obj, dict):
        u = obj.get("usage") or {}
        rec.update(input_tokens=u.get("input_tokens", 0), output_tokens=u.get("output_tokens", 0),
                   cache_read=u.get("cache_read_input_tokens", 0), cache_write=u.get("cache_creation_input_tokens", 0),
                   cost_usd=obj.get("total_cost_usd") or 0.0)
    failed = cp.returncode != 0 or obj is None or obj.get("is_error")
    if failed:
        msg = " ".join(filter(None, [str((obj or {}).get("result") or ""), err, out if obj is None else ""]))[:500]
        rec.update(error=msg or f"exit code {cp.returncode}")
        db.insert("claude_calls", **rec)
        low = msg.lower()
        if re.search(r"not logged in|please run /login|authenticat|invalid api key|401|unauthor", low):
            raise ClaudeUnavailable("Claude Code is not logged in on this PC: " + msg[:200])
        if re.search(r"limit|rate.?limit|usage|overloaded|429|quota|credit", low):
            until = now + 1800
            db.kv_set("claude_blocked_until", until)
            raise ClaudeCapped("Claude usage limit reached: " + msg[:200], until)
        raise ClaudeError("claude failed: " + msg[:300])
    try:
        draft = parse(obj)
    except BadReply as e:
        rec.update(error=str(e))
        db.insert("claude_calls", **rec)
        raise
    rec["ok"] = 1
    db.insert("claude_calls", **rec)
    return draft


def selftest(db):
    """One tiny call: proves login + flags work and MEASURES the fixed token overhead of a call. Costs 1 call of allowance."""
    cfg = settings.load()["claude"]
    if not find_binary():
        raise ClaudeUnavailable("Claude Code is not installed on this PC (command 'claude' not found)")
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}
    t0 = time.time()
    cp = subprocess.run(command(cfg, schema), input='Return {"ok": true}', capture_output=True, text=True, encoding="utf-8",
                        errors="replace", timeout=cfg["timeout_s"], cwd=str(paths.CLAUDE_CWD), env=_child_env())
    try:
        obj = json.loads(cp.stdout)
    except json.JSONDecodeError:
        obj = None
    if isinstance(obj, list):
        obj = next((m for m in reversed(obj) if isinstance(m, dict) and m.get("type") == "result"), None)
    u = (obj or {}).get("usage") or {}
    ok = cp.returncode == 0 and obj is not None and not obj.get("is_error")
    rec = dict(ts=t0, proposal_id=None, kind="selftest", ok=int(ok), input_tokens=u.get("input_tokens", 0),
               output_tokens=u.get("output_tokens", 0), cache_read=u.get("cache_read_input_tokens", 0),
               cache_write=u.get("cache_creation_input_tokens", 0), cost_usd=(obj or {}).get("total_cost_usd") or 0.0,
               seconds=time.time() - t0, error=None if ok else (cp.stderr or cp.stdout)[:300])
    db.insert("claude_calls", **rec)
    return {"ok": ok, "seconds": round(rec["seconds"], 1), "usage": u, "structured_output": (obj or {}).get("structured_output"),
            "error": rec["error"]}
