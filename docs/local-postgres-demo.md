# Local PostgreSQL demo

The SQL reader connects to a synthetic PostgreSQL database through a constrained query worker. An authorized viewer can choose a resource, browse its granted schema, run a query, inspect Table or JSON results, export CSV, Parquet, or Excel, and save or share a view. The browser keeps the draft and last successful result for each resource when the viewer switches sources.

## Start and inspect the fixture

Run these commands from the Rowside checkout with Docker Desktop running:

```bash
pixi run pg-demo up
pixi run pg-demo status
pixi run pg-demo probe
```

The first command creates ignored admin and reader password files under `.tools/`, starts the dedicated `rowside-pg-demo` Compose project, and checks the reader's grants. PostgreSQL 18.6 seeds 30 customers, 400 orders, and 800 line items in the `demo` schema. The database uses a named volume, has no host-published port, and has a 768 MiB container memory limit. The probe checks that the database is reachable from the isolated network and that external DNS, a public address, and the Docker host's port 8000 are unreachable. Before launch, the supervisor verifies that the worker's network is internal and the demo network has an isolated gateway. The integration test probes those routes through the worker image.

You can rerun `pg-demo up`. It preserves the database volume and reapplies the reader passwords and connection restrictions, including on an existing volume. Run it once after this update to recreate an older demo container with the memory limit; the seeded volume stays intact. PostgreSQL runs files under `/docker-entrypoint-initdb.d` only when the volume is empty. To apply changes to seeded rows or tables, use the reset command below. [PostgreSQL image initialization](https://hub.docker.com/_/postgres).

The Compose file's move to `sql/demo/` keeps the `rowside-pg-demo` project, network, and named volume. A later `pg-demo up` may recreate the container for the new bind path, but it retains the seeded data volume.

## Configure Slack access

For a fresh checkout, grant one pilot user access by supplying the workspace and user IDs from the Rowside Slack app:

```bash
pixi run pg-demo configure --team-id TYOURTEAM --user-id UYOURUSER
```

This creates an ignored `.tools/db-resources.local.json` with a stable `demo-analytics` resource ID and an explicit user allowlist. It refers to the ignored reader password file; it contains no password value. The command refuses to overwrite an existing registry. If you need to add another test user, edit that allowlist deliberately and restart the hosted service so the new configuration is loaded. The tracked [example registry](../config/database-resources.example.json) shows the shape without real credentials. A hosted launch with no registry continues to serve file viewers.

The local PostgreSQL transport exception applies only to the verified isolated demo network. Remote source profiles require verified TLS, an operator-provisioned route on an internal Docker network, and a database-side memory budget. The worker's Docker limit does not constrain the source database.

## Check the reader backend

With the local resource configured and the database running, run the operator smoke test:

```bash
pixi run -e dev pg-reader-demo
```

It builds the separate PostgreSQL worker image, starts a short-lived worker on the demo network, and prints five seeded orders plus the snapshot ID. The database and hosted services keep their current state. The worker receives the reader password through its attached stdin, uses a three-connection pool, and stores complete results locally before returning a connection. Each Run accepts one PostgreSQL SELECT, including read-only CTEs and joins. It rejects write clauses, row locks, multiple statements, unbounded value-building functions, concatenation, and functions outside the small built-in allowlist. PostgreSQL checks cell and row sizes before transferring them. The worker fetches one guarded row at a time. Results are limited to 10,000 rows, 128 columns, 16 MiB of cells, 256 KiB per cell, 2 MiB per row, and a 25-second total Run deadline. A viewer can hold two snapshots; across viewers, the worker holds at most eight snapshots and 64 MiB of measured cell data.

PostgreSQL `numeric(p,s)` results with precision up to 38 remain decimal values. Wider or unconstrained `numeric` results are stored as lossless text because DuckDB cannot represent their full range in one decimal type. The grid sorts these text columns lexically. Cast to a suitable declared precision in SQL for numeric sorting.

Authenticated database sessions can call `GET /api/viewer/database/{resource_id}/catalog` and the `POST /api/viewer/database/query/run`, `/rows`, `/json`, `/values`, and `/export/{format}` routes. The backend rechecks the configured resource grant on every call, including saved-view routes. Results are bound to the viewer session and resource, and exports use one-time download tickets. A saved view does not grant access to its resource.

The disposable integration check exercises the worker, supervisor, and hosted query routes in a uniquely named Compose project, leaving the demo volume untouched:

```bash
pixi run -e dev pg-integration-test
```

## Enable and open the Item card

Generate the app manifest using the configured public origin:

```bash
pixi run -e dev slack-manifest --output .tools/rowside-manifest.json
```

In the installed Rowside app's Slack developer settings, open **Work Object Previews**, enable the feature, select both **File** and **Item**, and save. A previously generated `.tools/rowside/manifest.json` may still list only File; regenerate it before applying a manifest update. Keep the existing embed domain allowlist and `entity_details_requested` event subscription. Slack requires the Item type to be enabled for its embed. [Work Object types](https://docs.slack.dev/messaging/work-objects-implementation/#supported-entity-types), [embed setup](https://docs.slack.dev/messaging/work-objects-embeds/).

With the existing Funnel proxying the app's public origin to local port 8000, restart `hosted-demo` in its existing terminal to load the new frontend and routes. If it is not running, start it on its standard API and supervisor ports:

```bash
pixi run -e dev hosted-demo
```

Preview the synthetic card's destination, then post one card in a channel where the Rowside bot is present:

```bash
pixi run post-example-card db --dry-run
pixi run post-example-card db C123EXAMPLE
```

The dry run can reuse the channel from the last database or example-file card. Each posting command sends a new card and records its timestamp at `.tools/rowside/example-db-card.json`. The public card contains no database endpoint, secret, or SQL. Click the **Rowside SQL Reader** Work Object card in Slack to open its flexpane. If Slack shows only “Open the Rowside SQL Reader for synthetic demo data,” check the installed app's **Item** setting before posting again. The pilot user has opened the Plan 3 reader and shared a view in Slack; a live second-user trial remains open. The launch handler exchanges an authorized click for a one-time ticket; unauthorized users cannot obtain one. Opening the card's app URL in a browser shows a landing page that directs the viewer back to Slack and exposes no data sources. The Slack file viewer retains its file-scoped launch.

## Walk through the reader

Open the Item card in Slack and select **Demo Analytics**. In **Database**, expand `demo` and **Tables**, then select `orders`, `customers`, or `order_items`. Expand a table to see its columns. **Use Query** or a table's right-click **Query...** action inserts a quoted `SELECT ... LIMIT 1000` into the editor. Press **Run** to execute it; the current result stays visible until then. On a wide screen, the header chevrons collapse the pane. In a narrow Slack panel, **Browse Database** opens it.

For a joined and aggregated result, paste this query and press **Run**:

```sql
SELECT c.segment, o.status, count(*) AS orders,
       sum(o.amount_usd)::numeric(38,2) AS total_usd
FROM demo.orders AS o
JOIN demo.customers AS c USING (customer_id)
GROUP BY c.segment, o.status
ORDER BY total_usd DESC
```

Sort a column in **Table**, filter a text column, switch to **JSON**, and prepare a CSV, Parquet, or Excel export. Copy the one-use export link into a browser tab before it expires. To check the error path, run `DELETE FROM demo.orders`; the editor reports the rejected statement and keeps the previous result. A source outage and an expired result have distinct errors. After the source returns, **Run** can create a new snapshot.

Enter a **View Name** and choose **Save View** to save a successful query. Editing the draft does not change saved SQL; another successful Run is required. Selecting a saved view runs it against current rows with its saved filters, sorts, layout, and Table or JSON mode. Open the Item card from a Slack message thread to enable **Share View**. Sharing posts a new Item reply with the view name and a reference ID. Its public metadata contains no SQL, credentials, or result rows. Recipients need a current Demo Analytics grant. They can update a shared view, copy it to a private view, or delete it. An old card for a deleted view reports that the view was deleted.

The operator controls the hosted process and Funnel. Automated checks do not post cards, restart services, or run a live multi-user Slack trial. After restarting `hosted-demo`, check the embedded panel with the pilot user.

## Run local checks

`pixi run -e dev check` runs Python and frontend tests, lint, type checking, builds, and the disposable PostgreSQL integration check. Frontend tests use deterministic API responses for source switching and shared-view restoration. Database-state and card tests use synthetic identities. To rerun only the disposable PostgreSQL check, use `pixi run -e dev pg-integration-test`. It creates and removes a uniquely named Compose project, leaving `rowside-pg-demo` and its volume untouched.

## Stop or reset

```bash
pixi run pg-demo check
pixi run pg-demo stop
pixi run pg-demo reset
```

`pg-demo check` verifies the container memory limit, fixture counts, absence of added functions and extensions, and denial of access to other databases, INSERT, CREATE, and protected catalog reads using the reader login over password-authenticated TCP. On a database created before the connection or memory restrictions were added, run `pg-demo up` once before this check; it updates the grants and container limits without resetting data. Stop retains the named database volume. Reset explicitly removes only the `rowside-pg-demo` project's synthetic volume and recreates the seeded database. Reset does not stop or retarget the hosted app or Funnel.
