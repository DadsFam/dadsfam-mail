"""Mailbox accounts and app settings, kept in ~/.config/dadsfam-mail/config.json.

Passwords and sign-in tokens are never written here; they live in the
system keyring (see keyring.py).
"""
import json
import os
import threading
import uuid
from dataclasses import dataclass, field, asdict, fields

from .paths import CONFIG_DIR

CONFIG_FILE = CONFIG_DIR / "config.json"

ACCOUNT_COLORS = ["#3584e4", "#9141ac", "#e66100", "#2ec27e", "#e01b24",
                  "#c64600", "#1c71d8", "#26a269", "#a347ba", "#f5c211"]


@dataclass
class Account:
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    email: str = ""
    display_name: str = ""          # name people see on mail you send
    label: str = ""                 # name shown in the sidebar
    provider: str = "other"
    imap_host: str = ""
    imap_port: int = 993
    imap_security: str = "ssl"      # ssl | starttls | none
    smtp_host: str = ""
    smtp_port: int = 465
    smtp_security: str = "ssl"
    username: str = ""
    auth: str = "password"          # password | oauth-google | oauth-microsoft
    color: str = "#3584e4"
    signature: str = ""
    save_sent: bool = True          # append a copy of sent mail to Sent
    allow_untrusted: bool = False   # accept a certificate that doesn't match
    enabled: bool = True

    @property
    def title(self):
        return self.label or self.email

    @classmethod
    def from_dict(cls, d):
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in names})


DEFAULT_SETTINGS = {
    "compose_spellcheck": True,
    "theme": "system",            # system | light | dark
    "check_minutes": 2,
    "run_in_background": True,
    "autostart": False,
    "remote_images": "ask",       # ask | always
    "notifications": True,
    "microsoft_client_id": "",
    "google_client_id": "",
    "google_client_secret": "",
    "window_width": 1280,
    "window_height": 820,
    "sidebar_folders_open": [],
    "paned_position": 440,
    "trusted_senders": [],
    "conversations": True,        # group replies into one row, like Gmail
    "blocked_senders": [],        # addresses or @domains that go straight to Junk
    "rules": [],                  # see rules.py
    "list_filter": "all",         # all | unread | starred | attach
    "sidebar_width": 270,         # the folder column, which you can drag wider
    "spam_check": True,           # check new Inbox mail for spam and scams
    "spam_move": True,            # move mail that is surely spam to Junk (with Undo)
    "spam_trusted": [],           # senders you said are fine
    "spam_seeded": [],            # mailboxes whose Junk folder taught the filter
    "shield_on": False,           # link to DadsFam Shield through your website
    "shield_site": "",              # your WordPress website, e.g. example.co.za
    "shield_user": "",            # WordPress username; the Application Password is in the keyring
    "shield_teach": True,         # Junk / Not junk also teach your website's Brain
    "check_updates": True,        # look for a new version on GitHub once a day
    "update_last_check": 0,
    "last_version": "",           # for the "What's new" note after an upgrade
    "open_on_double_click": True,
    # where things are on screen (remembered as you drag them)
    "window_maximized": False,
    "window_x": None,             # Windows only: where the window was
    "window_y": None,
    "paned_position_below": 320,  # list height when the reading pane is below it
    "sidebar_favourites": [],     # ["account-id\x1fpath", ...] pinned at the top of the folders
    "sidebar_more_open": [],      # mailboxes whose "More folders" are shown
    # Appearance
    "reading_pane": "right",      # right | below
    "accent": "",                 # "" = the app's own purple-blue, or a colour name below
    "text_size": 100,             # percent
    "density": "comfortable",     # comfortable | compact
    "show_previews": True,        # a line of the message under the subject
    "show_avatars": True,         # the round picture with the sender's letters
    "toolbar_style": "auto",      # auto | icons | words
    "animations": True,
    "renderer": "auto",
    # shared with your other computers through each mailbox (see settingssync.py)
    "sync_rules": True,           # keep rules and blocked senders the same on every computer
    "rules_deleted": {},          # rule id -> when it was deleted (so the delete reaches them too)
    "rules_order_changed": 0,     # when the order of the rules last changed
    "blocked_log": {},            # blocked address -> [when, still blocked?]           # auto | software  (drawing; software can help a slow graphics driver)
}


class Config:
    def __init__(self):
        self._lock = threading.RLock()
        self.accounts: list[Account] = []
        self.settings = dict(DEFAULT_SETTINGS)
        self.watchers = []        # fn(key) after rules or blocked senders change on this computer
        self.load()

    def load(self):
        try:
            data = json.loads(CONFIG_FILE.read_text())
        except FileNotFoundError:
            return
        except (OSError, ValueError):
            # keep a copy of a damaged file rather than silently losing it
            try:
                CONFIG_FILE.rename(CONFIG_FILE.with_suffix(".broken.json"))
            except OSError:
                pass
            return
        self.accounts = [Account.from_dict(a) for a in data.get("accounts", [])]
        self.settings.update(data.get("settings", {}))
        rules = self.settings.get("rules") or []
        if any("conditions" not in r for r in rules):
            from .rules import upgrade_all
            self.settings["rules"] = upgrade_all(rules)

    def save(self):
        with self._lock:
            data = {"accounts": [asdict(a) for a in self.accounts],
                    "settings": self.settings}
            tmp = CONFIG_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=2))
            os.chmod(tmp, 0o600)
            os.replace(tmp, CONFIG_FILE)

    def get(self, key):
        return self.settings.get(key, DEFAULT_SETTINGS.get(key))

    SHARED = ("rules", "blocked_senders")

    def set(self, key, value, track=True):
        with self._lock:
            if key in self.SHARED and track:
                from . import settingssync as S
                if key == "rules":
                    value, tombs, order_ts = S.stamp_rules(self.settings, self.settings.get("rules") or [],
                                                           value, {a.id for a in self.accounts})
                    self.settings["rules_deleted"] = tombs
                    self.settings["rules_order_changed"] = order_ts
                else:
                    self.settings["blocked_log"] = S.stamp_blocked(
                        self.settings, self.settings.get("blocked_senders") or [], value)
            self.settings[key] = value
            self.save()
        if key in self.SHARED and track:
            for fn in list(self.watchers):
                try:
                    fn(key)
                except Exception:
                    import traceback
                    traceback.print_exc()

    def set_many(self, values):
        """Save several settings at once without counting them as changes made here
        (used when rules arrive from another computer)."""
        with self._lock:
            self.settings.update(values)
            self.save()

    def account(self, account_id):
        for a in self.accounts:
            if a.id == account_id:
                return a
        return None

    def next_color(self):
        used = {a.color for a in self.accounts}
        for c in ACCOUNT_COLORS:
            if c not in used:
                return c
        return ACCOUNT_COLORS[len(self.accounts) % len(ACCOUNT_COLORS)]

    def add_account(self, account):
        with self._lock:
            self.accounts = [a for a in self.accounts if a.id != account.id] + [account]
            self.save()

    def update_account(self, account):
        with self._lock:
            for i, a in enumerate(self.accounts):
                if a.id == account.id:
                    self.accounts[i] = account
            self.save()

    def remove_account(self, account_id):
        with self._lock:
            self.accounts = [a for a in self.accounts if a.id != account_id]
            self.save()
