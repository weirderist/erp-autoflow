import json
import shutil
import sys
from pathlib import Path

import pytest

CODE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CODE))
sys.path.insert(0, str(CODE / "tests"))

from erpflow import paths, recipe, settings  # noqa: E402


@pytest.fixture()
def root(tmp_path):
    paths.configure(tmp_path)
    for f in ("erp_fields.json", "erp_adapter.json"):
        shutil.copy(CODE / "config" / f, paths.CONFIG / f)
    (paths.CONFIG / "mask_terms.txt").write_text("", encoding="utf-8")
    (paths.CONFIG / "settings.json").write_text(json.dumps(
        {"entry": {"adapter": "mock", "rehearsal": False, "delay_s": 0, "headless": True, "pause_after_first_live": False, "pause_on_failure": True}, "review_first_n": 1, "autofix": False, "first_entry_check": False, "claude_stuck_help": False, "auto_approve_formats": False, "local_draft": False,
         "claude": {"binary": "claude-is-switched-off-in-tests"}}), encoding="utf-8")
    settings._cache.update(mtime=None, value=None, root=None)
    yield tmp_path
    paths.configure(CODE)


def fixture_draft(name):
    return recipe.RecipeDraft.model_validate_json((CODE / "tests" / "fixtures" / f"{name}_recipe.json").read_text())
