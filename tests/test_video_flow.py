"""The whole process as the screen recording of the ERP shows it, on a fake page that copies what is VISIBLE there (button words, grey hint
texts, table layout) and deliberately has none of the surveyed internal names after the Style: order list, + on the order's row, Style
Entry page whose style window opens by itself, SHIPMENT INFO, + on the style's row, Shipment Entry with one SAVE for sizes and rates."""
import json
import os
import time

import pytest

from erpflow import paths, settings
from erpflow.erp.dsl import PlaywrightAdapter, _walk_steps, adapter_problems
from test_audit_fixes import one_ready, the_file
from test_stages_and_hiccups import MAPPING, count, go, log, set_values

pw = pytest.importorskip("playwright.sync_api")

# as on the real order list, "Ref No" holds the style code: that row must never be taken for the style's own row
REF = {**MAPPING, "derive": {"ref_no": "{po_number}-{brand_code}-{style_code}"}}

PAGE = """<!doctype html><meta charset=utf-8><p>Sales Management</p><div id=app></div>
<div id=ov style="display:none;position:fixed;inset:0;background:#fff;z-index:9"><span id=AlertlabelFL></span><button id=btnOkR>OK</button></div>
<script>
let S, cur;
const app = document.getElementById('app'), $ = s => document.querySelector(s), $$ = s => [...document.querySelectorAll(s)];
btnOkR.onclick = () => ov.style.display = 'none';
const say = t => { if (t) { AlertlabelFL.textContent = t; ov.style.display = ''; } };
const keep = () => fetch('/state', {method: 'POST', body: JSON.stringify(S)});
const later = f => setTimeout(f, 700);                       // the real pages take a moment
const s2 = (id, value) => `<select id=${id} style="display:none"></select><span class="select2-container"><span class="select2-selection" data-for=${id}>` +
  `<span id="select2-${id}-container">${value || S.filled[id] || '--Select--'}</span></span></span>`;
document.addEventListener('click', e => {
  const sel = e.target.closest('.select2-selection'); if (!sel) return;
  document.getElementById('dd')?.remove();
  const d = document.createElement('div'); d.id = 'dd'; d.style = 'position:fixed;top:0;left:0;background:#eee;z-index:8';
  d.innerHTML = '<input class=select2-search__field><ul></ul>'; document.body.append(d);
  d.firstChild.oninput = () => { const li = document.createElement('li'); li.className = 'select2-results__option'; li.setAttribute('role', 'treeitem');
    li.textContent = d.firstChild.value;
    li.onclick = () => { document.getElementById(`select2-${sel.dataset.for}-container`).textContent = li.textContent; d.remove(); };
    d.lastChild.replaceChildren(li); };
});
async function save(kind, change, then) {
  S.saves.push(kind);
  if (!S.lost.includes(kind)) change();
  await keep();
  if (!S.stays.includes(kind)) then();
  say(S.after[kind]);
}
function list() {
  app.innerHTML = `<button id="AddnewOrd-">ADD NEW ORDER</button>Search: <input type=search aria-controls=tMbody>
    <table id=tMbody><thead><tr><th>Company</th><th>Buyer</th><th>Order No</th><th>Ref No</th><th>PO NO</th><th>Action</th></tr></thead><tbody></tbody></table>
    <input type=button class=btn_bom_act value=ORDER><input type=button class=btn_bom_act value=STYLE><div id=more></div>`;
  const q = $('input[type=search]'), body = $('#tMbody tbody');
  const draw = () => {
    const rows = S.orders.filter(o => !q.value || [o.ref, o.po, o.refNo].some(v => v.includes(q.value)));
    body.innerHTML = rows.length ? '' : '<tr><td colspan=6>No data</td></tr>';
    for (const o of rows) {
      const tr = body.insertRow();
      tr.innerHTML = `<td>ACME CO</td><td>${o.buyer}</td><td>${o.ref}</td><td>${o.refNo}</td><td>${o.po}</td>` +
        `<td><button title=StyleAdd>+</button><button title=Edit>e</button><button>x</button></td>`;
      tr.querySelector('[title=StyleAdd]').onclick = () => { cur = o; later(stylePage); };
    }
  };
  q.oninput = draw; draw();
  $('#AddnewOrd-').onclick = () => {
    $('#more').innerHTML = `<div id=myModal1><input id=txtRefNo>${s2('ddlBuyer')}<input id=txtBuyRefNo><input id=txtQty>${s2('ddlUom')}
      <input id=dtOrderDate><input id=dtRefDate>${s2('ddlShipMode')}${s2('ddlPayment')}${s2('ddlManager')}${s2('ddlMerch')}<button id=btnAdd>SAVE</button></div>`;
    btnAdd.onclick = () => save('order', () => S.orders.push({ref: 'ERP-' + (S.orders.length + 1), po: txtBuyRefNo.value, refNo: txtRefNo.value,
      qty: txtQty.value, buyer: $('#select2-ddlBuyer-container').textContent}), list);
  };
}
function stylePage() {
  const mine = S.styles.filter(s => s.ref === cur.ref);
  let shipMode = false;
  app.innerHTML = `<h3>Style Entry</h3><button>ADD MULTIPLE STYLE ENTRY</button>
    <table><tr><th>Order No</th><th>Style</th><th>Order Qty</th><th>Action</th></tr>${mine.map(s => `<tr><td>${s.ref}</td><td>${s.style}</td><td>${cur.qty}</td>` +
      `<td><button class=plus>+</button><button>e</button><button>x</button></td></tr>`).join('')}</table>
    <button>STYLE</button><button id=zz1>SHIPMENT INFO</button><div id=win></div>`;
  $('#zz1').onclick = () => shipMode = true;
  $$('.plus').forEach(b => b.onclick = () => { if (shipMode) later(shipmentPage); });
  if (!mine.length) later(() => {
    $('#win').innerHTML = `<div style="position:fixed;inset:0;background:#fff;overflow:auto">Add Style Entry ${s2('ddlstyle')}
      <table id=tblcolordetails><tr><th>Combo Color</th><th>Color</th><th>ArticalNo</th><th>Action</th></tr>${S.colours.concat(S.extra).map((c, i) => `<tr><td>${c}</td><td>${c}</td><td>${(S.articles || [])[i] || ''}</td>` +
      `<td><button type=button>e</button><button type=button onclick="this.closest('tr').remove()">x</button></td></tr>`).join('')}</table>
      ${s2('ddlseason')}${s2('ddlCurrencyload')}<input id=txtdesc><input id=txtcertificate><input id=txtquantity value="${cur.qty}">
      <button id=btnAdd>SAVE</button><button id=shut>CLOSE</button></div>`;
    $('#shut').onclick = () => $('#win').innerHTML = '';
    btnAdd.onclick = () => save('style', () => S.styles.push({ref: cur.ref, style: $('#select2-ddlstyle-container').textContent,
      colours: $$('#tblcolordetails tr td:nth-child(2)').map(t => t.textContent)}), stylePage);
    say('Data Loaded SuccessFully');
  });
}
function shipmentPage() {
  const style = S.styles.find(s => s.ref === cur.ref), done = S.ships.find(s => s.ref === cur.ref);
  const ro = v => `<input readonly value="${v}">`;
  app.innerHTML = `<h3>Shipment Entry</h3>Order No ${ro(cur.ref)} Style ${ro(style.style)} Quantity <input disabled id=txtQuantity placeholder="Quantity" value="${cur.qty}"><br>
    <input placeholder="Ass.No"><input placeholder="ShipDate">Destination <span class=select2-container><span class=select2-selection>GERMANY</span></span>
    Port <span class=select2-container><span class=select2-selection>TUTICORIN</span></span><input id=${S.qtyId} placeholder="Quantity"><input placeholder="Dely Date">
    <input placeholder="Allowance" value="50"><input placeholder="Prod Qty" readonly><button class=addline>+</button><div id=lines></div>
    <button>FILL</button><div id=assort></div><div id=detail></div><button class=ok>SAVE</button><button>CLOSE</button>`;
  const box = h => $(`input[placeholder="${h}"]`);
  let mode = 'QTY';
  const qty = {}, rate = {};
  S.colours.forEach(c => { qty[c] = {}; rate[c] = {}; S.sizes.forEach(s => { qty[c][s] = '0'; rate[c][s] = '3.8'; }); });
  const grid = () => {
    $('#assort').innerHTML = `<button class=q>QTY</button><button class=r>RATE</button><table><tr><th>Color</th><th></th>${S.sizes.map(s => `<th>${s}</th>`).join('')}</tr>` +
      S.colours.map(c => `<tr><td>${c}</td><td>${mode}</td>${S.sizes.map(s => `<td><input data-c="${c}" data-s="${s}" value="${(mode === 'QTY' ? qty : rate)[c][s]}"></td>`).join('')}</tr>`).join('') + '</table>';
    $$('#assort input').forEach(i => i.oninput = () => (mode === 'QTY' ? qty : rate)[i.dataset.c][i.dataset.s] = i.value);
    $('#assort .q').onclick = () => { mode = 'QTY'; grid(); };
    $('#assort .r').onclick = () => { mode = 'RATE'; grid(); };
  };
  const detail = data => $('#detail').innerHTML = `<table><thead><tr><th>Color</th><th>Item</th><th>Size</th><th>Quantity</th></tr></thead><tbody>` +
    Object.entries(data).flatMap(([c, o]) => Object.entries(o).map(([s, v]) => `<tr><td>${c}</td><td>X</td><td>${s}</td><td><input value="${v}"></td></tr>`)).join('') + '</tbody></table>';
  if (done) {
    $('#lines').innerHTML = `<table><tr><th>Ship Date</th><th>Quantity</th><th>Action</th></tr><tr><td>${done.shipDate}</td><td>${done.qty}</td><td><button class=edit>e</button></td></tr></table>`;
    $('#lines .edit').onclick = () => { if (!S.noReadback) detail(done.sizes); };
  }
  $('.addline').onclick = () => {
    $('#lines').innerHTML = `<table><tr><td>${box('ShipDate').value}</td><td>${box('Quantity').value}</td></tr></table>`;
    S.typed = {assort: box('Ass.No').value, shipDate: box('ShipDate').value, qty: box('Quantity').value, delDate: box('Dely Date').value, allowance: box('Allowance').value};
    later(grid);
  };
  $('.ok').onclick = () => save('shipment', () => S.ships.push({ref: cur.ref, ...S.typed, sizes: qty, rates: rate}), () => later(() => { stylePage(); say('Data Loaded SuccessFully'); }));
  document.onkeydown = e => { if (e.key === 'Escape') stylePage(); };     // Escape closes the window, as on many such screens
}
fetch('/state').then(r => r.json()).then(s => { S = s; list(); });
</script>"""


class FakeErp:
    def __init__(self):
        self.state = {"orders": [], "styles": [], "ships": [], "saves": [], "after": {"style": "Record saved successfully..."}, "lost": [],
                      "stays": [], "extra": ["Red"], "colours": ["Black", "Blue"], "sizes": ["S", "M"], "noReadback": False, "typed": {}, "qtyId": "txtShipQuantity",
                      "filled": {"ddlShipMode": "SEA", "ddlPayment": "TT", "ddlManager": "M", "ddlMerch": "N"}}

    def serve(self, route):
        if route.request.url.endswith("/state"):
            if route.request.method == "POST":
                self.state = json.loads(route.request.post_data)
            return route.fulfill(status=200, content_type="application/json", body=json.dumps(self.state))
        route.fulfill(status=200, content_type="text/html", body=PAGE)


def shipped():
    (f,) = [p for p in (paths.CODE_ROOT / "config" / "examples").glob("*.json") if "#btnPivotRate" in p.read_text(encoding="utf-8")]
    return json.loads(f.read_text(encoding="utf-8"))


def old_survey_copy():
    """A company's copy of the step file exactly as release 0.7.0 shipped it."""
    cfg = json.loads((paths.CODE_ROOT / "tests" / "fixtures" / "survey_070.json").read_text(encoding="utf-8"))

    def short(steps):
        for step in steps or []:
            if step.get("optional"):
                step["timeout_ms"] = 600
            short(step.get("steps"))
    short(cfg["entry"])
    return cfg


@pytest.fixture
def world(root, monkeypatch, request):
    monkeypatch.setattr(time, "time", lambda t=time.time: t() + 5)
    monkeypatch.setenv("ERP_URL", "http://erp.example.org")
    cfg = json.loads((paths.CONFIG / "settings.json").read_text())
    cfg.update(entry={"adapter": "playwright", "rehearsal": False, "delay_s": 0, "headless": True, "pause_after_first_live": False,
                      "browser_channel": "", "step_timeout_ms": 5000})
    (paths.CONFIG / "settings.json").write_text(json.dumps(cfg))
    settings._cache.update(mtime=None, value=None, root=None)
    steps = old_survey_copy() if getattr(request, "param", "") == "old copy" else shipped()
    (paths.CONFIG / "erp_adapter.json").write_text(json.dumps(steps))
    eng = one_ready(root)
    (paths.CONFIG / "erp_mapping.json").write_text(json.dumps(REF))
    erp = FakeErp()

    class Fake(PlaywrightAdapter):
        def _login(self, fresh=False):
            if fresh:
                self.ctx.route("**/*", erp.serve)
            super()._login(fresh)

        def reachable(self):
            return True
    eng._drop_adapter()
    eng.adapter_factory = Fake
    set_values(eng)
    yield eng, erp
    eng._drop_adapter()


WHOLE = ["Order created", "Style added", "Shipment added", "Rates added"]


@pytest.mark.parametrize("world", ["", "old copy"], indirect=True)
def test_the_whole_process_of_the_recording_with_the_shipped_file_and_with_an_old_site_copy(world):
    eng, erp = world
    f = go(eng)
    assert f["status"] == "entered", f["reason"]
    assert erp.state["saves"] == ["order", "style", "shipment"] and [m for m in log(eng) if m in WHOLE] == WHOLE
    (o,), (st,), (s,) = erp.state["orders"], erp.state["styles"], erp.state["ships"]
    assert (o["po"], o["refNo"], o["qty"]) == ("PO7001", "PO7001-ACM-ST100", "40") and st["colours"] == ["Black", "Blue"]
    assert (s["assort"], s["shipDate"], s["delDate"], s["qty"], s["allowance"]) == ("1", "20/02/2027", "05/02/2027", "40", "50")
    assert s["sizes"] == {"Black": {"S": "10", "M": "20"}, "Blue": {"S": "5", "M": "5"}}
    assert s["rates"] == {"Black": {"S": "4.5", "M": "4.5"}, "Blue": {"S": "4.5", "M": "4.5"}}


def test_a_shipment_save_that_does_not_close_its_window_is_not_called_saved(world):
    eng, erp = world
    erp.state.update(stays=["shipment"], lost=["shipment"])
    f = go(eng)
    assert f["status"] != "entered" and "shipment was not saved as far as the screen shows" in f["reason"], f["reason"]
    assert count(erp, "shipment") == 1


def test_an_order_that_cannot_be_read_back_is_flagged_and_the_batch_goes_on(world):
    eng, erp = world
    cfg = json.loads((paths.CONFIG / "settings.json").read_text())
    cfg["entry"].pop("pause_on_failure", None)                      # the shipped default: works on its own
    (paths.CONFIG / "settings.json").write_text(json.dumps(cfg))
    settings._cache.update(mtime=None, value=None, root=None)
    erp.state["noReadback"] = True
    f = go(eng)
    assert f["status"] == "needs_review" and f["reason"].startswith("ENTERED IN THE ERP, NOT CHECKED"), f["reason"]
    assert eng.run_state() != "paused" and erp.state["saves"] == ["order", "style", "shipment"]
    assert eng.stage_state(f["id"]) == {"saved": ["Order", "Style", "Shipment"], "unsure": [], "staged": True}


@pytest.mark.parametrize("broken", ["no button", "button does nothing"])
def test_a_rate_button_that_is_missing_never_stops_the_order_and_quantities_stay_right(world, broken, monkeypatch):
    eng, erp = world
    page = PAGE.replace("<button class=r>RATE</button>", "" if broken == "no button" else "<button class=r2>RATE</button>")
    page = page.replace("$('#assort .r').onclick", "($('#assort .r') || {}).onclick")
    monkeypatch.setitem(globals(), "PAGE", page)
    f = go(eng)
    assert f["status"] == "needs_review" and f["reason"].startswith("ENTERED IN THE ERP, CHECK THE RATES"), f["reason"]
    assert erp.state["saves"] == ["order", "style", "shipment"] and eng.run_state() != "paused"
    assert erp.state["ships"][0]["sizes"] == {"Black": {"S": "10", "M": "20"}, "Blue": {"S": "5", "M": "5"}}


def test_a_half_entered_order_continues_from_the_shipment(world):
    eng, erp = world
    erp.state["orders"] = [{"ref": "ERP-1", "po": "PO7001", "refNo": "PO7001-ACM-ST100", "qty": "40", "buyer": "ACME BUYER"}]
    erp.state["styles"] = [{"ref": "ERP-1", "style": "ST100", "colours": ["Black", "Blue"]}]
    fid = the_file(eng)["id"]
    for n, stage in ((0, "post"), (1, "style")):
        eng._line_hook(fid)("intent", n, stage)
        eng._line_hook(fid)("saved", n, stage)
    f = go(eng)
    assert f["status"] == "entered", f["reason"]
    assert erp.state["saves"] == ["shipment"]                       # the order and style are never typed again


def test_the_shipped_step_file_is_safe():
    cfg = shipped()
    assert adapter_problems(cfg) == [] and [s["name"] for s in _walk_steps(cfg["entry"]) if s.get("do") == "stage"] == ["post", "style", "shipment"]


@pytest.mark.parametrize("change", ["as shipped", "own address", "other style Save button"])
def test_an_update_is_not_refused_because_of_an_older_step_file_in_site(root, change):
    """The office PC's update was undone: the self-check judged the site/ file as it lies on disk, not as the program runs it."""
    from erpflow import selfcheck
    cfg = json.loads((paths.CODE_ROOT / "tests" / "fixtures" / "survey_070.json").read_text(encoding="utf-8"))
    assert adapter_problems(json.loads(json.dumps(cfg)))                     # on disk it does not meet today's rules ...
    if change == "own address":
        cfg["base_url"] = "http://erp.example.org"
    if change == "other style Save button":
        [s for s in _walk_steps(cfg["entry"]) if s.get("commit")][1]["selector"] = "#theirOwnSave"
    paths.SITE.mkdir(parents=True, exist_ok=True)
    (paths.SITE / "erp_adapter.json").write_text(json.dumps(cfg), encoding="utf-8")
    assert selfcheck.problems() == []                                          # ... and the update goes through
    a = PlaywrightAdapter()
    assert a.stage_names == ["post", "style", "shipment"]


@pytest.mark.parametrize("name", ["txtShipQuantity", "renamed"])
def test_a_switched_off_box_with_the_same_hint_text_is_never_chosen(world, name):
    """The real ERP's first order stopped here: two boxes say "Quantity", one of them switched off."""
    eng, erp = world
    erp.state["qtyId"] = name                                    # also when the surveyed name is wrong: the one box that takes typing
    f = go(eng)
    assert f["status"] == "entered", f["reason"]
    assert erp.state["ships"][0]["qty"] == "40"


def test_claude_may_say_which_of_several_matching_boxes_is_meant(root):
    a = PlaywrightAdapter()
    with pw.sync_playwright() as p:
        b = p.chromium.launch()
        a.page = b.new_page()
        a.page.set_default_timeout(1000)
        a.page.set_content("<input placeholder=Quantity id=one><input placeholder=Quantity id=two>")
        step = {"do": "fill", "selector": "#none", "try": ["input[placeholder=Quantity]"], "value": "7"}
        state = {"rehearsal": False, "committed": False, "abort": None, "vars": {}}
        with pytest.raises(Exception, match="Quantity|#none"):                      # two to choose from: nothing is typed by guess
            a._steps([step], {}, dict(state))
        assert a.page.input_value("#one") == a.page.input_value("#two") == ""
        a.on_stuck = lambda info: {"saved": "no", "action": "retry_step", "message_is_harmless": False, "reason": "the second", "selector": "#two"}
        a._keep_selector = lambda *x: None
        a._steps([step], {}, dict(state))
        assert (a.page.input_value("#one"), a.page.input_value("#two")) == ("", "7")
        b.close()


def test_before_each_save_the_check_gets_exactly_what_the_program_filled(world):
    eng, erp = world
    cfg = json.loads((paths.CONFIG / "settings.json").read_text())
    cfg["first_entry_check"] = True
    (paths.CONFIG / "settings.json").write_text(json.dumps(cfg))
    settings._cache.update(mtime=None, value=None, root=None)
    seen = []
    eng.check_ready = lambda: None
    eng.checker = lambda db, system, prompt, schema: seen.append(prompt) or {"ok": True, "problems": []}
    f = go(eng)
    assert f["status"] == "entered", f["reason"]
    filled = [p.split("(judge only these)")[1].split("ERP STEP ABOUT TO BE SAVED")[0] for p in seen]
    assert len(filled) == 3 and "#txtQty" in filled[0] and "ST100" in filled[1] and "grid" not in filled[1]
    assert "sizes grid" in filled[2] and "rates grid" in filled[2] and "4.5" in filled[2]


def test_a_style_that_did_not_save_is_not_seen_in_the_order_lists_ref_no(world):
    eng, erp = world
    erp.state["lost"] = ["style"]
    f = go(eng)
    assert f["status"] != "entered" and "style was not found" in f["reason"], f["reason"]
    assert erp.state["saves"] == ["order", "style"] and "Style" not in eng.stage_state(f["id"])["saved"]


def test_pages_of_an_order_that_went_in_are_learned_and_a_repair_must_still_work_on_them(world, tmp_path):
    from erpflow import selffix
    eng, erp = world
    cfg = json.loads((paths.CONFIG / "settings.json").read_text())
    cfg["self_fix"] = True
    cfg["entry"]["browser_channel"] = os.environ.get("ERPFLOW_TEST_CHANNEL", "")          # the replay is a program of its own
    (paths.CONFIG / "settings.json").write_text(json.dumps(cfg))
    settings._cache.update(mtime=None, value=None, root=None)
    f = go(eng)
    assert f["status"] == "entered", f["reason"]
    eng._drop_adapter()
    pages = [json.loads(p.read_text(encoding="utf-8")) for p in selffix.pages_dir().glob("*.json")]
    labels = {p["key"][2] for p in pages}
    assert {"the Add order button", "the SHIPMENT INFO button", "Quantity", "SAVE"} <= labels, labels
    step_file = (paths.CONFIG / "erp_adapter.json").resolve()
    seen = selffix._replay_in(paths.CODE_ROOT, step_file, [], tmp_path)
    bad = [json.loads((selffix.pages_dir() / n).read_text(encoding="utf-8"))["key"] for n, ok in seen.items() if not ok]
    assert not bad, f"the unchanged program fails {len(bad)} of {len(seen)} learned pages: {bad}"
    want = {"page": {"step_key": ["shipment", "click", "something else"]}}
    selffix.check_learned(want, paths.CODE_ROOT, paths.CODE_ROOT, [], [], tmp_path)
    broken = [{"stage": "shipment", "match": {"do": "click", "label": "the SHIPMENT INFO button"},
               "set": {"selector": "#nowhere", "try": ["#nowhere-either"]}}]
    with pytest.raises(selffix.Refused, match="stops something that works today: the SHIPMENT INFO button"):
        selffix.check_learned(want, paths.CODE_ROOT, paths.CODE_ROOT, [], broken, tmp_path)


@pytest.mark.parametrize("on_the_sheet", [True, False])
def test_of_two_articles_of_one_colour_only_the_one_on_the_order_sheet_stays(world, on_the_sheet):
    eng, erp = world
    erp.state.update(extra=["Black"], articles=["824700", "824701", ""])             # a second Black article the order does not have
    if on_the_sheet:
        ex = json.loads(the_file(eng)["extracted_json"])
        ex["lines"] = [{**line, "article_no": n} for line, n in zip(ex["lines"], ("824700", "824701"))]
        eng.db.set_file(the_file(eng)["id"], "ready", extracted_json=json.dumps(ex))
    f = go(eng)
    if on_the_sheet:
        assert f["status"] == "entered", f["reason"]
        assert erp.state["styles"][0]["colours"] == ["Black", "Blue"]
    else:                                                     # nothing says which one: nobody guesses
        assert f["status"] != "entered" and "colours" in f["reason"] and erp.state["styles"] == [], f["reason"]
