import json

from fastapi.testclient import TestClient

from erpflow import paths, settings
from erpflow.server import create_app
from test_batches import prep


def test_settings_roundtrip(root, tmp_path):
    eng = prep(root, [])
    c = TestClient(create_app(eng, start_threads=False))
    v = c.get("/api/settings").json()
    assert v["erp"]["password_set"] is False
    inbox = tmp_path.parent / (tmp_path.name + "_desk") / "ERP Inbox"      # outside the program folder, like a real Desktop folder
    r = c.post("/api/settings", json={"inbox_dir": str(inbox), "delay_s": 2.5, "batch_gap_seconds": 90,
                                      "erp": {"url": "http://erp.local", "user": "u1", "password": "s3cret"}})
    assert r.status_code == 200, r.text
    out = r.json()
    assert "s3cret" not in json.dumps(out) and out["erp"] == {"url": "http://erp.local", "user": "u1", "password_set": True}
    assert paths.INBOX == inbox and inbox.is_dir()                       # the inbox moved to the Desktop folder
    assert settings.load()["batch_gap_seconds"] == 90 and settings.load()["entry"]["delay_s"] == 2.5
    env = (paths.ROOT / ".env").read_text()
    assert "ERP_PASSWORD=s3cret" in env
    assert not (paths.CONFIG / "settings.json").exists() or "90" not in (paths.CONFIG / "settings.json").read_text()   # git-tracked file untouched
    # blank password keeps the saved one; bad values are refused
    c.post("/api/settings", json={"erp": {"user": "u2", "password": ""}})
    assert "ERP_PASSWORD=s3cret" in (paths.ROOT / ".env").read_text() and "ERP_USER=u2" in (paths.ROOT / ".env").read_text()
    assert c.post("/api/settings", json={"batch_gap_seconds": 1}).status_code == 400
    assert c.post("/api/settings", json={"inbox_dir": "relative/path"}).status_code == 400
    assert c.post("/api/settings", json={"inbox_dir": str(paths.QUEUE / "x")}).status_code == 400
    # a folder that would sweep up the program's own files or somebody's whole Documents is refused
    from pathlib import Path
    for bad in (paths.ROOT, paths.ROOT.parent, Path(paths.ROOT.anchor), Path.home(), Path.home() / "Documents", paths.QUEUE, paths.ARCHIVE, paths.SITE,
                paths.ROOT / "some_other_folder"):
        assert c.post("/api/settings", json={"inbox_dir": str(bad)}).status_code == 400, bad
    # a dropped PDF in the new inbox is picked up
    (inbox / "x.pdf").write_bytes(b"%PDF-1.4\n%%EOF\n")
    import os, time
    os.utime(inbox / "x.pdf", (time.time() - 10, time.time() - 10))
    assert eng.scan_inbox() >= 0
    assert not (inbox / "x.pdf").exists()


def test_shortcut_script_and_idle_exit(root, tmp_path):
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
    import make_shortcuts as ms_
    script = ms_.ps_script(r"D:\erp_autoflow", r"C:\Users\O'Neil\Desktop\ERP Inbox")
    assert "ERP Autoflow.vbs" in script and "ERP Inbox.lnk" in script and "O''Neil" in script       # quotes are escaped
    assert "Remove-Item" in ms_.ps_script("x", "y", remove=True)
    # the program quits when no window looks and nothing runs, and stays up while a batch is running
    import threading, time
    from erpflow import __main__ as m
    eng = prep(root, [])
    app = type("A", (), {"state": type("S", (), {"engine": eng})})()
    srv = type("Srv", (), {"should_exit": False})()
    eng.last_seen = time.time() - 100
    t = threading.Thread(target=m.watch_idle, args=(app, srv, 1, 0.05)); t.start(); t.join(5)
    assert srv.should_exit and not t.is_alive()
