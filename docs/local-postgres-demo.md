# Local PostgreSQL demo

The SQL reader's first stage provisions a synthetic PostgreSQL database and posts a Slack Item card. Its placeholder screen lists available database resources; it does not run SQL. The local database setup lives under `sql/demo/`; the query worker and full reader UI belong to later stages.

## Start and inspect the fixture

Run these commands from the Rowside checkout with Docker Desktop running:

```bash
pixi run pg-demo up
pixi run pg-demo status
pixi run pg-demo probe
```

The first command creates ignored local admin and reader passwords under `.tools/`, starts the dedicated `rowside-pg-demo` Compose project, and checks the reader's grants. PostgreSQL 18.6 seeds 30 customers, 400 orders, and 800 line items in the `demo` schema. The database has a named volume and no host-published port. The probe confirms the database is reachable from the isolated network and checks that external DNS, a public address, and the Docker host's port 8000 are unreachable from a disposable container on that network. The real DB worker will repeat these network checks when it is added.

`pg-demo up` is safe to rerun. It keeps the database volume and reapplies the reader passwords and connection restrictions, including on an existing volume. PostgreSQL runs files under `/docker-entrypoint-initdb.d` only when the volume is empty, so changes to seeded rows or tables still require the explicit reset command below. [PostgreSQL image initialization](https://hub.docker.com/_/postgres).

The Compose file's move to `sql/demo/` keeps the `rowside-pg-demo` project, network, and named volume. A later `pg-demo up` may recreate the container for the new bind path, but it retains the seeded data volume.

## Configure Slack access

For a fresh checkout, grant one pilot user access by supplying the workspace and user IDs from the Rowside Slack app:

```bash
pixi run pg-demo configure --team-id TYOURTEAM --user-id UYOURUSER
```

This creates an ignored `.tools/db-resources.local.json` with a stable `demo-analytics` resource ID and an explicit user allowlist. It refers to the ignored reader password file; it contains no password value. The command refuses to overwrite an existing registry. If you need to add another test user, edit that allowlist deliberately and restart the hosted service so the new configuration is loaded. The tracked [example registry](../config/database-resources.example.json) shows the shape without real credentials. A hosted launch with no registry continues to serve file viewers.

The local PostgreSQL transport exception applies only to the verified isolated demo network. Remote source profiles require verified TLS and an operator-provisioned route; this stage does not create one.

## Enable and open the Item card

Generate the app manifest using the configured public origin:

```bash
pixi run -e dev slack-manifest --output .tools/rowside-manifest.json
```

In the installed Rowside app's Slack developer settings, open **Work Object Previews**, enable the feature, select both **File** and **Item**, and save. A previously generated `.tools/rowside/manifest.json` may still list only File; regenerate it before applying a manifest update. Keep the existing embed domain allowlist and `entity_details_requested` event subscription. Slack requires the Item type to be enabled for its embed. [Work Object types](https://docs.slack.dev/messaging/work-objects-implementation/#supported-entity-types), [embed setup](https://docs.slack.dev/messaging/work-objects-embeds/).

With the existing Funnel proxying the app's public origin to local port 8000, run the hosted demo on its standard API and supervisor ports if it is not already running:

```bash
pixi run -e dev hosted-demo
```

Preview the synthetic card's destination, then post one card in a channel where the Rowside bot is present:

```bash
pixi run post-example-card db --dry-run
pixi run post-example-card db C123EXAMPLE
```

The dry run can reuse the channel from the last database or example-file card. Each posting command sends a new card and records its timestamp at `.tools/rowside/example-db-card.json`. The public card contains no database endpoint, secret, or SQL. Click the **Rowside SQL Reader** Work Object card in Slack to open its flexpane. If Slack shows only “Open the Rowside SQL Reader for synthetic demo data,” that is fallback text, not the card; check the installed app's **Item** setting before posting again. An authorized pilot click has opened the Item flexpane and displayed Demo Analytics. The launch handler exchanges each authorized click for a one-time ticket; an unauthorized user cannot obtain one. Opening the card's app URL in a browser shows a landing page directing the viewer back to Slack; it does not expose data sources. The Slack file viewer uses its original file-scoped launch and does not rely on this Item card.

## Stop or reset

```bash
pixi run pg-demo check
pixi run pg-demo stop
pixi run pg-demo reset
```

`pg-demo check` verifies fixture counts, absence of added functions and extensions, and denial of access to other databases, INSERT, CREATE, and protected catalog reads using the reader login over password-authenticated TCP. On a database created before the connection restriction was added, run `pg-demo up` once before this check; it updates the grants without resetting data. Stop retains the named database volume. Reset explicitly removes only the `rowside-pg-demo` project's synthetic volume and recreates the seeded database. Reset does not stop or retarget the hosted app or Funnel.
