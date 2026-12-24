"""Check synthetic demo fixture generation via helper and CLI."""

from pathlib import Path

import pytest

from rowside.domain.file_format import FileFormat
from rowside.ops.demo_files import generate_demo_files, run_generate_demo_files


def test_generate_demo_files_writes_all_supported_formats(tmp_path: Path) -> None:
    written = generate_demo_files(tmp_path / "fixtures")

    assert [path.name for path in written] == [
        "example-orders.parquet",
        "example-orders.csv",
        "example-orders.json",
        "example-workbook.xlsx",
    ]
    assert all(path.is_file() and path.stat().st_size > 0 for path in written)


def test_generate_demo_files_deduplicates_subset_and_rejects_empty(tmp_path: Path) -> None:
    written = generate_demo_files(tmp_path, formats=(FileFormat.CSV, FileFormat.XLSX, FileFormat.CSV))
    assert [path.name for path in written] == ["example-orders.csv", "example-workbook.xlsx"]
    with pytest.raises(ValueError, match="at least one"):
        generate_demo_files(tmp_path, formats=())


def test_generate_demo_files_cli_writes_requested_formats(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out_dir = tmp_path / "demo"
    code = run_generate_demo_files(["--output-dir", str(out_dir), "--format", "parquet", "--format", "json"])
    assert code == 0
    assert (out_dir / "example-orders.parquet").is_file()
    assert (out_dir / "example-orders.json").is_file()
    assert not (out_dir / "example-orders.csv").exists()
    stdout = capsys.readouterr().out
    assert "example-orders.parquet" in stdout
    assert "example-orders.json" in stdout
