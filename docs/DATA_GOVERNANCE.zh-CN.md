# 数据治理与验收工具

English version: [DATA_GOVERNANCE.md](DATA_GOVERNANCE.md)

本文档说明落实 `docs/ARCHITECTURE.md` §10（数据策略）与 §11（验收协议）的工具。脚本在仓库根目录使用训练虚拟环境（`training/.venv`，含 Pillow 与 NumPy）执行。

## 1. 数据审计关口

任何训练或阈值调优之前必须先通过 `training/data_audit.py`。清单支持 `manifest.jsonl`（每行一条 JSON）或含 `images` / `records` 数组的 `manifest.json`。记录字段要求：

| 字段 | 用途 |
|---|---|
| `file` | 相对清单目录或 `--data-dir` 的图像路径 |
| `label` | `clean`、`contamination` 或 `flaw` |
| `lot` | 生产批次/班次标识；按批次顺序划分数据，绝不随机划分 |
| `annotator_a`、`annotator_b` | 双人标注的独立标签（计算 Cohen's kappa） |
| `collected_at` | 可选 ISO 时间戳，用于批次排序 |

检查项与默认阈值（均可通过命令行覆盖）：

| 检查 | 规则 | 失败条件 |
|---|---|---|
| 标签一致性 | 双标注记录的 Cohen's kappa；双标注比例 ≥ `--min-double-fraction`（0.10） | kappa < `--min-kappa`（0.80）或无任何双标注 |
| 重复图像 | SHA-256 精确重复 + 感知哈希（8×8 均值哈希，汉明距离 ≤ 2）且缩放后 MAE ≤ 2.0 | 出现任意重复组；标签冲突同时报告 |
| 类别数量 | `clean` ≥ `--min-clean`（5），污染物/瑕疵各 ≥ `--min-per-class`（5），总数 ≥ `--min-total`（20） | 低于下限 |
| 图像质量 | 分辨率 ≥ 224×224、均值 15–240、截断比例 ≤ 0.30、拉普拉斯方差 ≥ 5.0 | 存在不可读图像或超标比例 > `--max-bad-fraction`（0.10） |
| 批次元数据 | 批次数量 ≥ `--min-lots`（2） | 缺少批次或批次不足 |

```bash
training/.venv/bin/python training/data_audit.py \
    --manifest path/to/manifest.jsonl --report path/to/audit_report.json
```

退出码 0 表示关口通过，1 表示失败。报告包含 `failures`、`class_counts`、`quality`、`duplicate_groups`、`label_consistency` 以及按批次划分的 `splits_by_lot`（`train` / `val` / `test`，同一批次绝不会跨划分）。

**合成采集集不会通过此关口。** 生成的采集清单没有批次与双标注，且增强图像构成标签冲突的近重复（对 `training/capture/incoming/manifest.jsonl` 运行审计可复现）。它仍只是冒烟测试夹具，不是签批证据。

## 2. 难负样本挖掘

`training/mine_hard_negatives.py` 读取 `infer_capture_dir.py` 的判定结果（可选清单），按阈值归一化风险 `max(score / threshold)` 对真实为 `clean` 的单元排序。被误拒或接近阈值的洁净单元价值最高。

```bash
training/.venv/bin/python training/mine_hard_negatives.py \
    --decisions training/capture/decisions.jsonl \
    --manifest training/capture/incoming/manifest.jsonl \
    --out training/capture/hard_negatives.json --top 20 --min-risk 0.5
```

输出模式 `hard_negatives.v1`，`candidates[]` 含 `file`、`scores`、`risk`、`worst_class` 与 `reason`（`clean unit falsely rejected`、`close to threshold` 等）。每个候选需人工确认后，其图块才以 `clean` 标签加入训练。

## 3. 主动学习

`training/active_learning.py` 从两个来源构建下一批复核队列：

- **判定结果**（`infer_capture_dir.py` 输出）：不确定性 = `1 / (1 + |max(score/threshold) − 1|)`，最接近判定边界或 `UNKNOWN` 的单元排在前列。
- **人工复核日志**（边缘 `ReviewQueue` 的 `review.jsonl`，或 MES 复核记录）：待复核单元优先级 1.5；已复核单元不进入队列，并计入 `reviewed_available_for_retraining` 以支持重训节奏。

```bash
training/.venv/bin/python training/active_learning.py \
    --decisions training/capture/decisions.jsonl \
    --review /var/lib/edge-ai/review.jsonl \
    --limit 50 --out training/capture/active_learning.json
```

输出模式 `active_learning.v1`，`candidates[]` 含 `priority`、`uncertainty`、`source`、`model_decision`、`scores` 与 `reason`。选中的待复核条目进入 HMI 队列；确认后的标签回到下一轮审计关口与训练。

## 4. 阈值冻结与锁定评估

验收流程保证测试集无法影响阈值选择：

1. 在审计后按批次划分出的数据上训练和验证。
2. **冻结**阈值：将阈值、模型制品哈希（`model.pdmodel` + `model.pdiparams`）、验证清单哈希、签名人与时间戳绑定为已签名的 `thresholds.freeze.v1` 记录。
3. **打开**独立的锁定测试集，仅用冻结阈值推理一次。
4. **评估**：误收率（逃逸率）的精确单侧 95% Clopper-Pearson 上界，以及误拒率。

```bash
export EDGE_SIGNING_KEY='provisioned-secret'
training/.venv/bin/python training/freeze_evaluate.py freeze \
    --model models/inspection --validation-manifest training/val/manifest.jsonl \
    --out models/inspection/thresholds_frozen.json --signer qa.lead

training/.venv/bin/python training/freeze_evaluate.py evaluate \
    --frozen models/inspection/thresholds_frozen.json \
    --locked-manifest locked/manifest.jsonl --decisions locked/decisions.jsonl \
    --report locked/evaluation_report.json --signer qa.lead
```

- 冻结签名是对冻结记录规范化 JSON（不含 `signature`）的 HMAC-SHA256；已有记录默认拒绝覆盖，需 `--force` 重新签名。
- `evaluate` 在打分前校验签名；判定仅由原始类别分数按冻结阈值重算。
- 验收条件：逃逸率上界 ≤ `--target-escape-upper`（默认 0.001，即 95% 置信下 <0.1%）**且** 误拒率 ≤ `--max-false-reject`（默认 0.02），并同时包含洁净与受污染单元。
- 退出码：0 通过，1 未通过，2 缺少输入或密钥。
- 置信上界示例（零逃逸）：300 个受污染单元 → 0.00993（约 1%）；3,000 → 0.000998（<0.1%）；30 → 0.095。

报告（`locked_evaluation.v1`）记录指标、冻结阈值、模型/验证哈希、锁定清单 SHA-256 以及可选签名（`verify_report` 可校验）。QA/控制/数据科学多方正式签批由中央电子签名服务（`central/esign.py`）管理。

## 测试

```bash
cd training
.venv/bin/python -m unittest test_governance -v
```

测试覆盖审计关口（通过、缺少双标注、重复标签冲突、质量不合格）、难负样本排序、主动学习优先级与排除、置信上界计算、冻结签名篡改以及锁定评估的通过/拒绝。
