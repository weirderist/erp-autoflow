"""The step types built for the real ERP's widgets, against a page that copies its markup: select2 dropdowns, the message box, the size grid read by header text."""
import pytest

pw = pytest.importorskip("playwright.sync_api")
from erpflow.erp.base import ERPError, OrderNotFound, StructuralError
from erpflow.erp.dsl import PlaywrightAdapter

HTML = """
<select id=ddlBuyer style="display:none"><option>--Select buyer--</option></select>
<span class="select2-container"><span class="select2-selection" onclick="openS()"><span id="select2-ddlBuyer-container">--Select buyer--</span></span></span>
<div id=dd style="display:none"><input class="select2-search__field" oninput="filt()"><ul id=res></ul></div>
<div id=AlertModal style="display:none"><div id=AlertMessageFeMaleRight><label id=AlertlabelFL></label><button id=btnOkR onclick="AlertModal.style.display='none'">OK</button></div></div>
<button id=ping onclick="msg(window.MSG)">ping</button>
<table id=tPKcsbody><tr><th>Color</th><th></th><th>44/46</th><th>48/50</th><th>52/54</th></tr>
<tr><td>c</td><td></td><td><input class="calcqty" placeholder=Qty></td><td><input class="calcqty" placeholder=Qty></td><td><input class="calcqty" placeholder=Qty value="0"></td></tr></table>
<script>
const NAMES = window.NAMES = ["ACME GmbH", "ACME GmbH Wien", "OTHER LTD"];
function msg(t){ document.getElementById('AlertlabelFL').textContent=t; AlertModal.style.display='block'; }
function openS(){ dd.style.display='block'; filt(); }
function filt(){ const q=document.querySelector('.select2-search__field').value.toLowerCase();
  res.replaceChildren(...NAMES.filter(n=>n.toLowerCase().includes(q)).map(n=>{const li=document.createElement('li'); li.className='select2-results__option'; li.setAttribute('role','treeitem'); li.textContent=n;
    li.onclick=()=>{document.getElementById('select2-ddlBuyer-container').textContent=n; dd.style.display='none';}; return li;})); }
</script>"""


@pytest.fixture
def ad(root):
    a = PlaywrightAdapter()
    with pw.sync_playwright() as p:
        b = p.chromium.launch(); a.page = b.new_page(); a.page.set_content(HTML); a.page.set_default_timeout(3000)
        yield a
        b.close()


def run(a, steps, ctx=None):
    a._steps(steps, ctx or {}, {"rehearsal": True, "committed": False, "abort": None, "vars": {}}, check_commit=False)


def test_select2_picks_the_exact_option_and_never_a_similar_one(ad):
    run(ad, [{"do": "select2", "selector": "#ddlBuyer", "value": "ACME GmbH"}])        # also matches "ACME GmbH Wien" by search, but only one is exact
    assert ad.page.inner_text("#select2-ddlBuyer-container") == "ACME GmbH"


def test_select2_with_no_exact_option_goes_to_a_person(ad):
    with pytest.raises(OrderNotFound):
        run(ad, [{"do": "select2", "selector": "#ddlBuyer", "value": "ACME"}])


def test_popup_is_closed_with_ok_unless_it_says_error(ad):
    ad.page.evaluate("window.MSG='Data Loaded SuccessFully'")
    ad.page.click("#ping")
    run(ad, [{"do": "popup", "allow": ["Data Loaded SuccessFully"]}])
    assert not ad.page.is_visible("#AlertModal")
    ad.page.evaluate("window.MSG='Duplicate order number'")                       # no "error": OK, the order goes on
    ad.page.click("#ping")
    run(ad, [{"do": "popup", "allow": ["Data Loaded SuccessFully"]}])
    assert not ad.page.is_visible("#AlertModal")
    ad.page.evaluate("window.MSG='Error 45: could not save'")                     # "error": a person decides, the box is left open
    ad.page.click("#ping")
    with pytest.raises(StructuralError, match="Error 45"):
        run(ad, [{"do": "popup", "allow": ["Data Loaded SuccessFully"]}])
    assert ad.page.is_visible("#AlertModal")


def test_optional_popup_absent_is_fine(ad):
    run(ad, [{"do": "popup", "allow": ["x"], "optional": True}])


def test_grid_is_filled_by_header_text(ad):
    run(ad, [{"do": "fill_grid", "table": "#tPKcsbody", "row": 1, "input": "input.calcqty", "then_press": "Tab"}],
        {"sizes": {"48/50": 30, "44/46": 12}})                                    # the order lists them in another order than the grid
    vals = ad.page.eval_on_selector_all("input.calcqty", "els => els.map(e => e.value)")
    assert vals == ["12", "30", "0"]


def test_grid_refuses_a_size_the_erp_does_not_have(ad):
    with pytest.raises(OrderNotFound, match="56/58"):
        run(ad, [{"do": "fill_grid", "table": "#tPKcsbody", "row": 1, "input": "input.calcqty"}], {"sizes": {"44/46": 1, "56/58": 5}})


def test_grid_refuses_when_the_erp_has_a_quantity_the_order_lacks(ad):
    ad.page.fill("input.calcqty >> nth=2", "7")
    with pytest.raises(OrderNotFound, match="52/54"):
        run(ad, [{"do": "fill_grid", "table": "#tPKcsbody", "row": 1, "input": "input.calcqty"}], {"sizes": {"44/46": 1}})


def test_expect_value(ad):
    ad.page.fill("input.calcqty >> nth=0", "96")
    run(ad, [{"do": "expect_value", "selector": "input.calcqty >> nth=0", "equals": "96.0", "numeric": True}])
    with pytest.raises(StructuralError):
        run(ad, [{"do": "expect_value", "selector": "input.calcqty >> nth=0", "equals": "95", "numeric": True}])


def test_popups_without_error_are_closed_and_only_error_stops(ad):
    for text, goes_on in (("Data Saved SuccessFully", True), ("Warning: already saved earlier", True), ("Order not saved, duplicate", False),
                          ("Error: order not saved", False)):
        ad.page.evaluate("t => msg(t)", text)
        if goes_on:
            run(ad, [{"do": "popup", "allow": ["saved"]}])
            assert not ad.page.is_visible("#AlertModal")
        else:
            with pytest.raises(StructuralError):
                run(ad, [{"do": "popup", "allow": ["saved"]}])
            ad.page.evaluate("AlertModal.style.display='none'")


def test_select2_tries_the_alternative_label_when_the_first_is_absent(ad):
    run(ad, [{"do": "select2", "selector": "#ddlBuyer", "value": "NO SUCH", "alt": ["ACME GmbH Wien"]}])
    assert ad.page.inner_text("#select2-ddlBuyer-container") == "ACME GmbH Wien"
    with pytest.raises(OrderNotFound):
        run(ad, [{"do": "select2", "selector": "#ddlBuyer", "value": "NO SUCH", "alt": ["ALSO NO"]}])


def test_manual_login_passes_when_already_signed_in_and_stops_when_not(root):
    a = PlaywrightAdapter()
    with pw.sync_playwright() as p:
        b = p.chromium.launch(); a.page = b.new_page(); a.page.set_default_timeout(2000)
        a.cfg["login"] = {"url": "data:text/html,<p>Sales Management</p>", "logged_in": "text=Sales Management", "manual": True, "wait_s": 1}
        a._login()
        a.page.goto("data:text/html,<p>Please log in</p>")
        a.cfg["login"]["url"] = "data:text/html,<p>Please log in</p>"
        with pytest.raises(StructuralError, match="not signed in"):
            a._login()
        b.close()


def test_signed_in_pages_do_not_reopen_the_login_page(root):
    """Opening the login page can sign the person out: when the page already shows the signed-in marker, nothing is navigated."""
    a = PlaywrightAdapter()
    with pw.sync_playwright() as p:
        b = p.chromium.launch(); a.page = b.new_page(); a.page.set_default_timeout(2000)
        a.page.goto("data:text/html,<p>Sales Management</p>")
        a.cfg["login"] = {"url": "data:text/html,<p>LOGIN PAGE</p>", "logged_in": "text=Sales Management", "manual": True, "wait_s": 1}
        a._login()
        assert "Sales Management" in a.page.content() and "LOGIN PAGE" not in a.page.content()
        b.close()


def test_the_erp_address_is_saved_as_server_only():
    from erpflow.envfile import clean_address
    assert clean_address("http://erp.example.org:8080/Login/LoginIndex") == "http://erp.example.org:8080"
    assert clean_address("http://erp.example.org:8080/") == "http://erp.example.org:8080"
    assert clean_address(" erp.example.org:8080 ") == "http://erp.example.org:8080"
    assert clean_address("") == ""
