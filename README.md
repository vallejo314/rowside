# Slack Parquet Viewer

This repository contains a local prototype for querying Parquet files shared in Slack. The browser uses CodeMirror and AG Grid Community; FastAPI serves the viewer and DuckDB runs inside a constrained Docker worker. The hosted-flow pilot adds a Work Object card, per-user Slack file authorization, a private file copy, and a separate Docker supervisor process. A real Slack iframe click-through still needs a public HTTPS URL and Slack app configuration.

The worker image uses the locked Pixi environment and Debian trixie-slim. Each local-demo container gets one read-only Parquet file, private bounded scratch, no external network, a read-only root filesystem, 1 GiB of memory with no swap, two CPUs, and 64 PIDs. DuckDB has a separate 512 MiB memory limit. The local demo starts its worker directly; the hosted pilot sends typed requests to a loopback supervisor, which owns Docker access. The two pilot processes still run under one local OS account. A production deployment needs a stronger boundary around Docker and credential storage.

## Local web demo

Install [Pixi](https://pixi.sh) and Docker with Linux containers. Docker Desktop works on Windows with its WSL 2 engine. Then run:

```bash
pixi install --locked -e dev
pixi run -e dev frontend-install
pixi run -e dev fixture-parquet
pixi run -e dev check
pixi run -e dev web-demo
```

`web-demo` starts the FastAPI and Vite development servers together. Open the URL printed by Vite. The default query is `SELECT * FROM data`; Run or Ctrl+Enter stores the result in a worker-local DuckDB temporary table. AG Grid loads 50-row blocks, applies sorting and filtering, and loads picker values from that stored result. The worker keeps at most two results; each expires after ten idle minutes or when LRU eviction removes it. Results above 100,000 rows need a narrower query. The example fixture has 400 orders and is stored under ignored `data/`.

`pixi run -e dev check` builds the worker image, runs the Python checks, builds the frontend, and runs Vitest. Docker must be running for the demo and the check task. Pixi installs Node.js in its ignored `dev` environment; `frontend/package-lock.json` locks browser dependencies installed under ignored `frontend/node_modules/`. On Windows, stop the dev server before rerunning `frontend-install` so npm can replace its native modules.

`API_WEB_DEMO_PORT` and `FRONTEND_WEB_DEMO_PORT` change the local API and Vite ports; they default to 8000 and 5173. `api-web-demo` and `frontend-web-demo` start either server separately if needed.

## Local Slack-file test

If `post-example-parquet` has already posted the synthetic fixture, put a development bot token with `files:read` in ignored `.env`. The task uses the file ID in `.tools/example-parquet-upload.json` to select that upload. Run:

```bash
pixi run -e dev download-example-slack-file
SPV_DEMO_USE_SLACK_FILE=1 pixi run -e dev web-demo
```

The download task accepts only the recorded `example-orders.parquet`, enforces a 25 MiB file-size cap, and downloads only from `files.slack.com`; it rejects redirects. It saves a complete Parquet copy under ignored `data/`, which the Docker worker mounts read-only. The browser labels this source **Slack file test** while SQL, sorting, filtering, and paging use it in the local worker. The demo API binds to loopback and does not authenticate Slack viewers or grant access to other Slack files. Use the hosted pilot below for the Work Object path. Stop the demo before refreshing the downloaded copy on Windows.

Open the URL printed by `web-demo` in a browser. Slack's **Preview Parquet** message shortcut belongs to the older Socket Mode demo, which runs separately with `pixi run socket` and posts a synthetic table after confirmation; it does not open the web viewer.

## Slack message demo

The older Slack message prototype renders a fixed example table and schema. It does not read Slack files. `pixi run demo` prints its message payload locally. With `pixi run socket` running, the **Preview Parquet** shortcut asks for confirmation before **Post demo** shares the example in the message thread. This path will be retired after the real-file Work Object flow works.

To try it in Slack, copy `.env.example` to `.env` and add development bot and app tokens. Keep `.env` local. The listener does not start with `pixi run demo` or the web demo.

To upload the synthetic Parquet fixture to a development channel, give the bot `files:write` access and pass the encoded channel ID:

```bash
pixi run -e dev post-example-parquet C0123456789 --dry-run
pixi run -e dev post-example-parquet C0123456789
```

The task records the latest Slack file ID and earlier confirmed IDs in ignored `.tools/example-parquet-upload.json`. Each run posts another synthetic fixture. The card-post task uses the latest ID.

## Hosted Slack pilot

The hosted pilot uses the synthetic file uploaded by `post-example-parquet`. It requires Docker Desktop, the development Slack app, and an HTTPS origin reachable by Slack and the browser. Install [cloudflared for Windows](https://developers.cloudflare.com/tunnel/downloads/), then start a [Cloudflare Quick Tunnel](https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/) in your own shell:

```bash
cloudflared tunnel --url http://localhost:8000
```

Copy the printed `https://...trycloudflare.com` origin to `SPV_PUBLIC_ORIGIN` in your shell or ignored `.env`. The tunnel URL changes on restart. In another shell, start the pilot before setting Slack's Events request URL so Slack can verify the running endpoint:

```bash
pixi install --locked -e dev
pixi run -e dev frontend-install
pixi run -e dev hosted-demo
```

`hosted-demo` builds the frontend and worker image, then starts the public-facing FastAPI service on loopback port 8000 and the private supervisor on loopback port 8010. `SPV_API_PORT` and `SPV_SUPERVISOR_PORT` override these defaults; point the tunnel at the chosen API port. The launcher reads `SLACK_BOT_TOKEN`, `SLACK_SIGNING_SECRET`, `SLACK_CLIENT_ID`, `SLACK_CLIENT_SECRET`, and `SPV_PUBLIC_ORIGIN` from the environment or ignored `.env`. It derives the workspace ID from the bot token unless `SPV_TEAM_ID` is set. Keep the tunnel and both services running while testing.

The `hosted-demo` terminal prints timestamped project logs, including Slack event delivery, Work Object handler outcomes, Slack API error codes, and status codes for the iframe, assets, and session exchange. It does not print event bodies, credentials, file IDs, or launch URLs. Uvicorn access logs stay off because request URLs can contain OAuth codes or viewer tickets. The pilot does not write a log file.

In the [Slack app settings](https://api.slack.com/apps), turn off Socket Mode if it is enabled; this pilot receives events over HTTP. Under Event Subscriptions, set the request URL to `<origin>/slack/events` and subscribe to the `entity_details_requested` bot event. Under OAuth & Permissions, add `<origin>/slack/oauth_redirect` to Redirect URLs, give the bot `chat:write` and `files:read` scopes, and add `files:read` as a user scope. Invite the bot to the test conversation. Under Work Object Previews, enable the File entity type and allowlist the tunnel's exact domain for embeds. Keep Slack's default opaque iframe origin. Reinstall the app after changing scopes. See Slack's [Work Objects embed setup](https://docs.slack.dev/messaging/work-objects-embeds/).

If the tunnel restarts, update `SPV_PUBLIC_ORIGIN` and the Slack URLs and allowlist, restart `hosted-demo`, and post a new card for the new origin only when intentionally testing it.

Inspect the card metadata before posting. The second command posts one card in the recorded fixture's conversation, usually in the file's thread:

```bash
pixi run -e dev post-example-file-card --dry-run
pixi run -e dev post-example-file-card
```

Each run posts another card and records its latest confirmed message timestamp in ignored `.tools/example-file-card.json`, along with earlier confirmed timestamps. If Slack accepts a post but its response is lost, rerunning can create a duplicate; inspect the conversation when that happens. Clicking the card should open the side-panel viewer. The first click by a user without a grant opens the Slack OAuth flow; click again after authorization. The iframe exchanges a short-lived, one-use ticket for an in-memory bearer token, and the API checks that user's access to the file before downloading it. The file copy is capped at 25 MiB; a worker is scoped to that user and file, with an idle limit of ten minutes. Access revocation can take up to that limit to affect a cached worker. Old unowned copies are reaped after an hour. This is a single-workspace local pilot, not a multi-tenant deployment.

If the first card was posted before Work Object Previews was enabled, run `pixi run -e dev post-example-file-card` again after enabling it. The old `--repost` flag is accepted for compatibility but is no longer required.

## Project layout

`src/slack_parquet_viewer/data` contains DuckDB query and display logic. `worker` contains the typed row protocol, Docker launch, session code, and private supervisor. `hosted` owns the viewer-scoped file and query service. `demo` owns the fixture, local HTTP app, and older Slack message handlers. `frontend` contains the React viewer.

`pyproject.toml` defines Python packaging, Pixi environments and tasks, and tool settings. `pixi.lock` pins the resolved dependencies. The default environment contains runtime dependencies; `dev` adds Node.js, Uvicorn, Ruff, mypy, pytest, and ipykernel. The Pixi workspace targets `win-64`, `linux-64`, and `osx-arm64`; the current worker image is built for Linux x86-64.
