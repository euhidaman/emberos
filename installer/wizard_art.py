"""Compose the native Windows wizard bitmaps from the two original marks."""
from pathlib import Path

from PIL import Image, ImageDraw, ImageOps


def place(canvas, mark, center, bounds):
    """Fit the visible mark without a change to its proportions or colors."""
    box = mark.getchannel("A").getbbox()
    if not box:
        raise ValueError("The installer artwork is empty.")
    mark = ImageOps.contain(mark.crop(box), bounds, Image.Resampling.LANCZOS)
    origin = (center[0] - mark.width // 2, center[1] - mark.height // 2)
    canvas.paste(mark, origin, mark)


def sidebar(flame, logo):
    # Draw at higher resolution to keep edges smooth at the native dialog size.
    scale = 4
    size = (164, 314)
    panel = Image.new("RGB", tuple(n * scale for n in size), "white")
    draw = ImageDraw.Draw(panel)
    for y in range(244 * scale):
        t = y / (244 * scale)
        color = (round(9 + 22 * t), round(25 + 81 * t), round(65 + 175 * t))
        draw.line((0, y, panel.width, y), fill=color)

    # Three offset arcs lead from the blue field into the white publisher area.
    for y, offset, color in [(177, 32, "#589EFF"), (202, -43, "#A6D5FF"), (223, 0, "white")]:
        x = 82 + offset
        draw.ellipse(tuple(n * scale for n in (x - 164, y, x + 164, y + 224)), fill=color)
    place(panel, flame, (82 * scale, 96 * scale), (94 * scale, 108 * scale))
    place(panel, logo, (82 * scale, 270 * scale), (128 * scale, 44 * scale))
    return panel.resize(size, Image.Resampling.LANCZOS)


def write_bitmaps(icon, directory):
    logo_path = Path(__file__).parent / "assets" / "zevion-logo.png"
    with Image.open(logo_path) as source:
        logo = source.convert("RGBA")
    with Image.open(icon) as source:
        flame = source.convert("RGBA")
    header = Image.new("RGB", (150, 57), "white")
    place(header, logo, (75, 28), (124, 42))
    header_path = directory / "EmberOS-header.bmp"
    sidebar_path = directory / "EmberOS-sidebar.bmp"
    header.save(header_path)
    sidebar(flame, logo).save(sidebar_path)
    return header_path, sidebar_path
