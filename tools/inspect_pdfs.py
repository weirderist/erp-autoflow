"""Run AFTER setup.bat on a folder of real PDFs:   python tools\\inspect_pdfs.py C:\\path\\to\\pdfs
Writes inspect_report.md with a MASKED summary per PDF (page count, text or scan, which buyer-template group it falls in,
and the first page text with every digit turned into 9 and the terms in config\\mask_terms.txt turned into [X]).
No order numbers, quantities or prices appear. Still: read it once before pasting it anywhere."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from erpflow import fingerprint, mask, paths, pdfread  # noqa: E402

folder = Path(sys.argv[1])
files = sorted(f for f in folder.rglob("*") if f.suffix.lower() == ".pdf")[:int(sys.argv[2]) if len(sys.argv) > 2 else 15]
docs, rows = [], []
for f in files:
    try:
        d = pdfread.read_pdf(f)
        docs.append((f, d))
    except Exception as e:
        rows.append(f"### {f.name}\nunreadable: {type(e).__name__}\n")
groups = []
for f, d in docs:
    ts = fingerprint.token_set(d)
    for g in groups:
        if fingerprint.jaccard(ts, g["ts"]) >= 0.55:
            g["files"].append(f); break
    else:
        groups.append({"ts": ts, "files": [f]})
out = ["# PDF inspection (masked)", f"{len(docs)} files read, {len(groups)} apparent template group(s) (by label words)\n"]
for i, g in enumerate(groups, 1):
    out.append(f"- group {i}: {len(g['files'])} file(s)")
out.append("")
for n, (f, d) in enumerate(docs, 1):
    gi = next(i for i, g in enumerate(groups, 1) if f in g["files"])
    out.append(f"### file {n} (group {gi}): {d.source_type}, {len(d.pages)} page(s)")
    out.append("```")
    out.append(mask.render_doc(d, max_pages=2, max_lines=70))
    out.append("```")
(Path(__file__).with_name("inspect_report.md")).write_text("\n".join(out + rows), encoding="utf-8")
print("Saved tools/inspect_report.md  (read it once before sharing)")
