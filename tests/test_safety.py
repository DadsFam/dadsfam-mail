"""The holes found in the 2.1.0 safety check stay closed: files that come with mail, sending, settings
shared through the mailbox, the mail-server lookup, Shield, the Evolution import and the launchers."""
import base64
import hashlib
import json
import os
import ssl
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
HOME = tempfile.mkdtemp(prefix="dfm-safety-")
for name, sub in (("XDG_CONFIG_HOME", "/c"), ("XDG_DATA_HOME", "/d"), ("XDG_CACHE_HOME", "/k")):
    os.environ.setdefault(name, HOME + sub)
from dadsfam_mail import certpins, mime, providers, settingssync, smtp, spam   # noqa: E402
from dadsfam_mail.config import Account                                         # noqa: E402
from dadsfam_mail.errors import SmtpSettingsError                               # noqa: E402
from tests import fakemail                                                      # noqa: E402


class Files(unittest.TestCase):
    def test_a_long_name_never_becomes_a_program(self):
        """2.0.0 cut "<116 letters>.executive-summary" to "<116 letters>.exe" and opened it with one click."""
        for tail in (".executive-summary", ".exe-cutive", ".js-and-more-words", ".hta" + "x" * 40, ".lnk.but-this-is-long"):
            for lead in (116, 117, 118, 119, 120):
                name = "A" * (lead - len(tail.split(".")[1][:3]) - 1) + tail
                written = mime.safe_name(name)
                self.assertLessEqual(len(written), 120)
                self.assertEqual(mime.attachment_risk(written), mime.attachment_risk(name) if mime.attachment_risk(written) else "",
                                 (name, written))
                self.assertNotIn(mime.attachment_risk(written), ("program", "disguised"), (name, written))
        # every cut of every length, against every risky ending
        for ext in sorted(mime._PROGRAMS):
            for n in range(100, 130):
                name = ("B" * n)[:n - len(ext) - 1] + "." + ext + ".z" + "q" * 20
                written = mime.safe_name(name)
                self.assertFalse(written.lower().endswith("." + ext) and not name.lower().endswith("." + ext), (name, written))

    def test_a_long_name_keeps_its_ending(self):
        self.assertTrue(mime.safe_name("x" * 300 + ".pdf").endswith(".pdf"))
        self.assertEqual(len(mime.safe_name("x" * 300 + ".pdf")), 120)
        long_exe = mime.safe_name("y" * 300 + ".exe")
        self.assertTrue(long_exe.endswith(".exe"))
        self.assertEqual(mime.file_risk("y" * 300 + ".exe"), "program")

    def test_the_written_name_counts(self):
        with mock.patch.object(mime, "safe_name", lambda name, other="File": "evil.exe"):
            self.assertEqual(mime.file_risk("harmless.txt"), "program")

    def test_more_kinds(self):
        for name, risk in (("connect.rdp", "program"), ("nice.theme", "program"), ("root.cer", "program"),
                           ("app.appinstaller", "program"), ("db.accde", "program"), ("old.doc", "macro"),
                           ("sums.xls", "macro"), ("talk.ppt", "macro"), ("new.docx", ""), ("new.xlsx", ""), ("a.pdf", "")):
            self.assertEqual(mime.attachment_risk(name), risk, name)

    def test_dots_and_spaces_at_the_end_hide_nothing(self):
        """Windows drops dots and spaces at the end of a name: "Statement.pdf .exe. ." is saved as a program."""
        for name in ("Statement.pdf .exe. .", "run.js. .", "a.lnk. .", "setup.msi . .", "x.hta . . . . .", "y.scr.\t"):
            self.assertIn(mime.attachment_risk(name), ("program", "disguised"), name)
            self.assertIn(mime.file_risk(name), ("program", "disguised"), name)
        self.assertEqual(mime.attachment_risk("Statement.pdf .exe. ."), "disguised")

    def test_windows_never_starts_a_program_by_hand(self):
        from dadsfam_mail.winsupport import winopen

        class Sys:
            @staticmethod
            def reg(*a):
                return "WSHFile"

            @staticmethod
            def assoc_command(*a):
                return r'"C:\Windows\System32\WScript.exe" "%1"'

            @staticmethod
            def subkeys(*a):
                return []

            @staticmethod
            def which(x):
                return None

            @staticmethod
            def expand(x):
                return x
        with mock.patch.object(winopen, "_prog_command", lambda sys_, progid: r'"C:\Windows\System32\WScript.exe" "%1"'):
            self.assertEqual(winopen.plan(Sys, r"C:\Users\x\cache\open-1\letter.js"), [])
            self.assertEqual(winopen.plan(Sys, r"C:\Users\x\cache\open-1\invoice.pdf.exe"), [])


def _mail(html, parts=()):
    """A mail with an HTML text and inline parts (content type, content id, data)."""
    from email.message import EmailMessage
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = "a@example.org", "b@example.org", "pictures"
    m.set_content("plain")
    m.add_alternative(html, subtype="html")
    html_part = m.get_payload()[1]
    for kind, cid, data in parts:
        html_part.add_related(data, maintype="image", subtype="png", cid=f"<{cid}>")
        html_part.get_payload()[-1].replace_header("Content-Type", kind)
    return mime.ParsedMessage(m.as_bytes())


class MailDisplay(unittest.TestCase):
    def test_a_picture_type_cant_write_into_the_page(self):
        bad = 'image/x"><link rel=preconnect href=https:&#47&#47tracker.example><b x="'
        pm = _mail('<p>Hi</p><img src="cid:pic1">', [(bad, "pic1", b"\x89PNG\r\n\x1a\n" + b"\0" * 20)])
        page = mime.build_view_html(pm, dark=False, allow_remote=False)
        self.assertNotIn("tracker.example", page)
        self.assertNotIn("<link", page.lower())
        self.assertIn("data:application/octet-stream;base64,", page)
        self.assertNotIn("tracker.example", mime.cid_to_data(pm, '<img src="cid:pic1">'))
        good = _mail('<img src="cid:p2">', [("image/png", "p2", b"\x89PNG\r\n\x1a\n" + b"\0" * 20)])
        self.assertIn("data:image/png;base64,", mime.build_view_html(good, dark=False, allow_remote=False))

    def test_one_picture_asked_for_again_and_again(self):
        data = b"\x89PNG\r\n\x1a\n" + os.urandom(30_000)
        pm = _mail('<img src="cid:a">' * 5000, [("image/png", "a", data)])
        with mock.patch.object(mime, "INLINE_ROOM", 1_000_000):
            page = mime.build_view_html(pm, dark=False, allow_remote=False)
        self.assertLess(len(page), 1_200_000)
        self.assertGreater(page.count("data:image/png;base64,"), 10)

    def test_unfinished_tags_dont_freeze_the_app(self):
        import time
        for unit in ("<style ", "<script ", "<table ", "<title ", "<head ", "< a", "<img ", "<div "):
            src = unit * (300_000 // len(unit))
            t = time.monotonic()
            mime.html_to_text(src)
            mime.safe_html(src)
            mime.plain_looking(src)
            mime._QUOTE.search(src)
            self.assertLess(time.monotonic() - t, 3.0, unit)

    def test_cutting_blocks_works_as_before(self):
        import re
        old = re.compile(r"<(script|style|head|title)\b.*?</\1\s*>", re.S | re.I)
        for s in ("<html><head><title>T</title><style>a{}</style></head><body><p>Hi</p><script>x()</script></body></html>",
                  "<p>a</p><script>1</script><script>2<script>3</script>4", "<STYLE>x</style >y<style>z",
                  "<scripts>no</scripts><script>yes</script>", "<style>a</style><script>b", "", "plain words"):
            self.assertEqual(mime.cut_blocks(s, ("script", "style", "head", "title")), old.sub(" ", s), s)
        self.assertEqual(mime.html_to_text("<p>Hello <b>there</b></p><style>p{}</style>").strip(), "Hello there")


class WindowsPictures(unittest.TestCase):
    def setUp(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("dfm_pictures", ROOT / "dadsfam_mail" / "winsupport" / "html" / "pictures.py")
        self.pictures = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.pictures)

    @staticmethod
    def tiff(w, h, little=True, short=True):
        import struct
        e = "<" if little else ">"
        out = (b"II*\0" if little else b"MM\0*") + struct.pack(e + "I", 8) + struct.pack(e + "H", 2)
        for tag, v in ((0x100, w), (0x101, h)):
            out += struct.pack(e + "HHI", tag, 3, 1) + struct.pack(e + "H", v) + b"\0\0" if short else struct.pack(e + "HHII", tag, 4, 1, v)
        return out + b"\0" * 4

    def test_a_tiff_says_how_big_it_is(self):
        m = self.pictures.measure
        self.assertEqual(m(self.tiff(640, 480)), ("tiff", 640, 480, 1))
        self.assertEqual(m(self.tiff(23000, 23000, short=False)), ("tiff", 23000, 23000, 1))
        self.assertEqual(m(self.tiff(100, 50, little=False)), ("tiff", 100, 50, 1))

    def test_an_icon_with_a_big_png_inside(self):
        import struct
        png = b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", 30000, 30000)
        ico = b"\0\0\1\0" + struct.pack("<H", 1) + bytes(4) + struct.pack("<HHII", 1, 32, len(png), 22) + png
        self.assertEqual(self.pictures.measure(ico), ("ico", 30000, 30000, 1))

    def test_nothing_is_said_to_a_home_address(self):
        """The check where a connection went comes before encryption starts: a router hears nothing."""
        import socket
        import ssl
        import threading
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        got = []

        def serve():
            c, _a = srv.accept()
            c.settimeout(3)
            with c:
                got.append(c.recv(100))
        t = threading.Thread(target=serve)
        t.start()
        conn = self.pictures._Https("127.0.0.1", srv.getsockname()[1], context=ssl.create_default_context(), timeout=3)
        with self.assertRaises(OSError):
            conn.connect()
        t.join()
        srv.close()
        self.assertEqual(got, [b""])

    def test_huge_pictures_are_never_decoded(self):
        class Pic:
            state = ""
        for data in (self.tiff(23000, 23000, short=False), self.tiff(0, 0)):
            pic = Pic()
            self.assertFalse(self.pictures.decode(pic, data))
            self.assertEqual(pic.state, "failed")


class MoreDisplay(unittest.TestCase):
    def test_hidden_words_in_a_link_dont_count(self):
        for hide in ('style="display:none"', 'style="font-size:0"', 'style="font-size: 0px !important"', "hidden", 'style="opacity:0"'):
            html = f'<a href="https://trick.example/x">https://www.mybank.co.za<span {hide}>.trick.example</span></a>'
            words = mime.link_texts(html)[mime.plain_address("https://trick.example/x")]
            self.assertEqual(words, ["https://www.mybank.co.za"], hide)
            self.assertTrue(mime.link_warning("https://trick.example/x", words[0]), hide)

    def test_link_words_as_before(self):
        self.assertEqual(mime.link_texts('<a href="https://a.example">Click <b>here</b></a>'), {"https://a.example": ["Click here"]})
        self.assertEqual(mime.link_texts('<a href="https://shop.example/">shop.example<br>now</a>'),
                         {mime.plain_address("https://shop.example/"): ["shop.example now"]})
        self.assertEqual(mime.link_texts('<a href="https://x.example">' + "<span>" * 1000 + "words" + "</span>" * 1000 + "</a>"),
                         {"https://x.example": ["words"]})

    def test_only_web_and_mail_addresses_open(self):
        from dadsfam_mail import ui_util
        opened = []
        with mock.patch.object(ui_util, "_windows_open", lambda *a: opened.append(a[0])), \
                mock.patch.object(ui_util, "Gtk", mock.Mock(UriLauncher=mock.Mock(new=lambda u: opened.append(u)))), \
                mock.patch.object(sys, "platform", "win32"):
            for uri in ("tel:123", "file:///C:/Windows/System32/calc.exe", "ms-settings:", "search-ms:query=x", "javascript:x"):
                ui_util.open_uri(uri)
            ui_util.open_uri("https://example.org/")
        self.assertEqual(opened, ["https://example.org/"])

    def test_home_guard_rules(self):
        """The Linux viewer's rules for pictures (WebKit's own rules, checked here with Python's)."""
        import ast
        import re
        src = (ROOT / "dadsfam_mail" / "bodyview.py").read_text()
        where = next(ast.literal_eval(n.value) for n in ast.walk(ast.parse(src))
                     if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "WHERE")
        self.assertFalse([w for w in where if "|" in w or "{" in w], "WebKit's rules have no | and no {n}")
        rules = [re.compile("^https?://" + w, re.I) for w in where]
        blocked = lambda u: any(r.search(u) for r in rules)
        for u in ("http://localhost./x", "http://localhost.localdomain:80/x", "http://localhost4.localdomain4/x", "http://fritz.box/",
                  "http://speedport.ip/", "http://www.routerlogin.net/", "http://printer.local./x", "http://nas.home.arpa./",
                  "http://router./x", "http://router/x", "http://10.0.0.1/", "http://[::1]/"):
            self.assertTrue(blocked(u), u)
        for u in ("https://example.com/a.png", "https://www.box.com/x", "https://box.com/x", "https://my.ip.example.com/x",
                  "https://www.home.co.za/a", "https://localhost.example.com/x", "https://routerlogin.example.com/"):
            self.assertFalse(blocked(u), u)


class Sending(unittest.TestCase):
    """With "Accept my server's certificate" on, a server DadsFam Mail tries by itself must show a known certificate."""

    def setUp(self):
        self.srv = fakemail.MailServer()
        crt, _ = fakemail.test_certificate()
        with open(crt, encoding="ascii") as f:
            self.fp = hashlib.sha256(ssl.PEM_cert_to_DER_cert(f.read())).hexdigest()
        self.a = Account(id="acc-safety", email="me@example.org", imap_host="127.0.0.1", imap_port=self.srv.imap_port,
                         imap_security="ssl", smtp_host="127.0.0.1", smtp_port=self.srv.smtp_port,
                         smtp_security="ssl", allow_untrusted=True)
        self.pins = Path(tempfile.mkdtemp(prefix="dfm-pins-")) / "certificates.json"
        p = mock.patch.object(certpins, "_FILE", self.pins)
        p.start()
        self.addCleanup(p.stop)

    def attempt(self, fallback):
        raw = fakemail.make_mail(sender="me@example.org")
        return smtp._attempt(self.a, None, "127.0.0.1", self.srv.smtp_port, "ssl", "secret", raw,
                             ["friend@example.org"], False, 10, fallback=fallback)

    def test_an_unknown_certificate_is_refused_and_no_password_goes(self):
        with self.assertRaises(SmtpSettingsError):
            self.attempt(True)
        self.assertEqual(self.srv.sent, [])
        self.assertFalse(self.pins.exists() and json.loads(self.pins.read_text()).get(self.a.id))

    def test_the_certificate_accepted_before_is_fine_on_another_port(self):
        self.pins.write_text(json.dumps({self.a.id: {"mail.example.org:465": self.fp}}))
        self.attempt(True)
        self.assertEqual(len(self.srv.sent), 1)
        self.assertEqual(len(json.loads(self.pins.read_text())[self.a.id]), 2)

    def test_the_saved_settings_still_pin_on_first_use(self):
        self.attempt(False)
        self.assertEqual(len(self.srv.sent), 1)


class SharedSettings(unittest.TestCase):
    def payload(self):
        return {"app": "DadsFam Mail", "format": 1, "rules": [
            {"id": "r1", "name": "Hide the bank", "account": "", "conditions": [{"field": "from", "op": "contains", "value": "bank"}],
             "actions": [{"do": "delete"}], "changed": 2.0}]}

    def test_written_by_the_app(self):
        raw = settingssync.build_message(self.payload(), "me@example.org")
        self.assertEqual(len(settingssync.parse_payload(raw)["rules"]), 1)

    def test_mailed_in_by_somebody(self):
        raw = settingssync.build_message(self.payload(), "me@example.org")
        mailed = b"Received: from evil.example by mx.example.org; Mon, 1 Dec 2026 10:00:00 +0000\r\n" + raw
        self.assertIsNone(settingssync.parse_payload(mailed))


class ServerLookup(unittest.TestCase):
    def test_no_redirect_to_plain_http(self):
        req = urllib.request.Request("https://autoconfig.example.org/mail/config-v1.1.xml")
        with self.assertRaises(urllib.error.URLError):
            providers._HttpsOnly().redirect_request(req, None, 302, "Found", {}, "http://autoconfig.example.org/x.xml")
        self.assertIsNotNone(providers._HttpsOnly().redirect_request(req, None, 302, "Found", {}, "https://other.example.org/x.xml"))
        self.assertIsNone(providers._fetch_xml("http://autoconfig.example.org/x.xml"))

    def test_the_address_is_encoded(self):
        asked = []

        def fake(url, timeout=6):
            asked.append(url)
            return None
        with mock.patch.object(providers, "_fetch_xml", fake), mock.patch.object(providers, "_port_open", lambda *a, **k: False):
            providers.detect("odd&name=x@example.org")
        self.assertIn("emailaddress=odd%26name%3Dx@example.org", asked[0])


class Shield(unittest.TestCase):
    def test_only_https(self):
        c = spam.ShieldClient("http://mysite.example", "admin", "abcd efgh")
        with mock.patch.object(urllib.request, "urlopen", side_effect=AssertionError("must not connect")):
            with self.assertRaises(spam.ShieldError):
                c.status()

    def test_password_not_sent_along_a_redirect(self):
        seen = []

        def fake(req, timeout=20):
            seen.append(req)
            raise urllib.error.URLError("offline")
        c = spam.ShieldClient("https://mysite.example", "admin", "abcd efgh")
        with mock.patch.object(urllib.request, "urlopen", fake):
            with self.assertRaises(spam.ShieldError):
                c.status()
        self.assertTrue(seen[0].has_header("Authorization"))
        self.assertNotIn("Authorization", seen[0].headers)               # (only in the ones a redirect leaves behind)

    def _checks(self, *mails):
        """Runs analyze() for each (text, subject) against a pretend website: [(request, query)]."""
        seen = []

        class Answer:
            def __init__(self, req):
                seen.append(req)

            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

            def read(self):
                return b'{"verdict": "fine"}'
        c = spam.ShieldClient("https://mysite.example", "admin", "abcd efgh")
        with mock.patch.object(urllib.request, "urlopen", lambda req, timeout=20: Answer(req)):
            for text, subject in mails:
                self.assertEqual(c.analyze(text, subject=subject, email="shop@example.org", name="Shop"), {"verdict": "fine"})
        out = []
        for req in seen:
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(req.full_url).query, keep_blank_values=True)
            out.append((req, {k: v[0] for k, v in query.items()}))
        return out

    def test_a_check_is_one_plain_get(self):
        # WordPress reads a read-only check's input only from the web address (a body is never read), so that's where
        # it goes, base64, over https
        [(req, q)] = self._checks(("Dear Thandi, your parcel is waiting", "Parcel"))
        self.assertEqual(req.get_method(), "GET")
        self.assertIsNone(req.data)
        self.assertTrue(req.full_url.startswith("https://mysite.example/wp-json/wp-abilities/v1/abilities/"
                                                "dadsfam-antispam/analyze-message/run?"))
        self.assertEqual(base64.b64decode(q["input[message_base64]"]).decode(), "Dear Thandi, your parcel is waiting")
        self.assertEqual(base64.b64decode(q["input[subject_base64]"]).decode(), "Parcel")
        self.assertEqual((q["input[email]"], q["input[name]"]), ("shop@example.org", "Shop"))
        self.assertNotIn("Authorization", req.headers)                  # (not sent along a redirect)
        self.assertTrue(req.has_header("Authorization"))
        with mock.patch.object(urllib.request, "urlopen", side_effect=AssertionError("must not connect")):
            with self.assertRaises(spam.ShieldError):
                spam.ShieldClient("http://mysite.example", "admin", "abcd efgh").analyze("Hello")

    def test_long_mail_fits_in_the_address(self):
        # web servers refuse a request line over about 8 KB; the plugin takes a subject_base64 of up to 1000
        zulu = ("Sawubona Thandi! Ngiyabonga kakhulu ngesipho sakho 🎁🌻. Baie dankie vir die koek, "
                "dit was heerlik – ons sê weer dankie! ")
        text = (zulu * 40)[:3000]
        subject = ("🎉🎂❤️" * 100)[:300]
        odd = "\uffff" * 3000                       # base64 of this is half + and /, which take 3 characters each
        for req, q in self._checks((text, subject), (odd, "Hi"), ("", "")):
            self.assertLess(len(req.full_url), 7000)
            self.assertLessEqual(len(q["input[subject_base64]"]), 1000)
            sent = base64.b64decode(q["input[message_base64]"]).decode("utf-8")          # whole letters only
            self.assertGreater(len(sent), 0)
            self.assertTrue(text.startswith(sent) or odd.startswith(sent) or sent == " ", sent[:40])
            self.assertLessEqual(len(sent.encode()), 4500)
            said = base64.b64decode(q["input[subject_base64]"]).decode("utf-8")
            self.assertTrue(subject.startswith(said) or said in ("Hi", ""))
        [(_, q), (_, q2)] = self._checks((text, subject), ("Hello there. " * 2000, "Hi"))
        self.assertEqual(base64.b64decode(q["input[message_base64]"]).decode(), text)        # (all of this one goes along)
        self.assertEqual(len(base64.b64decode(q2["input[message_base64]"])), 4500)           # (and 4,500 bytes of a long one)


class EvolutionImport(unittest.TestCase):
    def test_a_signature_name_cant_leave_the_folder(self):
        from dadsfam_mail import evolution_import as E
        d = Path(tempfile.mkdtemp(prefix="dfm-evo-"))
        (d / "signatures").mkdir()
        (d / "secret.txt").write_text("not a signature")
        for uid in ("../secret.txt", "..", ".", "a/../../secret.txt"):
            text, _ = E.read_signature(d, uid, {uid: {"Mail Signature": {"MimeType": "text/plain"}}})
            self.assertEqual(text, "", uid)
        (d / "signatures" / "1388751245.6064.1@laptop").write_text("Regards, Thandi")
        uid = "1388751245.6064.1@laptop"
        self.assertEqual(E.read_signature(d, uid, {uid: {"Mail Signature": {"MimeType": "text/plain"}}})[0], "Regards, Thandi")


class Launchers(unittest.TestCase):
    def test_linux_launcher_ignores_the_folder_it_starts_in(self):
        import subprocess
        work = Path(tempfile.mkdtemp(prefix="dfm-launch-"))
        (work / "json.py").write_text("raise SystemExit('planted json.py ran')\n")
        app = Path(tempfile.mkdtemp(prefix="dfm-launch-app-"))
        (app / "dadsfam_mail").mkdir()
        (app / "dadsfam_mail" / "__init__.py").write_text("")
        (app / "dadsfam_mail" / "app.py").write_text("import json\ndef main():\n    print('started', json.__file__)\n    return 0\n")
        script = (ROOT / "data" / "dadsfam-mail").read_text().replace("@APPDIR@", str(app))
        (app / "launcher").write_text(script)
        r = subprocess.run(["sh", str(app / "launcher")], cwd=work, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("started", r.stdout)
        self.assertNotIn(str(work), r.stdout)

    def test_windows_switches_dont_ride_along_with_a_link(self):
        text = (ROOT / "windows" / "launch.py").read_text()
        self.assertIn('if args == ["--wipe-secrets"]:', text)
        self.assertIn('sys.argv[1:] = [a for a in sys.argv[1:] if a.lower().startswith("mailto:")]', text)


if __name__ == "__main__":
    unittest.main()
