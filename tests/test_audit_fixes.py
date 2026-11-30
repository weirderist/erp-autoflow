"""One test per bug found in the audit: duplicate-entry protection, the closed ERP window, multi-colour refusals, what Claude is shown,
dead ends on the screen, and removing / deleting buyer formats."""
import json
import sys
import threading
import time

import pytest

import make_samples as ms
from erpflow import autofix, claude_cli, learn, mapping, paths, pdfread, recipe, updater
from erpflow.engine import CHECKING, WINDOW_CLOSED, _same_line
from erpflow.erp import BrowserClosed, OrderNotFound, StructuralError
from erpflow.erp.base import Adapter
from test_engine import StubClaude, drop, make_engine, settle


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(time, "time", lambda t=time.time: t() + 5)


def one_ready(root, files=(("a1.pdf", "acme", 1, 4, False),)):
    """An engine with an approved format, a running batch and the file(s) ready to be entered live."""
    ms.build(paths.INBOX, list(files))
    eng = make_engine(root)
    settle(eng)
    eng.set_run_state("running")
    while eng.process_proposals():
        pass
    for p in eng.db.all("SELECT * FROM proposals WHERE status='awaiting_approval'"):
        eng.approve_proposal(p["id"], "a", "ACME Apparel")
    settle(eng)
    eng.db.run("UPDATE files SET status='ready', reason=NULL")
    eng.set_rehearsal(False)
    return eng


def the_file(eng):
    return eng.db.one("SELECT * FROM files ORDER BY id LIMIT 1")


# ------------------------------------------------------------------ an ERP that shows only sizes (the real one) never gets a line twice
LINE = {"style": "S1", "sizes": {"36": 10, "38": 20}}


def test_equal_sizes_are_the_same_line_when_the_erp_shows_nothing_else():
    assert _same_line(LINE, {"sizes": {"36": "10", "38": "20"}})
    assert not _same_line(LINE, {"sizes": {"36": "10", "38": "21"}}) and not _same_line(LINE, {"sizes": {}})


class SizesOnly(Adapter):
    staged = True

    def __init__(self, sizes):
        self.sizes, self.entered = sizes, []

    def find_order(self, values):
        return {"found": True, "order_ref": "ASH-1"}

    def peek(self, values, known=None):
        return {"lines": [{"sizes": self.sizes}]}

    def enter(self, *a, **kw):
        self.entered.append(kw)
        raise StructuralError("stop here")


@pytest.mark.parametrize("shown", [{"36": "999"}, {}])
def test_a_line_that_cannot_be_told_apart_goes_to_a_person_not_into_the_erp_again(root, shown):
    eng = one_ready(root)
    fid = the_file(eng)["id"]
    eng._line_hook(fid)("intent", 1, "style")
    ad = SizesOnly(shown)
    eng.adapter_factory = lambda: ad
    eng.enter_next()
    f = the_file(eng)
    assert f["status"] == "needs_review" and "Skip this file" in f["reason"] and not ad.entered


# ------------------------------------------------------------------ the ERP window
class NotSignedIn(Adapter):
    def start(self):
        raise StructuralError("the ERP is not signed in")


def test_an_erp_that_cannot_be_opened_pauses_and_keeps_the_order_ready(root):
    eng = one_ready(root)
    eng.adapter_factory = NotSignedIn
    eng.enter_next()
    assert the_file(eng)["status"] == "ready" and eng.run_state() == "paused" and eng.adapter is None
    assert "Open ERP" in eng.active_batch()["pause_reason"]


class ClosedWhileLooking(Adapter):
    staged = True

    def find_order(self, values):
        raise BrowserClosed("the ERP window was closed")


def test_closing_the_window_while_the_order_is_looked_up_is_no_error(root):
    eng = one_ready(root)
    eng.adapter_factory = ClosedWhileLooking
    before = eng.db.one("SELECT COUNT(*) n FROM events WHERE level='error'")["n"]
    eng.enter_next()
    assert the_file(eng)["status"] == "ready" and eng.active_batch()["pause_reason"].startswith(WINDOW_CLOSED) and eng.last_error is None
    assert eng.db.one("SELECT COUNT(*) n FROM events WHERE level='error'")["n"] == before


def test_a_closed_page_is_noticed_between_orders(root):
    pw = pytest.importorskip("playwright.sync_api")
    from erpflow.erp.dsl import PlaywrightAdapter
    a = PlaywrightAdapter()
    with pw.sync_playwright() as p:
        b = p.chromium.launch()
        a.ctx = b.new_context()
        a.page = a.ctx.new_page()
        assert a.alive()
        a.page.close()
        assert not a.alive()
        b.close()


# ------------------------------------------------------------------ multi-colour orders refuse, they never crash
CFG = {"brands": {"w": {"match": ["witt"], "code": "W", "buyer": "B"}}, "defaults": {}, "derive": {}}


def colour(name="Black", **kw):
    return {"style": "S1", "colour": name, "sizes": {"36": 10}, "qty": 10, "unit_price": 2.0, **kw}


@pytest.mark.parametrize("header, lines, words", [
    ({"ship_date": "2026-02-30"}, [colour()], "could not be understood"),
    ({}, [colour(sizes={"36": 10.5}, qty=10)], "whole number"),
    ({}, [colour(), colour("")], "no colour name"),
    ({}, [colour(description="Shirt"), colour("Blue", description="Dress")], "different description"),
    ({}, [colour(unit_price=0)], "zero or less"),
])
def test_a_doubtful_colour_order_is_refused(root, header, lines, words):
    with pytest.raises(mapping.MappingError, match=words):
        mapping.apply({"po_number": "1", "brand_text": "witt", **header}, lines, CFG)


# ------------------------------------------------------------------ Claude: digits hidden, the real value is read by this PC
def test_claude_is_shown_no_digit_and_the_pc_reads_the_value_where_it_points(root):
    ms.build(paths.INBOX, [("a1.pdf", "acme", 1, 4, False)])
    doc = pdfread.read_pdf(paths.INBOX / "a1.pdf")
    line, word = next((L, w) for L in doc.pages[0].lines for w in L.words if sum(c.isdigit() for c in w.t) >= 4)
    ex = {"header": {"po_number": word.t}, "lines": [{"qty": 7319}]}
    prompt = autofix.prompt_for(doc, ex, ["line 1 Quantity: 7319 is wrong, see " + word.t])
    assert word.t not in prompt and "7319" not in prompt and "line 1 Quantity" in prompt
    shown = "".join("9" if c.isdigit() else c for c in word.t)
    fix = {"where": "header", "field": "po_number", "value": shown, "x": round(word.x0, 2), "y": round(line.cy, 3)}
    good, bad = autofix.verified(doc, ex, [fix])
    assert [g["value"] for g in good] == [word.t] and not bad
    good, bad = autofix.verified(doc, ex, [{**fix, "y": fix["y"] + 0.5}])           # nothing like that there: refused
    assert not good and bad


def test_the_learning_request_hides_digits(root):
    rows = [{"value": "3 Pack", "evidence": "art 4012345678 3 er packung"}]
    assert "4012345678" not in learn.build_prompt("unit_label", rows, [])


def test_a_usage_limit_makes_the_file_wait_instead_of_asking_a_person(root):
    eng = one_ready(root)
    fid = the_file(eng)["id"]
    ex = the_file(eng)["extracted_json"]
    eng.db.set_file(fid, "new", reason=CHECKING, extracted_json=ex, problems_json="[]")

    def capped(*a):
        raise claude_cli.ClaudeCapped("limit", time.time() + 600)
    eng.fixer = capped
    assert eng.process_autofix() is False and the_file(eng)["reason"] == CHECKING and eng.process_autofix() is False


def test_the_screen_is_never_blocked_while_claude_writes_a_format_and_a_decision_made_meanwhile_stands(root):
    drop([("a1.pdf", "acme", 1, 12, False)])
    free = []

    class Slow(StubClaude):
        def __call__(self, db, *a, **kw):
            def try_lock():
                got = eng.work.acquire(timeout=2)
                free.append(got)
                if got:
                    eng.work.release()
            t = threading.Thread(target=try_lock)
            t.start()
            t.join()
            eng.reject_proposal(kw["proposal_id"])             # the person chose "enter it by hand" meanwhile
            return super().__call__(db, *a, **kw)
    eng = make_engine(root, Slow())
    settle(eng)
    eng.set_run_state("running")
    eng.process_proposals()
    assert free == [True] and eng.db.one("SELECT status FROM proposals")["status"] == "rejected"


def test_approving_never_waits_for_claude_to_learn(root, monkeypatch):
    eng = one_ready(root)
    fid = the_file(eng)["id"]
    eng.db.set_file(fid, "needs_review")
    calls = []
    monkeypatch.setattr(learn, "mine", lambda db: calls.append(1) or 0)
    assert eng.review_file(fid, "approve", override=True) == [] and not calls
    assert eng.mine_rules() is True and calls == [1] and eng.mine_rules() is False


# ------------------------------------------------------------------ no dead ends
def test_skipping_the_order_to_be_typed_by_hand_passes_the_job_to_the_next(root):
    drop([("a1.pdf", "acme", 1, 12, False), ("a2.pdf", "acme", 2, 45, False)])
    eng = make_engine(root, StubClaude())
    settle(eng)
    (p,) = eng.db.all("SELECT * FROM proposals")
    eng.reject_proposal(p["id"])
    first = eng.db.one("SELECT id FROM files WHERE status='needs_review'")["id"]
    eng.review_file(first, "skip")
    other = eng.db.one("SELECT * FROM files WHERE id<>?", (first,))
    assert other["status"] == "needs_review" and json.loads(other["extracted_json"])["manual"]


def test_a_study_is_not_cancelled_when_files_are_read_again(root):
    eng = make_engine(root, StubClaude())
    pid = eng.db.insert("proposals", cluster_id=1, kind="study", status="waiting", sample_file_id=1, agents_needed=1)
    eng.reanalyze_waiting()
    assert eng.db.one("SELECT status FROM proposals WHERE id=?", (pid,))["status"] == "waiting"


def test_try_claude_again(root):
    eng = make_engine(root, StubClaude())
    pid = eng.db.insert("proposals", cluster_id=1, kind="new", status="needs_paste", sample_file_id=1, agents_needed=1, attempts=3)
    eng.try_again(pid)
    assert eng.db.one("SELECT status, attempts FROM proposals WHERE id=?", (pid,)) == {"status": "waiting", "attempts": 0}


def test_a_skipped_file_of_a_finished_batch_can_be_started_again(root):
    eng = one_ready(root)
    f = the_file(eng)
    eng.db.set_file(f["id"], "error", reason="x")
    eng.review_file(f["id"], "skip")
    eng.db.update("batches", f["batch_id"], status="completed")
    eng.retry_file(f["id"])
    assert eng.db.one("SELECT status FROM batches")["status"] == "queued" and the_file(eng)["status"] == "new"


def test_a_scan_is_not_read_to_see_whether_it_must_be_cut(root):
    ms.build(paths.INBOX, [("s1.pdf", "acme", 1, 40, True)])
    assert pdfread.may_hold_several(paths.INBOX / "s1.pdf") is False


# ------------------------------------------------------------------ buyer formats
def test_remove_restore_and_delete_a_buyer_format(root):
    from fastapi.testclient import TestClient
    from erpflow.server import create_app
    eng = one_ready(root)
    fid = recipe.load_formats()[0].format_id
    with TestClient(create_app(eng, start_threads=False)) as c:
        assert c.post(f"/api/formats/{fid}/delete").status_code == 400                # in use: remove it first
        assert c.post("/api/formats/..%5Csettings/delete").status_code == 400         # only ids of saved formats
        assert c.post(f"/api/formats/{fid}/retire", json={"retired": True}).status_code == 200
        assert the_file(eng)["status"] == "new"                                       # a waiting file is not entered with a removed format
        assert c.post(f"/api/formats/{fid}/retire", json={"retired": False}).status_code == 200 and recipe.load_formats()
        c.post(f"/api/formats/{fid}/retire", json={"retired": True})
        assert c.post(f"/api/formats/{fid}/delete").status_code == 200
    assert not recipe.load_formats(include_retired=True) and not eng.db.all("SELECT * FROM format_stats")


def test_a_new_version_never_overwrites_a_living_format(root):
    paths.FORMATS.mkdir(parents=True, exist_ok=True)
    (paths.FORMATS / "acme-text-v2.json").write_text("{}")                            # v1 was deleted
    assert recipe.next_format_id("acme", "text") == ("acme-text-v3", 3)


def test_the_updater_never_starts_children_with_the_windowless_python(tmp_path, monkeypatch):
    (tmp_path / "pythonw.exe").write_text("")
    (tmp_path / "python.exe").write_text("")
    monkeypatch.setattr(sys, "executable", str(tmp_path / "pythonw.exe"))
    assert updater._python() == str(tmp_path / "python.exe")


# ------------------------------------------------------------------ update and restart
def test_nothing_starts_while_an_update_is_installed(root):
    ms.build(paths.INBOX, [("a1.pdf", "acme", 1, 4, False)])
    eng = make_engine(root)
    settle(eng)
    eng.updating = True
    with pytest.raises(ValueError, match="being updated"):
        eng.batch_start(eng.db.one("SELECT id FROM batches")["id"])


def test_restart_is_refused_while_a_batch_runs_and_closes_properly_otherwise(root):
    from fastapi.testclient import TestClient
    from erpflow.server import create_app
    eng = one_ready(root)
    app = create_app(eng, start_threads=False)
    app.state.server = type("S", (), {"should_exit": False})()
    timers = []
    with TestClient(app) as c, pytest.MonkeyPatch.context() as m:
        m.setattr(threading.Timer, "start", lambda self: timers.append(self))
        assert c.post("/api/quit").status_code == 400 and not timers          # running: never stopped under an order
        eng.batch_pause()
        assert c.post("/api/quit").status_code == 200
        timers[0].function()
    assert app.state.server.should_exit is True


def test_a_failed_update_lets_work_continue(root, monkeypatch):
    from fastapi.testclient import TestClient
    from erpflow.server import create_app
    eng = make_engine(root)

    def boom(**kw):
        raise updater.UpdateError("no network")
    monkeypatch.setattr(updater, "apply", boom)
    with TestClient(create_app(eng, start_threads=False)) as c:
        assert c.post("/api/update/apply").status_code == 400
    assert eng.updating is False


def test_the_erp_window_is_closed_by_the_thread_that_opened_it(root):
    eng = make_engine(root)
    closed = []

    class Win(Adapter):
        def close(self):
            closed.append(threading.current_thread().name)
    eng.adapter, eng.keep_open = Win(), True
    t = threading.Thread(target=eng._entry_loop, name="entry")
    eng.threads.append(t)
    t.start()
    eng.shutdown()
    assert closed == ["entry"]


def test_restart_bat_only_ever_stops_the_program_itself():
    import re
    bat = (paths.CODE_ROOT / "restart.bat").read_text(encoding="utf-8")
    rx = re.search(r"CommandLine -match '([^']+)'", bat).group(1)
    assert re.search(rx, r"C:\x\pythonw.exe -m erpflow") and re.search(rx, "python -m erpflow --restarted")
    assert not re.search(rx, "python -m erpflow.updater apply")
    assert not re.search(rx, r"chrome.exe --user-data-dir=C:\erpflow\data\browser_profile") and "python*" in bat


def test_asking_a_program_that_is_not_running_to_quit_lets_the_restart_go_on():
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    assert updater.ask_to_quit(port) is None


# ------------------------------------------------------------------ found by the review of these fixes
def test_a_hidden_value_without_a_place_is_never_accepted_even_if_the_page_has_those_nines():
    from test_autofix_and_window import Doc
    good, bad = autofix.verified(Doc("Qty", "99"), {"header": {}, "lines": [{"qty": 1}]},
                                 [{"where": "line", "line": 1, "field": "qty", "value": "99"}])
    assert not good and bad


def test_a_decimal_comma_in_a_quantity_is_refused_not_swallowed(root):
    with pytest.raises(mapping.MappingError, match="whole number"):
        mapping.apply({"po_number": "1", "brand_text": "witt"}, [colour(sizes={"36": "12,5"}, qty=None)], CFG)


def test_numbers_typed_on_the_review_screen_keep_their_decimal_comma():
    import re
    import shutil
    import subprocess
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    js = (paths.WEB / "app.js").read_text(encoding="utf-8")
    fn = re.search(r"function toNumber\(v\) \{.*?\n  \}", js, re.S).group(0)
    out = subprocess.run([node, "-e", fn + 'console.log(JSON.stringify(["4,50","1,250","1,234.5","12","4,2500","1.234,50"].map(toNumber)))'],
                         capture_output=True, text=True, check=True).stdout
    assert json.loads(out) == [4.5, 1250, 1234.5, 12, None, None]


class Broken(Adapter):
    def start(self):
        raise RuntimeError("net::ERR_CONNECTION_RESET")


def test_any_failure_while_opening_the_erp_leaves_the_order_ready(root):
    eng = one_ready(root)
    eng.adapter_factory = Broken
    eng.enter_next()
    assert the_file(eng)["status"] == "ready" and eng.run_state() == "paused" and "Open ERP" in eng.active_batch()["pause_reason"]


# ------------------------------------------------------------------ pop-ups, the example login address, the Program card
def test_an_unknown_browser_popup_stops_the_order(root):
    pw = pytest.importorskip("playwright.sync_api")
    from erpflow.erp.dsl import PlaywrightAdapter
    a = PlaywrightAdapter()
    with pw.sync_playwright() as p:
        b = p.chromium.launch()
        a.page = b.new_page()
        a.page.set_content("<button onclick=\"alert('Error: duplicate order')\">Go</button>")
        with pytest.raises(StructuralError, match="Error: duplicate order") as e:
            a._steps([{"do": "click", "selector": "button"}], {}, {"rehearsal": True, "committed": False, "abort": None, "vars": {}}, check_commit=False)
        assert e.value.ask_person
        b.close()


class PopsUp(Adapter):
    def enter(self, *a, **kw):
        e = StructuralError("a pop-up")
        e.ask_person = True
        raise e


def test_after_a_popup_the_order_waits_for_a_person(root):
    eng = one_ready(root)
    eng.adapter_factory = PopsUp
    eng.enter_next()
    assert the_file(eng)["status"] == "needs_review" and eng.run_state() == "paused"


def test_the_example_login_address_and_the_program_card():
    examples = [json.loads(f.read_text(encoding="utf-8")) for f in (paths.CODE_ROOT / "config" / "examples").glob("*.json")]
    logins = [c["login"] for c in examples if c.get("base_url") == "{env.ERP_URL}"]       # the examples meant for a real ERP address
    assert logins and all(x["url"] == "{base_url}/Login/LoginIndex" and x["manual"] is True for x in logins)
    js = (paths.WEB / "app.js").read_text(encoding="utf-8")
    assert js.count("programCard()") == 2 and "confirm(\"Restart" in js and "confirm(\"Quit" in js


BOX = ("<button id=go onclick='window.went=1'>Go</button><div id=ov style='position:fixed;inset:0;background:#fff'>"
       "<span id=AlertlabelFL>{}</span><button id=btnOkR onclick='ov.remove()'>OK</button></div>")


@pytest.mark.parametrize("text, stop_words, goes_on", [("Budget is not approved", [], True), ("Error 45: could not save", [], False),
                                                       ("Budget is not approved", ["budget is not"], False), ("Data Loaded SuccessFully", [], True)])
def test_a_message_box_stops_only_for_error_or_a_company_stop_word(root, text, stop_words, goes_on):
    pw = pytest.importorskip("playwright.sync_api")
    from erpflow.erp.dsl import PlaywrightAdapter
    a = PlaywrightAdapter()
    a.cfg["stop_popups"] = stop_words
    with pw.sync_playwright() as p:
        b = p.chromium.launch()
        a.page = b.new_page()
        a.page.set_default_timeout(1500)
        a.page.set_content(BOX.format(text))

        def run():
            a._steps([{"do": "click", "selector": "#go"}], {}, {"rehearsal": True, "committed": False, "abort": None, "vars": {}}, check_commit=False)
        if goes_on:
            run()
            assert a.page.evaluate("window.went") == 1
        else:
            with pytest.raises(StructuralError, match=text) as e:
                run()
            assert e.value.ask_person
        b.close()


def test_a_harmless_message_that_pops_up_during_a_step_is_closed_and_the_step_done_once(root):
    pw = pytest.importorskip("playwright.sync_api")
    from erpflow.erp.dsl import PlaywrightAdapter
    a = PlaywrightAdapter()
    with pw.sync_playwright() as p:
        b = p.chromium.launch()
        a.page = b.new_page()
        a.page.set_default_timeout(1500)
        a.page.set_content(BOX.format("Data Loaded SuccessFully").replace("style='", "style='display:none;")
                           .replace("<button id=go onclick='window.went=1'>", "<button id=go style='display:none' onclick='window.went=(window.went||0)+1'>"))
        a.page.evaluate("setTimeout(() => { go.style.display = ''; ov.style.display = ''; }, 400)")
        a._steps([{"do": "click", "selector": "#go"}], {}, {"rehearsal": True, "committed": False, "abort": None, "vars": {}}, check_commit=False)
        assert a.page.evaluate("window.went") == 1
        b.close()


# ------------------------------------------------------------------ staying signed in between orders
def test_the_login_page_is_not_opened_between_orders(root):
    pw = pytest.importorskip("playwright.sync_api")
    from erpflow.erp.dsl import PlaywrightAdapter
    a = PlaywrightAdapter()
    a.cfg["base_url"] = "http://erp.example.org"
    a.cfg["login"] = {"url": "{base_url}/login", "logged_in": "text=Sales Management", "manual": True, "wait_s": 8}
    hits = []

    def serve(route):
        path = route.request.url.split("erp.example.org")[1]
        hits.append(path)
        body = {"/login": "<p>log in</p><script>setTimeout(() => location = '/home', 3500)</script>",      # a person signs in
                "/home": "<p>Sales Management</p>"}.get(path, "<p>an order form</p>")
        route.fulfill(content_type="text/html", body=body)
    with pw.sync_playwright() as p:
        b = p.chromium.launch()
        a.page = b.new_page()
        a.page.route("http://erp.example.org/**", serve)
        a._login()                                              # first time: the login page, a person signs in
        assert hits.count("/login") == 1 and (paths.DATA / "erp_home.txt").read_text().endswith("/home")
        a.page.goto("http://erp.example.org/form")                     # where an order leaves the browser
        a._login()
        a._abandon()                                            # what practice mode does after each order
        a._login()
        assert hits.count("/login") == 1 and a.page.url.endswith("/home")
        b.close()


class NotThere(Adapter):
    closed = 0

    def enter(self, *a, **kw):
        raise OrderNotFound("the ERP list has no row")

    def close(self):
        NotThere.closed += 1


def test_one_file_going_to_a_person_keeps_the_erp_window_for_the_next(root):
    eng = one_ready(root)
    eng.adapter_factory = NotThere
    eng.enter_next()
    assert the_file(eng)["status"] == "needs_review" and eng.adapter is not None and NotThere.closed == 0
