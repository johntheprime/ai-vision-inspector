#!/usr/bin/env python3
"""Generate a synthetic inspection dataset for the Paddle model.

The image characteristics follow publicly documented industrial defect classes:
  - DairyFusion AI yoghurt-cup defects (dust particles, hair, eyelash, insect,
    plastic particle, residue, water bubble) -- CC BY-SA 4.0 reference only.
  - NEU / NEU-DET steel surface defects (scratches, crazing, pitting,
    patches, inclusions, rolled-in scale).
  - MVTec AD / VisA surface-damage examples on food bottles and tablets.

No source image is copied: every pixel is synthesized locally with the Python
standard library, so the dataset is reproducible and free of licensing baggage.
Output is 8-bit grayscale PNG, matching the C++ inference contract
[batch, 1, H, W] normalised to 0..1.

Usage:
    python3 training/generate_defects.py --count 100 --clean 20
"""

from __future__ import annotations

import argparse
import json
import math
import random
import struct
import zlib
from pathlib import Path

WIDTH = 640
HEIGHT = 480

CONTAMINATION = ("dust", "hair", "fiber", "insect", "residue", "water_bubble")
FLAWS = ("scratch", "dent", "crazing", "pitting", "patch", "inclusion")


def write_png(path: Path, pixels: bytearray, width: int, height: int) -> None:
    raw = bytearray()
    for y in range(height):
        raw.append(0)
        raw.extend(pixels[y * width : (y + 1) * width])

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(bytes(raw), 6))
        + chunk(b"IEND", b"")
    )
    path.write_bytes(png)


def base_image(width: int, height: int, rng: random.Random) -> bytearray:
    """A label-like package surface with gentle illumination variation."""
    pixels = bytearray(width * height)
    label_x0, label_y0 = int(width * 0.16), int(height * 0.22)
    label_x1, label_y1 = int(width * 0.84), int(height * 0.78)
    for y in range(height):
        band = 8.0 * math.sin(y / 41.0) + 4.0 * math.sin(y / 13.0)
        for x in range(width):
            shade = 154.0 + band + 5.0 * math.sin(x / 67.0) + rng.gauss(0.0, 2.6)
            if label_x0 <= x <= label_x1 and label_y0 <= y <= label_y1:
                shade += 18.0
                if (y - label_y0) % 19 < 2:
                    shade -= 12.0
            pixels[y * width + x] = int(max(0, min(255, shade)))
    return pixels


class Canvas:
    def __init__(self, pixels: bytearray, width: int, height: int):
        self.pixels = pixels
        self.width = width
        self.height = height
        self.min_x = width
        self.min_y = height
        self.max_x = 0
        self.max_y = 0
        self.touched = False

    def stamp(self, x: int, y: int, delta: int) -> None:
        if x < 0 or y < 0 or x >= self.width or y >= self.height or delta == 0:
            return
        index = y * self.width + x
        value = self.pixels[index] + delta
        self.pixels[index] = max(0, min(255, value))
        self.touched = True
        self.min_x = min(self.min_x, x)
        self.min_y = min(self.min_y, y)
        self.max_x = max(self.max_x, x)
        self.max_y = max(self.max_y, y)

    def disc(self, cx: float, cy: float, rx: float, ry: float, delta: int) -> None:
        for y in range(int(cy - ry - 1), int(cy + ry + 2)):
            for x in range(int(cx - rx - 1), int(cx + rx + 2)):
                if ((x - cx) / rx) ** 2 + ((y - cy) / ry) ** 2 <= 1.0:
                    self.stamp(x, y, delta)

    def line(self, x0: float, y0: float, x1: float, y1: float,
             delta: int, thickness: int = 1) -> None:
        steps = int(max(abs(x1 - x0), abs(y1 - y0))) + 1
        for step in range(steps + 1):
            t = step / steps
            x = x0 + (x1 - x0) * t
            y = y0 + (y1 - y0) * t
            for dy in range(-thickness, thickness + 1):
                for dx in range(-thickness, thickness + 1):
                    self.stamp(int(x + dx), int(y + dy), delta)

    def bbox(self) -> list[int]:
        if not self.touched:
            return [0, 0, 0, 0]
        x = max(0, self.min_x - 2)
        y = max(0, self.min_y - 2)
        return [x, y, min(self.width - x, self.max_x - x + 5),
                min(self.height - y, self.max_y - y + 5)]


def place(canvas: Canvas) -> tuple[float, float]:
    return (canvas.width * random.uniform(0.08, 0.92),
            canvas.height * random.uniform(0.08, 0.92))


def render_defect(kind: str, canvas: Canvas, rng: random.Random) -> dict:
    cx, cy = place(canvas)
    severity = round(rng.uniform(0.05, 0.95), 3)

    if kind == "dust":
        for _ in range(rng.randint(6, 18)):
            x = cx + rng.gauss(0, 11)
            y = cy + rng.gauss(0, 9)
            canvas.disc(x, y, rng.uniform(1.0, 3.2), rng.uniform(1.0, 3.0),
                        -rng.randint(45, 95))
    elif kind == "hair":
        x1 = cx + rng.uniform(-70, 70)
        y1 = cy + rng.uniform(-60, 60)
        mid_x = (cx + x1) / 2 + rng.uniform(-18, 18)
        mid_y = (cy + y1) / 2 + rng.uniform(-18, 18)
        canvas.line(cx, cy, mid_x, mid_y, -85)
        canvas.line(mid_x, mid_y, x1, y1, -80)
    elif kind == "fiber":
        angle = rng.uniform(0, 2 * math.pi)
        length = rng.uniform(18, 55)
        dx, dy = math.cos(angle) * length, math.sin(angle) * length
        canvas.line(cx, cy, cx + dx, cy + dy, rng.choice((-65, 55)), 1)
    elif kind == "insect":
        canvas.disc(cx, cy, 4.5, 2.5, -95)
        canvas.disc(cx + 6, cy, 2.5, 2.0, -90)
        for offset in (-3, 0, 3):
            canvas.line(cx + offset, cy - 1, cx + offset - 4, cy - 7, -70)
            canvas.line(cx + offset, cy + 1, cx + offset + 4, cy + 7, -70)
    elif kind == "residue":
        for _ in range(90):
            dx, dy = rng.gauss(0, 10), rng.gauss(0, 8)
            canvas.stamp(int(cx + dx), int(cy + dy), -rng.randint(5, 30))
    elif kind == "water_bubble":
        radius = rng.uniform(5, 11)
        for angle in range(0, 360, 4):
            rad = math.radians(angle)
            x = cx + math.cos(rad) * radius
            y = cy + math.sin(rad) * radius
            canvas.stamp(int(x), int(y), -35)
            canvas.stamp(int(x + math.cos(rad) * 1.5),
                         int(y + math.sin(rad) * 1.5), 30)
    elif kind == "scratch":
        angle = rng.uniform(0, 2 * math.pi)
        length = rng.uniform(45, 165)
        dx, dy = math.cos(angle) * length, math.sin(angle) * length
        canvas.line(cx, cy, cx + dx, cy + dy,
                    rng.choice((-70, 62)), rng.choice((1, 1, 2)))
    elif kind == "dent":
        canvas.disc(cx - 2, cy - 2, 14, 9, -38)
        canvas.disc(cx + 3, cy + 3, 13, 8, 26)
    elif kind == "crazing":
        for _ in range(rng.randint(3, 6)):
            angle = rng.uniform(0, 2 * math.pi)
            length = rng.uniform(20, 65)
            x1 = cx + math.cos(angle) * length
            y1 = cy + math.sin(angle) * length
            canvas.line(cx, cy, x1, y1, -55)
            canvas.line(x1, y1, x1 + rng.uniform(-12, 12),
                        y1 + rng.uniform(-12, 12), -45)
    elif kind == "pitting":
        for _ in range(rng.randint(7, 16)):
            x = cx + rng.gauss(0, 16)
            y = cy + rng.gauss(0, 13)
            canvas.disc(x, y, rng.uniform(0.8, 2.4), rng.uniform(0.8, 2.2), -72)
    elif kind == "patch":
        for _ in range(140):
            x = cx + rng.gauss(0, 17)
            y = cy + rng.gauss(0, 13)
            canvas.stamp(int(x), int(y), -rng.randint(10, 45))
    elif kind == "inclusion":
        for _ in range(5):
            canvas.disc(cx + rng.gauss(0, 4), cy + rng.gauss(0, 3),
                        rng.uniform(1.5, 3.5), rng.uniform(1.2, 2.8), -88)
    else:
        raise ValueError(f"unknown defect kind: {kind}")

    return {"type": kind, "bbox_xywh": canvas.bbox(), "severity": severity}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=100, help="defective images")
    parser.add_argument("--clean", type=int, default=20, help="clean hard negatives")
    parser.add_argument("--seed", type=int, default=20261216)
    parser.add_argument("--width", type=int, default=WIDTH)
    parser.add_argument("--height", type=int, default=HEIGHT)
    parser.add_argument("--out", type=Path, default=Path("training/generated"))
    args = parser.parse_args()

    rng = random.Random(args.seed)
    args.out.mkdir(parents=True, exist_ok=True)
    manifest = {
        "seed": args.seed,
        "width": args.width,
        "height": args.height,
        "image_format": "PNG, 8-bit grayscale",
        "model_input": "[batch, 1, H, W] float normalised to 0..1",
        "images": [],
    }

    def emit(canvas: Canvas, index: int, label: str, defects: list[dict]) -> None:
        name = f"{label}_{index:04d}.png"
        write_png(args.out / name, canvas.pixels, args.width, args.height)
        manifest["images"].append({
            "file": name,
            "label": label,
            "unit_pass": label == "clean",
            "defects": defects,
        })

    for index in range(args.count):
        label = "contamination" if index % 3 else "flaw"
        canvas = Canvas(base_image(args.width, args.height, rng), args.width, args.height)
        pool = CONTAMINATION if label == "contamination" else FLAWS
        defects = []
        for _ in range(rng.randint(1, 3)):
            kind = rng.choice(pool)
            defects.append(render_defect(kind, canvas, rng))
        emit(canvas, index, label, defects)

    for index in range(args.clean):
        canvas = Canvas(base_image(args.width, args.height, rng), args.width, args.height)
        emit(canvas, index, "clean", [])

    (args.out / "manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(f"generated {args.count} defective + {args.clean} clean images in {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
