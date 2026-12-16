"""Runs the real app off screen, on made-up mailboxes, in a throwaway home folder.

Nothing here touches your own mail, settings, keyring or desktop: the home folder, the settings, the
mail cache and the D-Bus session are all temporary, passwords live in memory, and the only mail server
is the pretend one in fakemail.py.

    tests/run-gui.sh tests/shots.py --out /some/folder [--src /path/to/another/version]
"""
import os
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))


def prepare(src=None):
    """Point every folder the app uses at a new temporary home, before the app is imported."""
    home = Path(os.environ.get("DFM_TEST_HOME") or tempfile.mkdtemp(prefix="dfm-home-"))     # (the same one again: after a "crash")
    for var, sub in (("XDG_CONFIG_HOME", ".config"), ("XDG_DATA_HOME", ".local/share"),
                     ("XDG_CACHE_HOME", ".cache"), ("XDG_STATE_HOME", ".local/state")):
        os.environ[var] = str(home / sub)
        (home / sub).mkdir(parents=True, exist_ok=True)
    os.environ["HOME"] = str(home)
    os.environ.pop("DADSFAM_MAIL_HOME", None)
    if sys.platform == "win32":
        for var, sub in (("APPDATA", "Roaming"), ("LOCALAPPDATA", "Local"), ("USERPROFILE", "")):
            os.environ[var] = str(home / sub)
            (home / sub).mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, str(src or HERE.parent))
    return home


def fake_keyring():
    from dadsfam_mail import keyring
    vault = {}
    keyring.store = lambda a, k, v, label="": vault.__setitem__((a, k), v)
    keyring.lookup = lambda a, k: vault.get((a, k))

    def clear(a, k=None):
        for key in [x for x in vault if x[0] == a and (k is None or x[1] == k)]:
            del vault[key]
    keyring.clear = clear
    return vault


def account(server, email, name="Nomsa Dlamini", label="", color="#3584e4", **kw):
    from dadsfam_mail.config import Account
    a = Account(email=email, display_name=name, label=label, color=color,
                imap_host="127.0.0.1", imap_port=server.imap_port, imap_security="ssl",
                smtp_host="127.0.0.1", smtp_port=server.smtp_port, smtp_security="ssl",
                allow_untrusted=True, **kw)
    return a


class Checks:
    """check("what must be true", is it?)  ...  sys.exit(check.done(code))"""

    def __init__(self):
        self.good, self.bad = 0, []

    def __call__(self, what, ok):
        if ok:
            self.good += 1
        else:
            self.bad.append(what)
        print(("ok    " if ok else "WRONG ") + what)
        return bool(ok)

    def done(self, code=0):
        print(f"{self.good} right, {len(self.bad)} wrong")
        return code or (1 if self.bad else 0)


class Rig:
    """The running app plus a few helpers to look at it and press things."""

    def __init__(self, src=None, settings=None, accounts=None, size=(1360, 860)):
        self.home = prepare(src)
        import dadsfam_mail
        self.pkg = dadsfam_mail
        self.vault = fake_keyring()
        from dadsfam_mail import config as C
        cfg = C.Config()
        cfg.settings.update({"check_updates": False, "last_version": dadsfam_mail.VERSION,
                             "window_width": size[0], "window_height": size[1],
                             "run_in_background": False, "spam_seeded": ["x"]})
        cfg.settings.update(settings or {})
        for a in accounts or []:
            cfg.accounts.append(a)
            self.vault[(a.id, "password")] = "secret"
        cfg.save()
        from dadsfam_mail.app import MailApp
        self.app = MailApp()
        self.steps = []
        self.failed = None

    # ------------------------------------------------------------ running
    def run(self, script):
        """script(rig) is a generator: it yields seconds to wait, or a function to wait for."""
        from gi.repository import GLib
        gen = None
        t0 = time.time()

        def tick():
            nonlocal gen
            try:
                if gen is None:
                    gen = script(self)
                step = next(gen)
            except StopIteration:
                self.quit()
                return False
            except Exception:
                import traceback
                self.failed = traceback.format_exc()
                print(self.failed, file=sys.stderr)
                self.quit()
                return False
            if callable(step):
                end = time.time() + 20

                def wait():
                    try:
                        there = step()
                    except Exception:
                        import traceback
                        there, self.failed = False, traceback.format_exc()
                    if there:
                        GLib.timeout_add(30, tick)
                        return False
                    if time.time() > end or self.failed:
                        self.failed = self.failed or f"waited too long at line {gen.gi_frame.f_lineno if gen.gi_frame else '?'} of the script"
                        print(self.failed, file=sys.stderr)
                        gen.close()
                        self.quit()
                        return False
                    return True
                GLib.timeout_add(40, wait)
            else:
                GLib.timeout_add(int(max(step, 0.01) * 1000), tick)
            return False
        GLib.timeout_add(300, tick)
        GLib.timeout_add_seconds(int(os.environ.get("DFM_SECONDS", "240")), lambda: (print("the script took too long", file=sys.stderr), os._exit(3)))
        self.app.run(["dadsfam-mail"])
        return 1 if self.failed else 0

    def quit(self):
        try:
            self.app.service.stop()
        except Exception:
            pass
        self.app.quit()

    # ------------------------------------------------------------ looking
    @property
    def win(self):
        return self.app.window.get()

    def shot(self, path, widget=None, scale=1):
        """Save what a window shows as a PNG."""
        from gi.repository import GLib, Graphene, Gtk
        w = widget or self.win
        native = w.get_native() if hasattr(w, "get_native") else w
        node = None
        for _ in range(60):                 # right after a change there's nothing to copy until the next frame
            paint = Gtk.WidgetPaintable.new(w)
            ww, hh = w.get_width(), w.get_height()
            snap = Gtk.Snapshot()
            paint.snapshot(snap, ww, hh)
            node = snap.to_node()
            if node is not None:
                break
            while GLib.MainContext.default().iteration(False):
                pass
            time.sleep(0.01)
        if node is None:
            print("nothing drawn yet:", path, file=sys.stderr)
            return False
        tex = native.get_renderer().render_texture(node, Graphene.Rect().init(0, 0, ww, hh))
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        tex.save_to_png(str(path))
        print("picture:", path, f"{ww}x{hh}")
        return True

    def find(self, root, test):
        """Every widget under root for which test(widget) is true."""
        out, stack = [], [root]
        while stack:
            w = stack.pop()
            try:
                if test(w):
                    out.append(w)
            except Exception:
                pass
            c = w.get_last_child()
            while c is not None:
                stack.append(c)
                c = c.get_prev_sibling()
        return out
