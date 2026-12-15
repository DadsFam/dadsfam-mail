import os
import shutil
import sys

from . import APP_ID, APP_NAME
from .paths import AUTOSTART_DIR

WINDOWS = sys.platform == "win32"
_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
FILE = None if WINDOWS else AUTOSTART_DIR / f"{APP_ID}.desktop"


def is_enabled():
    if WINDOWS:
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as k:
                winreg.QueryValueEx(k, APP_NAME)
            return True
        except OSError:
            return False
    return FILE.exists()


def set_enabled(on):
    if WINDOWS:
        import winreg
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as k:
            if on:
                winreg.SetValueEx(k, APP_NAME, 0, winreg.REG_SZ, f'"{_launcher()}" --background')
            else:
                try:
                    winreg.DeleteValue(k, APP_NAME)
                except OSError:
                    pass
        return
    if on:
        AUTOSTART_DIR.mkdir(parents=True, exist_ok=True)
        FILE.write_text(f"[Desktop Entry]\nType=Application\nName={APP_NAME}\nExec={_launcher()} --background\n"
                        f"Icon={APP_ID}\nX-GNOME-Autostart-enabled=true\nNoDisplay=true\n")
    elif FILE.exists():
        FILE.unlink()


def _launcher():
    if WINDOWS:
        return sys.executable      # "DadsFam Mail.exe" in the install folder
    # absolute path, because the login session may not have ~/.local/bin on PATH yet
    for cand in (shutil.which("dadsfam-mail"), os.path.expanduser("~/.local/bin/dadsfam-mail"), "/usr/bin/dadsfam-mail"):
        if cand and os.path.exists(cand):
            return cand
    return "dadsfam-mail"
