# Rowside

Rowside lets you explore and query Parquet, headered CSV, JSON, and Excel (`.xlsx`) files shared in Slack. Open a Work Object card to inspect the file, run SQL, sort and filter the result, and export it as Parquet, CSV, or Excel.

Save private views for your own work. Sharing a view copies its saved definition into a separate shared view and posts a card in the Slack thread where you opened the viewer. Teammates with access to the source file can open the shared view, update it, or copy it to their private views. Shared cards open the latest saved definition. Views retain the source or Excel selection, last successful SQL, filters, sorts, column layout, and Table/JSON mode. Theme stays personal.

CodeMirror and AG Grid Community power the browser viewer. FastAPI serves it, and DuckDB runs in a constrained Docker worker. The hosted pilot verifies the user's Slack access before opening a file. The API downloads a private copy and sends queries through a separate Docker supervisor.

The file-worker image uses the locked Pixi environment and Debian trixie-slim. Each container mounts one read-only file and gets private, bounded scratch space. It has no external network, a read-only root filesystem, two CPUs, and 64 PIDs. Worker memory defaults to about 1.3 GiB with no swap. DuckDB has a separate 512 MiB memory limit by default. The local demo starts its worker directly; the hosted pilot sends typed requests to a loopback supervisor, which owns Docker access. Both pilot processes run under one local OS account. A production deployment needs a stronger boundary around Docker and credential storage.

All three worker builds use the root `.dockerignore`, which makes only `pyproject.toml`, `pixi.lock`, and `src/` available to `COPY`, with Python bytecode excluded. Root settings, local data, posting records, environments, repository metadata, and frontend assets are excluded. Docker still supplies the Dockerfile and ignore file as special build inputs.

## Local web demo

`demo` runs the local API with Vite. `hosted-demo` runs the Slack API with its private Docker supervisor. Both default to API port 8000. To run a local demo beside the hosted pilot, use separate ports as shown in the [mobile guide](docs/mobile-support.md#start-beside-an-existing-hosted-demo). Use root `docker compose` for PostgreSQL and StarRocks.

Install [Pixi](https://pixi.sh) and Docker with Linux containers. Docker Desktop works on Windows with its WSL 2 engine. Then run:

```bash
pixi install --locked -e dev
pixi run -e dev setup-demo
pixi run -e dev check
pixi run -e dev demo
```

After `setup-demo` prepares the local files and worker images, `demo` starts FastAPI and Vite. Open the URL Vite prints. The default query is `SELECT * FROM data`. Click Run or press Ctrl+Enter to store its result in a worker-local DuckDB temporary table.

AG Grid loads results in 50-row blocks and applies sorting and filtering. Picker values come from the stored result. The View dropdown displays the SQL result as a table or as formatted JSON pages with bounded row counts. JSON follows the grid's current sorts and filters. The worker keeps up to two results, expiring each after ten idle minutes or when LRU eviction removes it. Queries returning more than 100,000 rows need to be narrowed.

The fixture in ignored `data/` contains 400 orders and 12 columns. The local demo has no Slack event or embed routes. Stop it before starting `hosted-demo` on the same API port.

`setup-demo` builds the three worker images, installs the locked frontend packages and Chromium, builds the frontend, and generates synthetic Parquet, CSV, JSON, and Excel files under ignored `data/`. It also creates the two ignored reader password files that Compose mounts. It does not start services or contact Slack. Rerun it after changing frontend or worker code or dependencies, or when you need fresh fixtures. On Windows, stop the dev server first so npm can replace its native modules. Stop the Compose stack before changing database passwords.

On an older checkout, `setup-demo` copies the existing database passwords into ignored `.env` without printing them. It refuses to overwrite a conflicting personal password. On Linux, it records your UID and GID so the Compose setup files remain readable to your account. If an earlier container made `.tools` root-owned, restore ownership before running setup. Before switching from the standalone StarRocks project, run `docker compose -f sql/starrocks_demo/compose.yaml down` once. This removes its container and network. Root Compose recreates the synthetic data. The PostgreSQL volume remains intact.

`pixi run -e dev check` builds all three worker images, runs the Python checks and both disposable database integrations, runs frontend lint and formatting checks, builds the frontend, and runs unit, desktop Chromium and two-profile mobile smoke tests. Use `pixi run -e dev frontend-format` to apply frontend formatting. Docker must be running for setup, the demo, and the check task. Pixi installs Node.js in its ignored `dev` environment; `frontend/package-lock.json` locks browser dependencies installed under ignored `frontend/node_modules/`.

`setup-demo` downloads Chromium to Playwright's user cache. Run `pixi run -e dev frontend-test` for the unit suite or `pixi run -e dev frontend-browser-test` for browser tests. The browser task generates MSW's worker in ignored `frontend/.browser-public/` and starts a temporary test server; it does not use the demo server. Browser tests live beside their components as `*.browser.test.tsx` and use the real grid and styles.

The [mobile guide](docs/mobile-support.md) covers the user-started preview, connected and fixture modes, the five-profile `mobile-test-all` matrix, screenshots and the separate Pixel Chrome/Slack acceptance checklist. `mobile-test` runs the two-profile smoke set without starting the demo or requiring Docker.

`demo` loads settings from root `.env`, with shell variables taking precedence, and passes them to both servers. `ROWSIDE_DEMO_API_PORT` and `ROWSIDE_DEMO_FRONTEND_PORT` change the local API and Vite ports; they default to 8000 and 5173. To start one server separately, run `pixi run -e dev python -m scripts.web_demo api` or replace `api` with `frontend`.

To use the synthetic Excel workbook created by `setup-demo`:

```bash
ROWSIDE_DEMO_FILE=data/example-workbook.xlsx pixi run -e dev demo
```

The workbook contains a 12-column OrdersData Table, a separate Rates Table, the cell block `B30:D35`, another visible sheet, and a hidden sheet. `ROWSIDE_DEMO_FILE` selects the local file at server startup. Requests cannot change the path.

## Local Slack-file test

If `post-example-card file --format parquet` has posted the synthetic fixture, use the same Rowside credentials as the hosted pilot, including a bot token with `files:read`. The download task uses the file ID in `.tools/rowside/example-parquet-upload.json`, or the selected profile's record directory. Run:

```bash
pixi run -e dev download-example-slack-file
ROWSIDE_DEMO_USE_SLACK_FILE=1 pixi run -e dev demo
```

The download task accepts only the recorded `example-orders.parquet`, enforces a 25 MiB file-size cap, and downloads only from `files.slack.com`; it rejects redirects. It saves a complete Parquet copy under ignored `data/`, which the Docker worker mounts read-only. The browser labels this source **Slack file test** while SQL, sorting, filtering, and paging use it in the local worker. The demo API binds to loopback and does not authenticate Slack viewers or grant access to other Slack files. Use the hosted pilot below for the Work Object path. Stop the demo before refreshing the downloaded copy on Windows.

The `post-example-card file` command uploads a synthetic Parquet, CSV, JSON, or Excel fixture as a new channel post, then replies with its Work Object card. `post-example-card db` posts the synthetic database-reader Item card. Give the bot `files:write` access before uploading file fixtures. The first run needs a channel ID beginning with `C` or `G`; later runs reuse the recorded channel.

## Hosted Slack pilot

The hosted pilot uses a new Rowside Slack app, Docker with Linux containers, and a public HTTPS origin. It receives events over HTTP. Existing apps, user grants, and posted cards remain separate from the new app.

Run `pixi task list -e dev` to see task descriptions. File and database cards use `pixi run post-example-card file|db`. The [local PostgreSQL guide](docs/local-postgres-demo.md) covers database resource configuration and the fixture.

After `setup-demo` creates the local reader files, run `docker compose up -d --wait` from the repository root to start PostgreSQL and StarRocks with their setup sidecars. Compose waits for both databases and their sidecars to become healthy. Each sidecar verifies its grants, updates only its own reader password file under `.tools/`, and stays running. Compose supplies local password defaults. `.env.example` lists those defaults, and ignored `.env` can override them. Use `docker compose ps` to inspect the stack. `docker compose stop` stops it and retains the PostgreSQL volume. `hosted-demo` and Funnel run separately. The [local database guide](docs/local-postgres-demo.md) covers the occasional Slack grant and read checks.

An unchanged `docker compose up` reuses healthy setup sidecars. To recheck grants after changing database permissions, run `docker compose restart pg-setup starrocks-setup`, then `docker compose up -d --wait`.

For a new checkout, copy the example only if ignored root `.env` does not exist. `setup-demo` may have created it with local database settings. Add the new app's bot token, signing secret, client ID, and client secret. Set `ROWSIDE_PUBLIC_ORIGIN` to your public HTTPS origin:

```bash
test -f .env || cp .env.example .env
```

The commands below read root `.env` by default; values already set in the process environment take precedence. If you use a separate profile such as `.tools/rowside.env`, populate it and pass `--env-file .tools/rowside.env` to each command that needs its settings. An explicit file supplies Slack and `ROWSIDE_*` settings without falling back to root `.env` or the process environment. Paths are relative to the checkout. Defaults keep OAuth grants, saved views, and downloaded files under `data/rowside/`, with posting records under `.tools/rowside/`. Obsolete `SPV_*` settings are rejected so configured limits are not silently lost.

For a development HTTPS origin, [Tailscale Funnel](https://tailscale.com/docs/features/tailscale-funnel/) can expose the default hosted API port with `tailscale funnel --bg 8000`. Run `tailscale funnel status` to check its local target. The local web demo also defaults to port 8000, so stop it before starting the hosted pilot. Reusing a hostname does not transfer old Slack cards to Rowside.

Render a bootstrap manifest before creating the app:

```bash
pixi run -e dev slack-manifest --bootstrap --output .tools/rowside/bootstrap-manifest.json
```

At [Your Apps](https://api.slack.com/apps), create a new app from this generated manifest in the development workspace. Bootstrap mode omits event subscriptions until Rowside's backend can verify Slack's requests. Install the app and put its bot token, signing secret, client ID, and client secret in `.env`. Users will authorize `files:read` through this new app when opening a card. The manifest requests bot `chat:write` and `files:read`, plus `files:write` for the synthetic upload task. If fixtures are uploaded manually, remove that development-only upload scope. See Slack's [manifest configuration guide](https://docs.slack.dev/app-manifests/configuring-apps-with-app-manifests/).

Inspect the selected settings without contacting Slack or starting services, then start the hosted pilot:

```bash
pixi run -e dev python -m scripts.hosted_demo --dry-run
pixi run -e dev hosted-demo
```

The dry run reports paths, ports, and missing setting names without printing credential values. Check that `missing_values` is empty and `api_port` is 8000. `hosted-demo` starts the API and private supervisor on loopback without rebuilding the frontend or worker images. `ROWSIDE_API_PORT` and `ROWSIDE_SUPERVISOR_PORT` default to 8000 and 8010. The launcher checks the bot's workspace. If set, `ROWSIDE_TEAM_ID` must match. Keep both services and the public tunnel running during Slack validation.

With the hosted app running and Funnel pointing at its port, check these public routes, replacing the hostname with your own:

```bash
curl -i https://your-hostname.ts.net/slack/events
curl -i https://your-hostname.ts.net/embed/viewer
```

The hosted app returns 405 for a GET to `/slack/events`, which accepts POST requests, and 422 for `/embed/viewer` without a ticket. The local `demo` returns 404 for both. If the public hostname responds with the same 404s as the local demo, changing DNS will not fix the route.

The ticketed `/embed/viewer` page sends this CSP directive:

```text
frame-ancestors https://*.slack.com https://*.slack-gov.com https://*.slack-mcps.com https://slack-mcps-host.com
```

Slack requires the three wildcard origins for all clients and the additional exact host for mobile. The app's embed-domain allow list is separate and contains your Rowside origin. Restart or redeploy the hosted service after changing its framing policy. See Slack's [embed configuration requirements](https://docs.slack.dev/messaging/work-objects-embeds/#required-configurations).

Once the public origin reaches Rowside, render the full manifest:

```bash
pixi run -e dev slack-manifest --output .tools/rowside/manifest.json
```

Apply it to the new app. The bootstrap manifest has no event subscription. Confirm that Slack verifies `<origin>/slack/events`, that the bot subscribes to `entity_details_requested`, and that the OAuth redirect is `<origin>/slack/oauth_redirect`. Socket Mode stays disabled. The JSON template lives in `slack/manifest.json`; the renderer substitutes deployment URLs without credentials.

Exports default to 32 MiB per file. `ROWSIDE_MAX_EXPORT_MIB` sets the server-side limit. Larger exports may need more worker memory; set `ROWSIDE_WORKER_MEMORY_MIB` for that (default 1332 MiB). `ROWSIDE_DUCKDB_MEMORY_MIB` sets DuckDB's separate limit (default 512 MiB). `ROWSIDE_WORKER_SCRATCH_MIB` sets shared scratch space for DuckDB and Excel writing (default 256 MiB). Parquet and Excel output use a separate size-limited mount. `ROWSIDE_PENDING_EXPORT_MIB` caps the API's prepared download bytes and reserves room for in-flight exports (default 64 MiB; enough for at least one export). `ROWSIDE_EXPORT_TIMEOUT_SECONDS` defaults to 60. Set these values in the environment or ignored `.env` before starting `hosted-demo`. The launcher passes worker settings to the private supervisor.

`ROWSIDE_WORKER_IMAGE` and `ROWSIDE_PG_WORKER_IMAGE` select the file-worker and PostgreSQL-worker images. The hosted launcher's `--dry-run` output shows both selections.

The `hosted-demo` terminal prints timestamped project logs, including Slack event delivery, Work Object handler outcomes, Slack API error codes, and status codes for the iframe, assets, and session exchange. It does not print event bodies, credentials, file IDs, or launch URLs. Uvicorn access logs stay off because request URLs can contain OAuth codes or viewer tickets. The pilot does not write a log file.

In Work Object Previews, turn on previews, add File under Types, save, and allowlist the exact public hostname for embeds. Check these settings in Slack's UI in addition to the manifest. Keep Slack's default opaque iframe origin and invite the Rowside bot to the test conversation. Reinstall after changing scopes. See Slack's [Work Objects embed setup](https://docs.slack.dev/messaging/work-objects-embeds/).

Each viewer must authorize `files:read` through Rowside before opening a file. Installing the bot from Slack's app settings does not create a per-user grant in Rowside's local store. With `hosted-demo` and Funnel running, open this URL as the viewer and approve the request:

```text
https://your-hostname.ts.net/slack/install?team=T0123456789
```

Replace the hostname with `ROWSIDE_PUBLIC_ORIGIN`'s host and the `T...` value with your workspace ID. In Slack's browser URL, the workspace ID is the `T...` segment in `app.slack.com/client/T.../C...` ([Slack's ID guide](https://slack.com/help/articles/221769328-Locate-your-Slack-URL-or-ID)). If Slack's auth prompt leaves the panel on **Loading** and then fails, use this direct URL. After authorization completes, open the Work Object again.

If the public hostname changes, update `ROWSIDE_PUBLIC_ORIGIN`, Slack's Events and OAuth URLs, and the embed allowlist before posting another card.

Generate a fixture, upload it as a new channel post, and reply with a Work Object card. Pass the channel ID the first time; later runs reuse the recorded channel:

```bash
pixi run post-example-card file C0123456789 --format parquet --dry-run
pixi run post-example-card file C0123456789 --format parquet
pixi run post-example-card file --format csv
pixi run post-example-card file --format json
pixi run post-example-card file --format xlsx
```

Each run posts a new file and a Work Object reply. The task records uploads in ignored `.tools/rowside/example-<format>-upload.json` files; `.tools/rowside/example-file-card.json` records the latest card stage. `ROWSIDE_POST_RECORD_DIRECTORY` overrides that directory for a separate profile. If Slack accepts a post but its response is lost, rerunning may create a duplicate. Check the conversation when that happens.

If a card does not open as expected:

- Only fallback text appears: check that File is enabled under Work Object Previews.
- The panel stays on **Loading** and fails: check the public route responses, the verified event subscription, and the `work_object_open` lines in the hosted terminal.
- `work_object_open auth_prompt_presented` repeats: Rowside has no stored grant for that viewer. Complete or repeat the authorization above, then open the card again.

The iframe exchanges a short-lived, one-use ticket for an in-memory bearer token. Before downloading the file, the API checks that the user can access it.

CSV must be comma-delimited and include a header row. DuckDB samples the full, size-limited CSV or JSON file to infer column types. JSON arrays of objects and JSON Lines both use the `data` table view; `.jsonl` and `.ndjson` files contain one complete JSON value per line. The file copy is limited to 25 MiB. Each worker is scoped to one user and file and idles out after ten minutes. A cached worker can take up to ten minutes to reflect revoked access. The service reaps unowned copies after an hour. This pilot serves one Slack workspace.

Viewer POST requests are limited to 4 KiB for launch-ticket exchange and 1 MiB for SQL, filters, and other viewer operations. The API counts streamed bytes before parsing JSON. Oversized requests return HTTP 413; shorten the SQL or filters and retry.

### Excel import

Choose a worksheet and a native Excel Table, or choose **Custom Range**. Drag across the loaded cells or enter an A1 rectangle such as `B30:D35`. Use **Jump to Cell** and the navigation buttons to browse other windows. The preview loads at most 50 rows and 20 columns at a time and marks truncated values. For a custom range, choose whether the first selected row contains headers.

Click **Preview Selection** to inspect the complete selected range and review its SQL column names, types, and row count. Then click **Use Selection** to import it as `data`. Consistent columns retain numeric, boolean, date, time, or text types; incompatible mixtures become text with a notice. Blank or duplicate headers receive unique names. Text identifiers such as `001` retain their leading zeros. Blank rows and hidden/filter-hidden rows remain in the selection; native Table totals are excluded. Merged cells require choosing an unmerged range. Hidden worksheets are available through **Show Hidden Worksheets**.

The viewer displays **Uses saved formula results. Recalculate and save the workbook before uploading.** It reads cached values with openpyxl and does not recalculate formulas or refresh external data. Saved results may be stale or placeholders. Missing formula results and Excel error cells reject the selection with cell coordinates; valid cached empty strings are preserved. Import supports ordinary, unencrypted `.xlsx` files. Named ranges and automatic block suggestions are deferred.

Each selection is limited to 500,000 cells including headers and blanks, 200 columns, and 16 MiB of cell content. One user/file worker keeps at most eight selections, one million aggregate cells, and 32 MiB aggregate content until it expires. Repeating an identical selection reuses its dataset. Browsing and inspecting candidates do not consume selection slots. ZIP/XML admission limits also apply.

Different cards can choose different datasets from the same workbook. A failed selection or **Cancel** preserves the previous dataset and SQL. A successful switch resets SQL to `SELECT * FROM data` and clears the previous result, sorts, filters, JSON view, and download link. Imports may exceed 100,000 rows within the cell/content limits; those selections wait for you to narrow the query instead of running an unrestricted startup query. Query results retain their separate 100,000-row cap.

Choose **View → JSON** in the side panel to scroll through the current SQL result as formatted JSON. The viewer fetches 25 rows ahead as needed. This rendering reflects SQL and the active grid sorts and filters; it does not reproduce the source file's original JSON text.

JSON formatting preserves exact SQL number tokens, including nested decimals. Grid, CSV, and XLSX output use SQL text where needed to preserve nanosecond precision and infinite dates. CSV and XLSX also retain calendar intervals such as `1 month`.

Choose **Export Query Result → Excel (.xlsx)** to download the complete SQL result with the active grid sorts and filters. The workbook contains a native Excel table with filter buttons, banded rows, and a frozen header. Booleans, ordinary numbers, and supported dates and times use native Excel cells; decimal columns retain their SQL scale. Large integers, high-precision decimals, timestamps with timezones or sub-millisecond precision, and unsupported types use text to preserve their values. Empty results contain a header and one blank table row.

Excel exports are limited to 500,000 cells, including headers, and 16 MiB of cell content. The configured file-size cap also applies. Excel also limits cells to 32,767 characters and table headers to 255 characters. Results that exceed these limits return an error; narrow the query, shorten SQL aliases, or choose CSV or Parquet.

Excel stores strings, including formula-like strings and URLs, as literal text. Grid copy and CSV export prefix formula-like strings with a tab. Numeric cells keep their values. Prepared export links expire after two minutes, and the viewer asks you to export again when a link expires.

If the first card was posted before Work Object Previews was enabled, run the task again after enabling it. The old `--repost` flag is accepted for compatibility but is no longer required.

## Project layout

`src/rowside/data` contains DuckDB query and display logic; `data/excel` owns workbook admission, metadata, and typed imports behind the reader interface. `worker/container` owns Docker launch and child execution; `worker/supervisor` owns the private HTTP client and supervisor service. Shared protocol and failure contracts stay at the worker package root. `hosted` owns the viewer-scoped file and query service. `demo/fixtures` and `demo/web` provide synthetic files and the local HTTP app. The React viewer groups API, grid, JSON, SQL editor, export, workbook selection, and embed code under `frontend/src`.

Database worker messages use the `DatabaseWorker*` models in `worker/db_protocol.py` for both PostgreSQL and StarRocks. `worker/pg_protocol.py` retains the old import aliases for compatibility. Demo card commands share local record I/O through `rowside.demo.posting_records`; each command still owns its posting flow.

Shared database orchestration lives in `worker/db_container.py`, `worker/db_supervisor.py`, `hosted/db_client.py`, and `hosted/db_query_api.py`. The former `pg_*` modules remain as compatibility shims for their public imports. PostgreSQL and StarRocks keep separate engine modules.

`pyproject.toml` defines Python packaging, Pixi environments and tasks, and tool settings. `pixi.lock` pins the resolved dependencies. The default environment contains runtime dependencies; `dev` adds Node.js, Uvicorn, Ruff, mypy, pytest, and ipykernel. The Pixi workspace targets `win-64`, `linux-64`, and `osx-arm64`; the current worker image is built for Linux x86-64.

Python tests live under `tests/`, grouped by the source package responsible for each behavior, including `data/excel`, `worker/container`, and `worker/supervisor`. Frontend tests stay beside their modules. Run the complete checks with `pixi run -e dev check`.

Run `pixi run -e dev coverage` or `pixi run -e dev complexity` to generate optional review reports. The [code quality guide](docs/code-quality.md) lists their output files and explains coverage limits for Docker workers.
