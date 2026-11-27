# HeatSetu — heat-stress early warning

Demo-ready prototype consisting of an offline-first ESP32 warning node, a small
FastAPI/SQLite backend, and a mobile dashboard. The ESP32 computes the estimated
shade WBGT and risk locally; the server stores and displays exactly what it is
sent and timestamps each reading on receipt.

- No CDN or runtime cloud dependency.
- Local LEDs, buzzer, LCD and button keep operating without WiFi.
- Telegram is optional and failures never reject readings.
- Dashboard chart is plain canvas JavaScript served by the app.

## Project layout

```text
app.py                       FastAPI routes and lifecycle
run.py                       reads .env and listens on 0.0.0.0:$PORT
heatsetu_server/config.py    .env/runtime settings
heatsetu_server/models.py    strict API payload validation
heatsetu_server/storage.py   SQLite, retention and alert transitions
heatsetu_server/notifications.py  optional Telegram adapter/cooldown
static/index.html            self-contained mobile dashboard
simulate.py                  fake device
Dockerfile / compose.yaml    container deployment with persistent SQLite data
HeatSetu/                    Arduino IDE sketch folder (see its README.md)
tests/                       backend API tests
heatsetu.service             systemd unit
```

This separation means replacing the DHT/LCD/output hardware only touches its
firmware module and `config.h`; changing database or Telegram behavior does not
touch API routes or firmware.

## Backend with Docker (recommended)

Install Docker Engine with the Compose plugin on the Debian server, then from
this directory:

If the native `heatsetu.service` is already running, stop it first so it does
not occupy the same host port:

```bash
sudo systemctl disable --now heatsetu
```

Create the container configuration and start it:

```bash
cp .env.example .env
# Edit API_KEY and ADMIN_TOKEN. Telegram values may stay blank.
docker compose up -d --build
docker compose ps
```

When the service shows `healthy`, open:

```text
http://SERVER_IP:8000/
```

Useful commands:

```bash
# Follow server and Telegram warning logs
docker compose logs -f heatsetu

# Verify the local health endpoint
curl -sS http://127.0.0.1:8000/health

# Run the fake device inside the existing backend container
docker compose exec heatsetu python simulate.py \
  --url http://127.0.0.1:8000 --key YOUR_API_KEY

# Restart after changing .env
docker compose up -d --force-recreate

# Stop containers but retain readings
docker compose down
```

SQLite is stored in the named volume `heatsetu_data`, so rebuilds and normal
`docker compose down` operations retain readings. Only use
`docker compose down -v` when you intentionally want to erase the database.
`PORT` in `.env` controls the host port; for example, `PORT=8080` publishes the
dashboard on port 8080 while the container continues listening on 8000.

After changing Python code or `requirements.txt`, rebuild with:

```bash
docker compose up -d --build
```

For the ESP32, `SERVER_URL` must use the Debian host's hotspot/LAN IP and the
published host port—not the Compose service name and not `localhost`.

This deployment also joins the existing external Docker network named `caddy`
and uses the `DOMAIN` value from `.env` for automatic reverse-proxy labels. If
Caddy is not installed, remove the `labels` and `networks` blocks from
`compose.yaml`; direct access through `${PORT:-8000}` will continue to work.

## Backend without Docker

```bash
cd /home/ubuntu/proj/heatsetu
sudo apt-get install -y python3-venv python3-pip
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env
# Edit API_KEY and ADMIN_TOKEN. Telegram values may stay blank.
.venv/bin/python run.py
```

Open `http://SERVER_IP:8000/`. Health is at `/health` and the machine-readable
schema is at `/openapi.json` (interactive docs are disabled to avoid CDN assets).
For a hotspot demo, use the server's hotspot IP (not `127.0.0.1`) in
`HeatSetu/config.h`, and allow TCP port 8000 in the host firewall.

Generate strong tokens if the network is not trusted:

```bash
python3 -c 'import secrets; print(secrets.token_urlsafe(24))'
```

To enable optional Telegram sends, set `TELEGRAM_BOT_TOKEN` and
`TELEGRAM_CHAT_ID` in `.env`; otherwise leave both blank.

## Backend staged verification

Set helpers matching `.env`:

```bash
BASE=http://127.0.0.1:8000
KEY=change-me-device-key
ADMIN=change-me-admin-token
```

### 1. API + SQLite + simulator

```bash
curl -sS -X POST "$BASE/api/readings" \
  -H 'Content-Type: application/json' -H "X-API-Key: $KEY" \
  -d '{"device_id":"node1","temp_c":34.5,"humidity":48.2,"wbgt_est":31.2,"risk":"red","demo_mode":false,"uptime_s":1234,"rssi":-60}'

curl -sS "$BASE/api/status"
curl -sS "$BASE/api/readings?device_id=node1&limit=10"
```

Run the fake device in another terminal:

```bash
.venv/bin/python simulate.py --url "$BASE" --key "$KEY" --device-id node1 --interval 3
```

It cycles green → amber → red → extreme → recovery and marks readings as demo.

### 2. Dashboard

```bash
curl -sS -o /dev/null -w '%{http_code} %{size_download}\n' "$BASE/"
```

Expect HTTP 200. On a phone, verify the colour card, ONLINE/DEMO badges, plain
canvas 15-minute chart, alert log, controls and four-second refresh.

### 3. Alerts + optional Telegram

Post different `risk` values and inspect:

```bash
curl -sS "$BASE/api/alerts?limit=20"
```

Upward changes are `alert`, downgrades/recovery are `cleared`, three bad sensor
reads from the firmware eventually post `sensor_error`, and stopping data for
over 30 seconds logs `offline` once. With Telegram blank, a warning is logged and
the API continues. Red/extreme/cleared messages have a two-minute per-device,
per-level cooldown.

### 4. Commands

```bash
# Test alert
curl -sS -X POST "$BASE/api/commands" \
  -H 'Content-Type: application/json' -H "X-Admin-Token: $ADMIN" \
  -d '{"device_id":"node1","type":"test_alert","level":"red"}'

# Thresholds
curl -sS -X POST "$BASE/api/commands" \
  -H 'Content-Type: application/json' -H "X-Admin-Token: $ADMIN" \
  -d '{"device_id":"node1","type":"set_thresholds","amber":28,"red":31,"extreme":33}'

# Mute
curl -sS -X POST "$BASE/api/commands" \
  -H 'Content-Type: application/json' -H "X-Admin-Token: $ADMIN" \
  -d '{"device_id":"node1","type":"mute","minutes":10}'

curl -sS "$BASE/api/commands?device_id=node1" -H "X-API-Key: $KEY"
curl -sS -X POST "$BASE/api/commands/1/ack" -H "X-API-Key: $KEY"
curl -sS "$BASE/api/commands/history" -H "X-Admin-Token: $ADMIN"
```

### 5. Tests and deployment

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q
```

The supplied service assumes user `ubuntu` and this checkout path. Edit its
user and paths first if deployed elsewhere, then install it:

```bash
sudo cp heatsetu.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now heatsetu
sudo systemctl status heatsetu
journalctl -u heatsetu -f
```

`PORT` and `DATABASE_PATH` come from `.env`. SQLite uses WAL mode and an index on
`(device_id, received_at)`. Readings are lazily limited to seven days and 50,000
rows. The first healthy sample establishes a baseline without alert noise.

## ESP32 firmware

Open **`HeatSetu/HeatSetu.ino`** in Arduino IDE. Install the four libraries and
edit all pins/credentials/settings in **`HeatSetu/config.h`**. Full wiring,
library versions, six staged hardware tests, serial output examples, self-test,
feature switches and command/NVS checks are in **[`HeatSetu/README.md`](HeatSetu/README.md)**.

The sketch was compile-verified for `ESP32S3 Dev Module` in the full hardware
configuration and an all-hardware-disabled configuration. The only compiler
warnings are deprecated binary constants inside the third-party
`LiquidCrystal I2C` 1.1.4 library; the sketch itself compiles cleanly.

## API notes

- Device routes (`POST /api/readings`, `GET /api/commands`, command ack) require
  `X-API-Key`.
- Admin command creation/history require `X-Admin-Token`.
- `temp_c`, `humidity` and `wbgt_est` may be null only with `risk: "error"`.
- Sensor values are validated/clamped, but risk is never recomputed server-side.
- Dashboard admin token is stored only in that browser's `localStorage`.
- The LCD and dashboard always label WBGT as estimated shade WBGT (no radiant
  heat component).
