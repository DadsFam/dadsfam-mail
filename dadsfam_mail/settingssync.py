"""Share rules and blocked senders between computers, through the mailboxes themselves.

Each mailbox keeps one small message in a hidden folder called "DadsFam Mail Settings".
It holds the rules for that mailbox, the rules for every mailbox, and the blocked
senders. Any computer where the same mailbox is added reads it, merges it with its
own rules and writes the result back. Nothing goes to any other server.

What is shared: rules and blocked senders only. Never passwords, sign-in tokens,
Shield keys, accounts or other settings.

Safety: what comes back from a mailbox is checked strictly before it is used. Only
the known rule fields, conditions and actions are kept, text is cut to sane lengths,
and a message that isn't ours or doesn't parse is ignored. A rule can never be made
to run on a different mailbox than the one it came from (or "every mailbox").

Every rule carries a "changed" time. When two computers disagree, the newer change
wins. Deleted rules leave a small marker ("rules_deleted") so the delete reaches the
other computers too.
"""
import email
import email.policy
import json
import re
import time
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

from . import rules as R

FOLDER_NAME = "DadsFam Mail Settings"
SUBJECT = "DadsFam Mail settings (rules) - please leave this here"
HEADER = "X-DadsFam-Mail-Settings"
FORMAT = 1

KEEP_DAYS = 180              # how long delete markers are kept
MAX_RULES = 500
MAX_BLOCKED = 5000
MAX_RAW = 2_000_000          # bytes; a settings message bigger than this is ignored
OLD = 1.0                    # "changed" for rules made before 1.5.0: any real change wins

_FIELDS = {f for f, _ in R.FIELDS}
_OPS = {o for o, _ in R.OPS}
_ACTIONS = {a for a, _ in R.ACTIONS}
_ID = re.compile(r"^[0-9A-Za-z_-]{1,40}$")


def now():
    return time.time()


def _num(v, default=OLD):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return default
    if v != v or v < 0 or v > 4_102_444_800:   # NaN, negative or after 2100
        return default
    return v


def _str(v, limit):
    return v[:limit] if isinstance(v, str) else ""


# ---------------------------------------------------------------- local changes

def _content(rule):
    return {k: v for k, v in (rule or {}).items() if k != "changed"}


def stamp_rules(settings, old, new, account_ids, t=None):
    """Called when the rules list is saved on this computer.
    Gives changed rules a new "changed" time and leaves a delete marker for
    deleted ones. Rules of a mailbox that was removed from this computer leave no
    marker, so removing a mailbox here never deletes its rules on other computers."""
    t = t or now()
    old_by = {r.get("id"): r for r in old or () if isinstance(r, dict)}
    out = []
    for r in new or ():
        r = dict(r)
        o = old_by.get(r.get("id"))
        if o is not None and _content(o) == _content(r):
            r["changed"] = o.get("changed", OLD)
        elif o is None and "changed" in r:
            pass                      # came in from a sync, or put back as it was
        else:
            r["changed"] = t
        out.append(r)
    new_ids = {r.get("id") for r in out}
    tombs = dict(settings.get("rules_deleted") or {})
    for rid, o in old_by.items():
        if rid in new_ids or not rid:
            continue
        acc = o.get("account") or ""
        if acc and acc not in account_ids:
            continue
        tombs[rid] = max(t, _num(o.get("changed")) + 0.001)
    # order: stamp when rules that are in both lists changed places
    common = [r.get("id") for r in old or () if r.get("id") in new_ids]
    now_common = [r.get("id") for r in out if r.get("id") in old_by]
    order_ts = settings.get("rules_order_changed") or 0
    if common != now_common:
        order_ts = t
    return out, tombs, order_ts


def stamp_blocked(settings, old, new, t=None):
    t = t or now()
    log = {k: list(v) for k, v in (settings.get("blocked_log") or {}).items()}
    old_set = {R.normalise_block(x) for x in old or ()}
    new_set = {R.normalise_block(x) for x in new or ()}
    for e in new_set - old_set:
        if e:
            log[e] = [t, True]
    for e in old_set - new_set:
        if e:
            log[e] = [t, False]
    return log


# ---------------------------------------------------------------- checking what we read

def clean_rule(r):
    """A rule read from a mailbox, kept only if every part is something we know."""
    if not isinstance(r, dict):
        return None
    rid = r.get("id")
    if not isinstance(rid, str) or not _ID.match(rid):
        return None
    acc = r.get("account", "")
    if acc not in ("", "@self"):
        return None
    conds = []
    for c in (r.get("conditions") or [])[:20]:
        if not isinstance(c, dict):
            return None
        fld, op = c.get("field"), c.get("op", "contains")
        if fld not in _FIELDS or op not in _OPS:
            return None
        cond = {"field": fld, "op": op, "value": _str(c.get("value"), 500)}
        if fld == "header":
            name = _str(c.get("header"), 100).strip()
            if not name or not name.isprintable():
                return None           # 1.7.0 and older lost the name on the way: such a rule can't be trusted
            cond["header"] = name
        conds.append(cond)
    acts = []
    for a in (r.get("actions") or [])[:10]:
        if not isinstance(a, dict) or a.get("do") not in _ACTIONS:
            return None
        x = {"do": a["do"]}
        if a["do"] in ("move", "copy"):
            folder = _str(a.get("folder"), 300).strip()
            if not folder or "\x00" in folder or "\r" in folder or "\n" in folder:
                return None
            x["folder"] = folder
        acts.append(x)
    if not conds or not acts:
        return None
    return {"id": rid, "name": _str(r.get("name"), 200), "enabled": r.get("enabled", True) is True,
            "account": acc, "match": "any" if r.get("match") == "any" else "all",
            "conditions": conds, "actions": acts, "stop": r.get("stop", True) is not False,
            "changed": _num(r.get("changed"))}


def parse_payload(raw):
    """The settings inside a message from the settings folder, checked, or None."""
    if not raw or len(raw) > MAX_RAW:
        return None
    try:
        m = email.message_from_bytes(raw, policy=email.policy.default)
    except Exception:
        return None
    if str(m.get(HEADER) or "").strip() != str(FORMAT):
        return None
    if m.get_all("Received"):
        # DadsFam Mail puts this message in the folder itself; a mail server stamps every message it
        # delivers. So one with a stamp was mailed in by somebody, maybe a stranger: never trust it.
        return None
    data = None
    for part in m.walk():
        if part.get_content_type() == "application/json":
            try:
                data = json.loads(part.get_payload(decode=True).decode("utf-8"))
            except Exception:
                return None
            break
    if not isinstance(data, dict) or data.get("app") != "DadsFam Mail" or data.get("format") != FORMAT:
        return None
    out = {"rules": [], "deleted": {}, "moved": {}, "blocked": {}, "order": [],
           "order_changed": _num(data.get("order_changed"), 0)}
    seen = set()
    for r in (data.get("rules") or [])[:MAX_RULES]:
        c = clean_rule(r)
        if c and c["id"] not in seen:
            seen.add(c["id"])
            out["rules"].append(c)
    for key in ("deleted", "moved"):
        d = data.get(key) or {}
        if isinstance(d, dict):
            for rid, ts in list(d.items())[:MAX_RULES * 4]:
                if isinstance(rid, str) and _ID.match(rid):
                    out[key][rid] = _num(ts)
    for item in (data.get("blocked") or [])[:MAX_BLOCKED]:
        if not (isinstance(item, list) and len(item) == 3):
            continue
        addr = R.normalise_block(_str(item[0], 254))
        if not addr or ("@" not in addr and "." not in addr) or any(ch in addr for ch in " \r\n\t,;<>\"'"):
            continue
        out["blocked"][addr] = [_num(item[1]), item[2] is True]
    order = data.get("order") or []
    if isinstance(order, list):
        out["order"] = [x for x in order[:MAX_RULES] if isinstance(x, str) and x in seen]
    return out


# ---------------------------------------------------------------- merging

def _signature(r):
    return json.dumps([r.get("account") or "", r.get("match"),
                       sorted(json.dumps(c, sort_keys=True).lower() for c in r.get("conditions") or []),
                       sorted(json.dumps(a, sort_keys=True).lower() for a in r.get("actions") or [])],
                      sort_keys=True)


def merge(settings, account_id, remotes, account_ids, t=None):
    """Merge what one mailbox holds into this computer's rules and blocked senders.

    settings: this computer's settings (read only here).
    account_id: this computer's id for the mailbox the payloads came from.
    remotes: parsed payloads (a mailbox can briefly hold more than one).
    Returns a dict of the settings to save (empty when nothing changed here)."""
    t = t or now()
    rules = [dict(r) for r in R.upgrade_all(settings.get("rules") or [])]
    for r in rules:
        r.setdefault("changed", OLD)
    tombs = {k: _num(v) for k, v in (settings.get("rules_deleted") or {}).items()}
    order_ts = _num(settings.get("rules_order_changed"), 0)
    blocked = list(settings.get("blocked_senders") or [])
    log = {k: list(v) for k, v in (settings.get("blocked_log") or {}).items()}
    before = json.dumps([rules, tombs, order_ts, blocked, log], sort_keys=True)

    def mine(r):
        return (r.get("account") or "") in ("", account_id)

    for p in remotes:
        for rid, ts in p["deleted"].items():
            if ts > tombs.get(rid, 0):
                tombs[rid] = ts
        rules = [r for r in rules if not (r["id"] in tombs and tombs[r["id"]] > _num(r.get("changed")))]
        for rid, ts in p["moved"].items():
            rules = [r for r in rules if not (r["id"] == rid and r.get("account") == account_id
                                              and _num(r.get("changed")) < ts)]
        by_id = {r["id"]: i for i, r in enumerate(rules)}
        for rr in p["rules"]:
            r = dict(rr)
            r["account"] = account_id if r["account"] == "@self" else ""
            if tombs.get(r["id"], 0) >= r["changed"]:
                continue
            i = by_id.get(r["id"])
            if i is not None:
                if r["changed"] > _num(rules[i].get("changed")):
                    rules[i] = r
                continue
            sig = _signature(r)
            dup = next((j for j, x in enumerate(rules) if _signature(x) == sig), None)
            if dup is not None:
                # the same rule was made by hand on two computers: keep one
                d = rules[dup]
                loser, winner = (d, r) if r["id"] < d["id"] else (r, d)
                tombs[loser["id"]] = max(t, _num(loser.get("changed")) + 0.001)
                if winner is r:
                    rules[dup] = r
                by_id = {x["id"]: n for n, x in enumerate(rules)}
                continue
            rules.append(r)
            by_id[r["id"]] = len(rules) - 1
        if p["order_changed"] > order_ts and p["order"]:
            order_ts = p["order_changed"]
            want = [x for x in p["order"] if x in by_id]
            slots = sorted(by_id[x] for x in want)
            placed = [rules[by_id[x]] for x in want]
            for s, r in zip(slots, placed):
                rules[s] = r
        for addr, (ts, present) in p["blocked"].items():
            cur = log.get(addr)
            if cur is None and addr in {R.normalise_block(b) for b in blocked}:
                cur = [OLD, True]
            if cur is None or ts > _num(cur[0]):
                log[addr] = [ts, present]
    # the blocked list follows the log
    have = [b for b in blocked if log.get(R.normalise_block(b), [0, True])[1]]
    have_set = {R.normalise_block(b) for b in have}
    for addr, (ts, present) in log.items():
        if present and addr not in have_set:
            have.append(addr)
            have_set.add(addr)
    blocked = have
    tombs = {k: v for k, v in tombs.items() if v > t - KEEP_DAYS * 86400}
    log = {k: v for k, v in log.items() if v[1] or _num(v[0]) > t - KEEP_DAYS * 86400}
    after = json.dumps([rules, tombs, order_ts, blocked, log], sort_keys=True)
    if after == before:
        return {}
    return {"rules": rules, "rules_deleted": tombs, "rules_order_changed": order_ts,
            "blocked_senders": blocked, "blocked_log": log}


def payload_for(settings, account_id, remotes=(), t=None):
    """What this mailbox should hold, from this computer's settings."""
    t = t or now()
    rules = R.upgrade_all(settings.get("rules") or [])
    out_rules, order, other = [], [], {}
    for r in rules:
        c = clean_rule(dict(r, account="@self" if r.get("account") == account_id else
                            ("" if not r.get("account") else "@other")))
        if r.get("account") and r.get("account") != account_id:
            other[r.get("id")] = _num(r.get("changed"))
            continue
        if c:
            c["changed"] = _num(r.get("changed"))
            out_rules.append(c)
            order.append(c["id"])
    ids = set(order)
    moved = {}
    for p in remotes:
        for rid, ts in p["moved"].items():
            if rid not in ids and ts > t - KEEP_DAYS * 86400:
                moved[rid] = max(ts, moved.get(rid, 0))
        for rr in p["rules"]:
            if rr["id"] not in ids and rr["id"] in other and other[rr["id"]] > rr["changed"]:
                moved[rr["id"]] = other[rr["id"]]
    tombs = {k: _num(v) for k, v in (settings.get("rules_deleted") or {}).items()
             if _num(v) > t - KEEP_DAYS * 86400 and k not in ids}
    log = dict(settings.get("blocked_log") or {})
    blocked = []
    seen = set()
    for b in settings.get("blocked_senders") or []:
        e = R.normalise_block(b)
        if e and e not in seen:
            seen.add(e)
            ts = log.get(e, [OLD, True])[0]
            blocked.append([e, _num(ts), True])
    for e, (ts, present) in log.items():
        if not present and e not in seen and _num(ts) > t - KEEP_DAYS * 86400:
            blocked.append([e, _num(ts), False])
    blocked.sort()
    return {"format": FORMAT, "app": "DadsFam Mail",
            "rules": out_rules[:MAX_RULES], "order": order[:MAX_RULES],
            "order_changed": _num(settings.get("rules_order_changed"), 0),
            "deleted": dict(sorted(tombs.items())), "moved": dict(sorted(moved.items())),
            "blocked": blocked[:MAX_BLOCKED]}


def visible(settings):
    """The part of the settings a person can see: the rules and blocked senders."""
    return json.dumps([[_content(r) for r in settings.get("rules") or []],
                       sorted(R.normalise_block(b) for b in settings.get("blocked_senders") or [])],
                      sort_keys=True)


def same(payload, parsed):
    """True when the mailbox already holds exactly this (so nothing is written)."""
    if parsed is None:
        return False
    mine = parse_payload(build_message(payload, "me@localhost"))
    return mine is not None and json.dumps(mine, sort_keys=True) == json.dumps(parsed, sort_keys=True)


def build_message(payload, address):
    m = EmailMessage()
    m["From"] = f"DadsFam Mail <{address}>"
    m["To"] = address
    m["Subject"] = SUBJECT
    m["Date"] = formatdate(localtime=True)
    m["Message-ID"] = make_msgid(domain="dadsfam-mail.local")
    m[HEADER] = str(FORMAT)
    m.set_content(
        "DadsFam Mail keeps your mail rules and blocked senders here, so every computer\n"
        "where you add this mailbox gets the same rules.\n\n"
        "Please leave this message and its folder alone. If you delete it, DadsFam Mail\n"
        "simply writes it again from your computer's rules.\n")
    m.add_attachment(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8"),
                     maintype="application", subtype="json", filename="dadsfam-mail-settings.json")
    return bytes(m)
