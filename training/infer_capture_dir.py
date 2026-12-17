"""Run the exported PP-LCNetV2 model over a watched capture directory.

Reads every image in --input (optionally filtered by manifest.jsonl), tiles it
the same way as the C++ preprocessor, scores each tile with the exported model,
aggregates per unit with the same thresholds, and writes decisions to --output.

This is the software stand-in for the edge service's inference stage; it proves
the real model detects defects in fresh captures before SDK hardware is wired.

Example:
  training/.venv/bin/python training/infer_capture_dir.py \
      --input training/capture/incoming --model models/inspection \
      --output training/capture/decisions.jsonl
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import numpy as np
import paddle
from PIL import Image

CLASS_NAMES = ("contamination", "flaw", "anomaly")


def tiles_from_image(path: Path, tile_size: int, stride: int):
    image = Image.open(path).convert("L")
    pixels = np.asarray(image, dtype=np.uint8)
    h, w = pixels.shape
    for y in range(0, max(1, h - tile_size + 1), stride):
        for x in range(0, max(1, w - tile_size + 1), stride):
            tile = pixels[y:y + tile_size, x:x + tile_size]
            if tile.shape != (tile_size, tile_size):
                continue
            yield x, y, tile.astype(np.float32).reshape(1, 1, tile_size, tile_size) / 255.0


def infer_unit(predictor, path: Path, tile_size: int, stride: int, thresholds: dict):
    input_name = predictor.get_input_names()[0]
    output_name = predictor.get_output_names()[0]
    max_scores = {name: 0.0 for name in CLASS_NAMES}
    tile_count = 0
    for _x, _y, tile in tiles_from_image(path, tile_size, stride):
        predictor.get_input_handle(input_name).copy_from_cpu(tile)
        predictor.run()
        scores = predictor.get_output_handle(output_name).copy_to_cpu()[0]
        for index, name in enumerate(CLASS_NAMES):
            max_scores[name] = max(max_scores[name], float(scores[index]))
        tile_count += 1

    reasons = [f"{name} score {max_scores[name]:.3f} >= {thresholds[name]}"
               for name in CLASS_NAMES if max_scores[name] >= thresholds[name]]
    decision = "FAIL" if reasons else "PASS"
    return {
        "file": path.name,
        "decision": decision,
        "reason": "; ".join(reasons) if reasons else "all defect scores below thresholds",
        "scores": {name: round(value, 4) for name, value in max_scores.items()},
        "tile_count": tile_count,
        "model_version": 1,
    }


def load_manifest(input_dir: Path):
    """Return {filename: label} from manifest.jsonl when present, else None."""
    path = input_dir / "manifest.jsonl"
    if not path.exists():
        return None
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return {record["file"]: record.get("label", "clean") for record in records}


def load_predictor(model_dir: Path, tile_size: int, batch_size: int, use_mkldnn: bool):
    config = paddle.inference.Config(str(model_dir / "model.pdmodel"),
                                     str(model_dir / "model.pdiparams"))
    config.disable_gpu()
    if use_mkldnn:
        config.enable_mkldnn()
    config.set_cpu_math_library_num_threads(2)
    return paddle.inference.create_predictor(config)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path,
                        default=Path(__file__).parent / "capture" / "incoming")
    parser.add_argument("--model", type=Path, default=Path("models/inspection"))
    parser.add_argument("--output", type=Path,
                        default=Path(__file__).parent / "capture" / "decisions.jsonl")
    parser.add_argument("--tile-size", type=int, default=224)
    parser.add_argument("--stride", type=int, default=112)
    parser.add_argument("--batch-size", type=int, default=1)
    parser.add_argument("--threshold-contamination", type=float, default=0.55)
    parser.add_argument("--threshold-flaw", type=float, default=0.55)
    parser.add_argument("--threshold-anomaly", type=float, default=0.65)
    parser.add_argument("--poll-seconds", type=float, default=0.0,
                        help="if > 0, keep watching the directory for new images")
    parser.add_argument("--mkldnn", action="store_true")
    args = parser.parse_args()

    if not (args.model / "model.pdmodel").exists():
        raise SystemExit(f"no exported model at {args.model}; run train_inspection_model.py")
    thresholds = {
        "contamination": args.threshold_contamination,
        "flaw": args.threshold_flaw,
        "anomaly": args.threshold_anomaly,
    }
    predictor = load_predictor(args.model, args.tile_size, args.batch_size, args.mkldnn)
    labels = load_manifest(args.input)
    seen: set[Path] = set()
    counts = {"PASS": 0, "FAIL": 0}
    # Inspection terms: a false ACCEPT is a defective unit declared PASS (the
    # dangerous error); a false REJECT is a clean unit declared FAIL. Clean
    # must PASS, contamination/flaw units must FAIL; "anomaly" is advisory.
    confusion = {"true_fail": 0, "false_accept": 0, "true_pass": 0,
                 "false_reject": 0, "unlabelled": 0}

    while True:
        paths = sorted(p for p in args.input.glob("*.jpg")
                       if p not in seen and (labels is None or p.name in labels))
        for path in paths:
            result = infer_unit(predictor, path, args.tile_size, args.stride, thresholds)
            seen.add(path)
            counts[result["decision"]] += 1
            if labels is not None and path.name in labels:
                dirty = labels[path.name] != "clean"
                failed = result["decision"] == "FAIL"
                key = ("true_fail" if dirty and failed else "false_accept" if dirty else
                       "false_reject" if failed else "true_pass")
                confusion[key] += 1
                result["ground_truth"] = labels[path.name]
            else:
                confusion["unlabelled"] += 1
            with args.output.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(result, ensure_ascii=False) + "\n")
            print(f"{result['decision']:4} {path.name} scores={result['scores']}", flush=True)
        if args.poll_seconds <= 0:
            break
        time.sleep(args.poll_seconds)

    print(f"done: {counts} -> {args.output}")
    print(f"vs manifest: {confusion}")
    print(f"false_accepts(defects passed)={confusion['false_accept']} "
          f"false_rejects(clean failed)={confusion['false_reject']}")


if __name__ == "__main__":
    main()
