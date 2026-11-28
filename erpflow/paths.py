"""Folder layout. Everything lives next to the code so the project can be cloned anywhere.

Tests call configure(tmp_path) to move the data folders; WEB (the GUI files) never moves.
"""
from pathlib import Path

CODE_ROOT = Path(__file__).resolve().parent.parent
WEB = CODE_ROOT / "webui"
MOCK_ERP = CODE_ROOT / "mock_erp"
ROOT = CODE_ROOT
INBOX_DIR = ""          # settings "inbox_dir": a folder of the person's choice (e.g. on the Desktop); "" = <project>/inbox


def _derive():
    global CONFIG, SITE, FORMATS, INBOX, QUEUE, ARCHIVE, DATA, CACHE, SHOTS, REQUESTS, CLAUDE_CWD, BROWSER_PROFILE
    CONFIG = ROOT / "config"
    SITE = ROOT / "site"                # EVERYTHING that belongs to this one company (ERP adapter, field list, masked terms, formats, notes): never committed
    FORMATS = SITE / "formats"          # approved buyer formats: they name buyers, so they stay on this PC and are never committed
    INBOX = Path(INBOX_DIR) if INBOX_DIR else ROOT / "inbox"   # PDFs dropped here: never committed
    QUEUE = ROOT / "queue"              # every dropped PDF is moved here into a folder named after its batch: never committed
    ARCHIVE = ROOT / "archive"          # finished batches whose PDFs were moved out of the queue folder: never committed
    DATA = ROOT / "data"                # database, caches, screenshots: never committed
    CACHE = DATA / "cache"
    SHOTS = DATA / "screenshots"
    REQUESTS = DATA / "claude_requests"
    CLAUDE_CWD = DATA / "claude_cwd"    # empty folder every claude call runs from, so no project files are loaded
    BROWSER_PROFILE = DATA / "browser_profile"


_derive()


def set_inbox(folder):
    """Use another folder as the inbox ('' = the default one inside the project)."""
    global INBOX_DIR, INBOX
    INBOX_DIR = str(folder or "")
    INBOX = Path(INBOX_DIR) if INBOX_DIR else ROOT / "inbox"


def ensure_dirs():
    for p in (CONFIG, SITE, FORMATS, INBOX, QUEUE, ARCHIVE, DATA, CACHE, SHOTS, REQUESTS, CLAUDE_CWD, BROWSER_PROFILE):
        p.mkdir(parents=True, exist_ok=True)


def configure(root):
    """Point every data folder at another root (used by tests)."""
    global ROOT
    ROOT = Path(root).resolve()
    global INBOX_DIR
    INBOX_DIR = ""
    _derive()
    ensure_dirs()
