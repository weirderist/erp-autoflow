"""Read and update the ERP login in .env (never committed). The password is never sent back to the browser."""
import os
import re

from . import atomic, paths

KEYS = ("ERP_URL", "ERP_USER", "ERP_PASSWORD")


def clean_address(addr):
    """The ERP address is only the server part: scheme, host and port. The program adds the page paths itself, so a path or a trailing slash
    typed here would produce pages that do not exist (for example the login page path repeated in front of every page)."""
    from urllib.parse import urlsplit
    a = str(addr or "").strip()
    if not a:
        return ""
    if "://" not in a:
        a = "http://" + a
    u = urlsplit(a)
    return f"{u.scheme}://{u.netloc}"


def _file():
    return paths.ROOT / ".env"


def read():
    out = {}
    f = _file()
    if f.exists():
        for ln in f.read_text(encoding="utf-8").splitlines():
            ln = ln.strip()
            if ln and not ln.startswith("#") and "=" in ln:
                k, v = ln.split("=", 1)
                out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def write(changes):
    """changes: {KEY: value}; only KEYS are accepted; a value of None is left alone. Other lines and comments are kept."""
    changes = {k: v for k, v in changes.items() if k in KEYS and v is not None}
    if "ERP_URL" in changes:
        changes["ERP_URL"] = clean_address(changes["ERP_URL"])
    for k, v in changes.items():
        if re.search(r"[\r\n]", v):
            raise ValueError(f"{k} must be a single line")
    f = _file()
    lines = f.read_text(encoding="utf-8").splitlines() if f.exists() else []
    seen = set()
    for i, ln in enumerate(lines):
        m = re.match(r"\s*([A-Z_]+)\s*=", ln)
        if m and m.group(1) in changes:
            lines[i] = f"{m.group(1)}={changes[m.group(1)]}"
            seen.add(m.group(1))
    for k, v in changes.items():
        if k not in seen:
            lines.append(f"{k}={v}")
    atomic.write_text(f, "\n".join(lines) + "\n")
    for k, v in changes.items():
        os.environ[k] = v            # the running program uses the new login at once


def summary():
    e = read()
    return {"url": e.get("ERP_URL", ""), "user": e.get("ERP_USER", ""), "password_set": bool(e.get("ERP_PASSWORD"))}
