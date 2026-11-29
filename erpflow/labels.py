"""Plain names for the screen. The program's own keys (po_number, unit_price …) are never shown to a person."""
import re

FIELDS = {
    "po_number": "PO Number", "po_date": "PO Date", "ship_date": "Ship Date", "del_date": "Delivery Date", "season": "Season",
    "buyer": "Buyer", "brand_text": "Brand (as printed)", "brand_name": "Brand", "brand_code": "Brand Code", "currency": "Currency",
    "terms": "Terms", "order_kind": "Order Type", "call_order": "Call Order", "total_amount": "Total Amount",
    "unit_label": "Order Unit", "description": "Description", "certification": "Certification", "ref_no": "Ref No",
    "destination": "Destination", "load_port": "Load Port", "assort_no": "Assortment No", "allowance": "Allowance",
    "style": "Style", "style_code": "Style No", "style_text": "Style (as printed)", "article": "Article", "article_no": "Article No",
    "colour": "Colour", "qty": "Quantity", "unit_price": "Unit Price", "line_total": "Line Total", "price_by_size": "Price by Size",
    "sizes": "Sizes", "rate": "Rate",
}


def nice(key):
    k = str(key).split(".")[-1]
    return FIELDS.get(k) or k.replace("_", " ").strip().title()


def humanize(text):
    """Messages written with program keys ('po_number', header.ship_date, lines[0].qty) -> the plain names."""
    if not text:
        return text
    t = re.sub(r"lines\[(\d+)\]\.([a-z_]+)", lambda m: f"line {int(m.group(1)) + 1} {nice(m.group(2))}", str(text))
    t = re.sub(r"(?:header|lines?)\.([a-z_]+)", lambda m: nice(m.group(1)), t)
    return re.sub(r"(?<![A-Za-z])([a-z]+(?:_[a-z]+)+)(?![A-Za-z])", lambda m: nice(m.group(1)), t)
