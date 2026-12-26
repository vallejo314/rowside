"""Synthetic Parquet, CSV, JSON, and XLSX demo fixture commands.

Wraps the shared fixture writers in `rowside.demo.fixtures` for smoke checks
and the `rowside generate-demo-files` subcommand.
"""

import argparse
from collections.abc import Sequence
from pathlib import Path

from rowside.demo.fixtures.orders import write_example_csv, write_example_json, write_example_parquet
from rowside.demo.fixtures.paths import (
    DEFAULT_CSV_FIXTURE_PATH,
    DEFAULT_FIXTURE_PATH,
    DEFAULT_JSON_FIXTURE_PATH,
    DEFAULT_XLSX_FIXTURE_PATH,
)
from rowside.demo.fixtures.workbook import write_example_workbook
from rowside.domain.file_format import FileFormat

_FILENAMES: dict[FileFormat, str] = {
    FileFormat.PARQUET: DEFAULT_FIXTURE_PATH.name,
    FileFormat.CSV: DEFAULT_CSV_FIXTURE_PATH.name,
    FileFormat.JSON: DEFAULT_JSON_FIXTURE_PATH.name,
    FileFormat.XLSX: DEFAULT_XLSX_FIXTURE_PATH.name,
}


def generate_demo_files(output_dir: Path, *, formats: Sequence[FileFormat] = tuple(FileFormat)) -> tuple[Path, ...]:
    """Generate synthetic demo files for `formats` inside `output_dir`.

    Creates `output_dir` if needed, writes each format under its canonical
    filename (`example-orders.{parquet,csv,json}` and `example-workbook.xlsx`),
    deduplicates repeated entries in order, and returns the written paths.

    Raises:
        ValueError: If `formats` is empty or contains an unsupported format.
    """
    selected = tuple(dict.fromkeys(formats))
    if not selected:
        raise ValueError("Select at least one demo file format")
    output_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for file_format in selected:
        target = output_dir / _FILENAMES[file_format]
        written.append(_write_fixture(file_format, target))
    return tuple(written)


def run_generate_demo_files(argv: Sequence[str] | None = None, *, prog: str = "rowside generate-demo-files") -> int:
    """Parse CLI flags and write synthetic demo fixtures, returning `0`.

    Defaults `--output-dir` to `DEFAULT_FIXTURE_PATH.parent` (`data`) and
    writes all four formats unless one or more `--format` flags are passed.
    """
    parser = argparse.ArgumentParser(
        prog=prog, description="Generate synthetic Parquet, CSV, JSON, and XLSX demo fixtures"
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_FIXTURE_PATH.parent,
        help=f"Destination directory (default: {DEFAULT_FIXTURE_PATH.parent})",
    )
    parser.add_argument(
        "--format",
        dest="formats",
        action="append",
        type=FileFormat,
        choices=list(FileFormat),
        help="Fixture format to generate (repeatable; defaults to all formats)",
    )
    args = parser.parse_args(argv)
    formats: Sequence[FileFormat] = tuple(args.formats) if args.formats else tuple(FileFormat)
    written = generate_demo_files(args.output_dir, formats=formats)
    for path in written:
        print(f"Wrote {path} ({path.stat().st_size} bytes)")
    return 0


def _write_fixture(file_format: FileFormat, destination: Path) -> Path:
    if file_format is FileFormat.PARQUET:
        return write_example_parquet(destination)
    if file_format is FileFormat.CSV:
        return write_example_csv(destination)
    if file_format is FileFormat.JSON:
        return write_example_json(destination)
    if file_format is FileFormat.XLSX:
        return write_example_workbook(destination)
    raise ValueError("Unsupported fixture format")
