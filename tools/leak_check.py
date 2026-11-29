"""Stops company or buyer information from reaching a public repository.

  python tools/leak_check.py --staged          files about to be committed (git pre-commit hook)
  python tools/leak_check.py --range A..B      every commit that is about to be pushed (git pre-push hook)
  python tools/leak_check.py --tree            every file in the project folder that git would track (audit, also run by the tests)

What it looks for:
  1. files that must never be committed: .env, site/, data/, inbox/, queue/, archive/, formats/, PDFs, databases, logs, recordings
  2. private network addresses (10.x, 192.168.x, 172.16-31.x), e-mail addresses, web addresses that are not on the allow list,
     passwords written into a file
  3. YOUR OWN terms: every line of site/denylist.txt and site/mask_terms.txt (buyer names, company name, people, ERP address).
     Those two files stay on your PC (git ignores site/). Put every name that must never appear in public there.
Exit code 0 = clean, 1 = something found (printed with file and line; the matched term itself is hidden).
"""
import argparse
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

BLOCKED_PATHS = [r"^\.env$", r"^\.env\.(?!example$)", r"^site/", r"^data/", r"^inbox/", r"^queue/", r"^archive/", r"^exports/", r"^formats/",
                 r"\.pdf$", r"\.db(-wal|-shm)?$", r"\.sqlite3?$", r"\.log$", r"\.bak$", r"\.damaged$", r"(^|/)recordings/", r"\.(xlsx|xls|csv)$"]
PRIVATE_IP = re.compile(r"\b(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3})\b")
EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")
URL = re.compile(r"https?://([A-Za-z0-9.-]+)")
SECRET = re.compile(r"(?i)\b(?:password|passwd|pwd|secret|token|api[_-]?key)\b\s*[:=]\s*['\"]?([^\s'\"<>{}$%]{4,})")
ALLOWED_HOSTS = ("github.com", "raw.githubusercontent.com", "python.org", "pypi.org", "claude.com", "anthropic.com", "playwright.dev", "localhost",
                 "127.0.0.1", "example.com", "example.org", "erp.local", "www.w3.org", "w3.org", "developer.mozilla.org", "support.claude.com", "docs.claude.com")
ALLOWED_EMAILS = ("noreply@anthropic.com", "@example.com", "@example.org")
SECRET_OK = ("not set", "changeme", "example", "placeholder", "s3cret", "secret", "none", "null", "false", "true", "env", "erp_password")
SKIP_DIRS = {".git", ".venv", "__pycache__", ".pytest_cache", "data", "inbox", "queue", "archive", "exports", "site", "formats", "node_modules", "recordings"}
TEXT_EXT = {".py", ".js", ".json", ".md", ".txt", ".html", ".css", ".bat", ".vbs", ".cfg", ".ini", ".toml", ".yml", ".yaml", ".sh", ".example", ""}


def denylist():
    terms = []
    for name in ("denylist.txt", "mask_terms.txt"):
        f = ROOT / "site" / name
        if f.exists():
            for ln in f.read_text(encoding="utf-8", errors="ignore").splitlines():
                ln = ln.strip()
                if ln and not ln.startswith("#") and len(ln) >= 3:
                    terms.append(ln.lower())
    return sorted(set(terms), key=len, reverse=True)


def check_path(path):
    p = path.replace("\\", "/")
    for rx in BLOCKED_PATHS:
        if re.search(rx, p):
            return f"{path}: this kind of file must never be committed (matches {rx})"
    return None


PATTERN_EXEMPT = ("tools/leak_check.py", "tests/test_leak_check.py")


def check_text(path, line_no, text, terms):
    out = []
    low = text.lower()
    for t in terms:
        if t in low:
            out.append(f"{path}:{line_no}: contains one of YOUR denylist terms ({t[:1]}{'*' * (len(t) - 1)}) ")
            break
    if path in PATTERN_EXEMPT:      # these two files hold deliberately fake examples; your own denylist still applies to them
        return out
    m = PRIVATE_IP.search(text)
    if m:
        out.append(f"{path}:{line_no}: private network address {m.group(0)}")
    for m in EMAIL.finditer(text):
        if not any(a in m.group(0).lower() for a in ALLOWED_EMAILS):
            out.append(f"{path}:{line_no}: e-mail address {m.group(0)}")
    for m in URL.finditer(text):
        h = m.group(1).lower().rstrip(".")
        if not any(h == a or h.endswith("." + a) for a in ALLOWED_HOSTS):
            out.append(f"{path}:{line_no}: web address {h} is not on the allow list (tools/leak_check.py)")
    m = SECRET.search(text)
    if m and not any(k in m.group(1).lower() for k in SECRET_OK) and not re.search(r"[().\[\]]|^\w+\.\w+", m.group(1)):
        out.append(f"{path}:{line_no}: looks like a password or token is written here")
    return out


def scan_blob(path, text, terms):
    out = []
    for i, ln in enumerate(text.splitlines(), 1):
        out += check_text(path, i, ln, terms)
    return out


def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="ignore").stdout


def scan_staged(terms):
    out = []
    for path in git("diff", "--cached", "--name-only", "--diff-filter=ACMR").splitlines():
        bad = check_path(path)
        if bad:
            out.append(bad)
            continue
        if Path(path).suffix.lower() in TEXT_EXT:
            out += scan_blob(path, git("show", ":" + path), terms)
    return out


def scan_range(rng, terms):
    """Added lines of every commit in the range (history is scanned, so a leak that was 'fixed' in a later commit still counts)."""
    out, cur = [], None
    for ln in git("log", "-p", "--format=", "--no-color", "-U0", rng).splitlines():
        if ln.startswith("+++ b/"):
            cur = ln[6:]
            bad = check_path(cur)
            if bad and bad not in out:
                out.append(bad)
            continue
        if ln.startswith("+") and not ln.startswith("+++") and cur and Path(cur).suffix.lower() in TEXT_EXT:
            out += check_text(cur, 0, ln[1:], terms)
    return sorted(set(out))


def scan_tree(terms):
    out = []
    try:    # only what git could track: files that .gitignore already excludes (.env, site/, data/ ...) are not a risk
        listed = git("ls-files", "--cached", "--others", "--exclude-standard").splitlines()
        files = sorted(ROOT / x for x in listed if x)
    except Exception:
        files = []
    if not files:           # not a git folder: scan everything
        files = sorted(ROOT.rglob("*"))
    for f in files:
        rel = f.relative_to(ROOT)
        if not f.is_file() or any(part in SKIP_DIRS for part in rel.parts):
            continue
        if f.suffix.lower() in (".ico", ".png") or rel.as_posix() in ("tools/leak_check.py", "tests/test_leak_check.py"):
            continue
        bad = check_path(rel.as_posix())
        if bad:
            out.append(bad)
            continue
        if f.suffix.lower() in TEXT_EXT:
            out += scan_blob(rel.as_posix(), f.read_text(encoding="utf-8", errors="ignore"), terms)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--staged", action="store_true")
    g.add_argument("--range")
    g.add_argument("--tree", action="store_true")
    a = ap.parse_args(argv)
    terms = denylist()
    found = scan_staged(terms) if a.staged else scan_range(a.range, terms) if a.range else scan_tree(terms)
    if found:
        print("\nLEAK CHECK FAILED: this would put company or buyer information into the repository:\n", file=sys.stderr)
        for x in found[:40]:
            print("  -", x, file=sys.stderr)
        if len(found) > 40:
            print(f"  ... and {len(found) - 40} more", file=sys.stderr)
        print("\nRemove it (keep it in site/ instead), then try again. Nothing was committed or pushed.", file=sys.stderr)
        return 1
    if not terms and not a.tree:
        print("note: site/denylist.txt does not exist, so buyer and company names are NOT being checked. Create it (one name per line).", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
