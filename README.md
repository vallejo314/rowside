# Slack Parquet Viewer

This repository contains a local prototype of a viewer for tabular files shared in Slack. Its web demo runs SQL against a generated Parquet file using CodeMirror, AG Grid Community, FastAPI, and DuckDB. FastAPI starts a reusable Docker worker for the local fixture. The prototype does not yet access Slack files or provide the Work Object entry point.

The worker image uses the locked Pixi environment and Debian trixie-slim. Each local-demo container gets one read-only Parquet file, private bounded scratch, no external network, a read-only root filesystem, 1 GiB of memory with no swap, two CPUs, and 64 PIDs. DuckDB has a separate 512 MiB memory limit. The fixture-only demo uses aiodocker to create, attach to, and remove its worker container on the fixture host. A hosted API will need a separate worker supervisor.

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

## Slack message demo

The older Slack message prototype renders a fixed example table and schema. It does not read Slack files. `pixi run demo` prints its message payload locally. With `pixi run socket` running, the **Preview Parquet** shortcut asks for confirmation before **Post demo** shares the example in the message thread. This path will be retired after the real-file Work Object flow works.

To try it in Slack, copy `.env.example` to `.env` and add development bot and app tokens. Keep `.env` local. The listener does not start with `pixi run demo` or the web demo.

To upload the synthetic Parquet fixture to a development channel, give the bot `files:write` access and pass the encoded channel ID:

```bash
pixi run -e dev post-example-parquet C0123456789 --dry-run
pixi run -e dev post-example-parquet C0123456789
```

The task records the Slack file ID in ignored `.tools/example-parquet-upload.json` and refuses a repeat post while that record exists.

## Project layout

`src/slack_parquet_viewer/data` contains DuckDB query and display logic. `worker` contains the typed row protocol, Docker launch and session code. `demo` owns the fixture, local HTTP app, and older Slack message handlers. `frontend` contains the React viewer.

`pyproject.toml` defines Python packaging, Pixi environments and tasks, and tool settings. `pixi.lock` pins the resolved dependencies. The default environment contains runtime dependencies; `dev` adds Node.js, Uvicorn, Ruff, mypy, pytest, and ipykernel. The Pixi workspace targets `win-64`, `linux-64`, and `osx-arm64`; the current worker image is built for Linux x86-64.
