"""Order, Style, Shipment, Rate on a fake ERP page that copies the selectors of the surveyed-ERP example step file, driven by that file
through the real adapter and engine. The page is a GUESS of the real ERP: these tests prove the program's behaviour, not the selectors.

The rules under test: a file is "entered" only after all four steps and the read-back; a step whose Save was pressed is never typed again;
nothing loops; every stop says where it stopped."""
import json
import time

import pytest

from erpflow import paths, settings
from erpflow.erp.base import StructuralError
from erpflow.erp.dsl import PlaywrightAdapter, _walk_steps, adapter_problems
from test_audit_fixes import one_ready, the_file

pw = pytest.importorskip("playwright.sync_api")

PAGE = """<!doctype html><meta charset=utf-8><p>Sales Management</p><div id=app></div>
<div id=ov style="display:none;position:fixed;inset:0;background:#fff;z-index:9"><span id=AlertlabelFL></span><button id=btnOkR>OK</button></div>
<script>
let S, cur;
const app = document.getElementById('app'), $ = s => document.querySelector(s);
btnOkR.onclick = () => ov.style.display = 'none';
const say = t => { if (t) { AlertlabelFL.textContent = t; ov.style.display = ''; } };
const keep = () => fetch('/state', {method: 'POST', body: JSON.stringify(S)});
const hidden = k => S.hide.includes(k);
const s2 = id => `<select id=${id} style="display:none"></select><span class="select2-container"><span class="select2-selection" data-for=${id}>` +
  `<span id="select2-${id}-container">${S.filled[id] || '--Select--'}</span></span></span>`;
document.addEventListener('click', e => {
  const sel = e.target.closest('.select2-selection'); if (!sel) return;
  document.getElementById('dd')?.remove();
  const d = document.createElement('div'); d.id = 'dd';
  d.innerHTML = '<input class=select2-search__field><ul></ul>'; document.body.append(d);
  d.firstChild.oninput = () => { const li = document.createElement('li'); li.className = 'select2-results__option'; li.setAttribute('role', 'treeitem');
    li.textContent = d.firstChild.value;
    li.onclick = () => { document.getElementById(`select2-${sel.dataset.for}-container`).textContent = li.textContent; d.remove(); };
    d.lastChild.replaceChildren(li); };
});
async function save(kind, change) {
  S.saves.push(kind);
  if (!S.lost.includes(kind)) change();
  await keep();
  say(kind in S.after ? S.after[kind] : 'Data Saved SuccessFully');
}
function list() {
  app.innerHTML = `${hidden('AddOrder') ? '' : '<button id="AddnewOrd-">Add order</button>'}<input type=search aria-controls=tMbody>
    <table id=tMbody><tbody></tbody></table><div id=more></div>`;
  const q = $('input[type=search]'), body = $('#tMbody tbody');
  const draw = () => {
    const rows = S.orders.filter(o => !q.value || [o.ref, o.po, o.refNo || ''].some(v => v.includes(q.value)));    // searches every column
    body.innerHTML = rows.length ? '' : '<tr><td colspan=6>No data</td></tr>';
    for (const o of rows) {
      const tr = body.insertRow();
      tr.innerHTML = `<td><input type=button class=btn_bom_act value=Act><span hidden><button title=StyleAdd>S</button>` +
        `${hidden('Edit') ? '' : '<button title=Edit>E</button>'}</span></td><td>ACME CO</td><td>${o.ref}</td><td>${o.refNo}</td><td>${o.po}</td><td>${o.buyer}</td>`;
      tr.querySelector('.btn_bom_act').onclick = () => tr.querySelector('span').hidden = false;
      tr.querySelector('[title=StyleAdd]').onclick = () => { cur = o; style(); say('Data Loaded SuccessFully'); };
      const edit = tr.querySelector('[title=Edit]'); if (edit) edit.onclick = () => { cur = o; editView(); say('Data Loaded SuccessFully'); };
    }
  };
  q.oninput = draw; draw();
  const add = document.getElementById('AddnewOrd-');
  if (add) add.onclick = () => {
    $('#more').innerHTML = `<div id=myModal1><input id=txtRefNo>${s2('ddlBuyer')}<input id=txtBuyRefNo><input id=txtQty>${s2('ddlUom')}
      <input id=dtOrderDate><input id=dtRefDate>${s2('ddlShipMode')}${s2('ddlPayment')}${s2('ddlManager')}${s2('ddlMerch')}<button id=btnAdd>Add</button></div>`;
    btnAdd.onclick = () => save('order', () => S.orders.push({ref: 'ERP-' + (S.orders.length + 1), po: txtBuyRefNo.value, refNo: txtRefNo.value,
      qty: txtQty.value, orderDate: dtOrderDate.value, buyer: $('#select2-ddlBuyer-container').textContent}));
  };
}
function style() {
  app.innerHTML = `${s2('ddlstyle')}<table id=tblcolordetails><tr><th>Combo Color</th><th>Color</th><th>Action</th></tr>${S.colours.concat(S.extra).map(c => `<tr><td>${c}</td><td>${c}</td>` +
    `<td><button type=button>edit</button><button type=button onclick="this.closest('tr').remove()">x</button></td></tr>`).join('')}</table>
    ${s2('ddlseason')}${s2('ddlCurrencyload')}<input id=txtdesc><input id=txtcertificate><input id=txtquantity value="${cur.qty}"><button id=btnAdd>Add</button>`;
  btnAdd.onclick = () => save('style', () => S.styles.push({ref: cur.ref, style: $('#select2-ddlstyle-container').textContent,
    colours: [...document.querySelectorAll('#tblcolordetails tr td:nth-child(2)')].map(t => t.textContent)}));
}
const grid = (cls, values, extra) => `<table id=tPKcsbody><tr><th>Color</th><th></th>${S.sizes.map(s => `<th>${s}</th>`).join('')}</tr>${extra}` +
  S.colours.map(c => `<tr><td>${c}</td><td></td>${S.sizes.map(s => `<td><input class=${cls} data-c="${c}" data-s="${s}" value="${values(c, s)}"></td>`).join('')}</tr>`).join('') + '</table>';
const boxes = cls => { const out = {}; document.querySelectorAll('input.' + cls).forEach(i => (out[i.dataset.c] ||= {})[i.dataset.s] = i.value); return out; };
function editView() {
  app.innerHTML = `<input id=txtRefNo value="${cur.refNo}"><table>${S.styles.filter(s => s.ref === cur.ref).map(s => `<tr><td>${s.style}</td></tr>`).join('')}</table>
    <button id=${S.ids.addship || 'addship'}>Shipment</button><div id=ship></div>`;
  document.getElementById(S.ids.addship || 'addship').onclick = () => {
    const done = S.ships.find(s => s.ref === cur.ref);
    $('#ship').innerHTML = `<button title=ShipAdd>+</button>${done ? '<button id=Editbtnship>Edit shipment</button>' : ''}<div id=panel></div>`;
    $('#panel').innerHTML = `<input id=txtAssort><input id=txtShipDate>${s2('ddlDest')}${s2('ddlPort')}<input id=txtShipQuantity><input id=txtallowance>
      <input id=txtdeldate><button class=btn-success>FILL</button><button id=btnShipAdd title=Add>+</button><button id=btnPivotRate>RATE</button><div id=g></div><input id=txttot>
      ${hidden('Add') ? '' : `<button id=${S.ids.add || 'Add'}>Add</button>`}`;
    let typed = null;
    btnPivotRate.onclick = () => { typed = boxes('calcqty'); $('#g').innerHTML = grid('txtshiprate', () => '3.8', ''); };
    btnShipAdd.onclick = () => { $('#g').innerHTML = grid('calcqty', () => '', '');
      $('#g').oninput = () => txttot.value = [...document.querySelectorAll('input.calcqty')].reduce((a, i) => a + Number(i.value || 0), 0); };
    const add = document.getElementById(S.ids.add || 'Add');
    if (add) add.onclick = () => save('shipment', () => S.ships.push({ref: cur.ref, sizes: typed || boxes('calcqty'), rates: typed ? boxes('txtshiprate') : null, assort: txtAssort.value,
      dest: $('#select2-ddlDest-container').textContent, shipDate: txtShipDate.value, delDate: txtdeldate.value}));
    if (done) Editbtnship.onclick = () => {
      $('#panel').innerHTML = `<table><tbody id=tPKbody>${Object.entries(done.sizes).map(([c, o]) => Object.entries(o).map(([s, q]) =>
        `<tr><td></td><td>${c}</td><td>${s}</td><td><input id=txtshipQty value="${q}"></td></tr>`).join('')).join('')}</tbody></table>
        <button id=btnPivotRate>Rate</button><div id=g></div><button id=Update>Update</button>`;
      btnPivotRate.onclick = () => $('#g').innerHTML = grid('txtshiprate', (c, s) => done.rates ? done.rates[c][s] : '',
        '<tr><td></td><td></td>' + S.sizes.map(() => '<td>rate</td>').join('') + '</tr>');
      Update.onclick = () => save('rate', () => { done.rates = boxes('txtshiprate');
        if (S.rateBug) for (const c in done.rates) for (const s in done.rates[c]) done.rates[c][s] = '9'; });
    };
  };
}
fetch('/state').then(r => r.json()).then(s => { S = s; list(); });
</script>"""


class FakeErp:
    def __init__(self):
        self.state = {"orders": [], "styles": [], "ships": [], "saves": [], "after": {}, "lost": [], "hide": [], "ids": {}, "extra": [], "rateBug": False,
                      "colours": ["Black", "Blue"], "sizes": ["S", "M"],
                      "filled": {"ddlShipMode": "SEA", "ddlPayment": "TT", "ddlManager": "M", "ddlMerch": "N"}}

    def serve(self, route):
        if route.request.url.endswith("/state"):
            if route.request.method == "POST":
                self.state = json.loads(route.request.post_data)
            return route.fulfill(status=200, content_type="application/json", body=json.dumps(self.state))
        route.fulfill(status=200, content_type="text/html", body=PAGE)


HEADER = {"buyer": "ACME Apparel", "po_number": "PO7001", "brand_text": "acme", "po_date": "2026-11-02", "ship_date": "2027-02-20", "season": "12/27", "currency": "EUR"}
LINES = [{"style": "ST100", "colour": "Black", "sizes": {"S": 10, "M": 20}, "qty": 30, "unit_price": 4.5},
         {"style": "ST100", "colour": "Blue", "sizes": {"S": 5, "M": 5}, "qty": 10, "unit_price": 4.5}]
MAPPING = {"brands": {"acme": {"match": ["acme"], "code": "ACM", "buyer": "ACME BUYER"}}, "currency": {"EUR": "EURO"},
           "defaults": {"destination": "GERMANY", "load_port": "TUTICORIN", "assort_no": "1"}, "derive": {"ref_no": "{po_number}-{brand_code}"}}
FOUR = ["Order created", "Style added", "Shipment added", "Rates added"]
ALL_SAVES = ["order", "style", "shipment", "rate"]


def example_steps():
    """A four-stage step file (tests/fixtures), its waits for optional things shortened."""
    cfg = json.loads((paths.CODE_ROOT / "tests" / "fixtures" / "staged_flow.json").read_text(encoding="utf-8"))

    def short(steps):
        for s in steps or []:
            if s.get("optional"):
                s["timeout_ms"] = 400
            short(s.get("steps"))
    for part in ("find_order", "open_new", "open_existing", "entry"):
        short(cfg[part])
    short(cfg["readback"]["steps"])
    return cfg


@pytest.fixture
def world(root, monkeypatch):
    monkeypatch.setattr(time, "time", lambda t=time.time: t() + 5)
    monkeypatch.setenv("ERP_URL", "http://erp.example.org")
    cfg = json.loads((paths.CONFIG / "settings.json").read_text())
    cfg.update(entry={"adapter": "playwright", "rehearsal": False, "delay_s": 0, "headless": True, "pause_after_first_live": False,
                      "browser_channel": "", "step_timeout_ms": 3000, "pause_on_failure": True})
    (paths.CONFIG / "settings.json").write_text(json.dumps(cfg))
    settings._cache.update(mtime=None, value=None, root=None)
    (paths.CONFIG / "erp_adapter.json").write_text(json.dumps(example_steps()))
    eng = one_ready(root)
    (paths.CONFIG / "erp_mapping.json").write_text(json.dumps(MAPPING))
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


def set_values(eng, **header):
    ex = json.loads(the_file(eng)["extracted_json"])
    ex.update(header={**HEADER, **header}, lines=LINES, totals={}, warnings=[], low_conf=[])
    eng.db.set_file(the_file(eng)["id"], "ready", extracted_json=json.dumps(ex))


def log(eng):
    return [r["msg"] for r in eng.db.all("SELECT msg FROM events ORDER BY id")]


def go(eng):
    if eng.run_state() == "paused":
        eng.batch_resume()
    eng.enter_next()
    return the_file(eng)


def approve_and_go(eng):
    assert eng.review_file(the_file(eng)["id"], "approve", override=True) == []
    return go(eng)


def count(erp, kind):
    return erp.state["saves"].count(kind)


def test_a_full_order_goes_through_all_four_steps_and_is_read_back(world):
    eng, erp = world
    f = go(eng)
    assert f["status"] == "entered", f["reason"]
    assert erp.state["saves"] == ALL_SAVES
    assert [m for m in log(eng) if m in FOUR] == FOUR
    assert 'ERP message: "Data Saved SuccessFully"' in log(eng)
    (o,), (s,) = erp.state["orders"], erp.state["ships"]
    assert (o["po"], o["refNo"], o["qty"], o["orderDate"], o["buyer"]) == ("PO7001", "PO7001-ACM", "40", "02/11/2026", "ACME BUYER")
    assert (s["assort"], s["dest"], s["shipDate"], s["delDate"]) == ("1", "GERMANY", "20/02/2027", "05/02/2027")
    assert s["sizes"] == {"Black": {"S": "10", "M": "20"}, "Blue": {"S": "5", "M": "5"}} and s["rates"]["Blue"]["M"] == "4.5"


def test_no_message_at_all_after_any_save_is_not_an_error(world):
    """The real ERP: Add Order just closes the form and the order appears in the list."""
    eng, erp = world
    erp.state["after"] = dict.fromkeys(ALL_SAVES)
    f = go(eng)
    assert f["status"] == "entered", f["reason"]
    assert erp.state["saves"] == ALL_SAVES and [m for m in log(eng) if m in FOUR] == FOUR


def test_a_message_that_reads_like_done_is_accepted_and_logged(world):
    eng, erp = world
    erp.state["after"] = {"order": "Order added", "style": "Planning has been made", "shipment": "Shipment has been made",
                          "rate": "Updated Successfully"}
    f = go(eng)
    assert f["status"] == "entered", f["reason"]
    assert 'ERP message: "Planning has been made"' in log(eng)


@pytest.mark.parametrize("text", ["Error: style could not be stored", "Style already exists", "Unable to add the style",
                                  "Record booked under number 77"])
def test_a_refusing_or_unknown_message_after_save_stops_with_its_exact_words(world, text):
    eng, erp = world
    erp.state["after"] = {"style": text}
    f = go(eng)
    assert f["status"] == "needs_review" and text in f["reason"] and "Style stage" in f["reason"] and "AFTER Save" in f["reason"]
    assert "The order is created in the ERP. Style may or may not be saved. Shipment and Rates are not entered yet." in f["reason"], f["reason"]
    assert "carry on" in f["reason"] and "line(s)" not in f["reason"] and eng.run_state() == "paused"
    assert f'ERP message: "{text}"' in log(eng) and count(erp, "shipment") == 0
    assert eng.stage_state(f["id"])["unsure"] == ["Style"]
    assert eng.db.one("SELECT screenshot FROM entries WHERE ok=0")["screenshot"]


def test_an_order_that_is_in_the_list_is_never_reported_as_maybe_created(world):
    eng, erp = world
    erp.state["after"] = {"order": "Something odd happened 12"}
    f = go(eng)
    assert "The order is created in the ERP. Style, Shipment and Rates are not entered yet." in f["reason"], f["reason"]
    assert "may or may not" not in f["reason"] and eng.stage_state(f["id"])["unsure"] == []
    f = approve_and_go(eng)
    assert f["status"] == "entered" and erp.state["saves"] == ALL_SAVES, f["reason"]


def test_a_style_that_cannot_be_seen_then_carry_on_runs_shipment_and_never_types_the_style_again(world):
    eng, erp = world
    erp.state.update(after={"style": None}, lost=["style"])    # no message, and the style is not on the order
    f = go(eng)
    assert f["status"] == "needs_review" and "The style was not found on the order in the ERP after pressing Add" in f["reason"], f["reason"]
    assert count(erp, "style") == 1 and eng.stage_state(f["id"])["unsure"] == ["Style"]
    f = approve_and_go(eng)                                    # plain approve: no proof, so nothing is typed again
    assert f["status"] == "needs_review" and "Style (line 1) may or may not be saved" in f["reason"] and count(erp, "style") == 1, f["reason"]
    erp.state["styles"].append({"ref": "ERP-1", "style": "ST100"})          # the person added it in the ERP by hand
    from fastapi.testclient import TestClient
    from erpflow.server import create_app
    c = TestClient(create_app(eng, start_threads=False))       # no "with": closing the app would close the browser from another thread
    assert c.get(f"/api/files/{f['id']}").json()["stages"]["unsure"] == ["Style"]
    assert c.post(f"/api/files/{f['id']}/carry-on").status_code == 200
    assert c.post(f"/api/files/{f['id']}/carry-on").status_code == 400
    assert the_file(eng)["status"] == "ready"
    f = go(eng)
    assert f["status"] == "entered", f["reason"]
    assert erp.state["saves"] == ALL_SAVES                     # each Save exactly once


@pytest.mark.parametrize("answer", [None, "Data Saved SuccessFully"])
def test_an_order_that_never_appears_is_reported_and_never_posted_a_second_time(world, answer):
    eng, erp = world
    erp.state.update(after={"order": answer}, lost=["order"])          # even a "saved" message is not believed if nothing is there
    f = go(eng)
    assert "The order was not found in the ERP list after pressing Add" in f["reason"], f["reason"]
    assert eng.stage_state(f["id"])["unsure"] == ["Order"]
    f = approve_and_go(eng)
    assert count(erp, "order") == 1 and f["status"] == "needs_review" and "Save was pressed" in f["reason"]
    approve_and_go(eng)
    assert count(erp, "order") == 1 and eng.run_state() == "paused" and "twice" in eng.active_batch()["pause_reason"]


def test_a_missing_save_button_is_named_marks_nothing_and_the_half_saved_order_still_continues(world):
    """The reported loop: Style saved, Shipment never completes. A half-saved order cannot be read back; it must still continue."""
    eng, erp = world
    erp.state["hide"] = ["Add"]
    f = go(eng)
    assert f["status"] == "needs_review" and "Shipment stage, pressing SAVE, did not find it (#Add)" in f["reason"], f["reason"]
    assert eng.stage_state(f["id"]) == {"saved": ["Order", "Style"], "unsure": [], "staged": True}
    assert "The order is created in the ERP. Style is entered. Shipment and Rates are not entered yet." in f["reason"], f["reason"]
    erp.state["hide"] = []
    f = approve_and_go(eng)
    assert f["status"] == "entered", f["reason"]
    assert erp.state["saves"] == ALL_SAVES
    assert "Style: already saved in the ERP, not typed again" in log(eng)


def test_the_same_step_failing_twice_after_a_save_stops_the_batch(world):
    eng, erp = world
    erp.state["hide"] = ["Add"]
    f = go(eng)
    assert f["status"] == "needs_review" and "Shipment stage, pressing SAVE, did not find it" in f["reason"], f["reason"]
    f = approve_and_go(eng)
    assert f["status"] == "needs_review" and eng.run_state() == "paused" and "twice" in eng.active_batch()["pause_reason"]
    assert "pressing SAVE" in eng.active_batch()["pause_reason"]
    assert eng.enter_next() is False and erp.state["saves"] == ["order", "style"]


def test_the_style_is_seen_however_the_edit_screen_shows_it_but_never_in_the_order_list(root):
    a = PlaywrightAdapter()
    step = {"do": "expect_shown", "value": "{style_code}", "not_in": "#tMbody"}
    with pw.sync_playwright() as p:
        b = p.chromium.launch()
        a.page = b.new_page()

        def look(html):
            a.page.set_content(html)
            a._steps([{**step, "timeout_ms": 300}], {"style_code": "ST100"},
                     {"rehearsal": False, "committed": True, "abort": None, "vars": {}}, check_commit=False)
        for shown in ("<table><tr><td>ST100 (12)</td></tr></table>", "<input value='st100'>", "<select><option selected>ST100</option></select>",
                      "<div><span>Style: ST100</span></div>"):
            look(shown)
        for absent in ("<table id=tMbody><tr><td>PO1-ACM-ST100</td></tr></table>", "<div style='display:none'>ST100</div>",
                       "<select><option>--</option><option>ST100</option></select>", "<input type=hidden value=ST100>", "<p>ST10</p>"):
            with pytest.raises(StructuralError):
                look(absent)
        b.close()


def test_the_same_step_failing_twice_before_any_save_is_not_tried_a_third_time(world):
    eng, erp = world
    erp.state["hide"] = ["AddOrder"]
    f = go(eng)
    assert f["status"] == "ready" and "Order stage, pressing the Add order button, did not find it" in f["reason"], f["reason"]
    f = go(eng)
    assert f["status"] == "needs_review" and "twice" in f["reason"] and eng.run_state() == "paused"
    assert eng.enter_next() is False and erp.state["saves"] == [] and eng.db.one("SELECT COUNT(*) n FROM entries")["n"] == 2


def test_rates_that_the_erp_shows_differently_are_not_called_entered(world):
    eng, erp = world
    erp.state["rateBug"] = True
    f = go(eng)
    assert f["status"] == "needs_review" and "The rates were not found on the shipment" in f["reason"] and "4.5" in f["reason"], f["reason"]
    f = approve_and_go(eng)
    assert f["status"] == "needs_review" and erp.state["saves"] == ALL_SAVES      # looked again, saved nothing again


def test_an_erp_default_left_empty_stops_before_the_order_save(world):
    eng, erp = world
    del erp.state["filled"]["ddlPayment"]
    f = go(eng)
    assert "Payment is empty in the ERP form" in f["reason"] and erp.state["saves"] == [] and eng.stage_state(f["id"])["saved"] == []


@pytest.mark.parametrize("header, words, box", [({"po_date": ""}, "Order Date", "po_date"), ({"ship_date": ""}, "Ship Date", "ship_date")])
def test_an_empty_required_value_stops_before_anything_is_typed_and_is_named(world, header, words, box):
    eng, erp = world
    set_values(eng, **header)
    f = go(eng)
    assert f["status"] == "needs_review" and words in f["reason"] and "Nothing was typed" in f["reason"], f["reason"]
    assert erp.state["saves"] == [] and eng.db.all("SELECT * FROM line_commits") == []
    assert box in json.loads(f["extracted_json"])["missing"]                 # the review form offers a box for it


@pytest.mark.parametrize("filled", [True, False])
def test_a_season_the_order_does_not_give_is_left_to_the_erp_and_must_be_there(world, filled):
    eng, erp = world
    if filled:
        erp.state["filled"]["ddlseason"] = "157"
    set_values(eng, season="")
    f = go(eng)
    if filled:
        assert f["status"] == "entered", f["reason"]
    else:
        assert "Season is empty in the ERP form" in f["reason"] and count(erp, "style") == 0, f["reason"]


def test_description_and_certification_may_be_empty_but_a_missing_mapping_value_is_named(root):
    (paths.CONFIG / "erp_adapter.json").write_text(json.dumps(example_steps()))
    a = PlaywrightAdapter()
    line = {"style_option": "ST100", "qty": 1, "sizes": {"S": 1}, "rate": 2.0, "description": "", "certification": ""}
    header = {"buyer_label": "B", "ref_no": "R", "po_number": "P", "order_qty": 1, "unit_label": "PCS", "po_date": "2026-11-02",
              "season_no": "1", "currency_label": "EURO", "assort_no": "1", "ship_date": "2027-01-01", "destination": "D",
              "load_port": "L", "allowance": "0", "del_date": "2026-12-15"}
    assert a.missing_values({"header": header, "lines": [line]}) == []
    gone = {**header, "ref_no": "", "load_port": None}
    assert [n for n, _ in a.missing_values({"header": gone, "lines": [{**line, "sizes": {}}]})] == ["ref_no", "load_port", "sizes"]


def test_a_save_click_may_never_be_optional_or_outside_a_stage(root):
    cfg = example_steps()
    assert adapter_problems(cfg) == []
    cfg["entry"].append({"do": "click", "selector": "#x", "commit": True, "optional": True})
    bad = " ".join(adapter_problems(cfg))
    assert "optional" in bad and "inside a stage" in bad


def test_a_step_file_copied_before_this_version_gets_the_look_after_save_steps(root):
    """The office PC keeps its own copy of the step file: it has no "verify" blocks and its message steps are not optional."""
    cfg = example_steps()
    cfg.pop("flow")

    def old(steps):
        for s in steps or []:
            s.pop("verify", None)
            s.pop("missing", None)
            if s.get("do") == "popup":
                s.pop("optional", None)
            old(s.get("steps"))
    old(cfg["entry"])
    (paths.CONFIG / "erp_adapter.json").write_text(json.dumps(cfg))
    a = PlaywrightAdapter()
    stages = [s for s in _walk_steps(a.cfg["entry"]) if s.get("do") == "stage"]
    assert [s["name"] for s in stages] == a.stage_names == ["post", "style", "shipment"] and all(s["verify"] for s in stages)
    for s in _walk_steps(cfg["entry"]):                        # a changed Save button: nothing fits, so the program says what is missing
        if s.get("commit"):
            s["selector"] = "#somethingElse"
    (paths.CONFIG / "erp_adapter.json").write_text(json.dumps(cfg).replace("#tMbody", "#anotherErpsList"))      # not this ERP
    with pytest.raises(StructuralError, match='needs "verify" steps'):
        PlaywrightAdapter()


def test_a_save_button_that_cannot_be_pressed_is_not_written_down_as_pressed(root):
    a = PlaywrightAdapter()
    pressed = []
    with pw.sync_playwright() as p:
        b = p.chromium.launch()
        a.page = b.new_page()
        a.page.set_default_timeout(1000)
        a.page.set_content("<button id=save disabled>Save</button>")
        with pytest.raises(StructuralError, match=r"did not find it \(#save\). Save was NOT pressed"):
            a._steps([{"do": "click", "selector": "#save", "commit": True}], {},
                     {"rehearsal": False, "committed": False, "abort": None, "vars": {}, "hook": lambda *x: pressed.append(x)})
        assert pressed == []
        b.close()


# ------------------------------------------------------------------ what the screen recording of the real ERP showed
def test_colours_the_order_does_not_have_are_taken_off_the_style_form(world):
    eng, erp = world
    erp.state["extra"] = ["Red", "Green"]
    f = go(eng)
    assert f["status"] == "entered", f["reason"]
    assert erp.state["styles"][0]["colours"] == ["Black", "Blue"]
    assert "Colours this order does not have were taken off the style form: Red, Green" in log(eng)


def test_a_colour_of_the_order_that_the_erp_lacks_removes_nothing_and_stops(world):
    eng, erp = world
    erp.state.update(colours=["Black"], extra=["Red"])
    f = go(eng)
    assert f["status"] == "needs_review" and "Blue" in f["reason"] and count(erp, "style") == 0, f["reason"]
    assert not [m for m in log(eng) if "taken off" in m]


def test_the_rates_are_already_right_when_the_shipment_is_saved(world):
    eng, erp = world
    seen = []
    keep = erp.serve

    def watch(route):
        keep(route)
        if erp.state["ships"] and not seen:
            seen.append(json.loads(json.dumps(erp.state["ships"][0])))
    erp.serve = watch
    f = go(eng)
    assert f["status"] == "entered", f["reason"]
    assert seen[0]["rates"]["Black"] == {"S": "4.5", "M": "4.5"} and seen[0]["sizes"]["Blue"] == {"S": "5", "M": "5"}


def test_an_order_a_person_typed_with_the_po_only_in_the_ref_no_is_not_entered_again(world):
    eng, erp = world
    erp.state["orders"] = [{"ref": "ERP-9", "po": "", "refNo": "PO7001-typed-by-hand", "qty": "40", "buyer": "ACME BUYER"}]
    f = go(eng)
    assert f["status"] == "needs_review" and "ALREADY in the ERP as ERP-9" in f["reason"] and erp.state["saves"] == [], f["reason"]
