"""Per-brand mapping: turns what the PDF says into what this ERP's screens need.

The file site/erp_mapping.json (never committed) holds the company's own rules:
  {"brands": {"witt": {"match": ["witt"], "code": "WIW", "buyer": "<exact Buyer dropdown text>"}},
   "defaults": {"unit": "PCS", "allowance": "0"},
   "derive": {"ref_no": "{po_number}-{brand_code}-{style_code}"},
   "units": {"pack": "<exact Order Unit text for pack orders>"}}
Anything it cannot decide for certain makes the file go to review instead of guessing."""
import re

from . import settings


class MappingError(Exception):
    pass


def load():
    f = settings.resolve("config/erp_mapping.json")
    return settings.load_json(f) if f.exists() else None


def detect_brand(cfg, header):
    """The one brand whose match words appear in the PDF's buyer / brand text; none or several = unknown (review)."""
    hay = " ".join(str(header.get(k) or "") for k in ("brand_text", "buyer", "sender")).lower()
    hits = [name for name, b in cfg.get("brands", {}).items() if any(m.lower() in hay for m in b.get("match", []))]
    if len(hits) != 1:
        raise MappingError("cannot tell which buyer this order is from (" + ("matches " + ", ".join(hits) if hits else "no known brand text found")
                           + "): choose the buyer on the review screen")
    return hits[0]


class _Safe(dict):
    def __missing__(self, k):
        raise MappingError(f"the mapping needs '{k}' but the PDF did not give it")


def _clean(s):
    return re.sub(r"\s+", "", str(s))


def apply(header, lines, cfg=None):
    """Returns (header, lines) with the ERP fields added. Raises MappingError when something needed is missing or unknown."""
    cfg = cfg if cfg is not None else load()
    if not cfg:
        return header, lines
    h = dict(header)
    brand = detect_brand(cfg, h)
    b = cfg["brands"][brand]
    h["brand"], h["brand_code"], h["buyer_label"] = brand, b["code"], b["buyer"]
    if not lines:
        raise MappingError("the PDF has no style lines")
    L = [dict(x) for x in lines]
    for x in L:
        x["style_code"] = _clean(x.get("style") or "")
        if not x["style_code"]:
            raise MappingError("a line has no style number")
    h["style_code"] = L[0]["style_code"]
    total = sum(x.get("qty") or 0 for x in L)
    if not total:
        raise MappingError("the order quantity is zero")
    h["order_qty"] = total
    d = cfg.get("defaults", {})
    pack = bool(h.get("pack") or any(x.get("pack") for x in L))
    if pack:
        unit = cfg.get("units", {}).get("pack")
        if not unit:
            raise MappingError("this is a pack order and the Order Unit for packs is not set up: choose it on the review screen")
    else:
        unit = d.get("unit", "PCS")
    h["unit_label"] = unit
    h["allowance"] = d.get("allowance", "0")
    for k in ("destination", "load_port", "assort_no"):
        if d.get(k) and not h.get(k):
            h[k] = d[k]
    for k, v in (cfg.get("derive") or {}).items():
        h[k] = str(v).format_map(_Safe({**h, **{kk: vv for kk, vv in L[0].items() if kk not in h}}))
    for x in L:
        for k in ("description", "certification"):
            if cfg.get("require_text", True) and k in cfg.get("line_text", ["description", "certification"]) and not x.get(k) and not h.get(k):
                raise MappingError(f"the PDF has no {k} text to copy")
        x.setdefault("rate", x.get("unit_price"))
        x.setdefault("style_option", str(cfg.get("style_option", "{style_code}")).format_map(_Safe({**h, **x})))
        if x["rate"] in (None, ""):
            raise MappingError(f"no unit price for style {x['style_code']}")
    return h, L
