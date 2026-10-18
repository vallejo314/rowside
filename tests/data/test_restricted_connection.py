"""Check source isolation and display behavior on the shared SQL path."""

from pathlib import Path

import duckdb
import pytest

from slack_parquet_viewer.data.duckdb_connection import open_restricted_source_connection
from slack_parquet_viewer.data.file_reader import read_file_relation
from slack_parquet_viewer.data.snapshot_query import fetch_snapshot_rows, fetch_snapshot_values
from slack_parquet_viewer.data.sql_snapshot import SqlSnapshotCache
from slack_parquet_viewer.domain.row_request import RowRequest
from slack_parquet_viewer.domain.source_reader import ParquetReader
from slack_parquet_viewer.domain.string_filter import MAX_PICKER_VALUE_CHARACTERS, ValuesTooLong


def test_restricted_connection_reads_only_its_selected_file(tmp_path: Path) -> None:
    allowed = tmp_path / "allowed.parquet"
    denied = tmp_path / "denied.parquet"
    with duckdb.connect(":memory:") as writer:
        writer.sql("SELECT 1 AS id").write_parquet(str(allowed))
        writer.sql("SELECT 2 AS id").write_parquet(str(denied))

    with open_restricted_source_connection(allowed) as connection:
        read_file_relation(allowed, ParquetReader(), connection=connection).create_view("data")
        cache = SqlSnapshotCache(connection)
        snapshot = cache.create("SELECT id FROM data")
        assert fetch_snapshot_rows(RowRequest(start_row=0, end_row=1), snapshot, connection=connection).rows == ((1,),)
        with pytest.raises(duckdb.PermissionException):
            connection.execute("SELECT * FROM read_parquet(?)", [str(denied)])
        with pytest.raises(duckdb.InvalidInputException):
            connection.execute("SET allowed_paths = ?", [[str(denied)]])
        cache.close()


def test_restricted_connection_locks_resource_limits(tmp_path: Path) -> None:
    with open_restricted_source_connection(tmp_path / "allowed.parquet") as connection:
        settings = connection.execute(
            """SELECT current_setting('threads'),
                      current_setting('memory_limit'),
                      current_setting('max_temp_directory_size')"""
        ).fetchone()
        assert settings == (2, "1.0 GiB", "1.0 GiB")
        with pytest.raises(duckdb.InvalidInputException):
            connection.execute("SET memory_limit = '2GiB'")
        assert connection.execute(
            "SELECT current_setting('autoinstall_known_extensions'), current_setting('autoload_known_extensions')"
        ).fetchone() == (False, False)
        with pytest.raises(duckdb.InvalidInputException):
            connection.execute("SET autoload_known_extensions = true")

    with open_restricted_source_connection(
        tmp_path / "allowed.parquet", memory_limit="512MiB", temp_limit="192MiB"
    ) as connection:
        settings = connection.execute(
            "SELECT current_setting('memory_limit'), current_setting('max_temp_directory_size')"
        ).fetchone()
        assert settings == ("512.0 MiB", "192.0 MiB")
        with pytest.raises(duckdb.InvalidInputException):
            connection.execute("SET memory_limit = '1GiB'")


def test_restricted_connection_uses_private_spill_directory(tmp_path: Path) -> None:
    spill_directory = tmp_path / "scratch" / "duckdb-spill"
    with open_restricted_source_connection(tmp_path / "allowed.parquet", temp_directory=spill_directory) as connection:
        setting = connection.execute("SELECT current_setting('temp_directory')").fetchone()
        assert setting == (str(spill_directory.resolve()),)
        with pytest.raises(duckdb.InvalidInputException):
            connection.execute("SET temp_directory = 'other'")


def test_snapshot_displays_special_values_without_losing_large_integers(tmp_path: Path) -> None:
    path = tmp_path / "special-values.parquet"
    with duckdb.connect(":memory:") as writer:
        writer.sql(
            """SELECT 1 AS id, unhex('00FF') AS payload,
                      '550e8400-e29b-41d4-a716-446655440000'::UUID AS token,
                      'NaN'::DOUBLE AS reading,
                      9007199254740993::BIGINT AS large_id,
                      [1, 2] AS details,
                      repeat('x', 2000) AS note"""
        ).write_parquet(str(path))

    with open_restricted_source_connection(path) as connection:
        read_file_relation(path, ParquetReader(), connection=connection).create_view("data")
        cache = SqlSnapshotCache(connection)
        snapshot = cache.create("SELECT * FROM data")
        block = fetch_snapshot_rows(RowRequest(start_row=0, end_row=1), snapshot, connection=connection)
        assert block.rows[0] == (
            1,
            "[binary: 2 bytes]",
            "550e8400-e29b-41d4-a716-446655440000",
            "NaN",
            "9007199254740993",
            "[1, 2]",
            "x" * 1024 + "…",
        )
        assert '"9007199254740993"' in block.model_dump_json()
        cache.close()


def test_snapshot_picker_never_offers_a_truncated_choice(tmp_path: Path) -> None:
    path = tmp_path / "choices.parquet"
    with duckdb.connect(":memory:") as writer:
        writer.sql(
            f"SELECT repeat('x', {MAX_PICKER_VALUE_CHARACTERS + 1}) || 'A' AS label "
            f"UNION ALL SELECT repeat('x', {MAX_PICKER_VALUE_CHARACTERS + 1}) || 'B'"
        ).write_parquet(str(path))

    with open_restricted_source_connection(path) as connection:
        read_file_relation(path, ParquetReader(), connection=connection).create_view("data")
        cache = SqlSnapshotCache(connection)
        snapshot = cache.create("SELECT label FROM data")
        assert fetch_snapshot_values("label", snapshot, connection=connection) == ValuesTooLong()
        cache.close()
