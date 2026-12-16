"""Reading and making messages: the odd ones that real mail programs send."""
import base64
import os
import tempfile
import time
import unittest

for _k in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME"):
    os.environ.setdefault(_k, tempfile.mkdtemp(prefix="dfm-test-"))

from dadsfam_mail import invites, mime                                   # noqa: E402


class Account:
    id, email, display_name = "a", "kobus@example.co.za", "Kobus du Toit"


def msg(head, body):
    return mime.ParsedMessage((head.strip() + "\n\n" + body).replace("\n", "\r\n").encode("utf-8", "surrogateescape"))


class Names(unittest.TestCase):
    def test_encoded_names(self):
        self.assertEqual(mime.addresses("=?utf-8?q?Mokoena=2C_Thandi?= <t@x.example>"), [("Mokoena, Thandi", "t@x.example")])
        self.assertEqual(mime.addresses('"Nkosi, Sipho" <s@x.example>, b@y.example'),
                         [("Nkosi, Sipho", "s@x.example"), ("", "b@y.example")])
        self.assertEqual(mime.addresses("\"'Thandi Mokoena'\" <t@x.example>"), [("Thandi Mokoena", "t@x.example")])
        self.assertEqual(mime.addresses(None), [])
        self.assertEqual(mime.addresses(""), [])

    def test_letter_cut_in_two(self):
        e = "Zoë Müller".encode()
        cut = e.index("ë".encode()) + 1
        s = "=?utf-8?b?%s?=\r\n =?utf-8?b?%s?=" % (base64.b64encode(e[:cut]).decode(), base64.b64encode(e[cut:]).decode())
        self.assertEqual(mime.decode_str(s), "Zoë Müller")

    def test_words_around_encoded_ones(self):
        self.assertEqual(mime.decode_str("Re: =?iso-8859-1?q?Caf=E9?= open today"), "Re: Café open today")
        self.assertEqual(mime.decode_str("=?utf-8?q?One?= =?utf-8?q?_two?="), "One two")
        self.assertEqual(mime.decode_str("=?utf-8?q?One?= and =?utf-8?q?two?="), "One and two")
        self.assertEqual(mime.decode_str("a =?what?= b"), "a =?what?= b")
        self.assertEqual(mime.decode_str("=?made-up?q?Hi?="), "Hi")

    def test_letters_that_should_have_been_encoded(self):
        import email
        for raw in ("From: Zoë <z@x.example>\r\n\r\n".encode("utf-8"), "From: Zoë <z@x.example>\r\n\r\n".encode("cp1252")):
            m = email.message_from_bytes(raw)
            self.assertEqual(mime.addresses(m.get("From")), [("Zoë", "z@x.example")])
            self.assertEqual(mime.ParsedMessage(raw).from_, [("Zoë", "z@x.example")])

    def test_shown_readably_and_back(self):
        pairs = [("Zoë Müller", "z@x.example"), ("Mokoena, Thandi", "t@x.example"), ('The "Boss"', "b@x.example"), ("", "c@x.example")]
        line = mime.fmt_addresses(pairs)
        self.assertNotIn("=?", line)
        self.assertEqual(mime.addresses(line), pairs)

    def test_names_of(self):
        p = [("Thandi", "a@x"), ("Sipho", "b@x"), ("", "c@x"), ("Zoë", "d@x")]
        self.assertEqual(mime.names_of(p), "Thandi, Sipho, c@x and Zoë")
        self.assertEqual(mime.names_of(p, 2), "Thandi, Sipho and 2 others")
        self.assertEqual(mime.names_of(p[:1]), "Thandi")
        self.assertEqual(mime.names_of([]), "")


MIXED = """From: =?utf-8?q?Mokoena=2C_Thandi?= <t@x.example>
To: =?utf-8?b?Wm/DqyBNw7xsbGVy?= <z@x.example>
Subject: =?utf-8?q?Two_parts?=
Content-Type: multipart/mixed; boundary=B
"""


class Reading(unittest.TestCase):
    def test_text_after_a_picture_shows(self):
        pm = msg(MIXED, "--B\nContent-Type: text/plain\n\nFirst part.\n--B\nContent-Type: image/png\n"
                 "Content-Transfer-Encoding: base64\n\niVBORw0KGgo=\n--B\nContent-Type: text/plain\n\nThe gate code is 4471.\n--B--\n")
        self.assertIn("First part.", pm.text)
        self.assertIn("4471", pm.text)
        self.assertIn("4471", mime.build_view_html(pm, False, False))
        self.assertEqual([(a.filename, a.size) for a in pm.visible_attachments], [("Picture.png", 8)])
        self.assertEqual(pm.to, [("Zoë Müller", "z@x.example")])

    def test_html_with_a_text_footer(self):
        pm = msg(MIXED, "--B\nContent-Type: multipart/alternative; boundary=C\n\n--C\nContent-Type: text/plain\n\nHello plain\n"
                 "--C\nContent-Type: text/html\n\n<p>Hello <b>rich</b></p>\n--C--\n--B\nContent-Type: text/plain\n\n-- \nThe list <x>\n--B--\n")
        self.assertIn("<b>rich</b>", pm.html)
        self.assertIn("The list &lt;x&gt;", pm.html)
        self.assertIn("Hello plain", pm.text)
        self.assertIn("The list", pm.text)

    def test_attached_message(self):
        pm = msg(MIXED, "--B\nContent-Type: text/plain\n\nSee the attached mail.\n--B\nContent-Type: message/rfc822\n\n"
                 "From: a@b.example\nSubject: Old: news/today\n\nFrom the past.\n--B--\n")
        self.assertEqual(pm.text.strip(), "See the attached mail.")
        self.assertEqual([a.filename for a in pm.visible_attachments], ["Old news today.eml"])
        self.assertIn(b"\nFrom the past.", pm.attachments[0].data.replace(b"\r\n", b"\n"))

    def test_signatures_are_not_files(self):
        pm = msg(MIXED.replace("mixed", "signed"), "--B\nContent-Type: text/plain\n\nHello\n--B\n"
                 "Content-Type: application/pgp-signature; name=signature.asc\n\nxxx\n--B--\n")
        self.assertEqual(pm.visible_attachments, [])

    def test_encrypted_says_so(self):
        pm = msg(MIXED.replace("mixed", "encrypted"), "--B\nContent-Type: application/pgp-encrypted\n\nVersion: 1\n--B\n"
                 "Content-Type: application/octet-stream; name=encrypted.asc\n\nxxx\n--B--\n")
        self.assertIn("encrypted", pm.text)

    def test_inline_picture(self):
        pm = msg(MIXED.replace("mixed", "related"), "--B\nContent-Type: text/html\n\n<img src='cid:pic%40x'><img src=\"cid:gone\">\n--B\n"
                 "Content-Type: image/png; name=p.png\nContent-ID: <pic@x>\nContent-Transfer-Encoding: base64\n"
                 "Content-Disposition: attachment; filename=p.png\n\niVBORw0KGgo=\n--B\nContent-Type: image/png; name=q.png\n"
                 "Content-ID: <other@x>\nContent-Transfer-Encoding: base64\n\niVBORw0KGgo=\n--B--\n")
        self.assertEqual([a.filename for a in pm.visible_attachments], ["q.png"])
        self.assertIn("data:image/png;base64,iVBORw0KGgo=", mime.build_view_html(pm, False, False))

    def test_wrong_or_missing_letters(self):
        raw = b"From: a@b.example\r\nContent-Type: text/plain; charset=us-ascii\r\n\r\nCaf\xe9 \x93hi\x94"
        self.assertEqual(mime.ParsedMessage(raw).text, "Café “hi”")
        raw = b"From: a@b.example\r\nContent-Type: text/plain; charset=nonsense\r\n\r\nCaf\xc3\xa9"
        self.assertEqual(mime.ParsedMessage(raw).text, "Café")

    def test_flowed_text(self):
        pm = msg("From: a@b.example\nContent-Type: text/plain; format=flowed", "This is one \nlong line.\n> quoted \n> too\n-- \nKobus")
        self.assertEqual(pm.text, "This is one long line.\n> quoted too\n-- \nKobus")

    def test_junk_input_never_fails(self):
        for raw in (b"", b"\x00\xff\xfe", b"Content-Type: multipart/mixed\r\n\r\nno boundary", b"From: \r\nTo: ,,,;\r\nDate: never\r\n\r\n",
                    b"Content-Type: text/plain; charset=\"\r\n\r\nx", b"Subject: =?utf-8?b?%%%?=\r\n\r\n",
                    b"Content-Type: message/rfc822\r\n\r\n", b"Content-Type: multipart/alternative; boundary=x\r\n\r\n--x\r\n--x--",
                    b"Content-Disposition: attachment; filename*=x'y'%ZZ\r\nContent-Type: a/b/c\r\n\r\nq"):
            pm = mime.ParsedMessage(raw)
            pm.plain_text(), pm.visible_attachments, pm.unsubscribe()
            [(a.size, a.data) for a in pm.attachments]
            mime.build_view_html(pm, True, False, fold=True)

    def test_size_without_unpacking(self):
        for n in (0, 1, 2, 3, 100, 5000):
            body = base64.encodebytes(b"x" * n).decode()
            pm = msg("From: a@b.example\nContent-Type: application/pdf; name=a.pdf\nContent-Transfer-Encoding: base64", body)
            self.assertEqual(pm.attachments[0].size, n)
            self.assertIsNone(pm.attachments[0]._data if n else None)
            self.assertEqual(len(pm.attachments[0].data), n)


def htm(body, extra=""):
    return msg("From: a@b.example\nSubject: x\nContent-Type: text/html; charset=utf-8" + extra, body)


class Page(unittest.TestCase):
    def body(self, src, **kw):
        return mime.build_view_html(htm(src), False, False, **kw).split("</head>", 1)[1]

    def test_nothing_happens_by_itself(self):
        for bad in ("<meta http-equiv=refresh content='0;url=https://evil.example/'>", "<META/HTTP-EQUIV=refresh content='0;url=//evil.example'>",
                    "<me<meta x>ta http-equiv=refresh content='0;url=https://evil.example/'>", "<meta http-equiv=refresh content='0;url=https://evil.example/' ",
                    "<base href='https://evil.example/'>", "<iframe src='https://evil.example/'></iframe>", "<script>alert(1)</script>",
                    "<scr<script></script>ipt src=//evil.example></script>", "<object data='https://evil.example'></object>"):
            got = self.body("<p>Hi</p>" + bad)
            self.assertNotRegex(got.lower(), r"<(meta|base|iframe|script|object)\b", bad)

    def test_plain_links(self):
        got = mime.linkify("See https://a.example/x?a=1&b=2. Or (https://b.example/y_(z)), www.c.example or mail d@e.co.za <now>")
        self.assertIn('href="https://a.example/x?a=1&amp;b=2"', got)
        self.assertIn('href="https://b.example/y_(z)"', got)
        self.assertIn('href="http://www.c.example"', got)
        self.assertIn('href="mailto:d@e.co.za"', got)
        self.assertIn("&lt;now&gt;", got)

    def test_remote_pictures(self):
        self.assertTrue(mime.has_remote_content("<img src='https://x.example/a.png'>"))
        self.assertTrue(mime.has_remote_content("<img src=//x.example/a.png>"))
        self.assertTrue(mime.has_remote_content("<td style=\"background:url( 'https://x.example/a.png')\">"))
        self.assertFalse(mime.has_remote_content("<img src='cid:a'><a href='https://x.example/'>x</a>"))
        hidden = mime.build_view_html(htm("<img src='https://x.example/a.png'>"), False, False)
        self.assertIn("img-src data: cid: ;", hidden)

    def test_plain_letters_follow_dark(self):
        self.assertIsNotNone(mime.plain_looking("<div style='color:black;font-size:12pt'>Hi <a href='x'>there</a></div>"))
        self.assertIsNotNone(mime.plain_looking("<p style='color: rgb(0, 0, 0); background-color: #fff'>Hi</p>"))
        self.assertIsNone(mime.plain_looking("<p style='color:#336699'>Hi</p>"))
        self.assertIsNone(mime.plain_looking("<table bgcolor=white><td>Hi</table>"))
        self.assertIsNone(mime.plain_looking("<style>.x{background:#eee}</style><p>Hi</p>"))
        self.assertIsNone(mime.plain_looking("<img src='cid:x'>"))

    def test_older_messages_fold(self):
        reply = "\nIn-Reply-To: <a@b>"
        src = "<div>Yes, see you then.</div><div class=\"gmail_quote\"><blockquote>Shall we meet?</blockquote></div>"
        page = mime.build_view_html(htm(src, reply), False, False, fold=True)
        self.assertIn("Show the older messages", page)
        self.assertIn("Shall we meet?", page)
        self.assertNotIn("Show the older", mime.build_view_html(htm(src, reply), False, False))
        self.assertNotIn("Show the older", mime.build_view_html(htm(src), False, False, fold=True))      # not a reply
        fwd = "<div>FYI</div><div class=\"gmail_quote\">---------- Forwarded message ---------<br>From: x</div>"
        self.assertNotIn("Show the older", mime.build_view_html(htm(fwd, reply), False, False, fold=True))
        only = "<div class=\"gmail_quote\">All there is</div>"
        self.assertNotIn("Show the older", mime.build_view_html(htm(only, reply), False, False, fold=True))
        pm = msg("From: a@b.example" + reply, "Yes!\n\nOn Monday, Sipho wrote:\n> Shall we\n> meet\n> today?\n")
        page = mime.build_view_html(pm, False, False, fold=True)
        self.assertRegex(page, r"Yes!\s+<details><summary>Show the older messages</summary>On Monday")


class Making(unittest.TestCase):
    def test_hidden_people_stay_hidden(self):
        args = (Account, [("", "a@x.example")], [], [("", "secret@x.example")], "Hi", "Body", [])
        m, to = mime.build_message(*args)
        self.assertNotIn(b"secret", m.as_bytes())
        self.assertEqual(to, ["a@x.example", "secret@x.example"])
        m, _ = mime.build_message(*args, draft=True)
        self.assertEqual(mime.ParsedMessage(m.as_bytes()).bcc, [("", "secret@x.example")])

    def test_names_and_files_survive(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "Prys, lys Ünë.pdf")
            with open(path, "wb") as f:
                f.write(b"%PDF-1")
            m, _ = mime.build_message(Account, [("Mokoena, Thandi", "t@x.example"), ("Zoë", "z@x.example")], [], [],
                                      "Môre!\nBcc: x@y", "Hallo", [path])
        pm = mime.ParsedMessage(m.as_bytes())
        self.assertEqual(pm.to, [("Mokoena, Thandi", "t@x.example"), ("Zoë", "z@x.example")])
        self.assertEqual(pm.subject, "Môre! Bcc: x@y")
        self.assertEqual([(a.filename, a.data) for a in pm.visible_attachments], [("Prys, lys Ünë.pdf", b"%PDF-1")])
        self.assertEqual(pm.bcc, [])

    def test_long_conversation(self):
        refs = " ".join(f"<{'x' * 70}{i}@b.example>" for i in range(60))
        m, _ = mime.build_message(Account, [("", "a@x.example")], [], [], "s", "b", [], in_reply_to="<last@b.example>", references=refs)
        pm = mime.ParsedMessage(m.as_bytes())
        ids = pm.references.split()
        self.assertEqual((ids[0][-13:], ids[-1], len(ids)), ("x0@b.example>", "<last@b.example>", 14))
        self.assertEqual(pm.in_reply_to, "<last@b.example>")

    def test_picture_inside(self):
        pic = base64.b64encode(b"\x89PNG\r\n\x1a\n").decode()
        m, _ = mime.build_message(Account, [("", "a@x.example")], [], [], "s", "b", [], body_html=f'<p>Hi</p><img src="data:image/png;base64,{pic}">')
        pm = mime.ParsedMessage(m.as_bytes())
        self.assertEqual(pm.visible_attachments, [])
        self.assertIn("data:image/png;base64," + pic, mime.cid_to_data(pm, pm.html))


class Safety(unittest.TestCase):
    def test_files(self):
        for name, risk in (("a.pdf", ""), ("a.pdf.exe", "disguised"), ("setup.exe", "program"), ("in‮fdp.exe", "disguised"),
                           ("a.docm", "macro"), ("a.zip", "packed"), ("Statement.html", "page"), ("photo.jpg   .scr", "disguised"), ("", "")):
            self.assertEqual(mime.attachment_risk(name), risk, name)

    def test_names_on_disk(self):
        for name in ("../../etc/passwd", "a\\b:c*.pdf", "CON.txt", "", "...", "x" * 300 + ".pdf", "a‮b.pdf"):
            got = mime.safe_name(name)
            self.assertTrue(got and len(got) <= 125)
            self.assertNotRegex(got, r'[\\/:*?"<>|‮]')
            self.assertNotIn(got.lower(), ("con.txt", ".", ".."))

    def test_links(self):
        w = mime.link_warning
        self.assertEqual(w("https://www.example.co.za/x", "www.example.co.za"), "")
        self.assertIn("really goes to", w("https://evil.example/", "www.mybank.co.za"))
        self.assertIn("number address", w("http://192.168.1.1/"))
        self.assertIn("look-alike", w("https://xn--pple-43d.com/"))
        self.assertIn("made to look like", w("https://www.mybank.co.za@evil.example/login"))

    def test_unsubscribe(self):
        def f(head):
            return msg("From: a@b.example\n" + head, "x").unsubscribe()
        self.assertEqual(f("List-Unsubscribe: <mailto:out@x.example?subject=stop%20it>, <https://x.example/u?a=1>\n"
                           "List-Unsubscribe-Post: List-Unsubscribe=One-Click"), ("click", "https://x.example/u?a=1"))
        self.assertEqual(f("List-Unsubscribe: <mailto:out@x.example?subject=stop%20it>")[:3], ("mail", "out@x.example", "stop it"))
        self.assertEqual(f("List-Unsubscribe: <https://x.example/u>"), ("web", "https://x.example/u"))
        for bad in ("<https://192.168.1.1/u>", "<https://localhost/u>", "<file:///etc/passwd>", "<https://[::1]/>", "<https://router.lan/x>"):
            self.assertIsNone(f("List-Unsubscribe: " + bad), bad)
        self.assertIsNone(f("X: y"))


ICS = """BEGIN:VCALENDAR
METHOD:REQUEST
BEGIN:VTIMEZONE
TZID:Somewhere Else
BEGIN:STANDARD
DTSTART:16010101T000000
TZOFFSETFROM:+0500
TZOFFSETTO:+0500
END:STANDARD
END:VTIMEZONE
BEGIN:VEVENT
UID:123@x
SEQUENCE:2
SUMMARY:Staff meeting\\, Durban
 \\, and more
DTSTART;TZID=%s:20301217T100000
DTEND;TZID=%s:20301217T113000
LOCATION:Protea Lodge\\; room 2
ORGANIZER;CN="Mokoena, Thandi":mailto:thandi@example.co.za
ATTENDEE;CN=Kobus;PARTSTAT=NEEDS-ACTION;RSVP=TRUE:mailto:Kobus@example.co.za
RRULE:FREQ=WEEKLY;INTERVAL=2
BEGIN:VALARM
DESCRIPTION:Reminder
END:VALARM
END:VEVENT
END:VCALENDAR
"""


class Invitations(unittest.TestCase):
    def setUp(self):
        import time
        self._tz = os.environ.get("TZ")
        if hasattr(time, "tzset"):
            os.environ["TZ"] = "Africa/Johannesburg"
            time.tzset()
        elif time.timezone != -7200:
            self.skipTest("the clock of this computer isn't in South Africa, and Windows can't pretend that it is")

    def tearDown(self):
        import time
        os.environ.pop("TZ", None)
        if self._tz:
            os.environ["TZ"] = self._tz
        if hasattr(time, "tzset"):
            time.tzset()

    def test_read(self):
        inv = invites.read(ICS.replace("\n", "\r\n") % (("South Africa Standard Time",) * 2))
        self.assertEqual((inv.about, inv.place, inv.repeats), ("Staff meeting, Durban, and more", "Protea Lodge; room 2", "Every 2 weeks"))
        self.assertEqual(inv.when(), "Tuesday 17 December 2030, 10:00 to 11:30")
        self.assertEqual(inv.host, ("Mokoena, Thandi", "thandi@example.co.za"))
        self.assertTrue(inv.wants_answer)
        self.assertEqual(invites.read(ICS % (("Somewhere Else",) * 2)).when(), "Tuesday 17 December 2030, 07:00 to 08:30")
        self.assertIsNone(invites.read(""))
        self.assertIsNone(invites.read("BEGIN:VCALENDAR\nEND:VCALENDAR"))

    def test_whole_days(self):
        src = "BEGIN:VCALENDAR\nBEGIN:VEVENT\nSUMMARY:Market\nDTSTART;VALUE=DATE:20301221\nDTEND;VALUE=DATE:%s\nEND:VEVENT\nEND:VCALENDAR"
        self.assertEqual(invites.read(src % "20301222").when(), "Saturday 21 December 2030")
        self.assertEqual(invites.read(src % "20301223").when(), "Saturday 21 December 2030 to Sunday 22 December 2030")

    def test_answer(self):
        inv = invites.read(ICS % (("Africa/Johannesburg",) * 2))
        m, to = invites.answer(inv, Account, "yes")
        self.assertEqual(to, ["thandi@example.co.za"])
        pm = mime.ParsedMessage(m.as_bytes())
        self.assertEqual(pm.subject, "Accepted: Staff meeting, Durban, and more")
        cal = pm.calendar.replace("\n ", "")
        self.assertIn("METHOD:REPLY", cal)
        self.assertIn('ATTENDEE;PARTSTAT=ACCEPTED;CN="Kobus du Toit":mailto:Kobus@example.co.za', cal)
        self.assertIn("UID:123@x", cal)
        self.assertIn("SEQUENCE:2", cal)
        self.assertTrue(all(len(x.encode()) <= 75 for x in pm.calendar.split("\n")))
        back = invites.read(pm.calendar)
        self.assertEqual(back.guests[0][2], "ACCEPTED")
        self.assertFalse(back.wants_answer)

    def test_in_a_message(self):
        pm = msg(MIXED.replace("mixed", "alternative"), "--B\nContent-Type: text/plain\n\nPlease come\n--B\n"
                 "Content-Type: text/calendar; method=REQUEST\n\n" + ICS % (("UTC",) * 2) + "\n--B--\n")
        self.assertEqual(pm.visible_attachments, [])
        self.assertEqual(invites.find(pm).when(), "Tuesday 17 December 2030, 12:00 to 13:30")


class FileNamesAndLinks(unittest.TestCase):
    def test_shown_names(self):
        for raw, want in (("../../.bashrc", ".bashrc"), ("C:\\Windows\\evil.txt", "evil.txt"), ("holiday\u202egpj.exe", "holidaygpj.exe"),
                          ("Invoice 12/2026.pdf", "Invoice 12-2026.pdf"), ("report.pdf      .exe", "report.pdf .exe"),
                          ("\\\\srv\\share\\x.doc", "x.doc"), ("Rekening D\u00e9sir\u00e9.pdf", "Rekening D\u00e9sir\u00e9.pdf"),
                          ("~/x/y.txt", "y.txt"), ("", ""), ("/", ""), ("\U0001F468\u200d\U0001F469.png", "\U0001F468\u200d\U0001F469.png")):
            self.assertEqual(mime.shown_name(raw), want)

    def test_every_word_of_a_link_counts(self):
        page = ('<a href="https://evil.example/x">click here</a> <a href="https://evil.example/x">www.fnb.co.za</a> '
                '<a href="https:/evil.example">https://www.absa.co.za</a> <a href="HTTPS://Evil.Example/A b">standardbank.co.za</a>'
                '<a href="https://fnb.xyz/login">https://www.fnb.co.za</a><a href="https://www.fnb.co.za/login">fnb.co.za</a> '
                '<a href="https://secure.fnb.co.za">www.fnb.co.za')
        said = mime.link_texts(page)

        def warned(uri):
            return any(mime.link_warning(uri, w) for w in said.get(mime.plain_address(uri), []))
        for uri in ("https://evil.example/x", "https://evil.example/", "https://evil.example/a%20b", "https://fnb.xyz/login"):
            self.assertTrue(warned(uri), uri)
        for uri in ("https://www.fnb.co.za/login", "https://secure.fnb.co.za/"):
            self.assertFalse(warned(uri), uri)

    def test_widest(self):
        for page, want in (("<table width=600>", 600), ("<table width='100%'><td style=\"padding:3px;width:640px\">", 640),
                           ("<table style='max-width:700px;width:100%'>", 0), ("<p>hello", 0)):
            self.assertEqual(mime.widest(page), want)

    def test_hostile_pages_are_quick(self):
        start = time.monotonic()
        for page in ("<table " * 60000, "<table " + " width" * 60000, "<td width=" * 50000, "<a href=x>" * 50000, "<a " * 90000):
            mime.widest(page)
            mime.link_texts(page)
        self.assertLess(time.monotonic() - start, 6)


if __name__ == "__main__":
    unittest.main()
