"""One test per finding of the independent code review: each reproduces the failure scenario and checks it can no longer happen."""
import json
import os
import shutil
import sqlite3
import subprocess
import time

import pytest
from fastapi.testclient import TestClient

import make_samples as ms
from conftest import CODE, fixture_draft
from erpflow import claude_cli, mask, paths, selfcheck, settings, updater, validate as V
from erpflow.db import DB
from erpflow.engine import Engine, RESTORE_NOTE, _same_line
from erpflow.erp import StructuralError
from erpflow.erp.base import compare_values
from erpflow.erp.dsl import PlaywrightAdapter, adapter_problems
from erpflow.server import create_app
from test_batches import approve_all, prep


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(time, "time", lambda t=time.time: t() + 5)


# ---------------------------------------------------------------- 1: practice mode must always have a Save step to stop at
def test_adapter_without_a_commit_step_is_refused(root):
    good = json.loads((CODE / "config" / "erp_adapter.json").read_text())
    assert adapter_problems(good) == []
    bad = {"entry": [{"do": "click", "selector": "text=Save"}]}
    assert any("commit" in m for m in adapter_problems(bad))
    assert any("not on a" in m for m in adapter_problems({"entry": [{"do": "fill", "selector": "#a", "value": "x", "commit": True}]}))
    assert any("login" in m for m in adapter_problems({"login": {"steps": [{"do": "click", "selector": "x", "commit": True}]},
                                                       "entry": [{"do": "click", "selector": "y", "commit": True}]}))
    (paths.CONFIG / "erp_adapter.json").write_text(json.dumps(bad))
    with pytest.raises(StructuralError, match="not safe to run"):
        PlaywrightAdapter()
    assert any("commit" in p for p in selfcheck.problems())                       # an update with such an adapter is undone


# ---------------------------------------------------------------- 2: a Stop / Cancel pressed while the ERP is being looked at is not undone
def _ready_engine(root):
    eng = prep(root, [("a1.pdf", "acme", 1, 4, False)])
    approve_all(eng)
    assert eng.db.one("SELECT status FROM files")["status"] == "ready"
    return eng


def test_stop_pressed_during_the_lookup_is_not_undone(root, monkeypatch):
    eng = _ready_engine(root)

    def stop_then_ok():
        eng.batch_stop()
        return True
    monkeypatch.setattr(eng, "_wait_for_erp", stop_then_ok)
    eng.enter_next()
    assert eng.db.one("SELECT status FROM files")["status"] == "ready" and eng.abort.is_set()      # still stopped, nothing typed
    assert eng.db.one("SELECT COUNT(*) n FROM entries")["n"] == 0
    eng.batch_continue()                                                                              # only Continue lifts the stop
    monkeypatch.undo()
    eng.enter_next()
    assert eng.db.one("SELECT status FROM files")["status"] == "entered"


def test_cancel_pressed_during_the_lookup_is_not_undone(root, monkeypatch):
    eng = _ready_engine(root)
    bid = eng.db.one("SELECT id FROM batches")["id"]

    def cancel_then_ok():
        eng.batch_pause(bid)
        eng.batch_cancel(bid)
        return True
    monkeypatch.setattr(eng, "_wait_for_erp", cancel_then_ok)
    eng.enter_next()
    assert eng.db.one("SELECT status FROM files")["status"] == "skipped" and eng.db.one("SELECT COUNT(*) n FROM entries")["n"] == 0


# ---------------------------------------------------------------- 3: a restored database never lets old orders be typed again
def test_restored_database_holds_every_enterable_file(root):
    eng = _ready_engine(root)
    eng.db.backup()
    path = eng.db.path
    eng.db.conn.close()
    for ext in ("-wal", "-shm"):
        if os.path.exists(path + ext):
            os.remove(path + ext)
    with open(path, "r+b") as f:
        f.seek(2048); f.write(b"\x00garbage" * 400)
    db2 = DB()
    assert db2.damaged and db2.recovered_from
    eng2 = Engine(db=db2)
    f = db2.one("SELECT id, status, reason FROM files")
    assert f["status"] == "needs_review" and f["reason"] == RESTORE_NOTE                              # it may already be in the ERP
    eng2.set_run_state("running")
    eng2.enter_next()
    assert db2.one("SELECT status FROM files")["status"] == "needs_review" and db2.one("SELECT COUNT(*) n FROM entries")["n"] == 0
    assert eng2.review_file(f["id"], "approve") == []                                                 # a person checked the ERP
    assert f["id"] not in eng2._hold_ids()


def test_files_found_after_a_restore_with_no_backup_are_held(root):
    eng = prep(root, [("a1.pdf", "acme", 1, 4, False)])
    path = eng.db.path
    eng.db.conn.close()
    for ext in ("-wal", "-shm"):
        if os.path.exists(path + ext):
            os.remove(path + ext)
    shutil.rmtree(paths.DATA / "backups", ignore_errors=True)
    with open(path, "r+b") as f:
        f.seek(2048); f.write(b"\x00garbage" * 400)
    db2 = DB()
    assert db2.damaged and not db2.recovered_from
    eng2 = Engine(db=db2)
    ids = [r["id"] for r in db2.all("SELECT id FROM files")]
    assert ids and set(ids) <= eng2._hold_ids()                                                       # every re-registered PDF is held


# ---------------------------------------------------------------- 4: a PO whose Save was pressed counts as entered, even without a good read-back
def test_duplicate_check_counts_saved_but_unverified_orders(root):
    db = DB()
    hdr = {k: f"{k}-1" for k in settings.load()["duplicate_key"]}
    key = V.po_key(hdr)
    now = time.time()
    db.insert("files", path="a", name="a", sha256="1", size=1, first_seen=now, updated=now, status="needs_review", extracted_json=json.dumps({"header": hdr, "lines": []}))
    db.insert("entries", file_id=1, po_key=key, mode="live", ok=0, committed=0, ts=now)
    assert V.already_in_erp(db, key, 99) is None                                                       # nothing was saved: not a duplicate
    db.insert("entries", file_id=1, po_key=key, mode="live", ok=0, committed=1, ts=now)               # Save pressed, read-back mismatch / error after
    assert V.already_in_erp(db, key, 99) == 1 and V.already_in_erp(db, key, 1) is None
    db.run("DELETE FROM entries")
    assert V.already_in_erp(db, key, 99) is None
    db.run("INSERT INTO line_commits(file_id, line_no, state, ts) VALUES(1, 2, 'intent', 0)")          # power cut right at a Save: no entry row at all
    assert V.already_in_erp(db, key, 99) == 1
    assert V.already_in_erp(db, key, 99) == 1 and not V.already_in_erp(db, "other|key", 99)


# ---------------------------------------------------------------- 5: numbers are compared exactly
def test_read_back_numbers_are_exact():
    def diff(a, b):
        return compare_values({"header": {"v": a}, "lines": []}, {"header": {"v": b}})
    assert diff(125431.50, "125431.80") and diff(12345.66, "12345.67") and diff("1,000.01", "1000.02")
    assert not diff(125431.50, "125,431.5") and not diff(12, "12.00") and not diff("0.10", 0.1) and not diff(0, "0.000")
    assert diff("007", "7") and not diff("007", "007")                                                 # a code with a leading zero is text
    assert not diff("2025-01-05", "05/01/2025")


# ---------------------------------------------------------------- 6: nothing listed in mask_terms reaches Claude, also inside an existing recipe
def test_existing_recipe_is_masked_before_it_goes_to_claude(root):
    r = fixture_draft("acme").model_dump()
    r["buyer"] = "Zorro Textiles Pvt"
    r["labels"][0]["text"] = "ZORRO"
    r["labels"][1]["text"] = "Textiles"
    paths.SITE.mkdir(exist_ok=True)
    (paths.SITE / "mask_terms.txt").write_text("zorro\n")
    existing = claude_cli.RecipeDraft.model_validate(r)
    ms.build(paths.INBOX, [("a1.pdf", "acme", 1, 4, False)])
    from erpflow import pdfread
    doc = pdfread.read_pdf(paths.INBOX / "a1.pdf")
    _, prompt = claude_cli.build_request("variant", doc, existing=existing)
    low = prompt.lower()
    assert "zorro" not in low and "textiles" not in low and "pvt" not in low and "[x]" in low


# ---------------------------------------------------------------- 8: every queued twin is checked, not only the first LIKE match
def test_queue_twin_check_looks_at_every_candidate(root):
    db = DB()
    now = time.time()

    def add(i, po, qty):
        db.insert("files", path=str(i), name=str(i), sha256=str(i), size=1, first_seen=now, updated=now, status="ready",
                  extracted_json=json.dumps({"header": {"po_number": po}, "lines": [{"qty": qty}]}))
    add(1, "OTHER", 4500)                                   # matches LIKE '%4500%' through its quantity, but is another order
    add(2, "4500", 10)
    hdr = {k: "4500" if k == "po_number" else "x" for k in settings.load()["duplicate_key"]}
    for i in (1, 2):
        row = json.loads(db.one("SELECT extracted_json FROM files WHERE id=?", (i,))["extracted_json"])
        row["header"] = {**hdr, "po_number": "OTHER" if i == 1 else "4500"}
        db.run("UPDATE files SET extracted_json=? WHERE id=?", (json.dumps(row), i))
    assert V.queued_twin(db, V.po_key(hdr), hdr, 99) == 2


# ---------------------------------------------------------------- 9: a failed self-check leaves the real database alone; rollback copes with data changes
def test_selfcheck_does_not_stamp_the_real_database(root):
    db = DB()
    db.kv_set("schema_version", 2)
    db.conn.close()
    f = paths.DATA / "queue.db"
    before = sqlite3.connect(str(f)).execute("SELECT v FROM kv WHERE k='schema_version'").fetchone()[0]
    assert not [p for p in selfcheck.problems() if p.startswith("database")]
    after = sqlite3.connect(str(f)).execute("SELECT v FROM kv WHERE k='schema_version'").fetchone()[0]
    assert before == after == "2"                                                                      # still the old stamp: an undone update leaves old-readable data
    d = DB(); d.kv_set("schema_version", 99); d.conn.close()
    assert any("newer" in p for p in selfcheck.problems())


def test_rollback_refuses_when_data_format_changed_and_can_restore_the_old_data(pair):
    from test_updater import ok
    dev, pc, publish = pair
    publish("1.1.0", {"erpflow/db.py": "SCHEMA_VERSION = 4\n"})
    db = DB()
    updater.apply(pc, db=db, selfcheck=ok)
    db.kv_set("schema_version", 4)                                                                     # the new program has started and stamped its data
    db.kv_set("marker", "after-update")
    with pytest.raises(updater.UpdateError, match="changed how data is stored"):
        updater.rollback(pc)
    assert updater.version(pc) == "1.1.0"                                                              # nothing was changed
    res = updater.rollback(pc, restore_data=True, pip=lambda r: None)
    assert updater.version(pc) == "1.0.0" and "put back" in res["message"]
    db.conn.close()
    restored = DB()
    assert restored.kv_get("schema_version") == 3 and restored.kv_get("marker") is None
    assert list(paths.DATA.glob("queue-before-rollback-*.db"))                                         # the newer data is kept aside


def test_undone_update_reinstalls_the_old_packages(pair):
    from test_updater import ok
    dev, pc, publish = pair
    publish("1.1.0", {"requirements.txt": "fastapi\nnewpkg\n"})
    calls = []

    def failing_check():
        raise updater.UpdateError("does not fit")
    with pytest.raises(updater.UpdateError, match="undone"):
        updater.apply(pc, pip=lambda r: calls.append(1), selfcheck=failing_check)
    assert calls == [1, 1] and updater.version(pc) == "1.0.0"                                          # installed for the new version, put back after the undo


# ---------------------------------------------------------------- 10: the inbox cannot be a broad folder
def test_inbox_cannot_swallow_the_program_or_the_queue(root):
    from erpflow.server import inbox_problem
    from pathlib import Path
    for bad in (paths.ROOT, Path(paths.ROOT.anchor), Path.home(), paths.QUEUE / "x", paths.ROOT.parent):
        assert inbox_problem(Path(bad)), bad
    assert inbox_problem(paths.ROOT.parent / (paths.ROOT.name + "_inbox")) is None
    # defence in depth: even a wrongly set inbox never picks up the queue's own PDFs
    eng = prep(root, [("a1.pdf", "acme", 1, 4, False)])
    paths.set_inbox(str(paths.ROOT))
    try:
        assert eng.scan_inbox() == 0
    finally:
        paths.set_inbox("")


# ---------------------------------------------------------------- 11: one ERP row accounts for one line only
def test_identical_lines_are_not_both_found_in_one_erp_row(root):
    assert _same_line({"style": "A1", "qty": 5}, {"style": "A1", "qty": "5"}) and not _same_line({"style": "A1", "qty": 5}, {"style": "A1", "qty": "6"})
    assert not _same_line({"style": "A1", "qty": 5}, {"colour": "x"})                                  # nothing in common to compare: NOT a match
    eng = _ready_engine(root)
    fid = eng.db.one("SELECT id FROM files")["id"]
    line = {"style": "A1", "qty": 5}
    values = {"header": {}, "lines": [dict(line), dict(line), dict(line)]}

    class Peek:
        def peek(self, v):
            return {"lines": [{"style": "A1", "qty": "5"}, {"style": "A1", "qty": "5"}]}               # two rows in the ERP, three typed lines
    eng.adapter = Peek()
    for n, st in ((1, "saved"), (2, "intent"), (3, "intent")):
        eng.db.run("INSERT INTO line_commits VALUES(?,?,?,0)", (fid, n, st))
    skip, problem = eng._resolve_progress({"id": fid}, values)
    assert problem is None and skip == {1, 2}                                                          # row 1 belongs to line 1, row 2 to line 2: line 3 is typed
    eng.adapter = None


# ---------------------------------------------------------------- 12: a whole-order Save can be approved again after a person looked
def test_single_save_order_can_be_approved_again(root):
    eng = _ready_engine(root)
    fid = eng.db.one("SELECT id FROM files")["id"]
    eng.db.run("INSERT INTO line_commits VALUES(?,0,'intent',0)", (fid,))
    eng.db.set_file(fid, "needs_review", reason="check the ERP")
    skip, problem = eng._resolve_progress(eng.db.one("SELECT * FROM files WHERE id=?", (fid,)), {"header": {}, "lines": []})
    assert problem
    assert eng.review_file(fid, "approve") == []
    assert eng._line_state(fid) == {} and eng.db.one("SELECT status FROM files")["status"] == "ready"


# ---------------------------------------------------------------- 13: lines that are already saved cannot be edited or renumbered
def test_saved_lines_cannot_be_changed_in_review(root):
    eng = prep(root, [("a1.pdf", "acme", 1, 12, False)])
    eng.set_run_state("running")
    while eng.process_proposals():
        pass
    for p in eng.db.all("SELECT * FROM proposals WHERE status='awaiting_approval'"):
        eng.approve_proposal(p["id"], "a", "ACME Apparel")
    from test_engine import settle
    settle(eng)
    f = eng.db.one("SELECT * FROM files WHERE status IN ('needs_review','ready')")
    if f["status"] == "ready":                                  # parked for review so that a person can edit it
        eng.db.set_file(f["id"], "needs_review", reason="test")
    ex = json.loads(f["extracted_json"])
    assert len(ex["lines"]) >= 3
    eng.db.run("INSERT INTO line_commits VALUES(?,1,'saved',0)", (f["id"],))
    deleted_first = {"header": ex["header"], "lines": ex["lines"][1:]}                                 # removing line 1 would renumber everything after it
    probs = eng.review_file(f["id"], "approve", values=deleted_first)
    assert probs and "already" in probs[0]["msg"] and eng.db.one("SELECT status FROM files WHERE id=?", (f["id"],))["status"] == "needs_review"
    edited_later = json.loads(json.dumps(ex["lines"]))
    edited_later[2]["qty"] = (edited_later[2].get("qty") or 0) + 1                                     # an unsaved line may be corrected
    assert eng.review_file(f["id"], "approve", values={"header": ex["header"], "lines": edited_later}, override=True) == []


# ---------------------------------------------------------------- 15: the first real order is checked by a person before the batch carries on
def test_batch_pauses_after_the_first_live_order(root):
    settings.save_local({"entry": {"pause_after_first_live": True}})
    eng = prep(root, [("a1.pdf", "acme", 1, 4, False), ("a2.pdf", "acme", 2, 4, False)])
    approve_all(eng)
    eng.enter_next()
    assert eng.run_state() == "paused" and "first real order" in eng.active_batch()["pause_reason"]
    assert sorted(r["status"] for r in eng.db.all("SELECT status FROM files")) == ["entered", "ready"]
    eng.batch_resume()
    while eng.enter_next():
        pass
    assert eng.db.counts_by_status().get("entered") == 2                                               # asked once, not for every order


# ---------------------------------------------------------------- 17: a saved patch is exact, and new files are kept too
def test_saved_local_changes_are_byte_exact_and_include_new_files(pair):
    from test_updater import ok
    dev, pc, publish = pair
    (pc / "app.py").write_bytes(b"print(2)\r\n# caf\xe9 \xff\r\n")                                       # CRLF and bytes that are not UTF-8
    (pc / "my_notes.txt").write_text("keep me\n")
    publish("1.1.0")
    res = updater.apply(pc, selfcheck=ok, converge=True)
    patch = next(p for p in res["kept"] if p.endswith(".patch"))
    data = open(patch, "rb").read()
    assert b"\r\n" in data and b"\xff" in data and b"\r\r\n" not in data
    assert any((paths.DATA / "local_changes").glob("*-untracked/my_notes.txt"))


# ---------------------------------------------------------------- 16: optional signature check
def test_update_is_refused_when_signing_is_required_and_the_release_is_not_signed(pair):
    from test_updater import ok
    dev, pc, publish = pair
    publish("1.1.0")
    paths.SITE.mkdir(exist_ok=True)
    (paths.SITE / "allowed_signers").write_text("dev@example.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZ\n")
    assert updater.check(pc)["signature"] == "required"
    with pytest.raises(updater.UpdateError, match="NOT signed"):
        updater.apply(pc, selfcheck=ok)
    assert updater.version(pc) == "1.0.0"
    (paths.SITE / "allowed_signers").unlink()
    assert updater.apply(pc, selfcheck=ok)["updated"]                                                  # without the file it is not required


# ---------------------------------------------------------------- 18-20
def test_testserver_host_is_only_accepted_by_the_test_app(root):
    eng = prep(root, [])
    assert TestClient(create_app(eng, start_threads=False)).get("/api/status").status_code == 200
    assert TestClient(create_app(eng, start_threads=True)).get("/api/status").status_code == 403


def test_a_second_copy_does_not_get_the_instance_lock(root):
    from erpflow import __main__ as m
    try:
        assert m._single_instance() is True
        saved = m._LOCK
        m._LOCK = None
        assert m._single_instance() is False                                                           # the first copy still holds it
    finally:
        m._LOCK = saved
        saved.close()


def test_a_busy_database_is_not_mistaken_for_a_damaged_one(root):
    from erpflow import db as dbmod
    d = DB()
    path = d.path
    d.conn.close()
    other = sqlite3.connect(path, timeout=1, isolation_level=None)
    other.execute("BEGIN EXCLUSIVE")
    try:
        assert dbmod._quick_check(path) is True                                                         # locked = busy, never replace it
    finally:
        other.execute("ROLLBACK"); other.close()
    with open(path, "r+b") as f:
        f.seek(2048); f.write(b"\x00garbage" * 400)
    assert dbmod._quick_check(path) is False


# fixtures reused from the updater tests
from test_updater import pair  # noqa: E402,F401
