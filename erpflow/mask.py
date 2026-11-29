"""Masking: what actually leaves the PC when Claude is asked to learn a new format.

Sent:  word positions and text with EVERY digit replaced by 9, and any term listed in site/mask_terms.txt replaced by [X].
Never sent: the PDF file, images, or any real number.

Because digits are masked, the recipe cannot contain real values. Two consequences handled elsewhere:
  * size names that are numbers (28, 30, 32) show up as 99; the recipe stores only the size column RANGE and the real names
    are read from the real header row of each PDF at extraction time.
  * day/month order of dates is invisible; the person approving a format checks the parsed dates against the PDF.
"""
import re

from . import paths, settings


def load_terms():
    """Terms to hide before text goes to Claude: the shipped (empty) list plus this company's own site/mask_terms.txt (names, addresses)."""
    cfg = settings.load()["mask"]
    terms = []
    for f in (paths.ROOT / cfg["terms_file"], paths.SITE / "mask_terms.txt"):
        if f.exists():
            for ln in f.read_text(encoding="utf-8").splitlines():
                ln = ln.strip()
                if ln and not ln.startswith("#"):
                    terms.append(ln)
    return sorted(set(terms), key=len, reverse=True)


def _terms_rx(terms):
    if not terms:
        return None
    return re.compile("|".join(re.escape(t) for t in terms), re.IGNORECASE)


def mask_line(words, rx, digits=True):
    """-> list of masked token strings, one per word."""
    texts = [w.t for w in words]
    hit = [False] * len(texts)
    if rx:
        joined, spans, pos = "", [], 0
        for t in texts:
            spans.append((pos, pos + len(t)))
            joined += t + " "
            pos += len(t) + 1
        for m in rx.finditer(joined):
            for i, (a, b) in enumerate(spans):
                if a < m.end() and b > m.start():
                    hit[i] = True
    out = []
    for t, h in zip(texts, hit):
        if h:
            out.append("[X]")
        else:
            out.append(re.sub(r"\d", "9", t) if digits else t)
    return out


def pages_for_prompt(doc, max_pages):
    n = len(doc.pages)
    idx = [0]
    if n > 1:
        idx.append(n - 1)
    if n > 2 and max_pages >= 3:
        idx.insert(1, 1)               # a middle page shows how the table continues
    return idx[:max_pages]


def render_doc(doc, max_pages=3, max_lines=120):
    cfg = settings.load()
    rx = _terms_rx(load_terms())
    digits = cfg["mask"]["digits"]
    parts = []
    for i in pages_for_prompt(doc, max_pages):
        pg = doc.pages[i]
        parts.append(f"== PAGE {pg.n} of {len(doc.pages)} (source: {pg.source}) ==")
        lines = pg.lines
        shown = lines if len(lines) <= max_lines else lines[:max_lines - 15] + lines[-15:]
        for L in shown:
            toks = mask_line(L.words, rx, digits)
            parts.append(f"y{L.cy:.3f} | " + " ".join(f"{w.x0:.2f}:{t}" for w, t in zip(L.words, toks)))
        if len(lines) > len(shown):
            parts.append(f"... ({len(lines) - len(shown)} lines omitted)")
    return "\n".join(parts)


def hide_digits(s):
    """Every digit -> 9, except the program's own line numbering ('line 2')."""
    return re.sub(r"(\bline \d+)|\d", lambda m: m.group(1) or "9", str(s))


def mask_text(s, extra=()):
    """Free text (e.g. an existing recipe written as JSON) with the hidden terms, and `extra` words such as the buyer's name, replaced by [X]."""
    terms = list(load_terms())
    for e in extra:
        e = (e or "").strip()
        if e:
            terms.append(e)
            terms += [w for w in re.split(r"\W+", e) if len(w) >= 3]
    rx = _terms_rx(sorted(set(terms), key=len, reverse=True))
    return rx.sub("[X]", s) if rx else s
