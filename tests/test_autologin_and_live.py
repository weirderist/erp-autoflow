"""Automatic sign-in and its loop protection, live mode by default, and the live-review fixes. A fake ERP is served inside the test."""
import json
import logging
import os
import threading
import time
from urllib.parse import parse_qs

import pytest

from erpflow import paths, settings
from erpflow.erp import autologin
from erpflow.erp.base import Adapter, StructuralError
from erpflow.erp.dsl import PlaywrightAdapter, _walk_steps, adapter_problems
from test_audit_fixes import one_ready, the_file
from test_engine import make_engine

pw = pytest.importorskip("playwright.sync_api")

BASE = "http://erp.example.org"
MARKER = "zx9-made-up-marker"                  # invented here; the test searches logs and messages for it
LOGIN = ("<form method=post action='/DoLogin'><input type=text name=u><input type=password name=p>"
         "<button type=submit>Login</button></form>")


class FakeErp:
    """mode: ok (right password signs in) | wrong (shows an error) | stuck (the login page never changes)"""

    def __init__(self, mode="ok"):
        self.mode, self.session, self.posts, self.logins, self.typed = mode, False, 0, 0, []

    def __call__(self, route):
        req = route.request
        path = req.url.split("example.org", 1)[1].split("?")[0]
        if path == "/DoLogin":
            self.posts += 1
            self.typed.append(parse_qs(req.post_data or ""))
            if self.mode == "ok":
                self.session = True
                return self.page(route, "<script>location='/DefaultPage/DefaultPage'</script>")
            error = "<div class='validation-summary-errors'>The user name or password provided is incorrect.</div>" if self.mode == "wrong" else ""
            return self.page(route, error + LOGIN)
        if path == "/Login/LoginIndex":
            self.logins += 1
            return self.page(route, LOGIN)
        if path == "/DefaultPage/DefaultPage":
            return self.page(route, "<p>Sales Management</p>" if self.session else LOGIN)
        return self.page(route, "<p>an order form</p>")

    @staticmethod
    def page(route, body):
        route.fulfill(content_type="text/html", body=body)


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(autologin, "COOLDOWN_S", 0.2)
    monkeypatch.setattr(autologin, "RESULT_S", 2)
    monkeypatch.setenv("ERP_USER", "tester")
    monkeypatch.setenv("ERP_PASSWORD", MARKER)


@pytest.fixture
def erp(root, quick):
    a = PlaywrightAdapter()
    a.cfg["base_url"] = BASE
    a.cfg["login"] = {"url": "{base_url}/Login/LoginIndex", "logged_in": "text=Sales Management", "manual": True, "wait_s": 1}
    asked = []
    a.on_need_login = lambda on, why=None: asked.append((on, why))
    with pw.sync_playwright() as p:
        b = p.chromium.launch()
        a.page = b.new_page()
        a.page.set_default_timeout(1500)
        fake = FakeErp()
        a.page.route("http://*.example.org/**", fake)
        yield a, fake, asked
        b.close()


# ------------------------------------------------------------------ A. automatic sign-in
def test_login_succeeds_once_and_the_home_page_is_remembered(erp):
    a, fake, asked = erp
    a._login(fresh=True)
    assert fake.posts == 1 and fake.typed[0] == {"u": ["tester"], "p": [MARKER]} and not asked
    assert (paths.DATA / "erp_home.txt").read_text().endswith("/DefaultPage/DefaultPage")


def test_a_wrong_password_is_tried_once_and_never_again_until_it_is_changed(erp):
    a, fake, asked = erp
    fake.mode = "wrong"
    with pytest.raises(autologin.SignInStop, match="refused the saved user name or password") as e:
        a._login(fresh=True)
    assert fake.posts == 1 and e.value.stop_batch
    with pytest.raises(StructuralError, match="refused"):          # next time: straight to "sign in by hand", nothing is typed
        a._login(fresh=True)
    assert fake.posts == 1 and asked[0][0] is True and "refused" in asked[0][1]


def test_a_login_page_that_never_changes_gets_two_tries_then_asks_a_person(erp):
    a, fake, asked = erp
    fake.mode = "stuck"
    with pytest.raises(StructuralError, match="Automatic sign-in did not work. Sign in in the ERP window, then press Resume"):
        a._login(fresh=True)
    assert fake.posts == 2 and asked[0] == (True, autologin.MANUAL) and asked[-1] == (False, None)


def test_a_session_lost_twice_in_a_row_stops_everything(erp):
    a, fake, asked = erp
    a._login(fresh=True)

    def signed_out():
        fake.session = False
        a.page.goto(BASE + "/Order/Form")
    signed_out()
    a._login()                                                    # first loss: signs in again
    assert fake.posts == 2
    signed_out()
    with pytest.raises(autologin.SignInStop, match="keeps signing this account out"):
        a._login()
    assert fake.posts == 2                                        # not typed a third time


def test_when_already_signed_in_the_login_page_is_never_opened(erp):
    a, fake, asked = erp
    fake.session = True
    a.page.goto(BASE + "/DefaultPage/DefaultPage")
    a._login()
    a._login(fresh=True)
    assert fake.logins == 0 and fake.posts == 0


def test_at_most_six_automatic_sign_ins_an_hour(erp):
    a, fake, asked = erp
    autologin.save_state({"tries": [time.time() - 100] * autologin.PER_HOUR})
    with pytest.raises(StructuralError, match="already 6 automatic sign-ins"):
        a._login(fresh=True)
    assert fake.posts == 0


def test_nothing_is_typed_on_another_server_or_into_a_visible_box(erp):
    a, fake, asked = erp
    assert not autologin.on_login_page("http://evil.example.org/Login/LoginIndex", BASE + "/Login/LoginIndex")
    a.cfg["login"].update(user_selector="input[name=u]", password_selector="input[name=u]", button_selector="button")
    with pytest.raises(StructuralError):
        a._login(fresh=True)
    assert fake.posts == 0 and a.page.input_value("input[name=u]") == ""


def test_the_login_form_is_found_without_known_names(erp):
    a, fake, asked = erp
    a.page.set_content("<input type=search value=x><div><input name=zz><input type=password name=qq><input type=button value='Sign In'>"
                       "<a>help</a></div>")
    user, secret, button = autologin._fields(a.page, {})
    assert user.get_attribute("name") == "zz" and secret.get_attribute("name") == "qq" and button.get_attribute("value") == "Sign In"


def test_the_password_never_appears_in_errors_logs_or_state(erp, caplog):
    a, fake, asked = erp
    fake.mode = "wrong"
    caplog.set_level(logging.DEBUG)
    with pytest.raises(autologin.SignInStop) as e:
        a._login(fresh=True)
    a.page.set_content("<p>nothing here</p>")
    with pytest.raises(StructuralError) as typed:                 # a recorded step that types the password and fails
        a._steps([{"do": "fill", "selector": "#gone", "value": "{env.ERP_PASSWORD}"}], {}, {"rehearsal": False, "committed": False, "abort": None, "vars": {}})
    texts = [str(e.value), str(typed.value), caplog.text, autologin._file().read_text()] + [str(w) for _, w in asked]
    assert all(MARKER not in t for t in texts)


class StopsSigningIn(Adapter):
    def start(self):
        raise autologin.SignInStop(autologin.REFUSED)


def test_a_sign_in_stop_pauses_the_batch_with_plain_words_and_keeps_the_order_ready(root, monkeypatch):
    monkeypatch.setattr(time, "time", lambda t=time.time: t() + 5)
    monkeypatch.setenv("ERP_PASSWORD", MARKER)
    eng = one_ready(root)
    eng.adapter_factory = StopsSigningIn
    eng.enter_next()
    assert the_file(eng)["status"] == "ready" and eng.active_batch()["pause_reason"].startswith(autologin.REFUSED)
    assert all(MARKER not in x["msg"] for x in eng.db.all("SELECT msg FROM events"))


class LosesSession(Adapter):
    def enter(self, *a, **kw):
        raise autologin.SignInStop(autologin.KEEPS)


def test_a_session_stop_during_entry_pauses_even_when_pause_on_failure_is_off(root, monkeypatch):
    monkeypatch.setattr(time, "time", lambda t=time.time: t() + 5)
    eng = one_ready(root)
    settings.save_local({"entry": {"pause_on_failure": False}})
    eng.adapter_factory = LosesSession
    eng.enter_next()
    assert the_file(eng)["status"] == "ready" and eng.run_state() == "paused" and "keeps signing" in eng.active_batch()["pause_reason"]


# ------------------------------------------------------------------ B. live by default, one switch
def connected(base="http://127.0.0.1:{port}"):
    """A PC with a real browser adapter set up (pointing at the practice ERP)."""
    cfg = json.loads((paths.CONFIG / "erp_adapter.json").read_text(encoding="utf-8"))
    cfg["base_url"] = base
    (paths.CONFIG / "erp_adapter.json").write_text(json.dumps(cfg), encoding="utf-8")
    settings.save_local({"entry": {"adapter": "playwright"}})


def test_live_is_the_shipped_default():
    assert settings.DEFAULTS["entry"]["rehearsal"] is False
    assert json.loads((paths.CODE_ROOT / "config" / "settings.json").read_text())["entry"]["rehearsal"] is False


def test_the_first_start_switches_to_live_once_and_the_first_order_is_checked(root):
    connected()
    eng = make_engine(root)
    eng.set_rehearsal(True)                                       # how an existing PC is today
    eng.db.insert("batches", id="b1", created=1, status="paused", pause_reason="paused by a person")
    assert eng.switch_to_live_once() is True
    assert eng.rehearsal() is False and eng.db.kv_get("check_first_live") is True and eng.db.kv_get("live_verified") is None
    assert "SAVES" in eng.active_batch()["pause_reason"]
    assert any("LIVE mode" in x["msg"] for x in eng.db.all("SELECT msg FROM events"))
    eng.set_rehearsal(True)
    assert eng.switch_to_live_once() is False and eng.rehearsal() is True      # only once: the person's choice stands


def test_a_pc_without_an_erp_address_stays_in_practice_and_says_why(root, monkeypatch):
    monkeypatch.delenv("ERP_URL", raising=False)
    connected("{env.ERP_URL}")
    eng = make_engine(root)
    assert eng.switch_to_live_once() is False and eng.rehearsal() is True and eng.db.kv_get("mode_default_live_v1") is None
    from fastapi.testclient import TestClient
    from erpflow.server import create_app
    with TestClient(create_app(eng, start_threads=False)) as c:
        r = c.post("/api/mode", json={"rehearsal": False, "confirm": True})
        assert r.status_code == 400 and "address is missing" in r.json()["detail"] and eng.rehearsal() is True


def test_the_first_real_order_pauses_even_if_the_setting_is_off(root, monkeypatch):
    monkeypatch.setattr(time, "time", lambda t=time.time: t() + 5)
    eng = one_ready(root, (("a1.pdf", "acme", 1, 4, False), ("a2.pdf", "acme", 2, 4, False)))
    eng.db.kv_set("check_first_live", True)
    eng.enter_next()
    assert eng.run_state() == "paused" and "first real order" in eng.active_batch()["pause_reason"]
    assert sorted(r["status"] for r in eng.db.all("SELECT status FROM files")) == ["entered", "ready"]
    eng.batch_resume()
    eng.enter_next()
    assert eng.run_state() == "running"                           # asked once only


def test_switching_to_live_queues_practised_files_by_itself(root, monkeypatch):
    monkeypatch.setattr(time, "time", lambda t=time.time: t() + 5)
    from fastapi.testclient import TestClient
    from erpflow.server import create_app
    eng = one_ready(root)
    eng.set_rehearsal(True)
    eng.enter_next()
    assert the_file(eng)["status"] == "rehearsed"
    with TestClient(create_app(eng, start_threads=False)) as c:
        assert c.post("/api/mode", json={"rehearsal": False}).status_code == 400            # still needs the confirmation
        r = c.post("/api/mode", json={"rehearsal": False, "confirm": True})
    assert r.json() == {"rehearsal": False, "requeued": 1} and the_file(eng)["status"] == "ready"


def test_the_home_page_has_one_mode_button_and_says_the_mode(root):
    import uvicorn
    from erpflow.server import create_app
    from test_e2e_gui import free_port
    port = free_port()
    eng = make_engine(root)
    eng.set_rehearsal(True)
    srv = uvicorn.Server(uvicorn.Config(create_app(eng, start_threads=False), host="127.0.0.1", port=port, log_level="error"))
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    while not srv.started:
        time.sleep(0.05)
    try:
        with pw.sync_playwright() as p:
            b = p.chromium.launch()
            page = b.new_page()
            asked = []
            page.on("dialog", lambda d: (asked.append(d.message), d.accept()))
            page.goto(f"http://127.0.0.1:{port}/")
            home = page.locator("#tab-home")
            page.wait_for_selector("text=PRACTICE: nothing is saved")
            buttons = home.get_by_role("button").filter(has_text="Switch to")
            assert buttons.all_inner_texts() == ["Switch to LIVE (saves in the ERP)"] and "UPDATE WORKS" not in page.inner_text("body")
            buttons.click()
            page.wait_for_selector("text=LIVE: orders are saved in the ERP")
            assert len(asked) == 1 and eng.rehearsal() is False
            assert buttons.all_inner_texts() == ["Switch to practice run (does not save)"]
            buttons.click()
            page.wait_for_selector("text=PRACTICE: nothing is saved")
            assert len(asked) == 1 and eng.rehearsal() is True      # going back to practice asks nothing
            b.close()
    finally:
        srv.should_exit = True
        t.join(timeout=10)


# ------------------------------------------------------------------ C. live review
def test_every_example_setup_is_safe_for_practice_mode():
    for f in (paths.CODE_ROOT / "config" / "examples").glob("*.json"):
        cfg = json.loads(f.read_text(encoding="utf-8"))
        assert adapter_problems(cfg) == [], f.name
        for steps in (cfg.get("find_order"), (cfg.get("login") or {}).get("steps"), (cfg.get("readback") or {}).get("steps")):
            assert not any(s.get("commit") for s in _walk_steps(steps)), f.name
        for s in _walk_steps(cfg.get("entry")):                    # every Save-like click is marked, so practice stops before it
            if s.get("do") == "click" and s.get("selector") in ("#btnAdd", "#Add", "#Update"):
                assert s.get("commit") is True, (f.name, s)


def test_practice_never_agrees_to_a_save_question(erp):
    a, fake, asked = erp
    a.page.set_content("<button onclick=\"window.answer = confirm('Do you want to save the changes?')\">x</button>")
    for practice, answer in ((True, False), (False, True)):
        a._practice = practice
        a._steps([{"do": "click", "selector": "button"}], {}, {"rehearsal": practice, "committed": False, "abort": None, "vars": {}})
        assert a.page.evaluate("window.answer") is answer


def test_a_harmless_phrase_wins_over_a_danger_word_but_not_a_tiny_one(root):
    settings.save_local({"harmless_popups": ["no errors found", "e"]})
    a = PlaywrightAdapter()
    assert not a._stops("Check finished: No errors found.") and a._stops("Error 45")
    from fastapi.testclient import TestClient
    from erpflow.server import create_app
    with TestClient(create_app(make_engine(root), start_threads=False)) as c:
        assert c.post("/api/settings", json={"harmless_popups": "ok"}).status_code == 400
        assert c.post("/api/settings", json={"harmless_popups": "Saved with errors 0"}).json()["harmless_popups"] == ["Saved with errors 0"]


def test_an_unexpected_answer_is_kept_for_the_person(erp):
    a, fake, asked = erp
    a.page.set_content("<span id=AlertlabelFL>Please select shipment mode</span><button id=btnOkR onclick='AlertlabelFL.remove()'>OK</button>")
    a.odd_answers = []
    a._steps([{"do": "popup", "allow": ["saved"]}], {}, {"rehearsal": False, "committed": True, "abort": None, "vars": {}})
    assert a.odd_answers == ["Please select shipment mode"]


def test_a_size_listed_once_per_colour_is_added_up_only_for_multi_colour_orders(erp):
    a, fake, asked = erp
    a.page.set_content("<table><tbody id=t><tr><td>38</td><td><input value=10></td></tr><tr><td>38</td><td><input value=5></td></tr></tbody></table>")
    a.cfg["readback"] = {"steps": [], "lines": {"row_selector": "#t", "cells": {}, "sizes": {"selector": "tr", "name": "td:nth-child(1)",
                                                                                             "qty": "input", "qty_attr": "value"}}}
    assert a._readback({"lines": [{"colours": [{"name": "a"}, {"name": "b"}]}]})["lines"][0]["sizes"] == {"38": "15"}
    assert a._readback({"lines": [{"colours": [{"name": "a"}]}]})["lines"][0]["sizes"] == {"38": "5"}   # one colour: exact, as before


def test_screenshots_older_than_thirty_days_are_deleted(root):
    paths.SHOTS.mkdir(parents=True, exist_ok=True)
    old, new = paths.SHOTS / "old.png", paths.SHOTS / "new.png"
    old.write_bytes(b"x")
    new.write_bytes(b"x")
    os.utime(old, (time.time() - 40 * 86400,) * 2)
    make_engine(root)
    assert not old.exists() and new.exists()


def test_signed_out_after_a_save_nothing_is_typed_and_no_sign_in_happens(erp):
    a, fake, asked = erp
    a.page.goto(BASE + "/DefaultPage/DefaultPage")                # signed out in the middle of an order: the login form is showing
    st = {"rehearsal": False, "committed": True, "abort": None, "vars": {}}
    with pytest.raises(StructuralError):
        a._steps([{"do": "fill", "selector": "#txtShipDate", "value": "01/01/2030"}], {}, st)
    assert fake.posts == 0 and a.page.input_value("input[name=p]") == "" and st["committed"] is True
