"""The DadsFam Mail logo, gently alive: it floats, glows and its heart beats.

Drawn from two pictures (the envelope, and the heart seal on top) so the heart can beat on its
own. It only moves while it's on screen, draws about 30 times a second at most, and stays
still when the computer is set to show fewer animations."""
import math

from gi.repository import Gdk, GdkPixbuf, GLib, Graphene, Gsk, Gtk

from .paths import RESOURCE_DIR

_FILES = ("dfm-logo-base.svg", "dfm-logo-heart.svg")
_cache = {}


def _texture(name, px):
    key = (name, px)
    tex = _cache.get(key)
    if tex is None:
        pb = GdkPixbuf.Pixbuf.new_from_file_at_size(str(RESOURCE_DIR / name), px, px)
        tex = Gdk.Texture.new_for_pixbuf(pb)
        _cache[key] = tex
    return tex


def _beat(t):
    """Heart size over time: two quick beats, then rest (a 2.4 second cycle)."""
    p = t % 2.4
    def bump(x, at, width, height):
        d = (x - at) / width
        return height * math.exp(-d * d * 4) if abs(d) < 1.5 else 0.0
    return 1.0 + bump(p, 0.18, 0.16, 0.16) + bump(p, 0.48, 0.16, 0.10)


class AnimatedLogo(Gtk.Widget):
    __gtype_name__ = "DfmAnimatedLogo"

    def __init__(self, size=112, float_px=None, glow=True, **kw):
        super().__init__(**kw)
        self.size = size
        self.float_px = size * 0.05 if float_px is None else float_px
        self.glow = glow
        self._tick = 0
        self._t0 = None
        self._last = 0
        self.t = 0.0
        self.set_size_request(size, size + int(self.float_px * 2))
        self.set_halign(Gtk.Align.CENTER)
        self.set_valign(Gtk.Align.CENTER)
        self.update_property([Gtk.AccessibleProperty.LABEL], ["DadsFam Mail"])
        self.connect("map", self._start)
        self.connect("unmap", self._stop)

    @staticmethod
    def animations_on():
        s = Gtk.Settings.get_default()
        return bool(s is None or s.get_property("gtk-enable-animations"))

    def _start(self, *_):
        if not self._tick and self.animations_on():
            self._t0 = None
            self._tick = self.add_tick_callback(self._on_tick)

    def _stop(self, *_):
        if self._tick:
            self.remove_tick_callback(self._tick)
            self._tick = 0

    def _on_tick(self, widget, clock):
        now = clock.get_frame_time() / 1e6
        if self._t0 is None:
            self._t0 = now
        if now - self._last >= 1 / 30:          # 30 pictures a second is plenty for a soft float
            self._last = now
            self.t = now - self._t0
            self.queue_draw()
        return GLib.SOURCE_CONTINUE

    def do_snapshot(self, snap):
        w, h = self.get_width(), self.get_height()
        s = min(self.size, w, h)
        scale = self.get_scale_factor()
        px = max(16, int(round(s * scale)))
        base, heart = (_texture(n, px) for n in _FILES)
        t = self.t
        dy = -math.sin(t * 2 * math.pi / 4.0) * self.float_px
        x0, y0 = (w - s) / 2, (h - s) / 2 + dy
        if self.glow:
            pulse = 0.45 + 0.15 * math.sin(t * 2 * math.pi / 4.0)
            rect = Gsk.RoundedRect()
            rect.init_from_rect(Graphene.Rect().init(x0 + s * 0.047, y0 + s * 0.047, s * 0.906, s * 0.906), s * 0.23)
            color = Gdk.RGBA()
            color.parse(f"rgba(106,61,240,{pulse:.3f})")
            snap.append_outset_shadow(rect, color, 0, s * 0.06, 0, s * 0.14)
        snap.append_texture(base, Graphene.Rect().init(x0, y0, s, s))
        k = _beat(t) if self._tick else 1.0
        cx, cy = x0 + s * 0.5, y0 + s * (68 / 128)       # the middle of the heart seal
        snap.save()
        snap.translate(Graphene.Point().init(cx, cy))
        snap.scale(k, k)
        snap.translate(Graphene.Point().init(-cx, -cy))
        snap.append_texture(heart, Graphene.Rect().init(x0, y0, s, s))
        snap.restore()

    def do_measure(self, orientation, for_size):
        n = self.size if orientation == Gtk.Orientation.HORIZONTAL else self.size + int(self.float_px * 2)
        return n, n, -1, -1
