## 0.11.0
- Settings > Open Dev Claude: Claude Code opens on this PC as the developer. Put order PDFs in data/dev_orders; it enters the first with you (your yes before every Save), writes what it learns into the program and fixes it. Self-repair is switched off.

## 0.10.0
- When the ERP lists two articles of one colour and the order sheet has one article number, the other article is taken off the style form. Without a matching number it still goes to Needs you.
- A repair may not move a value into the box of another value.
- Learning: the ERP pages of every order that goes in are kept on this PC, and a repair is refused if anything that worked on them stops working.
- Repairs are made in this PC's own step settings where possible (site/step_repairs.json): checked in minutes, no restart, kept across updates. Only a fault in the program itself still changes code.

## 0.9.1
- Self-repair is judged by the real ERP page: Claude gets a copy of the page where entry stopped; a repair that brings in names the page does not have, or whose changed step does not find exactly one thing on it, is refused. The repair is then tried on that order and removed again if it still stops there. No page, no repair.

## 0.9.0
- The program repairs itself: when an order stops for good because of the ERP page, Claude Code changes a copy of the program, the program checks that nothing about saving, checking or typed values changed, runs all its tests, applies the repair, restarts and carries on. Other orders go on meanwhile; a repair takes an hour or more. If any check fails, nothing changes and the order stays in Needs you. Needs a current Claude Code. Off switch: "self_fix": false in data/local_settings.json.

## 0.8.5
- The Shipment stage no longer stops on the order list: the list's row (its Ref No holds the style code) was taken for the style's row. A style that did not save is no longer reported as entered.

## 0.8.4
- An ERP message box whose OK button cannot be clicked (covered, sliding or left in the page) no longer stops an order.

## 0.8.3
- The first-order check judges only the boxes the program fills before that Save (not the ERP's own rate, exchange rate, date, article number or ticks). If it still stops, your Approve saves the order without asking again.

## 0.8.2
- First real shipment: a switched-off box with the same hint text (Quantity) is no longer chosen, and when several boxes match, Claude's suggestion is used.

## 0.8.1
- The update to 0.8.0 was undone on PCs with their own copy of the ERP step file: the check now judges the file as the program runs it.

## 0.8.0
- The program now follows the ERP's real process: after the Style, the shipment is opened from the style's row and one SAVE stores sizes and rates (no separate rate step). The ERP's own Allowance is kept. An office copy of the old step file gets these steps by itself. An order that was saved but cannot be read back is listed for one look and the batch goes on.
- From a screen recording of the real ERP: extra colours of a style are taken off the form; rates are set before the shipment's one Save; the shipment window is no longer closed by Escape; the FILL button is not used; an order typed by a person with the PO only in the Ref No is not entered a second time; slow pages are waited for. An unchanged older copy of the step file is brought up to date by itself.
- A new buyer format that reads its sample with no problem is approved automatically. Missing or doubtful information still goes to Needs you.
- Works on its own: one stuck order no longer stops the batch. Slow pages, an unreachable ERP and Claude's usage limit are waited out, and a half-entered order is continued by itself once. The batch pauses only for two stuck orders in a row, the same step twice, sign-in, a closed window or a record that reads back differently.
- An order no longer goes round in circles after Style: a half-entered order continues with the next step, and a step that was saved is never typed again.
- No message after Save is needed: the program looks in the ERP for the order, style, shipment and rates, and says plainly what it could not find.
- Needs you says which steps are in the ERP and which are not, with "It was saved in the ERP, carry on". The same step failing twice stops the batch.
- Missing values (Season, Currency, dates and so on) are named before anything is typed. Every ERP message is written in the Activity log.
- When entry gets stuck, Claude looks at the ERP page first (picture and text, not hidden) and the program may close a harmless message, look again, retry a step that does not save, or find a renamed button. It never saves twice; doubt still goes to Needs you. At Claude's usage limit the order waits.

## 0.7.0
- Fewer Claude calls: a saved format that reads a file completely, with a printed total confirming it, is used without asking; Claude is not asked what it cannot change, or twice in vain.
- The first real order of every format is checked by Claude before each Save; a problem stops it with instructions that stay with the format. Buyer formats shows which are checked.
- No more repeating: a PDF or format request that crashes the program goes to a person; a repaired format replaces the broken one; an order that cannot be prepared goes to Needs you.

## 0.6.0
- The program signs in to the ERP by itself with the saved user name and password, with strict limits (never twice after a wrong password, at most 6 an hour, stops if the ERP keeps signing out). Signing in by hand still works.
- LIVE is the default. On the first start of this version on a connected PC it switches to LIVE once, and the first real order is entered alone for you to check.
- One mode button on Home, with the current mode in large text. Practised files are queued automatically when you switch to LIVE.
- Settings: harmless pop-up texts. Screenshots older than 30 days are deleted at start.
- Orders with several colours: the read-back adds up the rows of each size.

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
