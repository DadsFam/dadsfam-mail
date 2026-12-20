"""Pictures in a mail: found, checked and decoded away from the window.

Pictures that travel inside the mail are always shown. Pictures on the internet are only fetched when
the caller says so. Every picture is measured before it is decoded, because a tiny file can claim to be
a gigantic picture and eat all memory.
"""
import base64
import binascii
import http.client
import ipaddress
import re
import struct
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor

import gi

gi.require_version("Gdk", "4.0")
gi.require_version("GdkPixbuf", "2.0")

MAX_PICTURES = 250
MAX_BYTES = 15 * 1024 * 1024            # one picture
MAX_TOTAL = 80 * 1024 * 1024            # all pictures from the internet in one mail
MAX_PIXELS = 45_000_000                 # what we are willing to decode at all
KEEP_PIXELS = 4_000_000                 # bigger ones are stored smaller
MAX_SIDE = 2400
TOTAL_PIXELS = 90_000_000
TIMEOUT = 15

_pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="mail-pictures")
_seen = OrderedDict()                   # address -> Picture, so going back to a mail shows it at once
_seen_lock = threading.Lock()


class Picture:
    __slots__ = ("src", "width", "height", "state", "data", "_tex", "_pix")

    def __init__(self, src):
        self.src = src
        self.width = self.height = 0    # 0 until we know
        self.state = "waiting"          # waiting | ready | blocked | failed
        self.data = None                # the file, kept only for printing
        self._tex = None
        self._pix = None

    @property
    def texture(self):
        return self._tex

    @property
    def pixbuf(self):
        return self._pix


# ---------------------------------------------------------------- what is it, and how big
def measure(data):
    """(kind, width, height, turned) from the first bytes of a picture file, or None."""
    d = data
    try:
        if d[:8] == b"\x89PNG\r\n\x1a\n":
            w, h = struct.unpack(">II", d[16:24])
            return "png", w, h, 1
        if d[:6] in (b"GIF87a", b"GIF89a"):
            w, h = struct.unpack("<HH", d[6:10])
            return "gif", w, h, 1
        if d[:2] == b"BM":
            w, h = struct.unpack("<ii", d[18:26])
            return "bmp", abs(w), abs(h), 1
        if d[:4] == b"RIFF" and d[8:12] == b"WEBP":
            if d[12:16] == b"VP8X":
                return "webp", 1 + int.from_bytes(d[24:27], "little"), 1 + int.from_bytes(d[27:30], "little"), 1
            if d[12:16] == b"VP8L":
                b = int.from_bytes(d[21:25], "little")
                return "webp", (b & 0x3fff) + 1, ((b >> 14) & 0x3fff) + 1, 1
            w, h = struct.unpack("<HH", d[26:30])
            return "webp", w & 0x3fff, h & 0x3fff, 1
        if d[:2] == b"\xff\xd8":
            i, turned = 2, 1
            while i + 9 < len(d):
                if d[i] != 0xff:
                    i += 1
                    continue
                m = d[i + 1]
                if m in (0xff,) or 0xd0 <= m <= 0xd9 or m == 1:
                    i += 1 if m == 0xff else 2
                    continue
                size = struct.unpack(">H", d[i + 2:i + 4])[0]
                if 0xc0 <= m <= 0xcf and m not in (0xc4, 0xc8, 0xcc):
                    h, w = struct.unpack(">HH", d[i + 5:i + 9])
                    return ("jpeg", h, w, turned) if turned >= 5 else ("jpeg", w, h, turned)
                if m == 0xe1 and d[i + 4:i + 10] == b"Exif\0\0":
                    turned = _turned(d[i + 10:i + 2 + size])
                i += 2 + size
            return None
        if d[:4] in (b"II*\0", b"MM\0*"):
            return ("tiff",) + _tiff_size(d) + (1,)
        if d[:4] == b"\0\0\1\0":
            # an icon can hold a PNG of any size: its own header says how big it really is
            at = struct.unpack("<I", d[18:22])[0]
            if d[at:at + 8] == b"\x89PNG\r\n\x1a\n":
                w, h = struct.unpack(">II", d[at + 16:at + 24])
                return "ico", w, h, 1
            return "ico", d[6] or 256, d[7] or 256, 1
    except (struct.error, IndexError):
        pass
    return None


def _tiff_size(d):
    """(width, height) from a TIFF's first page, or (0, 0) when it doesn't say (then it isn't drawn)."""
    e = "<" if d[:2] == b"II" else ">"
    at = struct.unpack(e + "I", d[4:8])[0]
    n = struct.unpack(e + "H", d[at:at + 2])[0]
    size = {}
    for k in range(min(n, 512)):
        tag, kind, _count, value = struct.unpack(e + "HHI4s", d[at + 2 + 12 * k:at + 14 + 12 * k])
        if tag in (0x100, 0x101):
            size[tag] = struct.unpack(e + "H", value[:2])[0] if kind == 3 else struct.unpack(e + "I", value)[0]
    return size.get(0x100, 0), size.get(0x101, 0)


def _turned(t):
    """How a phone was held: the orientation from a photo's EXIF block."""
    e = "<" if t[:2] == b"II" else ">"
    try:
        at = struct.unpack(e + "I", t[4:8])[0]
        n = struct.unpack(e + "H", t[at:at + 2])[0]
        for k in range(min(n, 64)):
            tag, _kind, _n, v = struct.unpack(e + "HHIH", t[at + 2 + k * 12:at + 12 + k * 12])
            if tag == 0x0112:
                return v if 1 <= v <= 8 else 1
    except struct.error:
        pass
    return 1


def _from_webp(data, shrink):
    from gi.repository import GdkPixbuf, GLib

    from . import webp
    got = webp.rgba(data)
    if got is None:
        return None
    w, h, raw = got
    buf = GdkPixbuf.Pixbuf.new_from_bytes(GLib.Bytes.new(raw), GdkPixbuf.Colorspace.RGB, True, 8, w, h, w * 4)
    if shrink < 1.0:
        buf = buf.scale_simple(max(1, int(w * shrink)), max(1, int(h * shrink)), GdkPixbuf.InterpType.BILINEAR)
    return buf


def decode(pic, data, paper=False, budget=None):
    """Fill in a Picture from its file. Runs on any thread. paper: keep what printing needs."""
    from gi.repository import Gdk, GdkPixbuf, GLib
    pic.state = "failed"
    info = measure(data)
    if info is None or len(data) > MAX_BYTES * 2:
        return False
    kind, w, h, turned = info
    if not (0 < w <= 30000 and 0 < h <= 30000):
        return False
    pixels = w * h
    if pixels > MAX_PIXELS and kind != "jpeg" or pixels > 4 * MAX_PIXELS:
        return False
    shrink = 1.0
    if pixels > KEEP_PIXELS or max(w, h) > 4 * MAX_SIDE:
        shrink = min(1.0, (KEEP_PIXELS / pixels) ** 0.5, 4 * MAX_SIDE / max(w, h))
    if budget is not None:
        budget[0] -= pixels * shrink * shrink
        if budget[0] < 0:
            return False
    try:
        if not paper and shrink == 1.0 and turned == 1 and kind in ("png", "jpeg"):
            pic._tex = Gdk.Texture.new_from_bytes(GLib.Bytes.new(data))
            pic.width, pic.height = pic._tex.get_width(), pic._tex.get_height()
            pic.data = data if kind == "jpeg" and len(data) < 2_000_000 else None
            pic.state = "ready"
            return True
        buf = _from_webp(data, shrink) if kind == "webp" else None
        if buf is None:
            loader = GdkPixbuf.PixbufLoader.new()
            if shrink < 1.0:
                loader.connect("size-prepared", lambda ld, a, b: ld.set_size(max(1, int(a * shrink)), max(1, int(b * shrink))))
            elif kind == "tiff":
                def limit(ld, a, b):
                    if a * b > KEEP_PIXELS:
                        f = (KEEP_PIXELS / (a * b)) ** 0.5
                        ld.set_size(max(1, int(a * f)), max(1, int(b * f)))
                loader.connect("size-prepared", limit)
            try:
                loader.write(data)
            finally:
                try:
                    loader.close()
                except GLib.Error:
                    pass                            # cut-off files still show what arrived
            buf = loader.get_pixbuf()
        if buf is None:
            return False
        if turned != 1:
            buf = buf.apply_embedded_orientation() or buf
        if kind == "tiff":
            w, h = buf.get_width(), buf.get_height()
        pic.width, pic.height = w, h
        if paper:
            pic._pix = buf
            pic.data = data if kind == "jpeg" and turned == 1 and len(data) < 6_000_000 else None
        else:
            fmt = Gdk.MemoryFormat.R8G8B8A8 if buf.get_has_alpha() else Gdk.MemoryFormat.R8G8B8
            pic._tex = Gdk.MemoryTexture.new(buf.get_width(), buf.get_height(), fmt, buf.read_pixel_bytes(),
                                             buf.get_rowstride())
        pic.state = "ready"
        return True
    except (GLib.Error, TypeError, ValueError):
        return False


# ---------------------------------------------------------------- fetching
class _Redirect(urllib.request.HTTPRedirectHandler):
    max_redirections = 6

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not web_address(newurl):
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_HOME = [ipaddress.ip_network(n) for n in (
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12", "192.168.0.0/16",
    "::/127", "fc00::/7", "fe80::/10")]


def _at_home(address):
    """Is this IP address this computer, or something in the house such as the router?"""
    ip = ipaddress.ip_address(address.split("%")[0])
    ip = getattr(ip, "ipv4_mapped", None) or ip
    return any(ip in n for n in _HOME if n.version == ip.version)


class _Http(http.client.HTTPConnection):
    """A connection that looks where it really ended up: anybody can give their router a name on the internet."""

    def connect(self):
        super().connect()
        if _at_home(self.sock.getpeername()[0]):
            self.close()
            raise OSError("that is not on the internet")


class _Https(http.client.HTTPSConnection, _Http):
    """The same with encryption, which starts only once it is known where the connection went
    (HTTPSConnection.connect makes the plain connection through _Http.connect, then encrypts it)."""


class _HttpHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(http.client.HTTPConnection if req.has_proxy() else _Http, req)


class _HttpsHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        proxy = getattr(req, "_tunnel_host", None)
        return self.do_open(http.client.HTTPSConnection if proxy else _Https, req, context=self._context)


def _opener():
    op = urllib.request.OpenerDirector()
    for h in (urllib.request.ProxyHandler, _HttpHandler, _HttpsHandler,
              urllib.request.HTTPDefaultErrorHandler, _Redirect, urllib.request.HTTPErrorProcessor):
        op.add_handler(h())
    return op


def web_address(url):
    """Is this a picture address we may fetch? Only the web, and never this computer or a router."""
    try:
        u = urllib.parse.urlsplit(url)
        host = (u.hostname or "").rstrip(".").lower()
        u.port  # raises when it is nonsense
    except ValueError:
        return False
    if u.scheme not in ("http", "https") or not host or "@" in u.netloc:
        return False
    if host.endswith((".localhost", ".local", ".internal", ".lan", ".home", ".home.arpa")):
        return False
    try:
        ip = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        # a name without a dot is a machine in the house, and 2130706433 is an address too
        return "." in host and not re.fullmatch(r"(0x[0-9a-f]*|\d+)(\.(0x[0-9a-f]*|\d+))*", host)
    return ip.is_global


def _clean_url(url):
    """Spaces and accents in an address, the way browsers send them."""
    url = re.sub(r"[\x00-\x20]+", lambda m: "%20" * len(m.group()) if " " in m.group() else "", url.strip())
    try:
        u = urllib.parse.urlsplit(url)
        host = u.hostname or ""
        if not host.isascii():
            host = host.encode("idna").decode()
            net = host + (f":{u.port}" if u.port else "")
            u = u._replace(netloc=net)
        path = urllib.parse.quote(u.path, safe="%/:=&?~#+!$,;'@()*[]|")
        query = urllib.parse.quote(u.query, safe="%/:=&?~#+!$,;'@()*[]|")
        return urllib.parse.urlunsplit((u.scheme, u.netloc, path, query, ""))
    except (ValueError, UnicodeError):
        return url


def fetch(url):
    """The bytes behind an address, or None. Sends nothing about you but that the picture is wanted."""
    url = _clean_url(url)
    if not web_address(url):
        return None
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "image/png,image/jpeg,image/gif,image/webp;q=0.8,image/*;q=0.5,*/*;q=0.2"})
    try:
        with _opener().open(req, timeout=TIMEOUT) as r:
            kind = (r.headers.get("Content-Type") or "").lower()
            if kind.startswith(("text/", "application/json", "application/javascript")):
                return None
            out, size, end = [], 0, time.monotonic() + 3 * TIMEOUT
            while True:
                part = r.read(65536)
                if not part:
                    return b"".join(out)
                size += len(part)
                if size > MAX_BYTES or time.monotonic() > end:
                    return None
                out.append(part)
    except (OSError, ValueError, urllib.error.URLError, EOFError):
        return None
    except Exception:                       # http.client has errors of its own
        return None


class Pictures:
    """All pictures of one message."""

    def __init__(self, images=None, allowed=False, paper=False):
        self.inside = {}
        for k, v in (images or {}).items():
            if isinstance(v, (bytes, bytearray)) and k:
                self.inside[str(k).strip().strip("<>").lower()] = bytes(v)
        self.allowed = allowed
        self.paper = paper
        self.known = {}
        self.wanted = []                # still to fetch from the internet
        self.budget = [TOTAL_PIXELS]
        self.stopped = False
        self.bytes = 0

    def stop(self):
        self.stopped = True

    def find(self, src):
        """The Picture for an address in the mail; the same one every time it is used."""
        pic = self.known.get(src)
        if pic is not None:
            return pic
        pic = self._find(src) if len(self.known) < MAX_PICTURES else None
        if pic is None:
            pic = Picture(src[:200])
            pic.state = "failed"
        self.known[src] = pic
        return pic

    def _find(self, src):
        low = src[:40].lower().lstrip()
        if low.startswith("cid:"):
            name = src.strip()[4:].strip().strip("<>").lower()
            data = self.inside.get(name)
            if data is None:
                data = self.inside.get(urllib.parse.unquote(name))
            pic = Picture(src)
            if data is None:
                pic.state = "failed"
            else:
                decode(pic, data, self.paper, self.budget)
            return pic
        if low.startswith("data:image/"):
            head, _, body = src.partition(",")
            pic = Picture("data:")
            pic.state = "failed"
            if ";base64" in head.lower() and len(body) < MAX_BYTES * 2 and "svg" not in head.lower():
                try:
                    data = base64.b64decode(re.sub(r"[^A-Za-z0-9+/]", "", urllib.parse.unquote(body)) + "==")
                except (binascii.Error, ValueError):
                    data = b""
                if data:
                    decode(pic, data, self.paper, self.budget)
            return pic
        if low.startswith("//"):
            src = "https:" + src.strip()
            low = src[:40].lower()
        if low.startswith(("http://", "https://")):
            if not self.allowed:
                pic = Picture(src)
                pic.state = "blocked"
                return pic
            with _seen_lock:
                old = _seen.get(src)
                if old is not None:
                    _seen.move_to_end(src)
                    return old
            pic = Picture(src)
            self.wanted.append(pic)
            return pic
        return None

    def start(self, done):
        """Fetch what is wanted; done(pic) is called on the main thread for each."""
        from gi.repository import GLib
        wanted, self.wanted = self.wanted, []
        for pic in wanted:
            _pool.submit(self._work, pic, lambda p: GLib.idle_add(done, p))

    def _work(self, pic, done):
        if self.stopped or self.bytes > MAX_TOTAL:
            pic.state = "failed"
        else:
            data = fetch(pic.src)
            if self.stopped:
                return
            if data:
                self.bytes += len(data)
            if not data or not decode(pic, data, self.paper, self.budget):
                pic.state = "failed"
            elif not self.paper:
                with _seen_lock:
                    _seen[pic.src] = pic
                    pixels = sum(p.width * p.height for p in _seen.values())
                    while len(_seen) > 150 or (pixels > 16_000_000 and len(_seen) > 1):
                        _, gone = _seen.popitem(last=False)
                        pixels -= gone.width * gone.height
        done(pic)

    def wait(self, seconds=20):
        """Fetch what is wanted and wait for it (for printing, away from the main thread)."""
        wanted, self.wanted = self.wanted, []
        jobs = [_pool.submit(self._work, pic, lambda p: None) for pic in wanted]
        end = time.monotonic() + seconds
        for j in jobs:
            try:
                j.result(max(0.05, end - time.monotonic()))
            except Exception:
                pass
        self.stopped = True
