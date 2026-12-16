"""Who looks after a domain's mail. So "you@yourshop.co.za" finds out by itself that it lives at Google or Microsoft."""
import random
import socket
import struct
import sys

KNOWN = (("gmail", ("google.com", "googlemail.com", "psmtp.com")), ("outlook", ("protection.outlook.com", "olc.protection.outlook.com", "mx.microsoft")),
         ("yahoo", ("yahoodns.net",)), ("icloud", ("mail.icloud.com",)))


def provider(domain):
    """The key of a provider in providers.py, or "" """
    try:
        hosts = mail_hosts(domain)
    except (OSError, ValueError, struct.error, IndexError, UnicodeError) as e:
        print("mail host lookup:", type(e).__name__)
        return ""
    for h in hosts:
        for key, ends in KNOWN:
            if any(h == e or h.endswith("." + e) for e in ends):
                return key
    return ""


def mail_hosts(domain, timeout=3.0):
    """The names of the servers that take mail for this domain, the first choice first."""
    name = domain.strip().strip(".").encode("idna").decode()
    if not name or len(name) > 250:
        return []
    found = _windows(name) if sys.platform == "win32" else _ask(name, timeout)
    return [h.lower().rstrip(".") for _n, h in sorted(found)]


def _servers():
    out = []
    try:
        with open("/etc/resolv.conf", encoding="ascii", errors="replace") as f:
            for line in f:
                p = line.split()
                if len(p) > 1 and p[0] == "nameserver":
                    out.append(p[1].split("%")[0])
    except OSError:
        pass
    return out[:3]


def _ask(name, timeout):
    number = random.randrange(1 << 16)
    ask = struct.pack(">HHHHHH", number, 0x0100, 1, 0, 0, 0) + b"".join(bytes([len(p)]) + p.encode() for p in name.split(".")) + b"\0" + struct.pack(">HH", 15, 1)
    for server in _servers():
        with socket.socket(socket.AF_INET6 if ":" in server else socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(timeout)
            try:
                s.connect((server, 53))
                s.send(ask)
                data = s.recv(4096)
            except OSError:
                continue
        if len(data) > 12 and struct.unpack(">H", data[:2])[0] == number:
            return _read(data)
    return []


def _name(data, at):
    """A name in a DNS answer, and where the next thing starts. Names may point back to an earlier one."""
    parts, end, jumps = [], None, 0
    while True:
        n = data[at]
        if n & 0xC0 == 0xC0:
            end = end or at + 2
            at = struct.unpack(">H", data[at:at + 2])[0] & 0x3FFF
            jumps += 1
            if jumps > 20:
                raise ValueError("a name that never ends")
        elif n == 0:
            return ".".join(parts), end or at + 1
        else:
            parts.append(data[at + 1:at + 1 + n].decode("ascii", "replace"))
            at += 1 + n


def _read(data):
    _id, _flags, asked, answers = struct.unpack(">HHHH", data[:8])
    at, out = 12, []
    for _ in range(asked):
        at = _name(data, at)[1] + 4
    for _ in range(min(answers, 60)):
        at = _name(data, at)[1]
        kind, _cls, _ttl, size = struct.unpack(">HHIH", data[at:at + 10])
        at += 10
        if kind == 15:
            out.append((struct.unpack(">H", data[at:at + 2])[0], _name(data, at + 2)[0]))
        at += size
    return out


def _windows(name):
    import ctypes
    from ctypes import wintypes

    class Record(ctypes.Structure):
        pass
    Record._fields_ = [("next", ctypes.POINTER(Record)), ("name", wintypes.LPWSTR), ("kind", wintypes.WORD), ("size", wintypes.WORD),
                       ("flags", wintypes.DWORD), ("ttl", wintypes.DWORD), ("reserved", wintypes.DWORD),
                       ("host", wintypes.LPWSTR), ("first", wintypes.WORD), ("pad", wintypes.WORD)]
    api = ctypes.windll.dnsapi
    api.DnsQuery_W.argtypes = [wintypes.LPCWSTR, wintypes.WORD, wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(ctypes.POINTER(Record)), ctypes.c_void_p]
    api.DnsQuery_W.restype = ctypes.c_long
    api.DnsFree.argtypes = [ctypes.c_void_p, ctypes.c_int]
    api.DnsFree.restype = None
    first, out = ctypes.POINTER(Record)(), []
    if api.DnsQuery_W(name, 15, 0, None, ctypes.byref(first), None) != 0 or not first:
        return []
    try:
        r = first
        while r and len(out) < 60:
            if r.contents.kind == 15 and r.contents.host:
                out.append((r.contents.first, r.contents.host))
            r = r.contents.next
    finally:
        api.DnsFree(first, 1)
    return out
