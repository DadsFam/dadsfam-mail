"""Application: start-up, timers, notifications."""
import os
import re
import shutil
import sys

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from . import APP_ID, APP_NAME, VERSION, WINDOWS  # noqa: E402
from . import drawing  # noqa: E402
from .config import Config  # noqa: E402
from .engine import MailService  # noqa: E402
from .paths import RESOURCE_DIR  # noqa: E402
from .store import Store  # noqa: E402


class MailApp(Adw.Application):
    def __init__(self):
        flags = Gio.ApplicationFlags.HANDLES_COMMAND_LINE
        if WINDOWS:
            # Windows has no session bus, so the app keeps itself to one copy (see main()).
            flags |= Gio.ApplicationFlags.NON_UNIQUE
        super().__init__(application_id=APP_ID, flags=flags)
        self.tray = None
        self.listener = None
        self._tray_tokens = {}
        self.window = None
        self.quitting = False
        self.timer = None
        self._bg_noted = False
        self.restart_args = None
        self._update_noted = False
        self.add_main_option("background", 0, GLib.OptionFlags.NONE, GLib.OptionArg.NONE,
                             "Start hidden and check for mail in the background", None)
        self.add_main_option("quit", 0, GLib.OptionFlags.NONE, GLib.OptionArg.NONE,
                             "Close a running DadsFam Mail", None)

    # start-up
    def do_startup(self):
        Adw.Application.do_startup(self)
        GLib.set_application_name(APP_NAME)
        display = Gdk.Display.get_default()
        theme = Gtk.IconTheme.get_for_display(display)
        theme.add_search_path(str(RESOURCE_DIR / "icons"))
        prov = Gtk.CssProvider()
        prov.load_from_path(str(RESOURCE_DIR / "style.css"))
        Gtk.StyleContext.add_provider_for_display(display, prov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        Gtk.Window.set_default_icon_name(APP_ID)

        self.config = Config()
        self.store = Store()
        self.service = MailService(self.config, self.store, self._dispatch)
        self.service.on("new-mail", self._notify_new)
        self.service.on("rules-synced", self._rules_synced)
        self.apply_theme()

        for name, fn, accels in (
                ("compose", lambda: self.window.compose(), ["<Control>n"]),
                ("refresh", self.refresh, ["F5", "<Control><Shift>u"]),
                ("add-account", lambda: self.window.add_account(), []),
                ("preferences", self.preferences, ["<Control>comma"]),
                ("about", self.about, []),
                ("shortcuts", self.shortcuts, ["<Control>question"]),
                ("quit", self.quit_app, ["<Control>q"])):
            a = Gio.SimpleAction.new(name, None)
            a.connect("activate", lambda _a, _p, f=fn: f())
            self.add_action(a)
            if accels:
                self.set_accels_for_action(f"app.{name}", accels)
        show = Gio.SimpleAction.new("show-message", GLib.VariantType.new("s"))
        show.connect("activate", self._show_message)
        self.add_action(show)

        self.window = MainWindowLazy(self)
        if WINDOWS:
            self._windows_startup()
        self.service.start()
        self.restart_timer()
        GLib.timeout_add_seconds(600, self._watch_update)
        from . import slowlog
        slowlog.start(self)

    def do_command_line(self, cmdline):
        opts = cmdline.get_options_dict().end().unpack()
        if opts.get("quit"):
            self.quit_app()
            return 0
        if self.updated_on_disk():
            # A newer version was installed while this one kept running in the background:
            # close this copy and start the new one in its place.
            args = [a for a in cmdline.get_arguments()[1:]]
            if self.restart_into(args):
                return 0
        if opts.get("background") and not self.window.created:
            self.window.get()          # build it hidden
            self.hold()                # keep running with no window shown
            self._held = True
            return 0
        self.activate()
        for arg in cmdline.get_arguments()[1:]:
            if arg.lower().startswith("mailto:"):
                self.window.get().compose(mailto=arg)
        return 0

    def do_activate(self):
        win = self.window.get()
        win.present()
        if getattr(self, "_held", False):
            self.release()
            self._held = False

    def _drawing_checks(self, win):
        """Confirm fast drawing works, and use the lighter look when drawing is done by the processor."""
        if getattr(self, "_drawing_checked", False):
            return
        self._drawing_checked = True
        drawing.watch(win)

        def check(*_):
            used = drawing.in_use(win)
            print("drawing:", drawing.state["mode"], drawing.state["reason"] or "-", "| in use:", used)
            if drawing.state.get("just_failed"):
                drawing.state["just_failed"] = False
                GLib.timeout_add_seconds(2, self._drawing_notice, win)
            if WINDOWS:
                # software drawing gets the lighter look; graphics-card drawing gets windows with
                # no see-through edge, which GTK on Windows paints black (see fast-win.css)
                sheet = "light.css" if used.startswith("software") else "fast-win.css"
                drawing.state["software"] = used.startswith("software")
                prov = Gtk.CssProvider()
                prov.load_from_path(str(RESOURCE_DIR / sheet))
                Gtk.StyleContext.add_provider_for_display(
                    Gdk.Display.get_default(), prov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1)
        if win.get_realized():
            check()
        else:
            win.connect("realize", check)

    def _drawing_notice(self, win):
        t = Adw.Toast(title="DadsFam Mail closed unexpectedly last time, so it now draws the safe way. "
                            "Settings > Appearance > Drawing can switch it back.", timeout=12)
        try:
            win.toasts.add_toast(t)
        except Exception as e:
            print("drawing notice:", e)
        return False

    def do_shutdown(self):
        drawing.confirm_ok()        # a clean exit is not a crash
        from . import slowlog
        slowlog.stop()
        Adw.Application.do_shutdown(self)

    # updates installed while running
    @staticmethod
    def disk_version():
        try:
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "__init__.py"),
                      encoding="utf-8") as f:
                m = re.search(r'^VERSION\s*=\s*"([^"]+)"', f.read(), re.M)
            return m.group(1) if m else VERSION
        except OSError:
            return VERSION

    def updated_on_disk(self):
        return self.disk_version() != VERSION

    def restart_into(self, args):
        if not WINDOWS and not shutil.which("dadsfam-mail"):
            return False
        self.restart_args = list(args)
        self.quit_app()
        return True

    def _watch_update(self):
        if self.quitting:
            return False
        if not self.updated_on_disk():
            return True
        w = self.window.window
        if not (w and w.get_visible()):
            self.restart_into(["--background"])
            return False
        if not self._update_noted:
            self._update_noted = True
            t = Adw.Toast(title=f"DadsFam Mail {self.disk_version()} is installed", button_label="Restart now",
                          timeout=0)
            t.connect("button-clicked", lambda *_: self.restart_into([]))
            w.toasts.add_toast(t)
        return True

    def _rules_synced(self, _account_id):
        """Rules or blocked senders arrived from another computer."""
        p = getattr(self, "prefs_dialog", None)
        if p:
            try:
                p.refresh_rules()
            except Exception:
                import traceback
                traceback.print_exc()
        w = self.window.window if self.window else None
        now = GLib.get_monotonic_time()
        if w and now - getattr(self, "_synced_toast_at", 0) > 60_000_000:
            self._synced_toast_at = now
            w.toast("Rules updated from your other computer")

    def _dispatch(self, fn, *args):
        def run():
            try:
                fn(*args)
            except Exception:
                import traceback
                traceback.print_exc()
            return False
        GLib.idle_add(run)

    # helpers
    def inbox_pairs(self):
        return [(a.id, "INBOX") for a in self.config.accounts if a.enabled]

    def apply_theme(self):
        from . import appearance
        appearance.apply(self)

    def restart_timer(self):
        if self.timer:
            GLib.source_remove(self.timer)
        minutes = max(1, int(self.config.get("check_minutes") or 2))
        self.timer = GLib.timeout_add_seconds(minutes * 60, self._tick)

    def _tick(self):
        self.service.refresh_all(self._open_folder())
        return True

    def _open_folder(self):
        w = self.window.window
        if w and w.view[0] == "folder":
            return (w.view[1], w.view[2])
        return None

    def refresh(self):
        if self.window.window:
            self.window.window.show_refreshing()
        for a in self.config.accounts:
            if a.enabled and a.id not in self.service.workers:
                self.service.start_account(a)
            elif a.enabled and self.service.status.get(a.id, ("ok",))[0] == "error":
                self.service.start_account(a)
        self.service.refresh_all(self._open_folder())

    def update_badge(self, unread=None):
        # GNOME has no dock badges for non-Flatpak apps; the title shows unread counts.
        # On Windows the tray icon's tooltip says how many are unread.
        if WINDOWS and self.tray and unread is None:
            try:
                unread = self.store.unread_count(self.inbox_pairs())
            except Exception:
                unread = None
        if WINDOWS and self.tray and unread is not None:
            self.tray.set_tooltip(f"DadsFam Mail: {unread} unread" if unread else "DadsFam Mail")

    # Windows
    def _windows_startup(self):
        from .paths import RESOURCE_DIR as res
        from .winsupport import single
        try:
            self.listener = single.Listener(lambda args: GLib.idle_add(self._remote_args, list(args)))
        except Exception as e:
            print("single instance:", e)
        try:
            from .winsupport.tray import TrayIcon

            def in_main(fn):
                GLib.idle_add(lambda: (fn(), False)[1])
            self.tray = TrayIcon(str(res / "dadsfam-mail.ico"), "DadsFam Mail", on_open=self.activate,
                                 on_check=self.refresh, on_quit=self.quit_app, on_balloon=self._balloon_clicked,
                                 call_in_main=in_main)
        except Exception as e:
            print("tray:", e)
            self.tray = None

    def _remote_args(self, args):
        """Someone started DadsFam Mail again while it was running: show this copy instead."""
        if self.quitting:
            return False
        if "--quit" in args:          # the installer closes the running copy before it updates the files
            self.quit_app()
            return False
        if args and all(a == "--background" for a in args):
            return False
        self.activate()
        for arg in args:
            if arg.lower().startswith("mailto:"):
                self.window.get().compose(mailto=arg)
        return False

    def _balloon_clicked(self, token):
        target = self._tray_tokens.get(token) if token else None
        if target:
            self._show_message(None, GLib.Variant("s", target))
        else:
            self.activate()

    # notifications
    def _notify_new(self, account_id, rows):
        if not self.config.get("notifications"):
            return
        w = self.window.window
        if w and w.is_active():
            return
        acc = self.config.account(account_id)
        if len(rows) == 1:
            r = rows[0]
            n = Gio.Notification.new(r["from_name"] or r["from_addr"] or "New email")
            n.set_body(r["subject"] or "(no subject)")
            n.set_default_action_and_target("app.show-message",
                                            GLib.Variant("s", f"{account_id}\x1f{r['folder']}\x1f{r['uid']}"))
        else:
            n = Gio.Notification.new(f"{len(rows)} new emails")
            n.set_body(f"In {acc.title if acc else 'your mailbox'}: " +
                       ", ".join((r["from_name"] or r["from_addr"]) for r in rows[:3]))
            n.set_default_action_and_target("app.show-message", GLib.Variant("s", f"{account_id}\x1fINBOX\x1f0"))
        n.set_icon(Gio.ThemedIcon.new(APP_ID))
        if WINDOWS and self.tray and not self.tray.failed:
            if len(rows) == 1:
                title, body = rows[0]["from_name"] or rows[0]["from_addr"] or "New email", \
                    rows[0]["subject"] or "(no subject)"
                target = f"{account_id}\x1f{rows[0]['folder']}\x1f{rows[0]['uid']}"
            else:
                title = f"{len(rows)} new emails"
                body = f"In {acc.title if acc else 'your mailbox'}: " + \
                    ", ".join((r["from_name"] or r["from_addr"]) for r in rows[:3])
                target = f"{account_id}\x1fINBOX\x1f0"
            self._tray_tokens = {"last": target}
            self.tray.notify(title, body, "last")
            return
        self.send_notification(f"new-{account_id}", n)

    def _show_message(self, action, param):
        acc, folder, uid = param.get_string().split("\x1f")
        win = self.window.get()
        win.present()
        if int(uid):
            win.select_key((acc, folder, int(uid)))
        else:
            win.view = ("folder", acc, folder)
            win.sidebar.select(*win.view, emit=True)

    def background_note(self):
        if self._bg_noted:
            return
        self._bg_noted = True
        if WINDOWS and self.tray and not self.tray.failed:
            self.tray.notify("DadsFam Mail is still checking your mail",
                             "It's down here by the clock. To close it fully, right-click this icon and pick Quit.")
            return
        n = Gio.Notification.new("DadsFam Mail is still checking your mail")
        n.set_body("You'll get alerts for new mail. To close it fully, use Quit in the menu.")
        n.set_icon(Gio.ThemedIcon.new(APP_ID))
        self.send_notification("background", n)

    # dialogs
    def preferences(self):
        from .preferences import Preferences
        win = self.window.get()
        Preferences(self).present(win)

    def about(self):
        about = Adw.AboutDialog(application_name=APP_NAME, application_icon=APP_ID, version=VERSION,
                                developer_name="DadsFam", website="https://github.com/DadsFam/dadsfam-mail",
                                issue_url="https://github.com/DadsFam/dadsfam-mail/issues",
                                comments="Your own private email app for all your mailboxes.\n"
                                         "Free and open source.",
                                license_type=Gtk.License.GPL_3_0)
        about.present(self.window.get())

    def shortcuts(self):
        rows = [("Ctrl+N", "Write a message"), ("Ctrl+R", "Reply"), ("Ctrl+Shift+R", "Reply to everyone"),
                ("Ctrl+L", "Forward"), ("Ctrl+F", "Search"), ("F5", "Check for new mail"),
                ("Double-click", "Open a message in its own window"), ("F9", "Show or hide the folder column"),
                ("Delete", "Delete the open message"), ("A", "Archive"), ("U", "Mark as unread"),
                ("S", "Star"), ("J / K", "Next / previous message"), ("Ctrl+Enter", "Send (while writing)"),
                ("Ctrl + / Ctrl −", "Bigger / smaller text (or Ctrl and the mouse wheel)"),
                ("Ctrl+0", "Normal text size"),
                ("Ctrl+,", "Preferences"), ("Ctrl+Q", "Quit")]
        dlg = Adw.Dialog(title="Keyboard shortcuts", content_width=420, content_height=560)
        tv = Adw.ToolbarView()
        tv.add_top_bar(Adw.HeaderBar())
        page = Adw.PreferencesPage()
        g = Adw.PreferencesGroup()
        for k, d in rows:
            r = Adw.ActionRow(title=d)
            lbl = Gtk.Label(label=k)
            lbl.add_css_class("dim-label")
            r.add_suffix(lbl)
            g.add(r)
        page.add(g)
        tv.set_content(page)
        dlg.set_child(tv)
        dlg.present(self.window.get())

    def quit_app(self):
        if self.quitting:
            return
        self.quitting = True
        w = self.window.window
        if w is not None and w.get_mapped():
            try:
                w.save_layout()
            except Exception as e:
                print("save layout:", e)
        self.service.stop()
        for part in (self.tray, self.listener):
            try:
                if part:
                    part.close()
            except Exception:
                pass
        w = self.window.window
        if w:
            w.close()
        self.quit()


class MainWindowLazy:
    """Builds the main window the first time it's needed."""

    def __init__(self, app):
        self.app = app
        self.window = None

    @property
    def created(self):
        return self.window is not None

    def get(self):
        if self.window is None:
            from .window import MainWindow
            self.window = MainWindow(self.app)
            self.app._drawing_checks(self.window)
        return self.window

    def __getattr__(self, name):
        return getattr(self.get(), name)


def main():
    if WINDOWS:
        from .winsupport import single
        try:
            if single.hand_over(sys.argv[1:]):
                drawing.drop_own_trial()
                return 0          # it was already running; that copy is showing itself now
        except Exception as e:
            print("single instance:", e)
        if "--quit" in sys.argv[1:]:
            drawing.drop_own_trial()
            return 0              # nothing running to close
    app = MailApp()
    code = app.run(sys.argv)
    for part in (app.tray, app.listener):
        try:
            if part:
                part.close()
        except Exception:
            pass
    if app.restart_args is not None and WINDOWS:
        import subprocess
        try:
            subprocess.Popen([sys.executable] + app.restart_args, close_fds=True,
                             creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))
        except OSError as e:
            print("restart:", e)
        return code
    if app.restart_args is not None:
        exe = shutil.which("dadsfam-mail")
        if exe:
            os.execv(exe, [exe] + app.restart_args)
    return code
