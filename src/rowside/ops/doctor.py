"""Operator preflight diagnostics for hosted Rowside deployments.

Checks environment variables, POSIX secret and CA permissions, Slack bot auth,
supervisor `/healthz`, local Docker worker images, and database resource
registries. Supports optional read-only `--check-db` probes through the
supervisor without printing credentials or query data.
"""

import argparse
import asyncio
import json
import os
import re
import ssl
import stat
from collections.abc import Awaitable, Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

import aiodocker
import aiohttp
import httpx2
from aiodocker.exceptions import DockerError
from pydantic import BaseModel, ConfigDict, ValidationError
from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError

from rowside.domain.db_query import DatabaseCatalog
from rowside.domain.db_resource import DatabaseResource, DatabaseResourceRegistry, load_database_resources
from rowside.domain.export import DEFAULT_PENDING_EXPORT_MIB
from rowside.domain.worker_limits import worker_limits_from_env
from rowside.hosted.db_client import DatabaseSupervisorClient
from rowside.runtime_environment import load_environment
from rowside.slack.embed_policy import validate_viewer_origin
from rowside.worker.container.runtime import (
    DEFAULT_PG_WORKER_IMAGE,
    DEFAULT_STARROCKS_WORKER_IMAGE,
    DEFAULT_WORKER_IMAGE,
    WORKER_UID,
)
from rowside.worker.db_protocol import DatabaseWorkerRequest
from rowside.worker.errors import WorkerProcessError, WorkerTimeoutError
from rowside.worker.supervisor.transport import require_supervisor_token, require_supervisor_url

type CheckStatus = Literal["pass", "warn", "fail", "skip"]
type SlackClientFactory = Callable[..., Any]
type HealthProbe = Callable[[str], tuple[int, bytes]]
type ImageInspector = Callable[[Sequence[str]], tuple[tuple[str, ...], str | None]]
type DatabaseProbe = Callable[[DatabaseResource, str, str], Awaitable[DoctorCheck]]

_REQUIRED_SLACK_KEYS = ("SLACK_BOT_TOKEN", "SLACK_SIGNING_SECRET", "SLACK_CLIENT_ID", "SLACK_CLIENT_SECRET")
_TEAM_ID_PATTERN = re.compile(r"^T[A-Z0-9]+$")
_HEALTH_TIMEOUT_SECONDS = 3.0
_MAX_HEALTH_BODY_BYTES = 4096
_POSIX_GROUP_OTHER_MASK = stat.S_IRWXG | stat.S_IRWXO


class DoctorCheck(BaseModel):
    """Record one redacted preflight diagnostic result."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    status: CheckStatus
    summary: str


class DoctorReport(BaseModel):
    """Aggregate all preflight check results for text or JSON reporting."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    checks: tuple[DoctorCheck, ...]

    @property
    def ok(self) -> bool:
        """Return `True` when no check has status `"fail"` (warnings and skips still pass)."""
        return all(check.status != "fail" for check in self.checks)

    def format_text(self) -> str:
        """Render aligned `[PASS]` / `[WARN]` / `[FAIL]` / `[SKIP]` lines ending with `Overall: PASS|FAIL`."""
        lines = [f"[{check.status.upper():4}] {check.name}: {check.summary}" for check in self.checks]
        lines.append("Overall: PASS" if self.ok else "Overall: FAIL")
        return "\n".join(lines)


def run_doctor(
    *,
    root: Path,
    env_file: Path | None = None,
    check_db: bool = False,
    skip_slack: bool = False,
    skip_supervisor: bool = False,
    skip_docker: bool = False,
    posix_permissions: bool | None = None,
    slack_client_factory: SlackClientFactory = WebClient,
    health_probe: HealthProbe | None = None,
    image_inspector: ImageInspector | None = None,
    db_probe: DatabaseProbe | None = None,
) -> DoctorReport:
    """Run all enabled operator preflight checks and return a `DoctorReport`.

    Short-circuits with a single failing `environment` check if
    `load_environment` raises `ValueError`. Passes `ROWSIDE_TEAM_ID` (or the
    workspace ID returned by `check_slack_auth` when enabled) as
    `expected_team_id` to `check_database_resources`. When `check_db=True` and
    `db_resources` fails, records `db_connectivity` as `skip` instead of
    probing.
    """
    try:
        env = load_environment(root, env_file)
    except ValueError as error:
        return DoctorReport(checks=(DoctorCheck(name="environment", status="fail", summary=str(error)),))

    checks: list[DoctorCheck] = [
        check_environment(env),
        check_env_permissions(root, env_file, posix_permissions=posix_permissions),
    ]
    confirmed_team_id = env.get("ROWSIDE_TEAM_ID") if _valid_team_id(env.get("ROWSIDE_TEAM_ID")) else None
    if skip_slack:
        checks.append(DoctorCheck(name="slack_auth", status="skip", summary="Skipped (--skip-slack)"))
    else:
        slack_check, slack_team_id = check_slack_auth(env, client_factory=slack_client_factory)
        checks.append(slack_check)
        if confirmed_team_id is None:
            confirmed_team_id = slack_team_id

    if skip_supervisor:
        checks.append(DoctorCheck(name="supervisor_health", status="skip", summary="Skipped (--skip-supervisor)"))
    else:
        checks.append(check_supervisor_health(env, probe=health_probe))

    db_check, resources = check_database_resources(
        root, env, expected_team_id=confirmed_team_id, posix_permissions=posix_permissions
    )
    checks.append(db_check)

    if skip_docker:
        checks.append(DoctorCheck(name="docker_images", status="skip", summary="Skipped (--skip-docker)"))
    else:
        checks.append(check_docker_images(env, resources, inspector=image_inspector))

    if check_db:
        if db_check.status == "fail":
            checks.append(
                DoctorCheck(
                    name="db_connectivity",
                    status="skip",
                    summary="Skipped because db_resources validation failed",
                )
            )
        else:
            checks.extend(check_database_connectivity(env, resources, probe=db_probe))

    return DoctorReport(checks=tuple(checks))


def check_environment(env: Mapping[str, str]) -> DoctorCheck:
    """Validate required hosted Slack, origin, supervisor, and worker-limit settings without leaking values."""
    issues, normalized_origin = _collect_environment_issues(env)
    if issues:
        return DoctorCheck(name="environment", status="fail", summary="; ".join(issues))
    return DoctorCheck(name="environment", status="pass", summary=f"Valid settings for origin {normalized_origin}")


def check_env_permissions(root: Path, env_file: Path | None, *, posix_permissions: bool | None = None) -> DoctorCheck:
    """Verify the active `.env` file is not a symlink and restricts group/other bits on POSIX.

    Fails on any platform if the file is a symlink. Returns `skip` when no
    `.env` file exists on disk or when POSIX checks are disabled on the host
    (unless `posix_permissions=True`).
    """
    raw_path = root / env_file.expanduser() if env_file is not None else (root / ".env")
    if raw_path.is_symlink():
        return DoctorCheck(name="env_permissions", status="fail", summary=f"{raw_path.name} cannot be a symlink")
    if not raw_path.is_file():
        return DoctorCheck(name="env_permissions", status="skip", summary="No .env file on disk (using process env)")
    if not _use_posix(posix_permissions):
        return DoctorCheck(
            name="env_permissions", status="skip", summary="POSIX mode-bit checks are skipped on this platform"
        )
    path = raw_path.resolve()
    mode = stat.S_IMODE(path.stat().st_mode)
    if mode & _POSIX_GROUP_OTHER_MASK:
        return DoctorCheck(
            name="env_permissions",
            status="fail",
            summary=f"{path.name} permissions {oct(mode)} allow group/other access; expected 0600",
        )
    return DoctorCheck(name="env_permissions", status="pass", summary=f"{path.name} mode {oct(mode)} is restricted")


def check_slack_auth(
    env: Mapping[str, str], *, client_factory: SlackClientFactory = WebClient
) -> tuple[DoctorCheck, str | None]:
    """Run Slack `auth.test` and verify the bot workspace matches `ROWSIDE_TEAM_ID` when set.

    Returns `(check, team_id)`, where `team_id` is the validated workspace ID
    from `auth.test` (even when it fails to match `ROWSIDE_TEAM_ID`), or `None`
    if the token is invalid or the API call fails.
    """
    bot_token = env.get("SLACK_BOT_TOKEN") or ""
    if not bot_token.startswith("xoxb-"):
        return (
            DoctorCheck(name="slack_auth", status="fail", summary="SLACK_BOT_TOKEN is missing or not an xoxb- token"),
            None,
        )
    try:
        response = client_factory(token=bot_token).auth_test()
    except SlackApiError as error:
        code = error.response.get("error", "unknown_error")
        return DoctorCheck(name="slack_auth", status="fail", summary=f"Slack auth.test failed: {code}"), None
    except Exception:
        return DoctorCheck(name="slack_auth", status="fail", summary="Could not reach Slack auth.test"), None
    team_id = response.get("team_id")
    if not isinstance(team_id, str) or not _valid_team_id(team_id):
        return DoctorCheck(name="slack_auth", status="fail", summary="Slack auth.test returned no valid team_id"), None
    configured_team_id = env.get("ROWSIDE_TEAM_ID")
    if configured_team_id and configured_team_id != team_id:
        return (
            DoctorCheck(
                name="slack_auth",
                status="fail",
                summary=f"ROWSIDE_TEAM_ID ({configured_team_id}) does not match bot workspace ({team_id})",
            ),
            team_id,
        )
    return DoctorCheck(
        name="slack_auth", status="pass", summary=f"Authenticated for Slack workspace {team_id}"
    ), team_id


def check_supervisor_health(env: Mapping[str, str], *, probe: HealthProbe | None = None) -> DoctorCheck:
    """Probe the configured loopback supervisor's unauthenticated `GET /healthz` endpoint.

    Validates `ROWSIDE_SUPERVISOR_URL` via `require_supervisor_url` and
    requires HTTP 200 with exact JSON body `{"status": "ok"}`. The default
    probe disables env proxies and redirects with a 3s timeout and 4096-byte
    body cap.
    """
    url = env.get("ROWSIDE_SUPERVISOR_URL") or ""
    if not url:
        return DoctorCheck(name="supervisor_health", status="fail", summary="ROWSIDE_SUPERVISOR_URL is unset")
    try:
        require_supervisor_url(url)
    except ValueError as error:
        return DoctorCheck(name="supervisor_health", status="fail", summary=str(error))
    health_url = url.rstrip("/") + "/healthz"
    run_probe = probe if probe is not None else _http_health_probe
    try:
        status_code, body = run_probe(health_url)
    except (httpx2.RequestError, OSError):
        return DoctorCheck(name="supervisor_health", status="fail", summary=f"Could not reach {health_url}")
    except ValueError as error:
        return DoctorCheck(name="supervisor_health", status="fail", summary=str(error))
    if status_code != 200:
        return DoctorCheck(name="supervisor_health", status="fail", summary=f"{health_url} returned HTTP {status_code}")
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return DoctorCheck(name="supervisor_health", status="fail", summary=f"{health_url} returned invalid JSON")
    if payload != {"status": "ok"}:
        return DoctorCheck(name="supervisor_health", status="fail", summary=f"{health_url} returned unexpected body")
    return DoctorCheck(name="supervisor_health", status="pass", summary=f"{health_url} healthy")


def check_database_resources(
    root: Path,
    env: Mapping[str, str],
    *,
    expected_team_id: str | None = None,
    posix_permissions: bool | None = None,
) -> tuple[DoctorCheck, DatabaseResourceRegistry]:
    """Validate `ROWSIDE_DB_RESOURCES_FILE`, its reader secret files, and optional CA PEM files.

    Skips with an empty `DatabaseResourceRegistry` when
    `ROWSIDE_DB_RESOURCES_FILE` is unset. Verifies every secret file is
    readable non-empty UTF-8 and every `ca_cert_file` parses as PEM. On POSIX
    hosts (or when `posix_permissions=True`), also rejects group/other bits on
    secret files and requires `ca_cert_file` to be readable by `WORKER_UID`
    (`65532`). Returns the loaded registry even if secret or CA file checks
    fail, or an empty registry if loading the registry file fails.
    """
    configured = env.get("ROWSIDE_DB_RESOURCES_FILE")
    if not configured:
        return (
            DoctorCheck(name="db_resources", status="skip", summary="No database resource registry configured"),
            DatabaseResourceRegistry(),
        )
    try:
        registry = load_database_resources(root, Path(configured), expected_team_id=expected_team_id)
    except ValueError as error:
        return DoctorCheck(name="db_resources", status="fail", summary=str(error)), DatabaseResourceRegistry()

    use_posix = _use_posix(posix_permissions)
    issues = _collect_db_file_issues(root, registry, use_posix=use_posix)
    if issues:
        return DoctorCheck(name="db_resources", status="fail", summary="; ".join(issues)), registry
    ids = ", ".join(resource.id for resource in registry.resources) or "none"
    return (
        DoctorCheck(
            name="db_resources",
            status="pass",
            summary=f"Validated {len(registry.resources)} database resource(s): {ids}",
        ),
        registry,
    )


def check_docker_images(
    env: Mapping[str, str],
    resources: DatabaseResourceRegistry,
    *,
    inspector: ImageInspector | None = None,
) -> DoctorCheck:
    """Verify required local Docker worker images exist for configured workloads.

    Always checks the base file-worker image and adds the PostgreSQL or
    StarRocks worker image when matching resources are configured. The default
    `inspector` uses `asyncio.run` and must be called outside a running event
    loop.
    """
    required = _required_worker_images(env, resources)
    inspect_fn = inspector if inspector is not None else _inspect_docker_images_sync
    missing, error = inspect_fn(required)
    if error is not None:
        return DoctorCheck(name="docker_images", status="fail", summary=error)
    if missing:
        return DoctorCheck(
            name="docker_images",
            status="fail",
            summary=f"Missing Docker worker image(s): {', '.join(missing)}",
        )
    return DoctorCheck(
        name="docker_images",
        status="pass",
        summary=f"Present: {', '.join(required)}",
    )


def check_database_connectivity(
    env: Mapping[str, str],
    resources: DatabaseResourceRegistry,
    *,
    probe: DatabaseProbe | None = None,
) -> tuple[DoctorCheck, ...]:
    """Run sequential read-only metadata probes for each configured database resource via the supervisor.

    Returns one `skip` check when `resources` is empty, one `fail` check if
    `ROWSIDE_SUPERVISOR_URL` or `ROWSIDE_SUPERVISOR_API_TOKEN` is invalid, or
    one `db_connectivity:<resource_id>` check per resource. Executes via
    `asyncio.run` and must be called outside a running event loop.
    """
    if not resources.resources:
        return (DoctorCheck(name="db_connectivity", status="skip", summary="No database resources configured"),)
    url = env.get("ROWSIDE_SUPERVISOR_URL") or ""
    token = env.get("ROWSIDE_SUPERVISOR_API_TOKEN") or ""
    try:
        require_supervisor_url(url)
        require_supervisor_token(token)
    except ValueError as error:
        return (DoctorCheck(name="db_connectivity", status="fail", summary=str(error)),)
    run_probe = probe if probe is not None else _probe_database_via_supervisor
    return asyncio.run(_run_db_probes(resources.resources, url, token, run_probe))


def run_doctor_cli(argv: Sequence[str] | None = None, *, root: Path | None = None, prog: str = "rowside doctor") -> int:
    """Parse `rowside doctor` flags, print text or JSON diagnostics, and return `0` if `report.ok` else `1`."""
    parser = argparse.ArgumentParser(prog=prog, description="Validate Rowside deployment configuration and readiness")
    parser.add_argument("--env-file", type=Path, help="Isolated .env profile to validate instead of root .env")
    parser.add_argument("--root", type=Path, default=root, help="Base directory for relative paths (default: cwd)")
    parser.add_argument(
        "--check-db",
        action="store_true",
        help="Run read-only metadata connectivity probes for configured database resources via the supervisor",
    )
    parser.add_argument("--skip-slack", action="store_true", help="Skip Slack auth.test check")
    parser.add_argument("--skip-supervisor", action="store_true", help="Skip loopback supervisor /healthz check")
    parser.add_argument("--skip-docker", action="store_true", help="Skip local Docker worker image inspection")
    parser.add_argument("--json", dest="as_json", action="store_true", help="Print structured JSON output")
    args = parser.parse_args(argv)
    base_root = args.root if args.root is not None else Path.cwd()
    report = run_doctor(
        root=base_root,
        env_file=args.env_file,
        check_db=args.check_db,
        skip_slack=args.skip_slack,
        skip_supervisor=args.skip_supervisor,
        skip_docker=args.skip_docker,
    )
    if args.as_json:
        print(report.model_dump_json(indent=2))
    else:
        print(report.format_text())
    return 0 if report.ok else 1


def _collect_environment_issues(env: Mapping[str, str]) -> tuple[list[str], str | None]:
    issues: list[str] = []
    missing = [key for key in _REQUIRED_SLACK_KEYS if not env.get(key)]
    if missing:
        issues.append(f"Missing required Slack setting(s): {', '.join(missing)}")
    bot_token = env.get("SLACK_BOT_TOKEN") or ""
    if bot_token and not bot_token.startswith("xoxb-"):
        issues.append("SLACK_BOT_TOKEN must start with xoxb-")

    team_id = env.get("ROWSIDE_TEAM_ID")
    if not team_id:
        issues.append("Missing ROWSIDE_TEAM_ID")
    elif not _valid_team_id(team_id):
        issues.append("ROWSIDE_TEAM_ID must match T[A-Z0-9]+")

    normalized_origin: str | None = None
    origin = env.get("ROWSIDE_PUBLIC_ORIGIN")
    if not origin:
        issues.append("Missing ROWSIDE_PUBLIC_ORIGIN")
    else:
        try:
            normalized_origin = validate_viewer_origin(origin)
        except ValueError as error:
            issues.append(f"ROWSIDE_PUBLIC_ORIGIN invalid ({error})")

    _validate_signing_key(env.get("ROWSIDE_VIEWER_SIGNING_KEY_HEX"), issues)
    _validate_supervisor_settings(env, issues)
    _validate_limits(env, issues)
    return issues, normalized_origin


def _validate_signing_key(raw: str | None, issues: list[str]) -> None:
    if not raw:
        issues.append("Missing ROWSIDE_VIEWER_SIGNING_KEY_HEX")
        return
    try:
        key_bytes = bytes.fromhex(raw)
    except ValueError:
        issues.append("ROWSIDE_VIEWER_SIGNING_KEY_HEX must be valid hexadecimal")
        return
    if len(key_bytes) < 32:
        issues.append("ROWSIDE_VIEWER_SIGNING_KEY_HEX must decode to at least 32 bytes")


def _validate_supervisor_settings(env: Mapping[str, str], issues: list[str]) -> None:
    url = env.get("ROWSIDE_SUPERVISOR_URL")
    if not url:
        issues.append("Missing ROWSIDE_SUPERVISOR_URL")
    else:
        try:
            require_supervisor_url(url)
        except ValueError as error:
            issues.append(f"ROWSIDE_SUPERVISOR_URL invalid ({error})")

    token = env.get("ROWSIDE_SUPERVISOR_API_TOKEN")
    if not token:
        issues.append("Missing ROWSIDE_SUPERVISOR_API_TOKEN")
    else:
        try:
            require_supervisor_token(token)
        except ValueError as error:
            issues.append(f"ROWSIDE_SUPERVISOR_API_TOKEN invalid ({error})")


def _validate_limits(env: Mapping[str, str], issues: list[str]) -> None:
    try:
        limits = worker_limits_from_env(env)
    except ValueError as error:
        issues.append(f"Worker limits invalid ({error})")
        return
    raw_pending = env.get("ROWSIDE_PENDING_EXPORT_MIB")
    if raw_pending is None or raw_pending == "":
        pending = DEFAULT_PENDING_EXPORT_MIB
    else:
        try:
            pending = int(raw_pending)
        except ValueError:
            issues.append("ROWSIDE_PENDING_EXPORT_MIB must be an integer")
            return
    if pending < limits.max_export_mib:
        issues.append("ROWSIDE_PENDING_EXPORT_MIB must be >= ROWSIDE_MAX_EXPORT_MIB")


def _collect_db_file_issues(root: Path, registry: DatabaseResourceRegistry, *, use_posix: bool) -> list[str]:
    issues: list[str] = []
    for resource in registry.resources:
        issues.extend(_check_password_file(root, resource, use_posix=use_posix))
        if resource.ca_cert_file is not None:
            issues.extend(_check_ca_cert_file(root, resource, use_posix=use_posix))
    return issues


def _check_password_file(root: Path, resource: DatabaseResource, *, use_posix: bool) -> list[str]:
    path = root / resource.password_file
    issues: list[str] = []
    try:
        content = path.read_text(encoding="utf-8").strip()
    except OSError:
        return [f"{resource.id}: secret file cannot be read"]
    if not content:
        issues.append(f"{resource.id}: secret file is empty")
    if use_posix:
        mode = stat.S_IMODE(path.stat().st_mode)
        if mode & _POSIX_GROUP_OTHER_MASK:
            issues.append(f"{resource.id}: secret file mode {oct(mode)} allows group/other access (expected 0600)")
    return issues


def _check_ca_cert_file(root: Path, resource: DatabaseResource, *, use_posix: bool) -> list[str]:
    assert resource.ca_cert_file is not None
    path = root / resource.ca_cert_file
    issues: list[str] = []
    try:
        ssl.create_default_context(cafile=str(path.resolve(strict=True)))
    except (OSError, ValueError):
        issues.append(f"{resource.id}: ca_cert_file is not a readable PEM certificate")
    if use_posix:
        st = path.stat()
        mode = stat.S_IMODE(st.st_mode)
        worker_can_read = (
            bool(mode & stat.S_IROTH)
            or (st.st_uid == WORKER_UID and bool(mode & stat.S_IRUSR))
            or (st.st_gid == WORKER_UID and bool(mode & stat.S_IRGRP))
        )
        if not worker_can_read:
            issues.append(
                f"{resource.id}: ca_cert_file mode {oct(mode)} is not readable by worker UID {WORKER_UID} "
                "(expected 0644)"
            )
    return issues


def _required_worker_images(env: Mapping[str, str], resources: DatabaseResourceRegistry) -> tuple[str, ...]:
    images = [env.get("ROWSIDE_WORKER_IMAGE") or DEFAULT_WORKER_IMAGE]
    kinds = {resource.kind for resource in resources.resources}
    if "postgres" in kinds:
        images.append(env.get("ROWSIDE_PG_WORKER_IMAGE") or DEFAULT_PG_WORKER_IMAGE)
    if "starrocks" in kinds:
        images.append(env.get("ROWSIDE_STARROCKS_WORKER_IMAGE") or DEFAULT_STARROCKS_WORKER_IMAGE)
    return tuple(dict.fromkeys(images))


def _http_health_probe(url: str) -> tuple[int, bytes]:
    with httpx2.Client(trust_env=False, follow_redirects=False, timeout=_HEALTH_TIMEOUT_SECONDS) as client:
        with client.stream("GET", url) as response:
            body = bytearray()
            for chunk in response.iter_bytes():
                if len(body) + len(chunk) > _MAX_HEALTH_BODY_BYTES:
                    raise ValueError(f"{url} response exceeds {_MAX_HEALTH_BODY_BYTES} bytes")
                body.extend(chunk)
            return response.status_code, bytes(body)


def _inspect_docker_images_sync(images: Sequence[str]) -> tuple[tuple[str, ...], str | None]:
    return asyncio.run(_inspect_docker_images(images))


async def _inspect_docker_images(images: Sequence[str]) -> tuple[tuple[str, ...], str | None]:
    docker: aiodocker.Docker | None = None
    missing: list[str] = []
    try:
        docker = aiodocker.Docker()
        for image in images:
            try:
                await docker.images.inspect(image)
            except DockerError as error:
                if error.status == 404:
                    missing.append(image)
                else:
                    return (), f"Docker daemon error while inspecting images (HTTP {error.status})"
    except (OSError, TimeoutError, aiohttp.ClientError, ValueError):
        return (), "Could not connect to the Docker daemon"
    finally:
        if docker is not None:
            await docker.close()
    return tuple(missing), None


async def _run_db_probes(
    resources: Sequence[DatabaseResource], supervisor_url: str, api_token: str, probe: DatabaseProbe
) -> tuple[DoctorCheck, ...]:
    results = [await probe(resource, supervisor_url, api_token) for resource in resources]
    return tuple(results)


async def _probe_database_via_supervisor(
    resource: DatabaseResource, supervisor_url: str, api_token: str
) -> DoctorCheck:
    name = f"db_connectivity:{resource.id}"
    client = DatabaseSupervisorClient(supervisor_url, api_token=api_token)
    request = DatabaseWorkerRequest(request_id=uuid4().hex, owner="doctor", viewer_key="doctor", operation="metadata")
    try:
        response = await client.execute(resource.id, request)
    except WorkerTimeoutError:
        return DoctorCheck(name=name, status="fail", summary=f"{resource.kind} probe timed out")
    except WorkerProcessError as error:
        return DoctorCheck(name=name, status="fail", summary=f"{resource.kind} probe failed: {error}")
    finally:
        await client.aclose()
    if response.error is not None:
        return DoctorCheck(name=name, status="fail", summary=f"{resource.kind} probe error: {response.error}")
    try:
        catalog = DatabaseCatalog.model_validate(response.result)
    except ValidationError:
        return DoctorCheck(name=name, status="fail", summary=f"{resource.kind} probe returned invalid metadata")
    return DoctorCheck(
        name=name, status="pass", summary=f"{resource.kind} metadata probe succeeded ({len(catalog.columns)} columns)"
    )


def _valid_team_id(value: str | None) -> bool:
    return isinstance(value, str) and bool(_TEAM_ID_PATTERN.fullmatch(value))


def _use_posix(override: bool | None) -> bool:
    return os.name == "posix" if override is None else override
