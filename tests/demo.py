"""Made-up mailboxes for screenshots and tests. Every person, shop and address here is invented."""
import struct
import time
import zlib

from fakemail import MailServer, make_mail

DAY = 86400


def png(w, h, colour=(70, 110, 200), colour2=(150, 70, 210)):
    """A small gradient picture, as PNG bytes."""
    rows = bytearray()
    for y in range(h):
        rows.append(0)
        for x in range(w):
            t = (x / max(1, w - 1) + y / max(1, h - 1)) / 2
            rows += bytes(int(a + (b - a) * t) for a, b in zip(colour, colour2))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(rows), 6)) + chunk(b"IEND", b""))


PDF = (b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
       b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 300 200]>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n" + b" " * 41000)

NEWSLETTER = """<html><body style="margin:0;background:#f2f4f8;font-family:Arial,sans-serif">
<table width="100%" cellpadding="0" cellspacing="0"><tr><td align="center">
<table width="600" cellpadding="0" cellspacing="0" style="background:#ffffff;border-radius:12px;margin:24px 0">
<tr><td style="background:#1d6f5c;color:#fff;padding:28px 32px;border-radius:12px 12px 0 0">
<h1 style="margin:0;font-size:26px">The Garden Post</h1>
<p style="margin:6px 0 0;opacity:.85">What to plant this month in the Highveld</p></td></tr>
<tr><td style="padding:26px 32px;color:#333;font-size:15px;line-height:1.55">
<h2 style="margin:0 0 10px;font-size:20px;color:#1d6f5c">December in your garden</h2>
<p>The rains are here, so this is the month to mulch, feed the lawn and sow a last round of beans.</p>
<ul><li>Sow beans, sweetcorn and baby marrows</li><li>Feed roses after the first flush</li>
<li>Water early in the morning, not at night</li></ul>
<p style="text-align:center;margin:26px 0"><a href="https://garden.example/december"
style="background:#1d6f5c;color:#fff;padding:13px 26px;border-radius:8px;text-decoration:none;font-weight:bold">
Read the full guide</a></p>
<img src="https://garden.example/pictures/beans.jpg" width="536" height="200" alt="Beans">
<p style="color:#888;font-size:12px">You get this because you signed up at garden.example.
<a href="https://garden.example/unsubscribe?id=1">Unsubscribe</a></p></td></tr></table></td></tr></table></body></html>"""

INVOICE = """<html><body style="font-family:Arial,sans-serif;color:#222">
<p>Good day Nomsa</p><p>Please find invoice <b>INV-2207</b> for the December service attached.</p>
<table border="0" cellpadding="8" style="border-collapse:collapse;font-size:14px">
<tr style="background:#eef2fb"><th align="left">Item</th><th align="right">Amount</th></tr>
<tr><td>Geyser service</td><td align="right">R 1 250.00</td></tr>
<tr><td>Call-out</td><td align="right">R 450.00</td></tr>
<tr style="border-top:2px solid #333"><td><b>Total</b></td><td align="right"><b>R 1 700.00</b></td></tr></table>
<p>Kind regards<br>Pieter van Wyk<br>Blue Crane Plumbing</p></body></html>"""


def personal(now=None, people="Nomsa Dlamini <nomsa@home.example>"):
    now = now or time.time()
    s = MailServer(folders=[("INBOX", ""), ("Drafts", "Drafts"), ("Sent", "Sent"), ("Archive", "Archive"),
                            ("Junk", "Junk"), ("Trash", "Trash"), ("Family", ""), ("Receipts", ""),
                            ("Receipts/2026", ""), ("School", "")])
    box = s.box("INBOX")

    def add(where, subject, text, sender, hours, flags=(), **kw):
        kw.setdefault("to", people)
        return s.box(where).add(make_mail(subject, text, sender, date=now - hours * 3600, **kw), flags)

    S, F, A = "\\Seen", "\\Flagged", "\\Answered"
    add("INBOX", "The Garden Post: what to plant in December", "Beans, sweetcorn and baby marrows.",
        "The Garden Post <news@garden.example>", 700, (S,), html=NEWSLETTER,
        headers=[("List-Unsubscribe", "<https://garden.example/unsubscribe?id=1>, <mailto:leave@garden.example>"),
                 ("List-Unsubscribe-Post", "List-Unsubscribe=One-Click"),
                 ("List-Id", "The Garden Post <post.garden.example>")])
    for i in range(14):
        add("INBOX", f"Weekly parkrun results, week {40 - i}", "Well done everyone! The results are on the site.",
            "Vaal Runners <results@runners.example>", 24 * (12 + 7 * i), (S,))
    add("INBOX", "Your electricity usage for November", "You used 412 units. That is 8% less than October. Well done.",
        "Riverside Municipality <accounts@riverside.example>", 24 * 13, (S,))
    add("INBOX", "Photos from the beach", "Some of the best ones from Saturday! The dog stole the show.",
        "Johan Botha <johan@botha.example>", 24 * 8, (S, F),
        files=[("beach-1.png", "image/png", png(480, 320, (240, 180, 90), (60, 140, 200))),
               ("beach-2.png", "image/png", png(480, 320, (90, 190, 220), (30, 80, 160)))])
    add("INBOX", "Grade 4 outing on Friday: what to bring",
        "Dear parents\n\nPlease pack a hat, sun cream, a water bottle and lunch. The bus leaves at 07:30 sharp.\n\n"
        "Mrs Naidoo", "Mrs Naidoo <naidoo@school.example>", 24 * 4, (S, A))
    add("INBOX", "Invoice INV-2207 for your geyser service", "Please find invoice INV-2207 attached.",
        "Blue Crane Plumbing <accounts@bluecrane.example>", 24 * 2 + 3, (S,), html=INVOICE,
        files=[("INV-2207.pdf", "application/pdf", PDF)])
    root = "<lunch-1@example.org>"
    add("INBOX", "Sunday lunch at ours?",
        "Hi Nomsa\n\nAre you and the kids free on Sunday? Thinking of a braai around 12:30.\n\nThandi",
        "Thandi Mokoena <thandi@mokoena.example>", 30, (S, A), msgid=root)
    add("Sent", "Re: Sunday lunch at ours?",
        "We would love to! Shall I bring a potato salad?\n\nNomsa\n\nOn Mon, Thandi wrote:\n> Are you free on Sunday?",
        people, 28, (S,), to="Thandi Mokoena <thandi@mokoena.example>", msgid="<lunch-2@home.example>",
        reply_to=root)
    add("INBOX", "Re: Sunday lunch at ours?",
        "Yes please! And your famous malva pudding if you have time. See you at 12:30.\n\nThandi\n\n"
        "On Mon, Nomsa wrote:\n> We would love to! Shall I bring a potato salad?",
        "Thandi Mokoena <thandi@mokoena.example>", 2.2, (), msgid="<lunch-3@example.org>",
        reply_to="<lunch-2@home.example>", refs=root + " <lunch-2@home.example>")
    add("INBOX", "Your parcel is on its way", "Order 88213 left our shop today. It should reach you by Thursday.",
        "Karoo Book Shop <orders@karoobooks.example>", 5.5, (),
        html="<p>Order <b>88213</b> left our shop today.</p><p>It should reach you by <b>Thursday</b>.</p>"
             "<p><a href='https://karoobooks.example/track/88213'>Track your parcel</a></p>")
    add("INBOX", "Reminder: dentist on Wednesday at 10:15",
        "Good morning Nomsa\n\nThis is a reminder of your visit on Wednesday at 10:15 with Dr Petersen.\n"
        "Reply to this email if you need to change it.\n\nSmile Dental", "Smile Dental <desk@smiledental.example>",
        1.1, ())
    add("INBOX", "Swimming lessons: new times from January",
        "Hi all\n\nFrom January the Tuesday class moves to 15:30. Let me know if that does not work for you.\n\nCoach Lebo",
        "Coach Lebo <lebo@swimclub.example>", 0.3, (F,))
    add("Family", "Ouma's 80th birthday plans", "Let's book the hall for the 14th.", "Johan Botha <johan@botha.example>",
        24 * 9, (S,))
    add("Receipts", "Receipt: Karoo Book Shop", "Thank you for your order.", "Karoo Book Shop <orders@karoobooks.example>",
        24 * 20, (S,))
    add("School", "Term dates 2027", "The term starts on 13 January.", "Mrs Naidoo <naidoo@school.example>", 24 * 15, (S,))
    add("Sent", "Geyser booking", "Please come on the 12th.", people, 24 * 6, (S,),
        to="Blue Crane Plumbing <accounts@bluecrane.example>")
    add("Junk", "You have WON a prize!!!", "Click here to claim your prize now.", "Prize Desk <win@prizes.example>",
        24 * 3, ())
    add("Drafts", "Holiday house", "Hi Johan\n\nAbout the holiday house, ", people, 26, (S, "\\Draft"),
        to="Johan Botha <johan@botha.example>")
    return s


def work(now=None):
    now = now or time.time()
    me = "Nomsa Dlamini <nomsa@bluegum.example>"
    s = MailServer(delim=".", need_prefix=True, special_use=False, extensions=("IDLE", "UIDPLUS"),
                   folders=[("INBOX", ""), ("INBOX.Drafts", ""), ("INBOX.Sent", ""), ("INBOX.Junk", ""),
                            ("INBOX.Trash", ""), ("INBOX.Archive", ""), ("INBOX.Clients", ""),
                            ("INBOX.Clients.Protea Lodge", ""), ("INBOX.Clients.Umhlanga Surf", "")])

    def add(where, subject, text, sender, hours, flags=(), **kw):
        kw.setdefault("to", me)
        return s.box(where).add(make_mail(subject, text, sender, date=now - hours * 3600, **kw), flags)

    S = "\\Seen"
    add("INBOX", "Minutes of Monday's meeting", "Attached are the minutes. Two actions for you on page 2.",
        "Sipho Khumalo <sipho@bluegum.example>", 24 * 5, (S,), files=[("Minutes.pdf", "application/pdf", PDF)])
    add("INBOX", "Website text for Protea Lodge",
        "Hi Nomsa\n\nHere is the text for the rooms page. Can you check it before Thursday?\n\nAyesha",
        "Ayesha Patel <ayesha@protealodge.example>", 24 * 1.4, (S,), cc="Sipho Khumalo <sipho@bluegum.example>")
    add("INBOX", "Quote approved, please start",
        "Morning Nomsa\n\nWe are happy with the quote. When can you start?\n\nGreg\nUmhlanga Surf School",
        "Greg Adams <greg@umhlangasurf.example>", 3.4, ())
    add("INBOX", "Leave calendar for January", "Please fill in your leave by Friday.",
        "Zanele Nkosi <zanele@bluegum.example>", 7.5, ())
    add("INBOX.Sent", "Quote for the surf school site", "Hi Greg, here is the quote.", me, 24 * 3, (S,),
        to="Greg Adams <greg@umhlangasurf.example>")
    add("INBOX.Clients.Protea Lodge", "Photos of the rooms", "See attached.", "Ayesha Patel <ayesha@protealodge.example>",
        24 * 18, (S,))
    return s
