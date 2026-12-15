import os
import sys
from pathlib import Path

WINDOWS = sys.platform == "win32"


def _xdg(var, default):
    value = os.environ.get(var)
    return Path(value) if value else Path.home() / default


if WINDOWS:
    # Settings roam with the Windows profile; mail cache and logs stay on this computer.
    _roaming = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
    _local = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
    if os.environ.get("DADSFAM_MAIL_HOME"):          # tests
        _roaming = _local = Path(os.environ["DADSFAM_MAIL_HOME"])
    CONFIG_DIR = _roaming / "DadsFam Mail"
    DATA_DIR = _local / "DadsFam Mail" / "data"
    CACHE_DIR = _local / "DadsFam Mail" / "cache"
    LOG_DIR = _local / "DadsFam Mail" / "logs"
    AUTOSTART_DIR = None
else:
    CONFIG_DIR = _xdg("XDG_CONFIG_HOME", ".config") / "dadsfam-mail"
    DATA_DIR = _xdg("XDG_DATA_HOME", ".local/share") / "dadsfam-mail"
    CACHE_DIR = _xdg("XDG_CACHE_HOME", ".cache") / "dadsfam-mail"
    LOG_DIR = CACHE_DIR
    AUTOSTART_DIR = _xdg("XDG_CONFIG_HOME", ".config") / "autostart"

for _d in (CONFIG_DIR, DATA_DIR, CACHE_DIR, LOG_DIR):
    _d.mkdir(parents=True, exist_ok=True)
    if not WINDOWS:
        try:
            os.chmod(_d, 0o700)
        except OSError:
            pass

RESOURCE_DIR = Path(__file__).resolve().parent / "resources"
