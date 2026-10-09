# Slack Parquet Viewer

Preview Parquet files in the Slack conversations where people share them.

The prototype displays a fixed example table and schema. It does not read Slack files yet. `pixi run demo` prints the Slack message payload locally. With `pixi run socket` running, the **Preview Parquet** message shortcut asks for confirmation before **Post demo** shares that example in the message's thread. People in the conversation can see the post.

CSV support is planned after the Parquet preview works with real files.

The planned viewer uses AG Grid Community inside Slack's Work Object side panel. FastAPI will serve the viewer and row blocks, with DuckDB ordering the complete query result before each block is fetched. Full-result sorting and automatic loading on scroll are required for the first real-file release. Freeform SQL input is planned as a later addition. The current example-data demo does not implement this viewer or query backend.

`ui` contains shared Slack rendering and source-context types. `demo` owns the example data, confirmation modal, posting handlers, and local Socket Mode entry point.

Install [Pixi](https://pixi.sh), then run:

```bash
pixi install --locked -e dev
pixi run -e dev check
pixi run demo
```

To test in Slack, copy `.env.example` to `.env`, add the development app's bot and app tokens, then run `pixi run socket`. Choose **Preview Parquet** on a message. The listener does not start with `pixi run demo` or `pixi run -e dev check`.

`pyproject.toml` contains the package, environment, task, and tool configuration. The default environment contains the application and its runtime dependencies. The `dev` environment adds Ruff, mypy, pytest, and ipykernel. Both environments share dependency versions through one solve group, with resolved dependencies in `pixi.lock`.

The Pixi environment targets Windows (`win-64`), x86-64 Ubuntu (`linux-64`), and Apple silicon macOS (`osx-arm64`). Keep `.env` local; never commit it.

Use Google-style Python docstrings. Describe behavior and constraints; add `Args:`, `Returns:`, or `Raises:` when useful.
