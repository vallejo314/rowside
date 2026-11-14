"""Preserve file-worker response messages and stream cleanup."""

import io
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

import rowside.worker.container.serve as worker_serve
from rowside.domain.excel_export import ExcelExportError, ExcelExportReason
from rowside.domain.query_errors import (
    InvalidSqlError,
    RowBlockTooLargeError,
    SqlSnapshotTooLargeError,
    UnknownSqlSnapshotError,
)
from rowside.domain.source_reader import ParquetReader
from rowside.domain.workbook import WorkbookError
from rowside.domain.worker_limits import WorkerLimits
from rowside.worker.protocol import WorkerSchemaRequest, WorkerSource, WorkerStart


@pytest.mark.parametrize(
    ("error", "code", "detail", "workbook_failure"),
    [
        (
            WorkbookError("invalid_selection", "Choose data"),
            "invalid_workbook",
            None,
            {"kind": "excel_import", "reason": "invalid_selection", "detail": "Choose data"},
        ),
        (ExcelExportError(ExcelExportReason.RESOURCES), "invalid_export", "resources", None),
        (InvalidSqlError("Invalid SQL"), "invalid_sql", "Invalid SQL", None),
        (SqlSnapshotTooLargeError("Row limit"), "result_too_large", "Row limit", None),
        (UnknownSqlSnapshotError("Expired result"), "unknown_result", "Expired result", None),
        (RowBlockTooLargeError("private detail"), "response_too_large", None, None),
    ],
)
def test_recoverable_error_messages(
    error: Exception,
    code: str,
    detail: str | None,
    workbook_failure: dict[str, str] | None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    start, output, connection, snapshots = _stream(tmp_path, monkeypatch)

    def fail(*_args: object, **_kwargs: object) -> bytes:
        raise error

    monkeypatch.setattr(worker_serve, "answer_command", fail)
    worker_serve.serve(start)
    ready, response = output.getvalue().splitlines()
    assert ready == b"READY"
    assert json.loads(response) == {
        "kind": "error",
        "code": code,
        "detail": detail,
        "workbook_failure": workbook_failure,
    }
    snapshots.close.assert_called_once_with()
    connection.close.assert_called_once_with()


def test_success_writes_the_encoded_command_response(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    start, output, connection, snapshots = _stream(tmp_path, monkeypatch)
    monkeypatch.setattr(worker_serve, "answer_command", lambda *_args, **_kwargs: b'{"columns":[]}')
    worker_serve.serve(start)
    assert output.getvalue() == b'READY\n{"columns":[]}\n'
    snapshots.close.assert_called_once_with()
    connection.close.assert_called_once_with()


def test_unmapped_error_propagates_after_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    start, output, connection, snapshots = _stream(tmp_path, monkeypatch)
    monkeypatch.setattr(worker_serve, "answer_command", Mock(side_effect=RuntimeError("unexpected")))
    with pytest.raises(RuntimeError, match="unexpected"):
        worker_serve.serve(start)
    assert output.getvalue() == b"READY\n"
    snapshots.close.assert_called_once_with()
    connection.close.assert_called_once_with()


def test_invalid_command_keeps_fail_fast_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    start, output, connection, snapshots = _stream(tmp_path, monkeypatch, data=b"not-json\n")
    answer = Mock()
    monkeypatch.setattr(worker_serve, "answer_command", answer)
    with pytest.raises(ValidationError):
        worker_serve.serve(start)
    assert output.getvalue() == b"READY\n"
    answer.assert_not_called()
    snapshots.close.assert_called_once_with()
    connection.close.assert_called_once_with()


def _stream(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, data: bytes | None = None
) -> tuple[WorkerStart, io.BytesIO, Mock, Mock]:
    connection, snapshots = Mock(), Mock()
    output = io.BytesIO()
    monkeypatch.setattr(worker_serve, "open_restricted_source_connection", lambda *_args, **_kwargs: connection)
    monkeypatch.setattr(worker_serve, "read_file_relation", lambda *_args, **_kwargs: Mock())
    monkeypatch.setattr(worker_serve, "columns_for_relation", lambda _relation: ())
    monkeypatch.setattr(worker_serve, "SqlSnapshotCache", lambda _connection: snapshots)
    monkeypatch.setattr(
        "sys.stdin",
        SimpleNamespace(
            buffer=io.BytesIO(
                data if data is not None else WorkerSchemaRequest().model_dump_json().encode("utf-8") + b"\n"
            )
        ),
    )
    monkeypatch.setattr("sys.stdout", SimpleNamespace(buffer=output))
    start = WorkerStart(
        source=WorkerSource(path=tmp_path / "source", reader=ParquetReader()),
        scratch_directory=tmp_path / "scratch",
        export_directory=tmp_path / "exports",
        limits=WorkerLimits(),
    )
    return start, output, connection, snapshots
