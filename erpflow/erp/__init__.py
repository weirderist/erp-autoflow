"""ERP adapters. Pick one with settings entry.adapter: "mock" (nothing leaves the program) or "playwright" (a real browser)."""
from .base import Aborted, Adapter, BrowserClosed, CheckStop, EntryResult, ERPError, OrderNotFound, Stopped, StructuralError, compare_values  # noqa: F401


def make_adapter():
    from .. import settings
    cfg = settings.load()
    kind = cfg["entry"]["adapter"]
    if kind == "mock":
        from .mock import MockAdapter
        return MockAdapter()
    if kind == "playwright":
        from .dsl import PlaywrightAdapter
        return PlaywrightAdapter()
    raise ERPError(f"unknown adapter {kind!r} in settings entry.adapter")
