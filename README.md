# Slack Parquet Viewer

Preview Parquet files in the Slack conversations where people share them.

The Slack message prototype displays a fixed example table and schema. It does not read Slack files. `pixi run demo` prints the Slack message payload locally. With `pixi run socket` running, the **Preview Parquet** shortcut asks for confirmation before **Post demo** shares the example in the message thread. People in the conversation can see the post.

CSV support is planned after the Parquet preview works with real files.

The local web viewer in `frontend/` displays 400 generated orders from a Parquet fixture. AG Grid Community's Infinite Row Model loads rows as you scroll and supports sorting, string filters, and light and dark themes. A demo-only FastAPI app uses DuckDB to apply sorts and string filters before returning row blocks. The SQL editor runs queries against the generated fixture. The viewer does not read Slack files, and the Work Object embed is not implemented yet.

`ui` contains shared Slack rendering and source-context types. `demo` owns the example data, fixture writer, confirmation modal, posting handlers, local Socket Mode entry point, and HTTP app in `demo/server.py`.

Install [Pixi](https://pixi.sh), then run:

```bash
pixi install --locked -e dev
pixi run -e dev frontend-install
pixi run -e dev check
pixi run demo
```

Generate the ignored Parquet fixture, then run the API and frontend in separate terminals:

```bash
pixi run -e dev fixture-parquet
pixi run -e dev api-web-demo
```

```bash
pixi run -e dev frontend-web-demo
```

Open the local URL printed by Vite, which proxies `/api` to the demo app. `pixi run -e dev check` runs the Python checks, frontend build, and Vitest suite. Node.js is installed in the ignored Pixi `dev` environment; frontend packages are locked separately in `frontend/package-lock.json` and installed to the ignored `frontend/node_modules/` directory.
On Windows, stop the dev server before rerunning `frontend-install` so npm can replace its native modules.

To post the synthetic fixture in a development channel, set `SLACK_BOT_TOKEN` for a bot with `files:write` access and pass the encoded channel ID:

```bash
pixi run -e dev post-example-parquet C0123456789 --dry-run
pixi run -e dev post-example-parquet C0123456789
```

The upload task records the file ID in ignored `.tools/example-parquet-upload.json` and refuses a repeat post while that record exists.

To test in Slack, copy `.env.example` to `.env`, add the development app's bot and app tokens, then run `pixi run socket`. Choose **Preview Parquet** on a message. The listener does not start with `pixi run demo` or `pixi run -e dev check`.

`pyproject.toml` contains the package, environment, task, and tool configuration. The default environment contains the application and its runtime dependencies. The `dev` environment adds Node.js, Uvicorn, Ruff, mypy, pytest, and ipykernel. Both environments share dependency versions through one solve group, with resolved dependencies in `pixi.lock`.

The Pixi environment targets Windows (`win-64`), x86-64 Ubuntu (`linux-64`), and Apple silicon macOS (`osx-arm64`). Keep `.env` local; never commit it.

Use Google-style Python docstrings. Describe behavior and constraints; add `Args:`, `Returns:`, or `Raises:` when useful.
