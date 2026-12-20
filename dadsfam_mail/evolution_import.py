"""Bring mailboxes, signatures and rules over from GNOME Evolution.

Only reads Evolution's own files. Nothing in Evolution is changed, and passwords are
never read out of Evolution's keyring: you type each one once in DadsFam Mail.

Where Evolution keeps things (normal install, then the Flatpak one):
  accounts      ~/.config/evolution/sources/*.source  (GKeyFile, one file per piece)
  rules         ~/.config/evolution/mail/filters.xml
  signatures    ~/.local/share/evolution/signatures/<uid>
"""
import hashlib
import os
import re
import stat
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote

from . import rules as R
from .config import Account

MAX_FILE = 4 * 1024 * 1024          # filters.xml or a .source file bigger than this is not Evolution's
MAX_SIGNATURE = 64 * 1024


def _home():
    return Path(os.path.expanduser("~"))


def candidate_dirs():
    """(config dir, data dir) pairs where Evolution may keep its files."""
    home = _home()
    cfg = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
    data = Path(os.environ.get("XDG_DATA_HOME") or home / ".local" / "share")
    flat = home / ".var" / "app" / "org.gnome.Evolution"
    return [(cfg / "evolution", data / "evolution"),
            (flat / "config" / "evolution", flat / "data" / "evolution")]


# ---------- GKeyFile ----------

_ESC = {"s": " ", "n": "\n", "t": "\t", "r": "\r", "\\": "\\"}


def _unescape(v):
    out, i = [], 0
    while i < len(v):
        c = v[i]
        if c == "\\" and i + 1 < len(v):
            out.append(_ESC.get(v[i + 1], v[i + 1]))
            i += 2
        else:
            out.append(c)
            i += 1
    return "".join(out)


def parse_keyfile(text):
    """{group: {key: value}}. Translated keys like Name[af] are skipped."""
    groups, cur = {}, None
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            cur = groups.setdefault(line[1:-1], {})
            continue
        if cur is None or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        if "[" in k:
            continue
        cur[k] = _unescape(v.strip())
    return groups


def _read_small(path, limit=MAX_FILE):
    try:
        st = path.stat()
        if not stat.S_ISREG(st.st_mode) or st.st_size > limit:
            return None
        return path.read_bytes()
    except OSError:
        return None


def read_sources(src_dir):
    out = {}
    try:
        files = sorted(Path(src_dir).glob("*.source"))
    except OSError:
        return out
    for f in files[:500]:
        raw = _read_small(f)
        if raw is None:
            continue
        try:
            out[f.stem] = parse_keyfile(raw.decode("utf-8", "replace"))
        except Exception:
            continue
    return out


def _true(v, default=True):
    if v is None:
        return default
    return str(v).strip().lower() in ("true", "1", "yes")


# ---------- signatures ----------

def html_to_text(markup):
    """A plain-text signature from Evolution's HTML one: line breaks kept, tags and styles gone."""
    from html.parser import HTMLParser

    class P(HTMLParser):
        BREAK = {"br", "p", "div", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6", "table", "blockquote"}

        def __init__(self):
            super().__init__(convert_charrefs=True)
            self.parts, self.skip = [], 0

        def handle_starttag(self, tag, attrs):
            if tag in ("style", "script", "head", "title"):
                self.skip += 1
            elif tag in self.BREAK:
                self.parts.append("\n")

        def handle_endtag(self, tag):
            if tag in ("style", "script", "head", "title"):
                self.skip = max(0, self.skip - 1)
            elif tag in ("p", "div", "tr", "li", "table", "blockquote") or tag.startswith("h"):
                self.parts.append("\n")

        def handle_data(self, data):
            if not self.skip:
                self.parts.append(data)

    p = P()
    try:
        p.feed(markup)
        p.close()
    except Exception:
        return re.sub(r"<[^>]+>", "", markup)
    text = "".join(p.parts).replace("\xa0", " ")
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in text.splitlines()]
    text = "\n".join(lines)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text


def read_signature(data_dir, uid, sources):
    """(text, note). Never runs a signature script."""
    if not uid or uid == "none":
        return "", ""
    if "/" in uid or "\\" in uid or "\x00" in uid or not uid.strip("."):
        return "", ""               # (a name that points outside Evolution's signatures folder)
    src = sources.get(uid) or {}
    sig = src.get("Mail Signature")
    if sig is None:
        return "", ""
    name = (src.get("Data Source") or {}).get("DisplayName") or "signature"
    path = Path(data_dir) / "signatures" / uid
    try:
        st = os.lstat(path)
    except OSError:
        return "", f"The signature “{name}” has no file, so it was left out."
    if stat.S_ISLNK(st.st_mode) or st.st_mode & 0o111:
        return "", (f"The signature “{name}” is made by a program (a script). For your safety "
                    "DadsFam Mail doesn't run programs, so type that signature yourself.")
    raw = _read_small(path, MAX_SIGNATURE)
    if raw is None:
        return "", f"The signature “{name}” couldn't be read, so it was left out."
    text = raw.decode("utf-8", "replace")
    if "html" in (sig.get("MimeType") or "").lower() or re.search(r"<(br|p|div|span|table|a)\b", text, re.I):
        text = html_to_text(text)
    return text.strip(), ""


# ---------- accounts ----------

SECURITY = {"ssl-on-alternate-port": "ssl", "starttls-on-standard-port": "starttls", "none": "none"}
OAUTH_METHODS = {"xoauth2", "oauth2", "google", "outlook", "microsoft365"}


@dataclass
class FoundAccount:
    uid: str                       # Evolution's id for the mailbox
    account: Account               # ready to connect; no password in it
    enabled: bool = True
    notes: list = field(default_factory=list)
    already: str = ""              # id of the same mailbox already in DadsFam Mail


def _security(src, default="ssl"):
    m = ((src.get("Security") or {}).get("Method") or "").strip().lower()
    return SECURITY.get(m, default)


def _int(v, default):
    try:
        n = int(str(v).strip())
        return n if 0 < n < 65536 else default
    except (TypeError, ValueError):
        return default


def read_accounts(sources, data_dir):
    from . import providers
    found = []
    for uid, src in sources.items():
        acc = src.get("Mail Account")
        if acc is None:
            continue
        backend = (acc.get("BackendName") or "").strip().lower()
        if backend in ("", "none", "local", "vfolder", "maildir", "mbox", "spool", "spooldir"):
            continue
        ds = src.get("Data Source") or {}
        ident_uid = acc.get("IdentityUid") or "self"
        ident_src = src if ident_uid in ("self", uid) else (sources.get(ident_uid) or {})
        ident = ident_src.get("Mail Identity") or {}
        auth = src.get("Authentication") or {}
        email = (ident.get("Address") or "").strip()
        if "@" not in email and "@" in (auth.get("User") or ""):
            email = auth["User"].strip()
        if "@" not in email:
            continue
        a = Account()
        a.email = email
        a.display_name = (ident.get("Name") or "").strip()
        label = (ds.get("DisplayName") or "").strip()
        a.label = "" if label.lower() == email.lower() else label
        a.username = (auth.get("User") or "").strip() or email
        a.enabled = True
        notes = []
        method = (auth.get("Method") or "").strip().lower()
        host = (auth.get("Host") or "").strip()
        known = providers.provider_for_email(email)
        if backend in ("imapx", "imap"):
            a.imap_host = host
            a.imap_security = _security(src)
            a.imap_port = _int(auth.get("Port"), 993 if a.imap_security == "ssl" else 143)
        elif backend == "pop":
            notes.append("Evolution fetched this one with POP. DadsFam Mail uses IMAP, which keeps your "
                         "mail on the server; the right server is found when you connect.")
        elif backend == "ews":
            notes.append("Evolution reached this one through Exchange. DadsFam Mail connects to it with IMAP.")
        else:
            notes.append(f"Evolution used “{backend}” for this mailbox; DadsFam Mail will look for its IMAP server.")

        # sending: the identity's transport
        sub = ident_src.get("Mail Submission") or {}
        t_uid = sub.get("TransportUid") or ""
        t_src = sources.get(t_uid) or (src if "Mail Transport" in src else {})
        t_auth = t_src.get("Authentication") or {}
        if (t_src.get("Mail Transport") or {}).get("BackendName", "smtp").lower() == "smtp" and t_auth.get("Host"):
            a.smtp_host = t_auth["Host"].strip()
            a.smtp_security = _security(t_src, "starttls")
            a.smtp_port = _int(t_auth.get("Port"), {"ssl": 465, "starttls": 587}.get(a.smtp_security, 25))
        if known and known.imap:
            a.provider = known.key
            a.save_sent = known.save_sent
            if not a.imap_host:
                a.imap_host, a.imap_port, a.imap_security = known.imap
            if not a.smtp_host:
                a.smtp_host, a.smtp_port, a.smtp_security = known.smtp
        else:
            a.provider = "domain" if a.imap_host else "other"
        a.auth = "password"
        if method in OAUTH_METHODS or (known and known.auth == "oauth-microsoft"):
            hostlow = (host + " " + email).lower()
            if "gmail" in hostlow or "google" in hostlow or (known and known.key == "gmail"):
                a.auth = "oauth-google"
            elif any(x in hostlow for x in ("office365", "outlook", "hotmail", "live.")) or \
                    (known and known.key == "outlook"):
                a.auth = "oauth-microsoft"
        if (sub.get("UseSentFolder") or "").lower() == "false":
            a.save_sent = False
        a.signature, note = read_signature(data_dir, ident.get("SignatureUid"), sources)
        if note:
            notes.append(note)
        found.append(FoundAccount(uid=uid, account=a, enabled=_true(ds.get("Enabled")), notes=notes))
    found.sort(key=lambda f: f.account.email.lower())
    return found


# ---------- rules ----------

OPS = {"contains": "contains", "not contains": "not_contains", "is": "is", "is not": "is_not",
       "starts with": "starts", "not starts with": "not_starts", "ends with": "ends",
       "not ends with": "not_ends", "has-words": "has_words", "not has-words": "not_has_words",
       # Evolution's "sounds like" has no match here; the nearest is "contains"
       "matches soundex": "contains", "not match soundex": "not_contains"}

ADDRESS_PARTS = {"sender": "from", "to": "to", "cc": "to", "senderto": "people"}
HEADER_FIELDS = {"from": "from", "to": "to", "cc": "to", "subject": "subject"}

SKIPPED_PART_WORDS = {
    "bcc": "who was sent a hidden copy (Bcc)", "sent-date": "the date sent", "recv-date": "the date received",
    "label": "a label", "score": "a score", "size": "the message size", "status": "the message's status",
    "follow-up": "a follow-up flag", "follow-up-due-by": "a follow-up date", "notes": "notes",
    "regex": "a regular expression", "pipe": "a program's answer", "junk": "Evolution's junk test",
    "location": "the folder the message is in", "addressbook": "your address book",
    "sexp": "an expression", "mail-free-form-exp": "an expression",
}
SKIPPED_ACTION_WORDS = {
    "label": "set a label", "unset-label": "remove a label", "colour": "colour the message",
    "unset-color": "remove a colour", "score": "set a score", "adj-score": "change a score",
    "learn-junk": "teach the junk filter", "beep": "beep", "play-sound": "play a sound",
    "shell": "run a program", "pipe": "pass the message to a program", "forward": "forward the message",
}


def _values(part):
    """{value name: text or option} for one <part>."""
    out = {}
    for v in part.findall("value"):
        name = v.get("name") or ""
        typ = v.get("type") or ""
        if typ == "option":
            out[name] = v.get("value") or ""
        elif typ == "folder":
            node = v.find("folder")
            uri = (node.get("uri") if node is not None else "") or (node.text if node is not None else "") or ""
            out[name] = uri.strip()
        elif typ == "uid":
            node = v.find("uid")
            out[name] = (node.text or "").strip() if node is not None else ""
        else:
            texts = [(c.text or "") for c in v if c.tag in (typ, "string", "address", "regex", "code")]
            out[name] = texts[0] if texts else (v.text or "")
            out[name + "#all"] = texts
    return out


def folder_from_uri(uri):
    """(evolution account uid, folder path with '/') from folder://UID/INBOX/Sub."""
    if not uri:
        return "", ""
    for scheme in ("folder://", "email://"):
        if uri.startswith(scheme):
            rest = uri[len(scheme):]
            uid, _, path = rest.partition("/")
            return unquote(uid), unquote(path).strip("/")
    return "", unquote(uri).strip("/")


def _fingerprint(rule):
    keep = {k: rule.get(k) for k in ("account", "match", "conditions", "actions")}
    return hashlib.sha1(repr(keep).encode()).hexdigest()


def convert_rule(node, account_map):
    """One Evolution <rule> -> (rule dict or None, [notes]). account_map: Evolution uid -> our account id."""
    title = (node.findtext("title") or "").strip() or "Rule from Evolution"
    notes = []
    rule = {"id": hashlib.sha1(("evo:" + title + ET.tostring(node, encoding="unicode")).encode()).hexdigest()[:10],
            "name": title, "enabled": _true(node.get("enabled")), "account": "",
            "match": "any" if (node.get("grouping") or "all") == "any" else "all",
            "conditions": [], "actions": [], "stop": False, "from": "evolution"}
    if node.get("account-uid"):
        aid = account_map.get(node.get("account-uid"))
        if aid:
            rule["account"] = aid
        else:
            rule["enabled"] = False
            notes.append("It was for a mailbox that isn't in DadsFam Mail, so it's turned off for now.")
    partset = node.find("partset")
    for part in (partset.findall("part") if partset is not None else []):
        name = part.get("name") or ""
        v = _values(part)
        if name in ADDRESS_PARTS:
            op = OPS.get(v.get("sender-type") or v.get("recipient-type") or "contains", "contains")
            words = [w for w in v.get(("sender" if name == "sender" else "recipient") + "#all", []) if w.strip()]
            for w in words or [""]:
                rule["conditions"].append({"field": ADDRESS_PARTS[name], "op": op, "value": w.strip()})
            if (v.get("sender-type") or v.get("recipient-type") or "").endswith("soundex"):
                notes.append("“sounds like” became “contains”.")
        elif name == "subject":
            rule["conditions"].append({"field": "subject", "op": OPS.get(v.get("subject-type") or "contains", "contains"),
                                       "value": (v.get("subject") or "").strip()})
        elif name == "body":
            rule["conditions"].append({"field": "body", "op": OPS.get(v.get("body-type") or "contains", "contains"),
                                       "value": (v.get("word") or "").strip()})
        elif name == "header":
            hname = (v.get("header-field") or "").strip()
            htype = v.get("header-type") or "contains"
            low = hname.lower()
            if htype in ("exists", "not exists"):
                rule["conditions"].append({"field": "header", "header": hname,
                                           "op": "not_contains" if htype == "not exists" else "contains", "value": ""})
            elif low in HEADER_FIELDS:
                rule["conditions"].append({"field": HEADER_FIELDS[low], "op": OPS.get(htype, "contains"),
                                           "value": (v.get("word") or "").strip()})
            else:
                rule["conditions"].append({"field": "header", "header": hname, "op": OPS.get(htype, "contains"),
                                           "value": (v.get("word") or "").strip()})
        elif name == "mlist":
            rule["conditions"].append({"field": "header", "header": "List-Id",
                                       "op": OPS.get(v.get("mlist-type") or "contains", "contains"),
                                       "value": (v.get("mlist") or "").strip()})
        elif name == "attachments":
            mt = v.get("match-type") or "exist"
            if mt == "exist":
                rule["conditions"].append({"field": "attach", "op": "contains", "value": ""})
            elif mt == "not exist":
                rule["conditions"].append({"field": "no_attach", "op": "contains", "value": ""})
            else:
                notes.append("The check for calendar invites in attachments was left out.")
        elif name == "all":
            rule["conditions"].append({"field": "every", "op": "contains", "value": ""})
        elif name == "source":
            src = v.get("source") or ""
            if (v.get("srcmatch-type") or "is") == "is" and account_map.get(src):
                rule["account"] = account_map[src]
            elif (v.get("srcmatch-type") or "is") == "is":
                rule["enabled"] = False
                notes.append("It was for a mailbox that isn't in DadsFam Mail, so it's turned off for now.")
            else:
                notes.append("Its check on which mailbox the mail didn't come to was left out.")
        else:
            notes.append(f"Its check on {SKIPPED_PART_WORDS.get(name, name)} was left out.")
    actionset = node.find("actionset")
    for part in (actionset.findall("part") if actionset is not None else []):
        name = part.get("name") or ""
        v = _values(part)
        if name in ("move-to-folder", "copy-to-folder"):
            uid, path = folder_from_uri(v.get("folder") or "")
            if not path:
                notes.append("A move had no folder, so it was left out.")
                continue
            if uid and uid not in ("local", "vfolder") and not account_map.get(uid):
                notes.append(f"Its folder “{path}” was in a mailbox that wasn't brought over.")
            elif uid == "local":
                notes.append(f"“{path}” was a folder on the computer in Evolution; it is now a folder "
                             "with that name in the mailbox the mail arrives in.")
            rule["actions"].append({"do": "move" if name == "move-to-folder" else "copy", "folder": path})
        elif name == "delete":
            rule["actions"].append({"do": "delete"})
        elif name == "stop":
            rule["stop"] = True
        elif name == "set-status":
            flag = v.get("flag") or ""
            do = {"Seen": "read", "Flagged": "star", "Junk": "junk", "Deleted": "delete"}.get(flag)
            if do:
                rule["actions"].append({"do": do})
            else:
                notes.append("Setting it as “replied” or “draft” was left out.")
        elif name == "unset-status":
            notes.append("Taking a status off the message was left out.")
        else:
            notes.append(f"“{SKIPPED_ACTION_WORDS.get(name, name)}” was left out.")
    # a move and Stop is how Evolution says "and nothing else"; a move alone keeps going
    if not rule["conditions"]:
        return None, notes + ["It had nothing DadsFam Mail can check, so it wasn't brought over."]
    if not rule["actions"]:
        return None, notes + ["It had nothing DadsFam Mail can do, so it wasn't brought over."]
    # keep the order: flags first, then the one action that takes it out of the Inbox
    seen, acts = set(), []
    for a in rule["actions"]:
        key = (a["do"], a.get("folder", ""))
        if key not in seen:
            seen.add(key)
            acts.append(a)
    rule["actions"] = acts
    return R.upgrade(rule), list(dict.fromkeys(notes))


def read_rules(xml_bytes, account_map):
    """[(title, rule or None, notes)] for the incoming and run-now rules, in Evolution's order."""
    if not xml_bytes or b"<!ENTITY" in xml_bytes or b"<!DOCTYPE" in xml_bytes:
        return []
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        return []
    out = []
    for rs in root.iter("ruleset"):
        for node in rs.findall("rule"):
            source = node.get("source") or "incoming"
            title = (node.findtext("title") or "").strip() or "Rule from Evolution"
            if source not in ("incoming", "demand"):
                out.append((title, None, ["It ran on mail you send, which DadsFam Mail rules don't do."]))
                continue
            rule, notes = convert_rule(node, account_map)
            out.append((title, rule, notes))
    return out


# ---------- everything together ----------

@dataclass
class Found:
    config_dir: Path
    data_dir: Path
    accounts: list
    filters: bytes

    def rules(self, account_map):
        return read_rules(self.filters, account_map)

    @property
    def rule_count(self):
        try:
            root = ET.fromstring(self.filters) if self.filters and b"<!ENTITY" not in self.filters else None
        except ET.ParseError:
            return 0
        return len(root.findall(".//rule")) if root is not None else 0


def find(dirs=None):
    """The first Evolution set-up with mailboxes or rules, or None."""
    for cfg, data in dirs or candidate_dirs():
        sources = read_sources(cfg / "sources")
        filters = _read_small(cfg / "mail" / "filters.xml") or b""
        accounts = read_accounts(sources, data) if sources else []
        if accounts or filters:
            return Found(cfg, data, accounts, filters)
    return None


def account_map_for(found, config, chosen):
    """Evolution uid -> DadsFam Mail account id, for mailboxes already here or being brought over."""
    have = {a.email.lower(): a.id for a in config.accounts}
    out = {}
    for fa in found.accounts:
        here = have.get(fa.account.email.lower())
        if here:
            out[fa.uid] = here
        elif fa.uid in chosen:
            out[fa.uid] = fa.account.id
    return out


def merge_rules(existing, new):
    """Add the new rules after yours, skipping any that are already there (so bringing over twice is safe).
    Returns (all rules, how many were added)."""
    existing = list(existing or [])
    seen = {_fingerprint(R.upgrade(r)) for r in existing} | {r.get("id") for r in existing}
    added = 0
    for r in new:
        fp = _fingerprint(r)
        if fp in seen or r["id"] in seen:
            continue
        seen.add(fp)
        seen.add(r["id"])
        existing.append(r)
        added += 1
    return existing, added
