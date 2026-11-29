"""The problem report must be safe to paste: no names, numbers, addresses or file names."""
import time

from erpflow.db import DB
from tools import error_report


def test_the_report_shows_the_problem_and_hides_everything_private(root):
    db = DB()
    (root / "site").mkdir(exist_ok=True)
    (root / "site" / "mask_terms.txt").write_text("Hidden Buyer GmbH\n", encoding="utf-8")
    db.event("error", "Hidden Buyer GmbH order 4500123.pdf: step 3 (click #btnAdd): TimeoutError at http://erp.example.org:8080/x with 'ROYAL BLUE'")
    db.event("error", 'Traceback (most recent call last):\n  File "C:\\Users\\someone\\erpflow\\engine.py", line 12, in x\n    y()\nKeyError: \'z\'')
    db.insert("files", path="a", name="a", status="needs_review", reason="PO 4500123 of Hidden Buyer GmbH is wrong", first_seen=time.time())
    text = "\n".join(error_report.report())
    for private in ("Hidden Buyer", "4500123", "example.org", "ROYAL BLUE", "someone"):
        assert private not in text, private
    assert "TimeoutError" in text and "engine.py" in text and "KeyError" in text and "needs_review 1" in text
