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
