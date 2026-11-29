"""Mock adapter: a pretend ERP held in memory. Nothing is typed anywhere. Used until the real ERP is recorded, and in tests.

Failure injection for tests: set `fail_next` to "structural" (layout changed), "corrupt" (ERP stores a wrong quantity),
or "abort_before_save".
"""
import copy
import itertools

from .base import Adapter, Aborted, EntryResult, StructuralError, compare_values

_counter = itertools.count(1)


class MockAdapter(Adapter):
    name = "mock"

    def __init__(self):
        self.records = {}
        self.fail_next = None

    def enter(self, values, rehearsal, abort, tag, skip_lines=(), hook=None, skip_stages=(), known=None):
        mode, self.fail_next = self.fail_next, None
        if mode == "structural":
            raise StructuralError("mock: selector '#po_number' not found (simulated ERP layout change)")
        if abort is not None and abort.is_set():
            raise Aborted()
        if rehearsal:
            return EntryResult(ok=True, rehearsal=True, committed=False, message="mock rehearsal: form filled, Save not pressed")
        ref = f"MOCK-{next(_counter):04d}"
        stored = copy.deepcopy(values)
        if mode == "corrupt" and stored["lines"]:
            stored["lines"][0]["qty"] = (stored["lines"][0].get("qty") or 0) + 1
        self.records[ref] = stored
        readback = copy.deepcopy(stored)
        mism = compare_values(values, readback)
        return EntryResult(ok=not mism, rehearsal=False, committed=True, erp_ref=ref, readback=readback, mismatches=mism,
                           message="saved in the mock ERP" if not mism else "READ-BACK MISMATCH")
