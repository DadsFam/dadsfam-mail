"""Which program starts a new message when somebody clicks an email address on a web page. Changed only when they ask for it."""
import threading

from gi.repository import Gio

from . import APP_ID, APP_NAME, WINDOWS

KIND = "x-scheme-handler/mailto"
CHOICE = r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\mailto\UserChoice"
OURS = "DadsFamMail.mailto"                                   # (windows/dadsfam-mail.nsi says it to Windows)


def _us():
    """DadsFam Mail the way the computer knows it, or None when it isn't installed (or doesn't open email links)."""
    return next((a for a in Gio.AppInfo.get_all_for_type(KIND) if a.get_id() == APP_ID + ".desktop"), None)


def now():
    """(is it DadsFam Mail, the name of the program or None)"""
    if WINDOWS:
        from .winsupport import winopen
        choice = winopen.Windows.reg("HKEY_CURRENT_USER", CHOICE, "ProgId") or ""
        return (True, APP_NAME) if choice == OURS else (False, None)
    app = Gio.AppInfo.get_default_for_type(KIND, False)
    return (False, None) if app is None else (app.get_id() == APP_ID + ".desktop", app.get_display_name())


def can_be_ours():
    if WINDOWS:
        from .winsupport import winopen
        return winopen.Windows.reg("HKEY_CURRENT_USER", r"Software\RegisteredApplications", APP_NAME) is not None
    return _us() is not None


def make_ours():
    """True when it's done. On Windows only the person can do it, in Windows Settings, so that page opens (and this says False)."""
    if WINDOWS:
        from urllib.parse import quote

        from .winsupport import winopen
        page = "ms-settings:defaultapps"
        threading.Thread(target=lambda: winopen.shell_open(f"{page}?registeredAppUser={quote(APP_NAME)}") or winopen.shell_open(page), daemon=True).start()
        return False
    us = _us()
    return bool(us and us.set_as_default_for_type(KIND))
