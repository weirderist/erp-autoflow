"""What goes wrong on this PC, safe to paste into a chat: file names, buyer names, quoted text, addresses, folders and every digit are hidden.

    .venv\\Scripts\\python.exe -m tools.error_report
"""
import os
import re
import shutil
import sqlite3
import sys

from erpflow import envfile, mask, paths, recipe, settings


def safe(msg, names=()):
    lines = [x.strip() for x in str(msg).splitlines() if x.strip()]
    if len(lines) > 1:                                             # a traceback: the last program line and the error itself say enough
        where = [x for x in lines if x.startswith("File ") and "erpflow" in x]
        msg = (re.sub(r'.*erpflow[\\/]', "erpflow/", where[-1]).replace('"', "") + " | " if where else "") + lines[-1]
    msg = re.sub(r"https?://\S+", "[address]", str(msg))
    msg = re.sub(r"[A-Za-z]:\\.*?(?=['\"]|$)", "[folder]", msg)
    msg = re.sub(r"[^\s:()\[\]]+(?: [^\s:()\[\]]+)*\.pdf", "[file]", msg, flags=re.I)        # file names may hold spaces
    msg = re.sub(r"(?<![A-Za-z])(['\"“]).*?['\"”](?![A-Za-z])", "'...'", msg)
    return mask.hide_digits(mask.mask_text(msg, extra=names))[:260]


def report():
    cfg = settings.load()
    scan = shutil.which("tesseract") or any(os.path.exists(p) for p in (r"C:\Program Files\Tesseract-OCR\tesseract.exe",
                                                                         r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe"))
    out = [f"adapter: {cfg['entry']['adapter']} | ERP address set: {'yes' if envfile.summary()['url'] else 'NO'} | "
           f"Claude: {'found' if shutil.which(cfg['claude']['binary']) else 'NOT found'} | scan reader (Tesseract): {'found' if scan else 'NOT found'}"]
    db = paths.DATA / "queue.db"
    if not db.exists():
        return out + ["no database yet"]
    names = [r.buyer for r in recipe.load_formats(include_retired=True)]
    c = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    try:
        out.append("files: " + (", ".join(f"{s} {n}" for s, n in c.execute("SELECT status, COUNT(*) FROM files GROUP BY status")) or "none"))
        for title, sql, limit in (
                ("newest problems", "SELECT level, msg FROM events WHERE level IN ('error','warn') ORDER BY id DESC LIMIT 200", 30),
                ("why files wait", "SELECT status, reason FROM files WHERE status IN ('needs_review','failed','error','needs_format') "
                                   "ORDER BY id DESC LIMIT 100", 20)):
            seen = {}
            for kind, msg in c.execute(sql):
                key = f"{kind}: {safe(msg, names)}"
                seen[key] = seen.get(key, 0) + 1
            out.append(f"--- {title} ---")
            out += [f"{n}x {k}" for k, n in list(seen.items())[:limit]] or ["none"]
    finally:
        c.close()
    return out


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="replace")
    print("\n".join(report()))
