# Synthetic defect dataset

中文版本：[DATASET.zh-CN.md](DATASET.zh-CN.md)

## Purpose

`training/generate_defects.py` produces small grayscale inspection images for **smoke-testing the Paddle model and inference path** before real line images exist. It uses only the Python standard library (no Pillow, NumPy or OpenCV required) and writes 8-bit grayscale PNGs that match the runtime contract: `[batch, 1, H, W]` normalised to 0–1.

## Reference photos

The defect appearances were researched from public industrial datasets; **no source image is copied or redistributed**:

- DairyFusion AI yoghurt-cup defect dataset — dust particle, hair, eyelash, insect, plastic particle, residue, water bubble, over/underfill. CC BY-SA 4.0. <https://www.kaggle.com/datasets/chavidubandara/dairyfusion-ai-yoghurt-cup-defect-dataset>
- NEU / NEU-DET surface defect database — crazing, inclusion, patches, pitted surface, rolled-in scale, scratches, with bounding-box annotations. <http://faculty.neu.edu.cn/songkechen/zh_CN/zdylm/263270>
- MVTec AD / VisA surface-damage examples on food bottles and tablets, used only to characterise how contamination and dents appear on labels.

## Generate

```bash
python3 training/generate_defects.py --count 100 --clean 20
# deterministic: --seed 20261216 (default)
# other sizes: --width 640 --height 480
# output dir: --out training/generated
```

The default run produced 100 defective images (66 contamination, 34 surface flaw) plus 20 clean hard negatives, spanning twelve defect types: dust, hair, fiber, insect, residue, water bubble, scratch, dent, crazing, pitting, patch and inclusion.

## Output

```
training/generated/
├── contamination_0000.png   # 8-bit grayscale, 640x480
├── flaw_0003.png
├── clean_0000.png
└── manifest.json            # ground truth for evaluation
```

Each manifest entry records `file`, `label` (`contamination` / `flaw` / `clean`), `unit_pass`, and a `defects` list with `type`, `bbox_xywh` and `severity`. Bounding boxes are in source-image pixels and can be transformed into tile coordinates by the same tiling used in `Preprocessor`.

## Feeding Paddle inference

1. Read a PNG as a single-channel array, resize to the exported model's `H × W` (or tile it with the production stride), and divide by 255.
2. Build a float32 input `[1, 1, H, W]`; batch multiple tiles as `[batch, 1, H, W]`.
3. The model output `[batch, 3]` is contamination / flaw / anomaly. Compare against `manifest.json` for a smoke test; do **not** use synthetic images for acceptance sign-off.

`generated/` is ignored by git: it is reproducible output, not source. Commit the generator, not the images.

## Simulated juice-packaging captures

A second, more realistic toolchain simulates a fixed overhead camera photographing juice cartons into a watched directory. It needs Pillow and NumPy (installed in `training/.venv`) and models the production variations that matter to vision: product size, angle, in-frame position, deformation, barrel/pincushion distortion, colour/lighting drift, Gaussian blur and JPEG compression. A configurable share of units carry dark foreign-material or surface-crease defects with ground-truth bounding boxes.

```bash
# one-off environment (git-ignored)
python3 -m venv training/.venv
training/.venv/bin/pip install paddlepaddle==2.6.2 pillow numpy

training/.venv/bin/python training/make_base_image.py        # clean 640x480 carton
training/.venv/bin/python training/capture_simulator.py \
    --count 120 --defect-rate 0.35 --out training/capture/incoming
```

Each capture is a 640×480 JPEG plus one `manifest.jsonl` record with `file`, `label`, `camera`, `camera_position`, the applied `variation` values, `compression_quality` and `defects[].bbox`. The watched directory is the integration seam: point a capture service or the inference script at it.

### Train a real PP-LCNetV2 model

`training/pplcnet_v2.py` reimplements the PaddleClas PP-LCNetV2_base topology (Apache-2.0, PaddlePaddle Authors) without copying upstream source. `training/train_inspection_model.py` trains a width-scaled variant on **native-resolution tiles taken from the exact inference grid** — whole-frame downsampling erases the small defects — and exports a static graph for Paddle Inference C++:

```bash
training/.venv/bin/python training/train_inspection_model.py \
    --data training/capture/incoming --output models/inspection \
    --epochs 12 --scale 0.5 --tile-size 224 --stride 112
```

Exported contract: input `image` `[batch,1,224,224]` normalised to 0–1, output `[batch,3]` = contamination / flaw / anomaly probabilities. `stride` must equal the C++ `[preprocess] stride` and the inference script's stride; off-grid tiles were never labelled in training. `models/`, checkpoints and the venv are git-ignored — commit scripts, never models.

### Score fresh captures

```bash
training/.venv/bin/python training/infer_capture_dir.py \
    --input training/capture/incoming --model models/inspection \
    --output training/capture/decisions.jsonl --mkldnn
```

The script tiles each unit on the same grid, takes the per-class max over tiles, applies thresholds, and reports inspection metrics against the manifest: **false accepts** (defective units declared PASS — the dangerous error) and **false rejects** (clean units declared FAIL). Only files listed in `manifest.jsonl` are scored, so stale captures in the watched directory are ignored. With `--poll-seconds > 0` it keeps watching for new images, mirroring the edge service loop.

Reference result on the 120-unit synthetic set (scale 0.5, 12 epochs, best val loss 0.129): 33 true fails, 3 false accepts (tiny flaws), 84 true passes, 0 false rejects. The misses overlap clean-unit scores; no threshold separates them on this synthetic set. This is a pipeline proof, **not** an acceptance result.

## Governance tooling

Before any production training or threshold tuning, run the data audit gate (`training/data_audit.py` — label consistency/kappa, duplicate detection, class counts, image quality, lot-ordered splits), mine hard negatives (`training/mine_hard_negatives.py`), drive active learning from pending reviews (`training/active_learning.py`), and freeze/evaluate thresholds with signed confidence-bound reports (`training/freeze_evaluate.py`). See `docs/DATA_GOVERNANCE.md`. The synthetic capture manifest intentionally fails the audit gate (no lots or double annotations, near-duplicate label conflicts) and is not sign-off evidence.

## Limits

Synthetic textures cannot reproduce real lighting drift, residue chemistry, or the full range of contamination shapes. These datasets are useful for pipeline wiring, augmentation development and threshold sanity checks. Production metrics still require locked, production-representative lots as described in `docs/ARCHITECTURE.md` §10–§11.
