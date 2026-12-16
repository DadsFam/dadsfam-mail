"""A signature with a logo: made in Settings, under new messages and answers, swapped for another mailbox's, kept in a
draft, and it arrives with the picture in it.

    tests/run-gui.sh tests/gui_signature.py [folder for pictures] [windows]          windows: with the editor for Windows
"""
import os
import sys

import rig as R

R.prepare()
import demo  # noqa: E402

args = [a for a in sys.argv[1:] if a != "windows"]
PICS, LIKE_WINDOWS = args[0] if args else None, "windows" in sys.argv[1:] or sys.platform == "win32"
home, work = demo.personal(), demo.work()
accs = [R.account(home, "nomsa@home.example", label="Home"),
        R.account(work, "nomsa@bluegum.example", label="Blue Gum", color="#e66100", signature="Blue Gum Building\n011 555 0100")]
H, W = accs[0].id, accs[1].id
g = R.Rig(accounts=accs, settings={"theme": "light", "undo_send": 1})
import dadsfam_mail.bodyview as B  # noqa: E402
import dadsfam_mail.compose as C  # noqa: E402
import dadsfam_mail.editor as E  # noqa: E402
import dadsfam_mail.reader as D  # noqa: E402

if LIKE_WINDOWS:
    from dadsfam_mail.winsupport.richtext import NativeEditor
    B.HAVE_WEBKIT = E.HAVE_WEBKIT = D.HAVE_WEBKIT = False
    E.RichEditor = NativeEditor
    if hasattr(C, "RichEditor"):
        C.RichEditor = NativeEditor


def script(r):
    from gi.repository import GdkPixbuf, Gtk

    from dadsfam_mail import mime
    win, store = r.win, r.app.store
    yield lambda: len(win.msglist) > 8
    yield 0.8

    def pic(name, w=None):
        if PICS:
            r.shot(f"{PICS}/{name}.png", w)

    def html_of(ed):
        out = []
        ed.get_html(out.append)
        return out

    def button(where, words):
        return next(b for b in r.find(where, lambda x: isinstance(x, Gtk.Button))
                    if any(words == l.get_label() for l in r.find(b, lambda x: isinstance(x, Gtk.Label))))

    logo = str(r.home / "Blue crane.png")
    pb = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, True, 8, 300, 90)
    pb.fill(0x1d6f5cff)
    pb.savev(logo, "png", [], [])

    # making it
    win.edit_account(H, page="signature")
    yield 1.2
    dlg = win.get_visible_dialog()
    ed = dlg.sig_editor
    check(f"the editor is the one for {'Windows' if LIKE_WINDOWS else 'Linux'}", ed.native == LIKE_WINDOWS)
    ed.focus_text()
    ed.insert_html("<div><b>Nomsa Dlamini</b></div><div>082 555 0134</div><ul><li>Plans</li><li>Paint</li></ul>")
    yield 0.4
    check("a logo goes in", ed.insert_image(logo))
    yield 0.6
    pic("making")
    button(dlg, "Save the signature").emit("clicked")
    yield lambda: r.app.config.account(H).signature_html
    a = r.app.config.account(H)
    check(f"words and logo are kept: {a.signature!r}", "data:image/png;base64," in a.signature_html and "Nomsa Dlamini\n082 555 0134\n" in a.signature)
    yield 0.6

    # under a new message, from one mailbox and the other
    w = win.compose()
    yield 1.2
    out = html_of(w.editor)
    yield lambda: out
    check("it stands under a new message", out[0].count("data:image/png") == 1 and "082 555 0134" in out[0])
    pic("new", w)
    w._set_sender(next(s for s in w.senders if s[0].id == W))
    yield 0.6
    out = html_of(w.editor)
    yield lambda: out
    check("from the other mailbox it's that one's", "011 555 0100" in out[0] and "data:image" not in out[0] and "082 555" not in out[0])
    w._set_sender(next(s for s in w.senders if s[0].id == H))
    yield 0.6
    out = html_of(w.editor)
    yield lambda: out
    check("and back again, with the logo", out[0].count("data:image/png") == 1 and "011 555" not in out[0])

    # away and back: a draft
    w.to.set_people([("Thandi", "thandi@mokoena.example")])
    w.subject.set_text("With a logo")
    w.editor.focus_start()
    yield 0.2
    w.editor.insert_html("Come and see!")
    yield 0.5
    w.close()
    drafts = store.special_folder(H, "drafts")
    found = lambda: next(((m["account"], m["folder"], m["uid"]) for m in store.list_messages(H, drafts) if m["subject"] == "With a logo"), None)
    yield lambda: found() is not None and not r.app.writing
    k = found()
    r.app.service.open_message(*k, lambda pm, err: win.compose(mode="draft", original=pm, orig_key=k))
    yield lambda: len(r.app.writing) > 0
    yield 1.2
    w = next(iter(r.app.writing))
    out = html_of(w.editor)
    yield lambda: out
    check("a draft comes back with one logo and one signature", out[0].count("data:image/png") == 1 and out[0].count("082 555 0134") == 1)
    check("what you wrote stands above it, not in it", 0 < out[0].find("Come and see!") < out[0].find("dfm-sig") and out[0].count("dfm-sig") == 1)
    check("with its list", out[0].count("<li>") == 2)

    # in and out with the menu
    w.editor.remove_signature()
    yield 0.4
    out = html_of(w.editor)
    yield lambda: out
    check("it can be taken out", "082 555 0134" not in out[0] and "data:image" not in out[0] and "Come and see!" in out[0])
    w.editor.set_signature(w._signature(r.app.config.account(H)))
    yield 0.5
    out = html_of(w.editor)
    yield lambda: out
    check("and put back, under what you wrote", 0 < out[0].find("Come and see!") < out[0].find("dfm-sig") < out[0].find("082 555 0134") and out[0].count("data:image/png") == 1)
    pic("ready", w)

    # sent
    n = len(home.sent)
    w.send()
    yield lambda: len(home.sent) > n
    raw = home.sent[-1]["raw"]
    pm = mime.ParsedMessage(raw)
    check("the logo travels inside the message, not as a file", raw.count(b"Content-Type: image/png") == 1 and b"multipart/related" in raw and not pm.visible_attachments)
    check("nothing in it points to this computer", b"file:" not in raw and str(r.home).encode() not in raw and b"data:image" not in raw)
    check(f"in plain text it's only words: {pm.text!r}", pm.text.startswith("Come and see!\n\n") and "\n-- \nNomsa Dlamini\n082 555 0134\n" in pm.text and "data:" not in pm.text and "cid:" not in pm.text)
    v = B.BodyView()
    t = Gtk.Window(default_width=600, default_height=420, application=r.app, child=v)
    t.present()
    yield 0.4
    v.show_message(pm)
    for _ in range(5):                                              # (a busy computer takes its time)
        yield 0.7
        tex = r.shot(f"{PICS}/arrived.png" if PICS else str(r.home / "arrived.png"), t)
        del tex
        shown = GdkPixbuf.Pixbuf.new_from_file(f"{PICS}/arrived.png" if PICS else str(r.home / "arrived.png"))
        px, stride, ch = shown.get_pixels(), shown.get_rowstride(), shown.get_n_channels()
        green = sum(1 for y in range(0, shown.get_height(), 3) for x in range(0, shown.get_width(), 3) if tuple(px[y * stride + x * ch:y * stride + x * ch + 3]) == (0x1d, 0x6f, 0x5c))
        if green * 9 > 15_000:
            break
    check(f"and they see the logo ({green * 9} dots)", green * 9 > 15_000)
    t.close()

    # under an answer, above their words
    k = next((m["account"], m["folder"], m["uid"]) for m in store.list_messages(H, "INBOX") if "Sunday lunch" in m["subject"])
    win.select_key(k)
    yield lambda: win.reader.key == k and win.reader.pm is not None
    win.do("reply")
    yield 1.2
    w = next(iter(r.app.writing))
    out = html_of(w.editor)
    yield lambda: out
    check("in an answer it stands above their words", 0 < out[0].find("data:image/png") < out[0].find("malva pudding"))
    w._finish()
    w.destroy()
    yield 0.3


check = R.Checks()
sys.exit(check.done(g.run(script)))
