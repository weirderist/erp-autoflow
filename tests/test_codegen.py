"""tools/steps_from_codegen.py: a recording made by `playwright codegen` becomes steps that really drive the (mock) ERP."""
import json
import shutil
import socket
import sys
import threading
import time
import urllib.request

import pytest
import uvicorn

import make_samples as ms
from conftest import CODE
from erpflow import paths, settings
from erpflow.server import create_app
from test_batches import approve_all, prep

sys.path.insert(0, str(CODE / "tools"))
import steps_from_codegen as sfc  # noqa: E402


def test_translation_rules():
    rec = '''
page.goto("http://erp.local/app/login")
page.get_by_label("User name").fill("boss")
page.get_by_label("Password").fill("secret")
page.get_by_role("button", name="Log in").click()
page.get_by_role("row", name="PO-77 StyleAdd View").get_by_role("button", name="StyleAdd").click()
page.locator("#qty").fill("12")
page.locator("#qty").press("Tab")
page.once("dialog", lambda dialog: dialog.accept())
page.get_by_text("Save").click()
page.wait_for_timeout(500)
with page.expect_popup() as p1:
    page.get_by_text("Help").click()
'''
    c = sfc.convert(rec, {"PO-77": "{po_number}"})
    st = c.steps
    assert st[0] == {"do": "goto", "url": "{base_url}/app/login"}
    assert st[1]["value"] == "{env.ERP_USER}" and st[2]["value"] == "{env.ERP_PASSWORD}"
    assert st[4]["selector"] == 'role=row[name="{po_number} StyleAdd View"i] >> role=button[name="StyleAdd"i]'
    assert st[5] == {"do": "fill", "selector": "#qty", "value": "12", "then_press": "Tab"}      # fill + press merge
    assert st[6] == {"do": "dialog", "action": "accept"}
    assert st[8] == {"do": "sleep", "ms": 500}
    assert any("pop-up" in w for w in c.warnings)                                                   # not translated, but reported
    wrapped = c.wrap([("sizes", 6, 6), ("lines", 5, 7)])
    assert wrapped[4]["do"] == "for_each" and wrapped[4]["over"] == "lines"
    assert wrapped[4]["steps"][1]["over"] == "sizes"


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(time, "time", lambda t=time.time: t() + 5)


def test_recording_drives_mock_erp(root):
    pytest.importorskip("playwright.sync_api")
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    cfg = json.loads((paths.CONFIG / "settings.json").read_text())
    cfg.update(port=port, entry={"adapter": "playwright", "rehearsal": False, "delay_s": 0, "headless": True, "pause_after_first_live": False, "browser_channel": "", "step_timeout_ms": 6000})
    (paths.CONFIG / "settings.json").write_text(json.dumps(cfg)); settings._cache.update(mtime=None, value=None, root=None)
    truth = ms.build(paths.INBOX, [("a1.pdf", "acme", 1, 3, False), ("a2.pdf", "acme", 2, 3, False)])
    po1, ln = truth["a1.pdf"]["head"]["po_number"], truth["a1.pdf"]["lines"][0]
    size1 = list(ln["sizes"])[0] if isinstance(ln["sizes"], dict) else ln["sizes"][0]["name"]
    # what a person's recording of ONE style with ONE size looks like
    base = f"http://127.0.0.1:{port}/mock-erp2"
    rec = f'''
page.goto("{base}/")
page.get_by_role("button", name="STYLE").click()
page.get_by_role("button", name="LIST").click()
page.get_by_role("row", name="{po1} StyleAdd View").get_by_role("button", name="StyleAdd").click()
page.get_by_label("Style").fill("{ln['style']}")
page.locator(".sz:has(label:text-is(\\"{size1}\\")) input").fill("{ln['sizes'][size1] if isinstance(ln['sizes'], dict) else ln['sizes'][0]['qty']}")
page.locator(".sz:has(label:text-is(\\"{size1}\\")) input").press("Tab")
page.get_by_role("button", name="Save").click()
page.get_by_role("button", name="OK").click()
'''
    maps = {po1: "{po_number}", ln["style"]: "{style}"}
    c = sfc.convert(rec, maps, base)
    assert all("stays a fixed text" in w or "looks like the Save button" in w for w in c.warnings), c.warnings   # the quantity is replaced by hand below
    assert any(st.get("commit") for st in c.steps)                                                          # the Save click is found by the converter itself
    idx = {i: s for i, s in enumerate(c.steps, 1)}
    qty_step = next(i for i, s in idx.items() if s.get("then_press") == "Tab")
    st = c.steps
    st[qty_step - 1]["selector"] = '.sz:has(label:text-is("{size_name}")) input'
    st[qty_step - 1]["value"] = "{size_qty}"
    save = next(i for i, s in idx.items() if s.get("selector", "").endswith('[name="Save"i]'))
    st[save - 1]["commit"] = True
    first_click = next(i for i, s in idx.items() if "StyleAdd" in s.get("selector", ""))
    wrapped = c.wrap([("sizes", qty_step, qty_step), ("lines", first_click, len(st))])
    st[:] = wrapped
    adapter = {"base_url": f"http://127.0.0.1:{port}/mock-erp2", "login": None, "open_new": wrapped[:3], "entry": wrapped[3:]}
    adapter["entry"] = [wrapped[-1]]
    adapter["open_new"] = wrapped[:-1] + [{"do": "expect_row", "text": "{po_number}"}]
    adapter["readback"] = json.loads((CODE / "config" / "examples" / "multiscreen_like.json").read_text())["readback"]
    (paths.CONFIG / "erp_adapter.json").write_text(json.dumps(adapter))
    eng = prep(root, [])
    eng.scan_inbox()
    while eng.analyze_pending(5):
        pass
    srv = uvicorn.Server(uvicorn.Config(create_app(eng, start_threads=False), host="127.0.0.1", port=port, log_level="error"))
    th = threading.Thread(target=srv.run, daemon=True); th.start()
    while not srv.started:
        time.sleep(0.05)
    try:
        for n in ("a1.pdf",):
            body = json.dumps({"no": truth[n]["head"]["po_number"], "prefill": False}).encode()
            urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{port}/mock-erp2/api/orders", body, {"Content-Type": "application/json"}))
        approve_all(eng)
        for _ in range(6):
            eng.enter_next()
        eng._drop_adapter()
        rows = {r["name"]: r["status"] for r in eng.db.all("SELECT name, status FROM files")}
        assert rows["a1.pdf"] == "entered", (rows, eng.db.all("SELECT name, status, reason FROM files"))
        recs = json.loads((paths.DATA / "mock_erp2.json").read_text())["styles"]
        mine = [r for r in recs if r["order"] == po1]
        assert [r["style"] for r in mine] == [L["style"] for L in truth["a1.pdf"]["lines"]]
    finally:
        srv.should_exit = True; th.join(timeout=10); eng._drop_adapter()
