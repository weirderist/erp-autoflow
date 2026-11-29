"""PDF reader: words with positions, decided PAGE BY PAGE between the text layer and OCR.

Every position is a fraction of the page (x: 0 = left, y: 0 = top) so that paper size and print scale do not matter.

Page decision
  * page is mostly one big image (>= 50 % of the area)  -> scan: OCR (we do not trust an unknown hidden text layer)
  * else the text layer is present and looks sane       -> text
  * else (no text, or garbled text such as "(cid:12)")   -> scan: OCR
A document is "text", "scan" or "mixed". Mixed documents are handled as scans (the stricter path).

Parsed documents are cached in data/cache/<sha256>.json.gz, so OCR runs once per file.
"""
import gzip
import hashlib
import json
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from . import paths, settings


class PdfError(Exception):
    pass


class OCRUnavailable(PdfError):
    pass


@dataclass
class Word:
    t: str
    x0: float
    y0: float
    x1: float
    y1: float
    conf: float | None = None   # OCR confidence 0-100; None for text-layer words

    @property
    def cx(self):
        return (self.x0 + self.x1) / 2

    @property
    def cy(self):
        return (self.y0 + self.y1) / 2

    @property
    def h(self):
        return self.y1 - self.y0


@dataclass
class Line:
    words: list

    @property
    def text(self):
        return " ".join(w.t for w in self.words)

    @property
    def cy(self):
        return sum(w.cy for w in self.words) / len(self.words)

    @property
    def x0(self):
        return self.words[0].x0


@dataclass
class Page:
    n: int                      # 1-based
    source: str                 # "text" | "scan"
    words: list
    lines: list = field(default_factory=list)

    def __post_init__(self):
        if not self.lines:
            self.lines = build_lines(self.words)


@dataclass
class Doc:
    sha256: str
    pages: list

    @property
    def source_type(self):
        kinds = {p.source for p in self.pages}
        if kinds == {"text"}:
            return "text"
        if kinds == {"scan"}:
            return "scan"
        return "mixed"

    def to_json(self):
        return {
            "sha256": self.sha256,
            "pages": [
                {"n": p.n, "source": p.source,
                 "words": [[w.t, round(w.x0, 4), round(w.y0, 4), round(w.x1, 4), round(w.y1, 4), w.conf] for w in p.words]}
                for p in self.pages
            ],
        }

    @staticmethod
    def from_json(d):
        pages = [Page(n=p["n"], source=p["source"], words=[Word(*w) for w in p["words"]]) for p in d["pages"]]
        return Doc(sha256=d["sha256"], pages=pages)


def build_lines(words):
    """Group words into visual lines: same baseline within half a typical word height."""
    if not words:
        return []
    hs = sorted(w.h for w in words)
    tol = max(0.5 * hs[len(hs) // 2], 0.003)
    lines = []
    for w in sorted(words, key=lambda w: (w.cy, w.x0)):
        if lines and abs(w.cy - lines[-1]["cy"]) <= tol:
            L = lines[-1]
            L["w"].append(w)
            L["cy"] = sum(x.cy for x in L["w"]) / len(L["w"])
        else:
            lines.append({"cy": w.cy, "w": [w]})
    return [Line(sorted(L["w"], key=lambda w: w.x0)) for L in lines]


def norm(t):
    """Normalise one token for label matching: lowercase, no punctuation at either end."""
    return re.sub(r"^[\W_]+|[\W_]+$", "", t.lower())


def sha256_of(path, chunk=1 << 20):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


# --------------------------------------------------------------------- page decisions
def _text_ok(words):
    if len(words) < 1:
        return False
    s = "".join(w["text"] for w in words)
    if "(cid:" in s:
        return False
    sane = sum(c.isalnum() or c in ".,:;/-()%#&@'$*+_" for c in s)
    return len(s) >= 5 and sane / len(s) >= 0.92


def _image_cover(page):
    area = float(page.width * page.height) or 1.0
    cov = 0.0
    for im in page.images:
        w = max(0.0, min(im["x1"], page.width) - max(im["x0"], 0))
        h = max(0.0, min(im["bottom"], page.height) - max(im["top"], 0))
        cov += w * h
    return cov / area


def _tesseract(cfg):
    try:
        import pytesseract
    except ImportError as e:
        raise OCRUnavailable("pytesseract is not installed") from e
    cmd = cfg["tesseract_cmd"] or shutil.which("tesseract")
    if not cmd:
        for guess in (r"C:\Program Files\Tesseract-OCR\tesseract.exe", r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe"):
            if Path(guess).exists():
                cmd = guess
                break
    if not cmd:
        raise OCRUnavailable("Tesseract OCR is not installed (needed for scanned pages)")
    pytesseract.pytesseract.tesseract_cmd = cmd
    return pytesseract


def _ocr_page(page, cfg):
    pt = _tesseract(cfg)
    img = page.to_image(resolution=cfg["dpi"]).original.convert("L")
    W, H = img.size
    d = pt.image_to_data(img, lang=cfg["lang"], config=f"--psm {cfg['psm']}", output_type=pt.Output.DICT)
    words = []
    for i, t in enumerate(d["text"]):
        t = (t or "").strip()
        try:
            conf = float(d["conf"][i])
        except (TypeError, ValueError):
            conf = -1
        if not t or conf < 0:
            continue
        x0, y0 = d["left"][i] / W, d["top"][i] / H
        words.append(Word(t, x0, y0, x0 + d["width"][i] / W, y0 + d["height"][i] / H, conf))
    return words


def read_pdf(path, sha=None):
    import pdfplumber

    cfg = settings.load()["ocr"]
    sha = sha or sha256_of(path)
    pages = []
    try:
        with pdfplumber.open(str(path)) as pdf:
            if not pdf.pages:
                raise PdfError("the PDF has no pages")
            for i, page in enumerate(pdf.pages, 1):
                W, H = float(page.width), float(page.height)
                raw = page.extract_words(x_tolerance=1.5, y_tolerance=2, keep_blank_chars=False)
                scanned = _image_cover(page) >= 0.5 or not _text_ok(raw)
                if scanned:
                    pages.append(Page(i, "scan", _ocr_page(page, cfg)))
                else:
                    words = [Word(w["text"], w["x0"] / W, w["top"] / H, w["x1"] / W, w["bottom"] / H) for w in raw]
                    pages.append(Page(i, "text", words))
    except PdfError:
        raise
    except Exception as e:  # damaged, encrypted, unsupported
        if isinstance(e, OCRUnavailable):
            raise
        raise PdfError(f"cannot read the PDF: {type(e).__name__}: {e}") from e
    return Doc(sha, pages)


def may_hold_several(path):
    """A text PDF of two or more pages: the only kind that is ever cut into orders. Looks at page 1's text layer only (no OCR)."""
    import pdfplumber
    with pdfplumber.open(path) as pdf:
        return len(pdf.pages) > 1 and bool((pdf.pages[0].extract_text() or "").strip())


def load_doc(path, sha):
    """Parsed document from the cache, or read the PDF (and OCR) once and cache it."""
    cache = paths.CACHE / f"{sha}.json.gz"
    if cache.exists():
        try:
            with gzip.open(cache, "rt", encoding="utf-8") as f:
                return Doc.from_json(json.load(f))
        except Exception:
            cache.unlink(missing_ok=True)
    doc = read_pdf(path, sha)
    tmp = cache.with_suffix(".tmp")
    with gzip.open(tmp, "wt", encoding="utf-8") as f:
        json.dump(doc.to_json(), f)
    tmp.replace(cache)
    return doc
