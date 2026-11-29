"""Per-brand mapping: turns what the PDF says into what this ERP's screens need.

The file site/erp_mapping.json (never committed) holds the company's own rules:
  {"brands": {"witt": {"match": ["witt"], "code": "WIW", "buyer": "<exact Buyer dropdown text>"}},
   "defaults": {"unit": "PCS", "allowance": "0"},
   "derive": {"ref_no": "{po_number}-{brand_code}-{style_code}"},
   "units": {"pack": "<exact Order Unit text for pack orders>"}}
Anything it cannot decide for certain makes the file go to review instead of guessing."""
import datetime as dt
import re

from . import settings


class MappingError(Exception):
    pass


def load():
    f = settings.resolve("config/erp_mapping.json")
    return settings.load_json(f) if f.exists() else None


def page_info(path):
    """(text of the top 14 % of page 1, short hashes of its images): the letterhead and the logo. Local only, nothing is sent anywhere."""
    import hashlib
    import pdfplumber
    with pdfplumber.open(path) as pdf:
        p = pdf.pages[0]
        H = float(p.height)
        text = " ".join(ln["text"] for ln in p.extract_text_lines() if ln["top"] / H < 0.14)
        hashes = []
        for im in p.images:
            try:
                hashes.append(hashlib.sha1(im["stream"].get_data()).hexdigest()[:12])
            except Exception:
                pass
    return text, hashes


def _flag(v):
    """A yes/no value that may come back from the review screen as text ('false', '0', 'no' are NO)."""
    return bool(v) and str(v).strip().lower() not in ("false", "0", "no", "none", "null", "off")


def _squeeze(s):
    return re.sub(r"[^a-z0-9]", "", str(s).lower())


def detect_brand(cfg, header, top_text="", hashes=()):
    """The one brand whose logo hash or match words appear on the PDF; none or several = unknown (review). The logo is the stronger sign."""
    by_logo = [n for n, b in cfg.get("brands", {}).items() if set(b.get("logo", [])) & set(hashes)]
    if len(by_logo) == 1:
        return by_logo[0]
    # A reader that knows the brand's own name (the part before "a brand of the <group>") gives it as brand_name: only that is searched, so a
    # group name in the letterhead of another brand cannot be mistaken for the brand. Spaces and punctuation are ignored ("Sieh an!" = "siehan").
    if header.get("brand_name"):
        hay = _squeeze(header["brand_name"])
    else:
        hay = _squeeze(" ".join([str(header.get(k) or "") for k in ("brand_text", "buyer", "sender")] + [top_text]))
    hits = [name for name, b in cfg.get("brands", {}).items() if any(_squeeze(m) in hay for m in b.get("match", []) if _squeeze(m))]
    if len(hits) != 1:
        raise MappingError("cannot tell which buyer this order is from (" + ("matches " + ", ".join(hits) if hits else "no known brand text found")
                           + "): choose the buyer on the review screen")
    return hits[0]


class _Safe(dict):
    def __missing__(self, k):
        raise MappingError(f"the mapping needs '{k}' but the PDF did not give it")


def _clean(s):
    return re.sub(r"\s+", "", str(s))


def apply(header, lines, cfg=None, top_text="", hashes=()):
    """Returns (header, lines) with the ERP fields added. Raises MappingError when something needed is missing or unknown."""
    cfg = cfg if cfg is not None else load()
    if not cfg:
        return header, lines
    h = dict(header)
    brand = detect_brand(cfg, h, top_text, hashes)
    b = cfg["brands"][brand]
    h["brand"], h["brand_code"], h["buyer_label"] = brand, b["code"], b["buyer"]
    for word, label in (b.get("buyer_by_header") or {}).items():      # e.g. a "block order" sheet uses a Buyer option of that name
        if word.lower() in top_text.lower()[:400]:
            h["buyer_label"] = label
    if not lines:
        raise MappingError("the PDF has no style lines")
    L = [dict(x) for x in lines]
    if len(L) > 1 and not cfg.get("allow_multi_line"):
        raise MappingError(f"{len(L)} colour/style lines: orders with several colours are not automated yet, enter this one by hand")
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
    preset = str(h.get("unit_label") or "").strip()        # typed by a person on the review screen, or set by a rule they approved: it wins
    hint = None if preset else cfg.get("pack_hint_regex")
    if hint and any(re.search(hint, str(x.get("colour") or "")) for x in L) and not h.get("pack"):
        raise MappingError("the colour text looks like a multi-pack (two colours joined by a hyphen): check the Order Unit by hand")
    pack = h.get("pack") or next((x.get("pack") for x in L if x.get("pack")), None)
    if preset:
        unit = preset
    elif _flag(pack) and str(pack) != "1":
        fmt = cfg.get("units", {}).get("pack_format")
        if not fmt:
            raise MappingError("this is a pack order and the Order Unit for packs is not set up: choose it on the review screen")
        unit = fmt.format(pack=pack)
    else:
        unit = d.get("unit", "PCS")
    h["unit_label"] = unit
    h["allowance"] = d.get("allowance", "0")
    h.setdefault("pack", "")
    sd = str(h.get("ship_date") or "")
    h["del_date"] = ""
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", sd):
        h["del_date"] = (dt.date.fromisoformat(sd) - dt.timedelta(days=int(d.get("del_days_before_ship", 15)))).isoformat()
    m_ = re.match(r"\s*(\d+)\s*/", str(h.get("season") or ""))
    h["season_no"] = m_.group(1) if m_ else ""
    h["currency_label"] = (cfg.get("currency") or {}).get(str(h.get("currency") or "").upper(), "")
    for k in ("po_date", "season", "currency"):
        h.setdefault(k, "")
    for k in ("destination", "load_port", "assort_no"):
        if d.get(k) and not h.get(k):
            h[k] = d[k]
    for k, v in (cfg.get("derive") or {}).items():
        h[k] = str(v).format_map(_Safe({**h, **{kk: vv for kk, vv in L[0].items() if kk not in h}}))
    for x in L:
        for k in ("description", "certification"):
            if cfg.get("require_text", False) and k in cfg.get("line_text", ["description", "certification"]) and not x.get(k) and not h.get(k):
                raise MappingError(f"the PDF has no {k} text to copy")
        x.setdefault("rate", x.get("unit_price"))
        so = str(cfg.get("style_option", "{style_code}")).format_map(_Safe({**h, **x}))
        if _flag(h.get("call_order")) and h["season_no"]:
            so += f"({h['season_no']})"
        x.setdefault("style_option", so)
        x["description"] = x.get("description") or h.get("description") or ""
        x["certification"] = x.get("certification") or h.get("certification") or ""
        if x["rate"] in (None, ""):
            raise MappingError(f"no unit price for style {x['style_code']}")
        if str(x.get("price_by_size") or "").strip():       # the reader saw different prices per size: one rate for every size would be wrong
            raise MappingError("the prices differ by size (" + str(x["price_by_size"])[:80] + "): per-size rates are not entered automatically yet, enter this one by hand")
        amt = h.get("total_amount")
        try:
            if amt not in (None, "") and x.get("qty") and abs(float(amt) / float(x["qty"]) - float(x["rate"])) > 0.005:
                raise MappingError(f"the PDF's total amount / quantity ({float(amt) / float(x['qty']):.4f}) is not the unit price ({x['rate']}): "
                                   "the prices differ by size, enter this one by hand")
        except (TypeError, ValueError):
            pass
    return h, L
