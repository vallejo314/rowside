# Rowside

Rowside lets teams explore and query Parquet, headered CSV, JSON/JSONL, and Excel (`.xlsx`) files shared in Slack, plus read-only PostgreSQL and StarRocks databases. Open a Work Object card in Slack to inspect data, run SQL, sort and filter results, save or share views in threads, and export results as Parquet, CSV, or Excel.

CodeMirror and AG Grid Community power the browser viewer. FastAPI serves the Slack app and viewer API, while isolated Docker workers execute DuckDB queries and read-only database sessions. File workers run with `NetworkMode: none`, a read-only root filesystem, dropped capabilities, and a single read-only bind-mounted file copy. Database workers run on per-resource `Internal: true`, IPv6-disabled Docker networks, receive credentials only on stdin, and connect to external `verify_full` databases through pinned L4 TCP pass-through forwarders with end-to-end TLS verification.

## Manual Deployment (Docker Compose + GHCR)

GitHub Actions publishes prebuilt `linux/amd64` images to GHCR on release tags (`ghcr.io/vallejo314/rowside-{api,supervisor,worker,pg-worker,starrocks-worker}:v1.0.0`). See [docs/deployment.md](docs/deployment.md) for the complete Linux setup, host permissions, and upgrade walkthrough.

Quick overview:

1. Create host directories (`/etc/rowside`, `/etc/rowside/db/{secrets,certs}`, `/var/lib/rowside/{private-files,state,oauth,caddy/{data,config}}`) with mode `0600` on `.env` and secret files, `0711` on `/etc/rowside/db/secrets`, `0644` on public CA bundles, and mode `0700` owned by `65532:65532` on `private-files`, `state`, and `oauth`.
2. Copy `deploy/.env.example` to `/etc/rowside/.env` (`0600`) and `deploy/Caddyfile` to `/etc/rowside/Caddyfile`. Set `ROWSIDE_DOMAIN` and `ROWSIDE_PUBLIC_ORIGIN`, generate `ROWSIDE_VIEWER_SIGNING_KEY_HEX` and `ROWSIDE_SUPERVISOR_API_TOKEN` with `openssl rand -hex 32`, and populate the Slack app credentials from Slack App Setup below.
3. Pull the five release images and start Caddy, the loopback supervisor, and the unprivileged API container:

```bash
docker pull ghcr.io/vallejo314/rowside-worker:v1.0.0
docker pull ghcr.io/vallejo314/rowside-pg-worker:v1.0.0
docker pull ghcr.io/vallejo314/rowside-starrocks-worker:v1.0.0
docker compose --env-file /etc/rowside/.env -f deploy/compose.yaml pull
docker compose --env-file /etc/rowside/.env -f deploy/compose.yaml up -d
```

Optional overlays in `deploy/`:

- `deploy/compose.demo.yaml` adds a memory-capped on-host demo PostgreSQL (`rowside_demo`, 400 synthetic orders) and a `demo-files` profile that generates Parquet, CSV, JSON, and XLSX fixtures.
- `deploy/compose.egress.example.yaml` shows the per-resource `alpine/socat` L4 TCP forwarder pattern for external corporate PostgreSQL and StarRocks servers using `transport: "verify_full"`, `connect_host`, `connect_port`, and optional `ca_cert_file` (`deploy/db-resources.example.json`).

## DigitalOcean Deployment (OpenTofu / Terraform)

A reusable DigitalOcean module lives at [deploy/terraform/digitalocean/](deploy/terraform/digitalocean/README.md). Consumers pin a release tag and keep sensitive Slack and database variables in encrypted local OpenTofu state:

```hcl
module "rowside" {
  source = "github.com/vallejo314/rowside//deploy/terraform/digitalocean?ref=v1.0.0"

  domain                = "rowside.example.com"
  region                = "nyc3"
  droplet_size          = "s-1vcpu-2gb" # Use s-2vcpu-4gb for default 1.3 GiB workers
  ssh_key_fingerprints  = var.ssh_key_fingerprints
  admin_ssh_cidrs       = var.admin_ssh_cidrs
  rowside_version       = "v1.0.0"
  slack                 = var.slack
  enable_demo_db        = true
  demo_allowed_user_ids = var.demo_allowed_user_ids
  ssh_private_key_path  = var.ssh_private_key_path
}
```

`cloud-init` installs Docker and mounts `/var/lib/rowside` with zero secrets in DigitalOcean `user_data` metadata. When `ssh_private_key_path` is set, the module uploads `/etc/rowside/.env`, database secrets (`0600`), public CA certificates (`0644`), and per-resource `alpine/socat` L4 TCP forwarder configs over SSH through a `0700` staging directory, pulls the GHCR images, starts `rowside.service`, and runs `rowside doctor`.

## Slack App Setup (`rowside slack-manifest` & `rowside doctor`)

1. Render a bootstrap manifest before HTTPS is live (omits Event Subscriptions):

```bash
docker run --rm ghcr.io/vallejo314/rowside-api:v1.0.0 \
  rowside slack-manifest --origin https://rowside.example.com --bootstrap
```

2. Create the Slack app at [Your Apps](https://api.slack.com/apps) from that manifest, install it to your workspace, and put `ROWSIDE_TEAM_ID`, `SLACK_BOT_TOKEN`, `SLACK_SIGNING_SECRET`, `SLACK_CLIENT_ID`, and `SLACK_CLIENT_SECRET` into `/etc/rowside/.env`.
3. In Slack app settings under Work Object Previews, turn on previews, add `File` and `Item` entity types, and allowlist your exact Rowside hostname for embeds. Keep Slack's opaque iframe origin.
4. Start Rowside and confirm `https://rowside.example.com/healthz` returns `{"status":"ok"}`. Render the full manifest (without `--bootstrap`) and apply it in Slack so Event Subscriptions verify `https://rowside.example.com/slack/events`.
5. Run `rowside doctor` against the running stack (using a short-lived container so `/etc/rowside/.env` stays out of `supervisor`):

```bash
docker run --rm \
  --network container:rowside-supervisor-1 \
  -v /var/run/docker.sock:/var/run/docker.sock \
  -v /etc/rowside:/etc/rowside:ro \
  ghcr.io/vallejo314/rowside-supervisor:v1.0.0 \
  rowside doctor --env-file /etc/rowside/.env --check-db
```

6. Each Slack viewer authorizes `files:read` once by opening `https://rowside.example.com/slack/install?team=<TEAM_ID>`. Invite the bot to a channel and post synthetic verification cards:

```bash
docker compose --env-file /etc/rowside/.env -f deploy/compose.yaml \
  exec -T -w /tmp -e ROWSIDE_POST_RECORD_DIRECTORY=/tmp/rowside-posts api \
  rowside post-card file C0123456789 --format parquet

docker compose --env-file /etc/rowside/.env -f deploy/compose.yaml \
  exec -T -w /tmp -e ROWSIDE_POST_RECORD_DIRECTORY=/tmp/rowside-posts api \
  rowside post-card db C0123456789
```

## Local Development & Testing

Install [Pixi](https://pixi.sh) and Docker with Linux containers (Docker Desktop with WSL 2 on Windows). Then run:

```bash
pixi install --locked -e dev
pixi run -e dev setup-demo
pixi run -e dev check
pixi run -e dev demo
```

`setup-demo` builds the three worker images, installs locked frontend dependencies and Chromium, builds the frontend, generates synthetic Parquet, CSV, JSON, and Excel fixtures under ignored `data/`, and prepares local reader password files for root `docker compose`. `demo` starts FastAPI (port 8000) and Vite (port 5173) against the synthetic fixtures; set `ROWSIDE_DEMO_FILE=data/example-workbook.xlsx` to open the synthetic workbook.

Useful development tasks (`pixi task list -e dev` lists all tasks):

- `pixi run -e dev check`: builds the worker images and runs Python lint, format check, mypy strict typecheck, pytest, both disposable PostgreSQL and StarRocks Docker integrations, frontend ESLint, declaration-order check, Prettier check, build, unit tests, desktop Chromium browser tests, and two-profile mobile smoke tests.
- `docker compose up -d --wait`: starts local PostgreSQL and StarRocks demo databases with their read-only setup sidecars. See [docs/local-postgres-demo.md](docs/local-postgres-demo.md).
- `pixi run -e dev hosted-demo`: runs the hosted Slack pilot API and loopback supervisor locally (for example behind `tailscale funnel --bg 8000`). Use `--dry-run` to inspect resolved paths and images without contacting Slack.
- `pixi run -e dev rowside --help`: runs the packaged operator CLI in the dev environment.
- `pixi run -e dev mobile-test` and `pixi run -e dev mobile-test-all`: run mobile smoke and five-profile touch tests. See [docs/mobile-support.md](docs/mobile-support.md).
- `pixi run -e dev coverage` and `pixi run -e dev complexity`: write coverage and complexity reports under `.tools/quality/`. See [docs/code-quality.md](docs/code-quality.md).

### File and Export Limits

- Rowside caps Slack source copies at 25 MiB. CSV requires a header row; JSON arrays and JSON Lines both query through `data`.
- Excel import reads saved formula values with `openpyxl` (unencrypted `.xlsx` only), enforces ZIP/XML admission budgets, and caps each selection at 500,000 cells, 200 columns, and 16 MiB of cell content.
- File query results cap at 100,000 rows (database queries cap at 10,000 rows, 128 columns, and 16 MiB). Default exports cap at 32 MiB (`ROWSIDE_MAX_EXPORT_MIB`), worker memory defaults to 1,332 MiB in code (1,300 MiB in `deploy/compose.yaml`), DuckDB memory defaults to 512 MiB (`ROWSIDE_DUCKDB_MEMORY_MIB`), and prepared download links expire after two minutes.
- Viewer POST bodies cap at 4 KiB for ticket exchange and 1 MiB for SQL, filters, and saved views.

### Project Layout

- `src/rowside/data`: DuckDB query/export logic, PostgreSQL and StarRocks snapshots, and `data/excel` workbook admission and typed imports.
- `src/rowside/worker`: Docker container lifecycle, file-worker runner, PostgreSQL/StarRocks worker engines, and private loopback supervisor.
- `src/rowside/hosted`, `src/rowside/auth`, `src/rowside/slack`, `src/rowside/viewer_state`: Slack OAuth, Work Object event handling, scoped file/database query APIs, and saved/shared viewer state.
- `src/rowside/ops` and `src/rowside/cli.py`: packaged `rowside` operator CLI (`doctor`, `slack-manifest`, `post-card`, `generate-demo-files`).
- `frontend/src`: React 19 + Mantine + AG Grid + CodeMirror viewer and Vitest unit/browser/mobile tests.
- `deploy/`: production Docker Compose bundle, Caddyfile, demo and L4 TCP forwarder overlays, example configurations, and the reusable DigitalOcean OpenTofu/Terraform module (`deploy/terraform/digitalocean/`).
- `tests/`: Python tests organized to mirror `src/rowside/` and `scripts/`.

## License

MIT. See [LICENSE](LICENSE). Security disclosures follow [SECURITY.md](SECURITY.md).
