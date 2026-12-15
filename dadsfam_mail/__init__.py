"""DadsFam Mail - a private multi-mailbox email app (Linux and Windows)."""
import sys

APP_ID = "za.co.dadsfam.Mail"
APP_NAME = "DadsFam Mail"
VERSION = "1.6.0"
WINDOWS = sys.platform == "win32"
# where passwords are kept, in the words people see
SECRET_STORE = "Windows Credential Manager" if WINDOWS else "keyring"


def _drawing_choice():
    """Preferences > Appearance > Drawing. GTK reads this before it starts, so it's set here."""
    try:
        from . import drawing
        drawing.choose()
    except Exception as e:          # never stop the app from starting over this
        print("drawing choice:", e)


_drawing_choice()
