## 0.5.2
- After an update the window loads the new screen files (it could keep showing the old ones).

## 0.5.1
- The Restart button waits for the program to come back before it reloads the page (it showed an error page when the restart was slow).

## 0.5.0
- Update is one button; the program restarts by itself (restart.bat) and refuses to stop in the middle of an order. The ERP window is closed properly.
- ERP safety: a line the ERP shows only as sizes is no longer typed a second time; closing the ERP window or not being signed in keeps the order Ready and pauses.
- Multi-colour orders refuse differing texts, unnamed colours, part quantities, zero prices and impossible dates.
- Claude no longer receives digits from the values read; it points at the place and this PC reads the value. Incomplete files go to Claude before a person.
- The screen no longer waits while Claude works. Dead ends removed (Try Claude again, Read again, unreadable files listed under Needs you).
- Buyer formats: Remove, Restore, Delete permanently.
- Rollback with --restore-data works on Windows.
- Removed: the copy-and-paste Claude screen. If Claude cannot be used: Try Claude again, or enter the order by hand.

## 0.4.1
Fixes from an independent code review.
- Practice mode: an adapter without a Save step marked `commit` is refused (it would have saved real orders); a practice run that never stopped is reported as possibly saved.
- Emergency Stop / Cancel pressed while the ERP is being looked at is no longer undone; an order is claimed only while its batch is still running.
- A restored database holds every order that could still be typed until a person has checked the ERP.
- "Already entered" now also counts orders whose Save was pressed but whose read-back failed or was interrupted.
- Read-back compares numbers exactly (no 6-digit rounding); codes with leading zeros stay text.
- An existing recipe is masked (names from site/mask_terms.txt and the buyer name) before it is sent to Claude.
- The first real order after the ERP setup changes is entered alone; the batch then pauses for a look in the ERP.
- Updates: the self-check never writes to the real database; rollback refuses (or restores the old data) when the data format changed; packages are put back after an undo; saved patches are byte-exact and include new files; optional signed releases (`site/allowed_signers`).
- Inbox folder: whole drives, home folders, the program folder and its subfolders are refused; the program's own folders are never scanned.
- A mistyped field in an `if` condition is an error; a second copy started during start-up no longer pauses a running batch; a busy database is no longer mistaken for a damaged one.
- Lines already saved in the ERP cannot be edited or renumbered in review; a whole-order Save can be approved again after a person looked.
- Tests never call the real `claude`.

# Changes

## 0.4.0
- Batches, History, Settings, desktop shortcuts, CSV reports, archive.
- Protection against power cuts and network outages while an order is being saved (per-line tracking, safe resume).
- Everything company-specific lives in `site/` (never committed); leak check blocks commits and pushes with buyer or company information.
- In-app updates (Settings > Updates), `update.bat`, `rollback.bat`.

## Unreleased
- Closing the ERP window is no longer an error: the batch pauses politely, an **Open ERP** button (home page) reopens it and carries on. A window closed between two orders is simply reopened.
- Claude reads doubtful or missing values from the PDF before a person is asked (every value must be printed on the page; kept only if the order gets better). Setting `autofix`.
- Plain names on screen (PO Number, Unit Price …) and clearer "what to do" texts on Needs you.
- No black console windows flash when started from the shortcut (children of the program start without a window).
