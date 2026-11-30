# ERP Autoflow

Reads buyer purchase-order PDFs and types them into the browser-only ERP, learning each new buyer layout once.

## For the person using it
1. Double-click the **ERP Autoflow** shortcut on the Desktop (made by `install_shortcuts.bat`; no black window). The window opens; closing it quits the program when nothing is running. (Without the shortcut: **start.bat**, and keep the black window open.)
2. Copy the PDF files into the **inbox** folder (shown on the Home page). They move into the queue at once, one **batch** per drop, named by date and time (for example `2026-11-28_14-05-33`).
3. Press **Start** on the batch. One batch runs at a time; the others wait in the queue. The Home page says the mode in large text. The program saves orders in the ERP (**LIVE**) by default; the first real order is entered alone and the batch pauses so you can check it. In **practice** it fills the ERP form and takes a picture but does **not** save.
4. When a new buyer layout appears, the **Needs you** tab shows the file next to what was read. Check it, type the buyer name, press **Approve**.
5. One button on Home switches between **practice run** and **LIVE**. The program signs in to the ERP by itself with the saved login; you can always sign in by hand in the ERP window.
6. **Pause** stops after the current order; **Resume** carries on. **Emergency stop** abandons the order being typed if Save has not been pressed yet; after checking the ERP press **Resume**. **Cancel batch** drops the orders not yet entered.
Anything unusual (unreadable scan, number that does not add up, ERP error) stops at **Needs you**; nothing doubtful is ever entered.

Other pages: **History** (every batch by day and hour, CSV report per batch, archive finished batches out of the queue folder), **Files**, **Buyer formats** (learned rules), **Settings** (ERP login, inbox folder, speed, batch gap, Claude limits), **Activity log**, **Claude**.

## If the power or the network fails
- Every change is written to the database at once; a copy is made every 30 minutes (`data/backups`), and a damaged database is replaced by the newest copy at start-up.
- Each style line the ERP saves separately is recorded **before** the Save click and again when it is done. After a power cut or a dropped connection the batch is paused and the file waits under **Needs you** with "N of M lines were saved in the ERP". After you look in the ERP and press approve, the program asks the ERP whether any line in doubt is there and types **only the missing lines**; finally the whole order is read back and compared.
- Before every order the ERP address is tried; if it cannot be reached the program waits (5 minutes by default), then pauses without touching the order. Press **Resume** when the network is back.
- **Emergency stop** during an order stops after the line being saved, never in the middle of one.
- PDFs are copied into the queue under a temporary name first; PDFs found in the queue folder after a power cut are registered at start-up.
- Not covered: a record the ERP itself keeps half-saved, or somebody editing the same order in the ERP at the same time. The read-back after each order catches differences.

## Setup on a new PC
1. Install Python 3.11+, (optional, for scans) Tesseract OCR, and Claude Code (native installer; run `claude` once and log in with the Pro account).
2. `git clone <repo>` then double-click **setup.bat**. Put the ERP login into `.env`.
3. **install_shortcuts.bat** (Desktop shortcuts "ERP Autoflow" and "ERP Inbox"; run again after moving the inbox in Settings), then open the app and fill in **Settings > ERP login**.

## First day on site
- Copy ~10 real PDFs into `inbox/` and look at the Needs-you list. Test table reading on every buyer.
- Record the ERP entry form: `record.bat style_entry <erp url>` (saves `data\recordings\style_entry.py`), then turn it into steps: `python tools\steps_from_codegen.py data\recordings\style_entry.py --map "<PO typed>={po_number}" --map "<style typed>={style}" --wrap sizes=A-B --wrap lines=C-D --into site\erp_adapter.json --section entry` (run it without `--into` first to see the numbered listing and the warnings; `config/examples/multiscreen_like.json` shows the multi-screen shape: order list, StyleAdd on the order's row, colour only if empty, size boxes with Tab, popup OK, read-back). Fill `site/erp_fields.json` with the real required fields (copy `config/erp_fields.json` there first).
- Set `entry.adapter` to `"playwright"` in `config/settings.json`. Switch to the practice run until the pictures match the PDFs.
- Choose the duplicate key (`duplicate_key`, default buyer + PO number).
- Claude tab -> **Test Claude connection**: confirms login and measures the fixed token cost of one call.
- Add company and person names to `site/mask_terms.txt` (they are replaced by [X] before text goes to Claude).

## Updates and branches
`main` = general program (public), `erp-site` = main + code that only fits one company's ERP, `release` = what the company PC follows (fast-forward only). The company PC updates itself from Settings > Updates (or `update.bat`); it never merges, backs up its database first, and undoes an update that does not fit its own files. Full procedure: docs/RELEASING.md and docs/SITE_SETUP.md.

## Git (you run these yourself)
Everything that belongs to one company (ERP adapter, field list, masked terms, approved buyer formats, notes, ERP login) lives in `site/`, `data/`, `.env`, `inbox/`, `queue/`, `archive/`: git ignores all of them, so nothing about your buyers or your ERP can reach a public repository. See docs/SITE_SETUP.md.
