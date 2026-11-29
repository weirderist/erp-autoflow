# Setting up the company PC

## What lives where
| place | holds | in git? |
|---|---|---|
| program files (`erpflow/`, `webui/`, `tools/`, ...) | the program, identical on every PC | yes (public) |
| `site/` | this company's ERP adapter, field list, buyer formats, masked terms, notes, deny list | **never** |
| `data/` | database, backups, screenshots, recordings, settings saved in the app | **never** |
| `.env` | ERP address, user name, password | **never** |
| `inbox/`, `queue/`, `archive/`, `exports/` | the PDFs and reports | **never** |

Because of this the repository can be public: there is nothing about the company or its buyers in it, and `tools/leak_check.py` (with git hooks) refuses any commit or push that would add something.

## First time (about 15 minutes, once)
1. Install Python 3.11+, Git for Windows, Google Chrome or Edge, Claude Code (log in once with `claude`), Tesseract (only for scanned PDFs).
2. In a command window:
```
git clone --branch release https://github.com/weirderist/erp-autoflow.git erp_autoflow
cd erp_autoflow
setup.bat
lock_push.bat
install_shortcuts.bat
```
   - A public repository needs **no GitHub login** to clone or update. Do not log in to GitHub on this PC. `lock_push.bat` also makes pushing impossible from here.
3. Open **ERP Autoflow** (Desktop shortcut) > **Settings**: ERP address, user name, password, inbox folder.
4. The files of this company (`site\erp_adapter.json`, `site\erp_fields.json`, `site\mask_terms.txt`) are copied in through the remote connection or a USB stick.
5. `check_this_pc.bat` must say "Self-check passed".

## The person at the PC needs to know
- Drop PDFs into the **ERP Inbox** shortcut. Press Start on the batch.
- To update: Settings > Updates > Update. The program restarts by itself. Only when no batch is running.
- If anything looks wrong: do not fix it by hand. Press Pause, tell the developer.


## Rules the program enforces on the ERP adapter
- The step that clicks **Save** must carry `"commit": true`. Without it the adapter is refused (practice mode would press the real Save). `tools/steps_from_codegen.py` marks buttons whose name looks like Save and warns; check it, or use `--commit N`.
- After the setup changes, the first real order is entered ALONE and the batch pauses: open it in the ERP and check it by eye (practice mode cannot test lines 2 and later), then press Resume.
- A field name that is mistyped in an `"if"` is an error, not a silent skip.
