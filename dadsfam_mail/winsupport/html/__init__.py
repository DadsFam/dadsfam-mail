"""A small layout engine for the HTML that mail uses (Windows has no web engine in our bundle).

    dom.py       text of the mail  ->  a tree of elements, forgiving like a browser
    css.py       style sheets, style="" and old attributes  ->  one finished style per element
    boxes.py     elements and styles  ->  boxes (blocks, lines of text, tables, pictures)
    layout.py    boxes and a width  ->  places and sizes
    paint.py     draws boxes on the screen (GTK) or on paper (cairo)
    pictures.py  finds, checks and decodes pictures
    page.py      puts the steps together for one message

Nothing in a mail can run: there is no script, no form, no frame and no redirect here at all, and
pictures from the internet are only fetched when the caller allows it.
"""
