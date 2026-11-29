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


def test_prices_by_size_are_never_entered_with_one_rate():
    with pytest.raises(mapping.MappingError):
        mapping.apply(H, [{**L[0], "unit_price": 2.55, "price_by_size": "S: 2.5, M: 2.6"}], CFG)
