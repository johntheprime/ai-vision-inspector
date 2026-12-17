# 智能体工作规范

以下规则适用于 Claude Code 及在本仓库中工作的其他智能体。

English version: [AGENTS.md](AGENTS.md)

## 仓库安全

- 绝不删除、移动或改写 `.git/`。历史记录是项目的记忆。
- 绝不提交生成物：`build*/`、`frontend/dist/`、`frontend/node_modules/`、`*.o`、`*.a`、运行日志、测试夹具。以 `.gitignore` 为准。
- 绝不提交训练好的模型、推理模型、checkpoint、Python 虚拟环境或采集/生成的图像（`models/`、`training/.venv/`、`training/capture/`、`*.pdmodel`、`*.pdiparams`、`*.pdparams`、`*.onnx`）。这些都是可复现的构建产物，会撑大仓库历史；只提交生成它们的脚本和文档。
- 每个逻辑上的功能、修改或修复单独提交，并使用描述性的提交信息。不要把无关变更混在一起。
- 每条提交信息必须以约定式前缀开头：`feat:`、`fix:`、`docs:`、`chore:`、`refactor:`、`test:`、`build:`、`perf:`。这是项目的永久规则。
- 本地智能体记忆文件只可追加，不可覆写。
- 文档为双语：根目录下及 `docs/` 中的每份文档都有对应的 `*.zh-CN.md` 文件。每次变更必须同步更新两个版本。
- **架构文档是唯一事实来源，必须始终与实现保持同步。** 当变更新增、移除或修改组件、接口、后端、约定、接口端点、数据字段、配置项或部署路径时，必须在同一次变更中更新 `docs/ARCHITECTURE.md` 与 `docs/ARCHITECTURE.zh-CN.md`，包括顶部状态表和 §16 进度台账。绝不能让状态段落对已实现的内容仍声称"尚未实现"。

## 架构不变量

- 生产推理使用原生 C++ 与 Paddle Inference。Python 仅用于训练。
- `IInference`、`ICamera`、`IPlc`、`IJournal`、`IUplink` 是接口边界。真实 SDK 后端通过编译开关控制，并由配置选择；绝不在流水线中直接调用 SDK 头文件。
- 视觉系统绝不直接执行动作。PLC 掌握安全联锁与剔除时序。故障必须产生 `UNKNOWN`，绝不能产生 `PASS`。
- 看板只与 HTTP API 通信。nginx 托管静态资源并代理 `/api/`。
- 当 `database.backend=postgres` 时，PostgreSQL 是持久化的判定存储；文件日志仍作为无硬件依赖的回退方案。

## 变更检查清单

1. 修改接口前先阅读 `docs/ARCHITECTURE.md`（中文：`docs/ARCHITECTURE.zh-CN.md`）。
2. 保持默认（无 SDK）构建可用：`cmake -S . -B build && cmake --build build -j4`。
3. 运行 `ctest --test-dir build --output-on-failure`。
4. 行为或约定发生变化时，同步更新英文和中文两套文档；若架构发生变化，须在同次变更中更新架构文档的状态表与 §16 台账。
5. 只提交源码、配置和文档；用 `git status` 确认没有暂存生成物。
