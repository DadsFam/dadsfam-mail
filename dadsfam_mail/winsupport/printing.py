"""Printing a message and saving it as a PDF, on computers without a web engine (our Windows build).

The same engine that shows a message on the screen lays it out for paper: A4, with the subject and the
people on top, page numbers when there is more than one page, and never a line of text cut in half.
No window is needed, and save_pdf() may run on any thread.
"""
import io
import os
import threading
import time
from bisect import bisect_left

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import GLib, Gtk, Pango, PangoCairo  # noqa: E402

from .html.css import BASE_FONT  # noqa: E402
from .html.page import Page, context_for  # noqa: E402
from .html.paint import Paper, light  # noqa: E402

A4 = (595.28, 841.89)           # in points, 72 to an inch
MARGIN = 42.5                   # 15 mm
PX = 0.75                       # points in one pixel of a web page
FOOT = 20.0                     # room for "Page 1 of 3"
MAX_PAGES = 1000
WAIT = 12                       # seconds we give pictures from the internet
NO_SUBJECT = "(no subject)"
INK = (0.12, 0.12, 0.14)
GREY = (0.42, 0.42, 0.46)
LINE = (0.80, 0.80, 0.83)
PU = Pango.SCALE


class _Message:
    """A message cut up into sheets of paper."""

    def __init__(self, html, text, images, allow_remote, header):
        if html:
            self.page = Page(html, images=images, allowed=bool(allow_remote), medium="print", paper=True)
        else:
            self.page = Page(text=text or "", medium="print", paper=True)
        self.header = [(str(a or "").strip().rstrip(":"), " ".join(str(b or "").split())) for a, b in header or ()]
        if self.header and self.header[0][0].lower() in ("from", "to", "cc", "date"):
            self.header.insert(0, ("", NO_SUBJECT))         # an empty subject was left out
        self.sheets = []                # (top, bottom) of the part of the long page on each sheet
        self.scale = PX
        self.width = self.height = self.head = 0.0
        self.rows = []

    def read(self):
        """Everything that doesn't need fonts: can be done on any thread."""
        page = self.page
        try:
            page.read((A4[0] - 2 * MARGIN) / PX)
        except Exception as e:                      # its words are better than no paper at all
            print("print:", e)
            page.give_up()
        if page.pictures.wanted:
            page.pictures.wait(WAIT)
            page.pictures_changed(list(page.pictures.known.values()))
        return self

    @property
    def subject(self):
        return (self.header[0][1] if self.header else "") or "Message"

    # ------------------------------------------------------------ measuring
    def lay_out(self, pango, width, height):
        """Fit the message to sheets with this much room between the margins, in points."""
        self.width, self.height = width, height
        fonts = context_for(pango)
        self.family = fonts.family(BASE_FONT)
        self._head(pango)
        w, _h = self.page.fit(fonts, width / PX, seconds=20.0)
        self.scale = PX * min(1.0, width / PX / w)
        self._cut(height)
        if len(self.sheets) > 1:
            self._cut(height - FOOT)                # the page number needs a little room
        return len(self.sheets)

    def _layout(self, pango, words, size, bold=False):
        lay = Pango.Layout.new(pango)
        d = Pango.FontDescription.new()
        d.set_family(self.family)
        d.set_absolute_size(size * PU)
        d.set_weight(Pango.Weight.BOLD if bold else Pango.Weight.NORMAL)
        lay.set_font_description(d)
        lay.set_text(words, -1)
        lay.set_wrap(Pango.WrapMode.WORD_CHAR)
        return lay

    def _head(self, pango):
        """The subject and the people, above the message on the first sheet."""
        self.rows = []                              # (layout, x, y, colour)
        y = 0.0
        if self.header:
            lay = self._layout(pango, self.subject, 16, bold=True)
            lay.set_width(int(self.width * PU))
            lay.set_ellipsize(Pango.EllipsizeMode.END)
            lay.set_height(-4)
            self.rows.append((lay, 0.0, y, INK))
            y += lay.get_size()[1] / PU + 7
            labels = [self._layout(pango, a, 9.5) for a, _ in self.header[1:]]
            column = max((lab.get_size()[0] / PU for lab in labels), default=0.0)
            column = min(column, self.width / 3) + 10 if column else 0.0
            for lab, (_a, b) in zip(labels, self.header[1:]):
                if not b:
                    continue
                lay = self._layout(pango, b, 9.5)
                lay.set_width(int((self.width - column) * PU))
                lay.set_ellipsize(Pango.EllipsizeMode.END)
                lay.set_height(-4)
                self.rows.append((lab, 0.0, y, GREY))
                self.rows.append((lay, column, y, INK))
                y += lay.get_size()[1] / PU + 2
            y += 7
            self.rows.append((None, 0.0, y, LINE))
            y += 15
        self.head = y

    def _cut(self, height):
        """Choose where each sheet ends, so that lines, pictures, buttons and table rows stay whole."""
        page = self.page
        hard, soft = (sorted(s) for s in page.stops())
        every = sorted(hard + soft)
        total = page.height
        self.sheets = []
        y = 0.0
        while len(self.sheets) < MAX_PAGES:
            room = max(40.0, (height - (self.head if not self.sheets else 0.0)) / self.scale)
            if y + room >= total - 0.5:
                self.sheets.append((y, total))
                return
            end = y + room
            cut = _before(every, y, end)
            if cut < y + room * 0.6:                # that would leave much of the sheet empty
                cut = _before(hard, y, end)
            if cut < y + 1:
                cut = end                           # something taller than the paper, so it has to be cut
            self.sheets.append((y, cut))
            y = cut

    # ------------------------------------------------------------ drawing
    def draw(self, cr, n, links=False):
        """Draw sheet n. The corner between the margins is at 0, 0 and one unit is a point."""
        top, bottom = self.sheets[n]
        page = self.page
        down = 0.0
        if n == 0:
            for lay, x, y, colour in self.rows:
                cr.set_source_rgb(*colour)
                if lay is None:
                    cr.rectangle(0, y, self.width, 0.75)
                    cr.fill()
                else:
                    cr.move_to(x, y)
                    PangoCairo.update_layout(cr, lay)
                    PangoCairo.show_layout(cr, lay)
            down = self.head
        cr.save()
        cr.translate(max(0.0, (self.width - page.width * self.scale) / 2), down)
        cr.scale(self.scale, self.scale)
        cr.rectangle(-6, 0, page.width + 12, bottom - top)
        cr.clip()
        if light(page.paper) < 0.45:                # light words need the dark ground they were made for
            cr.set_source_rgba(*page.paper)
            cr.paint()
        cr.translate(0, -top)
        pen = Paper(cr, page, links=links)
        pen.top, pen.bottom, pen.whole = top, bottom, True
        pen.draw(page.root, 0.0, 0.0)
        if links:
            for x, y, w, h, href in page.areas:
                if y + h > top and y < bottom:
                    pen.link(href, x, max(y, top), w, min(y + h, bottom) - max(y, top))
        cr.restore()
        if len(self.sheets) > 1:
            lay = self._layout(_fonts(PangoCairo.create_context(cr)), f"Page {n + 1} of {len(self.sheets)}", 8.5)
            w, h = lay.get_size()
            cr.set_source_rgb(*GREY)
            cr.move_to((self.width - w / PU) / 2, self.height - h / PU)
            PangoCairo.show_layout(cr, lay)


def _before(stops, start, end):
    """The lowest place above end that doesn't go through any of these stretches."""
    while True:
        new = end
        for i in range(bisect_left(stops, (end - 0.5,)) - 1, -1, -1):
            top, bottom = stops[i]
            if top <= start + 0.5:
                break
            if bottom > end + 0.5:
                new = min(new, top)
        if new == end:
            return end
        end = new


def _fonts(context):
    """Letters placed for paper, not for the dots of a screen."""
    import cairo
    fo = cairo.FontOptions()
    fo.set_hint_style(cairo.HINT_STYLE_NONE)
    fo.set_hint_metrics(cairo.HINT_METRICS_OFF)
    fo.set_antialias(cairo.ANTIALIAS_GRAY)
    PangoCairo.context_set_font_options(context, fo)
    context.set_round_glyph_positions(False)
    return context


# ---------------------------------------------------------------- what the app calls
def save_pdf(path, html, text="", images=None, allow_remote=False, header=()):
    """Save a message as an A4 PDF. header: [(label, value)], the subject first. Returns the number of pages.

    Raises OSError when the file can't be written. May run on any thread. Addresses in the PDF can be clicked."""
    import cairo
    job = _Message(html, text, images, allow_remote, header).read()
    out = io.BytesIO()
    surface = cairo.PDFSurface(out, *A4)
    surface.set_metadata(cairo.PDF_METADATA_TITLE, job.subject)
    surface.set_metadata(cairo.PDF_METADATA_CREATOR, "DadsFam Mail")
    cr = cairo.Context(surface)
    n = job.lay_out(_fonts(PangoCairo.FontMap.get_default().create_context()), A4[0] - 2 * MARGIN, A4[1] - 2 * MARGIN)
    for i in range(n):
        cr.save()
        cr.translate(MARGIN, MARGIN)
        job.page.pdf_links = []
        job.draw(cr, i, links=True)
        cr.restore()
        for uri, x, y, w, h in job.page.pdf_links:
            cr.tag_begin(cairo.TAG_LINK, f"uri='{uri}' rect=[{x:.2f} {y:.2f} {w:.2f} {h:.2f}]")
            cr.tag_end(cairo.TAG_LINK)
        cr.show_page()
    surface.finish()
    tmp = f"{path}.part"                            # so a full disk never leaves half a PDF behind
    try:
        with open(tmp, "wb") as f:
            f.write(out.getvalue())
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return n


def print_message(parent, html, text="", images=None, allow_remote=False, header=()):
    """Open the computer's own print window. Returns False when that didn't work."""
    job = _Message(html, text, images, allow_remote, header)
    _wait_for(job.read)
    op = Gtk.PrintOperation()
    op.set_job_name(job.subject[:120])
    op.set_unit(Gtk.Unit.POINTS)
    op.set_embed_page_setup(True)
    setup = Gtk.PageSetup()
    setup.set_paper_size(Gtk.PaperSize.new("iso_a4"))
    setup.set_top_margin(MARGIN, Gtk.Unit.POINTS)
    setup.set_bottom_margin(MARGIN, Gtk.Unit.POINTS)
    setup.set_left_margin(MARGIN, Gtk.Unit.POINTS)
    setup.set_right_margin(MARGIN, Gtk.Unit.POINTS)
    op.set_default_page_setup(setup)

    def begin(op_, ctx):
        n = 1
        try:
            try:
                n = job.lay_out(_fonts(ctx.create_pango_context()), ctx.get_width(), ctx.get_height())
            except Exception as e:
                print("print:", e)
                job.page.give_up()
                n = job.lay_out(_fonts(ctx.create_pango_context()), ctx.get_width(), ctx.get_height())
        finally:
            op_.set_n_pages(max(1, n))

    def draw(_op, ctx, n):
        if n < len(job.sheets):
            job.draw(ctx.get_cairo_context(), n)

    op.connect("begin-print", begin)
    op.connect("draw-page", draw)
    try:
        return op.run(Gtk.PrintOperationAction.PRINT_DIALOG, parent) != Gtk.PrintOperationResult.ERROR
    except GLib.Error as e:
        print("print:", e.message)
        return False


def _wait_for(fn):
    """Do something slow on another thread and wait for it, while the window stays alive."""
    done = threading.Event()

    def run():
        try:
            fn()
        finally:
            done.set()
    threading.Thread(target=run, daemon=True).start()
    if done.wait(0.2):
        return
    end = time.monotonic() + WAIT + 20
    tick = GLib.timeout_add(50, lambda: True)
    while not done.is_set() and time.monotonic() < end:
        GLib.MainContext.default().iteration(True)
    GLib.source_remove(tick)
