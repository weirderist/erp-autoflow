"""Claude's cap waits instead of asking a person; no console window flashes; the Open ERP buttons on Home."""
import os
import subprocess
import sys
import textwrap
import threading
import time
from types import SimpleNamespace

import pytest

from erpflow import __main__ as app_main
from erpflow import claude_cli, paths, updater, winquiet
from erpflow.engine import CHECKING, WINDOW_CLOSED
from erpflow.server import create_app
from test_autofix_and_window import prepared
from test_engine import drop, make_engine, settle

WINDOWS = os.name == "nt"


def wait_for(cond, seconds=10):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


@pytest.fixture
def clock(monkeypatch):
    now = {"add": 5.0}                                      # +5: dropped files count as "finished copying"
    monkeypatch.setattr(time, "time", lambda t=time.time: t() + now["add"])
    return now


# ------------------------------------------------------------------ 1. the hourly cap waits
@pytest.mark.parametrize("reset_in", [300, -10])            # -10: a reset time already past must not make the loop spin
def test_a_capped_file_waits_and_is_tried_again_by_itself(root, monkeypatch, clock, reset_in):
    calls = []

    def fixer(*a):
        calls.append(1)
        if len(calls) == 1:
            raise claude_cli.ClaudeCapped("hourly cap", time.time() + reset_in)
        return {"note": "", "fixes": []}
    eng = prepared(root, monkeypatch, fixer)

    def one():
        return eng.db.one("SELECT status, reason FROM files WHERE name='a2.pdf'")
    assert eng.process_autofix() is False                   # False = the prep loop sleeps
    assert one() == {"status": "new", "reason": CHECKING}
    assert eng.process_autofix() is False and len(calls) == 1
    clock["add"] += 400
    assert eng.process_autofix() is True and len(calls) == 2
    assert one()["status"] == "needs_review"                # Claude really tried and found nothing: now a person
    assert eng.process_autofix() is False and len(calls) == 2


def test_a_capped_new_format_request_does_not_spin(root, clock):
    drop([("a1.pdf", "acme", 1, 12, False)])
    calls = []

    def capped(*a, **k):
        calls.append(1)
        raise claude_cli.ClaudeCapped("hourly cap", time.time() - 10)
    eng = make_engine(root, capped)
    (paths.CONFIG / "settings.json").write_text('{"local_draft": false, "entry": {"adapter": "mock"}}')
    settle(eng)
    eng.set_run_state("running")
    assert eng.process_proposals() is True and eng.process_proposals() is False and len(calls) == 1
    clock["add"] += 120
    assert eng.process_proposals() is True and len(calls) == 2


# ------------------------------------------------------------------ 2. no console window
def test_every_process_the_program_starts_gets_no_window_unless_it_asks_for_its_own(monkeypatch, tmp_path):
    flags = []

    class FakePopen:
        def __init__(self, args, **kw):
            flags.append(kw.get("creationflags", 0))
            self.args, self.returncode = args, 0

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def communicate(self, input=None, timeout=None):
            return "", ""

        def poll(self):
            return 0
    monkeypatch.setattr(subprocess, "Popen", FakePopen)
    monkeypatch.setattr(winquiet, "os", SimpleNamespace(name="nt"))
    assert winquiet.install() is True and winquiet.install() is False
    updater._git(tmp_path, "status")                        # subprocess.run, as claude, git, pip and the self-check use it
    monkeypatch.setattr(app_main.shutil, "which", lambda n: "browser.exe")
    app_main._open_window("http://127.0.0.1/")
    assert flags == [winquiet.CREATE_NO_WINDOW] * 2
    del flags[:]
    for asked in (0x200, 0x08, 0x10, 0x10 | 0x200):         # new group / detached / own console (restart from start.bat)
        subprocess.Popen(["x"], creationflags=asked)
    assert flags == [0x200 | winquiet.CREATE_NO_WINDOW, 0x08, 0x10, 0x210]


def test_the_program_installs_it_before_anything_else(monkeypatch):
    class First(Exception):
        pass

    def install():
        raise First
    monkeypatch.setattr(sys, "argv", ["erpflow", "--no-window"])
    monkeypatch.setattr(app_main.winquiet, "install", install)
    with pytest.raises(First):
        app_main.main()


@pytest.mark.skipif(not WINDOWS, reason="real console windows exist only on Windows")
def test_on_windows_children_really_get_no_console_window_also_the_playwright_way():
    script = textwrap.dedent('''
        import asyncio, subprocess, sys
        from erpflow import winquiet
        winquiet.install()
        code = "import ctypes; print(ctypes.windll.kernel32.GetConsoleWindow())"
        print(subprocess.run([sys.executable, "-c", code], capture_output=True, text=True).stdout.strip())
        async def main():                      # how playwright starts its driver: asyncio, with a STARTUPINFO
            p = await asyncio.create_subprocess_exec(sys.executable, "-c", code, stdout=asyncio.subprocess.PIPE,
                                                     startupinfo=subprocess.STARTUPINFO())
            print((await p.communicate())[0].decode().strip())
        asyncio.run(main())
    ''')
    r = subprocess.run([sys.executable, "-c", script], cwd=paths.CODE_ROOT, capture_output=True, text=True, timeout=60)
    assert r.stdout.split() == ["0", "0"], r.stderr


@pytest.mark.skipif(not WINDOWS, reason="restart.bat is Windows")
def test_the_restart_after_an_update_really_starts_restart_bat_hidden(root, tmp_path, monkeypatch):
    code = tmp_path / "program folder"                      # a space in the path, like many real ones
    code.mkdir()
    (code / "restart.bat").write_text('@echo off\necho %~1> "%~dp0ran.txt"\n')
    eng = make_engine(root)
    app = create_app(eng, start_threads=False)
    monkeypatch.setattr(paths, "CODE_ROOT", code)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "pythonw.exe"))
    exits = []
    monkeypatch.setattr(os, "_exit", exits.append)
    app.state.restart()
    assert exits == [0]
    ran = code / "ran.txt"
    assert wait_for(lambda: ran.exists() and ran.read_text().strip() == "quiet")


def test_a_hidden_restart_never_waits_for_a_key_press():
    assert 'if /i not "%~1"=="quiet" pause' in (paths.CODE_ROOT / "restart.bat").read_text()


# ------------------------------------------------------------------ 3. Open ERP
def test_open_erp_works_with_no_batch_and_the_window_stays_open(root):
    from fastapi.testclient import TestClient
    eng = make_engine(root)
    with TestClient(create_app(eng, start_threads=False)) as c:
        assert c.get("/api/status").json()["run_state"] == "idle"
        assert c.post("/api/erp/open").status_code == 200
        t = threading.Thread(target=eng._entry_loop)
        eng.threads.append(t)
        t.start()
        try:
            assert wait_for(lambda: eng.erp_window)
            time.sleep(1.5)                                 # one idle round later it is still open
            assert eng.adapter is not None
        finally:
            eng.shutdown()


@pytest.mark.parametrize("status, reason, offered", [
    ("paused", WINDOW_CLOSED + ". Nothing was saved.", True),
    ("paused", "paused by a person", False),
    ("paused", "The ERP could not be opened, nothing was typed.", False),
    ("paused", "the program was restarted", False),
    ("stopped", WINDOW_CLOSED, False),
    ("running", WINDOW_CLOSED, False),
])
def test_continue_is_offered_only_after_the_window_was_closed(root, status, reason, offered):
    eng = make_engine(root)
    eng.db.insert("batches", id="b1", created=1, status=status, pause_reason=reason)
    assert eng.status()["erp_closed_pause"] is offered


def test_the_home_page_shows_the_right_erp_buttons(root):
    pw = pytest.importorskip("playwright.sync_api")
    import uvicorn
    from test_e2e_gui import free_port
    port = free_port()
    eng = make_engine(root)
    srv = uvicorn.Server(uvicorn.Config(create_app(eng, start_threads=False), host="127.0.0.1", port=port, log_level="error"))
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    assert wait_for(lambda: srv.started)
    try:
        with pw.sync_playwright() as p:
            b = p.chromium.launch()
            page = b.new_page()
            page.goto(f"http://127.0.0.1:{port}/")
            home = page.locator("#tab-home")
            opened = home.get_by_role("button", name="Open ERP", exact=True)
            cont = home.get_by_role("button", name="Open ERP and continue")
            opened.click()
            assert wait_for(lambda: eng.open_requested) and cont.count() == 0
            eng.db.insert("batches", id="2026-01-01_10-00-00", created=1, status="paused", pause_reason=WINDOW_CLOSED + ". Nothing was saved.")
            cont.wait_for(timeout=10000)
            eng.db.update("batches", "2026-01-01_10-00-00", pause_reason="paused by a person")
            cont.wait_for(state="detached", timeout=10000)
            assert opened.count() == 1
            b.close()
    finally:
        srv.should_exit = True
        t.join(timeout=10)


def test_restart_reloads_only_when_the_new_program_answers(root):
    pw = pytest.importorskip("playwright.sync_api")
    import uvicorn
    from test_e2e_gui import free_port
    port = free_port()
    eng = make_engine(root)
    srv = uvicorn.Server(uvicorn.Config(create_app(eng, start_threads=False), host="127.0.0.1", port=port, log_level="error"))
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    assert wait_for(lambda: srv.started)
    try:
        with pw.sync_playwright() as p:
            b = p.chromium.launch()
            page = b.new_page()
            page.route("**/api/restart", lambda r: r.fulfill(content_type="application/json", body="{}"))
            page.on("dialog", lambda d: d.accept())
            page.goto(f"http://127.0.0.1:{port}/")
            page.wait_for_selector("text=Restart program")
            page.evaluate("window.oldPage = true")
            page.locator("#tab-home").get_by_role("button", name="Restart program").click()
            page.wait_for_timeout(4500)                      # the old program still answers: no reload yet
            assert page.evaluate("window.oldPage === true") and "comes back by itself" in page.inner_text("body")
            eng.boot += 1                                    # the new program answers
            page.wait_for_selector("#tab-home", timeout=10000)
            assert page.evaluate("window.oldPage === undefined")
            b.close()
    finally:
        srv.should_exit = True
        t.join(timeout=10)
