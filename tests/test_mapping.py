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
