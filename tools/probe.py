"""Fact-finder for the target PC. Standard library only, so it runs BEFORE setup.bat. Run:  python tools\\probe.py
Writes probe_report.md next to it. The report holds only software versions and hardware facts: no file names, no PDF content,
no passwords. Paste it (or the whole file) into the Claude chat."""
import ctypes
import glob
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

out = []


def sec(t):
    out.append(f"\n## {t}")


def run(cmd, timeout=25):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, shell=isinstance(cmd, str), encoding="utf-8", errors="replace")
        return (r.stdout + r.stderr).strip()
    except Exception as e:
        return f"(failed: {type(e).__name__}: {e})"


sec("System")
out.append(f"- OS: {platform.platform()}  machine: {platform.machine()}")
out.append(f"- CPU: {platform.processor()}  logical cores: {os.cpu_count()}")
try:
    class MS(ctypes.Structure):
        _fields_ = [("l", ctypes.c_ulong), ("m", ctypes.c_ulong), ("tp", ctypes.c_ulonglong), ("ap", ctypes.c_ulonglong), ("tpf", ctypes.c_ulonglong),
                    ("apf", ctypes.c_ulonglong), ("tv", ctypes.c_ulonglong), ("av", ctypes.c_ulonglong), ("ae", ctypes.c_ulonglong)]
    ms = MS(); ms.l = ctypes.sizeof(MS); ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms))
    out.append(f"- RAM: {ms.tp / 2**30:.1f} GB total, {ms.ap / 2**30:.1f} GB free")
except Exception:
    out.append("- RAM: (not readable)")
for d in ("C:\\", "D:\\"):
    if os.path.exists(d):
        u = shutil.disk_usage(d)
        out.append(f"- Disk {d} free: {u.free / 2**30:.0f} GB of {u.total / 2**30:.0f} GB")
out.append(f"- Display: {run('wmic path win32_videocontroller get name,currentverticalresolution,currenthorizontalresolution') if os.name == 'nt' else ''}".replace("\n", " | "))

sec("Python")
out.append(f"- this interpreter: {sys.version.split()[0]} at {sys.executable}")
for c in ("py -0p", "python --version", "pip --version"):
    out.append(f"- `{c}`: {run(c)[:300]}")

sec("Tools")
for name, cmd in (("git", "git --version"), ("tesseract", "tesseract --version"), ("node", "node --version")):
    out.append(f"- {name}: path={shutil.which(name)}  version={run(cmd).splitlines()[0] if shutil.which(name) else 'NOT FOUND'}")
t = shutil.which("tesseract")
if t:
    out.append(f"- tesseract languages: {' '.join(run('tesseract --list-langs').split()[4:])}")

sec("Claude Code")
cl = shutil.which("claude")
out.append(f"- path: {cl}")
if cl:
    out.append(f"- version: {run([cl, '--version'])}")
    out.append(f"- all copies on PATH: {run('where claude') if os.name == 'nt' else ''}".replace("\n", " | "))
    h = run([cl, "--help"])
    for flag in ("--tools", "--strict-mcp-config", "--no-session-persistence", "--json-schema", "--effort", "--model", "--max-turns",
                 "--disable-slash-commands", "--output-format", "--system-prompt", "--bare", "--setting-sources", "--max-budget-usd"):
        out.append(f"  - {flag}: {'present' if flag in h else 'MISSING'}")
    out.append("- login/plan (claude auth status): " + run([cl, "auth", "status"])[:400])
    out.append("- ANTHROPIC_API_KEY set in environment: " + str("ANTHROPIC_API_KEY" in os.environ) + "; ANTHROPIC_AUTH_TOKEN: " + str("ANTHROPIC_AUTH_TOKEN" in os.environ))
else:
    out.append("- claude is not on PATH")

sec("Browsers")
pf = [os.environ.get("ProgramFiles", ""), os.environ.get("ProgramFiles(x86)", ""), os.environ.get("LOCALAPPDATA", "")]
for name, rel in (("Edge", r"Microsoft\Edge\Application\msedge.exe"), ("Chrome", r"Google\Chrome\Application\chrome.exe")):
    hit = [os.path.join(p, rel) for p in pf if p and os.path.exists(os.path.join(p, rel))]
    out.append(f"- {name}: {hit[0] if hit else 'not found'}")

sec("Network (names only; nothing is sent)")
out.append("- HTTPS proxy env: " + str({k: bool(os.environ.get(k)) for k in ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy")}))
out.append("- pip index reachable: " + run([sys.executable, "-m", "pip", "download", "--no-deps", "-d", os.devnull, "regex", "--quiet"], 40)[:120].replace("\n", " "))

sec("Folder (only the count and total size of PDFs, if a path is given as argument)")
if len(sys.argv) > 1:
    p = Path(sys.argv[1])
    pdfs = [f for f in p.rglob("*") if f.suffix.lower() == ".pdf"]
    out.append(f"- {len(pdfs)} PDF files, {sum(f.stat().st_size for f in pdfs) / 2**20:.0f} MB, largest {max((f.stat().st_size for f in pdfs), default=0) / 2**20:.1f} MB")
else:
    out.append("- no folder given. Run: python tools\\probe.py C:\\path\\to\\pdfs")

rep = Path(__file__).with_name("probe_report.md")
rep.write_text("# Probe report\n" + "\n".join(out) + "\n", encoding="utf-8")
print("\n".join(out)); print(f"\nSaved: {rep}")
