# Manual Deployment (Docker Compose + Caddy)

This guide runs Rowside on any Linux host with Docker Engine and Docker Compose using the prebuilt GHCR images (or locally built images from this repository).

## Architecture

- **`caddy`**: terminates automatic Let's Encrypt HTTPS on ports 80/443 and reverse-proxies `rowside-api:8000` without access logging query strings (keeping OAuth codes and one-time launch tickets off disk).
- **`api`** (`rowside-api`): serves Slack events, OAuth, `/healthz`, `/`, `/embed/viewer`, `/reader`, and `/api/viewer`. Runs unprivileged (`65532:65532`) with a read-only rootfs, all capabilities dropped, and **no Docker socket access**. Shares `supervisor`'s network namespace (`network_mode: "service:supervisor"`) so API-to-supervisor traffic stays strictly on `http://127.0.0.1:8010`.
- **`supervisor`** (`rowside-supervisor`): binds `127.0.0.1:8010` only (unreachable from Caddy), owns `/var/run/docker.sock`, launches ephemeral `--network=none` file workers and `Internal: true` database workers, and never receives Slack credentials or the viewer signing key.
- **File workers** (`rowside-worker`): ephemeral containers with `NetworkMode: none`, read-only rootfs, and read-only bind mounts from `/var/lib/rowside/private-files`.
- **Database workers** (`rowside-pg-worker`, `rowside-starrocks-worker`): persistent per-resource containers attached **only** to an `Internal: true`, IPv6-disabled Docker network, receiving credentials strictly over stdin (never in env vars).

## 1. Host Sizing & Directories

- **Compact demo / light pilot**: 1 vCPU, 2 GiB RAM (for example DigitalOcean `s-1vcpu-2gb`) using the compact worker limits in `deploy/.env.example`.
- **Standard production**: 2 vCPU, 4 GiB RAM (for example `s-2vcpu-4gb`) using the default 1,300 MiB worker limits.

Create host configuration and persistent data directories with explicit ownership and permissions:

```bash
sudo install -d -m 0755 -o root -g root /etc/rowside /etc/rowside/db /etc/rowside/db/certs
sudo install -d -m 0711 -o root -g root /etc/rowside/db/secrets
sudo install -d -m 0700 -o 65532 -g 65532 \
  /var/lib/rowside/private-files \
  /var/lib/rowside/state \
  /var/lib/rowside/oauth
sudo install -d -m 0755 -o root -g root \
  /var/lib/rowside/caddy/data \
  /var/lib/rowside/caddy/config
```

Why these permissions matter:

- `/etc/rowside/.env` stays on the host (mode `0600`, `root:root`) and is **never** bind-mounted into `supervisor` or `api`, so `supervisor` never sees Slack credentials or the viewer signing key.
- `/etc/rowside/db/secrets/<id>.secret` must be mode `0600` (`root:root`). The `0711` directory mode on `/etc/rowside/db/secrets` lets the unprivileged `api` container verify file existence via `stat()` without being able to list or read any secret file.
- `/etc/rowside/db/certs/<id>.crt` contains public CA certificates bind-mounted read-only into UID `65532` database workers, so it must be readable by UID `65532` (mode `0644`).
- `/var/lib/rowside/private-files` and `/etc/rowside/db` must be mounted at the **exact same paths** on the host and inside `supervisor` so Docker-out-of-Docker bind mounts align 1:1.

## 2. Configure `.env` and Slack App

1. Copy `deploy/.env.example` to `/etc/rowside/.env` (`chmod 0600 /etc/rowside/.env`), copy `deploy/Caddyfile` to `/etc/rowside/Caddyfile`, and set `ROWSIDE_DOMAIN` and `ROWSIDE_PUBLIC_ORIGIN`.
2. Generate cryptographic keys:

   ```bash
   openssl rand -hex 32  # ROWSIDE_VIEWER_SIGNING_KEY_HEX
   openssl rand -hex 32  # ROWSIDE_SUPERVISOR_API_TOKEN
   ```

3. Render a bootstrap Slack manifest (without Event Subscriptions until HTTPS is live):

   ```bash
   docker run --rm ghcr.io/vallejo314/rowside-api:v1.0.0 \
     rowside slack-manifest --origin https://rowside.example.com --bootstrap
   ```

4. Create the Slack app from that manifest, install it to your workspace, and copy `ROWSIDE_TEAM_ID`, `SLACK_BOT_TOKEN`, `SLACK_SIGNING_SECRET`, `SLACK_CLIENT_ID`, and `SLACK_CLIENT_SECRET` into `/etc/rowside/.env`.

## 3. Pull Images and Start the Stack

Pull all required worker and service images (workers are launched by `supervisor` directly from the local Docker image cache):

```bash
docker pull ghcr.io/vallejo314/rowside-worker:v1.0.0
docker pull ghcr.io/vallejo314/rowside-pg-worker:v1.0.0
docker pull ghcr.io/vallejo314/rowside-starrocks-worker:v1.0.0
docker compose --env-file /etc/rowside/.env -f deploy/compose.yaml pull
docker compose --env-file /etc/rowside/.env -f deploy/compose.yaml up -d
```

Verify HTTPS routing and liveness:

```bash
curl -fsS https://rowside.example.com/healthz
# {"status":"ok"}
```

Once `https://rowside.example.com/healthz` returns `200`, render the full Slack manifest (without `--bootstrap`) and update your Slack app so Event Subscriptions point to `https://rowside.example.com/slack/events`.

## 4. External Databases (`verify_full` via L4 TCP Forwarders)

Database workers always require an `Internal: true`, IPv6-disabled Docker network so they never have direct internet egress or access to cloud metadata (`169.254.169.254`).

For external PostgreSQL or StarRocks servers (such as DigitalOcean Managed Databases, RDS, or a corporate warehouse):

1. Copy `deploy/compose.egress.example.yaml` to `/etc/rowside/compose.egress.yaml` and pin one `alpine/socat` forwarder per database resource to its exact upstream `host:port`.
2. Copy `deploy/db-resources.example.json` to `/etc/rowside/db/db-resources.json`, write each reader password to `/etc/rowside/db/secrets/<id>.secret` (`0600`), and place any custom CA bundle at `/etc/rowside/db/certs/<id>.crt` (`0644`).
3. Set `connect_host` and `connect_port` to the forwarder service name and listening port while keeping `host` set to the real upstream TLS hostname (`transport: "verify_full"`). The worker dials the pinned internal forwarder and performs end-to-end TLS CA + SNI + hostname verification against `host`.
4. Set `ROWSIDE_DB_RESOURCES_FILE=/etc/rowside/db/db-resources.json` in `/etc/rowside/.env` and start both Compose files:

   ```bash
   docker compose --env-file /etc/rowside/.env \
     -f deploy/compose.yaml \
     -f /etc/rowside/compose.egress.yaml up -d
   ```

## 5. Optional On-Host Demo PostgreSQL & Synthetic Files

To run a self-contained demo Postgres (`rowside_demo` with 400 synthetic orders) alongside Rowside:

```bash
sudo install -d -m 0700 -o root -g root /var/lib/rowside/demo-pg
sudo install -m 0600 -o root -g root /dev/null /etc/rowside/db/secrets/demo-postgres.secret
docker compose --env-file /etc/rowside/.env \
  -f deploy/compose.yaml \
  -f deploy/compose.demo.yaml up -d
```

Generate synthetic Parquet, CSV, JSON, and XLSX fixtures locally:

```bash
sudo install -d -m 0700 -o 65532 -g 65532 /var/lib/rowside/demo-files
docker compose --env-file /etc/rowside/.env \
  -f deploy/compose.yaml \
  -f deploy/compose.demo.yaml \
  --profile demo-files run --rm demo-files
```

## 6. Preflight Verification (`rowside doctor`)

Run `rowside doctor` in a short-lived one-shot container sharing `supervisor`'s loopback network so `/etc/rowside/.env` is never mounted into the long-running `supervisor` container:

```bash
docker run --rm \
  --network container:rowside-supervisor-1 \
  -v /var/run/docker.sock:/var/run/docker.sock \
  -v /etc/rowside:/etc/rowside:ro \
  ghcr.io/vallejo314/rowside-supervisor:v1.0.0 \
  rowside doctor --env-file /etc/rowside/.env --check-db
```

To post a synthetic file or database-reader test card into a Slack channel (using `/tmp` because `api` runs with a read-only rootfs):

```bash
docker compose --env-file /etc/rowside/.env -f deploy/compose.yaml \
  exec -T -w /tmp -e ROWSIDE_POST_RECORD_DIRECTORY=/tmp/rowside-posts api \
  rowside post-card file C0123456789 --format parquet
docker compose --env-file /etc/rowside/.env -f deploy/compose.yaml \
  exec -T -w /tmp -e ROWSIDE_POST_RECORD_DIRECTORY=/tmp/rowside-posts api \
  rowside post-card db C0123456789
```

## 7. Building Images Locally

To build all five images directly from a checkout instead of pulling from GHCR:

```bash
docker build -f Dockerfile.api -t rowside-api:local .
docker build -f Dockerfile.supervisor -t rowside-supervisor:local .
docker build -f Dockerfile.worker -t rowside-worker:local .
docker build -f Dockerfile.pg-worker -t rowside-pg-worker:local .
docker build -f Dockerfile.starrocks-worker -t rowside-starrocks-worker:local .
```

Set `ROWSIDE_*_IMAGE` in `/etc/rowside/.env` to the `:local` tags before running `docker compose up -d`.
