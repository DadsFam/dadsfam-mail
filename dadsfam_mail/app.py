"""The application: starting up, alerts, the tray on Windows, and closing down."""
import os
import re
import shutil
import sys
import traceback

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
from .times import is_quiet  # noqa: E402

SEP = "\x1f"


class MailApp(Adw.Application):
    def __init__(self):
        flags = Gio.ApplicationFlags.HANDLES_COMMAND_LINE
        if WINDOWS:
            # Windows has no session bus, so the app keeps itself to one copy (see main()).
            flags |= Gio.ApplicationFlags.NON_UNIQUE
        super().__init__(application_id=APP_ID, flags=flags)
        self.tray = self.listener = self.window = None
        self._tray_tokens = {}
        self.quitting = False
        self.own_windows = set()        # messages in a window of their own
        self.writing = []               # messages being written
        self.restart_args = None
        self._bg_noted = self._update_noted = self._held = self._drawing_checked = False
        self._synced_at = 0
        self.add_main_option("background", 0, GLib.OptionFlags.NONE, GLib.OptionArg.NONE,
                             "Start hidden and check for mail in the background", None)
        self.add_main_option("quit", 0, GLib.OptionFlags.NONE, GLib.OptionArg.NONE,
                             "Close a running DadsFam Mail", None)

    # ------------------------------------------------------------ starting
    def do_startup(self):
        Adw.Application.do_startup(self)
        from . import crashlog
        crashlog.start(drawing.summary())
        GLib.set_application_name(APP_NAME)
        display = Gdk.Display.get_default()
        Gtk.IconTheme.get_for_display(display).add_search_path(str(RESOURCE_DIR / "icons"))
        self._style("style.css", Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        Gtk.Window.set_default_icon_name(APP_ID)

        self.config = Config()
        self.store = Store()
        self.service = MailService(self.config, self.store, self._dispatch)
        on = self.service.on
        on("new-mail", self._new_mail)
        on("reminder", self._reminder)
        on("rules-synced", self._rules_synced)
        on("sent", self._sent)
        on("send-waits", self._send_waits)
        on("send-failed", self._send_failed)
        self.apply_theme()

        for name, fn, keys in (
                ("compose", lambda: self.window.get().compose(), ["<Control>n"]),
                ("refresh", self.refresh, ["F5", "<Control><Shift>u"]),
                ("add-account", lambda: self.window.get().add_account(), []),
                ("preferences", self.preferences, ["<Control>comma"]),
                ("about", self.about, []),
                ("shortcuts", self.shortcuts, ["<Control>question"]),
                ("quit", self.quit_app, ["<Control>q"])):
            a = Gio.SimpleAction.new(name, None)
            a.connect("activate", lambda _a, _p, f=fn: f())
            self.add_action(a)
            if keys:
                self.set_accels_for_action(f"app.{name}", keys)
        for name, fn in (("show-message", self._show_message), ("mark-read", self._mark_read), ("reply-to", self._reply_to),
                         ("show-outbox", lambda *_: self._show_outbox())):
            a = Gio.SimpleAction.new(name, GLib.VariantType.new("s"))
            a.connect("activate", fn)
            self.add_action(a)

        self.window = MainWindowLazy(self)
        if WINDOWS:
            self._windows_startup()
        self.service.start()
        self._watch_network()
        GLib.timeout_add_seconds(600, self._watch_update)
        GLib.timeout_add_seconds(20, self._tidy)
        from . import slowlog
        slowlog.start(self)

    @staticmethod
    def _style(name, priority):
        prov = Gtk.CssProvider()
        prov.load_from_path(str(RESOURCE_DIR / name))
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), prov, priority)

    def _watch_network(self):
        """The system says when the internet comes and goes, so nobody has to wait for the next try."""
        try:
            self.network = Gio.NetworkMonitor.get_default()
            self.network.connect("network-changed", lambda _m, there: self.service.set_online(there))
            self.service.online = self.network.get_network_available()
        except Exception as e:
            print("network watcher:", e)

    def _tidy(self):
        """Copies of files you opened earlier, and the file of an update that's done."""
        from . import files, updater
        self.service.helper.submit(files.clean_up, prio=9)
        self.service.helper.submit(updater.clean_up, prio=9)
        return False

    def do_command_line(self, cmdline):
        opts = cmdline.get_options_dict().end().unpack()
        if opts.get("quit"):
            self.quit_app()
            return 0
        if self.updated_on_disk():
            # A newer version was installed while this one kept running in the background:
            # close this copy and start the new one in its place.
            if self.restart_into(list(cmdline.get_arguments()[1:])):
                return 0
        if opts.get("background") and not self.window.created:
            self.window.get()          # build it hidden
            self.hold()                # keep running with no window shown
            self._held = True
            return 0
        links = [a for a in cmdline.get_arguments()[1:] if a.lower().startswith("mailto:")]
        self.activate()
        for link in links:
            self.window.get().compose(mailto=link)
        return 0

    def do_activate(self):
        # before the window is made: a graphics driver that crashes while GTK sets the window up leaves the mark too
        drawing.begin_trial()
        self.window.get().present()
        if self._held:
            self.release()
            self._held = False

    def _drawing_checks(self, win):
        """Confirm fast drawing works, and use the lighter look when drawing is done by the processor."""
        if self._drawing_checked:
            return
        self._drawing_checked = True
        drawing.watch(win)

        def check(*_):
            used = drawing.in_use(win)
            print("drawing:", drawing.state["mode"], drawing.state.get("option") or "-", drawing.state["reason"] or "-",
                  "| in use:", used)
            if drawing.state.get("just_failed"):
                drawing.state["just_failed"] = ""
                if drawing.state["mode"] == "fast":
                    words = (f"DadsFam Mail closed unexpectedly last time, so it now draws another way "
                             f"({drawing.NAMES.get(drawing.state.get('option'), '')}).")
                else:
                    words = ("DadsFam Mail closed unexpectedly last time, so it now draws the safe way. You can switch that back "
                             "under Settings, Look.")
                GLib.timeout_add_seconds(2, lambda: (win.toast(words, timeout=12), False)[1])
            if WINDOWS:
                # software drawing gets the lighter look; graphics-card drawing gets windows with
                # no see-through edge, which GTK on Windows paints black (see fast-win.css)
                soft = used.startswith("software")
                drawing.state["software"] = soft
                self._style("light.css" if soft else "fast-win.css", Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 3)
        if win.get_realized():
            check()
        else:
            win.connect("realize", check)

    def _settings_repaired(self, win):
        """The settings file was damaged (a power cut, a full disk). Say so, once."""
        how, self.config.repaired = self.config.repaired, ""
        words = {"copy": "Your settings file was damaged, so DadsFam Mail uses the copy from the last time it started.",
                 "lost": "Your settings file was damaged. Please add your mailboxes again: your mail itself is still on your mail server."}.get(how)
        if words:
            GLib.timeout_add_seconds(1, lambda: (win.toast(words, timeout=0), False)[1])

    def do_shutdown(self):
        drawing.confirm_ok()        # a clean exit is not a crash
        from . import crashlog, slowlog
        slowlog.stop()
        Adw.Application.do_shutdown(self)
        crashlog.stop()

    # ------------------------------------------------------------ a new version installed while running
    @staticmethod
    def disk_version():
        try:
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "__init__.py"), encoding="utf-8") as f:
                m = re.search(r'^VERSION\s*=\s*"([^"]+)"', f.read(), re.M)
            return m.group(1) if m else VERSION
        except OSError:
            return VERSION

    def updated_on_disk(self):
        return self.disk_version() != VERSION

    def restart_into(self, args):
        if not WINDOWS and not shutil.which("dadsfam-mail"):
            return False
        if self.writing:                 # never close a message that's being written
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
        if not (w and w.get_visible()) and not self.writing:
            self.restart_into(["--background"])
            return False
        if w and not self._update_noted:
            self._update_noted = True
            w.toast(f"DadsFam Mail {self.disk_version()} is installed", "Restart now", lambda: self.restart_into([]), timeout=0)
        return True

    # ------------------------------------------------------------ the engine's threads talk through here
    def _dispatch(self, fn, *args):
        def run():
            try:
                fn(*args)
            except Exception:
                traceback.print_exc()
            return False
        GLib.idle_add(run)

    def inbox_pairs(self):
        return [(a.id, "INBOX") for a in self.config.accounts if a.enabled]

    def conversation(self, key):
        """Every message of this one's conversation, oldest first; without what's in Trash and Junk."""
        row = self.store.message(*key)
        if not row or not row.get("thread") or not self.config.get("conversations"):
            return []
        skip = {self.store.special_folder(key[0], s) for s in ("trash", "junk")} - {None, key[1]}
        rows = self.store.thread_messages(key[0], row["thread"], skip_folders=skip)
        if not any((r["account"], r["folder"], r["uid"]) == key for r in rows):
            return []
        return rows if len(rows) > 1 else []

    def apply_theme(self):
        from . import appearance
        appearance.apply(self)

    def refresh(self):
        """Check mail: every mailbox, also the ones that had a problem."""
        w, svc = self.window.window, self.service
        if w:
            w.checking()
        for a in self.config.accounts:
            if not a.enabled:
                continue
            if svc.box(a.id) is None:
                svc.start_account(a)
            elif svc.state(a.id)[0] in ("error", "offline"):
                svc.try_again(a.id)
            else:
                svc.check_account(a.id)

    def update_badge(self):
        """On Windows the tray icon says how many are unread. (GNOME has no such thing; the window's title says it.)"""
        if self.tray:
            n = self.store.unread_count(self.inbox_pairs())
            self.tray.set_tooltip(f"DadsFam Mail: {n} unread" if n else "DadsFam Mail")

    # ------------------------------------------------------------ Windows
    def _windows_startup(self):
        from .winsupport import single
        try:
            self.listener = single.Listener(lambda args, done: GLib.idle_add(self._remote_args, args, done, priority=GLib.PRIORITY_DEFAULT))
        except Exception as e:
            print("single instance:", e)
        try:
            from .winsupport import dragging
            dragging.steady()
        except Exception as e:
            print("dragging:", e)
        try:
            from .winsupport.tray import TrayIcon
            self.tray = TrayIcon(str(RESOURCE_DIR / "dadsfam-mail.ico"), "DadsFam Mail", on_open=self.activate,
                                 on_check=self.refresh, on_quit=self.quit_app, on_balloon=self._balloon_clicked,
                                 call_in_main=lambda fn: GLib.idle_add(lambda: (fn(), False)[1]))
        except Exception as e:
            print("tray:", e)
            self.tray = None

    def _remote_args(self, args, done):
        """Someone started DadsFam Mail again while it was running: show this copy instead."""
        try:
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
        finally:
            done()
        return False

    def _balloon_clicked(self, token):
        what = self._tray_tokens.get(token) if token else None
        if what:
            self.activate_action(what[0], GLib.Variant("s", what[1]))
        else:
            self.activate()

    # ------------------------------------------------------------ alerts
    def _alert(self, tag, title, words, action, target="", buttons=()):
        """A message from the system, also when the window is closed."""
        if self.tray and not self.tray.failed:
            self._tray_tokens = {"last": (action, target)}
            self.tray.notify(title, words, "last")
            return
        n = Gio.Notification.new(title)
        n.set_body(words)
        n.set_icon(Gio.ThemedIcon.new(APP_ID))
        n.set_default_action_and_target(f"app.{action}", GLib.Variant("s", target))
        for label, name in buttons:
            n.add_button_with_target(label, f"app.{name}", GLib.Variant("s", target))
        self.send_notification(tag, n)

    def _watching(self):
        w = self.window.window
        return bool(w and w.is_active())

    def _new_mail(self, account_id, rows):
        account = self.config.account(account_id)
        if not self.config.get("notifications") or self._watching() or is_quiet(self.config) or (account and not account.alerts):
            return
        if self.config.get("alert_words") == "none":
            self._alert(f"new-{account_id}", "New mail", f"In {account.title if account else 'your mailbox'}", "show-message", SEP.join((account_id, "INBOX", "0")))
        elif len(rows) == 1:
            r = rows[0]
            self._alert(f"new-{account_id}", r["from_name"] or r["from_addr"] or "New mail", r["subject"] or "(no subject)",
                        "show-message", SEP.join((account_id, r["folder"], str(r["uid"]))),
                        [("Mark as read", "mark-read"), ("Reply", "reply-to")])
        else:
            names = list(dict.fromkeys(r["from_name"] or r["from_addr"] for r in rows))
            self._alert(f"new-{account_id}", f"{len(rows)} new messages",
                        f"In {account.title if account else 'your mailbox'}, from " + ", ".join(names[:3])
                        + (f" and {len(names) - 3} more" if len(names) > 3 else ""), "show-message", SEP.join((account_id, "INBOX", "0")))

    def _reminder(self, rows):
        """Mail you put away came back."""
        for r in rows[:3]:
            key = (r["account"], r["folder"], r["uid"])
            if self._watching():
                self.window.window.toast(f"You asked to be reminded: {r['subject'] or 'a message'}", "Open it",
                                         lambda k=key: self.window.window.select_key(k), timeout=12)
            elif not is_quiet(self.config):
                self._alert(f"back-{r['account']}-{r['uid']}", "You asked to be reminded",
                            (r["subject"] or r["from_name"] or "A message") if self.config.get("alert_words") != "none" else "A message came back",
                            "show-message", SEP.join((key[0], key[1], str(key[2]))))

    @staticmethod
    def _key(param):
        acc, folder, uid = param.get_string().split(SEP)
        return acc, folder, int(uid)

    def _show_message(self, _action, param):
        key = self._key(param)
        win = self.window.get()
        self.activate()
        win.select_key(key) if key[2] else win.show_folder("folder", key[0], key[1])

    def _mark_read(self, _action, param):
        self.service.mark([self._key(param)], "seen", True)

    def _reply_to(self, _action, param):
        from .compose import ComposeWindow
        key = self._key(param)

        def got(pm, err):
            if err:
                self._show_message(None, param)
            else:
                ComposeWindow(self, mode="reply", original=pm, orig_key=key).present()
                self.service.mark([key], "seen", True)
        self.service.open_message(*key, got, wait_for_it=False)

    def _show_outbox(self):
        self.activate()
        self.window.get().show_folder("outbox")

    def background_note(self):
        if self._bg_noted:
            return
        self._bg_noted = True
        if self.tray and not self.tray.failed:
            self.tray.notify("DadsFam Mail is still checking your mail",
                             "It's down here by the clock. To close it fully, right-click this icon and pick Quit.")
        else:
            self._alert("background", "DadsFam Mail is still checking your mail",
                        "You'll get alerts for new mail. To close it fully, pick Quit in its menu.", "show-message",
                        SEP.join(((self.config.accounts[0].id if self.config.accounts else ""), "INBOX", "0")))

    # ------------------------------------------------------------ how sending went
    def _sent(self, row, notes):
        w = self.window.window
        for t in [t for t in (getattr(w, "_sending", None) or {}).values()] if w else []:
            t.sent(row["id"])
        if w and w.get_mapped():
            for n in notes:
                w.toast(n, timeout=12)
            if not notes:
                w.toast(f"Sent{': ' + row['subject'] if row['subject'] else ''}", timeout=3)

    def _send_waits(self, row, error):
        w = self.window.window
        if w and w.get_mapped():
            w.toast("No internet right now. It's in your Outbox and goes by itself." if error.kind == "network" else
                    f"{error} It's in your Outbox and I'll try again.", "Outbox", self._show_outbox, timeout=10)

    def _send_failed(self, row, error):
        w = self.window.window
        unsure = getattr(error, "kind", "") == "unsure"
        head = "Not sure your message was sent" if unsure else "Your message wasn't sent"
        if not (w and w.get_mapped()) or not w.is_active():
            self._alert(f"out-{row['id']}", head, row["subject"] or "(no subject)", "show-outbox")
        if w and w.get_mapped():
            from .widgets import ask
            account = self.config.account(row["account"])
            settings = getattr(error, "kind", "") in ("auth", "smtp_settings", "cert") and account is not None
            answers = [("no", "Later", "")]
            if settings:
                answers.append(("fix", "Mailbox settings", "go"))
            answers.append(("open", "Change the message" if not unsure else "Open the Outbox", "" if settings else "go"))

            def go(answer):
                if answer == "fix":
                    w.edit_account(account.id)
                elif unsure:
                    self._show_outbox()
                else:
                    w.listpane.outbox.reopen(row["id"])
            ask(w, head, f"“{row['subject'] or 'No subject'}”\n\n{error}\n\nIt's safe in your Outbox.", answers, go)

    def _rules_synced(self, _account_id):
        """Rules or blocked senders arrived from another computer."""
        w = self.window.window if self.window else None
        if w is None:
            return
        if w.dialog is not None:
            w.dialog.refresh_rules()
        now = GLib.get_monotonic_time()
        if now - self._synced_at > 60_000_000:
            self._synced_at = now
            w.toast("Rules updated from your other computer")

    # ------------------------------------------------------------ small dialogs
    def preferences(self):
        self.window.get().settings()

    def about(self):
        Adw.AboutDialog(application_name=APP_NAME, application_icon=APP_ID, version=VERSION, developer_name="DadsFam",
                        website="https://github.com/DadsFam/dadsfam-mail",
                        issue_url="https://github.com/DadsFam/dadsfam-mail/issues",
                        comments="Your own private mail app for all your mailboxes.\nFree and open source.",
                        license_type=Gtk.License.GPL_3_0).present(self.window.get())

    KEYS = (("Everywhere", (("Ctrl+N", "Write a message"), ("F5", "Check for new mail"), ("Ctrl+F", "Search your mail"),
                            ("F9", "Show or hide the folders"), ("Ctrl+,", "Settings"), ("Ctrl+Q", "Quit"))),
            ("In the list and while reading", (
                ("Ctrl+R", "Reply"), ("Ctrl+Shift+R", "Reply to everybody"), ("Ctrl+L", "Forward"), ("A", "Archive"),
                ("Delete", "Move to Trash"), ("!", "Junk"), ("S", "Star"), ("U", "Mark as unread"), ("Shift+I", "Mark as read"),
                ("J / K", "Next / previous message"), ("Ctrl+A", "Pick everything in the list"), ("Esc", "Stop picking, or stop searching"),
                ("Double-click", "Open a message in its own window"), ("Ctrl+Shift+F", "Find words in the message"),
                ("Ctrl+P", "Print"), ("Ctrl+S", "Save as a file"))),
            ("While writing", (("Ctrl+Enter", "Send"), ("Ctrl+B / I / U", "Bold, italic, underlined"), ("Ctrl+K", "Put in a link"),
                               ("Ctrl+W", "Close and keep as a draft"))),
            ("Size of the words", (("Ctrl and +", "Bigger"), ("Ctrl and −", "Smaller"), ("Ctrl+0", "Normal"),
                                   ("Ctrl and the mouse wheel", "Bigger or smaller"))))

    def shortcuts(self):
        from .widgets import box, text
        dlg = Adw.Dialog(title="Keyboard shortcuts", content_width=470, content_height=620)
        col = box(vertical=True, gap=4, margin_start=20, margin_end=20, margin_bottom=20)
        for heading, rows in self.KEYS:
            col.append(text(heading, "section-title"))
            col.get_last_child().set_margin_top(12)
            for keys, words in rows:
                cap = text(keys, "key-cap")
                cap.set_valign(Gtk.Align.CENTER)
                col.append(box(text(words, expand=True, wrap=True), cap, gap=12, margin_top=4))
        sc = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        sc.set_child(col)
        tv = Adw.ToolbarView(content=sc)
        tv.add_top_bar(Adw.HeaderBar())
        dlg.set_child(tv)
        dlg.present(self.window.get())

    # ------------------------------------------------------------ closing
    def quit_app(self):
        if self.quitting:
            return
        for w in list(self.writing):           # nothing you were writing gets lost
            try:
                w.keep_quietly()
            except Exception:
                traceback.print_exc()
        self.quitting = True
        w = self.window.window if self.window else None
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
            self.app._settings_repaired(self.window)
        return self.window


def main():
    if WINDOWS:
        from .winsupport import single
        try:
            if not single.alone(sys.argv[1:]):      # (launch.py asked already, before all the rest was loaded)
                drawing.drop_own_trial()
                return 0          # it was already running; that copy is showing itself now
        except Exception as e:
            print("single instance:", e)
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
        single.let_go()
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
