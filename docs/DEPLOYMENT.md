# Deployment

中文版本：[DEPLOYMENT.zh-CN.md](DEPLOYMENT.zh-CN.md)

## Topology

```mermaid
flowchart LR
    sensor[Photoelectric sensor] --> cam["Hikrobot MV-CS050-10GM"]
    cam --> edge["edge_server C++17"]
    edge --> plc["PLC over Modbus TCP"]
    plc --> reject[Reject actuator]
    edge --> pg[("PostgreSQL")]
    edge --> nginx["nginx on LAN"]
    nginx --> browser["Vue3 dashboard"]
    registry[Central model registry] -.-> edge
```

## Camera selection

Recommended model: **Hikrobot MV-CS050-10GM** (Hikvision robotic vision line, CS series, released in the 2019–2022 window).

| Property | Value |
|---|---|
| Sensor | Sony IMX264, 2/3 inch CMOS, global shutter |
| Resolution | 2448 x 2048, 3.45 um pixels |
| Frame rate | 24.2 fps full resolution, higher with compression |
| Interface | GigE Vision 2.0, GenICam, up to 100 m without relay |
| I/O | 6-pin Hirose: isolated input Line0, isolated output Line1, bidirectional Line2 |
| Power | 9–24 VDC or PoE, about 2.6 W at 12 VDC |
| Lens | C-mount |
| Environment | IP40, -30 to 60 C operating |
| Software | Hikrobot MVS SDK (V5.x), Linux/Windows/macOS |

Why this model: 5 MP global shutter keeps small contaminants visible when tiled, GigE fits the machine network, the isolated I/O supports hardware triggering and strobe, and the operating range suits an enclosed production-line cabinet. The mono variant avoids Bayer interpolation on low-contrast defects.

SDK integration uses the MVS C API: `MV_CC_Initialize`, `MV_CC_EnumDevices`, `MV_CC_CreateHandle`, `MV_CC_OpenDevice`, `MV_CC_SetEnumValue`, `MV_CC_StartGrabbing`, `MV_CC_GetImageBuffer`, `MV_CC_FreeImageBuffer`. Set TriggerMode and ExposureTime in the backend, and save TriggerSource/strobe wiring from MVS into the camera.

## Modbus TCP PLC

Enable with `-DEDGE_WITH_MODBUS=ON -DMODBUS_ROOT=/path/to/libmodbus`, then configure:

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

The decision block occupies ten 16-bit holding registers starting at `register_base` (40001 = 0): sequence hi/lo, decision, confidence, model version, timestamp hi/lo, heartbeat toggle, FNV-1a checksum, acknowledge. The edge node clears the acknowledge register on publish and polls it until the PLC sets a non-zero value within `decision_timeout_ms`. Missing acknowledgement is treated as a rejected write: UNKNOWN → reject plus retry. `configs/edge_node.production.ini` combines this with the real camera, Paddle and PostgreSQL backends.

## Review queue and e-signatures

```ini
[review]
enabled=true
path=/var/lib/edge-ai/review.jsonl
signing_key=CHANGE_ME_REVIEW_KEY
```

Shadow-mode and UNKNOWN units enter the review queue and appear in the dashboard. Dispositions are append-only and HMAC-SHA256 signed; keep `signing_key` secret and provision it per site. Pending counts appear in `/api/status` (`review_pending`) and `/metrics` (`edge_review_pending`).

## MES / eBR export

```ini
[mes]
enabled=true
path=/var/lib/edge-ai/mes_outbox.jsonl
line_id=LINE-01
```

The spool is append-only JSONL (`ebr.inspection.v1`); pull records incrementally with `GET /api/mes/records?since=<next_since>&limit=100`.

## Build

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

Host install: copy `deploy/nginx/edge-inspector.conf` into `/etc/nginx/conf.d/`, adjust `root` to the absolute path of `frontend/dist`, and reload nginx. The backend listens on `127.0.0.1:8080` by default.

Container install: `docker compose -f deploy/docker-compose.yml up -d`. nginx serves the built bundle and proxies `/api/` to the edge server on the host via `host.docker.internal`.

## Running the edge service continuously

For a host install, copy `deploy/edge_server.service` to `/etc/systemd/system/`, adjust the paths to your install directory, then:

```bash
systemctl daemon-reload
systemctl enable --now edge_server
journalctl -u edge_server -f
```

The unit uses `Restart=always` and sends SIGTERM, which the service handles by stopping nginx-facing API traffic, ending the inspection loop, and closing camera/PLC/journal cleanly.

## PostgreSQL

The compose file starts PostgreSQL 16 and applies `db/schema.sql` on first init. To use it, set:

```ini
[database]
backend=postgres
conninfo=host=127.0.0.1 port=5432 dbname=edge_ai user=edge password=edge
```

Change the default password before production use. The API continues to read from the in-memory ring buffer; PostgreSQL is the durable audit record.

## Central control plane

The central service (`central/`) needs only Python 3.10+ with the standard library; there is no pip install step. It keeps state in a SQLite database plus a content-addressed archive directory (defaults under `/var/lib/edge-ai`).

1. Create the state directory, secret file, and service:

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

`deploy/central.service` reads `CENTRAL_SIGNING_KEY` from `/etc/edge-ai/central.env`, listens on port 8090, and stores the database at `/var/lib/edge-ai/central.db` and archive blobs at `/var/lib/edge-ai/archive`. If no key is configured, the server warns on stderr and uses the development key, which fails IQ. Back up the database, archive directory, and signing key together; without the key, stored signatures cannot be verified.

2. Terminate TLS and authenticate users at a reverse proxy in front of the service. The API trusts `X-User` and `X-Role` headers from that proxy; expose only `/health` and `/metrics` as appropriate for the monitoring network, and never expose `/api/v1/` to untrusted networks directly.

3. Run site qualification and review:

```bash
python3 -m central.validation run --protocol ALL --operator qa1 --reviewer qa2 \
  --key "$CENTRAL_SIGNING_KEY" --output /var/lib/edge-ai/validation.json \
  --db /var/lib/edge-ai/central.db --archive-dir /var/lib/edge-ai/archive
python3 -m central.validation verify /var/lib/edge-ai/validation.json --key "$CENTRAL_SIGNING_KEY"
python3 -m central.verification --db /var/lib/edge-ai/central.db \
  --archive-dir /var/lib/edge-ai/archive --signing-key "$CENTRAL_SIGNING_KEY"
```

Retention purges are triggered with `POST /api/v1/archive/purge` (use `dry_run: true` first); expired blob files are deleted from disk and marked purged, while blobs under legal hold are skipped. For multi-host or high-availability deployments, map the SQLite schema to PostgreSQL and replace the local archive directory with object storage (see `docs/CENTRAL.md`).
