"""No console window flashes on Windows.

The desktop shortcut starts the program with pythonw (no console). Every console program it then starts (git for the version and update check,
claude, tesseract, the browser driver) would open and close its own black window: a flutter, repeated at every status poll.
install() makes every child process of this program start without a window. Nothing else changes.
"""
import os
import subprocess

CREATE_NO_WINDOW = 0x08000000
_OWN_CONSOLE = 0x00000008 | 0x00000010          # DETACHED_PROCESS | CREATE_NEW_CONSOLE: the caller chose; CREATE_NO_WINDOW would be ignored


def quiet_flags(flags):
    return flags if flags & _OWN_CONSOLE else flags | CREATE_NO_WINDOW


def install():
    if os.name != "nt" or getattr(subprocess.Popen, "_erp_quiet", False):
        return False
    original = subprocess.Popen.__init__

    def init(self, *args, **kw):
        kw["creationflags"] = quiet_flags(int(kw.get("creationflags") or 0))
        original(self, *args, **kw)
    subprocess.Popen.__init__ = init
    subprocess.Popen._erp_quiet = True
    return True
