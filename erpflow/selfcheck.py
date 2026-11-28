"""Does THIS program version work with THIS company's own files? Run after every update (and by hand: python -m erpflow.selfcheck).

Checks, with the new code and the files in site/ and data/: settings load, the ERP adapter file parses and only uses step types this version knows,
every approved format loads, the database opens and is not newer than the program. A problem makes the updater undo the update.
"""
import json
import sys

from . import paths, settings


def problems():
    out = []
    try:
        settings.load()
    except Exception as e:
        out.append(f"settings: {e}")
    f = settings.resolve(settings.load()["entry"]["adapter_config"]) if not out else None
    if f is not None and f.exists():
        from .erp.dsl import STEP_TYPES
        try:
            cfg = json.loads(f.read_text(encoding="utf-8"))

            def walk(steps, where):
                for i, st in enumerate(steps or []):
                    if st.get("do") not in STEP_TYPES:
                        out.append(f"{f.name}: {where} step {i + 1}: unknown step type {st.get('do')!r} (this version does not know it)")
                    walk(st.get("steps"), f"{where}/for_each")
            for sec in ("open_new", "entry"):
                walk(cfg.get(sec), sec)
            walk((cfg.get("login") or {}).get("steps"), "login")
            walk((cfg.get("readback") or {}).get("steps"), "readback")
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
        from .db import DB
        paths.ensure_dirs()
        DB().conn.close()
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
