"""One-click updates from DadsFam Mail's own page on GitHub.

How an update is checked, step by step:
  1. Ask GitHub for the newest *published* release of exactly DadsFam/dadsfam-mail, over HTTPS
     with the computer's normal certificate checks. Every redirect must stay on HTTPS and on
     GitHub's own download hosts.
  2. Only a newer version number counts (never a downgrade), and only files whose names are exactly
     what our own build makes for that version.
  3. Download the package and the release's SHA256SUMS list into a private folder (only you can
     read it), with size limits.
  4. The package's SHA-256 must match the list, and the package itself must say it is
     dadsfam-mail at exactly that version.
  5. Only then does the system's own installer (dnf or pacman) put it in, after your password
     is asked by the system's own password window (pkexec).
Nothing about you or your mail is ever sent: the only thing GitHub sees is that a copy of
DadsFam Mail asked which version is newest.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import VERSION, WINDOWS

REPO = "DadsFam/dadsfam-mail"
API_LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASES_PAGE = f"https://github.com/{REPO}/releases"
DOWNLOAD_PREFIX = f"https://github.com/{REPO}/releases/download/"
# the only hosts a download may be sent on to (GitHub keeps release files on these)
ALLOWED_HOSTS = {"api.github.com", "github.com", "objects.githubusercontent.com",
                 "release-assets.githubusercontent.com", "github-releases.githubusercontent.com"}
MAX_API = 2 * 1024 * 1024
MAX_SUMS = 64 * 1024
MAX_PACKAGE = 120 * 1024 * 1024
CHECK_EVERY = 24 * 3600
TAG_RE = re.compile(r"^v(\d{1,4})\.(\d{1,4})\.(\d{1,4})$")
SUMS_LINE = re.compile(r"^([0-9a-f]{64})[ \t]+\*?([A-Za-z0-9._+-]{1,200})$")


class UpdateError(Exception):
    """Something a person can read."""


def parse_version(text):
    m = re.match(r"^v?(\d{1,4})\.(\d{1,4})\.(\d{1,4})$", (text or "").strip())
    return tuple(int(x) for x in m.groups()) if m else None


def asset_name(kind, version):
    if kind == "rpm":
        return f"dadsfam-mail-{version}-1.fc.noarch.rpm"
    if kind == "arch":
        return f"dadsfam-mail-{version}-1-any.pkg.tar.zst"
    return None


# ---------- how this copy was installed ----------

def _quiet(cmd):
    try:
        return subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15,
                              text=True).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


_kind = None


def install_kind():
    """'rpm' or 'arch' when the system's package manager owns this copy (one-click updates),
    'windows' or 'manual' otherwise (the download page is opened instead)."""
    global _kind
    if _kind is None:
        here = Path(__file__).resolve()
        if WINDOWS:
            _kind = "windows"
        elif str(here).startswith("/usr/share/dadsfam-mail/"):
            if shutil.which("rpm") and shutil.which("dnf") and _quiet(["rpm", "-q", "dadsfam-mail"]):
                _kind = "rpm"
            elif shutil.which("pacman") and _quiet(["pacman", "-Q", "dadsfam-mail"]):
                _kind = "arch"
            else:
                _kind = "manual"
        else:
            _kind = "manual"
    return _kind


# ---------- safe downloads ----------

class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _check_url(url):
    from urllib.parse import urlsplit
    p = urlsplit(url)
    if p.scheme != "https" or (p.hostname or "").lower() not in ALLOWED_HOSTS or p.username or p.password \
            or p.port not in (None, 443):
        raise UpdateError("The update tried to come from somewhere other than GitHub, so it was stopped.")


_opener = urllib.request.build_opener(_SafeRedirect)


def _get(url, limit, accept="application/octet-stream", to_file=None):
    _check_url(url)
    req = urllib.request.Request(url, headers={"User-Agent": f"DadsFam-Mail/{VERSION}", "Accept": accept})
    try:
        with _opener.open(req, timeout=30) as r:
            _check_url(r.geturl())
            size = r.headers.get("Content-Length")
            if size and size.isdigit() and int(size) > limit:
                raise UpdateError("The update file is far bigger than it should be, so it was stopped.")
            got, chunks = 0, []
            while True:
                b = r.read(65536)
                if not b:
                    break
                got += len(b)
                if got > limit:
                    raise UpdateError("The update file is far bigger than it should be, so it was stopped.")
                if to_file:
                    to_file.write(b)
                else:
                    chunks.append(b)
            return b"".join(chunks)
    except UpdateError:
        raise
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise UpdateError("No release is published yet.")
        if e.code in (403, 429):
            raise UpdateError("GitHub asked us to wait a while. It will be tried again later.")
        raise UpdateError(f"GitHub answered with an error ({e.code}).")
    except (urllib.error.URLError, OSError, TimeoutError):
        raise UpdateError("Couldn't reach GitHub. Check the internet connection.")


# ---------- reading the release ----------

def read_release(data, kind, current=VERSION):
    """From GitHub's answer, return a dict about a newer release or None if this is the newest.
    Raises UpdateError when the answer isn't what our own releases look like."""
    try:
        rel = json.loads(data)
    except ValueError:
        raise UpdateError("GitHub's answer couldn't be read.")
    if not isinstance(rel, dict) or rel.get("draft") or rel.get("prerelease"):
        return None
    tag = rel.get("tag_name") or ""
    m = TAG_RE.match(tag)
    if not m:
        return None
    new = tuple(int(x) for x in m.groups())
    cur = parse_version(current) or (0, 0, 0)
    if new <= cur:
        return None
    version = ".".join(m.groups())
    info = {"version": version, "tag": tag, "page": f"{RELEASES_PAGE}/tag/{tag}", "package": None, "sums": None}
    want = asset_name(kind, version)
    prefix = f"{DOWNLOAD_PREFIX}{tag}/"
    for a in rel.get("assets") or []:
        if not isinstance(a, dict):
            continue
        name, url = a.get("name"), a.get("browser_download_url") or ""
        if not isinstance(name, str) or not isinstance(url, str) or url != prefix + name:
            continue
        if name == want:
            info["package"] = (name, url, int(a.get("size") or 0))
        elif name == "SHA256SUMS":
            info["sums"] = (name, url)
    return info


def parse_sums(text):
    out = {}
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        m = SUMS_LINE.match(line)
        if m:
            out[m.group(2)] = m.group(1)
    return out


def package_says(path, kind):
    """(name, version) as written inside the package itself."""
    if kind == "rpm":
        r = subprocess.run(["rpm", "-qp", "--nosignature", "--nodigest", "--queryformat",
                            "%{NAME} %{VERSION}", str(path)],
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=60)
        parts = r.stdout.split()
        return tuple(parts) if r.returncode == 0 and len(parts) == 2 else (None, None)
    if kind == "arch":
        tool = ["bsdtar", "-xOf", str(path), ".PKGINFO"] if shutil.which("bsdtar") else \
            ["tar", "--zstd", "-xOf", str(path), ".PKGINFO"]
        r = subprocess.run(tool, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=60)
        name = ver = None
        for line in r.stdout.splitlines():
            if line.startswith("pkgname = "):
                name = line[10:].strip()
            elif line.startswith("pkgver = "):
                ver = line[9:].strip().rsplit("-", 1)[0]
        return name, ver
    return None, None


def _private_dir():
    base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "dadsfam-mail"
    base.mkdir(parents=True, exist_ok=True)
    os.chmod(base, 0o700)
    for old in base.glob("update-*"):         # leftovers from an earlier update
        shutil.rmtree(old, ignore_errors=True)
    return Path(tempfile.mkdtemp(prefix="update-", dir=base))


def download_verified(info, kind):
    """Download and check the package. Returns its path (in a folder only you can read)."""
    if not info.get("package") or not info.get("sums"):
        raise UpdateError("This release has no file for your kind of Linux yet.")
    name, url, _size = info["package"]
    sums = parse_sums(_get(info["sums"][1], MAX_SUMS).decode("utf-8", "replace"))
    want = sums.get(name)
    if not want:
        raise UpdateError("The release's checksum list doesn't include this file, so it wasn't installed.")
    folder = _private_dir()
    dest = folder / ("dadsfam-mail-update.rpm" if kind == "rpm" else "dadsfam-mail-update.pkg.tar.zst")
    fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        _get(url, MAX_PACKAGE, to_file=f)
    h = hashlib.sha256()
    with open(dest, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    if h.hexdigest() != want:
        shutil.rmtree(folder, ignore_errors=True)
        raise UpdateError("The downloaded file doesn't match its checksum, so it was thrown away.")
    pname, pver = package_says(dest, kind)
    if pname != "dadsfam-mail" or pver != info["version"]:
        shutil.rmtree(folder, ignore_errors=True)
        raise UpdateError("The downloaded file isn't the DadsFam Mail version it claims to be, so it was thrown away.")
    return dest


def install_command(path, kind):
    if kind == "rpm":
        return ["dnf", "install", "-y", str(path)]
    if kind == "arch":
        return ["pacman", "-U", "--noconfirm", str(path)]
    return None


def typed_command(path, kind):
    cmd = install_command(path, kind)
    return "sudo " + " ".join(cmd) if cmd else ""


def install(path, kind):
    """Install with the system's password window. Returns 'ok', 'cancelled' or 'failed'."""
    cmd = install_command(path, kind)
    if not cmd or not shutil.which("pkexec"):
        return "failed"
    try:
        r = subprocess.run(["pkexec"] + [shutil.which(cmd[0]) or cmd[0]] + cmd[1:],
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=1800)
    except (OSError, subprocess.SubprocessError):
        return "failed"
    # 126: the password window was closed. 127: not allowed, or no password window on this desktop
    if r.returncode == 126 or (r.returncode == 127 and "dismissed" in (r.stdout or "").lower()):
        return "cancelled"
    return "ok" if r.returncode == 0 else "failed"


def check(kind=None):
    """Ask GitHub. Returns info about a newer release or None. Raises UpdateError."""
    kind = kind or install_kind()
    data = _get(API_LATEST, MAX_API, accept="application/vnd.github+json")
    return read_release(data, kind)


# ---------- the part people see ----------

class Updates:
    """Checks once a day (when switched on) and shows a bar above the mail list."""

    def __init__(self, window):
        from gi.repository import Adw
        self.win = window
        self.app = window.app
        self.info = None
        self.state = "idle"          # idle, checking, found, installing, installed
        self.path = None
        self.banner = Adw.Banner(button_label="Update")
        self.banner.connect("button-clicked", self._pressed)
        self._timer = None
        self._manual_path = None

    # timing
    def start(self):
        from gi.repository import GLib
        GLib.timeout_add_seconds(45, self._tick)
        self._timer = GLib.timeout_add_seconds(3600, self._tick)

    def _tick(self):
        cfg = self.app.config
        if cfg.get("check_updates") and time.time() - float(cfg.get("update_last_check") or 0) >= CHECK_EVERY - 60:
            self.check_now(quiet=True)
        return True

    def check_now(self, quiet=False, done=None):
        if self.state in ("checking", "installing", "installed"):
            if done and self.state != "checking":
                done(self.info, None)
            elif done:
                self._waiting = done
            return
        self.state = "checking"
        self.app.config.set("update_last_check", time.time())

        def work():
            try:
                info, err = check(), None
            except UpdateError as e:
                info, err = None, str(e)
            except Exception as e:           # never let a check hurt the app
                info, err = None, f"The check failed ({type(e).__name__})."
            from gi.repository import GLib
            GLib.idle_add(self._checked, info, err, quiet, done)
        threading.Thread(target=work, daemon=True).start()

    def _checked(self, info, err, quiet, done):
        self.state = "idle"
        self.info = info
        if info:
            self.state = "found"
            kind = install_kind()
            if kind in ("rpm", "arch") and info.get("package"):
                self._show(f"DadsFam Mail {info['version']} is ready. Press Update to install it.", "Update")
            else:
                self._show(f"DadsFam Mail {info['version']} is out.", "Open download page")
        waiting, self._waiting = getattr(self, "_waiting", None), None
        if waiting and waiting is not done:
            waiting(info, err)
        if done:
            done(info, err)
        elif not quiet and (err or not info):
            self.win.toast(err or "You have the newest version")
        return False

    def _show(self, text, button):
        from .ui_util import esc
        self.banner.set_title(esc(text))
        self.banner.set_button_label(button)
        self.banner.set_revealed(True)

    def _pressed(self, *_):
        from .ui_util import open_uri
        if self.state == "installed":
            self.restart()
            return
        if not self.info or self.state != "found":
            return
        kind = install_kind()
        if self._manual_path:
            self._manual(self._manual_path, kind)
            return
        if kind not in ("rpm", "arch") or not self.info.get("package"):
            open_uri(self.info["page"], self.win)
            return
        self.state = "installing"
        self._show(f"Downloading and checking DadsFam Mail {self.info['version']}…", "Please wait")
        self.banner.set_button_label("")

        def work():
            path, result, err = None, "failed", None
            try:
                path = download_verified(self.info, kind)
                result = install(path, kind)
            except UpdateError as e:
                err = str(e)
            except Exception as e:
                err = f"The update failed ({type(e).__name__})."
            from gi.repository import GLib
            GLib.idle_add(self._installed, path, result, err, kind)
        threading.Thread(target=work, daemon=True).start()

    def _installed(self, path, result, err, kind):
        v = self.info["version"]
        if err:
            self.state = "found"
            self._show(f"DadsFam Mail {v} wasn't installed: {err}", "Try again")
        elif result == "ok":
            self.state = "installed"
            self._show(f"DadsFam Mail {v} is installed. Restart the app to use it.", "Restart now")
            if path:
                shutil.rmtree(path.parent, ignore_errors=True)
        elif result == "cancelled":
            self.state = "found"
            self._show(f"DadsFam Mail {v} is ready. Press Update to install it.", "Update")
        else:
            self.state = "found"
            self._manual_path = path
            self._show(f"DadsFam Mail {v} couldn't be installed by itself.", "Show how")
            self._manual(path, kind)
        return False

    def _manual(self, path, kind):
        from gi.repository import Adw, Gtk
        cmd = typed_command(path, kind) if path else ""
        d = Adw.AlertDialog(heading="Install the update yourself",
                            body="The checked file is ready. Open a terminal, paste this line and press "
                                 "Enter, then type your password:" if cmd else
                                 "Download it from DadsFam Mail's page on GitHub.")
        if cmd:
            e = Gtk.Entry(text=cmd, editable=False)
            d.set_extra_child(e)
            d.add_response("copy", "Copy the line")
        d.add_response("close", "Close")
        d.connect("response", lambda _d, r: r == "copy" and self.win.get_clipboard().set(cmd))
        d.present(self.win)

    def restart(self):
        exe = shutil.which("dadsfam-mail") or "/usr/bin/dadsfam-mail"
        try:
            subprocess.Popen(["/bin/sh", "-c", 'sleep 2; exec "$0"', exe], start_new_session=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            self.win.toast("Close DadsFam Mail and open it again to use the new version")
            return
        self.app.quit_app()
