"""Generate a synthetic juice-packaging 'product photo' used as the capture base.

The image is a clean, unbranded carton on a belt, rendered with Pillow. It is a
stand-in for a licensed real product photograph: drop a real photo at the same
path to use production imagery instead. The capture simulator treats this file
as the nominal unit seen by a fixed-position camera.

Output is a generated asset, git-ignored (training/capture/).
"""

from __future__ import annotations

import argparse
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont


def load_font(size: int):
    try:
        return ImageFont.truetype("/System/Library/Fonts/Supplemental/Arial.ttf", size)
    except OSError:
        return ImageFont.load_default()


def make_base(width: int = 640, height: int = 480) -> Image.Image:
    """Render a clean juice carton centred in the camera field of view."""
    img = Image.new("RGB", (width, height), (206, 208, 211))
    draw = ImageDraw.Draw(img)

    # Belt: subtle horizontal bands and a slightly out-of-focus background.
    for y in range(height):
        shade = int(196 + 14 * (y / height))
        draw.line((0, y, width, y), fill=(shade, shade + 2, shade + 5))
    for band in range(0, width, 96):
        draw.line((band, int(height * 0.72), band, height), fill=(180, 183, 188), width=2)
    img = img.filter(ImageFilter.GaussianBlur(0.6))
    draw = ImageDraw.Draw(img)

    # Carton body: a few faces to give the fixed camera a 3D product shape.
    cx = width // 2
    top, bottom = int(height * 0.18), int(height * 0.86)
    left, right = cx - 92, cx + 92
    draw.polygon([(left, top), (cx, top - 34), (right, top), (cx, top + 30)], fill=(247, 246, 240))
    draw.rectangle((left, top, right, bottom), fill=(252, 250, 243), outline=(214, 210, 198), width=2)
    draw.polygon([(right, top), (right + 26, top - 22), (right + 26, bottom - 28), (right, bottom)],
                 fill=(231, 227, 214))

    # Label band and fruit motif, kept simple so defects are the only anomalies.
    label_top, label_bottom = top + 96, bottom - 104
    draw.rectangle((left + 8, label_top, right - 8, label_bottom), fill=(255, 244, 214))
    font = load_font(24)
    small = load_font(15)
    draw.text((left + 22, label_top + 14), "ORANGE", fill=(186, 84, 18), font=font)
    draw.text((left + 22, label_top + 46), "JUICE", fill=(186, 84, 18), font=font)
    draw.ellipse((right - 70, label_bottom - 76, right - 18, label_bottom - 24),
                 fill=(247, 158, 37), outline=(214, 112, 20), width=2)
    draw.text((left + 22, label_bottom - 30), "100%  -  1L", fill=(96, 74, 44), font=small)
    draw.rectangle((left + 20, top + 22, right - 20, top + 62), fill=(242, 238, 224))

    return img.filter(ImageFilter.GaussianBlur(0.35))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path,
                        default=Path(__file__).parent / "capture" / "base" / "juice_carton.png")
    parser.add_argument("--width", type=int, default=640)
    parser.add_argument("--height", type=int, default=480)
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    make_base(args.width, args.height).save(args.output)
    print(f"base image written to {args.output} ({args.width}x{args.height})")


if __name__ == "__main__":
    main()
