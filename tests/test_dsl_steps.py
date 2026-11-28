"""New DSL conditions against a small page: if_empty, if_visible, in_row, optional, then_press, dialog."""
import pytest

pw = pytest.importorskip("playwright.sync_api")
from erpflow.erp.dsl import PlaywrightAdapter

HTML = """<table><tr><td>00311</td><td><input id=c1 value=''></td><td><button onclick="document.title='A311'">StyleAdd</button></td></tr>
<tr><td>00313</td><td><input id=c2 value='00313'></td><td><button onclick="document.title='A313'">StyleAdd</button></td></tr></table>
<input id=s1 oninput="this.dataset.v=this.value" onkeydown="if(event.key=='Tab')document.title='tab:'+this.value"><button onclick="alert('Data Loaded SuccessFully')">Load</button>"""


def test_steps(root):
    a = PlaywrightAdapter()
    with pw.sync_playwright() as p:
        b = p.chromium.launch(); a.page = b.new_page(); a.page.set_content(HTML); a.page.set_default_timeout(3000)
        st = {"rehearsal": True, "committed": False, "abort": None, "vars": {}}
        ctx = {"po": "00313", "colour": "RED"}
        a._steps([
            {"do": "fill", "selector": "#c1", "value": "{colour}", "if_empty": "#c1"},       # empty: filled
            {"do": "fill", "selector": "#c2", "value": "{colour}", "if_empty": "#c2"},       # already 00313: left alone
            {"do": "click", "selector": "text=StyleAdd", "in_row": "{po}"},
            {"do": "click", "selector": "text=OK", "optional": True},                         # no such popup: no error
            {"do": "click", "selector": "text=Nope", "if_visible": "text=Nope"},             # absent: skipped
        ], ctx, st, check_commit=False)
        assert a.page.input_value("#c1") == "RED" and a.page.input_value("#c2") == "00313" and a.page.title() == "A313"
        a._steps([{"do": "fill", "selector": "#s1", "value": "12", "then_press": "Tab"}], ctx, st, check_commit=False)
        assert a.page.title() == "tab:12"
        a._steps([{"do": "dialog", "action": "accept"}, {"do": "click", "selector": "text=Load"}], ctx, st, check_commit=False)
        with pytest.raises(Exception):
            a._steps([{"do": "click", "selector": "text=Nope"}], ctx, st, check_commit=False)       # a missing required click still fails closed
        b.close()
