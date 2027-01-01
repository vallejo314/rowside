# Changelog

All notable changes to Rowside are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.0.2] - 2026-12-31

### Fixed

- Clear the `"This shared view was deleted."` notice synchronously when the user reruns a query in both the file viewer and database reader.

## [1.0.1] - 2026-12-27

### Fixed

- Cap worker `NanoCpus` at `min(2 CPUs, host CPU count)` in `rowside.worker.container.runtime` so file and database workers start cleanly on 1-vCPU hosts such as DigitalOcean `s-1vcpu-2gb`.
- Set `/var/lib/rowside/demo-pg` ownership to `999:999` (`postgres` UID/GID in `postgres:18.6`) in the DigitalOcean module `cloud-init` template and `docs/deployment.md`.

## [1.0.0] - 2026-12-25

### Added

- Slack Work Object viewer for Parquet, headered CSV, JSON/JSONL, and Excel (`.xlsx`) files with per-user Slack OAuth `files:read` authorization and one-time launch ticket exchange.
- Read-only SQL reader for provisioned PostgreSQL and StarRocks databases with per-user grants, catalog browsing, fair per-viewer queuing, request cancellation, and DuckDB result snapshots.
- Private and shared saved views with thread-card publishing, Table and JSON result modes, column filters/sorting, Parquet/CSV/Excel exports, mobile layout support, and reading-position recovery.
- Constrained Docker workers (`rowside-worker`, `rowside-pg-worker`, `rowside-starrocks-worker`) with read-only root filesystems, dropped capabilities, `no-new-privileges`, `NetworkMode: none` for file workers, and `Internal: true` IPv6-disabled networks for database workers.
- Support for custom `ca_cert_file` mounts and `connect_host` / `connect_port` overrides so `verify_full` external PostgreSQL and StarRocks sources connect through pinned internal L4 TCP forwarders while keeping end-to-end TLS CA, SNI, and hostname verification.
- Unauthenticated `GET /healthz` endpoints on both the hosted API and supervisor plus a static dark-mode `GET /` landing page.
- Packaged `rowside` operator CLI (`rowside doctor` with `--check-db` and POSIX secret/CA permission checks, `rowside slack-manifest`, `rowside post-card`, and `rowside generate-demo-files`).
- Production `Dockerfile.api`, `Dockerfile.supervisor`, manual Docker Compose + Caddy deployment bundle (`deploy/`), reusable DigitalOcean OpenTofu/Terraform module (`deploy/terraform/digitalocean/`), and deployment guide (`docs/deployment.md`).
- GitHub Actions CI (`ci.yml`) and GHCR release image publishing (`release.yml`) workflows.
