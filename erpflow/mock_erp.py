"""A pretend ERP web form, served by the app itself at /mock-erp/. For rehearsing the browser automation and for tests.

It behaves like a fussy real ERP on purpose: dates must be dd/mm/yyyy, a purchase order number can only be saved once,
and size rows are added with buttons. Set environment MOCK_ERP_CORRUPT=1 to make it store a wrong quantity
(proves that the read-back catches a bad record).
"""
import html
import json
import os
import re
import threading

from fastapi import APIRouter
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

from . import paths

router = APIRouter()
_lock = threading.Lock()


def _store():
    return paths.DATA / "mock_erp.json"


def _load():
    f = _store()
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}


@router.get("/mock-erp/")
def page():
    return FileResponse(paths.MOCK_ERP / "index.html")


@router.post("/mock-erp/api/save")
def save(rec: dict):
    with _lock:
        db = _load()
        for k in ("buyer", "po_number", "po_date"):
            if not str(rec.get(k, "")).strip():
                return JSONResponse({"error": f"{k} is required"}, status_code=422)
        for k in ("po_date", "ship_date"):
            v = str(rec.get(k, "")).strip()
            if v and not re.fullmatch(r"\d{2}/\d{2}/\d{4}", v):
                return JSONResponse({"error": f"{k} must be dd/mm/yyyy"}, status_code=422)
        if not rec.get("lines"):
            return JSONResponse({"error": "at least one line is required"}, status_code=422)
        if any(r["po_number"] == rec["po_number"] for r in db.values()):
            return JSONResponse({"error": f"duplicate purchase order {rec['po_number']}"}, status_code=409)
        ref = f"MOCK-{len(db) + 1:04d}"
        if os.environ.get("MOCK_ERP_CORRUPT") == "1":
            rec["lines"][0]["qty"] = str(int(float(rec["lines"][0].get("qty") or 0)) + 1)
        db[ref] = rec
        paths.DATA.mkdir(parents=True, exist_ok=True)
        _store().write_text(json.dumps(db, indent=1), encoding="utf-8")
        return {"ref": ref}


@router.get("/mock-erp/record/{ref}", response_class=HTMLResponse)
def record(ref: str):
    r = _load().get(ref)
    if not r:
        return HTMLResponse("<h1>not found</h1>", status_code=404)
    e = html.escape
    head = "".join(f'<tr><th>{e(k)}</th><td id="r-{e(k)}">{e(str(r.get(k, "")))}</td></tr>'
                   for k in ("buyer", "po_number", "po_date", "ship_date", "terms", "ship_to"))
    rows = ""
    for L in r["lines"]:
        sizes = "".join(f'<span class="size"><b class="n">{e(str(s["name"]))}</b><i class="q">{e(str(s["qty"]))}</i></span>' for s in L.get("sizes", []))
        rows += ("<tr>" + "".join(f'<td class="c-{c}">{e(str(L.get(c, "")))}</td>' for c in ("style", "description", "colour", "qty", "unit_price"))
                 + f'<td class="c-sizes">{sizes}</td></tr>')
    return (f'<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="/theme.css"><body><header class="topbar"><h1>Mock ERP record {e(ref)}</h1></header>'
            f'<main><section class="card"><table>{head}</table></section><section class="card"><table id="r-lines"><tbody>{rows}</tbody></table></section></main></body>')


# ----------------------------------------------------------------------------------------------------------------------
# Mock ERP 2: several screens (order list -> StyleAdd / ShipAdd), a colour row the ERP sometimes pre-fills, a "Data Loaded
# SuccessFully" popup, size boxes that only count after Tab. Orders are registered by tests (POST /mock-erp2/api/orders).
_store2 = threading.Lock()


def _f2():
    return paths.DATA / "mock_erp2.json"


def _load2():
    f = _f2()
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {"orders": [], "styles": [], "ships": []}


def _save2(d):
    _f2().write_text(json.dumps(d), encoding="utf-8")


@router.get("/mock-erp2/")
def page2():
    return FileResponse(paths.CODE_ROOT / "mock_erp2" / "index.html")


@router.get("/mock-erp2/api/orders")
def orders2():
    return _load2()["orders"]


@router.post("/mock-erp2/api/orders")
def add_order2(o: dict):
    with _store2:
        d = _load2(); d["orders"] = [x for x in d["orders"] if x["no"] != o["no"]] + [o]; _save2(d)
    return {"ok": True}


_chaos = {"mode": "", "after": 0, "n": 0}          # failure injection for tests: mode drop_before | drop_after | down, after = saves allowed first


@router.post("/mock-erp2/api/chaos")
def chaos2(c: dict):
    _chaos.update(mode=c.get("mode", ""), after=int(c.get("after", 0)), n=0)
    return {"ok": True}


@router.post("/mock-erp2/api/save")
def save2(rec: dict):
    from fastapi.responses import PlainTextResponse
    bad = False
    with _store2:
        _chaos["n"] += 1
        if _chaos["mode"] and _chaos["n"] > _chaos["after"]:
            if _chaos["mode"] == "drop_before":
                return PlainTextResponse("network down", status_code=503)        # the save never arrived
            bad = _chaos["mode"] == "drop_after"                                   # saved, but the answer is lost
        d = _load2()
        key = "styles" if rec["kind"] == "style" else "ships"
        if os.environ.get("MOCK_ERP_CORRUPT") and rec["kind"] == "style" and rec["sizes"]:
            k = next(iter(rec["sizes"])); rec["sizes"][k] += 1
        d[key].append(rec); _save2(d)
    if bad:
        return PlainTextResponse("connection lost", status_code=503)
    return {"ok": True}


@router.get("/mock-erp2/api/records")
def records2(order: str = ""):
    d = _load2()
    return {"styles": [r for r in d["styles"] if r["order"] == order], "ships": [r for r in d["ships"] if r["order"] == order]}


# ----------------------------------------------------------------------------------------------------------------------
# Mock ERP 3: an order is saved in THREE steps (Post Order -> ERP number, then Style, then Shipment with the sizes), orders can be
# searched by PO, and every step can be made to fail (chaos) to test power cuts and network drops between the steps.
_store3 = threading.Lock()
_chaos3 = {"mode": "", "after": 0, "n": 0}


def _f3():
    return paths.DATA / "mock_erp3.json"


def _load3():
    f = _f3()
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {"orders": [], "styles": [], "ships": []}


def _save3(d):
    _f3().write_text(json.dumps(d), encoding="utf-8")


@router.get("/mock-erp3/")
def page3():
    return FileResponse(paths.CODE_ROOT / "mock_erp3" / "index.html")


@router.post("/mock-erp3/api/chaos")
def chaos3(c: dict):
    _chaos3.update(mode=c.get("mode", ""), after=int(c.get("after", 0)), n=0)
    return {"ok": True}


def _chaos_gate3():
    """None = go ahead; otherwise (response, saved_anyway). Counts every Post/Save call."""
    from fastapi.responses import PlainTextResponse
    _chaos3["n"] += 1
    if _chaos3["mode"] and _chaos3["n"] > _chaos3["after"]:
        if _chaos3["mode"] == "drop_before":
            return PlainTextResponse("network down", status_code=503), False
        return PlainTextResponse("connection lost", status_code=503), True
    return None, False


@router.get("/mock-erp3/api/orders")
def orders3(q: str = ""):
    return [o for o in _load3()["orders"] if q and (q.lower() in o["po"].lower() or q.lower() == o["ref"].lower())]


@router.post("/mock-erp3/api/post")
def post3(o: dict):
    with _store3:
        bad, saved = _chaos_gate3()
        if bad is not None and not saved:
            return bad
        d = _load3()
        ref = f"ASH-{len(d['orders']) + 1:04d}"
        d["orders"].append({"ref": ref, "po": o["po"], "buyer": o.get("buyer", "")}); _save3(d)
        if bad is not None:
            return bad
    return {"ref": ref}


@router.post("/mock-erp3/api/seed")
def seed3(o: dict):
    """Tests: put an order (and optionally styles / shipments) into the ERP as if it had been entered earlier."""
    with _store3:
        d = _load3()
        ref = o.get("ref") or f"ASH-{len(d['orders']) + 1:04d}"
        d["orders"].append({"ref": ref, "po": o["po"], "buyer": o.get("buyer", "")})
        d["styles"] += [{"ref": ref, **s} for s in o.get("styles", [])]
        d["ships"] += [{"ref": ref, **s} for s in o.get("ships", [])]
        _save3(d)
    return {"ref": ref}


@router.post("/mock-erp3/api/save")
def save3(rec: dict):
    with _store3:
        bad, saved = _chaos_gate3()
        if bad is not None and not saved:
            return bad
        d = _load3()
        d["styles" if rec["kind"] == "style" else "ships"].append({k: v for k, v in rec.items() if k != "kind"}); _save3(d)
        if bad is not None:
            return bad
    return {"ok": True}


@router.get("/mock-erp3/api/records")
def records3(ref: str = ""):
    d = _load3()
    out = []
    for s in d["styles"]:
        if s["ref"] != ref:
            continue
        sizes = {}
        for sh in d["ships"]:
            if sh["ref"] == ref and sh["style"] == s["style"]:
                sizes.update(sh["sizes"])
        out.append({"style": s["style"], "colour": s.get("colour", ""), "sizes": sizes})
    return {"styles": out}
