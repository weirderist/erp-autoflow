"""Which brand/logo is on each order sheet?  Read-only.   Usage:  .venv\\Scripts\\python tools\\brand_probe.py <folder with PDFs>
Prints, per PDF: the images on page 1 (position, size, short hash) and the text lines at the very top (digits masked).
Nothing is changed or sent anywhere. Paste the output back."""
import hashlib
import re
import sys
from pathlib import Path


def main(folder):
    import pdfplumber
    files = sorted(Path(folder).rglob("*.pdf"))
    if not files:
        print("no PDF found in", folder); return 1
    groups = {}
    for f in files:
        with pdfplumber.open(f) as pdf:
            p = pdf.pages[0]
            H, W = float(p.height), float(p.width)
            imgs = []
            for im in p.images:
                try:
                    data = im["stream"].get_data()
                    h = hashlib.sha1(data).hexdigest()[:12]
                except Exception:
                    h = "unreadable"
                imgs.append(f"x{im['x0']/W:.2f}-{im['x1']/W:.2f} y{im['top']/H:.2f}-{im['bottom']/H:.2f} {int(im['srcsize'][0])}x{int(im['srcsize'][1])}px hash={h}")
            lines = []
            for ln in p.extract_text_lines()[:6]:
                if ln["top"] / H < 0.14:
                    lines.append(f"y{ln['top']/H:.3f} | " + re.sub(r"\d", "9", ln["text"])[:90])
        key = tuple(i.split("hash=")[-1] for i in imgs)
        groups.setdefault(key, []).append(f.name)
        print(f"\n### {f.name}\nimages on page 1: {len(imgs)}")
        for i in imgs: print("  ", i)
        for l in lines: print("  ", l)
    print("\n## files grouped by their set of image hashes")
    for k, v in groups.items():
        print(f"- hashes {list(k) or 'none'}: {len(v)} file(s): {', '.join(v[:8])}{' ...' if len(v) > 8 else ''}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "inbox"))
