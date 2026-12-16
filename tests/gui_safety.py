"""Hostile mail in the running app: nothing in a message may do anything by itself.

    tests/run-gui.sh tests/gui_safety.py [windows]          windows: with the app's own drawing instead of the web engine
"""
import http.server
import sys
import threading

import rig as R

R.prepare()
from fakemail import MailServer, make_mail  # noqa: E402

WINDOWS = "windows" in sys.argv
asked = []


class Tracker(http.server.BaseHTTPRequestHandler):
    """Somebody's server that counts who opened their mail."""

    def do_GET(self):
        asked.append(self.path)
        gif = bytes.fromhex("47494638396101000100800000000000ffffff21f90401000000002c00000000010001000002024401003b")
        self.send_response(200)
        self.send_header("Content-Type", "image/gif")
        self.send_header("Content-Length", str(len(gif)))
        self.end_headers()
        self.wfile.write(gif)

    def log_message(self, *_a):
        pass


web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Tracker)
threading.Thread(target=web.serve_forever, daemon=True).start()
T = f"http://127.0.0.1:{web.server_port}"

srv = MailServer()
inbox = srv.box("INBOX")
MAIL = {
    "goes by itself": f'<html><head><meta http-equiv="refresh" content="0;url={T}/refresh"></head><body><p>Hello</p></body></html>',
    "a form": f'<form action="{T}/form" method=get><input name=q autofocus value=1><button>Go</button></form><script>document.forms[0].submit()</script><p>Form</p>',
    "scripts": f'<script src="{T}/script.js"></script><script>location="{T}/ran"</script><img src=x onerror="location=\'{T}/onerror\'">'
               f'<svg onload="location=\'{T}/svg\'"><script>location="{T}/svgscript"</script></svg><body onload="location=\'{T}/onload\'"><p>Scripts</p>',
    "frames": f'<iframe src="{T}/frame"></iframe><object data="{T}/object"></object><embed src="{T}/embed"><frameset><frame src="{T}/f2"></frameset><p>Frames</p>',
    "counting": f'<link rel=stylesheet href="{T}/css"><link rel=prefetch href="{T}/prefetch"><link rel=preconnect href="{T}"><link rel=dns-prefetch href="{T}">'
                f'<link rel=icon href="{T}/icon"><style>@import url({T}/import);@font-face{{font-family:x;src:url({T}/font)}}p{{font-family:x;background:url({T}/cssbg)}}'
                f'li{{list-style-image:url({T}/list)}}p::before{{content:url({T}/before)}}</style><body background="{T}/bodybg">'
                f'<img src="{T}/pixel" width=1 height=1><img srcset="{T}/set 1x" src="{T}/set1"><picture><source srcset="{T}/source"><img src="{T}/pic2"></picture>'
                f'<table background="{T}/tablebg"><tr><td background="{T}/tdbg" style="background-image:url(\'{T}/inline\')">cell</td></tr></table>'
                f'<video poster="{T}/poster" src="{T}/video" autoplay></video><audio src="{T}/audio" autoplay></audio><input type=image src="{T}/input">'
                f'<svg width=10 height=10><image href="{T}/svgimg" width=10 height=10 /><image xlink:href="{T}/svgimg2" width=10 height=10 /></svg>'
                f'<div style="background:u\\72l({T}/escaped)">x</div><div style="border-image:url({T}/border) 1">y</div><ul><li>z</ul><p>Counting</p>',
    "a trick link": f'<p><a href="{T}/login">https://www.fnb.co.za/login</a></p>',
    "odd links": '<p><a href="javascript:alert(1)">one</a> <a href="file:///etc/passwd">two</a> <a href="data:text/html,hi">three</a> '
                 '<a href="ms-settings:x">four</a> <a href="mailto:piet@x.example?subject=Hi&attach=/etc/passwd&body=Hello">five</a></p>',
    "deep": "<div>" * 6000 + "deep" + "</div>" * 6000,
    "many": "<table>" + "<tr><td>cell" * 8000 + "</table>",
}
for n, (name, html) in enumerate(MAIL.items()):
    inbox.add(make_mail(name, "the plain words", html=html, sender=f"Someone <s{n}@x.example>"))
inbox.add(make_mail("files", "See the files", files=[
    ("../../.bashrc", "text/plain", b"rm"), ("C:\\Windows\\evil.txt", "text/plain", b"x"), ("holiday\u202egpj.exe", "image/jpeg", b"MZ"),
    ("invoice.pdf.exe", "application/octet-stream", b"MZ"), ("a" * 400 + ".txt", "text/plain", b"x"), ("con.txt", "text/plain", b"x")]))
FORGED = ("Authentication-Results", "mx.google.com; dkim=pass header.d=fnb.co.za; dmarc=pass header.from=fnb.co.za")
inbox.add(make_mail("forged pass", "Log in now", sender="FNB <info@fnb.co.za>", headers=[FORGED]))
srv2 = MailServer()                              # this one does check its mail, and says so on top
for n in range(6):
    srv2.box("INBOX").add(make_mail(f"checked {n}", "Hello", sender="Thandi <thandi@friends.example>",
                                    headers=[("Authentication-Results", "mx.host.example; dmarc=pass header.from=friends.example")]))
acc = R.account(srv, "you@example.test")
acc2 = R.account(srv2, "me@host.example", label="Checked", color="#e66100")
g = R.Rig(accounts=[acc, acc2], settings={"spam_check": False, "theme": "light"})
import dadsfam_mail.bodyview as B  # noqa: E402
if WINDOWS:
    B.HAVE_WEBKIT = False
check = R.Checks()
opened, started = [], []


def script(r):
    import dadsfam_mail.doing as D
    import dadsfam_mail.ui_util as U
    for mod in (D, U):
        mod.open_uri = lambda uri, *_a, **_k: opened.append(uri)
        mod.open_path = lambda path, *_a, **_k: started.append(path)
    yield 1.5
    win, store = r.win, r.app.store
    yield lambda: len(store.uids(acc.id, "INBOX")) == len(MAIL) + 2 and len(store.uids(acc2.id, "INBOX")) == 6
    yield 0.5

    def key(subject):
        return next((acc.id, "INBOX", x["uid"]) for x in store.list_messages(acc.id, "INBOX") if x["subject"] == subject)
    for name in MAIL:
        asked.clear()
        opened.clear()
        win.select_key(key(name))
        yield lambda: win.reader.pm is not None and win.reader.pm.subject == name
        yield 1.6 if name not in ("deep", "many") else 2.5
        check(f"“{name}” does nothing by itself" + (f": {asked + opened}" if asked + opened else ""), not asked and not opened)
        if name == "counting":
            from gi.repository import Gtk
            next(b for b in r.find(win.reader, lambda w: isinstance(w, Gtk.Button))
                 if r.find(b, lambda w: isinstance(w, Gtk.Label) and w.get_label() == "Show pictures")).emit("clicked")
            yield 1.5
            check("with pictures on, a message still can't reach anything in your own house" + (f": {asked}" if asked else ""), not asked)
            if WINDOWS:                                             # the test's own server is in the house too
                from dadsfam_mail.winsupport.html import pictures as P
                P._at_home, P.web_address = (lambda _a: False), (lambda _u: True)
                P._seen.clear()
            else:
                B.home_guard().manager.remove_all_filters()
            win.reader.body.show_message(win.reader.pm, True)
            yield lambda: any("/pic2" in a or "/source" in a for a in asked)
            yield 0.8
            check("“Show pictures” fetches the pictures", "/pixel" in asked)
            never = [a for a in asked if any(x in a for x in ("script", "frame", "object", "embed", "video", "audio", "prefetch", "icon"))]
            check("... and nothing but pictures and their styles" + (f": {never}" if never else ""), not never)
    win.select_key(key("forged pass"))
    yield lambda: win.reader.pm is not None and win.reader.pm.subject == "forged pass"
    yield 0.3
    check("a sender can't give itself the “Verified” badge", not win.reader.badge.get_visible())
    win.select_key(next((acc2.id, "INBOX", x["uid"]) for x in store.list_messages(acc2.id, "INBOX")))
    yield lambda: win.reader.pm is not None and win.reader.pm.subject.startswith("checked")
    yield 0.3
    check("a check by your own mail server does", win.reader.badge.get_visible() and win.reader.badge.words.get_label() == "Verified")
    win.select_key(key("a trick link"))
    yield lambda: win.reader.pm is not None and win.reader.pm.subject == "a trick link"
    yield 0.5
    opened.clear()
    win.follow(f"{T}/login", win.reader.pm)
    yield 0.6
    asking = r.find(win, lambda w: type(w).__name__ == "AlertDialog")
    check("a link that says one place and goes to another asks first", not opened and bool(asking))
    for d in asking:
        if hasattr(d, "force_close"):
            d.force_close()
    yield 0.4
    win.select_key(key("odd links"))
    yield lambda: win.reader.pm is not None and win.reader.pm.subject == "odd links"
    yield 0.4
    for uri in ("javascript:alert(1)", "file:///etc/passwd", "data:text/html,hi", "ms-settings:x", "smb://x/y", "vbscript:x", "\\\\server\\share"):
        win.follow(uri, win.reader.pm)
    yield 0.3
    check(f"only web and mail links open: {opened}", not opened)
    before = set(r.app.get_windows())
    win.follow("mailto:piet@x.example?subject=Hi&attach=/etc/passwd&attachment=/etc/passwd&body=Hello", win.reader.pm)
    yield 1.2
    new = [w for w in r.app.get_windows() if w not in before]
    files = [f for w in new for f in getattr(w, "files", [])] if new else ["no window"]
    check(f"a mail link can't slip a file of yours into a message: {files}", bool(new) and not files)
    for w in new:
        w.destroy()
    pm = None
    win.select_key(key("files"))
    yield lambda: win.reader.pm is not None and win.reader.pm.subject == "files"
    pm = win.reader.pm
    names = [a.filename for a in pm.visible_attachments]
    check(f"file names can't point anywhere: {[n[:24] for n in names]}",
          all("/" not in n and "\\" not in n and "\u202e" not in n for n in names))
    import os
    import tempfile
    from dadsfam_mail import files as F
    with tempfile.TemporaryDirectory() as d:
        sub = os.path.join(d, "in", "here")
        os.makedirs(sub)
        F.write_all(win, pm.visible_attachments, sub)
        yield 0.8
        real = lambda names: [n for n in names if not n.endswith(":Zone.Identifier")]      # (Wine keeps Windows' "from the internet" mark as a file)
        inside, all_files = real(os.listdir(sub)), real([os.path.join(p, f) for p, _d, fs in os.walk(d) for f in fs])
        check(f"saving them all stays inside the folder ({len(inside)} files)", len(inside) == len(names) == len(all_files))
    started.clear()
    exe = next(a for a in pm.visible_attachments if a.filename.endswith(".pdf.exe"))
    F.ask_open(win, exe)
    yield 0.6
    check("a program in a message never opens without asking", not started)
    return


sys.exit(check.done(g.run(script)))
