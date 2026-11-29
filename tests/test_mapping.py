import pytest
from erpflow import mapping

CFG = {"brands": {"witt": {"match": ["witt"], "code": "WIW", "buyer": "WITT BUYER"},
                  "siehan": {"match": ["siehan"], "code": "SIE", "buyer": "SIEHAN BUYER"}},
       "defaults": {"unit": "PCS", "allowance": "0"}, "units": {"pack": "PACK"},
       "derive": {"ref_no": "{po_number}-{brand_code}-{style_code}"}}
H = {"po_number": "900123456", "brand_text": "Witt - a brand of the group"}
L = [{"style": "123 456", "qty": 100, "unit_price": 2.5, "description": "d", "certification": "c"}]


def test_maps_ref_and_totals():
    h, l = mapping.apply(H, L, CFG)
    assert h["ref_no"] == "900123456-WIW-123456" and h["buyer_label"] == "WITT BUYER"
    assert h["order_qty"] == 100 and h["unit_label"] == "PCS" and l[0]["rate"] == 2.5


def test_unknown_or_ambiguous_brand_goes_to_review():
    with pytest.raises(mapping.MappingError):
        mapping.apply({"po_number": "1", "brand_text": "other"}, L, CFG)
    with pytest.raises(mapping.MappingError):
        mapping.apply({"po_number": "1", "brand_text": "witt siehan"}, L, CFG)


def test_pack_without_label_and_missing_price_go_to_review():
    with pytest.raises(mapping.MappingError):
        mapping.apply({**H, "pack": True}, L, {**CFG, "units": {}})
    with pytest.raises(mapping.MappingError):
        mapping.apply(H, [{**L[0], "unit_price": None}], CFG)


def test_no_config_is_passthrough():
    assert mapping.apply(H, L, {}) == (H, L)


def test_derived_dates_season_and_call_order():
    cfg = {**CFG, "currency": {"EUR": "EURO"}}
    h, l = mapping.apply({**H, "ship_date": "2027-03-20", "season": "155/FS 27", "currency": "eur", "call_order": True}, L, cfg)
    assert h["del_date"] == "2027-03-05" and h["season_no"] == "155" and h["currency_label"] == "EURO"
    assert l[0]["style_option"] == "123456(155)"


def test_several_lines_and_pack_hint_go_to_review():
    with pytest.raises(mapping.MappingError):
        mapping.apply(H, L + L, CFG)
    with pytest.raises(mapping.MappingError):
        mapping.apply(H, [{**L[0], "colour": "GREY-NAVY"}], {**CFG, "pack_hint_regex": "-"})


def test_pack_label_is_built_and_text_is_optional():
    h, l = mapping.apply({**H, "pack": 2}, [{**L[0], "description": None}], {**CFG, "units": {"pack_format": "{pack} Pack"}})
    assert h["unit_label"] == "2 Pack" and l[0]["description"] == ""


def test_logo_beats_text_and_block_order_changes_buyer():
    cfg = {**CFG, "brands": {**CFG["brands"], "witt": {**CFG["brands"]["witt"], "logo": ["abc123"], "buyer_by_header": {"block order": "BLOCK ORDER"}}}}
    h, _ = mapping.apply({"po_number": "1"}, L, cfg, top_text="block order xyz", hashes=["abc123"])
    assert h["brand"] == "witt" and h["buyer_label"] == "BLOCK ORDER"
    h, _ = mapping.apply({"po_number": "1"}, L, cfg, top_text="order", hashes=["abc123"])
    assert h["buyer_label"] == "WITT BUYER"


def test_prices_that_differ_by_size_go_to_review():
    with pytest.raises(mapping.MappingError):
        mapping.apply({**H, "total_amount": 262.0}, L, CFG)           # 262 / 100 = 2.62, not the 2.5 read
    mapping.apply({**H, "total_amount": 250.0}, L, CFG)


def test_group_name_in_another_brands_letterhead_is_not_taken_as_that_brand():
    cfg = {**CFG, "brands": {"witt": {"match": ["witt"], "code": "WIW", "buyer": "WITT BUYER"},
                             "siehan": {"match": ["siehan"], "code": "SIE", "buyer": "SIEHAN BUYER"}}}
    h, _ = mapping.apply({"po_number": "1", "brand_name": "Sieh an!", "brand_text": "Sieh an! - a brand of the Witt group"}, L, cfg)
    assert h["brand"] == "siehan"
    h, _ = mapping.apply({"po_number": "1", "brand_name": "Josef Witt GmbH Schillerstr. 4", "brand_text": "Josef Witt GmbH Schillerstr. 4"}, L, cfg)
    assert h["brand"] == "witt"


def test_flags_that_come_back_from_the_review_screen_as_text():
    cfg = {**CFG, "currency": {"EUR": "EURO"}}
    base = {**H, "ship_date": "2027-03-20", "season": "155/FS 27", "currency": "EUR"}
    _, l = mapping.apply({**base, "call_order": "false"}, L, cfg)
    assert l[0]["style_option"] == "123456"
    _, l = mapping.apply({**base, "call_order": "true"}, L, cfg)
    assert l[0]["style_option"] == "123456(155)"
    h, _ = mapping.apply({**base, "pack": "false"}, L, cfg)
    assert h["unit_label"] == "PCS"


# ------------------------------------------------------------------ colours, rates by size, probe facts
from decimal import Decimal


def _colour(name, qtys, rates, sizes=("36", "38", "40", "42", "44", "46", "48", "50", "52", "54"), art="111111"):
    L_ = {"style": "S1", "colour": name, "article_no": art, "sizes": dict(zip(sizes, qtys)), "qty": sum(qtys),
          "description": "TOP", "certification": "cmia"}
    if len(set(rates)) > 1:
        L_["price_by_size"] = ", ".join(f"{s}: {r}" for s, r in zip(sizes, rates))
        L_["unit_price"] = 0.0
    else:
        L_["unit_price"] = rates[0]
    return L_


def test_one_style_with_several_colours_becomes_one_line_with_colour_rows():
    lines = [_colour("ROSEWOOD", [35, 65, 90, 100, 100, 95, 60, 30, 15, 10], [4.45] * 6 + [4.9] * 3 + [5.12]),
             _colour("WHITE", [305, 550, 750, 860, 755, 575, 315, 225, 120, 45], [4.32] * 6 + [4.75] * 3 + [4.97], art="222222")]
    h, l = mapping.apply(H, lines, CFG)
    assert len(l) == 1 and [c["name"] for c in l[0]["colours"]] == ["ROSEWOOD", "WHITE"]
    assert l[0]["qty"] == sum(sum(c["sizes"].values()) for c in l[0]["colours"]) == 5100
    assert h["order_qty"] == l[0]["qty"] and l[0]["sizes"]["36"] == 340
    assert l[0]["colours"][1]["rates"]["54"] == "4.97" and l[0]["colours"][0]["rates"]["36"] == "4.45"
    assert l[0]["colours"][1]["article_no"] == "222222"


def test_the_style_rate_is_the_quantity_weighted_average_like_the_erp_calculates_it():
    """Probe 3: the ERP's own style Rate for these real orders (3.989, 4.65385, 4.80257, 4.46667, 4.42543)."""
    cases = [
        ([([80, 140, 240, 275, 290, 190, 135, 80, 45, 25], [3.91] * 6 + [4.31] * 3 + [4.49])], 3.989),
        ([([18, 29, 53, 37, 70, 68, 40, 24, 38, 23], [4.5] * 6 + [4.95] * 3 + [5.18])], 4.65385),
        ([([330, 645, 900, 1030, 1015, 865, 555, 320, 200, 140], [4.7] * 6 + [5.18] * 3 + [5.41])], 4.80257),
        ([([58, 80, 89, 175, 213, 224, 181, 115, 176, 189], [4.46] * 10), ([11, 14, 14, 35, 41, 45, 38, 21, 37, 44], [4.5] * 10)], 4.46667),
        ([([50, 90, 120, 140, 135, 110, 70, 45, 25, 15], [4.45] * 6 + [4.9] * 3 + [5.12]), ([35, 65, 90, 100, 100, 95, 60, 30, 15, 10], [4.45] * 6 + [4.9] * 3 + [5.12]),
          ([305, 550, 750, 860, 755, 575, 315, 225, 120, 45], [4.32] * 6 + [4.75] * 3 + [4.97])], 4.42543),
    ]
    for colours, want in cases:
        _, l = mapping.apply(H, [_colour(f"C{i}", q, r) for i, (q, r) in enumerate(colours)], CFG)
        assert l[0]["rate"] == want, (l[0]["rate"], want)
        assert Decimal(str(l[0]["rate"])) == Decimal(str(want))


def test_rates_by_size_text_is_checked_and_a_missing_size_stops_the_order():
    bad = _colour("A", [1, 2], [1.0, 1.5], sizes=("S", "M"))
    bad["price_by_size"] = "S: 1.0"
    with pytest.raises(mapping.MappingError, match="no price for size M"):
        mapping.apply(H, [bad], CFG)
    bad["price_by_size"] = "S 1.0; M 1.5"
    with pytest.raises(mapping.MappingError, match="must look like"):
        mapping.apply(H, [bad], CFG)


def test_sizes_that_do_not_add_up_two_styles_and_duplicate_colours_stop_the_order():
    x = _colour("A", [1, 2], [1.0, 1.0], sizes=("S", "M"))
    with pytest.raises(mapping.MappingError, match="add up"):
        mapping.apply(H, [{**x, "qty": 5}], CFG)
    with pytest.raises(mapping.MappingError, match="different styles"):
        mapping.apply(H, [x, {**_colour("B", [1, 1], [1.0, 1.0], sizes=("S", "M")), "style": "S2"}], CFG)
    with pytest.raises(mapping.MappingError, match="same colour"):
        mapping.apply(H, [x, _colour("a", [1, 1], [1.0, 1.0], sizes=("S", "M"))], CFG)


def test_certification_is_entered_in_one_spelling():
    for typed in ("(cmia) (hip)", "CMIA-HIP", " ( CMIA HIP )", "cmia hip", "CMIA HIP "):
        _, l = mapping.apply(H, [{**L[0], "certification": typed}], CFG)
        assert l[0]["certification"] == "CMIA HIP", typed
    _, l = mapping.apply(H, [{**L[0], "certification": " (gots)", "description": "Ladies Pyjama  "}], CFG)
    assert l[0]["certification"] == "GOTS" and l[0]["description"] == "Ladies Pyjama"


def test_pack_sizes_use_the_exact_order_unit_texts_of_the_erp():
    pack_map = {"2": "2 Pack", "3": "3 Pack", "4": "4 PCS PACK", "5": "5 Pack", "6": "6 PCS PACK", "7": "7 Packs", "8": "8 PACKS", "10": "10 PCS PACK"}
    cfg = {**CFG, "units": {"pack_map": pack_map}}
    for n, label in pack_map.items():
        h, _ = mapping.apply({**H, "pack": n}, L, cfg)
        assert h["unit_label"] == label
    with pytest.raises(mapping.MappingError):
        mapping.apply({**H, "pack": "9"}, L, cfg)                              # a pack size the ERP has no unit for
    h, _ = mapping.apply({**H, "unit_label": "2 Pack"}, L, cfg)                # what a person typed wins
    assert h["unit_label"] == "2 Pack"


def test_a_brand_can_set_its_own_destination_port_and_delivery_gap():
    cfg = {**CFG, "brands": {**CFG["brands"], "witt": {**CFG["brands"]["witt"], "destination": "INDIA", "load_port": "BANGALORE", "del_days_before_ship": 0}},
           "defaults": {**CFG["defaults"], "destination": "GERMANY", "load_port": "TUTICORIN"}}
    h, _ = mapping.apply({**H, "ship_date": "2027-03-20"}, L, cfg)
    assert (h["destination"], h["load_port"], h["del_date"]) == ("INDIA", "BANGALORE", "2027-03-20")
    h, _ = mapping.apply({**H, "ship_date": "2027-03-20", "brand_text": "siehan"}, L, cfg)
    assert (h["destination"], h["load_port"], h["del_date"]) == ("GERMANY", "TUTICORIN", "2027-03-05")
