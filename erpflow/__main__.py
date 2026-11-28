"""python -m erpflow  -> starts the local server and opens the app window (Edge/Chrome app mode, else the default browser).

Started from the desktop shortcut (pythonw, no black window) the program writes its messages to data/app.log, and it quits by itself
when its window has been closed for a while AND nothing is running: a batch that is running keeps the program alive.
"""
import argparse
import shutil
import socket
import subprocess
import sys
import threading
import time
import webbrowser

from . import paths, settings

IDLE_EXIT_S = 180            # window closed this long and no batch running -> quit


def _port_busy(port):
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) == 0


def _open_window(url):
    for name in ("msedge", "chrome", "google-chrome", "chromium"):
        exe = shutil.which(name)
        if exe:
            subprocess.Popen([exe, f"--app={url}", "--window-size=1366,880"])
            return
    for exe in (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe", r"C:\Program Files\Google\Chrome\Application\chrome.exe"):
        try:
            subprocess.Popen([exe, f"--app={url}", "--window-size=1366,880"])
            return
        except OSError:
            continue
    webbrowser.open(url)


def _log_to_file():
    """pythonw has no console: send print/uvicorn output to data/app.log (small: truncated when it grows past 2 MB)."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    paths.ensure_dirs()
    f = paths.DATA / "app.log"
    if f.exists() and f.stat().st_size > 2_000_000:
        f.write_text("", encoding="utf-8")
    h = open(f, "a", encoding="utf-8", buffering=1)
    sys.stdout = sys.stderr = h


def watch_idle(app, server, idle_exit_s=IDLE_EXIT_S, poll_s=5.0):
    """Stop the server when no window has asked for the status for idle_exit_s seconds and no batch is running."""
    eng = app.state.engine
    while not server.should_exit:
        time.sleep(poll_s)
        if eng.run_state() == "running" or eng.current:
            eng.last_seen = max(eng.last_seen, time.time() - idle_exit_s / 2)      # working: never quit
            continue
        if time.time() - eng.last_seen > idle_exit_s:
            print("window closed and nothing is running: quitting")
            server.should_exit = True
            return


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-window", action="store_true", help="do not open the app window")
    ap.add_argument("--keep-running", action="store_true", help="do not quit by itself when the window is closed")
    a = ap.parse_args()
    _log_to_file()
    paths.ensure_dirs()
    port = settings.load()["port"]
    url = f"http://127.0.0.1:{port}/"
    if _port_busy(port):                                   # already running: just show it
        print("ERP Autoflow is already running; opening it.")
        if not a.no_window:
            _open_window(url)
        return
    import uvicorn
    from .server import create_app
    if not a.no_window:
        threading.Timer(1.5, _open_window, args=(url,)).start()
    print(f"ERP Autoflow running at {url}")
    try:
        app = create_app()
    except Exception as e:                                   # e.g. data from a newer version: say so in a window, pythonw has no console
        msg = f"ERP Autoflow cannot start:\n\n{e}"
        print(msg)
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, msg, "ERP Autoflow", 0x10)
        except Exception:
            pass
        return
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    if not a.keep_running and not a.no_window:
        threading.Thread(target=watch_idle, args=(app, server), daemon=True).start()
    server.run()


if __name__ == "__main__":
    main()
