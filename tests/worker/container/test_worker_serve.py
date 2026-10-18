"""Check worker command failures without starting a container."""

import io
import json
from pathlib import Path
from unittest.mock import Mock
from zipfile import ZipFile

import duckdb
import pytest

import slack_parquet_viewer.worker.container.serve as worker_serve
from slack_parquet_viewer.data.sql_snapshot import SqlSnapshotCache
from slack_parquet_viewer.domain.export import ExportFormat
from slack_parquet_viewer.domain.query_errors import InvalidSqlError, RowBlockTooLargeError
from slack_parquet_viewer.domain.query_request import QueryRowRequest
from slack_parquet_viewer.domain.query_session import (
    QueryRunResult,
    SnapshotExportRequest,
    SnapshotExportResult,
    SnapshotRowRequest,
)
from slack_parquet_viewer.domain.row_request import SortKey
from slack_parquet_viewer.domain.string_filter import ValuesFilter
from slack_parquet_viewer.domain.worker_limits import WorkerLimits
from slack_parquet_viewer.worker.protocol import (
    WorkerQueryRunRequest,
    WorkerSnapshotExportRequest,
    WorkerSnapshotRowsRequest,
)


@pytest.mark.parametrize(
    "query",
    [
        QueryRowRequest(
            sql="SELECT 'candidate' AS id", start_row=0, end_row=1, sorts=(SortKey(column="missing", direction="asc"),)
        ),
        QueryRowRequest(
            sql="SELECT 'candidate' AS id",
            start_row=0,
            end_row=1,
            filters={"missing": ValuesFilter(kind="values", values=("candidate",))},
        ),
    ],
)
def test_invalid_run_page_preserves_existing_results(query: QueryRowRequest, tmp_path: Path) -> None:
    with duckdb.connect(":memory:") as connection:
        cache = SqlSnapshotCache(connection)
        first = cache.create("SELECT 'first' AS id")
        second = cache.create("SELECT 'second' AS id")

        with pytest.raises(InvalidSqlError):
            worker_serve._answer_command(
                WorkerQueryRunRequest(request=query),
                cache,
                (),
                connection=connection,
                export_path=tmp_path / "result.parquet",
                limits=WorkerLimits(),
            )

        assert _page_value(connection, cache, first.result_id, tmp_path) == "first"
        assert _page_value(connection, cache, second.result_id, tmp_path) == "second"
        assert _result_tables(connection) == {first.table_name, second.table_name}
        cache.close()


@pytest.mark.parametrize("failure", ["output_limit", "serialization"])
def test_run_encoding_failure_drops_candidate_before_eviction(
    failure: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if failure == "output_limit":
        monkeypatch.setattr(worker_serve, "MAX_RESPONSE_BYTES", 1)
        expected_error: type[Exception] = RowBlockTooLargeError
    else:
        monkeypatch.setattr(QueryRunResult, "model_dump_json", Mock(side_effect=ValueError("cannot encode")))
        expected_error = ValueError

    with duckdb.connect(":memory:") as connection:
        cache = SqlSnapshotCache(connection)
        first = cache.create("SELECT 'first' AS id")
        second = cache.create("SELECT 'second' AS id")

        with pytest.raises(expected_error):
            worker_serve._answer_command(
                WorkerQueryRunRequest(request=QueryRowRequest(sql="SELECT 3 AS id", start_row=0, end_row=1)),
                cache,
                (),
                connection=connection,
                export_path=tmp_path / "result.parquet",
                limits=WorkerLimits(),
            )

        assert cache.get(first.result_id) == first
        assert cache.get(second.result_id) == second
        assert connection.table(first.table_name).fetchall()[0][1] == "first"
        assert connection.table(second.table_name).fetchall()[0][1] == "second"
        assert _result_tables(connection) == {first.table_name, second.table_name}
        cache.close()


@pytest.mark.parametrize("format", ["csv", "xlsx"])
def test_export_uses_its_own_wire_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, format: ExportFormat) -> None:
    monkeypatch.setattr(worker_serve, "MAX_RESPONSE_BYTES", 1)
    with duckdb.connect(":memory:") as connection:
        cache = SqlSnapshotCache(connection)
        snapshot = cache.create("SELECT 1 AS id")

        response = worker_serve._answer_command(
            WorkerSnapshotExportRequest(format=format, request=SnapshotExportRequest(result_id=snapshot.result_id)),
            cache,
            (),
            connection=connection,
            export_path=tmp_path / "result.parquet",
            limits=WorkerLimits(),
        )

        assert len(response) > 1
        content = SnapshotExportResult.model_validate_json(response).content
        if format == "csv":
            assert content == b'"id"\r\n"1"\r\n'
        else:
            with ZipFile(io.BytesIO(content)) as workbook:
                assert "xl/tables/table1.xml" in workbook.namelist()
        cache.close()


def test_successful_run_returns_a_live_result(tmp_path: Path) -> None:
    with duckdb.connect(":memory:") as connection:
        cache = SqlSnapshotCache(connection)

        response = worker_serve._answer_command(
            WorkerQueryRunRequest(request=QueryRowRequest(sql="SELECT 'new' AS id", start_row=0, end_row=1)),
            cache,
            (),
            connection=connection,
            export_path=tmp_path / "result.parquet",
            limits=WorkerLimits(),
        )

        result = QueryRunResult.model_validate_json(response)
        assert result.block.rows == (("new",),)
        assert cache.get(result.result_id).columns == result.block.columns
        assert _page_value(connection, cache, result.result_id, tmp_path) == "new"
        cache.close()


def _page_value(connection: duckdb.DuckDBPyConnection, cache: SqlSnapshotCache, result_id: str, tmp_path: Path) -> str:
    response = worker_serve._answer_command(
        WorkerSnapshotRowsRequest(request=SnapshotRowRequest(result_id=result_id, start_row=0, end_row=1)),
        cache,
        (),
        connection=connection,
        export_path=tmp_path / "result.parquet",
        limits=WorkerLimits(),
    )
    value = json.loads(response)["rows"][0][0]
    assert isinstance(value, str)
    return value


def _result_tables(connection: duckdb.DuckDBPyConnection) -> set[str]:
    return {row[0] for row in connection.execute("SELECT table_name FROM duckdb_tables() WHERE temporary").fetchall()}
