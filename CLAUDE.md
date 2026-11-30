# ERP Autoflow: rules for Claude Code sessions in this repo

Purpose: enter data from buyer purchase-order PDFs into a browser-only ERP (garment production). The end user is non-technical:
they drop PDFs in `inbox/`, press Start/Pause/Resume in the local GUI, and watch progress. A mistake in the ERP costs the owner his reputation.

## Hard rules
- **Never run `git commit` or `git push`.** Give the user the commands; they run git themselves. Pulling and status are fine.
- **Fail closed.** Anything uncertain goes to the Needs-you list, never into the ERP. Never loosen a validation to make a file pass.
- **LIVE is the default mode** (owner's decision, 2026-11-30). A connected PC switches to LIVE once at the first start of that version, and the first real
  order is entered alone for a person to check. Practice mode must never press Save. Switching to LIVE in the GUI asks one confirmation. Tests never touch a
  real ERP: fake pages and the mock ERP only. Never retry after a step marked `commit` has run.
- **Autonomous by default** (owner, 2026-11-30: a person only for rare things; `entry.pause_on_failure` false). One stuck order never stops the
  others; slow pages, an unreadable order list, an unreachable ERP and Claude's usage limit are waited out; a half-entered order is continued once by
  itself (staged ERP only, saved steps skipped, an unsure Save only looked for, never repeated). The batch pauses only for: two stuck orders in a row,
  the same step twice, sign-in, a closed window, a read-back mismatch.
- **The real ERP process** (screen recording, 2026-11-30): Add order, + on its row, Style form (extra master colours removed), SHIPMENT INFO,
  + on the style's row, one SAVE for sizes and rates. A step file made from the first survey (no `flow` key) gets the shipment and read-back
  steps from the shipped example (`dsl.bring_up_to_date`). Saved but unreadable at read-back = Needs you, batch goes on, never marked entered.
- **Formats approve themselves** (owner, 2026-11-30; `auto_approve_formats`) when the sample reads with no problem, the buyer is named and a printed
  total or the first-order check will confirm the figures. Missing or doubtful information, and a second repair of a layout, go to a person.
- **Do not ask the ERP vendor or the IT team** for anything (user's rule). Learn the form by recording it (`playwright codegen`).
- **What Claude (`claude -p`) may do:** write recipes and fix doubtful values from MASKED text (digits and `site/mask_terms.txt` terms hidden); and check
  the FIRST real order of every format before each Save (`erpflow/firstcheck.py`), where it sees that one order's real digits (terms still hidden). Apart from self-repair
  below, it has no tools; it never drives the browser and no prose reply is ever used. Passwords and hidden boxes are never read. The API key must stay stripped from the child env
  (tests check this).
- **Stuck handling** (`erpflow/stuck.py`, owner's decision 2026-11-30, the one UNMASKED call): when live entry stops, one Sonnet call sees the stage, the
  error, a screenshot, the page text and an element list. The program acts, only from a whitelist: OK on a harmless box, look in the ERP again, retry a step
  that does not save, or use another selector it has checked itself. Never: press Save again, pass a danger/`SAVE_DENY` word, act on `saved: unknown`, or
  believe `saved: yes` without the `verify` look. One call per stop, one recovery per stage, wait (not Needs you) at the usage limit, never a sign-in page.
  Accepted selectors go to `site/erp_adapter.json` (`selector_overrides`); confirmed harmless texts go to Settings `harmless_popups` (a phrase excuses only itself).
- **Self-repair** (`erpflow/selffix.py`, owner's decision 2026-11-30, fully automatic, no person approves): an order stopped for good by the ERP
  page starts `claude -p --restricted` beside the entry work (applied only between orders): it edits a COPY of the program (file tools only, no shell or web, no .env/site/data). Only
  `erp/dsl.py` and `config/examples/*.json` may change; locked and checked by the program: what presses Save, ERP message judging, value checks,
  typed values, read-back, addresses, new clicks on Save-like things, imports, and every test. The whole suite must pass; then it is applied,
  selfcheck runs, the program restarts and the batch carries on. The real page is the judge: without it nothing is repaired; new ids and attribute values must be on it, and a changed failing step must find exactly one thing on it. The retried order is the trial: unless it goes in, or the failed step is now carried out, the repair is removed again. Once per kind of stop, 3 a day; an official update removes the repair. The page
  text of the stop is written into the copy for that call and deleted with it. Never widen the locks to let a repair through. Pages seen in orders that went in are kept in `data/erp_pages` (never sent anywhere) and replayed with the old and new program: what worked must still work. A repair is preferably DATA in `site/step_repairs.json` (change how a step is found, or insert a click/wait/sleep/goto): same locks and page judging, no test run, no restart, kept across updates.
- **ERP messages:** a danger word (`dsl.DANGER_WORDS`) or a Settings stop word stops the order; harmless phrases win; anything else gets OK. Directly
  after a Save, a refusing (`SAVE_DENY`) or unknown (not `SAVE_DONE`/`allow`) message also stops, and NO message is not an error: the stage's `verify`
  steps look in the ERP, and only what is seen counts as saved. A step whose Save was pressed is never typed again.
- **Automatic sign-in** (`erpflow/erp/autologin.py`) keeps its loop limits: 2 tries, 6 an hour, stop on a refused password or repeated sign-outs.
- Real buyer PDF files and `data/` are never committed and never leave the PC, with two exceptions: the first-entry check sends the TEXT and values of one order to Claude, and stuck handling sends a picture and the text of the ERP page where entry stopped (not written to disk). `site/` (adapter, field list, formats, notes) is never committed either: formats name buyers.
- Do not run Claude on real documents just to test; each call spends the user's Pro allowance. Use the stub/fake in tests.

## Dev Claude
Settings > Open Dev Claude (`dev_claude.bat`, owner's decision 2026-11-30): an interactive session on the office PC that works by
`docs/DEV_CLAUDE.md`. There, and only there, Claude may drive the real ERP, with the person's yes before every Save and the person signing in.
Never add permission-skipping flags to the launcher.

## Layout
`erpflow/` code: `pdfread` (pdfplumber + Tesseract) -> `fingerprint` (format match / clustering) -> `extract` (recipe applied locally) -> `validate` -> `engine` (queue, 2 threads: prep + entry) -> `erp/` adapters (`mock`, `dsl` = Playwright driven by `config/erp_adapter.json`).
`claude_cli.py` wraps `claude -p`; `server.py` + `webui/` = GUI; `mock_erp.py` + `mock_erp/` = practice ERP page.
Recipes are data (JSON), never code. Thresholds live in `config/settings.json` (`erpflow/settings.py` has defaults): match >= 0.98 local read, below that one agent.
Also: `settings.py` (+ `data/local_settings.json` written by the Settings page), `envfile.py` (.env), `localdraft.py`, `rules.py`; `mock_erp2/` = multi-screen practice ERP (`/mock-erp2/`); `tools/steps_from_codegen.py` turns a `playwright codegen` recording into DSL steps; `webui/app.css` = window layout.
GUI rule: colours only via `var(--...)` from `webui/theme.css`; insert PDF text with `textContent`, never `innerHTML`.

## Tests
`python -m pytest tests -q` (needs `requirements-dev.txt`; the e2e test needs Playwright's Chromium: `playwright install chromium`).
Synthetic PDFs come from `tests/make_samples.py`. Add a test for every bug found on real files (with an anonymised synthetic equivalent).

## To finish on site (see README "First day")
Record the real ERP form into `site/erp_adapter.json` and `site/erp_fields.json`; choose the duplicate key (`duplicate_key` in settings); run `selftest` on the Claude tab to measure token overhead; verify `claude -p` flags with `claude --help`.
