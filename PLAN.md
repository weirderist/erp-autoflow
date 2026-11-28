# Plan: from demo to the real thing

Status: engine, GUI, practice ERP, tests, probe tools are done. Unknown until the ERP is seen: login method, form fields, buyer formats.

## 1. Decisions already made
- Credentials: ERP user and password live in `.env` on the target PC only (git-ignored). The automated browser keeps a persistent profile, so after the first login the session cookie is reused and nobody is asked again. A GUI "ERP login" box writes `.env` (the password is never shown back). If the ERP uses 2FA, a captcha or an expiring session, the queue pauses with "please log in" and continues after one human login.
- Fields: nothing about the ERP form is hard-coded. `site/erp_fields.json` (what is required) and `site/erp_adapter.json` (the steps) are written from the recording tomorrow.
- Claude only learns new layouts from masked text; values are always read locally.

## 2. To build (independent of the ERP)
DONE on 28 Nov: batches (inbox -> queue/<date_time>, one at a time, Start/Pause/Resume/Emergency stop/Continue/Cancel), Batches tab, built-in Claude-free drafter for plainly laid out text PDFs (`localdraft.py`), learned field-shape rules (`rules.py`). DONE on 29 Nov: Settings page (ERP login -> .env, inbox folder, speed, gap, Claude limits; saved in data/local_settings.json, never git), desktop shortcuts + windowless launcher + auto-quit (`install_shortcuts.bat`, `ERP Autoflow.vbs`), left-nav UI with History grouped by day/hour, per-batch and full CSV export, archive and cancel-all-waiting, Mock ERP 2 (multi-screen flow) with `config/examples/multiscreen_like.json`, `record.bat` + `tools/steps_from_codegen.py` (recording -> steps). STILL TO DO: everything that needs the real ERP and real PDFs.

1. **Batches and history.** Every file gets a batch: files arriving less than 30 minutes after the previous one join the same batch (setting `batch_gap_minutes`), otherwise a new batch starts. Batch label: "28 Nov 2026, 14:05 (12 files)". History tab: list by day and hour, counts per status, started/finished, drill-down to each file (PO, ERP reference, picture), CSV export of a batch report. Nothing is ever deleted from history.
2. **Queue controls.** Queue view with filters (batch, status, buyer, search by PO or file name), per-batch Pause/Resume/Cancel, retry failed, skip, "enter this batch first". Entered files are never entered twice (duplicate key on buyer + PO, plus file hash).
3. **Archive.** Processed PDFs move from `inbox` to `archive\YYYY-MM-DD\<batch>\`; files needing a person stay visible in the inbox view. The DB remembers the original path.
4. **Desktop.** `install_shortcuts.bat`: Desktop shortcut "ERP Inbox" (opens the inbox folder; setting `inbox_dir` can point it at `Desktop\ERP Inbox`) and "ERP Autoflow" (launches the app with no black window via pythonw, icon, auto-exit when the window is closed and the queue is idle). A button "Open inbox folder" in the GUI.
5. **UI that looks like the product.** Left navigation (Today, Queue, Batches, Needs you, Formats, Settings) with counts. Plain words: "Practice run" / "Live" instead of rehearsal; no "(practice ERP)" label; empty state "Drop PDFs into the inbox"; one clear Start button; no developer tabs: the Claude tab moves into Settings > Advanced. First-run checklist: ERP login works, Claude is logged in, inbox exists, Tesseract present.
6. **Settings page.** ERP login (writes `.env`), inbox folder, entry speed, batch gap, Live/Practice, Claude hourly cap.

## 3. Tomorrow at the ERP PC (about one hour; two phases)
**Phase A (about 20 min, before cloning; nothing needs installing except Python):**
1. Copy `tools\probe.py` from GitHub (open the file, Raw, save) and run `python probe.py C:\path\to\pdfs`. Send me `probe_report.md`.
2. `pip install playwright` then `playwright codegen <erp url>`. In the recorder window enter ONE order by hand: log in, open a new order, fill the header, add two lines with sizes, press Save. Copy the generated code from the Inspector and send it to me. Do this twice (a short order and one with several size rows) if time allows.
3. Screenshots: empty form, filled form, the screen after Save, and the screen when a duplicate PO is entered (try it deliberately on a test record only if the ERP allows deleting it; otherwise just describe what happens).
4. Answer the questions in section 4.

**Phase B (I work here, 30 to 40 min):** I turn the recording into `erp_adapter.json` and `erp_fields.json`, adapt the recipe schema to the real field names, and finish whatever of section 2 is left.

**Phase C (about 20 min, after I say go):** `git clone`, `setup.bat`, `install_shortcuts.bat`, enter the ERP login in Settings, drop 3 to 5 real PDFs in the inbox, approve the formats, run PRACTICE mode, compare the pictures with the PDFs, then `selftest` (Claude tab / Settings). Go Live only on one order first and check it in the ERP by hand.

If the hour runs out after A, nothing is lost: B happens here and C is the next slot.

## 4. What I need from you, and how
| Need | How to get it |
|---|---|
| PC facts | `probe_report.md` |
| ERP URL and login type (plain, 2FA, captcha, SSO), session timeout | Look at the login page; ask the user whether it logs them out |
| Form recording | `playwright codegen`, paste the code |
| Required fields; date and number formats; what a duplicate PO does; what appears after Save | Your notes or screenshots from the recording |
| Rules: duplicate key; several POs per PDF; revisions; what to do with sizes the ERP does not know | A short answer to each |
| Buyer layouts | `python tools\inspect_pdfs.py <folder> 15` after setup (masked), plus the names to add to `config\mask_terms.txt` |
| Volume | Rough count of PDFs and buyers, and how many arrive per day |
| Claude | `claude auth status` (inside the probe), and a successful Test Claude connection |

## 5. How it works (one paragraph for the user)
Put PDFs in the inbox. Press Start. New buyer layouts appear in Needs you once: compare, type the buyer name, Approve. Every later order of that buyer is read automatically, checked (sizes add up, totals match), typed into the ERP, read back and compared. Anything doubtful stops in Needs you; any ERP error pauses the whole queue. History shows what was entered when.

## 6. Risks to settle early
- 2FA or captcha on the ERP login: automation needs one human login per session.
- Fields that cannot be typed reliably (custom widgets, drop-downs loaded by script): found during the recording.
- Scans: OCR quality decides how much falls to Needs you.
- Slow ERP: entry speed is a setting; 600 orders at about 1 minute each is about 10 hours of unattended running.
