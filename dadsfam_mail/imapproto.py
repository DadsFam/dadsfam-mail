"""Small helpers for imaplib: response parsing and quoting."""
import re

from . import utf7


def quote(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def quote_mailbox(path: str) -> str:
    return quote(utf7.encode(path))


_LIT = re.compile(rb"\{(\d+)\}$")
_MSG_START = re.compile(rb"^\d+ \(")


class Literal(bytes):
    pass


def _tokenize(chunks):
    """chunks: list of bytes / Literal. Yields tokens: '(' ')' bytes atoms,
    str for quoted strings, Literal for literals, None for NIL."""
    for chunk in chunks:
        if isinstance(chunk, Literal):
            yield chunk
            continue
        i, n = 0, len(chunk)
        while i < n:
            c = chunk[i:i + 1]
            if c in (b" ", b"\r", b"\n", b"\t"):
                i += 1
            elif c == b"(":
                yield "("
                i += 1
            elif c == b")":
                yield ")"
                i += 1
            elif c == b'"':
                j, buf = i + 1, bytearray()
                while j < n and chunk[j:j + 1] != b'"':
                    if chunk[j:j + 1] == b"\\" and j + 1 < n:
                        j += 1
                    buf += chunk[j:j + 1]
                    j += 1
                yield bytes(buf).decode("utf-8", "replace")
                i = j + 1
            else:
                j, depth = i, 0
                while j < n:
                    cj = chunk[j:j + 1]
                    if cj == b"[":
                        depth += 1
                    elif cj == b"]":
                        depth -= 1
                    elif depth == 0 and cj in (b" ", b"(", b")", b"\r", b"\n"):
                        break
                    j += 1
                atom = chunk[i:j]
                yield None if atom.upper() == b"NIL" else atom
                i = j


def _parse(tokens):
    stack = [[]]
    for t in tokens:
        if t == "(":
            stack.append([])
        elif t == ")":
            if len(stack) > 1:
                done = stack.pop()
                stack[-1].append(done)
        else:
            stack[-1].append(t)
    while len(stack) > 1:
        done = stack.pop()
        stack[-1].append(done)
    return stack[0]


def parse_fetch(data):
    """Turn imaplib's FETCH data into a list of dicts {KEY: value}.

    Keys are upper-case strings like 'UID', 'FLAGS', 'BODY[]',
    'BODY[HEADER.FIELDS (FROM)]', 'BODY[TEXT]<0>'."""
    messages, current = [], None
    for item in data or []:
        if item is None:
            continue
        if isinstance(item, tuple):
            meta, lit = item[0], item[1]
            if _MSG_START.match(meta):
                current = []
                messages.append(current)
            if current is None:
                continue
            m = _LIT.search(meta)
            current.append(meta[:m.start()] if m else meta)
            current.append(Literal(lit))
        else:
            if _MSG_START.match(item):
                current = []
                messages.append(current)
            if current is not None:
                current.append(item)
    out = []
    for chunks in messages:
        parsed = _parse(_tokenize(chunks))
        # parsed == [b'seq', [k, v, k, v...]]
        if len(parsed) < 2 or not isinstance(parsed[1], list):
            continue
        items = parsed[1]
        d = {}
        for k, v in zip(items[0::2], items[1::2]):
            key = k.decode("ascii", "replace").upper() if isinstance(k, bytes) else str(k).upper()
            d[key] = v
        out.append(d)
    return out


def body_key(d, prefix):
    """Find a key starting with prefix (e.g. 'BODY[HEADER') in a fetch dict."""
    for k, v in d.items():
        if k.startswith(prefix):
            return v
    return None


def as_bytes(v):
    if v is None:
        return b""
    if isinstance(v, str):
        return v.encode()
    if isinstance(v, bytes):
        return bytes(v)
    return b""


def flags_of(d):
    f = d.get("FLAGS") or []
    return {x.decode() if isinstance(x, bytes) else str(x) for x in f}


_LIST_RE = re.compile(rb'^\((?P<flags>[^)]*)\)\s+(?P<delim>"(?:[^"\\]|\\.)*"|NIL)\s*(?P<rest>.*)$', re.I)


def parse_list(data):
    """Parse LIST responses into (flags:set, delim:str|None, raw_name:str)."""
    out = []
    i = 0
    items = list(data or [])
    while i < len(items):
        item = items[i]
        i += 1
        if item is None:
            continue
        if isinstance(item, tuple):
            line, name = item[0], item[1].decode("utf-8", "replace")
        else:
            line, name = item, None
        m = _LIST_RE.match(line)
        if not m:
            continue
        flags = {f.decode().lower() for f in m.group("flags").split()}
        d = m.group("delim")
        delim = None if d.upper() == b"NIL" else d[1:-1].replace(b"\\\\", b"\\").decode()
        if name is None:
            rest = m.group("rest").strip()
            if rest.startswith(b'"'):
                name = next(t for t in _tokenize([rest]) if isinstance(t, str))
            else:
                name = rest.decode("utf-8", "replace")
        out.append((flags, delim, name))
    return out
