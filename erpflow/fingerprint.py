"""Fingerprints: recognising a buyer template without caring about page count or order size.

Two different jobs:
  * clustering unknown PDFs   -> alphabetic word set of the first (and last) page, Jaccard similarity.
                                 Words that appear in most PDFs of a cluster are its template; values wash out.
  * matching a saved format   -> how many of the format's fixed labels are found in the PDF. A label found near its
                                 expected position (page fractions) counts fully, found elsewhere on the page counts half.
                                 Labels flagged `identity` must ALL be present or the score is capped at 0.5, so two buyers
                                 that share generic words ("PO No", "Qty") are never mistaken for each other.
Scanned documents match labels fuzzily (OCR reads "Order" as "0rder"); text documents match exactly.
Text, scan and mixed are separate formats: a format only ever scores against documents of its own source type.
"""
import difflib
import math
import re

from .pdfread import norm

_ALPHA = re.compile(r"[a-z]{3,}")
POS_TOL_X = 0.07
POS_TOL_Y = 0.08


def _is_data_row(line):
    """A line-item row: four or more tokens that contain digits (style code, quantities, prices).
    Its words (product names, colours) are shared by every garment buyer, so they say nothing about the template."""
    return sum(1 for w in line.words if any(c.isdigit() for c in w.t)) >= 4


def token_set(doc):
    """Alphabetic words of the first and last page, from template lines only (data rows, digits and short fragments dropped)."""
    pages = [doc.pages[0]] + ([doc.pages[-1]] if len(doc.pages) > 1 else [])
    toks = set()
    for p in pages:
        for line in p.lines:
            if _is_data_row(line):
                continue
            for w in line.words:
                t = norm(w.t)
                if _ALPHA.fullmatch(t):
                    toks.add(t)
    return toks


def jaccard(a, b):
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def template_tokens(counts, n):
    """Tokens present in at least 60 % of a cluster's files (rounded up) = its template."""
    need = max(1, math.ceil(0.6 * n))
    return {t for t, c in counts.items() if c >= need}


def _eq(a, b, fuzzy):
    if a == b:
        return True
    return fuzzy and len(b) >= 4 and difflib.SequenceMatcher(None, a, b).ratio() >= 0.8


def find_sequence(page, text, fuzzy):
    """All places where the printed `text` occurs on the page: [(x0, cy)]."""
    lt = [norm(w) for w in text.split() if norm(w)]
    if not lt:
        return []
    hits = []
    for line in page.lines:
        toks = [norm(w.t) for w in line.words]
        for i in range(len(toks) - len(lt) + 1):
            if all(_eq(toks[i + j], lt[j], fuzzy) for j in range(len(lt))):
                hits.append((line.words[i].x0, line.cy))
    return hits


def _pages_for(doc, where):
    if where == "first":
        return [doc.pages[0]]
    if where == "last":
        return [doc.pages[-1]]
    return doc.pages


def match_score(doc, recipe, moved=False):
    """0..1: share of the recipe's fixed labels that the document shows. moved=True also accepts a label that is in its column but higher
    or lower (labels under the order table move with the number of lines); only used where the reading is then proved by the figures."""
    if doc.source_type != recipe.source_type:
        return 0.0
    fuzzy = doc.source_type != "text"
    credit, identity_missing = 0.0, False
    for lab in recipe.labels:
        best = 0.0
        for pg in _pages_for(doc, lab.page):
            for x, y in find_sequence(pg, lab.t, fuzzy):
                near = abs(x - lab.x) <= POS_TOL_X and (moved or abs(y - lab.y) <= POS_TOL_Y)
                best = max(best, 1.0 if near else 0.5)
        credit += best
        if lab.identity and best == 0.0:
            identity_missing = True
    score = credit / len(recipe.labels)
    return min(score, 0.5) if identity_missing else score


def best_match(doc, recipes):
    """(recipe, score) of the best format of the same source type, or (None, 0.0)."""
    best, best_s = None, 0.0
    for r in recipes:
        s = match_score(doc, r)
        if s > best_s:
            best, best_s = r, s
    return best, best_s
