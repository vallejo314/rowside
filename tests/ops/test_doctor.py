"""Check `rowside doctor` preflight diagnostics, permission rules, and secret redaction."""

import asyncio
import json
import os
import stat
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock

import aiodocker
import aiohttp
import httpx2
import pytest
from aiodocker.exceptions import DockerError
from fastapi.testclient import TestClient
from slack_sdk.errors import SlackApiError

from rowside.domain.db_query import DatabaseCatalog, DatabaseColumnInfo
from rowside.domain.db_resource import DatabaseResourceRegistry
from rowside.ops import doctor
from rowside.ops.doctor import (
    DoctorCheck,
    _http_health_probe,
    _inspect_docker_images,
    _probe_database_via_supervisor,
    check_database_connectivity,
    check_database_resources,
    check_docker_images,
    check_env_permissions,
    check_environment,
    check_slack_auth,
    check_supervisor_health,
    run_doctor,
)
from rowside.worker.container.runtime import (
    DEFAULT_PG_WORKER_IMAGE,
    DEFAULT_STARROCKS_WORKER_IMAGE,
    DEFAULT_WORKER_IMAGE,
    WORKER_UID,
)
from rowside.worker.db_protocol import DatabaseWorkerResponse
from rowside.worker.errors import WorkerProcessError, WorkerTimeoutError
from rowside.worker.supervisor.api import create_supervisor_app
from rowside.worker.supervisor.manager import WorkerSupervisor
from tests.factories.db_resource import DatabaseResourceFactory, StarRocksResourceFactory
from tests.factories.tls import write_self_signed_cert

_SECRETS = (
    "xoxb-secret-bot-token",
    "super-secret-signing-value",
    "super-secret-client-value",
    "ab" * 32,
    "s" * 32,
    "db-reader-top-secret-password",
)


def test_run_doctor_passes_cleanly_and_leaks_zero_secrets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env_file = _write_valid_profile(tmp_path)
    ca_file, _ = write_self_signed_cert(tmp_path, "ca", "db.corp.example.com")
    secret_file = tmp_path / "prod.secret"
    secret_file.write_text("db-reader-top-secret-password\n", encoding="utf-8")
    registry_file = tmp_path / "db-resources.json"
    registry_file.write_text(
        json.dumps(
            {
                "resources": [
                    {
                        "id": "prod-pg",
                        "label": "Prod Postgres",
                        "kind": "postgres",
                        "team_id": "T123",
                        "allowed_user_ids": ["U123"],
                        "host": "db.corp.example.com",
                        "port": 5432,
                        "connect_host": "egress-prod-pg",
                        "database": "analytics",
                        "username": "reader",
                        "password_file": "prod.secret",
                        "ca_cert_file": ca_file.name,
                        "docker_network": "rowside-egress-prod-pg",
                        "transport": "verify_full",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    with env_file.open("a", encoding="utf-8") as handle:
        handle.write(f"ROWSIDE_DB_RESOURCES_FILE={registry_file.name}\n")

    _patch_posix_modes(
        monkeypatch,
        {
            env_file.resolve(): (0o600, 0),
            secret_file.resolve(): (0o600, 0),
            ca_file.resolve(): (0o644, 0),
        },
    )

    supervisor_app = create_supervisor_app(WorkerSupervisor(tmp_path / "files"), api_token="s" * 32)
    slack_client = Mock()
    slack_client.auth_test.return_value = {"ok": True, "team_id": "T123"}
    inspected: list[tuple[str, ...]] = []

    def inspect_images(images: tuple[str, ...] | list[str] | Any) -> tuple[tuple[str, ...], str | None]:
        inspected.append(tuple(images))
        return (), None

    async def fake_db_probe(resource: Any, _url: str, _token: str) -> DoctorCheck:
        return DoctorCheck(name=f"db_connectivity:{resource.id}", status="pass", summary="postgres ok (4 columns)")

    with TestClient(supervisor_app) as test_client:

        def health_probe(url: str) -> tuple[int, bytes]:
            assert url == "http://127.0.0.1:8010/healthz"
            response = test_client.get("/healthz")
            return response.status_code, response.content

        report = run_doctor(
            root=tmp_path,
            env_file=env_file,
            check_db=True,
            posix_permissions=True,
            slack_client_factory=lambda **_kwargs: slack_client,
            health_probe=health_probe,
            image_inspector=inspect_images,
            db_probe=fake_db_probe,
        )

    assert report.ok is True
    assert inspected == [(DEFAULT_WORKER_IMAGE, DEFAULT_PG_WORKER_IMAGE)]
    rendered_text = report.format_text()
    rendered_json = report.model_dump_json()
    assert "Overall: PASS" in rendered_text
    assert "db_connectivity:prod-pg" in rendered_text
    for secret in _SECRETS:
        assert secret not in rendered_text
        assert secret not in rendered_json


def test_environment_check_reports_invalid_settings_without_leaking_values() -> None:
    bad_env = {
        "SLACK_BOT_TOKEN": "xoxp-wrong-secret-prefix",
        "SLACK_SIGNING_SECRET": "secret-sign",
        "SLACK_CLIENT_ID": "client-id",
        "SLACK_CLIENT_SECRET": "secret-client",
        "ROWSIDE_TEAM_ID": "bad-team",
        "ROWSIDE_PUBLIC_ORIGIN": "http://insecure.example.com",
        "ROWSIDE_VIEWER_SIGNING_KEY_HEX": "deadbeef",
        "ROWSIDE_SUPERVISOR_URL": "https://remote.example.com:8010",
        "ROWSIDE_SUPERVISOR_API_TOKEN": "short-secret-token",
        "ROWSIDE_MAX_EXPORT_MIB": "32",
        "ROWSIDE_PENDING_EXPORT_MIB": "16",
    }

    result = check_environment(bad_env)

    assert result.status == "fail"
    for expected in (
        "SLACK_BOT_TOKEN",
        "ROWSIDE_TEAM_ID",
        "ROWSIDE_PUBLIC_ORIGIN",
        "ROWSIDE_VIEWER_SIGNING_KEY_HEX",
        "ROWSIDE_SUPERVISOR_URL",
        "ROWSIDE_SUPERVISOR_API_TOKEN",
        "ROWSIDE_PENDING_EXPORT_MIB",
    ):
        assert expected in result.summary
    for secret in ("xoxp-wrong-secret-prefix", "secret-sign", "secret-client", "deadbeef", "short-secret-token"):
        assert secret not in result.summary


def test_env_permissions_check_enforces_0600_on_posix_and_skips_when_absent_or_non_posix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert check_env_permissions(tmp_path, None, posix_permissions=True).status == "skip"

    env_file = tmp_path / ".env"
    env_file.write_text("ROWSIDE_TEAM_ID=T123\n", encoding="utf-8")
    assert check_env_permissions(tmp_path, None, posix_permissions=False).status == "skip"

    _patch_posix_modes(monkeypatch, {env_file.resolve(): (0o644, 0)})
    too_open = check_env_permissions(tmp_path, None, posix_permissions=True)
    assert too_open.status == "fail"
    assert "0o644" in too_open.summary

    _patch_posix_modes(monkeypatch, {env_file.resolve(): (0o600, 0)})
    restricted = check_env_permissions(tmp_path, None, posix_permissions=True)
    assert restricted.status == "pass"

    original_is_symlink = Path.is_symlink
    monkeypatch.setattr(Path, "is_symlink", lambda self: True if self == env_file else original_is_symlink(self))
    symlinked = check_env_permissions(tmp_path, None, posix_permissions=True)
    assert symlinked.status == "fail"
    assert "symlink" in symlinked.summary


def test_slack_auth_handles_workspace_mismatch_and_api_errors_without_leaking_token() -> None:
    env = {"SLACK_BOT_TOKEN": "xoxb-secret-token", "ROWSIDE_TEAM_ID": "T123"}

    mismatch_client = Mock()
    mismatch_client.auth_test.return_value = {"ok": True, "team_id": "T999"}
    mismatch, team = check_slack_auth(env, client_factory=lambda **_kwargs: mismatch_client)
    assert mismatch.status == "fail"
    assert team == "T999"
    assert "T123" in mismatch.summary and "T999" in mismatch.summary
    assert "xoxb-secret-token" not in mismatch.summary

    error_client = Mock()
    error_client.auth_test.side_effect = SlackApiError("invalid", {"ok": False, "error": "invalid_auth"})  # type: ignore[no-untyped-call]
    failed, no_team = check_slack_auth(env, client_factory=lambda **_kwargs: error_client)
    assert failed.status == "fail"
    assert no_team is None
    assert "invalid_auth" in failed.summary
    assert "xoxb-secret-token" not in failed.summary


def test_supervisor_health_checks_loopback_status_and_payload() -> None:
    assert check_supervisor_health({}).status == "fail"
    assert check_supervisor_health({"ROWSIDE_SUPERVISOR_URL": "https://evil.example:8010"}).status == "fail"

    env = {"ROWSIDE_SUPERVISOR_URL": "http://127.0.0.1:8010"}
    assert check_supervisor_health(env, probe=lambda _u: (200, b'{"status":"ok"}')).status == "pass"
    assert check_supervisor_health(env, probe=lambda _u: (503, b'{"status":"down"}')).status == "fail"
    assert check_supervisor_health(env, probe=lambda _u: (200, b'{"status":"degraded"}')).status == "fail"
    assert check_supervisor_health(env, probe=lambda _u: (200, b"not-json")).status == "fail"

    def fail_connect(_url: str) -> tuple[int, bytes]:
        raise httpx2.ConnectError("refused")

    assert check_supervisor_health(env, probe=fail_connect).status == "fail"


def test_database_resources_checks_secret_and_ca_permissions_and_pem(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret_file = tmp_path / "prod.secret"
    secret_file.write_text("secret-value\n", encoding="utf-8")
    ca_file, _ = write_self_signed_cert(tmp_path, "ca", "db.corp.example.com")
    registry_file = tmp_path / "db-resources.json"
    registry_file.write_text(
        json.dumps(
            {
                "resources": [
                    {
                        "id": "prod-pg",
                        "label": "Prod Postgres",
                        "kind": "postgres",
                        "team_id": "T123",
                        "allowed_user_ids": ["U123"],
                        "host": "db.corp.example.com",
                        "port": 5432,
                        "database": "analytics",
                        "username": "reader",
                        "password_file": "prod.secret",
                        "ca_cert_file": ca_file.name,
                        "docker_network": "rowside-egress-prod-pg",
                        "transport": "verify_full",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    env = {"ROWSIDE_DB_RESOURCES_FILE": str(registry_file)}

    # Unreadable CA for WORKER_UID (0600 owned by root) fails on POSIX.
    _patch_posix_modes(monkeypatch, {secret_file.resolve(): (0o600, 0), ca_file.resolve(): (0o600, 0)})
    ca_perm_fail, _ = check_database_resources(tmp_path, env, expected_team_id="T123", posix_permissions=True)
    assert ca_perm_fail.status == "fail"
    assert str(WORKER_UID) in ca_perm_fail.summary

    # CA owned by WORKER_UID with 0400 passes on POSIX, as does 0640 group WORKER_UID.
    _patch_posix_modes(monkeypatch, {secret_file.resolve(): (0o600, 0), ca_file.resolve(): (0o400, WORKER_UID)})
    ca_uid_pass, _ = check_database_resources(tmp_path, env, expected_team_id="T123", posix_permissions=True)
    assert ca_uid_pass.status == "pass"

    _patch_posix_modes(monkeypatch, {secret_file.resolve(): (0o600, 0), ca_file.resolve(): (0o640, 0, WORKER_UID)})
    ca_gid_pass, _ = check_database_resources(tmp_path, env, expected_team_id="T123", posix_permissions=True)
    assert ca_gid_pass.status == "pass"

    # World-readable secret file fails on POSIX.
    _patch_posix_modes(monkeypatch, {secret_file.resolve(): (0o644, 0), ca_file.resolve(): (0o644, 0)})
    secret_perm_fail, _ = check_database_resources(tmp_path, env, expected_team_id="T123", posix_permissions=True)
    assert secret_perm_fail.status == "fail"
    assert "0o644" in secret_perm_fail.summary
    assert "secret-value" not in secret_perm_fail.summary

    # Corrupt PEM fails even without POSIX mode checks.
    ca_file.write_text("not a valid certificate", encoding="utf-8")
    corrupt_pem, _ = check_database_resources(tmp_path, env, expected_team_id="T123", posix_permissions=False)
    assert corrupt_pem.status == "fail"
    assert "PEM" in corrupt_pem.summary


def test_docker_images_selects_only_configured_worker_images() -> None:
    seen: list[tuple[str, ...]] = []

    def inspect_ok(images: Any) -> tuple[tuple[str, ...], str | None]:
        seen.append(tuple(images))
        return (), None

    pg_only = DatabaseResourceRegistry(resources=(DatabaseResourceFactory.build(),))
    both = DatabaseResourceRegistry(resources=(DatabaseResourceFactory.build(), StarRocksResourceFactory.build()))
    custom_env = {
        "ROWSIDE_WORKER_IMAGE": "ghcr.io/example/worker:v1",
        "ROWSIDE_PG_WORKER_IMAGE": "ghcr.io/example/pg:v1",
        "ROWSIDE_STARROCKS_WORKER_IMAGE": "ghcr.io/example/sr:v1",
    }

    assert check_docker_images({}, DatabaseResourceRegistry(), inspector=inspect_ok).status == "pass"
    assert check_docker_images({}, pg_only, inspector=inspect_ok).status == "pass"
    assert check_docker_images({}, both, inspector=inspect_ok).status == "pass"
    assert check_docker_images(custom_env, both, inspector=inspect_ok).status == "pass"
    assert seen == [
        (DEFAULT_WORKER_IMAGE,),
        (DEFAULT_WORKER_IMAGE, DEFAULT_PG_WORKER_IMAGE),
        (DEFAULT_WORKER_IMAGE, DEFAULT_PG_WORKER_IMAGE, DEFAULT_STARROCKS_WORKER_IMAGE),
        ("ghcr.io/example/worker:v1", "ghcr.io/example/pg:v1", "ghcr.io/example/sr:v1"),
    ]

    missing = check_docker_images({}, pg_only, inspector=lambda _imgs: ((DEFAULT_PG_WORKER_IMAGE,), None))
    assert missing.status == "fail"
    assert DEFAULT_PG_WORKER_IMAGE in missing.summary

    daemon_err = check_docker_images({}, pg_only, inspector=lambda _imgs: ((), "Could not connect to Docker"))
    assert daemon_err.status == "fail"


def test_database_connectivity_probes_each_resource_and_handles_errors() -> None:
    empty = check_database_connectivity({}, DatabaseResourceRegistry())
    assert len(empty) == 1 and empty[0].status == "skip"

    resources = DatabaseResourceRegistry(
        resources=(DatabaseResourceFactory.build(id="demo-pg"), StarRocksResourceFactory.build(id="warehouse"))
    )
    bad_env = check_database_connectivity({"ROWSIDE_SUPERVISOR_URL": "http://127.0.0.1:8010"}, resources)
    assert len(bad_env) == 1 and bad_env[0].status == "fail"

    probe = AsyncMock(
        side_effect=[
            DoctorCheck(name="db_connectivity:demo-pg", status="pass", summary="postgres ok"),
            DoctorCheck(name="db_connectivity:warehouse", status="fail", summary="starrocks error: source_unavailable"),
        ]
    )
    results = check_database_connectivity(
        {"ROWSIDE_SUPERVISOR_URL": "http://127.0.0.1:8010", "ROWSIDE_SUPERVISOR_API_TOKEN": "s" * 32},
        resources,
        probe=probe,
    )
    assert [(item.name, item.status) for item in results] == [
        ("db_connectivity:demo-pg", "pass"),
        ("db_connectivity:warehouse", "fail"),
    ]


def test_run_doctor_skips_db_connectivity_when_db_resources_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = _write_valid_profile(tmp_path)
    secret_file = tmp_path / "prod.secret"
    secret_file.write_text("secret\n", encoding="utf-8")
    registry_file = tmp_path / "db-resources.json"
    registry_file.write_text(
        json.dumps(
            {
                "resources": [
                    {
                        "id": "demo-pg",
                        "label": "Demo PG",
                        "kind": "postgres",
                        "team_id": "T123",
                        "allowed_user_ids": ["U123"],
                        "host": "db",
                        "port": 5432,
                        "database": "rowside_demo",
                        "username": "reader",
                        "password_file": "prod.secret",
                        "docker_network": "rowside-pg-demo_database",
                        "transport": "isolated_local",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    with env_file.open("a", encoding="utf-8") as handle:
        handle.write(f"ROWSIDE_DB_RESOURCES_FILE={registry_file.name}\n")
    _patch_posix_modes(monkeypatch, {env_file.resolve(): (0o600, 0), secret_file.resolve(): (0o644, 0)})
    called = AsyncMock(side_effect=AssertionError("db_probe must not run after db_resources failure"))

    report = run_doctor(
        root=tmp_path,
        env_file=env_file,
        check_db=True,
        skip_slack=True,
        skip_supervisor=True,
        skip_docker=True,
        posix_permissions=True,
        db_probe=called,
    )

    assert report.ok is False
    called.assert_not_awaited()
    connectivity = next(item for item in report.checks if item.name == "db_connectivity")
    assert connectivity.status == "skip"


def test_probe_database_via_supervisor_validates_catalog_handles_errors_and_closes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resource = DatabaseResourceFactory.build(id="demo-pg")
    valid_catalog = DatabaseCatalog(
        database_name="demo",
        columns=(
            DatabaseColumnInfo(
                schema_name="public", table_name="orders", column_name="id", data_type="bigint", relation_kind="table"
            ),
        ),
    ).model_dump(mode="json")

    scenarios: list[tuple[Any, str, str]] = [
        (DatabaseWorkerResponse(request_id="a" * 32, result=valid_catalog), "pass", "1 columns"),
        (DatabaseWorkerResponse(request_id="a" * 32, result={"unexpected": True}), "fail", "invalid metadata"),
        (DatabaseWorkerResponse(request_id="a" * 32, error="source_unavailable"), "fail", "source_unavailable"),
        (WorkerTimeoutError("deadline"), "fail", "timed out"),
        (WorkerProcessError("boom"), "fail", "boom"),
    ]
    for outcome, expected_status, expected_text in scenarios:
        client = Mock()
        client.aclose = AsyncMock()
        if isinstance(outcome, Exception):
            client.execute = AsyncMock(side_effect=outcome)
        else:
            client.execute = AsyncMock(return_value=outcome)
        monkeypatch.setattr(doctor, "DatabaseSupervisorClient", Mock(return_value=client))

        result = asyncio.run(_probe_database_via_supervisor(resource, "http://127.0.0.1:8010", "s" * 32))

        assert result.status == expected_status
        assert expected_text in result.summary
        client.aclose.assert_awaited_once()


def test_inspect_docker_images_handles_missing_daemon_errors_and_init_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Present + 404 missing.
    fake = Mock()
    fake.close = AsyncMock()
    fake.images.inspect = AsyncMock(side_effect=[{"Id": "ok"}, DockerError(404, '{"message": "not found"}')])
    monkeypatch.setattr(aiodocker, "Docker", lambda: fake)
    missing, err = asyncio.run(_inspect_docker_images(["img-a", "img-b"]))
    assert (missing, err) == (("img-b",), None)
    fake.close.assert_awaited_once()

    # 2. Non-404 DockerError.
    fake_err = Mock()
    fake_err.close = AsyncMock()
    fake_err.images.inspect = AsyncMock(side_effect=DockerError(500, '{"message": "server err"}'))
    monkeypatch.setattr(aiodocker, "Docker", lambda: fake_err)
    missing, err = asyncio.run(_inspect_docker_images(["img-a"]))
    assert missing == () and err is not None and "500" in err
    fake_err.close.assert_awaited_once()

    # 3. aiohttp.ClientError during inspect.
    fake_client_err = Mock()
    fake_client_err.close = AsyncMock()
    fake_client_err.images.inspect = AsyncMock(side_effect=aiohttp.ClientError("socket gone"))
    monkeypatch.setattr(aiodocker, "Docker", lambda: fake_client_err)
    missing, err = asyncio.run(_inspect_docker_images(["img-a"]))
    assert missing == () and err == "Could not connect to the Docker daemon"
    fake_client_err.close.assert_awaited_once()

    # 4. Docker() constructor fails before creating client.
    monkeypatch.setattr(aiodocker, "Docker", Mock(side_effect=ValueError("bad DOCKER_HOST")))
    missing, err = asyncio.run(_inspect_docker_images(["img-a"]))
    assert missing == () and err == "Could not connect to the Docker daemon"


def test_supervisor_health_rejects_oversized_response_body(monkeypatch: pytest.MonkeyPatch) -> None:
    env = {"ROWSIDE_SUPERVISOR_URL": "http://127.0.0.1:8010"}
    transport = httpx2.MockTransport(lambda _request: httpx2.Response(200, content=b"x" * 5000))
    original_client = httpx2.Client
    monkeypatch.setattr(
        httpx2,
        "Client",
        lambda **kwargs: original_client(transport=transport, **kwargs),
    )

    result = check_supervisor_health(env, probe=_http_health_probe)
    assert result.status == "fail"
    assert "4096" in result.summary


def _write_valid_profile(root: Path) -> Path:
    profile = root / ".env"
    profile.write_text(
        "SLACK_BOT_TOKEN=xoxb-secret-bot-token\n"
        "SLACK_SIGNING_SECRET=super-secret-signing-value\n"
        "SLACK_CLIENT_ID=12345.67890\n"
        "SLACK_CLIENT_SECRET=super-secret-client-value\n"
        "ROWSIDE_TEAM_ID=T123\n"
        "ROWSIDE_PUBLIC_ORIGIN=https://rowside.example.com\n"
        f"ROWSIDE_VIEWER_SIGNING_KEY_HEX={'ab' * 32}\n"
        "ROWSIDE_SUPERVISOR_URL=http://127.0.0.1:8010\n"
        f"ROWSIDE_SUPERVISOR_API_TOKEN={'s' * 32}\n",
        encoding="utf-8",
    )
    return profile


def _patch_posix_modes(
    monkeypatch: pytest.MonkeyPatch, overrides: dict[Path, tuple[int, int] | tuple[int, int, int]]
) -> None:
    original_stat = Path.stat

    def fake_stat(self: Path, *, follow_symlinks: bool = True) -> os.stat_result:
        real = original_stat(self, follow_symlinks=follow_symlinks)
        resolved = self.resolve()
        if resolved in overrides:
            spec = overrides[resolved]
            mode_bits, uid = spec[0], spec[1]
            gid = spec[2] if len(spec) == 3 else 0
            fields = list(real)
            fields[stat.ST_MODE] = stat.S_IFREG | mode_bits
            fields[stat.ST_UID] = uid
            fields[stat.ST_GID] = gid
            return os.stat_result(fields)
        return real

    monkeypatch.setattr(Path, "stat", fake_stat)
