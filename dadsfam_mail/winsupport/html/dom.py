"""Reads HTML into a tree, the way browsers do it, so broken mail still looks as its sender saw it.

It follows the HTML standard where it matters for mail: end tags that were left out, text that stands
loose inside a table, bold that is never closed. Word's and Outlook's private parts (conditional
comments, <xml> blocks) are left out. Everything has a limit, because anyone can send you a mail.
"""
import html as _html
import re
import time

MAX_SOURCE = 30_000_000        # characters of HTML that are read; some mails carry their pictures inside it
MAX_TEXT = 500_000             # characters of text in it, about 200 printed pages
MAX_NODES = 40_000             # elements and pieces of text
MAX_DEPTH = 220                # elements inside each other
MAX_SECONDS = 4.0

VOID = frozenset("area base basefont bgsound br col embed frame hr img input keygen link meta param source "
                 "track wbr".split())
RAW = frozenset("script style textarea title xmp iframe noembed noframes".split())
# never shown, and nothing inside them either
HIDDEN = frozenset("script style title template iframe noembed noframes frameset head embed applet svg "
                   "math canvas map datalist xml audio param source track area link meta base col colgroup "
                   "bgsound frame dialog rp".split())
FORMATTING = frozenset("a b big code em font i nobr s small strike strong tt u".split())
CLOSES_P = frozenset("address article aside blockquote center details dialog dir div dl fieldset figcaption figure "
                     "footer header hgroup main menu nav ol p search section summary ul h1 h2 h3 h4 h5 h6 pre "
                     "listing form table hr xmp".split())
HEADS = frozenset("h1 h2 h3 h4 h5 h6".split())
TABLE_PARTS = frozenset("table tbody thead tfoot tr".split())
CELLS = frozenset(("td", "th"))
SCOPE = frozenset("applet caption html table td th marquee object template".split())
SPECIAL = frozenset("address applet area article aside base basefont bgsound blockquote body br button caption center "
                    "col colgroup dd details dir div dl dt embed fieldset figcaption figure footer form frame "
                    "frameset h1 h2 h3 h4 h5 h6 head header hgroup hr html iframe img input keygen li link listing "
                    "main marquee menu meta nav noembed noframes noscript object ol p param plaintext pre script "
                    "search section select source style summary table tbody td template textarea tfoot th thead "
                    "title tr track ul wbr xmp".split())
IMPLIED = frozenset("dd dt li optgroup option p rb rp rt rtc".split())
MARK = None                    # in the list of open looks: "a table cell starts here"

_NAME = re.compile(r"[a-zA-Z][^\s/>]*")
_ATTR = re.compile(r"""[\s/]*([^\s/>=]+|=[^\s/>=]*)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]*)))?""")
_TAG_END = re.compile(r"[\s/]*>")
_RAW_END = {t: re.compile(rf"</{t}(?=[\s/>])", re.I) for t in RAW}
_COMMENT_END = re.compile(r"--!?>")
_SPACE = re.compile(r"[ \t\r\n\f]+")
_ENTITY = re.compile(r"&(#[0-9]{1,8};?|#[xX][0-9a-fA-F]{1,7};?|[a-zA-Z][a-zA-Z0-9]{1,40};?)(=?)")


class Node:
    """One element. kids holds Nodes and plain strings (text)."""
    __slots__ = ("tag", "attrs", "kids", "up", "classes", "style", "elems", "kinds", "place", "nth", "on")

    def __init__(self, tag, attrs):
        self.tag = tag
        self.attrs = attrs
        self.kids = []
        self.up = None
        self.classes = None
        self.style = None
        self.elems = self.kinds = None  # its elements, counted for :nth-child and the like
        self.place = self.nth = 0
        # a tick box that is ticked, or <details> that are open
        self.on = (tag == "input" and "checked" in attrs) or (tag == "details" and "open" in attrs)

    def text(self):
        out, todo = [], [self]
        while todo:
            n = todo.pop()
            if isinstance(n, str):
                out.append(n)
            else:
                todo.extend(reversed(n.kids))
        return "".join(out)

    def __repr__(self):
        return f"<{self.tag} {self.attrs}>"


_LONG_NUMBER = re.compile(r"&#\d{9,}+;?")


def unescape(text):
    """&amp; and friends. Python refuses numbers of thousands of digits, and they are no letter anyway."""
    if "&" not in text:
        return text
    return _html.unescape(_LONG_NUMBER.sub("\ufffd", text))


def _attr_entity(m):
    body, eq = m.group(1), m.group(2)
    if body[-1] != ";" and body[0] != "#":
        # "?a=1&copy=2" is an address, not a copyright sign
        if eq or ("&" + body) == _html.unescape("&" + body) or not _whole_name(body):
            return m.group(0)
    return _html.unescape("&" + body) + eq


def _whole_name(name):
    from html.entities import html5
    return name in html5


def attr_text(value):
    return _ENTITY.sub(_attr_entity, value) if "&" in value else value


class Document:
    """What the parser hands over: the body and the style sheets in the order they came."""

    def __init__(self):
        self.top = Node("html", {})
        self.body = Node("body", {})
        self.body.up = self.top
        self.top.kids.append(self.body)
        self.sheets = []
        self.cut = False            # the mail was too big or too odd to read to the end
        self.count = 0
        self._ticks = None

    def ticks(self):
        """{id: tick box}, for the labels that belong to them."""
        if self._ticks is None:
            self._ticks, todo = {}, [self.body]
            while todo:
                for k in todo.pop().kids:
                    if type(k) is not str:
                        if k.tag == "input" and k.attrs.get("type", "").lower() in ("checkbox", "radio"):
                            self._ticks.setdefault(k.attrs.get("id"), k)
                        todo.append(k)
        return self._ticks


class _Builder:
    def __init__(self, src):
        self.src = src[:MAX_SOURCE]
        self.doc = Document()
        self.doc.cut = len(src) > MAX_SOURCE
        self.stack = [self.doc.body]
        self.looks = []             # open <b>, <font>, <a> ... (the standard's "active formatting elements")
        self.extra = []             # tags deeper than MAX_DEPTH: shown, but not nested any further
        self.svg = 0
        self.newline = False        # drop a line break straight after <pre>
        self.room = MAX_TEXT

    # ------------------------------------------------------------ reading
    def run(self):
        src, n = self.src, len(self.src)
        pos, steps = 0, 0
        stop_at = time.monotonic() + MAX_SECONDS
        find = src.find
        doc = self.doc
        while pos < n:
            steps += 1
            if doc.count > MAX_NODES or self.room < 0 or (not steps & 255 and time.monotonic() > stop_at):
                doc.cut = True
                break
            lt = find("<", pos)
            if lt < 0:
                self.text(src[pos:])
                break
            if lt > pos:
                self.text(src[pos:lt])
            c = src[lt + 1:lt + 2]
            if c == "!":
                if src.startswith("<!--", lt):
                    if src.startswith(("<!-->", "<!--->"), lt):
                        pos = find(">", lt) + 1
                        continue
                    m = _COMMENT_END.search(src, lt + 4)
                    if not m:
                        break
                    pos = m.end()
                else:                              # <!doctype>, <![if !mso]>, <![endif]>
                    gt = find(">", lt)
                    if gt < 0:
                        break
                    pos = gt + 1
                continue
            if c == "?":
                gt = find(">", lt)
                if gt < 0:
                    break
                pos = gt + 1
                continue
            closing = c == "/"
            m = _NAME.match(src, lt + (2 if closing else 1))
            if not m:
                if closing:
                    gt = find(">", lt)
                    if gt < 0:
                        break
                    pos = gt + 1
                else:
                    self.text("<")
                    pos = lt + 1
                continue
            tag = m.group().lower()
            pos = m.end()
            attrs = {}
            done = False
            while True:
                e = _TAG_END.match(src, pos)
                if e:
                    closed = src[e.end() - 2] == "/"
                    pos = e.end()
                    done = True
                    break
                a = _ATTR.match(src, pos)
                if not a or a.end() == pos:
                    break
                if not closing and len(attrs) < 80:
                    name = a.group(1).lower()
                    if name not in attrs:
                        v = a.group(2)
                        if v is None:
                            v = a.group(3)
                            if v is None:
                                v = a.group(4) or ""
                        attrs[name] = attr_text(v)
                pos = a.end()
            if not done:
                break                              # the mail stops inside a tag
            if closing:
                self.end(tag)
                continue
            if tag in RAW:
                m = _RAW_END[tag].search(src, pos)
                inner = src[pos:m.start()] if m else src[pos:]
                if tag == "style":
                    if not self.svg and len(doc.sheets) < 60:
                        doc.sheets.append((attrs.get("media", ""), inner))
                elif tag == "textarea":
                    self.start(tag, attrs)
                    self.stack[-1].kids.append(unescape(inner.lstrip("\n")))
                    self.end(tag)
                if not m:
                    break
                gt = find(">", m.end())
                pos = gt + 1 if gt >= 0 else n
                continue
            self.start(tag, attrs)
            if closed and tag in ("svg", "math", "xml"):
                self.end(tag)
        return doc

    # ------------------------------------------------------------ the tree
    def put(self, what):
        """Add text or an element where it belongs: loose things inside a table go in front of it."""
        cur = self.stack[-1]
        if cur.tag in TABLE_PARTS:
            table = cur
            for node in reversed(self.stack):
                if node.tag == "table":
                    table = node
                    break
            home = table.up
            if home is not None:
                kids = home.kids
                at = len(kids) - 1
                while at >= 0 and kids[at] is not table:
                    at -= 1
                if at >= 0:
                    if isinstance(what, str) and at and isinstance(kids[at - 1], str):
                        kids[at - 1] += what
                    else:
                        kids.insert(at, what)
                        if not isinstance(what, str):
                            what.up = home
                    return
            # the table stands on its own: fall through and keep it inside
        kids = cur.kids
        if isinstance(what, str):
            if kids and isinstance(kids[-1], str):
                kids[-1] += what
            else:
                kids.append(what)
                self.doc.count += 1
        else:
            kids.append(what)
            what.up = cur

    def open(self, tag, attrs):
        node = Node(tag, attrs)
        self.doc.count += 1
        self.put(node)
        self.push(node)
        return node

    def push(self, node):
        if len(self.stack) >= MAX_DEPTH:
            self.extra.append(node.tag)
        else:
            self.stack.append(node)

    def in_scope(self, tags, stop=SCOPE):
        for node in reversed(self.stack):
            if node.tag in tags:
                return True
            if node.tag in stop:
                return False
        return False

    def pop_until(self, tags):
        while len(self.stack) > 1:
            if self.stack.pop().tag in tags:
                break

    def implied(self, but=None):
        while len(self.stack) > 1 and self.stack[-1].tag in IMPLIED and self.stack[-1].tag != but:
            self.stack.pop()

    def close_p(self):
        if self.in_scope(("p",), SCOPE | {"button"}):
            self.pop_until(("p",))

    def drop_looks(self):
        """Leaving a table cell: the looks opened inside it end there."""
        looks = self.looks
        while looks:
            if looks.pop() is MARK:
                break

    def reopen(self):
        """Open again what an earlier end tag closed too soon (<p><b>one<p>two)."""
        looks = self.looks
        if not looks or looks[-1] is MARK or looks[-1] in self.stack:
            return
        i = len(looks) - 1
        while i > 0 and looks[i - 1] is not MARK and looks[i - 1] not in self.stack:
            i -= 1
        for k in range(i, len(looks)):
            node = Node(looks[k].tag, looks[k].attrs)
            self.doc.count += 1
            self.put(node)
            if len(self.stack) >= MAX_DEPTH:
                return
            self.stack.append(node)
            looks[k] = node

    def context(self):
        """The nearest part of a table we're in, or None."""
        for node in reversed(self.stack):
            t = node.tag
            if t in TABLE_PARTS or t in CELLS or t == "caption":
                return t
        return None

    def back_to(self, tags):
        while len(self.stack) > 1 and self.stack[-1].tag not in tags:
            gone = self.stack.pop()
            if gone.tag in CELLS or gone.tag == "caption":
                self.drop_looks()

    # ------------------------------------------------------------ text and tags
    def text(self, raw):
        if self.svg:
            return
        data = unescape(raw)
        if "\0" in data:
            data = data.replace("\0", "")
        if self.newline:
            self.newline = False
            if data.startswith("\r\n"):
                data = data[2:]
            elif data.startswith("\n"):
                data = data[1:]
        if not data:
            return
        if self.stack[-1].tag in TABLE_PARTS and not data.strip(" \t\r\n\f"):
            return                                  # the white space between <tr> and <td>
        self.room -= len(data)
        if self.room < 0:
            data = data[:self.room]
            self.doc.cut = True
            if not data:
                return
        if self.looks:
            self.reopen()
        self.put(data)

    def start(self, tag, attrs):
        if self.svg:
            if tag in ("svg", "math", "xml"):
                self.svg += 1
            return
        self.newline = False
        stack = self.stack
        if tag in ("svg", "math", "xml"):
            self.svg = 1
            return
        if tag in ("html", "body"):
            for k, v in attrs.items():
                (self.doc.top if tag == "html" else self.doc.body).attrs.setdefault(k, v)
            return
        if tag in ("head", "meta", "link", "base", "frameset", "frame", "param", "source", "track"):
            return
        # parts of tables
        if tag in ("tr", "td", "th", "tbody", "thead", "tfoot", "caption", "colgroup", "col"):
            where = self.context()
            if where is None:
                return                              # a cell without a table: browsers ignore the tag
            if where in CELLS or where == "caption":
                if not any(n.tag == "table" for n in stack):
                    return
                self.back_to(TABLE_PARTS)
            if tag in CELLS:
                self.back_to(("tr", "tbody", "thead", "tfoot", "table"))
                if stack[-1].tag == "table":
                    self._part("tbody")
                if stack[-1].tag != "tr":
                    self._part("tr")
                self._part(tag, attrs)
                self.looks.append(MARK)
            elif tag == "tr":
                self.back_to(("tbody", "thead", "tfoot", "table"))
                if stack[-1].tag == "table":
                    self._part("tbody")
                self._part("tr", attrs)
            else:
                self.back_to(("table",))
                if tag == "col":
                    group = stack[-1].kids[-1] if stack[-1].kids else None
                    if not isinstance(group, Node) or group.tag != "colgroup":
                        group = Node("colgroup", {})
                        group.up = stack[-1]
                        stack[-1].kids.append(group)
                    node = Node("col", attrs)
                    node.up = group
                    group.kids.append(node)
                elif tag == "colgroup":
                    node = Node("colgroup", attrs)
                    node.up = stack[-1]
                    stack[-1].kids.append(node)
                else:
                    self._part(tag, attrs)
                    if tag == "caption":
                        self.looks.append(MARK)
            return
        if tag == "table":
            where = self.context()
            if where in TABLE_PARTS:                # a table straight inside a table closes the first one
                self.back_to(("table",))
                if len(stack) > 1:
                    stack.pop()
            self.close_p()
            self.open("table", attrs)
            return
        if tag == "form":
            if stack[-1].tag in TABLE_PARTS:
                return
            self.close_p()
            self.open("form", attrs)
            return
        if tag in FORMATTING:
            if tag == "a" or tag == "nobr":
                for n in reversed(self.looks):
                    if n is MARK:
                        break
                    if n.tag == tag:
                        self.adopt(tag)
                        if n in self.looks:
                            self.looks.remove(n)
                        if n in stack:
                            stack.remove(n)
                        break
            self.reopen()
            node = self.open(tag, attrs)
            same = []
            for n in reversed(self.looks):
                if n is MARK:
                    break
                if n.tag == tag and n.attrs == attrs:
                    same.append(n)
            if len(same) >= 3:
                self.looks.remove(same[-1])
            if stack[-1] is node:
                self.looks.append(node)
            return
        if tag in CLOSES_P:
            self.close_p()
            if tag in HEADS and stack[-1].tag in HEADS:
                stack.pop()
            if tag == "hr":
                self.put(Node("hr", attrs))
                self.doc.count += 1
                return
            self.open(tag, attrs)
            if tag in ("pre", "listing"):
                self.newline = True
            return
        if tag == "li":
            for node in reversed(stack):
                if node.tag == "li":
                    self.implied("li")
                    self.pop_until(("li",))
                    break
                if node.tag in SPECIAL and node.tag not in ("address", "div", "p"):
                    break
            self.close_p()
            self.open(tag, attrs)
            return
        if tag in ("dd", "dt"):
            for node in reversed(stack):
                if node.tag in ("dd", "dt"):
                    self.implied(node.tag)
                    self.pop_until((node.tag,))
                    break
                if node.tag in SPECIAL and node.tag not in ("address", "div", "p"):
                    break
            self.close_p()
            self.open(tag, attrs)
            return
        if tag in ("option", "optgroup"):
            if stack[-1].tag == "option":
                stack.pop()
            self.open(tag, attrs)
            return
        if tag == "button" and self.in_scope(("button",)):
            self.implied()
            self.pop_until(("button",))
        if tag == "image":
            tag = "img"
        self.reopen()
        if tag in VOID:
            node = Node(tag, attrs)
            self.doc.count += 1
            self.put(node)
            return
        self.open(tag, attrs)

    def _part(self, tag, attrs=None):
        """A part of a table, added straight to the part it belongs in."""
        node = Node(tag, attrs if attrs is not None else {})
        self.doc.count += 1
        cur = self.stack[-1]
        node.up = cur
        cur.kids.append(node)
        self.push(node)

    def end(self, tag):
        if self.svg:
            if tag in ("svg", "math", "xml"):
                self.svg -= 1
            return
        self.newline = False
        if self.extra:
            if tag in self.extra:
                while self.extra.pop() != tag:
                    pass
                return
            if tag not in TABLE_PARTS and tag not in CELLS:
                return
            self.extra.clear()
        stack = self.stack
        if tag in ("body", "html", "head", "col", "colgroup", "form") and tag != "form":
            return
        if tag == "br":
            self.start("br", {})
            return
        if tag == "p":
            if not self.in_scope(("p",), SCOPE | {"button"}):
                if stack[-1].tag in TABLE_PARTS:
                    return
                self.open("p", {})
            self.implied("p")
            self.pop_until(("p",))
            return
        if tag in CELLS or tag == "caption":
            if self.in_scope((tag,), ("table", "html")):
                while len(stack) > 1:
                    if stack.pop().tag == tag:
                        break
                self.drop_looks()
            return
        if tag in TABLE_PARTS:
            if self.in_scope((tag,), ("table", "html")) or (tag == "table" and any(n.tag == "table" for n in stack)):
                while len(stack) > 1:
                    gone = stack.pop().tag
                    if gone in CELLS or gone == "caption":
                        self.drop_looks()
                    if gone == tag:
                        break
            return
        if tag in FORMATTING:
            self.adopt(tag)
            return
        if tag in HEADS:
            if self.in_scope(HEADS):
                self.implied()
                self.pop_until(HEADS)
            return
        if tag == "li":
            if self.in_scope(("li",), SCOPE | {"ol", "ul"}):
                self.implied("li")
                self.pop_until(("li",))
            return
        if tag in CLOSES_P or tag in ("dd", "dt", "button"):
            if self.in_scope((tag,)):
                self.implied(tag if tag in ("dd", "dt") else None)
                self.pop_until((tag,))
            return
        self._other_end(tag)

    def _other_end(self, tag):
        stack = self.stack
        for i in range(len(stack) - 1, 0, -1):
            if stack[i].tag == tag:
                del stack[i:]
                return
            if stack[i].tag in SPECIAL:
                return

    def adopt(self, tag):
        """</b> and friends when they don't close what was opened last (the "adoption agency")."""
        stack, looks = self.stack, self.looks
        if stack[-1].tag == tag and stack[-1] not in looks:
            stack.pop()
            return
        for _ in range(8):
            fe = None
            for n in reversed(looks):
                if n is MARK:
                    break
                if n.tag == tag:
                    fe = n
                    break
            if fe is None:
                self._other_end(tag)
                return
            if fe not in stack:
                looks.remove(fe)
                return
            at = stack.index(fe)
            for node in stack[at + 1:]:
                if node.tag in SCOPE:
                    return                          # a table stands in between: the tag is ignored
            far = None
            for i in range(at + 1, len(stack)):
                if stack[i].tag in SPECIAL:
                    far = stack[i]
                    break
            if far is None:
                del stack[at:]
                looks.remove(fe)
                return
            above = stack[at - 1]
            mark = looks.index(fe)
            last, idx, inner = far, stack.index(far), 0
            while True:
                inner += 1
                idx -= 1
                node = stack[idx]
                if node is fe:
                    break
                known = node in looks
                if inner > 3 and known:
                    k = looks.index(node)
                    if k < mark:
                        mark -= 1
                    del looks[k]
                    known = False
                if not known:
                    del stack[idx]
                    continue
                twin = Node(node.tag, node.attrs)
                self.doc.count += 1
                looks[looks.index(node)] = twin
                stack[idx] = twin
                if last is far:
                    mark = looks.index(twin) + 1
                self._move(last, twin)
                last = twin
            if above.tag in TABLE_PARTS:
                self._detach(last)
                keep, self.stack = self.stack, stack[:stack.index(above) + 1]
                self.put(last)
                self.stack = keep
            else:
                self._move(last, above)
            twin = Node(fe.tag, fe.attrs)
            self.doc.count += 1
            twin.kids = far.kids
            for k in twin.kids:
                if not isinstance(k, str):
                    k.up = twin
            far.kids = [twin]
            twin.up = far
            k = looks.index(fe)
            if k < mark:
                mark -= 1
            del looks[k]
            looks.insert(mark, twin)
            stack.remove(fe)
            stack.insert(stack.index(far) + 1, twin)

    @staticmethod
    def _detach(node):
        home = node.up
        if home is not None:
            for i in range(len(home.kids) - 1, -1, -1):
                if home.kids[i] is node:
                    del home.kids[i]
                    break
            node.up = None

    def _move(self, node, home):
        self._detach(node)
        home.kids.append(node)
        node.up = home


def parse(src):
    """HTML text -> Document. Never raises for odd input."""
    b = _Builder(src or "")
    try:
        return b.run()
    except RecursionError:
        b.doc.cut = True
        return b.doc


def dump(node, depth=0):
    """The tree as text, for tests and for looking at a problem."""
    out = []
    for k in node.kids:
        if isinstance(k, str):
            t = _SPACE.sub(" ", k)
            if t.strip():
                out.append("  " * depth + repr(t.strip()))
        else:
            out.append("  " * depth + k.tag)
            out += dump(k, depth + 1)
    return out
