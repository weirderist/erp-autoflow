# Changes

## 0.4.0
- Batches, History, Settings, desktop shortcuts, CSV reports, archive.
- Protection against power cuts and network outages while an order is being saved (per-line tracking, safe resume).
- Everything company-specific lives in `site/` (never committed); leak check blocks commits and pushes with buyer or company information.
- In-app updates (Settings > Updates), `update.bat`, `rollback.bat`.
