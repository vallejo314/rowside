# Slack Parquet Viewer

Preview Parquet files in the Slack conversations where people share them.

The Slack message prototype displays a fixed example table and schema. It does not read Slack files yet. `pixi run demo` prints the Slack message payload locally. With `pixi run socket` running, the **Preview Parquet** message shortcut asks for confirmation before **Post demo** shares that example in the message's thread. People in the conversation can see the post.

CSV support is planned after the Parquet preview works with real files.

The local web viewer in `frontend/` displays 400 generated orders with AG Grid Community's Infinite Row Model. It supports loading rows on scroll, sorting, string filters, and light/dark themes. FastAPI, DuckDB execution, and the Slack Work Object embed are planned; the web viewer currently uses example data. Freeform SQL input follows the first real-file release.

`ui` contains shared Slack rendering and source-context types. `demo` owns the example data, confirmation modal, posting handlers, and local Socket Mode entry point.

Install [Pixi](https://pixi.sh), then run:

```bash
pixi install --locked -e dev
pixi run -e dev frontend-install
pixi run -e dev check
pixi run demo
```

Run the local web viewer:

```bash
pixi run -e dev frontend-web-demo
```

Open the local URL printed by Vite. `pixi run -e dev check` runs the Python checks, frontend build, and Vitest suite. Node.js is installed in the ignored Pixi `dev` environment; frontend packages are locked separately in `frontend/package-lock.json` and installed to the ignored `frontend/node_modules/` directory.
On Windows, stop the dev server before rerunning `frontend-install` so npm can replace its native modules.

To test in Slack, copy `.env.example` to `.env`, add the development app's bot and app tokens, then run `pixi run socket`. Choose **Preview Parquet** on a message. The listener does not start with `pixi run demo` or `pixi run -e dev check`.

`pyproject.toml` contains the package, environment, task, and tool configuration. The default environment contains the application and its runtime dependencies. The `dev` environment adds Node.js, Ruff, mypy, pytest, and ipykernel. Both environments share dependency versions through one solve group, with resolved dependencies in `pixi.lock`.

The Pixi environment targets Windows (`win-64`), x86-64 Ubuntu (`linux-64`), and Apple silicon macOS (`osx-arm64`). Keep `.env` local; never commit it.

Use Google-style Python docstrings. Describe behavior and constraints; add `Args:`, `Returns:`, or `Raises:` when useful.
