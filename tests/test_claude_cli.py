"""run_claude() against a fake `claude` executable: checks flags, environment, usage logging and failure handling."""
import json
import os
import stat
import sys
import time

import pytest
from conftest import fixture_draft

import make_samples as ms
from erpflow import claude_cli, paths, pdfread, settings
from erpflow.db import DB

FAKE = r'''#!{py}
import json, os, sys
mode = os.environ.get("FAKE_CLAUDE_MODE", "ok")
log = os.environ["FAKE_CLAUDE_LOG"]
stdin = sys.stdin.read()
json.dump({{"argv": sys.argv[1:], "env_has_key": "ANTHROPIC_API_KEY" in os.environ, "env": {{k: v for k, v in os.environ.items() if k.startswith("CLAUDE_CODE")}},
          "cwd": os.getcwd(), "cwd_files": os.listdir(os.getcwd()), "stdin_len": len(stdin)}}, open(log, "w"))
usage = {{"input_tokens": 12, "output_tokens": 340, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 2100}}
if mode == "ok":
    print(json.dumps({{"type": "result", "is_error": False, "result": "", "structured_output": json.load(open(os.environ["FAKE_CLAUDE_REPLY"])), "usage": usage, "total_cost_usd": 0.03}}))
elif mode == "prose":
    print(json.dumps({{"type": "result", "is_error": False, "result": "Sure! Here is a recipe for you.", "usage": usage}}))
elif mode == "limit":
    print(json.dumps({{"type": "result", "is_error": True, "result": "Claude usage limit reached. Your limit will reset at 5pm."}})); sys.exit(1)
elif mode == "login":
    print(json.dumps({{"type": "result", "is_error": True, "result": "Not logged in. Please run /login"}})); sys.exit(1)
elif mode == "list":
    print(json.dumps([{{"type": "system"}}, {{"type": "result", "is_error": False, "structured_output": json.load(open(os.environ["FAKE_CLAUDE_REPLY"])), "usage": usage}}]))
'''


@pytest.fixture()
def fake(root, tmp_path, monkeypatch):
    b = tmp_path / "bin"
    b.mkdir()
    script = b / "fake_claude.py"
    script.write_text(FAKE.format(py=sys.executable))
    if os.name == "nt":                       # Windows cannot run a script without an extension: use a .cmd wrapper
        exe = b / "fake_claude.cmd"
        exe.write_text(f'@"{sys.executable}" "{script}" %*\r\n')
    else:
        exe = script
        exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    # the settings point at this exact file, so the REAL claude on PATH can never be called by a test
    settings.save_local({"claude": {"binary": str(exe)}})
    reply = tmp_path / "reply.json"
    reply.write_text(json.dumps(fixture_draft("acme").model_dump()))
    log = tmp_path / "log.json"
    monkeypatch.setenv("PATH", str(b) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(log))
    monkeypatch.setenv("FAKE_CLAUDE_REPLY", str(reply))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-should-never-reach-claude")
    return log


def doc():
    ms.build(paths.INBOX, [("a1.pdf", "acme", 1, 12, False)])
    return pdfread.read_pdf(paths.INBOX / "a1.pdf")


def test_call_flags_env_and_usage(root, fake):
    db = DB()
    system, prompt = claude_cli.build_request("new", doc())
    d = claude_cli.run_claude(db, system, prompt, proposal_id=7)
    assert d.buyer == "ACME Apparel"
    seen = json.loads(fake.read_text())
    a = seen["argv"]
    assert "-p" in a and a[a.index("--tools") + 1] == "" and "--strict-mcp-config" in a and "--no-session-persistence" in a
    assert a[a.index("--model") + 1] == "sonnet" and a[a.index("--effort") + 1] == "medium"
    assert "--json-schema" in a and json.loads(a[a.index("--json-schema") + 1])["type"] == "object"
    assert "--disable-slash-commands" in a and a[a.index("--output-format") + 1] == "json"
    assert seen["env_has_key"] is False                                   # the API key must never reach the child
    assert seen["env"]["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] == "1" and seen["env"]["CLAUDE_CODE_DISABLE_CLAUDE_MDS"] == "1"
    assert seen["cwd"].endswith("claude_cwd") and seen["cwd_files"] == ["no_mcp.json"]      # empty working folder
    assert seen["stdin_len"] > 1000                                       # the prompt goes through stdin, not the command line
    row = db.one("SELECT * FROM claude_calls")
    assert row["ok"] == 1 and row["output_tokens"] == 340 and row["cache_write"] == 2100 and row["proposal_id"] == 7
    u = claude_cli.usage_summary(db)
    assert u["calls_hour"] == 1 and u["input_tokens_24h"] == 2112 and u["installed"]


def test_hourly_cap(root, fake):
    db = DB()
    (paths.CONFIG / "settings.json").write_text(json.dumps({"claude": {"max_calls_per_hour": 2}}))
    s, p = claude_cli.build_request("new", doc())
    claude_cli.run_claude(db, s, p); claude_cli.run_claude(db, s, p)
    with pytest.raises(claude_cli.ClaudeCapped) as e:
        claude_cli.run_claude(db, s, p)
    assert e.value.retry_after > time.time() + 3000
    assert db.one("SELECT COUNT(*) n FROM claude_calls")["n"] == 2        # the refused call never started


def test_usage_limit_blocks_further_calls(root, fake, monkeypatch):
    db = DB()
    s, p = claude_cli.build_request("new", doc())
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "limit")
    with pytest.raises(claude_cli.ClaudeCapped):
        claude_cli.run_claude(db, s, p)
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "ok")
    with pytest.raises(claude_cli.ClaudeCapped):                          # still blocked, no process started
        claude_cli.run_claude(db, s, p)
    assert db.one("SELECT COUNT(*) n FROM claude_calls")["n"] == 1


def test_not_logged_in_and_prose(root, fake, monkeypatch):
    db = DB()
    s, p = claude_cli.build_request("new", doc())
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "login")
    with pytest.raises(claude_cli.ClaudeUnavailable):
        claude_cli.run_claude(db, s, p)
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "prose")
    with pytest.raises(claude_cli.BadReply):                              # prose never enters the pipeline
        claude_cli.run_claude(db, s, p)
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "list")
    assert claude_cli.run_claude(db, s, p).buyer == "ACME Apparel"        # message-list output shape is understood too


def test_missing_binary(root, monkeypatch):
    monkeypatch.setenv("PATH", "/nonexistent")
    with pytest.raises(claude_cli.ClaudeUnavailable):
        claude_cli.run_claude(DB(), "s", "p")
