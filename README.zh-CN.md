# 边缘 AI 缺陷检测系统

面向食品/药品生产的工业级产线检测：触发式工业相机采集图像，C++ 边缘服务在本地运行飞桨（PaddlePaddle）推理，PLC 负责物理剔除。Vue3 看板通过 nginx 在局域网内访问，检测结果持久化到 PostgreSQL。

> 状态：第二阶段骨架已完成。模拟器后端可端到端运行，无需硬件；真实的海康威视 MVS、Paddle Inference C++ 与 libpq 后端采用编译开关，待目标机具备相应 SDK 后启用。中央控制面（`central/`）已实现电子签名模型注册中心、受范围约束的产线配置、哈希链审计、支持留存与法务保留的内容寻址归档、产线群监控，以及带双签名报告的 IQ/OQ/PQ 验证生命周期。

English version: [README.md](README.md)

## 交付物

| 交付物 | 用途 |
|---|---|
| `build/edge_server` | 长期运行的生产服务：相机 → 推理 → PLC，REST API，优雅停机 |
| `frontend/dist/` | Vue3 局域网看板，由 nginx 提供服务 |
| `deploy/docker-compose.yml` | nginx + PostgreSQL 部署 |
| `db/schema.sql` | 检测记录与模型注册表 |
| `central/` | 中央控制面：注册中心、配置范围、审计、归档、监控、电子签名、IQ/OQ/PQ 验证器（Python 3.10+，标准库 + SQLite） |
| `build/edge_inspector` | 开发/调试用的一次性、有限时长 CLI |

## 快速开始（模拟器）

```bash
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build -j4
ctest --test-dir build --output-on-failure

npm install --prefix frontend
npm run build --prefix frontend

./build/edge_server --config configs/edge_node.example.ini
# 打开 http://<主机>/ 和 http://<主机>/api/status
```

模拟器会注入确定性的污染物与表面瑕疵图像，因此无需相机即可测试 PASS/FAIL 判定和 PLC 失效安全（fail-closed）行为。

## 影子模式

设置 `decision.shadow_mode=true`（`edge_node.paddle.ini` 与 `edge_node.production.ini` 的默认值）可在不向 PLC 下达指令的情况下运行完整视觉流水线：每个产品都会被判定、记入日志并在看板中显示为 `shadow: true`、`published_to_plc: false`，由人工负责处置。视觉故障仍转为 `UNKNOWN`。在取得任何生产授权前，影子模式是强制要求。

## 中央控制面

```bash
export CENTRAL_SIGNING_KEY="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"

python3 -m central.server --db central/central.db --archive-dir central/archive --port 8090
curl -H 'X-User: admin1' -H 'X-Role: administrator' http://127.0.0.1:8090/api/v1/models

python3 -m central.validation run --protocol ALL --operator qa1 \
  --key "$CENTRAL_SIGNING_KEY" --reviewer qa2 --output central_validation.json
python3 -m central.validation verify central_validation.json --key "$CENTRAL_SIGNING_KEY"

python3 -m unittest central.test_central central.test_validation -v
```

`central/` 实现分阶段电子签名模型发布与回滚、受电子签名范围约束的分产线配置、哈希链审计、支持留存与法务保留的内容寻址归档、解析边缘 `/metrics` 的产线群指标接收与告警，以及在隔离工作区执行并双签名的 15 项 IQ/OQ/PQ 检查。详见 `docs/CENTRAL.zh-CN.md`。

## 启用真实硬件

```bash
cmake -S . -B build \
  -DEDGE_WITH_HIK=ON -DHIK_ROOT=/path/to/MVS \
  -DEDGE_WITH_PADDLE=ON -DPADDLE_ROOT=/path/to/paddle_inference \
  -DEDGE_WITH_MODBUS=ON -DMODBUS_ROOT=/path/to/libmodbus \
  -DEDGE_WITH_PG=ON
```

在配置中设置 `camera.backend=hik`、`inference.backend=paddle`、`plc.backend=modbus`、`database.backend=postgres`。`configs/edge_node.production.ini` 是全部使用真实后端的示例。每个后端均由配置选择；若编译时未包含该后端，会给出明确的错误信息。

Modbus PLC 约定是从 `plc.register_base` 开始的十寄存器判定块：序列号、判定、置信度、模型版本、时间戳、心跳、校验和，以及应答寄存器——边缘节点发布前清零并轮询，直到 PLC 写入应答。未收到应答的写入转为 UNKNOWN → 剔除，绝不静默放行。

模型约定：`model.pdmodel` + `model.pdiparams`，输入 `[batch,1,H,W]` 归一化到 0–1，输出 `[batch,3]` 依次为污染物 / 瑕疵 / 异常。

## API

| 端点 | 说明 |
|---|---|
| `GET /api/health` | 存活状态与 PLC 健康状态 |
| `GET /api/status` | 计数器、运行时间、模型版本、最近一次判定 |
| `GET /api/results?limit=20` | 最近的产品判定，含逐项缺陷详情与来源相机 |
| `GET /api/defects?limit=20` | 最近的 FAIL/UNKNOWN 判定，含缺陷详情 |
| `GET /api/review` | 人工复核队列（影子/UNKNOWN 单元） |
| `POST /api/review/{sequence}` | 电子签名人工处置（`PASS` / `FAIL`） |
| `GET /metrics` | 供监控使用的 Prometheus 指标 |

nginx 将 `/api/` 代理到 8080 端口的 `edge_server`，并托管构建好的前端。

## 仓库结构

```
apps/          edge_server、edge_inspector 入口
include/edge/  公共头文件
src/edge/      实现与后端适配器
tests/         CTest 测试套件
configs/       示例配置
frontend/      Vue3 + Vite 看板
deploy/        nginx 配置、docker-compose、systemd 单元（edge_server、central）
db/            PostgreSQL 表结构
central/       中央控制面服务（Python 3.10+，SQLite）
training/      数据集生成器、采集模拟器、训练/导出、治理工具
docs/          架构、部署、API、中央控制面、数据治理、模板
```

## 安全模型

视觉系统只提出判定建议；所有安全联锁与剔除时序均由 PLC 掌握。心跳丢失、超时、推理故障或 PLC 写入被拒绝，都会转为 `UNKNOWN` → 剔除 + 报警。任何故障都不会静默放行。

## 文档与贡献

参见 `docs/ARCHITECTURE.zh-CN.md`、`docs/DEPLOYMENT.zh-CN.md`、`docs/API.zh-CN.md`、`docs/CENTRAL.zh-CN.md`、`docs/DATASET.zh-CN.md`、`docs/DATA_GOVERNANCE.zh-CN.md`、`docs/FEATURE_REQUEST.zh-CN.md`、`docs/BUG_REPORT.zh-CN.md` 与 `AGENTS.zh-CN.md`。

采用 MIT 许可证——参见 `LICENSE`（中文参考译文见 `LICENSE.zh-CN.md`）。
