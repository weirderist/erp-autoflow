"""Several colours in one style, per-size rates in the ERP grid, nothing read before Start, and only new formats / difficult orders reach a person."""
import json
import time

import pytest

pw = pytest.importorskip("playwright.sync_api")
from test_engine import StubClaude, drop, make_engine, settle

from erpflow import mapping, paths
from erpflow.erp.base import OrderNotFound
from erpflow.erp.dsl import PlaywrightAdapter

SIZES = ["36", "38", "40"]
HTML = """
<table id=tblcolordetails><tr><th>Combo Color</th><th>ArticalNo</th><th>Color</th><th>Item</th><th>Action</th></tr>
<tr><td>ROYAL BLUE</td><td>1</td><td>ROYAL BLUE</td><td>TOP</td><td></td></tr>
<tr><td>BLACK.</td><td>2</td><td>BLACK.</td><td>TOP</td><td></td></tr></table>
<table id=qty><tr><th>Color</th><th></th><th>36</th><th>38</th><th>40</th></tr>
<tr><td>BLACK</td><td>Qty</td><td><input class=q></td><td><input class=q></td><td><input class=q></td></tr>
<tr><td>ROYAL BLUE</td><td>Qty</td><td><input class=q></td><td><input class=q></td><td><input class=q></td></tr></table>
<table id=rate><tr><th>Color</th><th></th><th>36</th><th>38</th><th>40</th></tr>
<tr><td>ALL</td><td></td><td></td><td></td><td></td></tr>
<tr><td>BLACK</td><td>Rate</td><td><input class=r></td><td><input class=r></td><td><input class=r></td></tr>
<tr><td>ROYAL BLUE</td><td>Rate</td><td><input class=r></td><td><input class=r></td><td><input class=r></td></tr></table>"""

CTX = {"colours": [{"name": "Black", "sizes": {"36": 10, "38": 20, "40": 30}, "rates": {"36": "6.2", "38": "6.82", "40": "7.13"}},
                   {"name": "Royal Blue", "sizes": {"36": 1, "38": 2, "40": 3}, "rates": {"36": "6.2", "38": "6.82", "40": "7.13"}}]}


@pytest.fixture
def ad(root):
    a = PlaywrightAdapter()
    with pw.sync_playwright() as p:
        b = p.chromium.launch(); a.page = b.new_page(); a.page.set_content(HTML); a.page.set_default_timeout(3000)
        yield a
        b.close()


def run(a, steps, ctx):
    a._steps(steps, ctx, {"rehearsal": True, "committed": False, "abort": None, "vars": {}}, check_commit=False)


def vals(a, cls):
    return a.page.eval_on_selector_all(cls, "els => els.map(e => e.value)")


def test_every_colour_row_is_filled_by_its_colour_text_not_by_position(ad):
    run(ad, [{"do": "fill_grid", "table": "#qty", "header_row": 0, "by": "colours", "values": "sizes", "first_row": 1, "input": "input.q"}], CTX)
    assert vals(ad, "input.q") == ["10", "20", "30", "1", "2", "3"]        # BLACK is the grid's first row, ROYAL BLUE its second: matched by name


def test_per_size_rates_go_to_the_rate_rows_of_each_colour(ad):
    run(ad, [{"do": "fill_grid", "table": "#rate", "header_row": 0, "by": "colours", "values": "rates", "first_row": 2, "input": "input.r"}], CTX)
    assert vals(ad, "input.r") == ["6.2", "6.82", "7.13"] * 2


def test_a_colour_the_grid_does_not_have_or_an_extra_grid_colour_stops_the_order(ad):
    ctx = {"colours": [CTX["colours"][0], {"name": "Red", "sizes": {"36": 1}, "rates": {"36": "1"}}]}
    with pytest.raises(OrderNotFound, match="Red"):
        run(ad, [{"do": "fill_grid", "table": "#qty", "header_row": 0, "by": "colours", "first_row": 1, "input": "input.q"}], ctx)
    one = {"colours": [CTX["colours"][0]]}
    with pytest.raises(OrderNotFound, match="does not have"):
        run(ad, [{"do": "fill_grid", "table": "#qty", "header_row": 0, "by": "colours", "first_row": 1, "input": "input.q"}], one)
    assert vals(ad, "input.q") == [""] * 6                                  # nothing was typed before the refusal


def test_the_style_colours_in_the_erp_must_be_the_colours_of_the_order(ad):
    run(ad, [{"do": "expect_colours", "table": "#tblcolordetails", "column": "Color"}], CTX)       # BLACK. = Black, case and dots do not matter
    with pytest.raises(OrderNotFound, match="a person decides"):
        run(ad, [{"do": "expect_colours", "table": "#tblcolordetails", "column": "Color"}], {"colours": [CTX["colours"][0]]})
    with pytest.raises(OrderNotFound):
        run(ad, [{"do": "expect_colours", "table": "#tblcolordetails", "column": "Color"}],
            {"colours": [{"name": "Turquoise"}, CTX["colours"][1]]})


def test_mapping_output_feeds_the_grid_steps(ad):
    cfg = {"brands": {"w": {"match": ["witt"], "code": "WITT", "buyer": "B"}}, "defaults": {}, "derive": {}}
    lines = [{"style": "S1", "colour": "Black", "sizes": {"36": 10, "38": 20, "40": 30}, "qty": 60, "unit_price": 0.0,
              "price_by_size": "36: 6.2, 38: 6.82, 40: 7.13"},
             {"style": "S1", "colour": "Royal Blue", "sizes": {"36": 1, "38": 2, "40": 3}, "qty": 6, "unit_price": 6.2}]
    h, l = mapping.apply({"po_number": "1", "brand_text": "witt"}, lines, cfg)
    ctx = dict(l[0])
    run(ad, [{"do": "fill_grid", "table": "#rate", "header_row": 0, "by": "colours", "values": "rates", "first_row": 2, "input": "input.r"}], ctx)
    assert vals(ad, "input.r") == ["6.2", "6.82", "7.13", "6.2", "6.2", "6.2"]      # the second colour has one rate for all sizes


# ------------------------------------------------------------------ nothing is read before Start, and the review quota
def test_files_are_not_read_until_the_batch_is_started(root, monkeypatch):
    monkeypatch.setattr(time, "time", lambda t=time.time: t() + 5)
    drop([("a1.pdf", "acme", 1, 12, False)])
    eng = make_engine(root, StubClaude())
    eng.scan_inbox()
    assert eng.analyze_pending(5, started_only=True) == 0                 # what the background loop does: nothing before Start
    assert eng.db.counts_by_status() == {"new": 1}
    eng.set_run_state("running")                                           # the person presses Start
    assert eng.analyze_pending(5, started_only=True) == 1
    assert "new" not in eng.db.counts_by_status()


def test_with_the_first_files_check_switched_off_a_waiting_one_goes_on(root, monkeypatch):
    monkeypatch.setattr(time, "time", lambda t=time.time: t() + 5)
    drop([("a1.pdf", "acme", 1, 12, False), ("a2.pdf", "acme", 2, 45, False)])
    (paths.CONFIG / "settings.json").write_text(json.dumps({"review_first_n": 1, "local_draft": False, "entry": {"adapter": "mock", "rehearsal": False, "delay_s": 0, "pause_after_first_live": False}}))
    eng = make_engine(root, StubClaude())
    settle(eng)
    eng.set_run_state("running")
    for _ in range(2):
        eng.process_proposals()
    for p in eng.db.all("SELECT * FROM proposals WHERE status='awaiting_approval'"):
        eng.approve_proposal(p["id"], "a", "ACME Apparel")
    settle(eng)
    waiting = eng.db.one("SELECT * FROM files WHERE status='needs_review'")
    assert waiting and waiting["reason"].startswith("new format")
    (paths.CONFIG / "settings.json").write_text(json.dumps({"review_first_n": 0, "local_draft": False, "entry": {"adapter": "mock", "rehearsal": False, "delay_s": 0, "pause_after_first_live": False}}))
    import erpflow.settings as S
    S._cache.update(mtime=None, value=None)
    assert eng.reread_builtin() >= 1
    settle(eng)
    assert eng.db.one("SELECT status FROM files WHERE id=?", (waiting["id"],))["status"] == "ready"


def test_the_review_form_offers_the_erps_own_spellings(root):
    from fastapi.testclient import TestClient
    from erpflow.server import create_app
    with TestClient(create_app(make_engine(root, StubClaude()), start_threads=False)) as c:
        r = c.get("/api/choices"); assert r.status_code == 200, r.text; ch = r.json()
    assert ch["certification"] == ["CMIA", "CMIA HIP", "GOTS", "OCS", "ECOVERO"] and ch["unit_label"][0] == "PCS"
