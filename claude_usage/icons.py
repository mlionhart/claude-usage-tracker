"""Draw the two tray icons.

5-hour: filled tile. Weekly: dark tile with a colored frame. A white corner dot
marks an estimate; gray means the data is stale or missing.
"""

import io

from PIL import Image, ImageDraw, ImageFont

GREEN, AMBER, RED, GRAY = (63, 185, 80), (230, 170, 30), (235, 75, 70), (125, 125, 125)
SCALE = 4  # draw large, then shrink for smooth edges


def color(value):
    if value is None:
        return GRAY
    return RED if value >= 85 else AMBER if value >= 60 else GREEN


def _font(size):
    for name in ("arialbd.ttf", "segoeuib.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size)


def render(value, filled, estimated=False, stale=False, size=32):
    edge = size * SCALE
    image = Image.new("RGBA", (edge, edge), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    tone = GRAY if stale else color(value)
    box = (0, 0, edge - 1, edge - 1)
    if filled:
        draw.rounded_rectangle(box, radius=edge // 6, fill=tone)
        ink = (0, 0, 0) if tone != RED else (255, 255, 255)
    else:
        draw.rounded_rectangle(box, radius=edge // 6, fill=(25, 25, 28), outline=tone,
                               width=max(SCALE, edge // 14))
        ink = (255, 255, 255)
    text = "?" if value is None else str(int(value + 0.5))
    room = edge * (0.94 if filled else 0.80)
    font_size = int(edge * 0.82)
    while True:
        font = _font(font_size)
        left, top, right, bottom = draw.textbbox((0, 0), text, font=font)
        if right - left <= room or font_size <= 8:
            break
        font_size -= 2
    draw.text(((edge - (right - left)) / 2 - left, (edge - (bottom - top)) / 2 - top),
              text, font=font, fill=ink)
    if estimated and not stale:
        r = edge // 5
        draw.ellipse((edge - r - 1, 0, edge - 1, r), fill=(255, 255, 255), outline=(0, 0, 0), width=SCALE)
    return image.resize((size, size), Image.LANCZOS)


def png(image):
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


def window_icon(size=64):
    """Three rising bars on blue, for the window and the taskbar."""
    edge = size * SCALE
    image = Image.new("RGBA", (edge, edge), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((0, 0, edge - 1, edge - 1), radius=edge // 5, fill=(28, 95, 180))
    for i, height in enumerate((0.26, 0.42, 0.58)):
        left = edge * (0.2 + i * 0.22)
        draw.rounded_rectangle((left, edge * (0.79 - height), left + edge * 0.16, edge * 0.79),
                               radius=edge // 28, fill=(255, 255, 255))
    return png(image.resize((size, size), Image.LANCZOS))
