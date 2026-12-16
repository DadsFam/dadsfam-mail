"""The sender checks: who may have the Verified badge."""
import email
import os
import tempfile
import unittest

for _k in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME"):
    os.environ.setdefault(_k, tempfile.mkdtemp(prefix="dfm-test-"))

from dadsfam_mail import spam                                   # noqa: E402

BODY = "From: FNB <info@fnb.co.za>\nSubject: x\n\nhi"


def auth(*lines, addr="info@fnb.co.za", name="FNB"):
    raw = "".join(f"Authentication-Results: {x}\n" for x in lines) + BODY
    return spam.header_signals(email.message_from_string(raw), name, addr)["auth"]


class Badge(unittest.TestCase):
    def test_real_ones(self):
        self.assertEqual(auth("mx.google.com; dkim=pass header.i=@fnb.co.za header.s=s1; spf=pass (google.com: ok) "
                              "smtp.mailfrom=bounce@mail.fnb.co.za; dmarc=pass (p=REJECT sp=REJECT dis=NONE) header.from=fnb.co.za"), "pass")
        self.assertEqual(auth("spf=pass (sender IP is 1.2.3.4) smtp.mailfrom=fnb.co.za; dkim=pass (signature was verified) "
                              "header.d=fnb.co.za;dmarc=pass action=none header.from=fnb.co.za;compauth=pass reason=100"), "pass")
        self.assertEqual(auth("mail.x.example; dkim=pass header.d=fnb.co.za"), "pass")
        self.assertEqual(auth("mail.x.example; spf=pass smtp.mailfrom=news@fnb.co.za"), "pass")
        self.assertEqual(auth("mail.x.example; dkim=fail header.d=list.example; dkim=pass header.d=fnb.co.za"), "pass")

    def test_forged_ones(self):
        fake = "mx.google.com; dkim=pass header.d=fnb.co.za; dmarc=pass header.from=fnb.co.za"
        self.assertEqual(auth("mx.google.com; spf=fail smtp.mailfrom=x@evil.example; dmarc=fail header.from=fnb.co.za", fake), "fail")
        self.assertNotEqual(auth("mx.google.com; spf=pass smtp.mailfrom=x@evil.example", fake), "pass")
        self.assertNotEqual(auth("mx.google.com; spf=none", fake.replace("mx.google.com", "other.example")), "pass")

    def test_passed_for_somebody_else(self):
        self.assertEqual(auth("mx.x.example; spf=pass smtp.mailfrom=evil.example; dkim=pass header.d=evil.example"), "weak")
        self.assertEqual(auth("mx.x.example; dkim=pass header.d=fnb.top"), "weak")
        self.assertEqual(auth("mx.x.example; dkim=pass header.d=co.za"), "weak")
        self.assertEqual(auth("mx.x.example; dmarc=pass header.from=evil.example"), "weak")

    def test_nothing_known(self):
        self.assertEqual(auth(), "none")
        self.assertEqual(auth("mx.x.example; none"), "none")
        self.assertEqual(auth("mx.x.example; dkim=pass header.d=", addr=""), "weak")

    def test_org(self):
        for d, o in (("mail.fnb.co.za", "fnb.co.za"), ("fnb.co.za", "fnb.co.za"), ("a.b.example.com", "example.com"),
                     ("example.com", "example.com"), ("", ""), ("www.sars.gov.za", "sars.gov.za")):
            self.assertEqual(spam._org(d), o)

    def test_a_server_that_never_checks(self):
        """A mailbox whose server adds no such lines: then the line can only come from the sender."""
        class Store:
            rows = []

            def recent_checks(self, _a):
                return self.rows

        class Service:
            store, config = Store(), None
        c = spam.SpamChecker(Service)
        Store.rows = [('{"by": ""}', None)] * 30 + [('{"by": "mail.x.example"}', None)]
        self.assertFalse(c.server_writes("a", "mail.x.example"))
        c._writers.clear()
        Store.rows = [('{"by": "mail.x.example"}', None)] * 9 + [('{"by": ""}', None)] * 9
        self.assertTrue(c.server_writes("a", "mail.x.example"))
        self.assertFalse(c.server_writes("a", "other.example"))
        c._writers.clear()
        Store.rows = [("{}", b"Authentication-Results: mx.google.com; spf=pass\r\n\r\n")] * 3 + [(None, None)]
        self.assertTrue(c.server_writes("a", "mx.google.com"))


if __name__ == "__main__":
    unittest.main()
