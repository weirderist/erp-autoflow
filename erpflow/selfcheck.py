"""Does THIS program version work with THIS company's own files? Run after every update (and by hand: python -m erpflow.selfcheck).

Checks, with the new code and the files in site/ and data/: settings load, the ERP adapter file parses and only uses step types this version knows,
every approved format loads, the database opens and is not newer than the program. A problem makes the updater undo the update.
"""
import json
import sys
from pathlib import Path

from . import paths, settings


def problems():
    out = []
    try:
        settings.load()
    except Exception as e:
        out.append(f"settings: {e}")
    f = settings.resolve(settings.load()["entry"]["adapter_config"]) if not out else None
    if f is not None and f.exists():
        from .erp.dsl import adapter_problems, prepare
        try:
            cfg = json.loads(f.read_text(encoding="utf-8"))
            prepare(cfg)                             # judged as the program will run it, never as it lies on disk
            out +=[f"{f.name}: {m}" for m in adapter_problems(cfg)]
        except Exception as e:
            out.append(f"{f.name}: cannot be read ({e})")
    try:
        from . import recipe
        for ff in sorted(paths.FORMATS.glob("*.json")):
            try:
                recipe.Recipe.model_validate_json(ff.read_text(encoding="utf-8"))
            except Exception as e:
                out.append(f"format {ff.name}: {str(e)[:120]}")
    except Exception as e:
        out.append(f"formats: {e}")
    try:
        # The real database is only READ. Opening it with the new code would stamp the new data version into it, and a self-check that then
        # fails (and is undone) would leave data the old program refuses to open. A COPY is opened instead, with the new code.
        import shutil
        import sqlite3
        import tempfile
        from .db import DB, SCHEMA_VERSION
        src = paths.DATA / "queue.db"
        if src.exists():
            ro = sqlite3.connect(f"file:{src.as_posix()}?mode=ro", uri=True, timeout=15)
            try:
                r = ro.execute("SELECT v FROM kv WHERE k='schema_version'").fetchone()
                if r and int(json.loads(r[0])) > SCHEMA_VERSION:
                    out.append("database: the data was written by a newer version than this program")
                with tempfile.TemporaryDirectory() as td:
                    tmp = sqlite3.connect(str(Path(td) / "queue.db"))
                    ro.backup(tmp)
                    tmp.close()
                    DB(Path(td) / "queue.db").conn.close()
            finally:
                ro.close()
    except Exception as e:
        out.append(f"database: {e}")
    try:
        import erpflow.server, erpflow.engine  # noqa: F401
    except Exception as e:
        out.append(f"program does not start: {e}")
    return out


def main():
    ps = problems()
    if ps:
        print("SELF-CHECK FAILED:")
        for p in ps:
            print("  -", p)
        return 1
    print("Self-check passed: this version works with this PC's files.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
