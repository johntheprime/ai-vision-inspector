"""Train PP-LCNetV2 on simulated juice-packaging captures and export it.

Input:  a capture directory with manifest.jsonl (see capture_simulator.py).
Output: model.pdmodel + model.pdiparams in --output, matching the C++ contract
        (input name 'image', [batch,1,H,W] in 0..1; output [batch,3] probs).

The model, checkpoints and logs are generated artifacts and are git-ignored.

Example:
  training/.venv/bin/python training/train_inspection_model.py \
      --data training/capture/incoming --output models/inspection \
      --epochs 12 --scale 0.5
"""

from __future__ import annotations

import argparse
import json
import random
from pathlib import Path

import numpy as np
import paddle
from PIL import Image

from pplcnet_v2 import CLASS_NAMES, InspectionNet


def load_dataset(data_dir: Path, tile_size: int, stride: int, seed: int,
                 pos_repeat: int = 6):
    """Build tiles on the exact grid the C++ preprocessor / infer script score.

    Training uses the same native-resolution stride grid as inference so every
    clean tile the model will see at runtime has been labelled clean. A tile is
    positive when the ground-truth defect bbox overlaps it; positives are
    repeated to counter the natural negative majority. Units are split before
    tiling so one unit never crosses the train/validation boundary.
    """
    records = [json.loads(line) for line in (data_dir / "manifest.jsonl").read_text().splitlines() if line.strip()]
    rng = random.Random(seed)
    rng.shuffle(records)
    split = max(1, int(len(records) * 0.8))

    def grid(image):
        w, h = image.size
        for y in range(0, max(1, h - tile_size + 1), stride):
            for x in range(0, max(1, w - tile_size + 1), stride):
                if x + tile_size <= w and y + tile_size <= h:
                    yield x, y

    def overlaps(bbox, x, y):
        return not (bbox[2] < x or bbox[0] > x + tile_size or
                    bbox[3] < y or bbox[1] > y + tile_size)

    def rows(items, repeat):
        for record in items:
            image = Image.open(data_dir / record["file"]).convert("L")
            bbox = record["defects"][0]["bbox"] if record.get("defects") else None
            label = record["label"]
            for x, y in grid(image):
                crop = image.crop((x, y, x + tile_size, y + tile_size))
                pixels = np.asarray(crop, dtype=np.float32).reshape(1, tile_size, tile_size) / 255.0
                hit = bbox is not None and overlaps(bbox, x, y)
                target = np.zeros(len(CLASS_NAMES), dtype=np.float32)
                if hit:
                    target[CLASS_NAMES.index(label)] = 1.0
                yield pixels, target
                if hit:
                    for _ in range(max(0, repeat - 1)):
                        yield pixels, target.copy()

    train = [(pixels, target, record)
             for record in records[:split]
             for pixels, target in rows([record], pos_repeat)]
    val = [(pixels, target, record)
           for record in records[split:]
           for pixels, target in rows([record], 1)]
    return train, val


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=Path(__file__).parent / "capture" / "incoming")
    parser.add_argument("--output", type=Path, default=Path("models/inspection"))
    parser.add_argument("--checkpoints", type=Path, default=Path(__file__).parent / "checkpoints")
    parser.add_argument("--tile-size", type=int, default=224)
    parser.add_argument("--stride", type=int, default=112,
                        help="must match the preprocessor/inference stride")
    parser.add_argument("--epochs", type=int, default=12)
    parser.add_argument("--batch-size", type=int, default=16)
    parser.add_argument("--learning-rate", type=float, default=1e-3)
    parser.add_argument("--scale", type=float, default=0.5,
                        help="width scale; 1.0 = PPLCNetV2_base (6.6M params)")
    parser.add_argument("--seed", type=int, default=17)
    args = parser.parse_args()

    paddle.seed(args.seed)
    np.random.seed(args.seed)
    train_rows, val_rows = load_dataset(args.data, args.tile_size, args.stride, args.seed)
    if not train_rows or not val_rows:
        raise SystemExit("not enough captures; run capture_simulator.py first")

    model = InspectionNet(scale=args.scale)
    optimizer = paddle.optimizer.Adam(learning_rate=args.learning_rate,
                                      parameters=model.parameters())
    loss_fn = paddle.nn.BCELoss()

    args.checkpoints.mkdir(parents=True, exist_ok=True)
    best_loss = float("inf")
    for epoch in range(1, args.epochs + 1):
        model.train()
        rng = random.Random(args.seed + epoch)
        rng.shuffle(train_rows)
        epoch_loss = 0.0
        for start in range(0, len(train_rows), args.batch_size):
            batch = train_rows[start:start + args.batch_size]
            x = paddle.to_tensor(np.stack([row[0] for row in batch]))
            y = paddle.to_tensor(np.stack([row[1] for row in batch]))
            pred = model(x)
            loss = loss_fn(pred, y)
            loss.backward()
            optimizer.step()
            optimizer.clear_grad()
            epoch_loss += float(loss) * len(batch)

        model.eval()
        val_loss = 0.0
        with paddle.no_grad():
            for start in range(0, len(val_rows), args.batch_size):
                batch = val_rows[start:start + args.batch_size]
                x = paddle.to_tensor(np.stack([row[0] for row in batch]))
                y = paddle.to_tensor(np.stack([row[1] for row in batch]))
                val_loss += float(loss_fn(model(x), y)) * len(batch)
        val_loss /= len(val_rows)
        print(f"epoch {epoch:02d}/{args.epochs} train_loss={epoch_loss / len(train_rows):.4f} "
              f"val_loss={val_loss:.4f}", flush=True)
        if val_loss < best_loss:
            best_loss = val_loss
            paddle.save(model.state_dict(), str(args.checkpoints / "best.pdparams"))

    # Load best weights, then export the static graph for Paddle Inference C++.
    model.set_state_dict(paddle.load(str(args.checkpoints / "best.pdparams")))
    model.eval()
    args.output.mkdir(parents=True, exist_ok=True)
    static_model = paddle.jit.to_static(
        model,
        input_spec=[paddle.static.InputSpec(shape=[None, 1, args.tile_size, args.tile_size],
                                            dtype="float32", name="image")],
    )
    paddle.jit.save(static_model, str(args.output / "model"))
    card = {
        "architecture": "PPLCNetV2_base",
        "scale": args.scale,
        "classes": list(CLASS_NAMES),
        "input": {"name": "image", "shape": [1, 1, args.tile_size, args.tile_size], "range": [0, 1]},
        "output": {"shape": [1, len(CLASS_NAMES)], "order": list(CLASS_NAMES)},
        "train_tiles": len(train_rows),
        "val_tiles": len(val_rows),
        "training_tiles": "native-resolution crops centered on defect bboxes (or random clean crops)",
        "best_val_loss": round(best_loss, 5),
        "seed": args.seed,
        "note": "trained on synthetic captures; shadow-mode validation required before production",
    }
    (args.output / "model_card.json").write_text(json.dumps(card, indent=2), encoding="utf-8")
    print(f"exported inference model to {args.output} (best val loss {best_loss:.4f})")


if __name__ == "__main__":
    main()
