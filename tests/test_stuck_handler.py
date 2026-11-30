"""Claude as the "stuck" handler, with a stand-in for Claude, on the fake ERP page of test_stages_and_hiccups.

The rules under test: one call per stop and one recovery per step; the program acts only from a short list; Claude can never press Save,
override a refusing message or be believed without the ERP check; at the usage limit the order waits; without Claude nothing changes."""
import json
import subprocess
import time

import pytest

from erpflow import claude_cli, paths, settings, stuck
from erpflow.erp.dsl import PlaywrightAdapter, _same_button
from test_engine import make_engine
from test_stages_and_hiccups import ALL_SAVES, count, go, log, the_file, world  # noqa: F401  (world is a fixture)

pw = pytest.importorskip("playwright.sync_api")

UNKNOWN = "Record booked under number 77"


def answer(saved="yes", action="accept_message", harmless=True, reason="It is only a confirmation.", selector=""):
    return {"saved": saved, "action": action, "message_is_harmless": harmless, "reason": reason, "selector": selector}


@pytest.fixture
def helped(world):
    eng, erp = world
    cfg = json.loads((paths.CONFIG / "settings.json").read_text())
    cfg["claude_stuck_help"] = True
    (paths.CONFIG / "settings.json").write_text(json.dumps(cfg))
    settings._cache.update(mtime=None, value=None, root=None)
    asked = []

    def claude_says(*replies):
        def asker(db, info):
            asked.append(info)
            r = replies[min(len(asked) - 1, len(replies) - 1)]
            if isinstance(r, Exception):
                raise r
            return r
        eng.stuck_asker = asker
    return eng, erp, claude_says, asked


# ------------------------------------------------------------------ unknown message boxes
def test_a_harmless_unknown_message_is_accepted_after_the_erp_check_and_remembered(helped):
    eng, erp, claude_says, asked = helped
    erp.state["after"] = {"style": UNKNOWN}
    claude_says(answer())
    f = go(eng)
    assert f["status"] == "entered", f["reason"]
    assert len(asked) == 1 and erp.state["saves"] == ALL_SAVES
    assert "Claude: the message was harmless, the style is in the ERP, carrying on" in log(eng)
    assert any(m.startswith("Claude looked at the Style stop: It is only a confirmation.") for m in log(eng))
    assert UNKNOWN in settings.load()["harmless_popups"]
    a = PlaywrightAdapter()                                     # the next order: no call needed ...
    a._saving = True
    assert not a._stops(UNKNOWN) and a._stops(UNKNOWN + ". Error: not stored")     # ... and the phrase excuses only itself


def test_what_claude_is_shown(helped):
    eng, erp, claude_says, asked = helped
    erp.state["after"] = {"style": UNKNOWN}
    claude_says(answer(action="ask_person"))
    go(eng)
    (info,) = asked
    assert info["stage"] == "Style" and info["message"] == UNKNOWN and info["saved"] == "Order" and info["selector"] == ""
    assert UNKNOWN in info["page_text"] and info["error"] and "waiting for the ERP's message" in info["step"]
    assert [t for t, _ in info["images"]] == ["image/jpeg", "image/png"] and all(len(d) > 500 for _, d in info["images"])
    assert any(e.get("id") == "btnOkR" and e["visible"] and e["enabled"] and e["tag"] == "button" for e in info["elements"])
    text = stuck.prompt_for(info)
    assert "ELEMENTS ON THE PAGE" in text and "PO7001" not in info["message"] and "ALREADY SAVED IN THE ERP\nOrder" in text


def test_claude_saying_saved_is_not_believed_when_the_erp_does_not_show_it(helped):
    eng, erp, claude_says, asked = helped
    erp.state.update(after={"style": UNKNOWN}, lost=["style"])
    claude_says(answer())
    f = go(eng)
    assert f["status"] == "needs_review" and "Claude says: It is only a confirmation" in f["reason"], f["reason"]
    assert count(erp, "style") == 1 and count(erp, "shipment") == 0 and len(asked) == 1
    assert eng.stage_state(f["id"])["unsure"] == ["Style"] and UNKNOWN not in settings.load()["harmless_popups"]


@pytest.mark.parametrize("reply", [answer(saved="unknown"), answer(action="ask_person"), answer(harmless=False),
                                   answer(saved="no", action="retry_step", harmless=False)])
def test_doubt_stays_with_the_person(helped, reply):
    eng, erp, claude_says, asked = helped
    erp.state["after"] = {"style": UNKNOWN}                    # (the ERP did save it)
    claude_says(reply)
    f = go(eng)
    assert f["status"] == "needs_review" and "Claude says:" in f["reason"] and count(erp, "style") == 1 and count(erp, "shipment") == 0


@pytest.mark.parametrize("text", ["Style already exists", "Duplicate entry", "Invalid colour", "Error 7"])
def test_claude_is_not_even_asked_about_a_refusing_message(helped, text):
    eng, erp, claude_says, asked = helped
    erp.state["after"] = {"style": text}
    claude_says(answer())
    f = go(eng)
    assert f["status"] == "needs_review" and text in f["reason"] and asked == [] and count(erp, "shipment") == 0


def test_a_failed_check_after_save_can_be_looked_at_again(helped, monkeypatch):
    eng, erp, claude_says, asked = helped
    claude_says(answer(action="check_list_then_continue", harmless=False))
    real, tries = PlaywrightAdapter._verify, []

    def slow_erp(self, stage, ctx, st):                         # the first look comes too early
        if stage["name"] == "shipment" and not tries:
            tries.append(1)
            from erpflow.erp.base import StructuralError
            e = StructuralError("Shipment stage: The shipment was not found on the order in the ERP after pressing Add")
            e.where, e.sig = "Shipment stage", "shipment|verify"
            raise e
        return real(self, stage, ctx, st)
    monkeypatch.setattr(PlaywrightAdapter, "_verify", slow_erp)
    f = go(eng)
    assert f["status"] == "entered" and erp.state["saves"] == ALL_SAVES and len(asked) == 1, f["reason"]
    assert "Claude: the shipment is in the ERP, carrying on" in log(eng) and "Shipment added" in log(eng)


# ------------------------------------------------------------------ never a Save
@pytest.mark.parametrize("action", ["retry_step", "accept_message", "check_list_then_continue"])
def test_claude_cannot_press_save(helped, action):
    eng, erp, claude_says, asked = helped
    erp.state["hide"] = ["Add"]                                 # the shipment Save button is missing: nothing was pressed
    claude_says(answer(saved="no", action=action))
    f = go(eng)
    assert f["status"] == "needs_review" and count(erp, "shipment") == 0 and len(asked) == 1, f["reason"]
    assert asked[0]["selector"] == "#Add"


# ------------------------------------------------------------------ the usage limit, and no Claude
def test_at_the_usage_limit_the_order_waits_and_carries_on_by_itself(helped):
    eng, erp, claude_says, asked = helped
    erp.state["after"] = {"style": UNKNOWN}
    claude_says(claude_cli.ClaudeCapped("limit", time.time() + 900))
    f = go(eng)
    assert f["status"] == "ready" and "tried again by itself" in f["reason"] and eng.run_state() == "running", f["reason"]
    assert eng.enter_next() is False and the_file(eng)["status"] == "ready" and eng.run_state() == "running"
    erp.state["after"] = {}
    eng.db.kv_set(f"wait_until:{f['id']}", time.time() - 1)      # the limit has passed
    eng.enter_next()
    f = the_file(eng)
    assert f["status"] == "entered" and erp.state["saves"] == ALL_SAVES, f["reason"]       # the style was seen, never typed again
    assert "Style (line 1) was found in the ERP: not typed again" in log(eng)


@pytest.mark.parametrize("problem", [claude_cli.ClaudeUnavailable("not signed in"), ValueError("odd answer"),
                                     claude_cli.ClaudeError("timeout")])
def test_without_claude_a_person_decides_as_before(helped, problem):
    eng, erp, claude_says, asked = helped
    erp.state["after"] = {"style": UNKNOWN}
    claude_says(problem)
    f = go(eng)
    assert f["status"] == "needs_review" and UNKNOWN in f["reason"] and "Claude says" not in f["reason"] and eng.run_state() == "paused"


def test_practice_mode_never_asks(helped):
    eng, erp, claude_says, asked = helped
    erp.state["hide"] = ["AddOrder"]
    claude_says(answer())
    eng.set_rehearsal(True)
    go(eng)
    assert asked == [] and erp.state["saves"] == []


# ------------------------------------------------------------------ self-healing selectors
def overrides():
    return json.loads((paths.SITE / "erp_adapter.json").read_text(encoding="utf-8"))["selector_overrides"]


def test_a_renamed_button_is_found_again_stored_and_not_asked_about_twice(helped):
    eng, erp, claude_says, asked = helped
    erp.state["ids"] = {"addship": "tabShip"}
    claude_says(answer(saved="no", action="retry_step", harmless=False, reason="The Shipment tab has a new name.", selector="#tabShip"))
    f = go(eng)
    assert f["status"] == "entered", f["reason"]
    assert overrides() == {"|#addship": "#tabShip >> visible=true"} and erp.state["saves"] == ALL_SAVES
    assert len(asked) == 1                    # the rate step and the read-back use the same button: no further call
    assert any("saved for the next orders" in m and "#tabShip" in m for m in log(eng))
    assert PlaywrightAdapter().cfg["selector_overrides"] == overrides()                    # used for the following orders
    assert "selector_overrides" not in (paths.CONFIG / "erp_adapter.json").read_text()      # the shipped / example file is untouched


def test_a_renamed_save_button_with_the_same_text_is_used_once_the_erp_confirms(helped):
    eng, erp, claude_says, asked = helped
    erp.state["ids"] = {"add": "btnAdd_2"}
    claude_says(answer(saved="no", action="retry_step", harmless=False, selector="#btnAdd_2"))
    f = go(eng)
    assert f["status"] == "entered", f["reason"]
    assert erp.state["saves"] == ALL_SAVES and overrides() == {"shipment|#Add": "#btnAdd_2 >> visible=true"}


def test_a_new_save_button_is_not_remembered_when_the_erp_does_not_confirm(helped):
    eng, erp, claude_says, asked = helped
    erp.state.update(ids={"add": "btnAdd_2"}, lost=["shipment"])
    claude_says(answer(saved="no", action="retry_step", harmless=False, selector="#btnAdd_2"))
    f = go(eng)
    assert f["status"] == "needs_review" and "The shipment was not found" in f["reason"], f["reason"]
    assert count(erp, "shipment") == 1 and not (paths.SITE / "erp_adapter.json").exists() and len(asked) == 1


@pytest.mark.parametrize("hide, suggested", [(["Add"], "#btnShipAdd"),            # a different button for Save
                                             (["Add"], "button"),                 # several elements
                                             (["AddOrder"], "#tMbody, input")])
def test_a_doubtful_suggestion_is_not_used(helped, hide, suggested):
    eng, erp, claude_says, asked = helped
    erp.state["hide"] = hide
    claude_says(answer(saved="no", action="retry_step", harmless=False, selector=suggested))
    f = go(eng)
    assert f["status"] in ("needs_review", "ready") and count(erp, "shipment") == 0       # ("ready": nothing was saved yet)
    assert any("not used" in m for m in log(eng)) and not (paths.SITE / "erp_adapter.json").exists()


def test_a_save_button_is_never_used_for_a_step_that_does_not_save(helped):
    eng, erp, claude_says, asked = helped
    a = PlaywrightAdapter()
    with pw.sync_playwright() as p:
        b = p.chromium.launch()
        a.page = b.new_page()
        a.page.set_default_timeout(800)
        a.page.set_content("<button id=Update onclick='window.saved=1'>Update</button><button id=x onclick='window.saved=1'>Store it</button>")
        a.cfg["entry"] = [{"do": "stage", "name": "s", "steps": [{"do": "click", "selector": "#x", "commit": True}]}]
        for suggested in ("#Update", "#x"):                    # reads like a save; IS a Save button of the step file
            a.on_stuck = lambda info, s=suggested: answer(saved="no", action="retry_step", selector=s)
            with pytest.raises(Exception, match="did not find it"):
                a._steps([{"do": "click", "selector": "#gone"}], {}, {"rehearsal": False, "committed": False, "abort": None, "vars": {}})
        assert a.page.evaluate("window.saved || 0") == 0
        b.close()


def test_same_button_means_same_text_or_id_family():
    step = {"selector": "#Add", "label": "Add"}
    assert _same_button(step, {"id": "btnAdd", "text": "", "title": ""}) and _same_button(step, {"id": "x1", "text": "ADD", "title": ""})
    for other in ({"id": "btnShipAdd", "text": "Add line", "title": ""}, {"id": "btnAdd", "text": "Delete", "title": ""},
                  {"id": "Update", "text": "Update", "title": ""}):
        assert not _same_button(step, other), other


def test_the_second_stop_at_a_step_goes_to_the_person_with_claudes_reason(helped):
    eng, erp, claude_says, asked = helped
    erp.state.update(ids={"addship": "tabShip"}, after={"shipment": UNKNOWN})
    claude_says(answer(saved="no", action="retry_step", harmless=False, reason="The Shipment tab has a new name.", selector="#tabShip"),
                answer())
    f = go(eng)
    assert f["status"] == "needs_review" and "Claude says: The Shipment tab has a new name" in f["reason"], f["reason"]
    assert len(asked) == 1 and count(erp, "shipment") == 1


# ------------------------------------------------------------------ what leaves the PC
def test_a_sign_in_page_is_never_sent_and_a_password_is_never_read(root):
    a = PlaywrightAdapter()
    with pw.sync_playwright() as p:
        b = p.chromium.launch()
        a.page = b.new_page()
        step = {"do": "click", "selector": "#x"}
        a.page.set_content("<input id=u value=someone><input type=password value=donotsend>")
        assert a._snapshot(Exception("x"), step, "style", "") is None
        a.page.set_content("<input type=password value=donotsend style='display:none'><input type=hidden value=donotsend><button>Go</button>")
        info = a._snapshot(Exception("x"), step, "style", "")
        assert "donotsend" not in stuck.prompt_for(info)
        b.close()


def test_pictures_go_to_claude_as_stream_json_with_tools_off(root, monkeypatch):
    eng = make_engine(root)
    seen = {}

    def run(cmd, input=None, **kw):
        seen.update(cmd=cmd, input=input)
        reply = {"type": "result", "is_error": False, "structured_output": answer()}
        return subprocess.CompletedProcess(cmd, 0, stdout='{"type":"system"}\n' + json.dumps(reply) + "\n", stderr="")
    monkeypatch.setattr(claude_cli, "find_binary", lambda: "claude")
    monkeypatch.setattr(claude_cli.subprocess, "run", run)
    got = stuck.ask(eng.db, {"stage": "Style", "message": UNKNOWN, "images": [("image/png", b"PNGDATA")]})
    cmd = seen["cmd"]
    assert got["action"] == "accept_message" and cmd[cmd.index("--tools") + 1] == ""
    assert cmd[cmd.index("--input-format") + 1] == "stream-json" == cmd[cmd.index("--output-format") + 1] and "--verbose" in cmd
    assert cmd[cmd.index("--model") + 1] == "sonnet" and cmd[cmd.index("--effort") + 1] == "medium"
    content = json.loads(seen["input"])["message"]["content"]
    assert UNKNOWN in content[0]["text"] and content[1]["source"] == {"type": "base64", "media_type": "image/png", "data": "UE5HREFUQQ=="}
    assert eng.db.one("SELECT kind, ok FROM claude_calls")["kind"] == "stuck"
    with pytest.raises(ValueError):
        stuck.checked({"saved": "yes", "action": "press_save", "message_is_harmless": True})
