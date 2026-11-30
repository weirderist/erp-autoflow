# ERP Autoflow: rules for Claude Code sessions in this repo

Purpose: enter data from buyer purchase-order PDFs into a browser-only ERP (garment production). The end user is non-technical:
they drop PDFs in `inbox/`, press Start/Pause/Resume in the local GUI, and watch progress. A mistake in the ERP costs the owner his reputation.

## Hard rules
- **Never run `git commit` or `git push`.** Give the user the commands; they run git themselves. Pulling and status are fine.
- **Fail closed.** Anything uncertain goes to the Needs-you list, never into the ERP. Never loosen a validation to make a file pass.
- **LIVE is the default mode** (owner's decision, 2026-11-30). A connected PC switches to LIVE once at the first start of that version, and the first real
  order is entered alone for a person to check. Practice mode must never press Save. Switching to LIVE in the GUI asks one confirmation. Tests never touch a
  real ERP: fake pages and the mock ERP only. Never retry after a step marked `commit` has run.
- **Do not ask the ERP vendor or the IT team** for anything (user's rule). Learn the form by recording it (`playwright codegen`).
- **What Claude (`claude -p`) may do:** write recipes and fix doubtful values from MASKED text (digits and `site/mask_terms.txt` terms hidden); and check
  the FIRST real order of every format before each Save (`erpflow/firstcheck.py`), where it sees that one order's real digits (terms still hidden). It has no
  tools and never drives the browser; no prose reply is ever used. Passwords and hidden boxes are never read. The API key must stay stripped from the child env
  (tests check this).
- **ERP messages:** a danger word (`dsl.DANGER_WORDS`) or a Settings stop word stops the order; harmless phrases win; anything else gets OK.
- **Automatic sign-in** (`erpflow/erp/autologin.py`) keeps its loop limits: 2 tries, 6 an hour, stop on a refused password or repeated sign-outs.
- Real buyer PDF files and `data/` are never committed and never leave the PC, with one exception: the first-entry check below sends the TEXT and values of that one order to Claude. `site/` (adapter, field list, formats, notes) is never committed either: formats name buyers.
- Do not run Claude on real documents just to test; each call spends the user's Pro allowance. Use the stub/fake in tests.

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
