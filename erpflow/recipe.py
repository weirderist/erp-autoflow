"""Recipes: the declarative description of one buyer template.

A recipe is DATA, never code. Nothing in it is executed; the extraction engine only reads it.
Claude writes a RecipeDraft (labels, field rules, table rule). The program adds the id, source type and approval stamp.
Regular expressions are length-limited and always run with a timeout (see extract.py), because they come from a model.
"""
import datetime as dt
import json
import re
from typing import Literal

import regex
from pydantic import BaseModel, Field, field_validator, model_validator

from . import paths

Page = Literal["first", "last", "any"]


class Label(BaseModel):
    t: str                                   # printed text, e.g. "PO No"
    x: float = Field(ge=0, le=1)             # position of its first word, fraction of page width
    y: float = Field(ge=0, le=1)             # ... and of page height (0 = top)
    page: Page = "first"
    identity: bool = False                   # true = only this buyer's template prints it (company name, special heading)


class FieldRule(BaseModel):
    label: str
    where: Literal["right", "below"] = "right"
    pattern: str | None = None               # regex; ONE capture group around the value
    page: Page = "first"
    type: Literal["text", "date", "number"] = "text"
    date_formats: list[str] = []             # strptime formats, most likely first
    lines: int = Field(default=1, ge=1, le=6)   # how many lines below the label belong to the value (where=below)

    @field_validator("pattern")
    @classmethod
    def _pattern_ok(cls, v):
        if v is None:
            return v
        if len(v) > 200:
            raise ValueError("pattern longer than 200 characters")
        regex.compile(v)
        return v

    @field_validator("date_formats")
    @classmethod
    def _fmt_ok(cls, v):
        for f in v:
            if not re.fullmatch(r"(%[dmyYbBHMSj]|[\s./\-,:])+", f):
                raise ValueError(f"unsupported date format {f!r}")
        return v


class TableRule(BaseModel):
    header_anchor: list[str]                 # words that identify the header row, e.g. ["Style", "Colour"]
    columns: dict[str, list[float]]          # field name -> [x_from, x_to] covering that column's values
    size_range: list[float] | None = None    # x-range that holds the size columns; size names are read from the real header row
    key_column: str = "style"                # a row without a value here is a continuation line or noise
    row_start_pattern: str | None = None     # regex the key column must match to be a real line item
    stop_labels: list[str] = []              # words that start the totals / footer (table ends there)
    number_columns: list[str] = ["qty", "unit_price", "line_total"]
    # mode "size_rows": the table has ONE ROW PER SIZE (size, price, quantity) and the whole table is ONE line item. Its style, colour
    # etc. are not in the table: from_header maps line field -> header field name, e.g. {"style": "style_code", "colour": "colour"}.
    mode: Literal["items", "size_rows"] = "items"
    size_column: str = "size"                # size_rows: the column (in `columns`) holding the size name
    from_header: dict[str, str] = {}

    @field_validator("columns")
    @classmethod
    def _cols_ok(cls, v):
        for k, r in v.items():
            if len(r) != 2 or not (0 <= r[0] < r[1] <= 1):
                raise ValueError(f"column {k!r} needs [x_from, x_to] with 0 <= x_from < x_to <= 1")
        return v

    @field_validator("size_range")
    @classmethod
    def _sr_ok(cls, v):
        if v is not None and (len(v) != 2 or not (0 <= v[0] < v[1] <= 1)):
            raise ValueError("size_range needs [x_from, x_to]")
        return v

    @field_validator("row_start_pattern")
    @classmethod
    def _rsp_ok(cls, v):
        if v is not None:
            if len(v) > 200:
                raise ValueError("pattern longer than 200 characters")
            regex.compile(v)
        return v

    @model_validator(mode="after")
    def _key_in_columns(self):
        if self.mode == "size_rows":
            for need in (self.size_column, "qty"):
                if need not in self.columns:
                    raise ValueError(f"size_rows mode needs a {need!r} column")
            return self
        if self.key_column not in self.columns:
            raise ValueError(f"key_column {self.key_column!r} is not one of the columns")
        return self


class RecipeDraft(BaseModel):
    """What Claude returns."""
    buyer: str
    labels: list[Label] = Field(min_length=3)
    fields: dict[str, FieldRule]
    table: TableRule
    totals: dict[str, FieldRule] = {}


class Recipe(RecipeDraft):
    format_id: str
    version: int = 1
    source_type: Literal["text", "scan", "mixed"]
    approved_at: str | None = None
    sample_sha: str | None = None
    retired: bool = False
    known_sizes: list[str] = []              # size names the approved sample showed; on scans anything else is flagged (OCR misreads)


# ------------------------------------------------------------------ JSON schema for `claude --json-schema`
def _inline(schema):
    defs = schema.get("$defs", {})

    def walk(n):
        if isinstance(n, dict):
            if "$ref" in n:
                return walk(defs[n["$ref"].split("/")[-1]])
            return {k: walk(v) for k, v in n.items() if k not in ("title", "$defs", "description", "examples")}
        if isinstance(n, list):
            return [walk(x) for x in n]
        return n

    return walk(schema)


def draft_schema():
    return _inline(RecipeDraft.model_json_schema())


# ------------------------------------------------------------------ storage
def slug(s):
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-") or "buyer"


def next_format_id(buyer, source_type):
    base = f"{slug(buyer)}-{source_type}"
    n = 1 + max((int(m.group(1)) for f in paths.FORMATS.glob(f"{base}-v*.json") if (m := re.search(r"-v(\d+)$", f.stem))), default=0)   # never reuse a living number
    return f"{base}-v{n}", n


def load_formats(include_retired=False):
    out = []
    for f in sorted(paths.FORMATS.glob("*.json")):
        try:
            r = Recipe.model_validate_json(f.read_text(encoding="utf-8"))
        except Exception:
            continue          # a damaged file never matches anything
        if r.retired and not include_retired:
            continue
        out.append(r)
    return out


def get_format(format_id):
    f = paths.FORMATS / f"{format_id}.json"
    return Recipe.model_validate_json(f.read_text(encoding="utf-8")) if f.exists() else None


def save_format(r: Recipe):
    paths.FORMATS.mkdir(parents=True, exist_ok=True)
    f = paths.FORMATS / f"{r.format_id}.json"
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(r.model_dump(), indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(f)


def approve_draft(draft: RecipeDraft, buyer: str, source_type: str, sample_sha: str | None, known_sizes=None) -> Recipe:
    fid, n = next_format_id(buyer, source_type)
    data = draft.model_dump()
    data["buyer"] = buyer.strip()
    r = Recipe(**data, format_id=fid, version=n, source_type=source_type,
               approved_at=dt.datetime.now().isoformat(timespec="seconds"), sample_sha=sample_sha,
               known_sizes=sorted(known_sizes or []))
    save_format(r)
    return r
