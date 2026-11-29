# Releasing updates (developer, at home)

## Branches
| branch | what it is | who touches it |
|---|---|---|
| `main` | the general program: works with any ERP, public | you (with Claude) |
| `erp-site` | main + the code changes that only make sense for your company's ERP. **Code only: no names, addresses, selectors of your company, no data.** | you |
| `release` | exactly what the company PC runs. Moves only forward, only to a tested version | you, by fast-forward |

Rules that make conflicts impossible:
1. Changes flow one way: `main` -> `erp-site` -> `release`. Never merge `erp-site` into `main`. A general improvement is made on `main` first.
2. `release` is only ever moved with `git merge --ff-only`. The company PC follows `release` with fast-forward only, so it never has to merge anything.
3. Everything that belongs to your company lives in `site/`, `data/`, `.env` (git ignores them). They travel to the company PC by the remote connection or a USB stick, never by git.
4. Releases only add: new settings keys, new adapter step types, new database columns. Never rename or remove one. Then an old `site/` folder keeps working with a new program (`python -m erpflow.selfcheck` proves it on the PC itself).

## One-time on your PC
```
install_hooks.bat                (leak check on every commit and push)
notepad site\denylist.txt        (one name per line: company, buyers, people, ERP address. Never committed.)
git checkout -b erp-site main
git push -u origin erp-site
git checkout -b release erp-site
git push -u origin release
```

## Every release
```
git checkout erp-site
git merge main                         (bring in the general improvements; resolve conflicts HERE, at home)
python -m pytest tests -q              (everything green)
python tools/leak_check.py --tree      (clean)
edit VERSION and CHANGELOG.md          (e.g. 0.5.0)
git add -A
git commit -m "Release 0.5.0"
git push origin erp-site
git checkout release
git merge --ff-only erp-site           (refuses if it would be a real merge)
git tag v0.5.0
git push origin release --tags
git checkout erp-site
```
The pre-push hook runs the leak check over everything being pushed and refuses if a buyer name, private address, PDF or `.env` is in it.

## On the company PC
Nothing to type: **Settings > Updates > Check for updates > Update now** (or double-click `update.bat`). It
- refuses while a batch is running,
- backs up the database (`data\backups\pre-update-*.db`),
- moves to the new release, installs new packages only if they changed,
- runs the self-check against that PC's own adapter, formats and database, and **undoes the update by itself** if anything does not fit,
- restarts the program.

If the PC's program files were edited, or it sits on another version or branch, the update says so and offers "Replace with the latest release": what differed is first saved (`data\local_changes\*.patch`, or a `local-backup-*` branch), then the PC is made identical to the release. Data is never touched.

`rollback.bat` returns to the version before the last update. If that update changed how data is stored, the older version could not read this PC's data: rollback then refuses and says so. `rollback.bat --restore-data` goes back AND puts back the database from just before the update (orders entered since are not in it; the newer database is kept as `data\queue-before-rollback-*.db`, so check the ERP before entering anything).

## Signed releases (recommended: the PC runs whatever is on the `release` branch)
Anyone who can push to `release` can run code on the company PC, so protect the GitHub account (two-factor login) and, better, sign releases:
```
git config gpg.format ssh
git config user.signingkey C:/Users/<you>/.ssh/id_ed25519.pub
git commit --allow-empty -S -m "release 0.4.1"        (the last commit on `release` must be signed)
```
Put one line `you@example.com <the public key>` in `site\allowed_signers` on the company PC. From then on the updater installs a release only if its newest commit is signed by that key. Without that file nothing is checked (Settings > Updates says so).

## If something is wrong on site
`check_this_pc.bat` shows what does not fit. A hotfix goes: fix on `main` at home, merge to `erp-site`, test, fast-forward `release`, update on site. Never edit program files on the company PC.
