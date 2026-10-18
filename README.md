# Rowside

Rowside lets you explore and query Parquet, headered CSV, JSON, and Excel (`.xlsx`) files shared in Slack. Open a Work Object card to inspect the file, run SQL, sort and filter the result, and export it as Parquet, CSV, or Excel.

Save private views for your own work. Sharing a view copies its saved definition into a separate shared view and posts a card in the Slack thread where you opened the viewer. Teammates with access to the source file can open the shared view, update it, or copy it to their private views. Shared cards open the latest saved definition. Views retain the source or Excel selection, last successful SQL, filters, sorts, column layout, and Table/JSON mode. Theme stays personal.

CodeMirror and AG Grid Community power the browser viewer. FastAPI serves it, and DuckDB runs in a constrained Docker worker. The hosted pilot verifies the user's Slack access before opening a file. The API downloads a private copy and sends queries through a separate Docker supervisor.

The worker image uses the locked Pixi environment and Debian trixie-slim. Each container mounts one read-only file and gets private, bounded scratch space. It has no external network, a read-only root filesystem, two CPUs, and 64 PIDs. Worker memory defaults to about 1.3 GiB with no swap. DuckDB has a separate 512 MiB memory limit by default. The local demo starts its worker directly; the hosted pilot sends typed requests to a loopback supervisor, which owns Docker access. Both pilot processes run under one local OS account. A production deployment needs a stronger boundary around Docker and credential storage.

## Local web demo

Install [Pixi](https://pixi.sh) and Docker with Linux containers. Docker Desktop works on Windows with its WSL 2 engine. Then run:

```bash
pixi install --locked -e dev
pixi run -e dev frontend-install
pixi run -e dev fixture-parquet
pixi run -e dev check
pixi run -e dev web-demo
```

`web-demo` starts the FastAPI and Vite development servers together. Open the URL printed by Vite. The default query is `SELECT * FROM data`; Run or Ctrl+Enter stores the result in a worker-local DuckDB temporary table. AG Grid loads 50-row blocks, applies sorting and filtering, and loads picker values from that stored result. The View dropdown shows the same SQL result as a table or as bounded, formatted JSON pages; JSON follows the grid's current sorts and filters. The worker keeps at most two results; each expires after ten idle minutes or when LRU eviction removes it. Results above 100,000 rows need a narrower query. The example fixture has 400 orders and is stored under ignored `data/`.

`pixi run -e dev check` builds the worker image, runs the Python checks, checks frontend lint and formatting, builds the frontend, and runs Vitest. Use `pixi run -e dev frontend-format` to apply frontend formatting. Docker must be running for the demo and the check task. Pixi installs Node.js in its ignored `dev` environment; `frontend/package-lock.json` locks browser dependencies installed under ignored `frontend/node_modules/`. On Windows, stop the dev server before rerunning `frontend-install` so npm can replace its native modules.

`ROWSIDE_DEMO_API_PORT` and `ROWSIDE_DEMO_FRONTEND_PORT` change the local API and Vite ports; they default to 8000 and 5173. `api-web-demo` and `frontend-web-demo` start either server separately if needed.

To use the synthetic Excel workbook in the local demo:

```bash
pixi run -e dev fixture-excel
ROWSIDE_DEMO_FILE=data/example-workbook.xlsx pixi run -e dev web-demo
```

The workbook has two Tables on the Orders sheet, a loose cell block at `B30:D35`, another visible sheet, and a hidden sheet. `ROWSIDE_DEMO_FILE` selects a local file at server startup; requests cannot change that path.

## Local Slack-file test

If `post-example-file-card --format parquet` has posted the synthetic fixture, put a development bot token with `files:read` in ignored `.env`. The download task uses the file ID in `.tools/example-parquet-upload.json` to select that upload. Run:

```bash
pixi run -e dev download-example-slack-file
ROWSIDE_DEMO_USE_SLACK_FILE=1 pixi run -e dev web-demo
```

The download task accepts only the recorded `example-orders.parquet`, enforces a 25 MiB file-size cap, and downloads only from `files.slack.com`; it rejects redirects. It saves a complete Parquet copy under ignored `data/`, which the Docker worker mounts read-only. The browser labels this source **Slack file test** while SQL, sorting, filtering, and paging use it in the local worker. The demo API binds to loopback and does not authenticate Slack viewers or grant access to other Slack files. Use the hosted pilot below for the Work Object path. Stop the demo before refreshing the downloaded copy on Windows.

Open the URL printed by `web-demo` in a browser. Slack's **Preview Parquet** message shortcut belongs to the older Socket Mode demo, which runs separately with `pixi run socket` and posts a synthetic table after confirmation; it does not open the web viewer.

## Slack message demo

The older Slack message prototype renders a fixed example table and schema. It does not read Slack files. `pixi run demo` prints its message payload locally. With `pixi run socket` running, the **Preview Parquet** shortcut asks for confirmation before **Post Demo** shares the example in the message thread. This path will be retired after the real-file Work Object flow works.

To try it in Slack, copy `.env.example` to `.env` and add development bot and app tokens. Keep `.env` local. The listener does not start with `pixi run demo` or the web demo.

The `post-example-file-card` task uploads a synthetic Parquet, CSV, JSON, or Excel fixture as a new channel post, then replies with its Work Object card. Give the bot `files:write` access before running the task.

## Hosted Slack pilot

The hosted pilot requires Docker Desktop, the development Slack app, and an HTTPS origin reachable by Slack and the browser. For a stable development hostname, install [Tailscale](https://tailscale.com/docs/install/windows), enable [Funnel](https://tailscale.com/docs/features/tailscale-funnel/), then expose the API port:

```bash
tailscale funnel --bg 8000
```

Copy the printed `https://...ts.net` origin to `ROWSIDE_PUBLIC_ORIGIN` in your shell or ignored `.env`. Public Funnel DNS can take several minutes to appear. Cloudflare Tunnel is another option for a development HTTPS origin. Start the pilot before setting Slack's Events request URL so Slack can verify the running endpoint:

```bash
pixi install --locked -e dev
pixi run -e dev frontend-install
pixi run -e dev hosted-demo
```

`hosted-demo` builds the frontend and worker image, then starts the public-facing FastAPI service on loopback port 8000 and the private supervisor on loopback port 8010. `ROWSIDE_API_PORT` and `ROWSIDE_SUPERVISOR_PORT` override these defaults; point the tunnel at the chosen API port. The launcher reads `SLACK_BOT_TOKEN`, `SLACK_SIGNING_SECRET`, `SLACK_CLIENT_ID`, `SLACK_CLIENT_SECRET`, and `ROWSIDE_PUBLIC_ORIGIN` from the environment or ignored `.env`. It derives the workspace ID from the bot token unless `ROWSIDE_TEAM_ID` is set. Keep the tunnel and both services running while testing.

Exports default to 32 MiB per file. `ROWSIDE_MAX_EXPORT_MIB` sets the server-side limit. Larger exports may need more worker memory; set `ROWSIDE_WORKER_MEMORY_MIB` for that (default 1332 MiB). `ROWSIDE_DUCKDB_MEMORY_MIB` sets DuckDB's separate limit (default 512 MiB). `ROWSIDE_WORKER_SCRATCH_MIB` sets shared scratch space for DuckDB and Excel writing (default 256 MiB). Parquet and Excel output use a separate size-limited mount. `ROWSIDE_PENDING_EXPORT_MIB` caps the API's prepared download bytes and reserves room for in-flight exports (default 64 MiB; enough for at least one export). `ROWSIDE_EXPORT_TIMEOUT_SECONDS` defaults to 60. Set these values in the environment or ignored `.env` before starting `hosted-demo`. The launcher passes worker settings to the private supervisor.

The `hosted-demo` terminal prints timestamped project logs, including Slack event delivery, Work Object handler outcomes, Slack API error codes, and status codes for the iframe, assets, and session exchange. It does not print event bodies, credentials, file IDs, or launch URLs. Uvicorn access logs stay off because request URLs can contain OAuth codes or viewer tickets. The pilot does not write a log file.

In the [Slack app settings](https://api.slack.com/apps), turn off Socket Mode if it is enabled; this pilot receives events over HTTP. Under Event Subscriptions, set the request URL to `<origin>/slack/events` and subscribe to the `entity_details_requested` bot event. Under OAuth & Permissions, add `<origin>/slack/oauth_redirect` to Redirect URLs, give the bot `chat:write` and `files:read` scopes, and add `files:read` as a user scope. Invite the bot to the test conversation. Under Work Object Previews, enable the File entity type and allowlist the tunnel's exact domain for embeds. Keep Slack's default opaque iframe origin. Reinstall the app after changing scopes. See Slack's [Work Objects embed setup](https://docs.slack.dev/messaging/work-objects-embeds/).

If the public hostname changes, update `ROWSIDE_PUBLIC_ORIGIN`, Slack's Events and OAuth URLs, and the embed allowlist before posting another card.

Generate a fixture, upload it as a new channel post, and reply with a Work Object card. Pass the channel ID the first time; later runs reuse the recorded channel:

```bash
pixi run -e dev post-example-file-card C0123456789 --format parquet --dry-run
pixi run -e dev post-example-file-card C0123456789 --format parquet
pixi run -e dev post-example-file-card --format csv
pixi run -e dev post-example-file-card --format json
pixi run -e dev post-example-file-card --format xlsx
```

Each run posts a new file and card. The task records uploads in ignored `.tools/example-<format>-upload.json` files; `.tools/example-file-card.json` records the latest card stage. If Slack accepts a post but its response is lost, rerunning may create a duplicate. Check the conversation when that happens. If the user has no grant, the first click starts Slack OAuth; click the card again after authorization. The iframe exchanges a short-lived, one-use ticket for an in-memory bearer token. Before downloading the file, the API checks that the user can access it.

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

`src/rowside/data` contains DuckDB query and display logic; `data/excel` owns workbook admission, metadata, and typed imports behind the reader interface. `worker/container` owns Docker launch and child execution; `worker/supervisor` owns the private HTTP client and supervisor service. Shared protocol and failure contracts stay at the worker package root. `hosted` owns the viewer-scoped file and query service. `demo/fixtures`, `demo/web`, and `demo/message` separate synthetic files, the local HTTP app, and the older Slack message handlers. The React viewer groups API, grid, JSON, SQL editor, export, workbook selection, and embed code under `frontend/src`.

`pyproject.toml` defines Python packaging, Pixi environments and tasks, and tool settings. `pixi.lock` pins the resolved dependencies. The default environment contains runtime dependencies; `dev` adds Node.js, Uvicorn, Ruff, mypy, pytest, and ipykernel. The Pixi workspace targets `win-64`, `linux-64`, and `osx-arm64`; the current worker image is built for Linux x86-64.

Python tests live under `tests/`, grouped by the source package responsible for each behavior, including `data/excel`, `worker/container`, and `worker/supervisor`. Frontend tests stay beside their modules. Run the complete checks with `pixi run -e dev check`.
