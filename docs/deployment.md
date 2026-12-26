# Manual Deployment (Docker Compose + Caddy)

This guide deploys Rowside on any `linux/amd64` host running Docker Engine and Docker Compose using the prebuilt GHCR images (or images built locally from this checkout).

## Architecture

See [SECURITY.md](../SECURITY.md) for the full trust-boundary summary. In Compose, `caddy` terminates HTTPS on ports 80/443 with access logs omitted and reverse-proxies `rowside-api:8000`. The `api` container shares `supervisor`'s network namespace (`network_mode: "service:supervisor"`) so API-to-supervisor traffic stays on `http://127.0.0.1:8010`, while `api` runs unprivileged (`65532:65532`) with a read-only rootfs and no Docker socket. `supervisor` owns `/var/run/docker.sock`, binds `127.0.0.1:8010` only, and launches `NetworkMode: none` file workers and `Internal: true` database workers.

## 1. Host Sizing & Directories

- Compact demo / light pilot: 1 vCPU, 2 GiB RAM (for example DigitalOcean `s-1vcpu-2gb`) using the compact worker limits in `deploy/.env.example`.
- Standard production: 2 vCPU, 4 GiB RAM (for example `s-2vcpu-4gb`) using the default 1,300 MiB worker limits.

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

Permission rules:

- Keep `/etc/rowside/.env` on the host (mode `0600`, `root:root`) and never bind-mount it into `supervisor` or `api`, so `supervisor` never sees Slack credentials or the viewer signing key.
- Give `/etc/rowside/db/secrets/<id>.secret` mode `0600` (`root:root`). The `0711` mode on `/etc/rowside/db/secrets` lets the unprivileged `api` container check file existence with `stat()` without listing or reading any secret file.
- Give `/etc/rowside/db/certs/<id>.crt` mode `0644`. Those files hold public CA certificates bind-mounted read-only into UID `65532` database workers.
- Mount `/var/lib/rowside/private-files` and `/etc/rowside/db` at the same paths on the host and inside `supervisor` so Docker-out-of-Docker bind mounts align 1:1.

## 2. Configure `.env` and Slack App

1. Copy `deploy/.env.example` to `/etc/rowside/.env` (`chmod 0600 /etc/rowside/.env`) and `deploy/Caddyfile` to `/etc/rowside/Caddyfile`. Set `ROWSIDE_DOMAIN`, `ROWSIDE_PUBLIC_ORIGIN`, and `ROWSIDE_CADDYFILE=/etc/rowside/Caddyfile`.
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

4. Create the Slack app at [Your Apps](https://api.slack.com/apps) from that manifest, install it to your workspace, and copy `ROWSIDE_TEAM_ID`, `SLACK_BOT_TOKEN`, `SLACK_SIGNING_SECRET`, `SLACK_CLIENT_ID`, and `SLACK_CLIENT_SECRET` into `/etc/rowside/.env`.
5. In Slack app settings under Work Object Previews, confirm previews are enabled for `File` and `Item` (keeping `allow_same_origin` enabled from the manifest for reload recovery), and allowlist your exact Rowside hostname for embeds.

## 3. Pull Images and Start the Stack

Pull the worker and service images (`supervisor` launches workers from the local Docker image cache):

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

Database workers require an `Internal: true`, IPv6-disabled Docker network so they never have general internet egress or access to cloud metadata (`169.254.169.254`).

For external PostgreSQL or StarRocks servers (such as DigitalOcean Managed Databases, RDS, or a corporate warehouse):

1. Copy `deploy/compose.egress.example.yaml` to `/etc/rowside/compose.egress.yaml` and pin one `alpine/socat` forwarder per database resource to its upstream `host:port`.
2. Copy `deploy/db-resources.example.json` to `/etc/rowside/db/db-resources.json`, remove any unused example entries, and set `team_id` and `allowed_user_ids` for each source. Write each reader password to `/etc/rowside/db/secrets/<id>.secret` (`0600`), and place any custom CA bundle at `/etc/rowside/db/certs/<id>.crt` (`0644`).
3. Set `connect_host` and `connect_port` to the forwarder service name and listening port while keeping `host` set to the upstream TLS hostname (`transport: "verify_full"`). The worker dials the pinned internal forwarder and verifies TLS CA, SNI, and hostname against `host`.
4. Set `ROWSIDE_DB_RESOURCES_FILE=/etc/rowside/db/db-resources.json` in `/etc/rowside/.env` and start both Compose files:

   ```bash
   docker compose --env-file /etc/rowside/.env \
     -f deploy/compose.yaml \
     -f /etc/rowside/compose.egress.yaml up -d
   ```

After later edits to `db-resources.json`, secrets, or CA certs that do not change `.env`, recreate `supervisor` and `api` so they reload the registry:

```bash
docker compose --env-file /etc/rowside/.env \
  -f deploy/compose.yaml \
  -f /etc/rowside/compose.egress.yaml \
  up -d --force-recreate supervisor api
```

## 5. Optional On-Host Demo PostgreSQL & Synthetic Files

Before using `deploy/compose.demo.yaml`, set `ROWSIDE_DEMO_PG_ADMIN_PASSWORD` and `ROWSIDE_DEMO_PG_READER_PASSWORD` in `/etc/rowside/.env` (Docker Compose validates those variables for all services in `compose.demo.yaml`), add the `demo-postgres` entry from `deploy/db-resources.example.json` (with your `team_id` and `allowed_user_ids`) to `/etc/rowside/db/db-resources.json`, and set `ROWSIDE_DB_RESOURCES_FILE=/etc/rowside/db/db-resources.json`.

Start the demo PostgreSQL (`rowside_demo`, 400 synthetic orders) alongside Rowside:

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

Run `rowside doctor` in a short-lived container sharing `supervisor`'s loopback network so the long-running `supervisor` container never mounts `/etc/rowside/.env`:

```bash
docker run --rm \
  --network container:rowside-supervisor-1 \
  -v /var/run/docker.sock:/var/run/docker.sock \
  -v /etc/rowside:/etc/rowside:ro \
  ghcr.io/vallejo314/rowside-supervisor:v1.0.0 \
  rowside doctor --env-file /etc/rowside/.env --check-db
```

Before opening file cards, each viewer authorizes `files:read` once at `https://rowside.example.com/slack/install?team=<TEAM_ID>`. Invite the Rowside bot to a test channel, then post synthetic file or database-reader cards (using `/tmp` because `api` runs with a read-only rootfs):

```bash
docker compose --env-file /etc/rowside/.env -f deploy/compose.yaml \
  exec -T -w /tmp -e ROWSIDE_POST_RECORD_DIRECTORY=/tmp/rowside-posts api \
  rowside post-card file C0123456789 --format parquet
docker compose --env-file /etc/rowside/.env -f deploy/compose.yaml \
  exec -T -w /tmp -e ROWSIDE_POST_RECORD_DIRECTORY=/tmp/rowside-posts api \
  rowside post-card db C0123456789
```

## 7. Building Images Locally

Rowside locks Pixi for `linux-64`, so build container images for `linux/amd64` (required on Apple Silicon or ARM64 hosts):

```bash
docker build --platform linux/amd64 -f Dockerfile.api -t rowside-api:local .
docker build --platform linux/amd64 -f Dockerfile.supervisor -t rowside-supervisor:local .
docker build --platform linux/amd64 -f Dockerfile.worker -t rowside-worker:local .
docker build --platform linux/amd64 -f Dockerfile.pg-worker -t rowside-pg-worker:local .
docker build --platform linux/amd64 -f Dockerfile.starrocks-worker -t rowside-starrocks-worker:local .
```

Set `ROWSIDE_*_IMAGE` in `/etc/rowside/.env` to the `:local` tags before running `docker compose up -d`.

## 8. Upgrading

1. Update the five `ROWSIDE_*_IMAGE` tags in `/etc/rowside/.env` to the target release tag (for example `v1.1.0`).
2. Pull the three worker images and the Compose service images:

   ```bash
   docker pull ghcr.io/vallejo314/rowside-worker:v1.1.0
   docker pull ghcr.io/vallejo314/rowside-pg-worker:v1.1.0
   docker pull ghcr.io/vallejo314/rowside-starrocks-worker:v1.1.0
   docker compose --env-file /etc/rowside/.env -f deploy/compose.yaml pull
   ```

3. Apply the update and verify with `rowside doctor` (include any `-f deploy/compose.demo.yaml` or `-f /etc/rowside/compose.egress.yaml` overlays you use):

   ```bash
   docker compose --env-file /etc/rowside/.env -f deploy/compose.yaml up -d --remove-orphans
   docker run --rm \
     --network container:rowside-supervisor-1 \
     -v /var/run/docker.sock:/var/run/docker.sock \
     -v /etc/rowside:/etc/rowside:ro \
     ghcr.io/vallejo314/rowside-supervisor:v1.1.0 \
     rowside doctor --env-file /etc/rowside/.env --check-db
   ```
