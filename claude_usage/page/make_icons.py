"""Draw the page's icon, a U-shaped cup partly full, and put it into index.html as data.

Inside the page, because the phone page sits behind a sign-in and an icon file there would answer with the login page.
Run after changing the drawing: python claude_usage/page/make_icons.py
"""
import base64
import io
import math
import re
from pathlib import Path

from PIL import Image, ImageDraw

ORANGE, INK, WHITE = "#c6613f", "#1f1238", "#ffffff"
SCALE = 8


def draw(size, rounded):
    """Rounded for browser tabs; a full square for the iPhone, which rounds it itself."""
    edge, small = size * SCALE, size <= 32
    side, top, bottom, wall = (.125, .125, .875, .125) if small else (.2, .19, .82, .1)
    gap, wave = (0, 0) if small else (.035, .022)
    image = Image.new("RGBA", (edge, edge), (0, 0, 0, 0))
    ImageDraw.Draw(image).rounded_rectangle((0, 0, edge - 1, edge - 1), radius=edge * .2 if rounded else 0, fill=ORANGE)

    def cup(inset, start):
        mask = Image.new("L", (edge, edge), 0)
        pen = ImageDraw.Draw(mask)
        left, right, low = edge * (side + inset), edge * (1 - side - inset), edge * (bottom - inset)
        pen.rectangle((left, edge * start, right, low - (right - left) / 2), fill=255)
        pen.ellipse((left, low - (right - left), right, low), fill=255)
        return mask

    walls = cup(0, top)
    walls.paste(0, (0, 0), cup(wall, -1))
    image.paste(INK, (0, 0), walls)
    drink = cup(wall + gap, -1)
    level = top + (bottom - top) * .4166
    surface = [(x, edge * (level + wave * math.sin((x / edge - .5) * 2 * math.pi / .4))) for x in range(0, edge + 4, 4)]
    ImageDraw.Draw(drink).polygon([(0, -edge), *surface, (edge + 4, -edge)], fill=0)
    image.paste(WHITE, (0, 0), drink)
    return image.resize((size, size), Image.LANCZOS)


def link(rel, size, rounded):
    out = io.BytesIO()
    image = draw(size, rounded)
    (image if rounded else image.convert("RGB")).save(out, "PNG", optimize=True)
    return (f'<link rel="{rel}" sizes="{size}x{size}" type="image/png" '
            f'href="data:image/png;base64,{base64.b64encode(out.getvalue()).decode()}">')


if __name__ == "__main__":
    page = Path(__file__).with_name("index.html")
    text = page.read_bytes().decode("utf-8")
    text = re.sub(r'<link rel="(icon|apple-touch-icon)"[^>]*>\r?\n', "", text)
    links = "\n".join([link("icon", 16, True), link("icon", 32, True), link("apple-touch-icon", 180, False)])
    page.write_bytes(text.replace("<title>", links + "\n<title>", 1).encode("utf-8"))
