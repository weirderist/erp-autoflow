"""Per-brand mapping: turns what the PDF says into what this ERP's screens need.

The file site/erp_mapping.json (never committed) holds the company's own rules:
  {"brands": {"witt": {"match": ["witt"], "code": "WIW", "buyer": "<exact Buyer dropdown text>"}},
   "defaults": {"unit": "PCS", "allowance": "0"},
   "derive": {"ref_no": "{po_number}-{brand_code}-{style_code}"},
   "units": {"pack_map": {"2": "<exact Order Unit text of a 2-pack>", "3": "..."}}}
A brand may also set "destination", "load_port", "assort_no" and "del_days_before_ship" (they win over "defaults").
Anything it cannot decide for certain makes the file go to review instead of guessing."""
import datetime as dt
import re
from decimal import Decimal, InvalidOperation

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
                           + "): type the brand name into the Brand box")
    return hits[0]


class _Safe(dict):
    def __missing__(self, k):
        raise MappingError(f"the mapping needs '{k}' but the PDF did not give it")


def _clean(s):
    return re.sub(r"\s+", "", str(s))


def _num_text(v):
    """A rate as the ERP's box takes it: no trailing zeros, no exponent (4.50 -> 4.5)."""
    try:
        d = Decimal(str(v).strip().replace(",", "."))
    except InvalidOperation:
        raise MappingError(f"'{v}' is not a number (rate)")
    t = format(d.normalize(), "f")
    return t


def normalize_certification(s):
    """The ERP's Certification box is free text typed in many spellings ('(cmia) (hip)', 'CMIA-HIP'): one spelling is entered ('CMIA HIP')."""
    t = re.sub(r"[()\[\]]", " ", str(s or "")).replace("-", " ")
    return " ".join(t.split()).upper()


def _rates_by_size(x, sizes):
    """{size: rate text} for one colour: the per-size prices the reader wrote as text 'S: 1.2, M: 1.3', else the one unit price for every size."""
    text = str(x.get("price_by_size") or "").strip()
    if not text:
        if x.get("rate") in (None, ""):
            raise MappingError(f"no unit price for style {x.get('style_code')}")
        return {n: _num_text(x["rate"]) for n in sizes}
    out = {}
    for part in text.split(","):
        m = re.fullmatch(r"\s*(.+?)\s*:\s*(-?\d+(?:[.,]\d+)?)\s*", part)
        if not m:
            raise MappingError(f"the prices by size ('{text[:80]}') must look like 'S: 4.5, M: 4.95'")
        out[m.group(1)] = _num_text(m.group(2))
    missing = [n for n in sizes if n not in out]
    if missing:
        raise MappingError(f"no price for size {', '.join(missing)} in '{text[:80]}': check the prices by size")
    return {n: out[n] for n in sizes}


BY_HAND = "type this order in the ERP yourself, then press Skip this file"


def _whole(v, what):
    """A quantity as a whole number; 12.5 is refused, never cut to 12."""
    try:
        d = Decimal(re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", str(v).strip()))      # thousands commas only: "12,5" is refused
        if d == int(d):
            return int(d)
    except (InvalidOperation, ValueError, OverflowError):
        pass
    raise MappingError(f"{what}: '{v}' is not a whole number")


def _merge_colours(L):
    """One style with several colours (the ERP keeps them as colour rows inside ONE style row): the colours go to line['colours'], the line carries
    the totals. A different style in the same order is not automated (none was seen in the real orders)."""
    styles = {x["style_code"] for x in L}
    if len(styles) > 1:
        raise MappingError(f"{len(styles)} different styles in one order ({', '.join(sorted(styles))[:80]}): {BY_HAND}")
    if not any(x.get("sizes") for x in L):
        if len(L) > 1:
            raise MappingError(f"{len(L)} lines without sizes: {BY_HAND}")
        return L[0]
    for k in ("description", "certification", "pack"):               # one style row holds ONE of each: colours that differ cannot be merged
        if len({" ".join(str(x.get(k) or "").split()).casefold() for x in L} - {""}) > 1:
            raise MappingError(f"the colours of this order have different {k} texts: {BY_HAND}")
    if len(L) > 1 and any(not str(x.get("colour") or "").strip() for x in L):
        raise MappingError("one of the colour blocks has no colour name: type the colour")
    colours, totals = [], {}
    for x in L:
        sizes = {str(k): _whole(v, f"size {k}") for k, v in (x.get("sizes") or {}).items() if v not in (None, "")}
        if not sizes:
            raise MappingError(f"colour {x.get('colour') or '?'} has no sizes")
        if any(q < 0 for q in sizes.values()):
            raise MappingError(f"colour {x.get('colour') or '?'} has a quantity below zero")
        qty = x.get("qty")
        if qty not in (None, "") and sum(sizes.values()) != _whole(qty, "the quantity"):
            raise MappingError(f"colour {x.get('colour') or '?'}: the sizes add up to {sum(sizes.values())}, the quantity says {qty}")
        rates = _rates_by_size(x, sizes)
        if any(Decimal(rates[n]) <= 0 for n, q in sizes.items() if q):
            raise MappingError(f"colour {x.get('colour') or '?'} has a unit price of zero or less")
        colours.append({"name": str(x.get("colour") or "").strip(), "article_no": str(x.get("article_no") or "").strip(), "sizes": sizes,
                        "qty": sum(sizes.values()), "rates": rates})
        for n, q in sizes.items():
            totals[n] = totals.get(n, 0) + q
    names = [c["name"].casefold() for c in colours]
    if len(set(names)) != len(names):
        raise MappingError("two colour blocks have the same colour name: check the colours by hand")
    total = sum(totals.values())
    amount = sum(Decimal(c["rates"][n]) * q for c in colours for n, q in c["sizes"].items())
    out = dict(L[0])
    out.pop("price_by_size", None)
    out.update(colours=colours, sizes=totals, qty=total, rate=float(round(amount / total, 5)) if total else None,
               colour="; ".join(c["name"] for c in colours))
    out["unit_price"] = out["rate"]
    return out


def apply(header, lines, cfg=None, top_text="", hashes=()):
    """Returns (header, lines) with the ERP fields added. Raises MappingError when something needed is missing or unknown."""
    try:
        return _apply(header, lines, cfg, top_text, hashes)
    except MappingError:
        raise
    except Exception as e:          # a typed date like 2026-02-30, a broken entry in the mapping file: a person looks, never a crash
        raise MappingError(f"a value of this order could not be understood ({type(e).__name__}: {e})")


def _apply(header, lines, cfg, top_text, hashes):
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
    for x in L:
        x["style_code"] = _clean(x.get("style") or "")
        if not x["style_code"]:
            raise MappingError("a line has no style number")
        x.setdefault("rate", x.get("unit_price"))
    L = [_merge_colours(L)]
    h["style_code"] = L[0]["style_code"]
    total = sum(x.get("qty") or 0 for x in L)
    if not total:
        raise MappingError("the order quantity is zero")
    h["order_qty"] = total
    d = cfg.get("defaults", {})
    preset = str(h.get("unit_label") or "").strip()        # typed by a person on the review screen, or set by a rule they approved: it wins
    hint = None if preset else cfg.get("pack_hint_regex")
    if hint and any(re.search(hint, str(x.get("colour") or "")) for x in L) and not h.get("pack"):
        raise MappingError("the colour text looks like a multi-pack (two colours joined by a hyphen): fill in the Order Unit box")
    pack = h.get("pack") or next((x.get("pack") for x in L if x.get("pack")), None)
    if preset:
        unit = preset
    elif _flag(pack) and str(pack) != "1":
        fmt = cfg.get("units", {}).get("pack_format") or ((cfg.get("units", {}).get("pack_map") or {}).get(str(pack)) and "{pack}")
        if not fmt:
            raise MappingError("this is a pack order: fill in the Order Unit box")
        unit = (cfg.get("units", {}).get("pack_map") or {}).get(str(pack)) or fmt.format(pack=pack)
    else:
        unit = d.get("unit", "PCS")
    h["unit_label"] = unit
    h["allowance"] = d.get("allowance", "0")
    h.setdefault("pack", "")
    sd = str(h.get("ship_date") or "")
    h["del_date"] = ""
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", sd):
        h["del_date"] = (dt.date.fromisoformat(sd) - dt.timedelta(days=int(b.get("del_days_before_ship", d.get("del_days_before_ship", 15))))).isoformat()
    m_ = re.match(r"\s*(\d+)\s*/", str(h.get("season") or ""))
    h["season_no"] = m_.group(1) if m_ else ""
    h["currency_label"] = (cfg.get("currency") or {}).get(str(h.get("currency") or "").upper(), "")
    for k in ("po_date", "season", "currency"):
        h.setdefault(k, "")
    for k in ("destination", "load_port", "assort_no"):
        if (b.get(k) or d.get(k)) and not h.get(k):
            h[k] = b.get(k) or d[k]
    for k, v in (cfg.get("derive") or {}).items():
        h[k] = str(v).format_map(_Safe({**h, **{kk: vv for kk, vv in L[0].items() if kk not in h}}))
    for x in L:
        for k in ("description", "certification"):
            if cfg.get("require_text", False) and k in cfg.get("line_text", ["description", "certification"]) and not x.get(k) and not h.get(k):
                raise MappingError(f"the PDF has no {k} text to copy")
        so = str(cfg.get("style_option", "{style_code}")).format_map(_Safe({**h, **x}))
        if _flag(h.get("call_order")) and h["season_no"]:
            so += f"({h['season_no']})"
        x.setdefault("style_option", so)
        x["description"] = str(x.get("description") or h.get("description") or "").strip()
        x["certification"] = normalize_certification(x.get("certification") or h.get("certification"))
        if x["rate"] in (None, ""):
            raise MappingError(f"no unit price for style {x['style_code']}")
        amt = h.get("total_amount")
        try:
            if amt not in (None, "") and x.get("qty") and abs(float(amt) / float(x["qty"]) - float(x["rate"])) > 0.005:
                raise MappingError(f"the PDF's total amount / quantity ({float(amt) / float(x['qty']):.4f}) is not the unit price ({x['rate']}): "
                                   f"the prices differ by size: {BY_HAND}")
        except (TypeError, ValueError):
            pass
    return h, L
