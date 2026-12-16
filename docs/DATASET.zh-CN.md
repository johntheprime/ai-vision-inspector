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

## 局限

合成纹理无法复现真实光照漂移、残留物化学差异或污染物形态的全谱。该数据集适用于流水线联调、增强策略开发和阈值合理性检查。生产指标仍需 `docs/ARCHITECTURE.md` §10–§11 所述的锁定、贴近生产的批次数据。
