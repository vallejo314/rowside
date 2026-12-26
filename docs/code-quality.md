# Code quality reports

For `complexity`, install the Pixi dev environment and frontend packages:

```bash
pixi install --locked -e dev
pixi run -e dev npm --prefix frontend ci
```

This report does not need Docker or `setup-demo`.

For `coverage`, follow the [local demo setup](../README.md#local-development--testing) with Docker available. `setup-demo` builds the worker images and installs Chromium.

Run either report alongside `pixi run -e dev check`:

```bash
pixi run -e dev coverage
pixi run -e dev complexity
```

`complexity` runs the installed linters without tests. `coverage` runs the general Python suite and both frontend projects, including Chromium. Reports go under ignored `.tools/quality/`. A failed command can leave files from an earlier successful run, so check its result before using the reports.

## Coverage

| Report | Location |
| --- | --- |
| Python HTML | `.tools/quality/python/index.html` |
| Python JSON | `.tools/quality/python/coverage.json` |
| Frontend HTML | `.tools/quality/frontend/index.html` |
| Frontend JSON summary | `.tools/quality/frontend/coverage-summary.json` |

Python coverage measures statements and branches in `src/rowside`, `scripts`, and `sql` that run in the host test process. The report includes source files that tests did not execute. It does not measure code running inside Docker workers or other child processes, so a worker module can show low coverage even when container integration tests exercise it. The PostgreSQL and StarRocks integration tasks remain part of `check` and are disabled during this measurement.

Frontend coverage combines the unit and Chromium projects. Its source patterns include unexecuted TypeScript and TSX files and exclude tests and test factories. Keep the V8 provider at the same version as Vitest when updating dependencies.

There is no minimum coverage percentage. Use missing branches to find behavior worth testing, including failures and cleanup. Passing tests and high coverage do not show whether assertions protect the intended behavior.

After a successful measurement, use `pixi run -e dev python -m coverage html` to regenerate the Python HTML report from its coverage data without rerunning tests.

The configuration lives in `pyproject.toml` and `frontend/vitest.config.ts`. See the [coverage.py branch guide](https://coverage.readthedocs.io/en/latest/branch.html) and [Vitest coverage guide](https://vitest.dev/guide/coverage.html) for report details.

## Complexity

| Report | Scope and reporting threshold |
| --- | --- |
| `.tools/quality/python-complexity.json` | Ruff `C901` over 10, covering Python source, tests, scripts, and SQL setup code |
| `.tools/quality/frontend-complexity.json` | ESLint `complexity` over 15, covering `frontend/src`, including tests |

These thresholds identify code to inspect. The Python report runs normal lint first, and the frontend report keeps the existing ESLint rules. Ordinary lint errors, tool failures, or invalid configuration fail the report command. Complexity findings remain advisory and are not added to the normal check gate.

Inspect flagged functions with their callers and tests. Route factories can accumulate complexity from nested handlers, and rendering functions naturally contain conditional choices. A useful change makes ownership, control flow, or a future edit easier to understand. Moving branches between helpers solely to lower a score does not demonstrate that improvement.
