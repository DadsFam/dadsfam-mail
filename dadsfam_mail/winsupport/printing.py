"""Printing a message without the web engine: the headers and the text, laid out on A4/Letter pages."""
from gi.repository import Gtk, Pango, PangoCairo


def print_text(parent, title, header_lines, body):
    op = Gtk.PrintOperation()
    op.set_job_name(title or "Message")
    op.set_embed_page_setup(True)
    op.set_unit(Gtk.Unit.POINTS)
    state = {}

    def layout_for(ctx):
        lay = ctx.create_pango_layout()
        lay.set_width(int(ctx.get_width() * Pango.SCALE))
        lay.set_wrap(Pango.WrapMode.WORD_CHAR)
        lay.set_font_description(Pango.FontDescription.from_string("Segoe UI, Cantarell, sans-serif 10.5"))
        esc = lambda s: (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        head = "".join(f"<b>{esc(h)}</b>\n" if i == 0 else f"{esc(h)}\n" for i, h in enumerate(header_lines))
        lay.set_markup(f"<span size='large'>{head}</span>\n{esc(body)}", -1)
        return lay

    def begin(op_, ctx):
        lay = layout_for(ctx)
        height = ctx.get_height()
        pages, page_start, y0 = [], 0, 0.0
        it = lay.get_iter()
        while True:
            line_rect = it.get_line_extents()[1]
            top = line_rect.y / Pango.SCALE
            bottom = (line_rect.y + line_rect.height) / Pango.SCALE
            if bottom - y0 > height and it.get_index() != page_start:
                pages.append((page_start, y0))
                page_start, y0 = it.get_index(), top
            if not it.next_line():
                break
        pages.append((page_start, y0))
        state["layout"], state["pages"] = lay, pages
        op_.set_n_pages(len(pages))

    def draw(op_, ctx, n):
        lay = state["layout"]
        _start, y0 = state["pages"][n]
        end_y = state["pages"][n + 1][1] if n + 1 < len(state["pages"]) else None
        cr = ctx.get_cairo_context()
        cr.rectangle(0, 0, ctx.get_width(), ctx.get_height())
        cr.clip()
        it = lay.get_iter()
        while True:
            line = it.get_line_readonly()
            rect = it.get_line_extents()[1]
            top = rect.y / Pango.SCALE
            if top >= y0 and (end_y is None or top < end_y):
                baseline = it.get_baseline() / Pango.SCALE
                cr.move_to(rect.x / Pango.SCALE, baseline - y0)
                PangoCairo.show_layout_line(cr, line)
            if not it.next_line():
                break

    op.connect("begin-print", begin)
    op.connect("draw-page", draw)
    try:
        op.run(Gtk.PrintOperationAction.PRINT_DIALOG, parent)
        return True
    except Exception as e:
        print("print:", e)
        return False
