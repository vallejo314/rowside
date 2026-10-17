"""Check explicit source readers under the worker's file restrictions."""

from pathlib import Path

import duckdb
import pytest

from slack_parquet_viewer.data.duckdb_connection import open_restricted_source_connection
from slack_parquet_viewer.data.file_reader import read_file_relation
from slack_parquet_viewer.domain.source_reader import CsvReader, ParquetReader


def test_csv_reader_keeps_header_names_and_falls_back_to_string_per_column(tmp_path: Path) -> None:
    path = tmp_path / "orders.csv"
    path.write_text("id,quantity,status\n1,10,A\n2,unknown,B\n", encoding="utf-8")

    with open_restricted_source_connection(path) as connection:
        relation = read_file_relation(path, CsvReader(), connection=connection)
        assert relation.columns == ["id", "quantity", "status"]
        assert [str(value) for value in relation.types] == ["BIGINT", "VARCHAR", "VARCHAR"]
        assert relation.fetchall() == [(1, "10", "A"), (2, "unknown", "B")]


def test_csv_reader_cannot_read_another_file(tmp_path: Path) -> None:
    allowed = tmp_path / "allowed.csv"
    denied = tmp_path / "denied.csv"
    allowed.write_text("id\n1\n", encoding="utf-8")
    denied.write_text("id\n2\n", encoding="utf-8")

    with open_restricted_source_connection(allowed) as connection:
        assert read_file_relation(allowed, CsvReader(), connection=connection).fetchall() == [(1,)]
        with pytest.raises(duckdb.PermissionException):
            read_file_relation(denied, CsvReader(), connection=connection).fetchall()


def test_csv_reader_rejects_rows_that_do_not_match_the_first_header(tmp_path: Path) -> None:
    path = tmp_path / "bad.csv"
    path.write_text("id,status\n1,A\n2,B,extra\n", encoding="utf-8")

    with open_restricted_source_connection(path) as connection:
        with pytest.raises(duckdb.InvalidInputException):
            read_file_relation(path, CsvReader(), connection=connection).fetchall()


def test_csv_reader_keeps_quoted_commas_inside_one_field(tmp_path: Path) -> None:
    path = tmp_path / "quoted.csv"
    path.write_text('id,note\n1,"hello, world"\n', encoding="utf-8")

    with open_restricted_source_connection(path) as connection:
        assert read_file_relation(path, CsvReader(), connection=connection).fetchall() == [(1, "hello, world")]


def test_parquet_reader_still_uses_the_assigned_file(tmp_path: Path) -> None:
    path = tmp_path / "orders.parquet"
    with duckdb.connect(":memory:") as writer:
        writer.sql("SELECT 3 AS id").write_parquet(str(path))

    with open_restricted_source_connection(path) as connection:
        assert read_file_relation(path, ParquetReader(), connection=connection).fetchall() == [(3,)]
