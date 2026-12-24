"""Exercise container worker lifecycle and applied Docker limits."""

import asyncio
import csv
import io
import json
import os
import subprocess
from pathlib import Path
from typing import Any, cast
from unittest.mock import AsyncMock
from uuid import uuid4
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import duckdb
import pytest
from aiodocker.containers import DockerContainer, DockerContainers
from aiodocker.stream import Message, Stream

import rowside.worker.container.lifecycle as lifecycle
import rowside.worker.container.runner as container_runner
from rowside.data.row_display import MAX_DISPLAY_COLUMNS
from rowside.demo.fixtures.orders import write_example_parquet
from rowside.domain.excel_export import ExcelExportError, ExcelExportReason
from rowside.domain.query_errors import InvalidSqlError
from rowside.domain.query_request import QueryRowRequest
from rowside.domain.query_session import SnapshotExportRequest, SnapshotRowRequest, SnapshotValuesRequest
from rowside.domain.row_request import SortKey
from rowside.domain.source_reader import CsvReader, FileReader, JsonReader
from rowside.domain.string_filter import ValuesFilter, ValuesTooLong
from rowside.domain.worker_limits import WorkerLimits
from rowside.worker.container.runner import ContainerWorkerSession
from rowside.worker.container.runtime import DEFAULT_WORKER_IMAGE, DOCKER_STDOUT_STREAM
from rowside.worker.errors import (
    InvalidSourceError,
    WorkerOutputTooLargeError,
    WorkerProcessError,
    WorkerTimeoutError,
)
from rowside.worker.protocol import MAX_RESPONSE_BYTES, WorkerErrorResponse
from tests.worker.async_helpers import finish_test_task as _finish_test_task
from tests.worker.async_helpers import wait_for_task_event as _wait_for_task_event

_SLOW_QUERY = QueryRowRequest(sql="SELECT sum(random()) FROM range(10000000000)", start_row=0, end_row=1)


class _ChunkStream:
    def __init__(self, chunks: list[Message]) -> None:
        self._chunks = chunks

    async def read_out(self) -> Message | None:
        return self._chunks.pop(0) if self._chunks else None


def test_attached_stream_preserves_split_and_following_lines(tmp_path: Path) -> None:
    source = tmp_path / "rows.parquet"
    source.write_bytes(b"example")
    session = ContainerWorkerSession(source, image="worker:test")
    session._stream = cast(
        Stream, _ChunkStream([Message(DOCKER_STDOUT_STREAM, b"first\nsec"), Message(DOCKER_STDOUT_STREAM, b"ond\n")])
    )

    async def exercise() -> None:
        assert await session._read_line() == b"first\n"
        assert await session._read_line() == b"second\n"

    asyncio.run(exercise())


def test_attached_stream_rejects_an_oversized_line(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tmp_path / "rows.parquet"
    source.write_bytes(b"example")
    session = ContainerWorkerSession(source, image="worker:test")
    monkeypatch.setattr(session, "_max_response_bytes", 32)
    session._stream = cast(Stream, _ChunkStream([Message(DOCKER_STDOUT_STREAM, b"x" * 34)]))

    async def exercise() -> None:
        with pytest.raises(WorkerOutputTooLargeError):
            await session._read_line()

    asyncio.run(exercise())


@pytest.mark.parametrize("oversized_tail", [False, True])
def test_attached_stream_bounds_lines_separately_when_docker_combines_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, oversized_tail: bool
) -> None:
    source = tmp_path / "rows.parquet"
    source.write_bytes(b"example")
    session = ContainerWorkerSession(source, image="worker:test")
    tail = b"TOO-LONG\n" if oversized_tail else b"YES\n"
    session._stream = cast(Stream, _ChunkStream([Message(DOCKER_STDOUT_STREAM, b"OK\n" + tail)]))
    monkeypatch.setattr(session, "_max_response_bytes", 3)

    async def exercise() -> None:
        assert await session._read_line() == b"OK\n"
        if oversized_tail:
            with pytest.raises(WorkerOutputTooLargeError):
                await session._read_line()
        else:
            assert await session._read_line() == tail

    asyncio.run(exercise())


@pytest.mark.parametrize("reason", list(ExcelExportReason))
def test_worker_session_preserves_excel_reason_without_closing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reason: ExcelExportReason
) -> None:
    source = tmp_path / "rows.parquet"
    source.write_bytes(b"example")
    session = ContainerWorkerSession(source, image="worker:test")
    session._ready = True
    write = AsyncMock()
    monkeypatch.setattr(session, "_write_line", write)
    monkeypatch.setattr(
        session,
        "_read_line",
        AsyncMock(
            return_value=WorkerErrorResponse(code="invalid_export", detail=reason.value).model_dump_json().encode()
        ),
    )
    stop = AsyncMock()
    monkeypatch.setattr(session, "_stop", stop)

    async def exercise() -> None:
        with pytest.raises(ExcelExportError) as raised:
            await session.fetch_query_export("xlsx", SnapshotExportRequest(result_id="a" * 32))
        assert raised.value.reason is reason
        assert session.is_running
        stop.assert_not_awaited()
        assert json.loads(write.call_args.args[0])["format"] == "xlsx"

    asyncio.run(exercise())


@pytest.mark.parametrize("detail", [None, "private-path-and-token"])
def test_worker_session_rejects_an_unknown_excel_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, detail: str | None
) -> None:
    source = tmp_path / "rows.parquet"
    source.write_bytes(b"example")
    session = ContainerWorkerSession(source, image="worker:test")
    session._ready = True
    monkeypatch.setattr(session, "_write_line", AsyncMock())
    monkeypatch.setattr(
        session,
        "_read_line",
        AsyncMock(return_value=WorkerErrorResponse(code="invalid_export", detail=detail).model_dump_json().encode()),
    )

    async def exercise() -> None:
        with pytest.raises(WorkerProcessError) as raised:
            await session.fetch_query_export("xlsx", SnapshotExportRequest(result_id="a" * 32))
        assert "private-path-and-token" not in str(raised.value)

    asyncio.run(exercise())


@pytest.fixture
def container_image() -> str:
    return os.environ.get("ROWSIDE_CONTAINER_TEST_IMAGE", DEFAULT_WORKER_IMAGE)


def test_container_reuses_one_worker_and_applies_limits(tmp_path: Path, container_image: str) -> None:
    source = write_example_parquet(tmp_path / "orders.parquet")
    sibling = tmp_path / "private.txt"
    sibling.write_text("private", encoding="utf-8")

    async def exercise() -> None:
        async with ContainerWorkerSession(source, image=container_image) as session:
            name = session.container_name
            _assert_docker_policy(name)
            _assert_container_isolation(name)
            rows = await session.run_query(
                QueryRowRequest(sql="SELECT count(*) AS n FROM data", start_row=0, end_row=1)
            )
            choices_run = await session.run_query(
                QueryRowRequest(sql="SELECT status FROM data", start_row=0, end_row=1)
            )
            values = await session.fetch_query_values(
                SnapshotValuesRequest(result_id=choices_run.result_id, column="status")
            )
            assert rows.block.rows == ((400,),)
            assert values.kind == "values"
            sorted_first = await session.run_query(
                QueryRowRequest(
                    sql="SELECT id FROM data ORDER BY id LIMIT 10",
                    start_row=0,
                    end_row=2,
                    sorts=(SortKey(column="id", direction="desc"),),
                )
            )
            sorted_second = await session.fetch_query_rows(
                SnapshotRowRequest(
                    result_id=sorted_first.result_id,
                    start_row=2,
                    end_row=4,
                    sorts=(SortKey(column="id", direction="desc"),),
                )
            )
            assert sorted_first.block.rows == ((10,), (9,))
            assert sorted_second.rows == ((8,), (7,))
            json_page = await session.fetch_query_json(
                SnapshotRowRequest(
                    result_id=sorted_first.result_id,
                    start_row=0,
                    end_row=2,
                    sorts=(SortKey(column="id", direction="desc"),),
                )
            )
            assert [json.loads(record)["id"] for record in json_page.records] == [10, 9]
            csv_export = await session.fetch_query_export(
                "csv",
                SnapshotExportRequest(
                    result_id=sorted_first.result_id,
                    sorts=(SortKey(column="id", direction="desc"),),
                ),
            )
            exported_rows = list(csv.reader(io.StringIO(csv_export.content.decode(), newline="")))
            assert exported_rows == [["id"], *[[str(value)] for value in range(10, 0, -1)]]
            parquet_export = await session.fetch_query_export(
                "parquet",
                SnapshotExportRequest(
                    result_id=sorted_first.result_id,
                    sorts=(SortKey(column="id", direction="desc"),),
                ),
            )
            downloaded = tmp_path / "exported.parquet"
            downloaded.write_bytes(parquet_export.content)
            with duckdb.connect(":memory:") as reader:
                assert [row[0] for row in reader.read_parquet(str(downloaded)).fetchall()] == list(range(10, 0, -1))
            limits = await session.run_query(
                QueryRowRequest(
                    sql="SELECT current_setting('memory_limit'), current_setting('max_temp_directory_size')",
                    start_row=0,
                    end_row=1,
                )
            )
            assert limits.block.rows == (("512.0 MiB", "192.0 MiB"),)
            with pytest.raises(InvalidSqlError):
                await session.run_query(QueryRowRequest(sql="SELECT * FROM missing", start_row=0, end_row=1))
            assert session.is_running
        _assert_removed(name)

    asyncio.run(exercise())


def test_container_exports_raw_typed_source_as_a_filtered_sorted_excel_table(
    tmp_path: Path, container_image: str
) -> None:
    source = tmp_path / "typed.parquet"
    with duckdb.connect(":memory:") as writer:
        writer.sql("""
            SELECT i AS id, CASE WHEN i % 2 = 0 THEN 'A' ELSE 'B' END AS status,
                1234567890123456789::BIGINT AS exact_id, 12.34::DECIMAL(8,2) AS amount,
                DATE '2024-01-02' AS day, TIMESTAMP '2024-01-02 03:04:05.123456' AS precise_time,
                true AS active, '=1+1' AS formula_text, repeat('x', 1200) AS note, NULL::VARCHAR AS missing
            FROM range(4) AS t(i)
        """).write_parquet(str(source))

    async def exercise() -> bytes:
        async with ContainerWorkerSession(source, image=container_image) as session:
            result = await session.run_query(QueryRowRequest(sql="SELECT * FROM data", start_row=0, end_row=1))
            assert len(result.block.rows) == 1
            assert result.block.rows[0][8] == "x" * 1024 + "…"
            exported = await session.fetch_query_export(
                "xlsx",
                SnapshotExportRequest(
                    result_id=result.result_id,
                    sorts=(SortKey(column="id", direction="desc"),),
                    filters={"status": ValuesFilter(kind="values", values=("A",))},
                ),
            )
            unrepresentable = await session.run_query(
                QueryRowRequest(sql="SELECT repeat('x', 32768) AS note", start_row=0, end_row=1)
            )
            with pytest.raises(ExcelExportError) as rejected:
                await session.fetch_query_export("xlsx", SnapshotExportRequest(result_id=unrepresentable.result_id))
            assert rejected.value.reason is ExcelExportReason.CELL_LENGTH
            assert rejected.value.status_code == 422
            assert (
                await session.fetch_query_rows(SnapshotRowRequest(result_id=result.result_id, start_row=0, end_row=1))
            ).rows[0][0] == 0
            assert session.is_running
            return exported.content

    content = asyncio.run(exercise())
    ns = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    with ZipFile(io.BytesIO(content)) as workbook:
        assert workbook.testzip() is None
        table = ET.fromstring(workbook.read("xl/tables/table1.xml"))
        assert table.attrib["ref"] == "A1:J3"
        assert [column.attrib["name"] for column in table.findall("s:tableColumns/s:tableColumn", ns)] == [
            "id",
            "status",
            "exact_id",
            "amount",
            "day",
            "precise_time",
            "active",
            "formula_text",
            "note",
            "missing",
        ]
        sheet = ET.fromstring(workbook.read("xl/worksheets/sheet1.xml"))
        cells = {cell.attrib["r"]: cell for cell in sheet.findall("s:sheetData/s:row/s:c", ns)}
        assert [cells[ref].findtext("s:v", namespaces=ns) for ref in ("A2", "A3")] == ["2", "0"]
        assert cells["C2"].attrib["t"] == "s"
        assert cells["D2"].findtext("s:v", namespaces=ns) == "12.34"
        assert cells["G2"].attrib["t"] == "b"
        assert cells["G2"].findtext("s:v", namespaces=ns) == "1"
        assert cells["J2"].find("s:v", ns) is None
        assert sheet.find(".//s:f", ns) is None
        strings = [
            "".join(item.itertext())
            for item in ET.fromstring(workbook.read("xl/sharedStrings.xml")).findall("s:si", ns)
        ]
        for ref, expected in (
            ("C2", "1234567890123456789"),
            ("F2", "2024-01-02 03:04:05.123456"),
            ("H2", "=1+1"),
            ("I2", "x" * 1200),
        ):
            assert strings[int(cells[ref].findtext("s:v", default="-1", namespaces=ns))] == expected
        styles = ET.fromstring(workbook.read("xl/styles.xml"))
        formats = {
            item.attrib["numFmtId"]: item.attrib["formatCode"] for item in styles.findall("s:numFmts/s:numFmt", ns)
        }
        date_style = styles.findall("s:cellXfs/s:xf", ns)[int(cells["E2"].attrib["s"])]
        assert formats[date_style.attrib["numFmtId"]] == "yyyy-mm-dd"
        assert cells["E2"].findtext("s:v", namespaces=ns) == "45293"


def test_excel_cell_budget_fits_the_constrained_worker(tmp_path: Path, container_image: str) -> None:
    source = write_example_parquet(tmp_path / "orders.parquet")

    async def exercise() -> bytes:
        async with ContainerWorkerSession(source, image=container_image) as session:
            result = await session.run_query(
                QueryRowRequest(
                    sql="SELECT i AS id, i % 2 = 0 AS active, (i * 1.25)::DECIMAL(12,2) AS amount, "
                    "DATE '2026-10-17' AS day, md5(i::VARCHAR) || repeat('x', 80) AS note "
                    "FROM range(99999) AS source(i)",
                    start_row=0,
                    end_row=1,
                )
            )
            exported = await session.fetch_query_export("xlsx", SnapshotExportRequest(result_id=result.result_id))
            assert session.is_running
            assert (
                await session.fetch_query_rows(
                    SnapshotRowRequest(result_id=result.result_id, start_row=99998, end_row=99999)
                )
            ).rows[0][0] == 99998
            return exported.content

    with ZipFile(io.BytesIO(asyncio.run(exercise()))) as workbook:
        assert workbook.testzip() is None
        table = ET.fromstring(workbook.read("xl/tables/table1.xml"))
        assert table.attrib["ref"] == "A1:E100000"
        assert workbook.read("xl/worksheets/sheet1.xml").count(b"<row ") == 100000


def test_parquet_export_hits_its_own_file_quota_without_killing_worker(tmp_path: Path, container_image: str) -> None:
    source = write_example_parquet(tmp_path / "orders.parquet")

    async def exercise() -> None:
        async with ContainerWorkerSession(
            source, image=container_image, limits=WorkerLimits(max_export_mib=1)
        ) as session:
            result = await session.run_query(
                QueryRowRequest(
                    sql="SELECT i AS id, md5(i::VARCHAR) AS note FROM range(50000) AS t(i)",
                    start_row=0,
                    end_row=1,
                )
            )
            with pytest.raises(WorkerOutputTooLargeError):
                await session.fetch_query_export("parquet", SnapshotExportRequest(result_id=result.result_id))
            assert session.is_running
            assert (
                await session.fetch_query_rows(SnapshotRowRequest(result_id=result.result_id, start_row=0, end_row=1))
            ).rows[0][0] == 0

    asyncio.run(exercise())


def test_container_queries_csv_with_inferred_string_fallback(tmp_path: Path, container_image: str) -> None:
    source = tmp_path / "orders.csv"
    source.write_text("id,amount,status\n1,10,A\n2,unknown,B\n3,30,A\n", encoding="utf-8")

    async def exercise() -> None:
        async with ContainerWorkerSession(source, image=container_image, reader=CsvReader()) as session:
            schema = await session.fetch_schema()
            assert [(column.name, column.data_type) for column in schema.columns] == [
                ("id", "BIGINT"),
                ("amount", "VARCHAR"),
                ("status", "VARCHAR"),
            ]
            result = await session.run_query(
                QueryRowRequest(
                    sql="SELECT id, amount FROM data WHERE status = 'A' ORDER BY id", start_row=0, end_row=1
                )
            )
            page = await session.fetch_query_rows(
                SnapshotRowRequest(result_id=result.result_id, start_row=1, end_row=2)
            )
            assert result.block.rows == ((1, "10"),)
            assert page.rows == ((3, "30"),)

    asyncio.run(exercise())


def test_container_queries_json_lines_through_the_shared_table(tmp_path: Path, container_image: str) -> None:
    source = tmp_path / "source"
    source.write_text('{"id":1,"status":"A"}\n{"id":2,"status":null}\n', encoding="utf-8")

    async def exercise() -> None:
        async with ContainerWorkerSession(
            source, image=container_image, reader=JsonReader(layout="newline_delimited")
        ) as session:
            schema = await session.fetch_schema()
            assert [(column.name, column.data_type) for column in schema.columns] == [
                ("id", "BIGINT"),
                ("status", "VARCHAR"),
            ]
            result = await session.run_query(
                QueryRowRequest(sql="SELECT id, status FROM data ORDER BY id", start_row=0, end_row=1)
            )
            next_page = await session.fetch_query_rows(
                SnapshotRowRequest(result_id=result.result_id, start_row=1, end_row=2)
            )
            assert result.block.rows == ((1, "A"),)
            assert next_page.rows == ((2, None),)

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("body", "reader"),
    [
        (b"id,status\n1,\xff\n", CsvReader()),
        (b'{"id":1}\nnot-json\n', JsonReader(layout="newline_delimited")),
    ],
)
def test_invalid_file_fails_as_a_source_error_and_removes_its_worker(
    tmp_path: Path, container_image: str, body: bytes, reader: FileReader
) -> None:
    source = tmp_path / "source"
    source.write_bytes(body)
    session = ContainerWorkerSession(source, image=container_image, reader=reader)

    async def exercise() -> None:
        with pytest.raises(InvalidSourceError):
            await session.start()

    asyncio.run(exercise())
    _assert_removed(session.container_name)


def test_container_scratch_quota_stops_writes(tmp_path: Path, container_image: str) -> None:
    source = write_example_parquet(tmp_path / "orders.parquet")

    async def exercise() -> None:
        async with ContainerWorkerSession(source, image=container_image) as session:
            name = session.container_name
            probe = subprocess.run(
                [
                    "docker",
                    "exec",
                    name,
                    "python",
                    "-B",
                    "-c",
                    """import errno
from pathlib import Path
try:
    with Path('/scratch/quota-test').open('wb') as output:
        for _ in range(300):  # 300 MiB must exceed the scratch quota.
            output.write(b'x' * (1024 * 1024))  # 1 MiB per write.
except OSError as error:
    assert error.errno == errno.ENOSPC
else:
    raise AssertionError('Scratch exceeded 256 MiB')
""",
                ],
                text=True,
                capture_output=True,
                check=False,
                timeout=20,
            )
            assert probe.returncode == 0, probe.stdout + probe.stderr
        _assert_removed(name)

    asyncio.run(exercise())


def test_container_truncates_large_cells_and_remains_usable(tmp_path: Path, container_image: str) -> None:
    source = tmp_path / "large-row.parquet"
    writer = duckdb.connect(":memory:")
    try:
        writer.sql(f"SELECT 1 AS id, repeat('x', {MAX_RESPONSE_BYTES}) AS note").write_parquet(str(source))
    finally:
        writer.close()

    async def exercise() -> None:
        async with ContainerWorkerSession(
            source, image=container_image, limits=WorkerLimits(max_export_mib=1)
        ) as session:
            result = await session.run_query(QueryRowRequest(sql="SELECT id, note FROM data", start_row=0, end_row=1))
            assert result.block.rows[0][1] == "x" * 1024 + "…"
            assert (
                await session.fetch_query_values(SnapshotValuesRequest(result_id=result.result_id, column="note"))
                == ValuesTooLong()
            )
            assert (
                await session.fetch_query_rows(SnapshotRowRequest(result_id=result.result_id, start_row=1, end_row=2))
            ).rows == ()
            with pytest.raises(WorkerOutputTooLargeError):
                await session.fetch_query_export("csv", SnapshotExportRequest(result_id=result.result_id))
            assert session.is_running

    asyncio.run(exercise())


def test_container_rejects_wide_schema_without_exiting(tmp_path: Path, container_image: str) -> None:
    source = tmp_path / "wide.parquet"
    columns = ", ".join(f"{index} AS col_{index}" for index in range(MAX_DISPLAY_COLUMNS + 1))
    writer = duckdb.connect(":memory:")
    try:
        writer.sql(f"SELECT {columns}").write_parquet(str(source))
    finally:
        writer.close()

    async def exercise() -> None:
        async with ContainerWorkerSession(source, image=container_image) as session:
            with pytest.raises(WorkerOutputTooLargeError):
                await session.fetch_schema()
            with pytest.raises(WorkerOutputTooLargeError):
                await session.run_query(QueryRowRequest(sql="SELECT * FROM data", start_row=0, end_row=1))
            assert session.is_running

    asyncio.run(exercise())


def test_container_invalid_columns_do_not_close_session(tmp_path: Path, container_image: str) -> None:
    source = write_example_parquet(tmp_path / "orders.parquet")

    async def exercise() -> None:
        async with ContainerWorkerSession(source, image=container_image) as session:
            result = await session.run_query(
                QueryRowRequest(sql="SELECT id, status, amount FROM data", start_row=0, end_row=1)
            )
            for request in (
                SnapshotRowRequest(
                    result_id=result.result_id,
                    start_row=0,
                    end_row=1,
                    sorts=(SortKey(column="missing", direction="asc"),),
                ),
                SnapshotRowRequest(
                    result_id=result.result_id,
                    start_row=0,
                    end_row=1,
                    filters={"missing": ValuesFilter(kind="values", values=("active",))},
                ),
            ):
                with pytest.raises(InvalidSqlError):
                    await session.fetch_query_rows(request)
                assert session.is_running
            for column in ("missing", "amount"):
                with pytest.raises(InvalidSqlError):
                    await session.fetch_query_values(SnapshotValuesRequest(result_id=result.result_id, column=column))
                assert session.is_running
            assert (
                await session.fetch_query_rows(SnapshotRowRequest(result_id=result.result_id, start_row=0, end_row=1))
            ).rows[0][0] == 1

    asyncio.run(exercise())


def test_container_lock_wait_counts_toward_deadline(tmp_path: Path, container_image: str) -> None:
    source = write_example_parquet(tmp_path / "orders.parquet")

    async def exercise() -> None:
        async with ContainerWorkerSession(source, image=container_image) as session:
            async with session._lock:
                with pytest.raises(WorkerTimeoutError, match="waited too long"):
                    await session.fetch_schema(timeout_seconds=0.01)
            assert (await session.fetch_schema()).columns[0].name == "id"

    asyncio.run(exercise())


def test_container_timeout_removes_worker(tmp_path: Path, container_image: str) -> None:
    source = write_example_parquet(tmp_path / "orders.parquet")

    async def exercise() -> None:
        async with ContainerWorkerSession(source, image=container_image) as session:
            name = session.container_name
            with pytest.raises(WorkerTimeoutError):
                await session.run_query(_SLOW_QUERY, timeout_seconds=0.05)
        _assert_removed(name)

    asyncio.run(exercise())


def test_container_cancellation_removes_worker(tmp_path: Path, container_image: str) -> None:
    source = write_example_parquet(tmp_path / "orders.parquet")

    async def exercise() -> None:
        async with ContainerWorkerSession(source, image=container_image) as session:
            name = session.container_name
            pending = asyncio.create_task(session.run_query(_SLOW_QUERY, timeout_seconds=30))
            await asyncio.sleep(0.1)
            assert not pending.done()
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending
        _assert_removed(name)

    asyncio.run(exercise())


def test_cancelled_close_still_removes_container(
    tmp_path: Path, container_image: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = write_example_parquet(tmp_path / "orders.parquet")

    async def exercise() -> None:
        session = await ContainerWorkerSession(source, image=container_image).start()
        name = session.container_name
        started = asyncio.Event()
        release = asyncio.Event()
        original_cleanup = session._lifecycle._cleanup

        async def delayed_cleanup() -> None:
            started.set()
            await release.wait()
            await original_cleanup()

        monkeypatch.setattr(session._lifecycle, "_cleanup", delayed_cleanup)
        closing = asyncio.create_task(session.close())
        try:
            await _wait_for_task_event(closing, started)
            closing.cancel()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await closing
        finally:
            await _finish_test_task(closing, release)
        _assert_removed(name)

    asyncio.run(exercise())


def test_close_retries_failed_container_removal(
    tmp_path: Path, container_image: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = write_example_parquet(tmp_path / "orders.parquet")

    async def exercise() -> None:
        async with ContainerWorkerSession(source, image=container_image) as session:
            original_remove = session._lifecycle._remove_container
            attempts = 0

            async def intermittent_remove() -> bool:
                nonlocal attempts
                attempts += 1
                if attempts == 1:
                    raise WorkerProcessError("Docker control temporarily unavailable")
                return await original_remove()

            monkeypatch.setattr(session._lifecycle, "_remove_container", intermittent_remove)
            with pytest.raises(WorkerProcessError, match="temporarily unavailable"):
                await session.close()
            await session.close()
            assert attempts == 2
            _assert_removed(session.container_name)

    asyncio.run(exercise())


def test_cancelled_start_removes_container_before_create_assignment(
    tmp_path: Path, container_image: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = write_example_parquet(tmp_path / "orders.parquet")

    async def exercise() -> None:
        session = ContainerWorkerSession(source, image=container_image)
        spawned = asyncio.Event()
        release = asyncio.Event()
        original_create = DockerContainers.create

        async def delayed_create(self: DockerContainers, *args: Any, **kwargs: Any) -> DockerContainer:
            container = await original_create(self, *args, **kwargs)
            spawned.set()
            await release.wait()
            return container

        monkeypatch.setattr(DockerContainers, "create", delayed_create)
        starting = asyncio.create_task(session.start())
        try:
            await _wait_for_task_event(starting, spawned)
            starting.cancel()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await starting
        finally:
            await _finish_test_task(starting, release)
        _assert_removed(session.container_name)

    asyncio.run(exercise())


def test_stalled_create_respects_startup_deadline_and_reconciles_late_container(
    tmp_path: Path, container_image: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = write_example_parquet(tmp_path / "orders.parquet")

    async def exercise() -> None:
        session = ContainerWorkerSession(source, image=container_image)
        spawned = asyncio.Event()
        release = asyncio.Event()
        original_create = DockerContainers.create
        original_timeout = asyncio.timeout
        startup_deadline: asyncio.Timeout | None = None

        def track_timeout(delay: float | None) -> asyncio.Timeout:
            nonlocal startup_deadline
            deadline = original_timeout(delay)
            if delay == container_runner._STARTUP_TIMEOUT_SECONDS and startup_deadline is None:
                startup_deadline = deadline
            return deadline

        async def stalled_create(self: DockerContainers, *args: Any, **kwargs: Any) -> DockerContainer:
            container = await original_create(self, *args, **kwargs)
            assert startup_deadline is not None
            # Give Docker its normal creation budget before testing the short stalled-response deadline.
            startup_deadline.reschedule(asyncio.get_running_loop().time() + 0.1)
            spawned.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                await release.wait()
            return container

        monkeypatch.setattr(DockerContainers, "create", stalled_create)
        monkeypatch.setattr(asyncio, "timeout", track_timeout)
        monkeypatch.setattr(lifecycle, "_CREATE_SETTLE_TIMEOUT_SECONDS", 0.1)
        original_remove = session._lifecycle._remove_container
        removal_attempts = 0

        async def intermittent_remove() -> bool:
            nonlocal removal_attempts
            removal_attempts += 1
            if removal_attempts == 2:
                raise WorkerProcessError("Docker control temporarily unavailable")
            return await original_remove()

        monkeypatch.setattr(session._lifecycle, "_remove_container", intermittent_remove)
        starting = asyncio.create_task(session.start())
        try:
            await _wait_for_task_event(starting, spawned)
            with pytest.raises(WorkerTimeoutError, match="did not start"):
                await asyncio.wait_for(asyncio.shield(starting), 10)
        finally:
            await _finish_test_task(starting, release)
        assert session._lifecycle._create_task is not None
        await session._lifecycle._create_task
        await asyncio.sleep(0)
        assert session._lifecycle._late_cleanup_task is not None
        await session._lifecycle._late_cleanup_task
        assert removal_attempts >= 3
        _assert_removed(session.container_name)

    asyncio.run(exercise())


def test_container_forced_exit_is_reported_and_removed(tmp_path: Path, container_image: str) -> None:
    source = write_example_parquet(tmp_path / "orders.parquet")

    async def exercise() -> None:
        async with ContainerWorkerSession(source, image=container_image) as session:
            name = session.container_name
            subprocess.run(["docker", "rm", "-f", name], capture_output=True, check=True)
            with pytest.raises(WorkerProcessError):
                await session.fetch_schema()
        _assert_removed(name)

    asyncio.run(exercise())


def test_missing_container_image_does_not_leave_a_worker(tmp_path: Path, container_image: str) -> None:
    source = write_example_parquet(tmp_path / "orders.parquet")
    missing_image = f"spv-missing:{uuid4().hex}"

    async def exercise() -> None:
        session = ContainerWorkerSession(source, image=missing_image)
        with pytest.raises(WorkerProcessError):
            await session.start()
        _assert_removed(session.container_name)

    asyncio.run(exercise())


def test_task_readiness_wait_propagates_failure_before_the_event() -> None:
    async def exercise() -> None:
        async def fail() -> None:
            raise RuntimeError("Synthetic startup failure")

        pending = asyncio.create_task(fail())
        with pytest.raises(RuntimeError, match="Synthetic startup failure"):
            await _wait_for_task_event(pending, asyncio.Event())

    asyncio.run(exercise())


@pytest.mark.parametrize("case", ["cancelled_start", "stalled_create"])
def test_creation_readiness_propagates_start_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    async def fail_start(self: ContainerWorkerSession) -> ContainerWorkerSession:
        raise WorkerProcessError("Synthetic failure before container readiness")

    monkeypatch.setattr(ContainerWorkerSession, "start", fail_start)
    with pytest.raises(WorkerProcessError, match="Synthetic failure before container readiness"):
        if case == "cancelled_start":
            test_cancelled_start_removes_container_before_create_assignment(tmp_path, "synthetic:unused", monkeypatch)
        else:
            test_stalled_create_respects_startup_deadline_and_reconciles_late_container(
                tmp_path, "synthetic:unused", monkeypatch
            )


def test_task_readiness_wait_rejects_completion_without_the_event() -> None:
    async def exercise() -> None:
        pending = asyncio.create_task(asyncio.sleep(0))
        with pytest.raises(AssertionError, match="before signaling"):
            await _wait_for_task_event(pending, asyncio.Event())

    asyncio.run(exercise())


def _assert_docker_policy(name: str) -> None:
    result = subprocess.run(["docker", "inspect", name], text=True, capture_output=True, check=True)
    details = json.loads(result.stdout)[0]
    host = details["HostConfig"]
    assert host["Memory"] == 1332 * 1024 * 1024  # About 1.3 GiB container memory ceiling.
    assert host["MemorySwap"] == host["Memory"]
    assert host["AutoRemove"] is True
    assert host["PidsLimit"] == 64
    assert host["NanoCpus"] == 2_000_000_000
    assert host["NetworkMode"] == "none"
    assert host["ReadonlyRootfs"] is True
    assert host["CapDrop"] == ["ALL"]
    assert host["SecurityOpt"] == ["no-new-privileges"]
    assert host["LogConfig"]["Type"] == "none"
    assert host["Tmpfs"] == {
        "/scratch": "rw,nosuid,noexec,uid=65532,gid=65532,size=256m",
        "/export": "rw,nosuid,noexec,uid=65532,gid=65532,size=32m",
    }
    mounts = details["Mounts"]
    assert [(mount["Type"], mount["Destination"], mount["RW"]) for mount in mounts] == [
        ("bind", "/input/source", False),
    ]


def _assert_container_isolation(name: str) -> None:
    script = """import errno
import os
import socket
from pathlib import Path
assert os.getuid() == 65532
assert Path('/input/source').is_file()
assert Path('/export').is_dir()
assert not Path('/input/private.txt').exists()
assert Path('/sys/fs/cgroup/memory.max').read_text().strip() == str(1332 * 1024 * 1024)
assert Path('/sys/fs/cgroup/memory.swap.max').read_text().strip() == '0'
assert Path('/sys/fs/cgroup/pids.max').read_text().strip() == '64'
assert 'NoNewPrivs:\\t1' in Path('/proc/self/status').read_text()
try:
    socket.create_connection(('1.1.1.1', 53), timeout=0.2)
except OSError as error:
    assert error.errno in (errno.ENETUNREACH, errno.EHOSTUNREACH)
else:
    raise AssertionError('External network was reachable')
"""
    probe = subprocess.run(
        ["docker", "exec", name, "python", "-B", "-c", script],
        text=True,
        capture_output=True,
        check=False,
        timeout=10,
    )
    assert probe.returncode == 0, probe.stdout + probe.stderr


def _assert_removed(name: str) -> None:
    result = subprocess.run(
        ["docker", "ps", "-a", "--filter", f"name=^{name}$", "--format", "{{.Names}}"],
        text=True,
        capture_output=True,
        check=True,
    )
    assert not result.stdout.strip(), result.stdout
