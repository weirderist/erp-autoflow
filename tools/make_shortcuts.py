"""Creates two desktop shortcuts (Windows): "ERP Autoflow" (starts the program, no black window) and "ERP Inbox" (opens the inbox folder).

  python tools/make_shortcuts.py            # create them
  python tools/make_shortcuts.py --dry-run  # print the PowerShell instead of running it
  python tools/make_shortcuts.py --remove   # delete them again

The inbox shortcut points at the CURRENT inbox folder (Settings -> Inbox folder); run this again after changing it.
"""
import argparse
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

APP_LNK = "ERP Autoflow.lnk"
INBOX_LNK = "ERP Inbox.lnk"


def ps_quote(s):
    return "'" + str(s).replace("'", "''") + "'"


def ps_script(project, inbox, remove=False):
    project, inbox = Path(project), Path(inbox)
    if remove:
        return ("$d=[Environment]::GetFolderPath('Desktop');"
                f"Remove-Item -LiteralPath (Join-Path $d {ps_quote(APP_LNK)}),(Join-Path $d {ps_quote(INBOX_LNK)}) -ErrorAction SilentlyContinue")
    return "\n".join([
        "$d=[Environment]::GetFolderPath('Desktop')",
        "$w=New-Object -ComObject WScript.Shell",
        f"$a=$w.CreateShortcut((Join-Path $d {ps_quote(APP_LNK)}))",
        "$a.TargetPath=Join-Path $env:WINDIR 'System32\\wscript.exe'",
        f"$a.Arguments='\"'+{ps_quote(project / 'ERP Autoflow.vbs')}+'\"'",
        f"$a.WorkingDirectory={ps_quote(project)}",
        f"$a.IconLocation={ps_quote(project / 'webui' / 'app.ico')}",
        "$a.Description='Open ERP Autoflow'",
        "$a.Save()",
        f"$i=$w.CreateShortcut((Join-Path $d {ps_quote(INBOX_LNK)}))",
        "$i.TargetPath=" + ps_quote(inbox),
        f"$i.IconLocation=Join-Path $env:WINDIR 'System32\\shell32.dll,3'",
        "$i.Description='Drop buyer purchase-order PDFs here'",
        "$i.Save()",
        "Write-Host ('Shortcuts created on ' + $d)",
    ])


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--remove", action="store_true")
    a = ap.parse_args(argv)
    from erpflow import paths, settings
    settings.load()
    paths.ensure_dirs()
    script = ps_script(paths.CODE_ROOT, paths.INBOX, a.remove)
    if a.dry_run or sys.platform != "win32":
        print(script)
        if not a.dry_run:
            print("\n(not Windows: nothing was created)", file=sys.stderr)
        return 0
    r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script], capture_output=True, text=True)
    print(r.stdout.strip() or r.stderr.strip())
    return r.returncode


if __name__ == "__main__":
    sys.exit(main())
