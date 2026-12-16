"""What goes into a message and what comes out: addresses, copies of other people's mail, plain text, dates."""
import struct
import sys
import time
import unittest
from datetime import datetime
from email import message_from_bytes
from email.utils import parsedate_to_datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from dadsfam_mail import addresses, mx, times                                                 # noqa: E402
from dadsfam_mail.clean import for_mail, html_to_plain, own_words, sanitize, text_to_html, unwrap, wrap_for_mail      # noqa: E402
from dadsfam_mail.copies import merged, with_looks                                            # noqa: E402

SAMPLES = Path(__file__).resolve().parent / "samples"


class Addresses(unittest.TestCase):
    def test_whatever_people_paste(self):
        for words, want in (
                ("thandi@x.co", [("", "thandi@x.co")]),
                ("Thandi <thandi@x.co>; piet@y.co.za", [("Thandi", "thandi@x.co"), ("", "piet@y.co.za")]),
                ('"Mokoena, Thandi" <t@x.co>', [("Mokoena, Thandi", "t@x.co")]),
                ("Mokoena, Thandi <t@x.co>", [("Mokoena, Thandi", "t@x.co")]),
                ("a@x.co\nb@x.co,c@x.co", [("", "a@x.co"), ("", "b@x.co"), ("", "c@x.co")]),
                ("a@x.co b@x.co", [("", "a@x.co"), ("", "b@x.co")]),
                ("Thandi thandi@x.co", [("Thandi", "thandi@x.co")]),
                ("mailto:a@x.co", [("", "a@x.co")]),
                ("a@x.co <a@x.co>", [("", "a@x.co")]),
                ("", [])):
            with self.subTest(words=words):
                self.assertEqual((want, []), addresses.parse(words))

    def test_not_an_address(self):
        for words in ("thandi", "thandi@", "@x.co", "a@b", "a..b@x.co", "a@x..co", ".a@x.co", "a b@"):
            with self.subTest(words=words):
                good, bad = addresses.parse(words)
                self.assertEqual([], good)
                self.assertTrue(bad)

    def test_slips(self):
        for wrong, right in (("t@gmial.com", "t@gmail.com"), ("t@gmail.con", "t@gmail.com"), ("t@hotmal.com", "t@hotmail.com"),
                             ("t@webmail.co.zs", "t@webmail.co.za"), ("t@shop.co.zaa", "t@shop.co.za"), ("t@outlok.com", "t@outlook.com")):
            self.assertEqual(right, addresses.slip(wrong))
        for fine in ("t@gmail.com", "t@ymail.com", "t@mail.com", "t@gmx.com", "t@myshop.co.za", "t@example.org", "t@live.co.za"):
            self.assertIsNone(addresses.slip(fine), fine)


class Copies(unittest.TestCase):
    """An answer or a forwarded message holds a copy of somebody's mail. 1.7.0 lost everything that was in its style sheet."""

    def test_the_strongest_wins(self):
        self.assertEqual({"margin": "0 auto", "color": "blue"}, merged(["color: red; margin:0 auto", "COLOR:blue!important", "color:green"]))
        self.assertEqual({"font": "12px 'A;B', serif", "color": "red"}, merged(["font:12px 'A;B', serif;color:red"]))

    def test_style_sheet_comes_along(self):
        page = ("<html><head><style>p.x{color:#1d6f5c;margin:0} #n{font-weight:bold} @media (max-width:500px){p{font-size:40px}}</style></head>"
                "<body bgcolor='#f2f4f8' text='#333333'><p class=x id=n style='margin:4px'>Hello</p></body></html>")
        got = sanitize(with_looks(page))
        self.assertIn("color: #1d6f5c", got)
        self.assertIn("font-weight: bold", got)
        self.assertIn("margin: 4px", got)
        self.assertNotIn("40px", got)                        # that was for phones
        self.assertIn("background-color: #f2f4f8", got)
        self.assertIn("color: #333333", got)

    def test_hidden_parts_stay_out(self):
        got = sanitize(with_looks("<style>.pre{display:none}.m{display:none}@media(max-width:400px){.m{display:block}}</style>"
                                  "<div class=pre>secret</div><p>shown</p><div class=m>phones only</div>"))
        self.assertNotIn("secret", got)
        self.assertNotIn("phones only", got)
        self.assertIn("shown", got)

    def test_every_sample_keeps_its_words(self):
        for f in sorted(SAMPLES.glob("*.html")):
            if f.stem == "hostile":
                continue
            with self.subTest(sample=f.stem):
                src = f.read_text()
                copy = with_looks(src)
                a = [w for w in html_to_plain(sanitize(copy)).split() if w.isalpha()]
                b = {w for w in html_to_plain(sanitize(src)).split() if w.isalpha()}
                self.assertGreater(len(a), 20)
                self.assertGreaterEqual(len(set(a) & b), 0.9 * len(set(a)))

    def test_nothing_that_runs_or_loads(self):
        bad = ("<style>@import url(https://x.example/a.css); p{background:#123456 url(https://x.example/b.png);position:fixed;top:0}"
               "a{background-image:url(https://x.example/c.png)}</style><script>alert(1)</script><p onclick='x()'>a</p>"
               "<a href='javascript:alert(1)'>b</a><iframe src='https://x.example'></iframe><svg onload=alert(1)><form action='https://x.example'>"
               "<input name=p><img src='https://x.example/p.gif' width=1 height=1><img src=x onerror=alert(1)>"
               "<p style='width:expression(alert(1));margin:-50px;background:url(//x.example/z)'>c</p><xmp><script>alert(2)</script></xmp>")
        for pictures in ("none", "all"):
            got = sanitize(with_looks(bad), pictures).lower()
            for word in ("script", "onclick", "onerror", "onload", "url(", "x.example", "javascript", "iframe", "svg", "form", "position", "expression",
                         "-50px", "@import"):
                self.assertNotIn(word, got)
        self.assertIn("background: #123456", sanitize(with_looks(bad)))

    def test_closing_tags_cant_get_out(self):
        got = sanitize(with_looks("</div></blockquote></body></html><p>still inside"))
        self.assertEqual(got.count("<div"), got.count("</div>"))
        self.assertNotIn("</blockquote>", got)

    def test_hostile_mail_doesnt_hold_things_up(self):
        for bad in ("a:b;" * 100_000, "<style>" + "a{color:red}" * 40_000 + "</style>" + "<a>" * 10_000,
                    "<style>" + "* * * * *{color:red}" * 3000 + "</style>" + "<p>" * 5000, "<p style='" + "a:b;" * 50_000 + "'>x",
                    "<div>" * 50_000, "<p style='a:(" + ";" * 200_000 + "'>x"):
            t = time.perf_counter()
            sanitize(with_looks(bad))
            self.assertLess(time.perf_counter() - t, 6, bad[:20])


class Sending(unittest.TestCase):
    def test_wrapped_and_unwrapped(self):
        body = 'Hello<div><br></div><blockquote type="cite">before</blockquote>'
        page = wrap_for_mail(for_mail(body), "georgia", 17)
        self.assertIn("Georgia", page)
        self.assertIn("17px", page)
        self.assertEqual(body, unwrap(page))

    def test_web_addresses_become_links(self):
        self.assertIn('<a href="https://x.example/?a=1&amp;b=2">', for_mail("see https://x.example/?a=1&amp;b=2 now"))

    def test_plain_twin(self):
        html = ("Hi<div><br></div><ul><li>one</li><li>two</li></ul><ol><li>a</li><li>b</li></ol><p>See <a href='https://x.example/y'>the page</a></p>"
                "<blockquote type=\"cite\">older<br>words</blockquote>")
        got = html_to_plain(html)
        for part in ("Hi\n", "• one\n", "1. a\n2. b\n", "the page (https://x.example/y)", "> older\n> words"):
            self.assertIn(part, got)

    def test_own_words(self):
        self.assertEqual("Yes please", own_words('Yes please<div class="dfm-sig">--<br>Nomsa</div><div class="dfm-head">On Monday, Piet wrote:</div>'
                                                 '<blockquote type="cite">Coffee?</blockquote>'))
        self.assertEqual("", own_words('<div><br></div><div class="dfm-sig">--<br>Nomsa</div>'))

    def test_plain_words_for_the_editor(self):
        self.assertEqual("a &lt;b&gt;<br>&nbsp; c", text_to_html("a <b>\n   c").replace("&nbsp;&nbsp;", "&nbsp;"))

    def test_new_date(self):
        from dadsfam_mail.outbox import with_date
        when = datetime(2026, 12, 24, 8, 0).timestamp()
        for raw in (b"From: a@b.co\r\nDate: Tue, 01 Dec 2026 08:00:00 +0200\r\nSubject: Date: today\r\n\r\nDate: not this one\r\n",
                    b"From: a@b.co\nSubject: no date\n\nDate: not this one\n",
                    b"Date: Tue, 01 Dec 2026\n 08:00:00 +0200\nFrom: a@b.co\n\nDate: not this one\n"):
            new = with_date(raw, when)
            m = message_from_bytes(new)
            self.assertEqual(when, parsedate_to_datetime(m["Date"]).timestamp())
            self.assertEqual(1, len(m.get_all("Date")))
            self.assertEqual("a@b.co", m["From"])
            self.assertEqual(b"Date: not this one", m.get_payload().encode().strip())


class Times(unittest.TestCase):
    def test_quiet_time(self):
        night = {"quiet_on": True, "quiet_from": 22, "quiet_to": 7}
        lunch = {"quiet_on": True, "quiet_from": 12, "quiet_to": 14}
        at = [datetime(2026, 12, 16, h, 30) for h in range(24)]
        self.assertEqual([0, 1, 2, 3, 4, 5, 6, 22, 23], [t.hour for t in at if times.is_quiet(night, t)])
        self.assertEqual([12, 13], [t.hour for t in at if times.is_quiet(lunch, t)])
        self.assertFalse(any(times.is_quiet({**night, "quiet_on": False}, t) for t in at))

    def test_choices_are_in_the_future_and_in_order(self):
        for day in range(14, 21):
            for hour in range(24):
                now = datetime(2026, 12, day, hour, 47)
                got = times.choices(now)
                stamps = [t for _w, _s, t in got]
                self.assertEqual(sorted(set(stamps)), stamps)
                self.assertGreater(stamps[0], now.timestamp())
                self.assertGreaterEqual(len(got), 2)           # (on Sunday evening "next week" is tomorrow)


class MailHosts(unittest.TestCase):
    @staticmethod
    def answer(*hosts):
        def name(n):
            return b"".join(bytes([len(p)]) + p.encode() for p in n.split(".")) + b"\0"
        out = struct.pack(">HHHHHH", 7, 0x8180, 1, len(hosts), 0, 0) + name("shop.example") + struct.pack(">HH", 15, 1)
        for n, h in hosts:
            out += b"\xc0\x0c" + struct.pack(">HHIH", 15, 1, 60, len(name(h)) + 2) + struct.pack(">H", n) + name(h)
        return out

    def test_reads_an_answer(self):
        self.assertEqual([(10, "alt.aspmx.l.google.com"), (1, "aspmx.l.google.com")],
                         mx._read(self.answer((10, "alt.aspmx.l.google.com"), (1, "aspmx.l.google.com"))))

    def test_who_it_is(self):
        for host, want in (("aspmx.l.google.com", "gmail"), ("shop-example.mail.protection.outlook.com", "outlook"), ("mail.shop.example", ""),
                           ("notgoogle.com", ""), ("google.com.evil.example", "")):
            with mock.patch.object(mx, "mail_hosts", return_value=[host]):
                self.assertEqual(want, mx.provider("shop.example"), host)

    def test_rubbish(self):
        for data in (b"", b"\0" * 12, self.answer((1, "a.example"))[:40], b"\0\7\x81\x80\0\1\0\1\0\0\0\0\xc0\x0c\0\x0f\0\1"):
            with mock.patch.object(mx, "_ask", side_effect=lambda *_a, d=data: mx._read(d)), mock.patch.object(sys, "platform", "linux"):
                self.assertEqual("", mx.provider("shop.example"))


if __name__ == "__main__":
    unittest.main()
