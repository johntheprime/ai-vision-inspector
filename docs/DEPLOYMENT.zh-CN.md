# 部署

English version: [DEPLOYMENT.md](DEPLOYMENT.md)

## 拓扑

```mermaid
flowchart LR
    sensor[光电传感器] --> cam["海康机器人 MV-CS050-10GM"]
    cam --> edge["edge_server C++17"]
    edge --> plc["PLC（Modbus TCP）"]
    plc --> reject[剔除执行机构]
    edge --> pg[("PostgreSQL")]
    edge --> nginx["局域网 nginx"]
    nginx --> browser["Vue3 看板"]
    registry[中央模型注册中心] -.-> edge
```

## 相机选型

推荐型号：**海康机器人 MV-CS050-10GM**（海康威视机器视觉线 CS 系列，发布于 2019–2022 年区间）。

| 参数 | 数值 |
|---|---|
| 传感器 | 索尼 IMX264，2/3 英寸 CMOS，全局快门 |
| 分辨率 | 2448 × 2048，像元 3.45 μm |
| 帧率 | 全分辨率 24.2 fps，压缩模式下更高 |
| 接口 | GigE Vision 2.0、GenICam，无需中继可达 100 m |
| I/O | 6 针 Hirose：隔离输入 Line0、隔离输出 Line1、双向 Line2 |
| 供电 | 9–24 VDC 或 PoE，12 VDC 下约 2.6 W |
| 镜头接口 | C 口 |
| 环境 | IP40，工作温度 -30 至 60 ℃ |
| 软件 | 海康机器人 MVS SDK（V5.x），支持 Linux/Windows/macOS |

选型理由：500 万像素全局快门在分块推理时仍能让微小污染物保持可见；GigE 适合设备网络；隔离 I/O 支持硬件触发与频闪；工作温度范围适合产线封闭机柜。单色版本避免了对低对比度缺陷做拜耳插值带来的损失。

SDK 集成使用 MVS C API：`MV_CC_Initialize`、`MV_CC_EnumDevices`、`MV_CC_CreateHandle`、`MV_CC_OpenDevice`、`MV_CC_SetEnumValue`、`MV_CC_StartGrabbing`、`MV_CC_GetImageBuffer`、`MV_CC_FreeImageBuffer`。在后端中设置 TriggerMode 和 ExposureTime，并将 MVS 中的 TriggerSource / 频闪接线配置保存到相机。

## Modbus TCP PLC

通过 `-DEDGE_WITH_MODBUS=ON -DMODBUS_ROOT=/path/to/libmodbus` 启用，然后配置：

```ini
[plc]
backend=modbus
host=192.168.10.20
port=502
unit_id=1
register_base=0
decision_timeout_ms=500
response_timeout_ms=100
retries=1
heartbeat_interval_ms=500
stale_timeout_ms=2000
```

判定块从 `register_base`（40001 对应 0）开始占用十个 16 位保持寄存器：序列号高/低字、判定、置信度、模型版本、时间戳高/低字、心跳翻转位、FNV-1a 校验和、应答。边缘节点发布时清应答寄存器，并在 `decision_timeout_ms` 内轮询直到 PLC 写入非零值。未收到应答视为写入被拒绝：UNKNOWN → 剔除并重试。`configs/edge_node.production.ini` 将此与真实相机、Paddle 和 PostgreSQL 后端组合在一起。

## 复核队列与电子签名

```ini
[review]
enabled=true
path=/var/lib/edge-ai/review.jsonl
signing_key=CHANGE_ME_REVIEW_KEY
```

影子模式与 UNKNOWN 单元进入复核队列并显示在看板。处置仅追加且使用 HMAC-SHA256 签名；`signing_key` 必须保密并按现场配置。待复核数量出现在 `/api/status`（`review_pending`）与 `/metrics`（`edge_review_pending`）。

## MES / eBR 导出

```ini
[mes]
enabled=true
path=/var/lib/edge-ai/mes_outbox.jsonl
line_id=LINE-01
```

缓冲为仅追加 JSONL（`ebr.inspection.v1`）；使用 `GET /api/mes/records?since=<next_since>&limit=100` 增量拉取。

## 构建

```bash
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release \
  -DEDGE_WITH_HIK=ON -DHIK_ROOT=/path/to/MVS \
  -DEDGE_WITH_PADDLE=ON -DPADDLE_ROOT=/path/to/paddle_inference \
  -DEDGE_WITH_MODBUS=ON -DMODBUS_ROOT=/path/to/libmodbus \
  -DEDGE_WITH_PG=ON
cmake --build build -j4
ctest --test-dir build --output-on-failure

npm install --prefix frontend
npm run build --prefix frontend
```

## nginx

主机安装：将 `deploy/nginx/edge-inspector.conf` 复制到 `/etc/nginx/conf.d/`，把 `root` 调整为 `frontend/dist` 的绝对路径，然后重载 nginx。后端默认监听 `127.0.0.1:8080`。

容器安装：`docker compose -f deploy/docker-compose.yml up -d`。nginx 托管构建产物，并通过 `host.docker.internal` 将 `/api/` 代理到主机上的边缘服务。

## 持续运行边缘服务

主机安装时，将 `deploy/edge_server.service` 复制到 `/etc/systemd/system/`，把路径改为实际安装目录，然后执行：

```bash
systemctl daemon-reload
systemctl enable --now edge_server
journalctl -u edge_server -f
```

该单元使用 `Restart=always`，并发送 SIGTERM；服务收到信号后会停止面向 nginx 的 API 流量、结束检测循环，并干净地关闭相机 / PLC / 日志资源。

## PostgreSQL

compose 文件会启动 PostgreSQL 16，并在首次初始化时应用 `db/schema.sql`。使用前请设置：

```ini
[database]
backend=postgres
conninfo=host=127.0.0.1 port=5432 dbname=edge_ai user=edge password=edge
```

生产环境使用前请修改默认密码。API 仍从内存环形缓冲区读取；PostgreSQL 作为持久化的审计记录。

## 中央控制面

中央服务（`central/`）仅需 Python 3.10+ 标准库，无需 pip 安装。状态保存在 SQLite 数据库与内容寻址归档目录中（默认位于 `/var/lib/edge-ai` 下）。

1. 创建状态目录、密钥文件并启用服务：

```bash
sudo install -d -m 0750 /var/lib/edge-ai/archive
sudo install -d -m 0750 /etc/edge-ai
printf 'CENTRAL_SIGNING_KEY=%s\n' "$(python3 -c 'import secrets; print(secrets.token_hex(32))')" \
  | sudo tee /etc/edge-ai/central.env >/dev/null
sudo chmod 600 /etc/edge-ai/central.env
sudo cp deploy/central.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now central
journalctl -u central -f
```

`deploy/central.service` 从 `/etc/edge-ai/central.env` 读取 `CENTRAL_SIGNING_KEY`，监听 8090 端口，数据库位于 `/var/lib/edge-ai/central.db`，归档块位于 `/var/lib/edge-ai/archive`。未配置密钥时服务会在 stderr 输出警告并使用开发密钥，此时 IQ 不会通过。请将数据库、归档目录与签名密钥一并备份；丢失密钥后将无法校验已存储的签名。

2. 在服务前由反向代理终止 TLS 并认证用户。API 信任该代理注入的 `X-User` 与 `X-Role` 请求头；仅按监控网络需要暴露 `/health` 与 `/metrics`，绝不要把 `/api/v1/` 直接暴露给不可信网络。

3. 执行站点验证与复核：

```bash
python3 -m central.validation run --protocol ALL --operator qa1 --reviewer qa2 \
  --key "$CENTRAL_SIGNING_KEY" --output /var/lib/edge-ai/validation.json \
  --db /var/lib/edge-ai/central.db --archive-dir /var/lib/edge-ai/archive
python3 -m central.validation verify /var/lib/edge-ai/validation.json --key "$CENTRAL_SIGNING_KEY"
python3 -m central.verification --db /var/lib/edge-ai/central.db \
  --archive-dir /var/lib/edge-ai/archive --signing-key "$CENTRAL_SIGNING_KEY"
```

留存清理通过 `POST /api/v1/archive/purge` 触发（建议先传 `dry_run: true`）；到期块文件会从磁盘删除并标记为已清理，处于法务保留的块会被跳过。多主机或高可用部署时，请将 SQLite 表结构映射到 PostgreSQL，并以对象存储替代本地归档目录（参见 `docs/CENTRAL.zh-CN.md`）。
