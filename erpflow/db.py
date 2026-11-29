"""SQLite store: the queue, proposals, entries, Claude call log and events.

Every write is committed at once (autocommit + WAL), so a power cut loses at most the statement in flight.
One lock serialises access because the GUI thread and the two worker threads share the connection.
"""
import glob
import json
import os
import shutil
import sqlite3
import threading
import time

from . import paths

SCHEMA = """
CREATE TABLE IF NOT EXISTS files(
 id INTEGER PRIMARY KEY AUTOINCREMENT, path TEXT UNIQUE NOT NULL, name TEXT, sha256 TEXT, size INTEGER,
 status TEXT NOT NULL DEFAULT 'new', reason TEXT, format_id TEXT, cluster_id INTEGER,
 source_type TEXT, match_score REAL, pages INTEGER, buyer TEXT,
 extracted_json TEXT, problems_json TEXT, edited INTEGER DEFAULT 0,
 first_seen REAL, updated REAL, batch_id TEXT);
CREATE INDEX IF NOT EXISTS ix_files_status ON files(status);
CREATE TABLE IF NOT EXISTS batches(
 id TEXT PRIMARY KEY, created REAL, status TEXT NOT NULL DEFAULT 'queued', started REAL, finished REAL,
 last_added REAL, pause_reason TEXT);
CREATE TABLE IF NOT EXISTS field_sigs(
 format_id TEXT, field TEXT, sig TEXT, files INTEGER DEFAULT 0, PRIMARY KEY(format_id, field, sig));
CREATE TABLE IF NOT EXISTS rule_learned(file_id INTEGER PRIMARY KEY);
CREATE TABLE IF NOT EXISTS clusters(
 id INTEGER PRIMARY KEY AUTOINCREMENT, source_type TEXT, n INTEGER DEFAULT 0, token_counts TEXT,
 blocked INTEGER DEFAULT 0, created REAL);
CREATE TABLE IF NOT EXISTS proposals(
 id INTEGER PRIMARY KEY AUTOINCREMENT, cluster_id INTEGER, kind TEXT, base_format TEXT, agents_needed INTEGER,
 status TEXT, sample_file_id INTEGER, problems_json TEXT,
 draft_a TEXT, draft_b TEXT, values_a TEXT, values_b TEXT, report_json TEXT, request_text TEXT,
 error TEXT, retry_after REAL, attempts INTEGER DEFAULT 0, created REAL, updated REAL);
CREATE TABLE IF NOT EXISTS format_stats(
 format_id TEXT PRIMARY KEY, review_remaining INTEGER, auto_ok INTEGER DEFAULT 0,
 reviewed_ok INTEGER DEFAULT 0, failed INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS entries(
 id INTEGER PRIMARY KEY AUTOINCREMENT, file_id INTEGER, po_key TEXT, mode TEXT, ok INTEGER, erp_ref TEXT,
 typed_json TEXT, readback_json TEXT, screenshot TEXT, message TEXT, ts REAL);
CREATE TABLE IF NOT EXISTS claude_calls(
 id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, proposal_id INTEGER, kind TEXT, ok INTEGER,
 input_tokens INTEGER, output_tokens INTEGER, cache_read INTEGER, cache_write INTEGER,
 cost_usd REAL, seconds REAL, error TEXT);
CREATE TABLE IF NOT EXISTS events(
 id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, level TEXT, file_id INTEGER, msg TEXT);
CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS hand_values(
 file_id INTEGER, field TEXT, value TEXT, evidence TEXT, brand TEXT, ts REAL, PRIMARY KEY(file_id, field));
CREATE TABLE IF NOT EXISTS learned_rules(
 id INTEGER PRIMARY KEY AUTOINCREMENT, field TEXT, brand TEXT, kind TEXT, trigger TEXT, value TEXT, support INTEGER, against INTEGER,
 examples_json TEXT, status TEXT DEFAULT 'proposed', created REAL);
CREATE TABLE IF NOT EXISTS line_commits(
 file_id INTEGER, line_no INTEGER, state TEXT, ts REAL, PRIMARY KEY(file_id, line_no));
"""


BACKUPS_KEPT = 12
SCHEMA_VERSION = 3          # raise it when a release changes the tables; releases only ADD tables/columns, so an older program can still read a newer file except for the new parts


class DataNewerThanProgram(Exception):
    pass


def _quick_check(path):
    try:
        c = sqlite3.connect(path, timeout=30)
        try:
            return c.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        finally:
            c.close()
    except sqlite3.OperationalError as e:
        if "locked" in str(e).lower() or "busy" in str(e).lower():
            return True                       # another copy is writing: the file is healthy, only busy. Never replace it.
        return False
    except sqlite3.DatabaseError:
        return False


class DB:
    def __init__(self, path=None):
        self.path = str(path or (paths.DATA / "queue.db"))
        self.recovered_from = None
        self.damaged = False                 # True when the file was damaged (restored from a backup, or started empty)
        if os.path.exists(self.path) and not _quick_check(self.path):          # damaged by a power cut: put the newest backup in its place
            bk = sorted(glob.glob(os.path.join(os.path.dirname(self.path), "backups", "queue-*.db")))
            self.damaged = True
            os.replace(self.path, self.path + ".damaged")
            for ext in ("-wal", "-shm"):
                if os.path.exists(self.path + ext):
                    os.replace(self.path + ext, self.path + ".damaged" + ext)
            if bk:
                shutil.copy2(bk[-1], self.path)
                self.recovered_from = bk[-1]
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None, timeout=30)
        self.conn.row_factory = sqlite3.Row
        with self.lock:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA synchronous=FULL")
            self.conn.executescript(SCHEMA)
            cols = [r[1] for r in self.conn.execute("PRAGMA table_info(files)")]
            if "batch_id" not in cols:                       # database made before batches existed
                self.conn.execute("ALTER TABLE files ADD COLUMN batch_id TEXT")
            self.conn.execute("CREATE INDEX IF NOT EXISTS ix_files_batch ON files(batch_id)")
            if "committed" not in [r[1] for r in self.conn.execute("PRAGMA table_info(entries)")]:
                self.conn.execute("ALTER TABLE entries ADD COLUMN committed INTEGER DEFAULT 0")    # 1 = the Save click happened (or may have)
        stored = self.kv_get("schema_version", 0)
        if stored > SCHEMA_VERSION:
            raise DataNewerThanProgram(f"This PC's data was written by a newer version of the program (data version {stored}, program {SCHEMA_VERSION}). "
                                       "Update the program (Settings > Updates) instead of going back.")
        if stored != SCHEMA_VERSION:
            self.kv_set("schema_version", SCHEMA_VERSION)

    def backup(self):
        """Consistent copy of the database into data/backups/ (hourly granularity, newest BACKUPS_KEPT kept)."""
        d = os.path.join(os.path.dirname(self.path), "backups")
        os.makedirs(d, exist_ok=True)
        target = os.path.join(d, time.strftime("queue-%Y%m%d-%H%M.db"))
        tmp = target + ".part"
        with self.lock:
            dst = sqlite3.connect(tmp)
            try:
                self.conn.backup(dst)
            finally:
                dst.close()
        os.replace(tmp, target)
        for old in sorted(glob.glob(os.path.join(d, "queue-*.db")))[:-BACKUPS_KEPT]:
            try:
                os.remove(old)
            except OSError:
                pass
        return target

    # ---- basic helpers -------------------------------------------------
    def run(self, sql, args=()):
        with self.lock:
            cur = self.conn.execute(sql, args)
            return cur

    def all(self, sql, args=()):
        with self.lock:
            return [dict(r) for r in self.conn.execute(sql, args).fetchall()]

    def one(self, sql, args=()):
        with self.lock:
            r = self.conn.execute(sql, args).fetchone()
            return dict(r) if r else None

    def insert(self, table, **f):
        cols = ",".join(f)
        qs = ",".join("?" * len(f))
        with self.lock:
            return self.conn.execute(f"INSERT INTO {table}({cols}) VALUES({qs})", tuple(f.values())).lastrowid

    def update(self, table, row_id, key="id", **f):
        if not f:
            return
        sets = ",".join(f"{k}=?" for k in f)
        with self.lock:
            self.conn.execute(f"UPDATE {table} SET {sets} WHERE {key}=?", (*f.values(), row_id))

    # ---- key/value -----------------------------------------------------
    def kv_get(self, k, default=None):
        r = self.one("SELECT v FROM kv WHERE k=?", (k,))
        return json.loads(r["v"]) if r else default

    def kv_set(self, k, v):
        self.run("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, json.dumps(v)))

    # ---- files ---------------------------------------------------------
    def set_file(self, file_id, status=None, reason="__keep__", **f):
        """Move a file to a new status; reason is cleared unless given. Always stamps `updated`."""
        if status is not None:
            f["status"] = status
        if reason != "__keep__":
            f["reason"] = reason
        f["updated"] = time.time()
        self.update("files", file_id, **f)

    def event(self, level, msg, file_id=None):
        self.insert("events", ts=time.time(), level=level, file_id=file_id, msg=str(msg)[:2000])

    def counts_by_status(self):
        return {r["status"]: r["n"] for r in self.all("SELECT status, COUNT(*) n FROM files GROUP BY status")}
