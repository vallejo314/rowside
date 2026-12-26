# Security Policy

## Supported Versions

Security fixes apply to the current `1.x` release line on `main`.

## Reporting a Vulnerability

Do not open a public GitHub issue for security reports. Report suspected vulnerabilities privately through [GitHub Security Advisories](https://github.com/vallejo314/rowside/security/advisories/new).

Include:

- The affected component, route, or container image tag.
- Reproduction steps or a minimal proof of concept.
- Expected impact (such as privilege escalation, sandbox escape, credential disclosure, or cross-user data access).

You will receive an acknowledgment within 5 business days with a confirmation or follow-up questions.

## Deployment Security Model

Rowside separates Slack ingress, Docker orchestration, and untrusted file or query processing into distinct boundaries:

- Reverse proxy (`caddy`): terminates HTTPS, sends HSTS and `Referrer-Policy: no-referrer`, and omits access logs so OAuth codes and one-time launch tickets are not written to disk.
- Hosted API (`rowside-api`): runs as UID `65532:65532` with a read-only root filesystem, all Linux capabilities dropped, `no-new-privileges`, and no Docker socket access. It verifies per-user Slack `files:read` access and per-resource database grants before forwarding work over loopback `http://127.0.0.1:8010`.
- Worker supervisor (`rowside-supervisor`): binds `127.0.0.1:8010` only (unreachable from Caddy), authenticates calls with a dedicated bearer token, owns `/var/run/docker.sock`, and never receives Slack credentials or the viewer signing key. Keep `/etc/rowside/.env` on the host and mount only `/etc/rowside/db` (`db-resources.json`, `0600` secret files, `0644` public CA bundles) into containers.
- File workers (`rowside-worker`): ephemeral containers with `NetworkMode: none`, read-only root filesystem, `USER 65532:65532`, all capabilities dropped, `no-new-privileges`, disabled Docker logging, 2 CPUs, 64 PIDs, bounded tmpfs mounts, and a single read-only bind-mounted source copy.
- Database workers (`rowside-pg-worker`, `rowside-starrocks-worker`): persistent per-resource containers attached only to an `Internal: true`, IPv6-disabled Docker network (no general internet egress and no access to cloud metadata `169.254.169.254`). Credentials arrive only on stdin at startup and never appear in container env vars or CLI arguments. External `verify_full` databases connect through a per-resource L4 TCP pass-through forwarder pinned to one upstream `host:port`, while the worker performs end-to-end TLS CA, SNI, and hostname verification against the upstream `host`.
- Logging and redaction: Uvicorn runs with `--no-access-log`, viewer state stores never persist query rows or credentials, `HostedPilotConfig` wraps secrets in Pydantic secret types with `hide_input_in_errors=True`, and `load_database_resources` suppresses Pydantic exception chains so raw config values stay out of startup errors.
