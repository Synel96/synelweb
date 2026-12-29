"""The decorated cards with the QR code of a gift.

The pictures in cards/<language>/ have everything but the dots of the code; they are drawn by
`npm run qr -- templates <folder>` of merengo.eu, for a code of SIZE × SIZE.
"""

from io import BytesIO
from pathlib import Path

import segno
from PIL import Image, ImageDraw

from .models import Order

FOLDER = Path(__file__).parent / "cards"
SCALE = 3  # pixels of the pictures for one unit of the drawing
PANEL = (105, 196, 290)  # x, y and size of the light square under the code
QUIET = 3.4
VERSION, SIZE = 5, 37
# Room for our mark in the middle; the strongest error correction makes up for it.
HOLE = int(SIZE * 0.11)
FINE = 4  # drawn this much bigger, for smooth edges


def draw(card, url, language="hu"):
    card = card if card in Order.Card.values else Order.Card.OTHER
    picture = Image.open(FOLDER / language / f"{card}.png").convert("RGB")
    unit = PANEL[2] * SCALE / (SIZE + 2 * QUIET)
    left, top = PANEL[0] * SCALE + QUIET * unit, PANEL[1] * SCALE + QUIET * unit
    # The three big squares are in the picture already, in the colour of this card.
    ink = picture.getpixel((round(left + 3.5 * unit), round(top + 3.5 * unit)))
    side = round(SIZE * unit)
    dots = Image.new("L", (side * FINE, side * FINE))
    pen = ImageDraw.Draw(dots)
    step = side * FINE / SIZE
    code = segno.make(url, error="h", version=VERSION, micro=False, boost_error=False).matrix
    for y, row in enumerate(code):
        for x, dark in enumerate(row):
            eye = (x < 7 and y < 7) or (x >= SIZE - 7 and y < 7) or (x < 7 and y >= SIZE - 7)
            covered = max(abs(x - SIZE // 2), abs(y - SIZE // 2)) <= HOLE
            if dark and not eye and not covered:
                pen.rounded_rectangle(
                    (x * step, y * step, (x + 1) * step, (y + 1) * step), radius=0.22 * step, fill=255
                )
    mask = dots.resize((side, side), Image.Resampling.LANCZOS)
    picture.paste(ink, (round(left), round(top)), mask)
    return picture


def png(picture):
    file = BytesIO()
    picture.save(file, "PNG", optimize=True)
    return file.getvalue()


def pdf(picture):
    """10 × 14 cm, in the middle of an A4 sheet."""
    dpi = picture.width / 10 * 2.54
    sheet = Image.new("RGB", (round(21 / 2.54 * dpi), round(29.7 / 2.54 * dpi)), "white")
    sheet.paste(picture, ((sheet.width - picture.width) // 2, (sheet.height - picture.height) // 2))
    file = BytesIO()
    sheet.save(file, "PDF", resolution=dpi, quality=95)
    return file.getvalue()
