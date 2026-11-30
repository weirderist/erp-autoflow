"""Live-mode (rehearsal off) entry against a fake ERP page: every pop-up case, and what happens after it.

Behaviour under test: erpflow/erp/dsl.py _steps and its pop-up helpers, plus the engine's handling of a stop after Save.
Existing style: tests/test_real_erp_steps.py (static HTML). The rule these tests protect: a pop-up never makes the program
type again or press Save again by itself.
"""
import logging

import pytest

from erpflow import settings
from erpflow.erp.base import Adapter, StructuralError
from erpflow.erp.dsl import PlaywrightAdapter, _Rehearsal
from test_audit_fixes import one_ready, the_file

pw = pytest.importorskip("playwright.sync_api")

# A fake ERP form: a text box, a Save button (counts its presses), and the ERP's own message box (hidden until shown).
FORM = ("<input id=f><button id=save onclick=\"window.saved=(window.saved||0)+1\">Save</button>"
        "<button id=next>Next</button>"
        "<div id=ov style='display:none;position:fixed;inset:0;background:#fff'>"
        "<span id=AlertlabelFL></span><button id=btnOkR onclick=\"ov.style.display='none'\">OK</button></div>"
        "<script>function show(t){AlertlabelFL.textContent=t; ov.style.display='';}</script>")


def LIVE():
    return {"rehearsal": False, "committed": False, "abort": None, "vars": {}}


@pytest.fixture
def page_and_adapter(root):
    a = PlaywrightAdapter()
    with pw.sync_playwright() as p:
        b = p.chromium.launch()
        a.page = b.new_page()
        a.page.set_default_timeout(1500)
        yield a, a.page
        b.close()


def saved(page):
    return page.evaluate("window.saved || 0")


def run(a, steps, st=None):
    st = st or LIVE()
    a._steps(steps, {}, st, check_commit=True)
    return st


SAVE = {"do": "click", "selector": "#save", "commit": True}


# ---------------------------------------------------------------- a) a harmless native alert: accepted, the order goes on
def test_a_harmless_alert_is_accepted_and_the_order_goes_on(page_and_adapter):
    a, page = page_and_adapter
    page.set_content(FORM + "<button id=go onclick=\"alert('Data Loaded SuccessFully')\">Load</button>")
    run(a, [{"do": "click", "selector": "#go"}, {"do": "fill", "selector": "#f", "value": "x"}, SAVE])
    assert saved(page) == 1 and page.input_value("#f") == "x"


# ---------------------------------------------------------------- b) an unknown native alert: the order stops, nothing typed after
def test_an_error_alert_stops_the_order_and_nothing_is_typed_after(page_and_adapter):
    a, page = page_and_adapter
    page.set_content(FORM + "<button id=go onclick=\"alert('Error 45: could not save')\">Load</button>")
    with pytest.raises(StructuralError, match="Error 45: could not save") as e:
        run(a, [{"do": "click", "selector": "#go"}, {"do": "fill", "selector": "#f", "value": "x"}, SAVE])
    assert e.value.ask_person and page.input_value("#f") == "" and saved(page) == 0


def test_an_alert_without_error_is_closed_with_ok_and_the_order_goes_on(page_and_adapter):
    a, page = page_and_adapter
    page.set_content(FORM + "<button id=go onclick=\"alert('Budget is not approved')\">Load</button>")
    run(a, [{"do": "click", "selector": "#go"}, {"do": "fill", "selector": "#f", "value": "x"}, SAVE])
    assert page.input_value("#f") == "x" and saved(page) == 1


# ---------------------------------------------------------------- c) a native confirm: never accepted by itself
def test_a_confirm_is_answered_ok_and_the_order_goes_on(page_and_adapter):
    a, page = page_and_adapter
    page.set_content(FORM + "<button id=go onclick=\"window.answer = confirm('Load the order details?')\">Go</button>")
    run(a, [{"do": "click", "selector": "#go"}, SAVE])
    assert page.evaluate("window.answer") is True and saved(page) == 1      # the rule: anything without a danger word is OK


def test_a_delete_confirm_is_never_answered_ok_even_when_a_dialog_step_says_accept(page_and_adapter):
    a, page = page_and_adapter
    page.set_content(FORM + "<button id=go onclick=\"window.answer = confirm('Delete the order?')\">Go</button>")
    with pytest.raises(StructuralError, match="Delete the order") as e:
        run(a, [{"do": "dialog", "action": "accept"}, {"do": "click", "selector": "#go"}, SAVE])
    assert page.evaluate("window.answer") is False and e.value.ask_person and saved(page) == 0


@pytest.mark.parametrize("text", ["Delete this row?", "The line will be deleted", "Remove the style?", "Overwrite the existing rate?",
                                  "Discard your changes?", "Save failed", "Order not saved", "ERROR 45"])
def test_danger_words_stop_the_order(root, text):
    assert PlaywrightAdapter()._stops(text)


@pytest.mark.parametrize("text", ["Warning: the delivery date is close", "WARNING - price differs from the last order", "This order already exists",
                                  "Data Loaded SuccessFully", "Shipment has been made"])
def test_warnings_and_ordinary_messages_are_closed_with_ok(root, text):
    assert not PlaywrightAdapter()._stops(text)


def test_a_confirm_with_error_in_it_stops_the_order(page_and_adapter):
    a, page = page_and_adapter
    page.set_content(FORM + "<button id=go onclick=\"window.answer = confirm('Error: delete the order?')\">Go</button>")
    with pytest.raises(StructuralError, match="Error: delete") as e:
        run(a, [{"do": "click", "selector": "#go"}, SAVE])
    assert e.value.ask_person and saved(page) == 0 and page.evaluate("window.answer") is False


# ---------------------------------------------------------------- d) the ERP's own message box
def test_a_success_message_box_is_closed_and_the_order_goes_on(page_and_adapter):
    a, page = page_and_adapter
    page.set_content(FORM + "<button id=go onclick=\"show('Data Loaded SuccessFully')\">Load</button>")
    run(a, [{"do": "click", "selector": "#go"}, SAVE])
    assert saved(page) == 1


@pytest.mark.parametrize("text", ["Error 45: could not save", "This order has an error"])
def test_an_error_message_box_stops_the_order_with_its_text(page_and_adapter, text):
    a, page = page_and_adapter
    page.set_content(FORM + f"<button id=go onclick=\"show('{text}')\">Load</button>")
    with pytest.raises(StructuralError, match=text) as e:
        run(a, [{"do": "click", "selector": "#go"}, SAVE])
    assert e.value.ask_person and saved(page) == 0        # the box covers Save: the program never presses it through the box


@pytest.mark.parametrize("text", ["Budget is not approved", "This order already exists"])
def test_a_message_box_without_error_is_closed_and_the_order_goes_on(page_and_adapter, text):
    a, page = page_and_adapter
    page.set_content(FORM + f"<button id=go onclick=\"show('{text}')\">Load</button>")
    run(a, [{"do": "click", "selector": "#go"}, SAVE])
    assert saved(page) == 1


# ---------------------------------------------------------------- e) a box after Save with unexpected wording: stopped AFTER Save, never repeated
def test_an_error_box_after_save_stops_the_order_and_save_is_pressed_once(page_and_adapter):
    a, page = page_and_adapter
    page.set_content(FORM + "<button id=save2 onclick=\"window.saved=(window.saved||0)+1; show('Error: order stored with a problem')\">Save</button>"
                     "<button id=next>Next</button>")
    st = LIVE()
    with pytest.raises(StructuralError) as e:
        run(a, [{"do": "click", "selector": "#save2", "commit": True}, {"do": "click", "selector": "#next"}], st)
    assert st["committed"] is True and e.value.ask_person and saved(page) == 1


@pytest.mark.parametrize("text, goes_on", [("Order stored successfully", True), ("Order stored, answer unclear", False)])
def test_after_save_a_done_message_goes_on_and_an_unknown_one_stops(page_and_adapter, text, goes_on):
    a, page = page_and_adapter
    page.set_content(FORM + f"<button id=save2 onclick=\"window.saved=(window.saved||0)+1; show('{text}')\">Save</button>"
                     "<button id=nxt onclick=\"window.went=1\">Next</button>")
    steps = [{"do": "click", "selector": "#save2", "commit": True}, {"do": "click", "selector": "#nxt"}]
    if goes_on:
        run(a, steps)
    else:
        with pytest.raises(StructuralError, match=text):
            run(a, steps)
    assert saved(page) == 1 and bool(page.evaluate("window.went || 0")) is goes_on


class AfterSave(Adapter):
    calls = 0

    def enter(self, *a, **kw):
        AfterSave.calls += 1
        e = StructuralError("the ERP showed a pop-up the program does not know: \"Order stored, answer unclear\"")
        e.ask_person, e.committed = True, True
        raise e


def test_after_save_the_file_waits_for_a_person_and_is_never_entered_again(root, monkeypatch):
    import time
    monkeypatch.setattr(time, "time", lambda t=time.time: t() + 5)     # dropped files count as "finished copying" (as in test_audit_fixes)
    AfterSave.calls = 0
    eng = one_ready(root)
    eng.adapter_factory = AfterSave
    for _ in range(3):                                    # three more turns of the queue
        eng.enter_next()
    f = the_file(eng)
    assert f["status"] == "needs_review" and "AFTER Save" in f["reason"] and "answer unclear" in f["reason"]
    assert AfterSave.calls == 1                           # no second order, style, shipment or rate


# ---------------------------------------------------------------- f) a popup that comes late, and one that never comes
def test_a_popup_that_comes_three_seconds_late_is_still_handled(page_and_adapter):
    a, page = page_and_adapter
    page.set_default_timeout(8000)
    page.set_content(FORM + "<button id=go onclick=\"setTimeout(() => show('Record saved'), 3000)\">Go</button>")
    run(a, [{"do": "click", "selector": "#go"}, {"do": "popup", "allow": ["saved"], "timeout_ms": 6000}, {"do": "fill", "selector": "#f", "value": "x"}])
    assert page.input_value("#f") == "x"


def test_a_popup_that_never_comes_stops_the_order_before_anything_else(page_and_adapter):
    a, page = page_and_adapter
    page.set_content(FORM)
    st = LIVE()
    with pytest.raises(StructuralError, match="expected") as e:
        run(a, [{"do": "popup", "allow": ["saved"], "timeout_ms": 1500}, SAVE], st)
    assert not getattr(e.value, "ask_person", False) and st["committed"] is False and saved(page) == 0


# ---------------------------------------------------------------- g) signed out in the middle of an order: stops cleanly
def test_signed_out_in_the_middle_stops_before_anything_else_is_typed(page_and_adapter):
    a, page = page_and_adapter
    page.set_content(FORM + "<button id=out onclick=\"document.body.innerHTML='<p>Please log in</p><input id=user>'\">x</button>")
    st = LIVE()
    with pytest.raises(StructuralError):
        run(a, [{"do": "click", "selector": "#out"}, {"do": "fill", "selector": "#f", "value": "x"}, SAVE], st)
    assert st["committed"] is False and saved(page) == 0 and page.locator("#user").count() == 1


# ---------------------------------------------------------------- the allow list: an unknown wording shows its exact text
def test_a_popup_without_error_is_closed_and_the_order_goes_on(page_and_adapter):
    a, page = page_and_adapter
    page.set_content(FORM + "<button id=go onclick=\"show('Customer is blocked for shipping')\">Go</button>")
    run(a, [{"do": "click", "selector": "#go"}, {"do": "popup", "allow": ["saved", "success"]}, {"do": "fill", "selector": "#f", "value": "x"}])
    assert page.input_value("#f") == "x"


def test_a_popup_with_error_in_it_stops_with_its_exact_text(page_and_adapter):
    a, page = page_and_adapter
    page.set_content(FORM + "<button id=go onclick=\"show('Error: shipment not allowed')\">Go</button>")
    with pytest.raises(StructuralError, match="Error: shipment not allowed"):
        run(a, [{"do": "click", "selector": "#go"}, {"do": "popup", "allow": ["saved", "success"]}])


# ---------------------------------------------------------------- detection: native alerts, the ERP's own box, and windows the ERP opens
def test_an_error_alert_in_a_window_the_erp_opens_is_detected(page_and_adapter):
    a, page = page_and_adapter
    page.set_content(FORM + "<button id=pop onclick=\"w=window.open('about:blank'); w.alert('Order error: duplicate')\">Open</button>")
    with pytest.raises(StructuralError, match="Order error") as e:
        run(a, [{"do": "click", "selector": "#pop"}, {"do": "sleep", "ms": 800}, {"do": "fill", "selector": "#f", "value": "x"}])
    assert e.value.ask_person and page.input_value("#f") == ""


def test_the_message_box_is_detected_when_it_appears_late(page_and_adapter):
    a, page = page_and_adapter
    page.set_content(FORM + "<button id=go onclick=\"setTimeout(() => show('Error: late'), 1000)\">Go</button>")
    with pytest.raises(StructuralError, match="Error: late"):
        run(a, [{"do": "click", "selector": "#go"}, {"do": "sleep", "ms": 1500}, {"do": "fill", "selector": "#f", "value": "x"}])
    assert page.input_value("#f") == ""


# ---------------------------------------------------------------- practice: Save is never pressed
def test_practice_mode_never_presses_save(page_and_adapter):
    a, page = page_and_adapter
    page.set_content(FORM)
    with pytest.raises(_Rehearsal):
        run(a, [{"do": "fill", "selector": "#f", "value": "x"}, SAVE], {"rehearsal": True, "committed": False, "abort": None, "vars": {}})
    assert saved(page) == 0 and page.input_value("#f") == "x"


# ---------------------------------------------------------------- the ERP's box stays in the page: its OK button must never stop an order
def box(style, extra=""):
    return ("<input id=f><div id=ov style='position:fixed;background:#fff;" + style + "'><span id=AlertlabelFL>Data Loaded SuccessFully</span>"
            "<button id=btnOkR onclick=\"window.ok=(window.ok||0)+1; ov.remove()\">OK</button></div>" + extra)


def test_an_ok_button_under_another_layer_is_pressed_anyway_and_the_order_goes_on(page_and_adapter):
    a, page = page_and_adapter
    page.set_default_timeout(15000)
    page.set_content(box("top:10px;left:10px;z-index:1", "<div style='position:fixed;top:0;left:0;width:600px;height:60px;z-index:5'></div>"
                         "<input id=g style='margin-top:90px'>"))
    run(a, [{"do": "fill", "selector": "#g", "value": "x"}])
    assert page.evaluate("window.ok") == 1 and page.input_value("#g") == "x"


@pytest.mark.parametrize("style", ["top:-300px;left:10px", "top:10px;left:10px;opacity:0", "top:10px;left:10px;visibility:hidden"])
def test_a_closed_box_left_in_the_page_is_not_a_message(page_and_adapter, style):
    a, page = page_and_adapter
    page.set_content("<div style='height:200px'></div>" + box(style))
    assert a._message_box() is None
    run(a, [{"do": "popup", "optional": True, "timeout_ms": 500}, {"do": "fill", "selector": "#f", "value": "x"}])
    assert page.evaluate("window.ok || 0") == 0 and page.input_value("#f") == "x"


def test_an_ok_button_that_cannot_be_pressed_at_all_does_not_stop_the_order(page_and_adapter):
    a, page = page_and_adapter
    page.set_content("<span id=AlertlabelFL>Data Loaded SuccessFully</span><button id=btnOkR disabled>OK</button><input id=f>")
    run(a, [{"do": "fill", "selector": "#f", "value": "x"}])
    assert page.input_value("#f") == "x"


# ---------------------------------------------------------------- the browser sandbox, with one fallback
class FakePage:
    def set_default_timeout(self, ms):
        pass


class FakeCtx:
    pages = [FakePage()]


class FakeChromium:
    def __init__(self, first_fails):
        self.calls, self.first_fails = [], first_fails

    def launch_persistent_context(self, path, **kw):
        self.calls.append(kw)
        if "chromium_sandbox" in kw and self.first_fails:
            raise RuntimeError("the sandbox could not start")
        return FakeCtx()


class FakePw:
    def __init__(self, chromium):
        self.chromium = chromium

    def start(self):
        return self


def test_the_browser_starts_with_its_sandbox_and_falls_back_once_with_a_log_line(root, monkeypatch, caplog):
    import playwright.sync_api as api
    a = PlaywrightAdapter()
    a.cfg = {}
    chromium = FakeChromium(first_fails=True)
    monkeypatch.setattr(api, "sync_playwright", lambda: FakePw(chromium))
    with caplog.at_level(logging.WARNING, logger="erpflow"):
        a.start()
    assert chromium.calls[0]["chromium_sandbox"] is True and "chromium_sandbox" not in chromium.calls[1]
    assert len(chromium.calls) == 2 and any("without the sandbox" in r.message for r in caplog.records)


def test_the_browser_with_its_sandbox_gives_no_fallback(root, monkeypatch):
    import playwright.sync_api as api
    a = PlaywrightAdapter()
    a.cfg = {}
    chromium = FakeChromium(first_fails=False)
    monkeypatch.setattr(api, "sync_playwright", lambda: FakePw(chromium))
    a.start()
    assert len(chromium.calls) == 1 and chromium.calls[0]["chromium_sandbox"] is True


# ---------------------------------------------------------------- Settings: a list the person edits, used by the program
def test_stop_words_set_on_the_settings_page_are_used(root):
    from fastapi.testclient import TestClient
    from erpflow.server import create_app
    from test_engine import StubClaude, make_engine
    eng = make_engine(root, StubClaude())
    with TestClient(create_app(eng, start_threads=False)) as c:
        r = c.post("/api/settings", json={"stop_popups": "Ship Now\n\n  Blocked  \n"})
        assert r.status_code == 200 and r.json()["stop_popups"] == ["Ship Now", "Blocked"]
        assert c.post("/api/settings", json={"stop_popups": ["x" * 121]}).status_code == 400
    assert settings.load()["stop_popups"] == ["Ship Now", "Blocked"]
    a = PlaywrightAdapter()
    assert a._stops("Error 45") and a._stops("Ship Now: confirm") and a._stops("customer BLOCKED")
    assert not a._stops("Budget is not approved") and not a._stops("This order already exists")
    assert settings.DEFAULTS["stop_popups"] == []                    # the shipped default: only "error" stops
