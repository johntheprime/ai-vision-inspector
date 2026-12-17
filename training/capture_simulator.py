"""Simulate a fixed-position industrial camera writing units into a watched dir.

Each generated image is a fresh "capture" of the juice packaging at a specified
camera position, with production-like variation: deformation, size, color,
compression, angle, position and distortion. A configurable fraction of units
carry injected defects (contamination or surface flaw) with ground-truth bboxes.

The watched directory is the integration seam: point the model/inference script
(or a real capture service) at it. Outputs are git-ignored generated assets.

Example:
  training/.venv/bin/python training/capture_simulator.py --count 120 --defect-rate 0.35 \
      --out training/capture/incoming
"""

from __future__ import annotations

import argparse
import json
import math
import random
from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter

LABELS = ("clean", "contamination", "flaw")


def distort(image: Image.Image, amount: float) -> Image.Image:
    """Barrel/pincushion lens distortion via a sampled displacement grid."""
    w, h = image.size
    src = image.load()
    out = Image.new("RGB", (w, h))
    dst = out.load()
    cx, cy = w / 2, h / 2
    max_r = math.hypot(cx, cy)
    k = amount
    for y in range(h):
        dy = (y - cy) / max_r
        for x in range(w):
            dx = (x - cx) / max_r
            r2 = dx * dx + dy * dy
            factor = 1.0 + k * r2
            sx = int(cx + (x - cx) * factor)
            sy = int(cy + (y - cy) * factor)
            if 0 <= sx < w and 0 <= sy < h:
                dst[x, y] = src[sx, sy]
            else:
                dst[x, y] = (206, 208, 211)
    return out


def apply_variation(base: Image.Image, rng: random.Random, cfg: dict) -> tuple[Image.Image, dict]:
    img = base.copy()
    applied: dict = {}

    # Size: product appears larger/smaller as it approaches the camera.
    scale = rng.uniform(cfg["size-min"], cfg["size-max"])
    nw, nh = int(base.width * scale), int(base.height * scale)
    img = img.resize((nw, nh), Image.Resampling.BICUBIC)
    applied["size"] = round(scale, 3)

    # Angle: small yaw/roll of the carton in the field of view.
    angle = rng.uniform(-cfg["angle"], cfg["angle"])
    img = img.rotate(angle, resample=Image.Resampling.BICUBIC, expand=False,
                     fillcolor=(206, 208, 211))
    applied["angle"] = round(angle, 2)

    # Position: fixed camera, unit offset within the ROI.
    ox = rng.randint(-cfg["position"], cfg["position"])
    oy = rng.randint(-cfg["position"], cfg["position"])
    canvas = Image.new("RGB", base.size, (206, 208, 211))
    canvas.paste(img, ((base.width - nw) // 2 + ox, (base.height - nh) // 2 + oy))
    img = canvas
    applied["position"] = [ox, oy]

    # Deformation: mild perspective-like stretch.
    sx = rng.uniform(1 - cfg["deformation"], 1 + cfg["deformation"])
    sy = rng.uniform(1 - cfg["deformation"], 1 + cfg["deformation"])
    img = img.resize((max(1, int(img.width * sx)), max(1, int(img.height * sy))),
                     Image.Resampling.BICUBIC).resize(base.size, Image.Resampling.BICUBIC)
    applied["deformation"] = [round(sx, 3), round(sy, 3)]

    # Distortion: lens barrel/pincushion.
    k = rng.uniform(-cfg["distortion"], cfg["distortion"])
    if abs(k) > 1e-3:
        img = distort(img, k)
    applied["distortion"] = round(k, 4)

    # Color: brightness / contrast / saturation drift from lighting shifts.
    bright = rng.uniform(1 - cfg["color"], 1 + cfg["color"])
    contrast = rng.uniform(1 - cfg["color"], 1 + cfg["color"])
    saturation = rng.uniform(1 - cfg["color"], 1 + cfg["color"])
    img = ImageEnhance.Brightness(img).enhance(bright)
    img = ImageEnhance.Contrast(img).enhance(contrast)
    img = ImageEnhance.Color(img).enhance(saturation)
    applied["color"] = [round(v, 3) for v in (bright, contrast, saturation)]

    # Slight blur to emulate depth of field / motion during exposure.
    blur = rng.uniform(0, cfg["blur"])
    if blur > 0.05:
        img = img.filter(ImageFilter.GaussianBlur(blur))
    applied["blur"] = round(blur, 3)

    return img, applied


def inject_defect(img: Image.Image, label: str, rng: random.Random) -> dict:
    draw = ImageDraw.Draw(img)
    w, h = img.size
    if label == "contamination":
        # Foreign material: dark specks and a hair/fiber on the product face.
        cx = rng.randint(int(w * 0.36), int(w * 0.64))
        cy = rng.randint(int(h * 0.32), int(h * 0.72))
        radius = rng.randint(3, 9)
        color = (rng.randint(30, 90), rng.randint(25, 70), rng.randint(20, 60))
        draw.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), fill=color)
        for _ in range(rng.randint(1, 5)):
            px, py = cx + rng.randint(-20, 20), cy + rng.randint(-20, 20)
            r = rng.randint(1, 4)
            draw.ellipse((px - r, py - r, px + r, py + r), fill=color)
        if rng.random() < 0.5:
            x2, y2 = cx + rng.randint(-60, 60), cy + rng.randint(-50, 50)
            draw.line((cx, cy, x2, y2), fill=color, width=rng.randint(1, 2))
        return {"type": "contamination", "bbox": [cx - 24, cy - 24, cx + 24, cy + 24]}
    if label == "flaw":
        # Surface flaw: a dark crease/scuff on the carton face (visible in grayscale).
        x1 = rng.randint(int(w * 0.42), int(w * 0.56))
        y1 = rng.randint(int(h * 0.38), int(h * 0.62))
        x2, y2 = x1 + rng.randint(28, 64), y1 + rng.randint(-14, 14)
        draw.line((x1, y1, x2, y2), fill=(64, 58, 48), width=3)
        draw.line((x1 + 2, y1 + 3, x2 + 2, y2 + 3), fill=(120, 112, 96), width=1)
        return {"type": "flaw", "bbox": [min(x1, x2) - 6, min(y1, y2) - 6,
                                         max(x1, x2) + 6, max(y1, y2) + 6]}
    return {"type": "none", "bbox": []}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path,
                        default=Path(__file__).parent / "capture" / "base" / "juice_carton.png")
    parser.add_argument("--out", type=Path,
                        default=Path(__file__).parent / "capture" / "incoming")
    parser.add_argument("--count", type=int, default=120)
    parser.add_argument("--defect-rate", type=float, default=0.35)
    parser.add_argument("--seed", type=int, default=17)
    parser.add_argument("--size-min", type=float, default=0.88)
    parser.add_argument("--size-max", type=float, default=1.0)
    parser.add_argument("--angle", type=float, default=4.0)
    parser.add_argument("--position", type=int, default=26)
    parser.add_argument("--deformation", type=float, default=0.035)
    parser.add_argument("--distortion", type=float, default=0.06)
    parser.add_argument("--color", type=float, default=0.14)
    parser.add_argument("--blur", type=float, default=0.8)
    parser.add_argument("--compression", type=int, default=88,
                        help="JPEG quality for the simulated camera output")
    args = parser.parse_args()

    if not args.base.exists():
        raise SystemExit(f"base image missing: {args.base} (run make_base_image.py first)")
    if not 0.0 <= args.defect_rate <= 1.0:
        raise SystemExit("--defect-rate must be between 0 and 1")

    rng = random.Random(args.seed)
    base = Image.open(args.base).convert("RGB")
    args.out.mkdir(parents=True, exist_ok=True)
    # argparse exposes hyphenated flags with underscores; pass canonical keys.
    cfg = dict(vars(args),
               **{"size-min": args.size_min, "size-max": args.size_max})
    manifest = args.out / "manifest.jsonl"
    counts = {label: 0 for label in LABELS}

    with manifest.open("w", encoding="utf-8") as fh:
        for index in range(1, args.count + 1):
            label = "clean" if rng.random() > args.defect_rate else rng.choice(("contamination", "flaw"))
            counts[label] += 1
            img, applied = apply_variation(base, rng, cfg)
            defect = inject_defect(img, label, rng) if label != "clean" else {"type": "none", "bbox": []}
            name = f"unit_{index:05d}_{label}.jpg"
            img.save(args.out / name, quality=args.compression)
            record = {
                "file": name,
                "label": label,
                "camera": "cam-01",
                "camera_position": "fixed-overhead-station-1",
                "variation": applied,
                "compression_quality": args.compression,
                "defects": [defect] if label != "clean" else [],
            }
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    print(f"captured {args.count} units into {args.out} (labels: {counts}), manifest: {manifest}")


if __name__ == "__main__":
    main()
