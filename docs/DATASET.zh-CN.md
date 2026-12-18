# 合成缺陷数据集

English version: [DATASET.md](DATASET.md)

## 用途

`training/generate_defects.py` 生成小型灰度检测图像，用于在真实产线图像到位之前，**对 Paddle 模型和推理链路做冒烟测试**。脚本只依赖 Python 标准库（不需要 Pillow、NumPy 或 OpenCV），输出 8 位灰度 PNG，与运行时约定一致：`[batch, 1, H, W]` 归一化到 0–1。

## 参考照片

缺陷外观参考了公开工业数据集；**未复制或再分发任何原始图像**：

- DairyFusion AI 酸奶杯缺陷数据集——尘粒、毛发、睫毛、昆虫、塑料颗粒、残留物、水泡、过量/不足灌装。CC BY-SA 4.0。<https://www.kaggle.com/datasets/chavidubandara/dairyfusion-ai-yoghurt-cup-defect-dataset>
- NEU / NEU-DET 表面缺陷数据库——裂纹、夹杂、斑块、点蚀、轧制氧化皮、划痕，并带边界框标注。<http://faculty.neu.edu.cn/songkechen/zh_CN/zdylm/263270>
- MVTec AD / VisA 中食品瓶与药片的表面损伤样例，仅用于刻画污染物和凹陷在标签上的表现。

## 生成

```bash
python3 training/generate_defects.py --count 100 --clean 20
# 确定性生成：--seed 20261216（默认值）
# 其他尺寸：--width 640 --height 480
# 输出目录：--out training/generated
```

默认运行生成 100 张缺陷图（66 张污染物、34 张表面瑕疵）和 20 张干净困难负样本，覆盖十二种缺陷类型：尘粒、毛发、纤维、昆虫、残留物、水泡、划痕、凹陷、裂纹、点蚀、斑块、夹杂。

## 输出

```
training/generated/
├── contamination_0000.png   # 8 位灰度，640x480
├── flaw_0003.png
├── clean_0000.png
└── manifest.json            # 用于评估的真值
```

manifest 每条记录包含 `file`、`label`（`contamination` / `flaw` / `clean`）、`unit_pass`，以及 `defects` 列表，其中每项有 `type`、`bbox_xywh` 和 `severity`。边界框坐标基于原图像素，可用与 `Preprocessor` 相同的分块逻辑转换到图块坐标系。

## 输入 Paddle 推理

1. 将 PNG 读为单通道数组，缩放到导出模型的 `H × W`（或按生产步长分块），再除以 255。
2. 构造 float32 输入 `[1, 1, H, W]`；多个图块按 `[batch, 1, H, W]` 组批。
3. 模型输出 `[batch, 3]` 依次为污染物 / 瑕疵 / 异常。冒烟测试时与 `manifest.json` 对照；**不得**用合成图像做验收签批。

`generated/` 已被 git 忽略：它是可复现的产物，不是源码。提交生成器，而不是图像。

## 模拟果汁包装采集

第二套工具链更贴近真实场景：模拟固定俯视相机对果汁纸盒拍照，把图像写入受监视目录。它需要 Pillow 和 NumPy（安装在 `training/.venv` 中），覆盖对视觉影响最大的产线变化：产品尺寸、角度、画面内位置、形变、桶形/枕形畸变、色彩/光照漂移、高斯模糊与 JPEG 压缩。一定比例的单元带有深色异物或表面折痕缺陷，并标注真值边界框。

```bash
# 一次性环境（git 忽略）
python3 -m venv training/.venv
training/.venv/bin/pip install paddlepaddle==2.6.2 pillow numpy

training/.venv/bin/python training/make_base_image.py        # 干净的 640x480 纸盒
training/.venv/bin/python training/capture_simulator.py \
    --count 120 --defect-rate 0.35 --out training/capture/incoming
```

每张采集图为 640×480 JPEG，并在 `manifest.jsonl` 中有一条记录：`file`、`label`、`camera`、`camera_position`、应用的 `variation` 值、`compression_quality` 和 `defects[].bbox`。受监视目录就是集成接缝：采集服务或推理脚本盯住该目录即可。

### 训练真实的 PP-LCNetV2 模型

`training/pplcnet_v2.py` 独立复现了 PaddleClas 的 PP-LCNetV2_base 结构（Apache-2.0，PaddlePaddle Authors），未复制上游源码。`training/train_inspection_model.py` 用**推理网格上的原分辨率图块**训练一个宽度缩放变体——整图缩会抹掉小缺陷——并导出静态图供 Paddle Inference C++ 使用：

```bash
training/.venv/bin/python training/train_inspection_model.py \
    --data training/capture/incoming --output models/inspection \
    --epochs 12 --scale 0.5 --tile-size 224 --stride 112
```

导出约定：输入 `image` `[batch,1,224,224]`，归一化到 0–1；输出 `[batch,3]` 依次为污染物 / 瑕疵 / 异常概率。`stride` 必须与 C++ 的 `[preprocess] stride` 及推理脚本的步长一致；网格外的图块在训练时从未被标记。`models/`、checkpoint 和虚拟环境均被 git 忽略——只提交脚本，绝不提交模型。

### 对新增采集图打分

```bash
training/.venv/bin/python training/infer_capture_dir.py \
    --input training/capture/incoming --model models/inspection \
    --output training/capture/decisions.jsonl --mkldnn
```

脚本按同一网格切图，对每个类别取所有图块的最大值，套用阈值，并对照 manifest 输出检测指标：**误收**（缺陷单元被判为 PASS——最危险的错误）和**误拒**（干净单元被判为 FAIL）。只给 `manifest.jsonl` 中列出的文件打分，因此目录中残留的旧图会被忽略。`--poll-seconds > 0` 时持续监视新图像，模拟边缘服务循环。

120 单元合成集上的参考结果（scale 0.5、12 轮、最佳 val loss 0.129）：33 个正确拦截、3 个误收（微小瑕疵）、84 个正确放行、0 个误拒。漏检项的分数与干净单元重叠，在该合成集上无阈值可分离。这只是流水线验证，**不是**验收结果。

## 治理工具

任何生产训练或阈值调优前，先运行数据审计关口（`training/data_audit.py`——标签一致性/kappa、重复检测、类别计数、图像质量、按批次划分）、挖掘难负样本（`training/mine_hard_negatives.py`）、基于待复核队列驱动主动学习（`training/active_learning.py`），并用带签名的置信上界报告冻结和评估阈值（`training/freeze_evaluate.py`）。参见 `docs/DATA_GOVERNANCE.md`。合成采集清单会有意无法通过审计关口（缺少批次与双标注、近重复标签冲突），不是签批证据。

## 局限

合成纹理无法复现真实光照漂移、残留物化学差异或污染物形态的全谱。这些数据集适用于流水线联调、增强策略开发和阈值合理性检查。生产指标仍需 `docs/ARCHITECTURE.md` §10–§11 所述的锁定、贴近生产的批次数据。
