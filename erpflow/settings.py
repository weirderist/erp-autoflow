"""Settings: defaults here, overridden by config/settings.json (committed) and nothing else.

Values that the GUI changes at run time (run state, rehearsal switch) are stored in the database, not here,
so that clicking buttons never dirties the git repository.
"""
import copy
import json
from pathlib import Path

from . import atomic, paths

DEFAULTS = {
    "port": 8765,
    "inbox_dir": "",           # "" = the inbox folder inside the project; or a full path such as C:\\Users\\Name\\Desktop\\ERP Inbox
    "local_draft": True,       # draft the recipe of a plainly laid out text PDF without Claude (proved on the sample, still approved by a person)
    "learn_rules": True,       # remember the shape of code-like values (PO number ...) per format
    "learn_values": True,      # Claude works out Order Unit / Description / Certification rules from what people typed (checked by the PC)
    "rule_min_files": 5,       # a shape becomes a rule after this many files, all with the same single shape
    "batch_gap_seconds": 60,   # PDFs arriving within this many seconds of the previous one join the same waiting batch
    # format matching (fraction of the format's fixed labels found in the PDF)
    "match_auto": 0.98,        # at or above: read locally with the saved format, no Claude call
    "match_one_agent": 0.90,   # below match_auto but at or above this: 1 agent; below: 2 agents
    "cluster_jaccard": 0.55,   # how alike two unknown PDFs must be to count as one new format
    "first_entry_check": True,    # Claude checks the first real order of every format before each Save
    "claude_stuck_help": True,    # when live entry stops, Claude looks at the ERP page (not masked) before a person is asked
    "self_fix": True,             # an order that stops for good on the ERP page: Claude Code repairs the program (selffix.py), no one asked
    "auto_approve_formats": True,  # a new format that reads its sample with no problem at all is used without asking a person
    "autofix": True,          # Claude reads doubtful or incomplete values from the PDF text before a person is asked
    "review_first_n": 0,       # after a format is approved, this many further files are reviewed by a person (0: only new formats and difficult orders reach a person)
    "ocr": {"dpi": 300, "conf_min": 80, "psm": 6, "lang": "eng", "tesseract_cmd": ""},
    "claude": {
        "binary": "claude",
        "model": "sonnet",
        "effort": "medium",
        "learn_model": "opus",         # the model that works out rules from what people typed (rare, small request)
        "learn_effort": "high",
        "max_calls_per_hour": 40,
        "timeout_s": 300,
        "max_pages_in_prompt": 3,
    },
    "mask": {"digits": True, "terms_file": "config/mask_terms.txt"},
    "entry": {
        "adapter": "mock",             # mock (nothing touches an ERP) | playwright (real browser)
        "rehearsal": False,            # True = practice: fill the form but do not press Save
        "delay_s": 1.0,                # pause between records
        "browser_channel": "chrome",   # chrome | msedge | "" (bundled chromium)
        "headless": False,
        "step_timeout_ms": 15000,
        "pause_after_first_live": True,   # the first real order after the adapter changed is entered ALONE, then the batch pauses so a person can check it in the ERP
        "pause_on_failure": False,        # False: one stuck order never stops the others, and what can safely wait is retried by itself;
                                           # the batch pauses only for two stuck orders in a row, the same step twice, sign-in or a mismatch
        "adapter_config": "config/erp_adapter.json",
    },
    "harmless_popups": [],     # phrases of ERP messages that are closed with OK even with a danger word (Settings page)
    "stop_popups": [],         # extra words that make an ERP message stop the order (besides dsl.DANGER_WORDS): one per line (Settings page)
    # a purchase order counts as entered when these header fields match an earlier entry
    "duplicate_key": ["buyer", "po_number"],
}

_cache = {"mtime": None, "value": None, "root": None}


def _merge(base, over):
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _merge(base[k], v)
        else:
            base[k] = v
    return base


def local_file():
    """Settings changed on this PC through the Settings page. In data/, so git never sees them."""
    return paths.DATA / "local_settings.json"


def layers():
    """Settings files, lowest priority first: the generic defaults shipped in git, this company's site/settings.json, then what the Settings page saved."""
    return (paths.CONFIG / "settings.json", paths.SITE / "settings.json", local_file())


def resolve(rel):
    """A shipped config file such as config/erp_adapter.json, or this company's own version of it in site/ (which wins)."""
    own = paths.SITE / Path(rel).name
    return own if own.exists() else paths.ROOT / rel


def _stamp():
    out = []
    for f in layers():
        out.append(f.stat().st_mtime_ns if f.exists() else None)
    return tuple(out)


def load():
    mtime = _stamp()
    if _cache["value"] is not None and _cache["mtime"] == mtime and _cache["root"] == paths.ROOT:
        paths.set_inbox(_cache["value"].get("inbox_dir", ""))
        return _cache["value"]
    cfg = copy.deepcopy(DEFAULTS)
    for f in layers():
        if f.exists():
            _merge(cfg, json.loads(f.read_text(encoding="utf-8")))
    _cache.update(mtime=mtime, value=cfg, root=paths.ROOT)
    paths.set_inbox(cfg.get("inbox_dir", ""))
    return cfg


def save_local(changes):
    """Merge `changes` (nested dict) into data/local_settings.json."""
    f = local_file()
    cur = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    _merge(cur, changes)
    f.parent.mkdir(parents=True, exist_ok=True)
    atomic.write_text(f, json.dumps(cur, indent=2))
    _cache.update(mtime=None, value=None, root=None)


def load_json(rel, default=None):
    """Read a JSON file given relative to the project root (erp_fields.json etc.)."""
    f = resolve(rel)
    if not f.exists():
        return default
    return json.loads(f.read_text(encoding="utf-8"))


def erp_fields():
    return load_json("config/erp_fields.json", {})
