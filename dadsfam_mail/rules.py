"""Mail rules and blocked senders, Outlook/Gmail style.

A rule is a small dict kept in the settings:
    {"id": "...", "name": "Invoices", "enabled": True,
     "account": "" (every mailbox) or an account id,
     "match": "all" | "any",
     "conditions": [{"field": "from", "op": "contains", "value": "invoice"}, ...],
     "actions": [{"do": "move", "folder": "Invoices"}, {"do": "read"}],
     "stop": True}            (don't run later rules on a message this rule matched)

Rules run on every new message that arrives in an Inbox, in every mailbox, and on
demand ("Run on my Inbox now"). Rules made by DadsFam Mail 1.1 (one field, one
action) are upgraded on the fly by upgrade().
"""
import re
import uuid

FIELDS = [
    ("from", "The sender"),
    ("from_domain", "The sender's company (after the @)"),
    ("to", "Who it was sent to"),
    ("subject", "The subject"),
    ("body", "The words in the message"),
    ("any", "Sender, subject or words"),
    ("people", "Sender, or who it was sent to"),
    ("attach", "There's a file with it"),
    ("no_attach", "There's no file with it"),
    ("only_me", "It was sent only to me"),
    ("every", "It's any message at all"),
    ("header", "A hidden header line"),
]
# fields that need no words
FLAG_FIELDS = {"attach", "no_attach", "only_me", "every"}

OPS = [
    ("contains", "contains"),
    ("not_contains", "doesn't contain"),
    ("is", "is exactly"),
    ("starts", "starts with"),
    ("ends", "ends with"),
    ("is_not", "isn't"),
    ("not_starts", "doesn't start with"),
    ("not_ends", "doesn't end with"),
    ("has_words", "has all these words"),
    ("not_has_words", "doesn't have these words"),
]
# the first five are the everyday ones; the rest came with rules brought over from Evolution
NEGATIVE_OPS = {"not_contains", "is_not", "not_starts", "not_ends", "not_has_words"}

ACTIONS = [
    ("move", "Move it to a folder"),
    ("copy", "Put a copy in a folder"),
    ("read", "Mark it as read"),
    ("star", "Give it a star"),
    ("archive", "Archive it"),
    ("junk", "Move it to Junk"),
    ("delete", "Delete it"),
]
LEAVES_INBOX = {"move", "archive", "junk", "delete"}


def new_rule():
    return {"id": uuid.uuid4().hex[:10], "name": "", "enabled": True, "account": "",
            "match": "all", "conditions": [{"field": "from", "op": "contains", "value": ""}],
            "actions": [{"do": "move", "folder": ""}], "stop": True}


def upgrade(rule):
    """Return the rule in the new shape (1.1 rules had one field and one action)."""
    r = dict(rule or {})
    if "conditions" not in r or "contains" in r:
        fld = r.pop("field", "from") or "from"
        r["conditions"] = [{"field": fld, "op": "contains", "value": r.pop("contains", "") or ""}]
    if "actions" not in r or "action" in r:
        act = r.pop("action", "move") or "move"
        a = {"do": act}
        if act == "move":
            a["folder"] = r.get("folder") or ""
        r["actions"] = [a]
    r.pop("folder", None)
    r.pop("field", None)
    r.pop("contains", None)
    r.pop("action", None)
    r.setdefault("id", uuid.uuid4().hex[:10])
    r.setdefault("name", "")
    r.setdefault("enabled", True)
    r.setdefault("account", "")
    r.setdefault("match", "all")
    r.setdefault("stop", True)
    return r


def upgrade_all(rules):
    return [upgrade(r) for r in rules or ()]


def _uses(rules, fields):
    for r in rules or ():
        r = upgrade(r)
        if r.get("enabled", True) and any(c.get("field") in fields for c in r["conditions"]):
            return True
    return False


def needs_body(rules):
    """Some rule looks at the text of the message."""
    return _uses(rules, ("body", "any"))


def needs_headers(rules):
    """Some rule looks at a header line the message list doesn't keep."""
    return _uses(rules, ("header",))


def _domain(addr):
    return (addr or "").rsplit("@", 1)[-1].lower() if "@" in (addr or "") else ""


def _text(row, fld):
    if fld == "from":
        return f"{row.get('from_name') or ''} {row.get('from_addr') or ''}"
    if fld == "from_domain":
        return _domain(row.get("from_addr"))
    if fld == "to":
        return f"{row.get('to_addrs') or ''} {row.get('cc_addrs') or ''}"
    if fld == "subject":
        return row.get("subject") or ""
    if fld == "body":
        return row.get("_body") or row.get("snippet") or ""
    if fld == "people":
        return " ".join(str(row.get(k) or "") for k in ("from_name", "from_addr", "to_addrs", "cc_addrs"))
    return " ".join(str(row.get(k) or "") for k in
                    ("from_name", "from_addr", "to_addrs", "subject")) + " " + \
        (row.get("_body") or row.get("snippet") or "")


_ADDR = re.compile(r"[\w.+'-]+@[\w-]+(?:\.[\w-]+)+")


def _only_me(row, me):
    found = {a.lower() for a in _ADDR.findall(f"{row.get('to_addrs') or ''} {row.get('cc_addrs') or ''}")}
    return bool(me) and found == {me.lower()}


def _header_values(row, name):
    """Every value of one header line of the message (the headers come with the message text)."""
    name = (name or "").strip().lower().rstrip(":")
    heads = row.get("_headers")
    if not name or not heads:
        return []
    return [str(v) for k, v in heads if k.lower() == name]


def _positive(op):
    return {"not_contains": "contains", "is_not": "is", "not_starts": "starts",
            "not_ends": "ends", "not_has_words": "has_words"}.get(op, op)


def _test(op, needle, hay, row, fld):
    """The positive form of an op (contains, is, starts, ends, has_words)."""
    if fld == "from_domain":
        needle = needle.lstrip("@")
        if op == "contains":
            return needle in hay
        if op == "starts":
            return hay.startswith(needle)
        if op == "has_words":
            return all(w.lstrip("@") in hay for w in needle.split())
        return hay == needle or hay.endswith("." + needle)
    if op == "has_words":
        return all(w in hay for w in needle.split())
    if op == "is":
        if fld == "from":
            return needle == (row.get("from_addr") or "").lower() or needle == (row.get("from_name") or "").lower()
        if fld in ("to", "people"):
            return needle in {a.lower() for a in _ADDR.findall(hay)} or hay.strip() == needle
        return hay.strip() == needle
    if op == "starts":
        if fld == "from":
            return (row.get("from_addr") or "").lower().startswith(needle) or \
                (row.get("from_name") or "").lower().startswith(needle)
        if fld in ("to", "people"):
            return any(a.lower().startswith(needle) for a in _ADDR.findall(hay)) or hay.strip().startswith(needle)
        return hay.strip().startswith(needle)
    if op == "ends":
        if fld == "from":
            return (row.get("from_addr") or "").lower().endswith(needle)
        if fld in ("to", "people"):
            return any(a.lower().endswith(needle) for a in _ADDR.findall(hay)) or hay.strip().endswith(needle)
        return hay.strip().endswith(needle)
    return needle in hay


def condition_true(cond, row, me=""):
    fld = cond.get("field", "from")
    if fld == "every":
        return True
    if fld == "attach":
        return bool(row.get("attach"))
    if fld == "no_attach":
        return not row.get("attach")
    if fld == "only_me":
        return _only_me(row, me)
    needle = (cond.get("value") or "").strip().lower()
    op = cond.get("op", "contains")
    # "doesn't contain" is only true about something we could read. A message whose text or headers
    # didn't arrive must never be moved or deleted because of what isn't known about it.
    if fld == "header" and (not (cond.get("header") or "").strip() or row.get("_headers") is None):
        return False
    if fld in ("body", "any") and op in NEGATIVE_OPS and row.get("_body") is None:
        return False
    if fld == "header":
        values = _header_values(row, cond.get("header"))
        if not needle:      # "the header is there"
            return bool(values) != (op in NEGATIVE_OPS)
        hit = any(_test(_positive(op), needle, v.lower(), row, fld) for v in values)
        return not hit if op in NEGATIVE_OPS else hit
    if not needle:
        return False
    hay = _text(row, fld).lower()
    hit = _test(_positive(op), needle, hay, row, fld)
    return not hit if op in NEGATIVE_OPS else hit


def matches(rule, row, account_id, me=""):
    rule = upgrade(rule)
    if not rule.get("enabled", True):
        return False
    if rule.get("account") and rule["account"] != account_id:
        return False
    conds = [c for c in rule["conditions"] if c.get("field") in FLAG_FIELDS or (c.get("value") or "").strip()
             or (c.get("field") == "header" and (c.get("header") or "").strip())]
    if not conds:
        return False
    results = (condition_true(c, row, me) for c in conds)
    return any(results) if rule.get("match") == "any" else all(results)


def normalise_block(entry):
    e = (entry or "").strip().lower()
    if e.startswith("*@"):
        e = e[1:]
    return e


def is_blocked(addr, blocked):
    a = (addr or "").strip().lower()
    if not a:
        return False
    for b in blocked or ():
        b = normalise_block(b)
        if not b:
            continue
        if b.startswith("@"):
            if a.endswith(b) or a.endswith("." + b[1:]):
                return True
        elif "@" not in b:
            if a.endswith("@" + b) or a.endswith("." + b):
                return True
        elif a == b:
            return True
    return False


def plan(rows, account_id, rules, blocked, me=""):
    """Decide what happens to each row. Returns {uid: [actions]} where an action is
    ("move", folder) / ("archive",) / ("junk",) / ("delete",) / ("read",) / ("star",).
    At most one action that takes the message out of the Inbox is kept, and it comes last."""
    out = {}
    rules = upgrade_all(rules)
    for row in rows:
        acts = []
        if is_blocked(row.get("from_addr"), blocked):
            acts.append(("junk",))
        else:
            for rule in rules:
                if not matches(rule, row, account_id, me):
                    continue
                leaves = False
                for a in rule["actions"]:
                    do = a.get("do")
                    if do == "move" and (a.get("folder") or "").strip():
                        acts.append(("move", a["folder"].strip()))
                        leaves = True
                    elif do == "copy" and (a.get("folder") or "").strip():
                        acts.append(("copy", a["folder"].strip()))
                    elif do in ("archive", "junk", "delete"):
                        acts.append((do,))
                        leaves = True
                    elif do in ("read", "star"):
                        acts.append((do,))
                if rule.get("stop", True) and leaves:
                    break
        if acts:
            flags = [x for x in acts if x[0] in ("read", "star", "copy")]
            moves = [x for x in acts if x[0] not in ("read", "star", "copy")]
            out[row["uid"]] = list(dict.fromkeys(flags)) + moves[:1]
    return out


def describe(rule, folder_label=None, account_title=None):
    """One plain line: “If the sender contains bank and it has an attachment: move to Bank, mark as read”."""
    r = upgrade(rule)
    fl = dict(FIELDS)
    parts = []
    for c in r["conditions"]:
        f = c.get("field", "from")
        if f == "attach":
            parts.append("there's a file with it")
        elif f == "no_attach":
            parts.append("there's no file with it")
        elif f == "every":
            parts.append("any message arrives")
        elif f == "header" and not (c.get("value") or "").strip():
            there = "isn't there" if c.get("op") in NEGATIVE_OPS else "is there"
            parts.append(f"the {c.get('header') or 'header'} line {there}")
        elif f == "header":
            parts.append(f"the {c.get('header') or 'header'} line {dict(OPS).get(c.get('op', 'contains'), 'contains')} “{c.get('value', '')}”")
        elif f == "only_me":
            parts.append("it was sent only to me")
        else:
            name = {"from": "the sender", "from_domain": "the sender's company", "to": "who it was sent to",
                    "subject": "the subject", "body": "the message", "any": "the mail",
                    "people": "the sender or who it was sent to"}.get(f, fl.get(f, f).lower())
            parts.append(f"{name} {dict(OPS).get(c.get('op', 'contains'), 'contains')} “{c.get('value', '')}”")
    joiner = " or " if r.get("match") == "any" else " and "
    acts = []
    for a in r["actions"]:
        do = a.get("do")
        if do in ("move", "copy"):
            f = a.get("folder") or ""
            f = folder_label(f) if folder_label else f
            acts.append(f"move it to {f}" if do == "move" else f"put a copy in {f}")
        else:
            acts.append(dict(ACTIONS).get(do, do).lower())
    where = f" (in {account_title})" if account_title else ""
    return f"If {joiner.join(parts) or 'nothing set'}{where}: {', '.join(acts) or 'do nothing'}"
