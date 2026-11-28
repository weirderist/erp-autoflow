"""The repository may be public: nothing about buyers, the company or the ERP may be committable."""
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parent.parent / "tools"
sys.path.insert(0, str(TOOLS))
import leak_check as lc  # noqa: E402


def test_text_rules():
    t = ["buyerco"]
    assert lc.check_text("a.py", 1, "host = 'http://192.168.1.20/erp'", t)                    # private address
    assert lc.check_text("a.py", 1, "ship to BuyerCo Ltd", t)                                  # denylist term, any case
    assert lc.check_text("a.md", 1, "mail boss@somecompany.in", t)
    assert lc.check_text("a.md", 1, "see https://erp.somecompany.in/login", t)                # unknown web address
    assert lc.check_text("a.py", 1, "password = 'hunter22'", t)
    assert not lc.check_text("a.md", 1, "see https://github.com/x/y and http://127.0.0.1:8765/ and noreply@anthropic.com", t)
    assert not lc.check_text("a.js", 1, "erp: { password: pass.value }", t)                  # code, not a secret
    assert not lc.check_text("a.md", 1, "ERP_PASSWORD={env.ERP_PASSWORD}", t)
    for bad in (".env", "site/erp_adapter.json", "formats/acme.json", "data/queue.db", "inbox/po1.pdf", "x/y.pdf", "recordings/a.py"):
        assert lc.check_path(bad), bad
    for ok in (".env.example", "erpflow/engine.py", "config/settings.json", "tests/test_x.py"):
        assert not lc.check_path(ok), ok


def test_the_project_itself_is_clean():
    assert lc.scan_tree(lc.denylist()) == []


@pytest.mark.skipif(not shutil.which("git"), reason="git not installed")
def test_hooks_block_commit_and_push(tmp_path):
    repo = tmp_path / "r"
    (repo / "tools").mkdir(parents=True); (repo / "site").mkdir()
    shutil.copy(TOOLS / "leak_check.py", repo / "tools" / "leak_check.py")
    (repo / "site" / "denylist.txt").write_text("Zorro Textiles\n")

    def git(*a):
        return subprocess.run(["git", "-c", "user.email=a@example.com", "-c", "user.name=t", *a], cwd=repo, capture_output=True, text=True)

    def check(*a):
        return subprocess.run([sys.executable, "tools/leak_check.py", *a], cwd=repo, capture_output=True, text=True)
    git("init", "-q")
    (repo / "ok.py").write_text("print('hello')\n"); git("add", "ok.py")
    assert check("--staged").returncode == 0
    (repo / "notes.md").write_text("Order from Zorro Textiles\n"); (repo / "x.pdf").write_bytes(b"%PDF"); git("add", "-f", "notes.md", "x.pdf", "site/denylist.txt")
    r = check("--staged")
    assert r.returncode == 1 and "notes.md" in r.stderr and "x.pdf" in r.stderr and "site/denylist.txt" in r.stderr
    assert "Zorro" not in r.stderr                                                              # the term itself is not echoed
    # history counts: a leak removed in the next commit is still in the pushed history
    git("reset", "-q"); git("add", "ok.py"); git("commit", "-qm", "one")
    (repo / "cfg.txt").write_text("server 10.0.0.5\n"); git("add", "cfg.txt"); git("commit", "-qm", "two")
    (repo / "cfg.txt").write_text("server from .env\n"); git("add", "cfg.txt"); git("commit", "-qm", "three")
    r = check("--range", "HEAD~2..HEAD")
    assert r.returncode == 1 and "10.0.0.5" in r.stderr
    assert check("--range", "HEAD~1..HEAD").returncode == 0
