"""Draw the page's icon, a gauge, and put it into index.html as data.

Inside the page, because the phone page sits behind a sign-in and an icon file there would answer with the login page.
Run after changing the drawing: python claude_usage/page/make_icons.py
"""
import base64
import io
import math
import re
from pathlib import Path

from PIL import Image, ImageDraw

ORANGE, DIAL, REST, NEEDLE = "#d97757", "#ffffff", "#f3c3b1", "#1f1238"
K = 8


class Pen:
    """Draws on a 180 grid, eight times too large so the edges come out smooth. `zoom` enlarges the drawing around
    `middle` for the tab sizes, where the normal margin leaves too few pixels."""
    def __init__(self, image, zoom=1.0, middle=(90, 90)):
        self.draw, self.k = ImageDraw.Draw(image), K * zoom
        self.dx, self.dy = (90 * K - v * self.k if zoom != 1 else 0 for v in middle)

    def dot(self, x, y, r, fill):
        x, y, r = x * self.k + self.dx, y * self.k + self.dy, r * self.k
        self.draw.ellipse((x - r, y - r, x + r, y + r), fill=fill)

    def line(self, points, width, fill):
        self.draw.line([(x * self.k + self.dx, y * self.k + self.dy) for x, y in points], fill=fill, width=round(width * self.k))
        for x, y in points:
            self.dot(x, y, width / 2, fill)

    def ring(self, x, y, r, start, end, width, fill, caps=()):
        """Part of a ring, clockwise from the right, `r` to the middle of the line; round ends at the angles in `caps`."""
        big, cx, cy = (r + width / 2) * self.k, x * self.k + self.dx, y * self.k + self.dy
        self.draw.arc((cx - big, cy - big, cx + big, cy + big), start, end, fill=fill, width=round(width * self.k))
        for angle in caps:
            self.dot(x + r * math.cos(math.radians(angle)), y + r * math.sin(math.radians(angle)), width / 2, fill)


def draw(size, rounded):
    """Rounded for browser tabs; a full square for the iPhone, which rounds it itself."""
    image = Image.new("RGBA", (180 * K, 180 * K), (0, 0, 0, 0))
    ImageDraw.Draw(image).rounded_rectangle((0, 0, 180 * K - 1, 180 * K - 1), 40 * K if rounded else 0, fill=ORANGE)
    pen = Pen(image, 1.2 if size <= 32 else 1, (90, 88))
    pen.ring(90, 102, 54, 310, 390, 22, REST, caps=(390,))
    pen.ring(90, 102, 54, 150, 314, 22, DIAL, caps=(150,))
    tip = math.radians(310)
    pen.line([(90, 102), (90 + 34 * math.cos(tip), 102 + 34 * math.sin(tip))], 12, NEEDLE)
    pen.dot(90, 102, 13, NEEDLE)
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
