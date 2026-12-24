"""Build the logo and favicons from one source image.

    .venv/bin/pip install -e '.[dev]'          # Pillow is a dev dependency
    .venv/bin/python scripts/brand_assets.py [new-source.png] [--color "#d9a441"]

The source (a mark on a transparent background) is kept as assets/brand/aifactory-logo-source.png;
a new one passed on the command line replaces it. Faint leftovers of background removal are dropped,
the mark is cropped and, with --color, painted in one flat colour (the panel's accent by default).
"""
from __future__ import annotations

import argparse
import shutil
from pathlib import Path

from PIL import Image, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
BRAND = ROOT / "assets" / "brand"
PUBLIC = ROOT / "web" / "public"
SOURCE = BRAND / "aifactory-logo-source.png"
BG = (15, 20, 25, 255)  # --bg of the panel


def mark(src: Path, color: str | None, floor: int = 24) -> Image.Image:
    im = Image.open(src).convert("RGBA")
    alpha = im.split()[3].point(lambda a: 0 if a < floor else a)
    if color:
        c = color.lstrip("#")
        im = Image.new("RGBA", im.size, (int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16), 0))
    im.putalpha(alpha)
    box = alpha.getbbox()
    if not box:
        raise SystemExit(f"{src}: no visible mark (is the background transparent?)")
    return im.crop(box)


def square(img: Image.Image, pad: float) -> Image.Image:
    w, h = img.size
    side = int(max(w, h) * (1 + 2 * pad))
    out = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    out.paste(img, ((side - w) // 2, (side - h) // 2), img)
    return out


def bold(img: Image.Image, k: int) -> Image.Image:
    """Thicker strokes so the mark stays legible at 16-48 px."""
    out = img.copy()
    out.putalpha(img.split()[3].filter(ImageFilter.MaxFilter(k)))
    return out


def sized(art: Image.Image, n: int, pad: float, k: int = 0, bg: tuple | None = None) -> Image.Image:
    img = square(bold(art, k) if k else art, pad).resize((n, n), Image.LANCZOS)
    if bg:
        base = Image.new("RGBA", (n, n), bg)
        base.alpha_composite(img)
        img = base
    return img


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("source", nargs="?", type=Path, help="new source image (replaces the kept one)")
    ap.add_argument("--color", default="#d9a441", help='flat colour for the mark, or "" to keep the source colours')
    a = ap.parse_args()
    BRAND.mkdir(parents=True, exist_ok=True)
    PUBLIC.mkdir(parents=True, exist_ok=True)
    if a.source:
        shutil.move(str(a.source), SOURCE)
    art = mark(SOURCE, a.color or None)
    # the mark's stroke is about 1/15 of its width: dilate proportionally for small sizes
    k = lambda n: max(3, (round(art.width / n * 0.55) // 2) * 2 + 1)  # noqa: E731
    sized(art, 512, 0.06).save(BRAND / "aifactory-logo.png", optimize=True)
    sized(art, 256, 0.06).save(PUBLIC / "logo.png", optimize=True)
    sized(art, 180, 0.18, bg=BG).save(PUBLIC / "apple-touch-icon.png", optimize=True)
    i16, i32, i48 = (sized(art, n, 0.04, k(n)) for n in (16, 32, 48))
    i32.save(PUBLIC / "favicon-32.png", optimize=True)
    i48.save(PUBLIC / "favicon.ico", sizes=[(16, 16), (32, 32), (48, 48)], append_images=[i16, i32])
    print(f"mark {art.size[0]}x{art.size[1]} from {SOURCE.relative_to(ROOT)} → "
          f"{BRAND.relative_to(ROOT)}/aifactory-logo.png, {PUBLIC.relative_to(ROOT)}/{{logo,favicon-32,"
          "apple-touch-icon}.png, favicon.ico")


if __name__ == "__main__":
    main()
