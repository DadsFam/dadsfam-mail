"""A copy of somebody's message, to answer it or to pass it on, that still looks the way it was made.

Senders put half of the looks of a message in a style sheet, which can't come along in a copy: so what it says is
written at every part itself. (No windows in here. What comes out isn't safe yet: that's what clean.sanitize is for.)"""
import html as _html
import re
import time

from .winsupport.html import css, dom

LONGEST = 2_000_000                     # letters; for more than that the plain way has to do
WINDOW = 900                            # a normal window, so the parts that were made for phones stay out
ENOUGH = 1.0                            # seconds; after that the rest goes without its style sheet
_PART = re.compile(r"""(?:[^;("']|\([^()]*\)|"[^"]*"|'[^']*'|[("'])+""")
_NAME = re.compile(r"[a-zA-Z][\w:-]*$")
_PAGE = re.compile(r"(background(-color)?|color|font(-(family|size|style|weight))?|line-height|text-align|direction)$")
_LEAVE = dom.HIDDEN - {"col", "colgroup"}


def merged(texts):
    """Several "color: red; margin: 0", the strongest last, as one."""
    usual, strong = {}, {}
    for text in texts:
        for part in (_PART.findall(text) if re.search("[(\"']", text) else text.split(";"))[:300]:
            name, colon, value = part.partition(":")
            name, value = name.strip().lower(), value.strip()
            if not colon or not value:
                continue
            to = usual
            if "!" in value and value.lower().replace(" ", "").endswith("!important"):
                to, value = strong, value[:value.rindex("!")].strip()
            to.pop(name, None)
            to[name] = value
    for name in strong:
        usual.pop(name, None)
    return {**usual, **strong}


def with_looks(src):
    """The inside of a message, with the looks from its style sheets at every part they're for."""
    if not src or len(src) > LONGEST:
        return src
    doc = dom.parse(src)
    if doc.cut:
        return src
    sheets = css.Sheets(doc.sheets)
    rules, until = css.Cascade(doc, sheets, sheets.key(WINDOW)), time.monotonic() + ENOUGH

    def looks(node):
        rules.tired = rules.tired or time.monotonic() > until
        texts = [r.text for r in rules.matched(node)[-60:]]
        own = node.attrs.get("style", "")
        return own if not texts else "; ".join(f"{k}: {v}" for k, v in merged(texts + [own]).items())

    out, todo = [], [(k, False) for k in reversed(doc.body.kids)]
    while todo:
        node, end = todo.pop()
        if type(node) is str:
            out.append(_html.escape(node, quote=False))
        elif end:
            out.append(f"</{node.tag}>")
        elif node.tag not in _LEAVE:
            style = looks(node)
            a = {**node.attrs, "style": style} if style else node.attrs
            out.append(f"<{node.tag}" + "".join(f' {k}="{_html.escape(v or "")}"' for k, v in a.items() if _NAME.match(k)) + ">")
            if node.tag not in dom.VOID:
                todo.append((node, True))
                todo.extend((k, False) for k in reversed(node.kids))
    page = "".join(out)
    # the page itself: its colour, its letters
    a = doc.body.attrs
    said = []
    if a.get("bgcolor"):
        said.append(f"background-color: {a['bgcolor']}")
    if a.get("text"):
        said.append(f"color: {a['text']}")
    page_looks = {k: v for k, v in merged(said + [looks(doc.top), looks(doc.body)]).items() if _PAGE.match(k) and "url(" not in v.lower()}
    if not page_looks:
        return page
    if any(k.startswith("background") for k in page_looks):
        page_looks["padding"] = "1px 0"         # (or the margins of what's in it would stick out of the colour)
    return f'<div style="{_html.escape("; ".join(f"{k}: {v}" for k, v in page_looks.items()))}">{page}</div>'
