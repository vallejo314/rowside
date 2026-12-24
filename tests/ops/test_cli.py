"""Check the top-level `rowside` CLI subcommands and exit codes."""

import json
from pathlib import Path

import pytest

from rowside import cli
from rowside.ops import doctor
from rowside.ops.doctor import CheckStatus, DoctorCheck, DoctorReport


def test_cli_slack_manifest_writes_json_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    output = tmp_path / "manifest.json"
    code = cli.main(
        ["slack-manifest", "--origin", "https://rowside.example.com", "--bootstrap", "--output", str(output)]
    )

    assert code == 0
    assert "Wrote" in capsys.readouterr().out
    rendered = json.loads(output.read_text(encoding="utf-8"))
    assert rendered["oauth_config"]["redirect_urls"] == ["https://rowside.example.com/slack/oauth_redirect"]
    assert "event_subscriptions" not in rendered["settings"]


def test_cli_generate_demo_files_writes_fixtures(tmp_path: Path) -> None:
    code = cli.main(["generate-demo-files", "--output-dir", str(tmp_path), "--format", "csv"])
    assert code == 0
    assert (tmp_path / "example-orders.csv").is_file()


def test_cli_post_card_dry_run_supports_file_and_db(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    env_file = tmp_path / "demo.env"
    env_file.write_text("ROWSIDE_PUBLIC_ORIGIN=https://rowside.example.com\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    assert cli.main(["post-card", "file", "C123", "--format", "csv", "--dry-run", "--env-file", str(env_file)]) == 0
    assert "example-orders.csv" in capsys.readouterr().out

    assert cli.main(["post-card", "db", "C123", "--dry-run", "--env-file", str(env_file)]) == 0
    assert "https://rowside.example.com/reader" in capsys.readouterr().out


@pytest.mark.parametrize(("status", "expected_code"), [("pass", 0), ("fail", 1)])
def test_cli_doctor_returns_exit_code_and_supports_json(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    status: CheckStatus,
    expected_code: int,
) -> None:
    report = DoctorReport(checks=(DoctorCheck(name="environment", status=status, summary="synthetic"),))
    monkeypatch.setattr(doctor, "run_doctor", lambda **_kwargs: report)

    code = cli.main(["doctor", "--json"])

    assert code == expected_code
    parsed = json.loads(capsys.readouterr().out)
    assert parsed["checks"] == [{"name": "environment", "status": status, "summary": "synthetic"}]


def test_cli_returns_exit_code_1_and_prints_concise_stderr_on_value_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)

    manifest_code = cli.main(["slack-manifest", "--origin", "http://insecure.example.com"])
    assert manifest_code == 1
    assert "HTTPS" in capsys.readouterr().err

    card_code = cli.main(["post-card", "file", "bad-channel", "--dry-run"])
    assert card_code == 1
    assert "channel ID" in capsys.readouterr().err
