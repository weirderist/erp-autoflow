"""Adapter contract and the read-back comparison.

The comparison is the last line of defence: after Save the record is read back from the ERP and compared with what was typed.
Any difference means a wrong record may exist in the ERP, so the run stops and a person looks.
"""
import datetime as dt
import re
from decimal import Decimal, InvalidOperation
from dataclasses import dataclass, field


class ERPError(Exception):
    pass


class StructuralError(ERPError):
    """The ERP page is not what the config expects (selector missing, login failed, layout changed): stop, do not guess."""


class OrderNotFound(ERPError):
    """This ONE file cannot be entered (e.g. the ERP has no such order): the file goes to a person, the batch carries on."""
    file_only = True


class ClaudeWait(StructuralError):
    """The order stopped and Claude (who looks first) is at its usage limit: the file waits until `until` and is tried again by itself."""
    until = 0


class MissingValue(OrderNotFound):
    """A value the ERP form needs is empty: found BEFORE anything is typed. `fields` = the template names that are empty."""
    fields = ()


# The steps of a staged order, as a person reads them.
STAGE_NAMES = {"post": "Order", "style": "Style", "shipment": "Shipment", "rate": "Rate"}
STAGE_DONE = {"post": "Order created", "style": "Style added", "shipment": "Shipment added", "rate": "Rates added"}


class Stopped(ERPError):
    """Emergency stop pressed AFTER some lines of the order were already saved in the ERP: the order is only partly entered."""
    committed = True


class BrowserClosed(ERPError):
    """The ERP browser window was closed (by a person) while an order was being typed."""


class CheckStop(StructuralError):
    """Claude's check of the first order of a format said: do not press Save (report = its answer, None = it could not be asked)."""
    report = None


class Aborted(ERPError):
    """Emergency stop pressed before Save: nothing was saved."""


@dataclass
class EntryResult:
    ok: bool
    rehearsal: bool
    committed: bool                 # True once the Save click happened
    erp_ref: str | None = None
    readback: dict = field(default_factory=dict)
    mismatches: list = field(default_factory=list)
    screenshot: str | None = None
    message: str = ""
    check: str = ""                 # entered, but a person should glance at this (the rates could not be set)


class Adapter:
    name = "base"

    def start(self):
        pass

    def enter(self, values, rehearsal, abort, tag, skip_lines=(), hook=None, skip_stages=(), known=None):
        """hook(state, line_no, stage=None, info=None) is called with "intent" just BEFORE each Save click and "saved" once that line
        (or, for a stage, that stage) is finished, and with "ref" when the ERP's own order number is read;
        skip_lines = line numbers (1-based) that are already saved and must not be typed again;
        skip_stages = {(line_no, stage)} already saved, for ERPs that save an order in several steps (line_no 0 = the order itself);
        known = facts about an order that already exists in the ERP, e.g. {"order_ref": "ASH-0042"}."""
        raise NotImplementedError

    def peek(self, values, known=None):
        """The lines the ERP already holds for this order (same shape as the read-back), or None when that cannot be read."""
        return None

    def find_order(self, values):
        """Is this purchase order already in the ERP? {"found": bool, "order_ref": str|None}, or None when that cannot be asked."""
        return None

    def reachable(self):
        """False when the ERP cannot be reached on the network (checked before every order)."""
        return True

    def alive(self):
        """False when the ERP window was closed."""
        return True

    def show(self):
        """Bring the ERP window to the front (open it first if needed)."""

    def close(self):
        pass


# ------------------------------------------------------------------ comparison
_DATE_FORMATS = ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%m/%d/%Y", "%d-%b-%Y", "%d %b %Y", "%d.%m.%Y", "%Y/%m/%d")


def _num(s):
    """Exact decimal for text such as '1,234.50' or '12.5', or None when it is not a plain number (codes with a leading zero stay text)."""
    t = s.replace(" ", "")
    if not re.fullmatch(r"[+-]?[\d,]*\.?\d+", t) or not any(c.isdigit() for c in t):
        return None
    t = t.replace(",", "")
    if re.fullmatch(r"[+-]?0\d+", t):            # 007 is a code, not the number 7
        return None
    try:
        return Decimal(t)
    except InvalidOperation:
        return None


def _dec(d):
    d = d.normalize()
    return format(d if d != d.to_integral() else d.quantize(Decimal(1)), "f") if d else "0"


def _canon(v):
    """Canonical form for comparing a typed value with a read-back string. Numbers are compared EXACTLY (125431.50 is not 125431.80)."""
    if v is None:
        return ""
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, (int, float)):
        return _dec(Decimal(str(v)))
    s = re.sub(r"\s+", " ", str(v)).strip()
    n = _num(s)
    if n is not None:
        return _dec(n)
    for f in _DATE_FORMATS:
        try:
            return dt.datetime.strptime(s, f).date().isoformat()
        except ValueError:
            continue
    return s.casefold()


def compare_values(values, readback):
    """values: {"header": {...}, "lines": [...]}; readback: same shape of strings. -> list of mismatch messages."""
    bad = []
    for k, v in values["header"].items():
        if k in readback.get("header", {}) and _canon(v) != _canon(readback["header"][k]):
            bad.append(f"header.{k}: typed {v!r}, ERP shows {readback['header'][k]!r}")
    rl = readback.get("lines")
    if rl is not None:
        if len(rl) != len(values["lines"]):
            bad.append(f"line count: typed {len(values['lines'])}, ERP shows {len(rl)}")
        for i, (a, b) in enumerate(zip(values["lines"], rl)):
            for k, v in a.items():
                if k.startswith("_") or k == "sizes" or k not in b:
                    continue
                if _canon(v) != _canon(b[k]):
                    bad.append(f"lines[{i}].{k}: typed {v!r}, ERP shows {b[k]!r}")
            if "sizes" in b:
                ta = {str(k): _canon(v) for k, v in (a.get("sizes") or {}).items()}
                tb = {str(k): _canon(v) for k, v in b["sizes"].items() if _canon(v) not in ("", "0")}
                if ta != tb:
                    bad.append(f"lines[{i}].sizes: typed {a.get('sizes')}, ERP shows {b['sizes']}")
    return bad
