"""Generate the preview-channel application icon (2026-12-12).

Preview builds share the same original open-book/sprout artwork as the stable
icon, but deliberately use a different channel palette so a teacher can tell
the two installations apart at a glance:

* a bright indigo-purple rounded tile instead of the stable dark teal;
* the same cream-white open book and golden two-leaf sprout;
* a gold-ringed cream badge with an indigo "P" in the upper-right corner as
  the explicit preview marker.

The stable artwork remains ``make_app_icon.py`` and ``app_icon.ico``.  This
script only writes preview files beside itself:

* ``app_icon_preview_master.png``      1024x1024 master artwork
* ``app_icon_preview_256.png``         256x256 PNG for preview listings
* ``app_icon_preview.ico``             Windows ICO with 16/24/32/48/64/128/256

Pillow (already a locked backend dependency) is required.  No external artwork
or download is used, and no business data or credential path is touched.
"""

from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from make_app_icon import (  # noqa: E402 - local sibling generator
    CREAM,
    CREAM_SHADE,
    GOLD,
    GOLD_DEEP,
    OUT_SIZES,
    WORK,
    _book_polygon,
    _teardrop_leaf,
)

# Bright indigo-purple channel tile; the book and sprout keep the original
# cream/gold artwork so the product family is still recognisable.
PREVIEW_INDIGO = (86, 72, 224, 255)
PREVIEW_INDIGO_EDGE = (54, 42, 158, 255)


def _draw_preview_badge(draw: ImageDraw.ImageDraw) -> None:
    """Draw the explicit preview marker: a cream badge with an indigo P."""
    cx, cy = 1580, 500
    radius = 300
    draw.ellipse(
        (cx - radius - 24, cy - radius - 24, cx + radius + 24, cy + radius + 24),
        fill=GOLD,
    )
    draw.ellipse(
        (cx - radius, cy - radius, cx + radius, cy + radius),
        fill=CREAM,
    )
    # A blocky, high-contrast "P" that survives down-sampling to 16px.
    stem_left = cx - 150
    stem_right = cx - 82
    draw.rounded_rectangle(
        (stem_left, cy - 180, stem_right, cy + 190),
        radius=28,
        fill=PREVIEW_INDIGO,
    )
    draw.ellipse(
        (cx - 120, cy - 180, cx + 150, cy + 30),
        fill=PREVIEW_INDIGO,
    )
    draw.ellipse(
        (cx - 52, cy - 118, cx + 82, cy - 32),
        fill=CREAM,
    )


def render() -> Image.Image:
    image = Image.new("RGBA", (WORK, WORK), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)

    # Bright indigo rounded square tile with a darker edge for taskbar
    # contrast, mirroring the stable tile geometry exactly.
    draw.rounded_rectangle(
        (0, 0, WORK - 1, WORK - 1),
        radius=430,
        fill=PREVIEW_INDIGO,
        width=8,
        outline=PREVIEW_INDIGO_EDGE,
    )

    spine_x = WORK // 2
    top = 850
    bottom = 1600
    spread = 560
    flare = 46
    cover = _book_polygon(
        spine_x, top - 36, bottom + 60, spread + 44, flare + 4
    )
    draw.polygon(cover, fill=CREAM_SHADE)
    draw.polygon(
        [(spine_x + (spine_x - x), y) for x, y in cover],
        fill=CREAM_SHADE,
    )
    for sign in (-1, 1):
        page = _book_polygon(spine_x, top, bottom, spread, flare)
        draw.polygon(
            [(spine_x + sign * (x - spine_x), y) for x, y in page],
            fill=CREAM,
        )
    draw.rectangle(
        (spine_x - 7, top - 10, spine_x + 7, bottom + 34), fill=PREVIEW_INDIGO
    )

    stem_top = 585
    draw.line(
        [(spine_x, top - 30), (spine_x, stem_top)], fill=GOLD_DEEP, width=58
    )
    draw.ellipse(
        (spine_x - 29, stem_top - 29, spine_x + 29, stem_top + 29),
        fill=GOLD_DEEP,
    )
    _teardrop_leaf(
        draw,
        base=(spine_x - 10, stem_top - 12),
        length=350,
        width=150,
        lean_deg=-34,
        color=GOLD,
    )
    _teardrop_leaf(
        draw,
        base=(spine_x + 10, stem_top - 12),
        length=350,
        width=150,
        lean_deg=34,
        color=GOLD,
    )

    _draw_preview_badge(draw)
    return image


def main() -> None:
    rendered = render()
    master = rendered.resize((1024, 1024), Image.LANCZOS)
    master.save(HERE / "app_icon_preview_master.png")

    frame_256 = master.resize((256, 256), Image.LANCZOS)
    frame_256.save(HERE / "app_icon_preview_256.png")

    frames = [master.resize((size, size), Image.LANCZOS) for size in OUT_SIZES]
    # Match the stable icon writer: the base image is the largest frame and
    # the plugin only appends sizes no larger than that base.
    master.save(
        HERE / "app_icon_preview.ico",
        format="ICO",
        append_images=frames,
        sizes=[(size, size) for size in OUT_SIZES],
    )
    print(f"preview icon files written to {HERE}")


if __name__ == "__main__":
    main()
