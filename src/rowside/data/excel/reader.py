"""Worker-facing Excel reader protocol (`ExcelReader`) and factory (`open_excel_reader`).

Keeps `openpyxl` and archive internals behind a small contract so worker
command dispatch never imports workbook libraries directly.
"""

from contextlib import AbstractContextManager
from pathlib import Path
from typing import Protocol

import duckdb

from rowside.domain.workbook import (
    WorkbookCatalog,
    WorkbookDataset,
    WorkbookInspection,
    WorkbookPreview,
    WorkbookPreviewRequest,
    WorkbookSelection,
)


class ExcelReader(Protocol):
    """Inspect and materialize one workbook without exposing library objects."""

    def catalog(self) -> WorkbookCatalog:
        """Return the bounded worksheet and native Table catalog."""
        ...

    def preview(self, request: WorkbookPreviewRequest) -> WorkbookPreview:
        """Read one source window with its original coordinates."""
        ...

    def inspect(self, selection: WorkbookSelection) -> WorkbookInspection:
        """Inspect full-selection types without consuming a dataset slot."""
        ...

    def materialize(self, selection: WorkbookSelection) -> WorkbookDataset:
        """Validate and publish an immutable dataset within admission limits."""
        ...

    def stage(self, selection: WorkbookSelection) -> AbstractContextManager[WorkbookDataset]:
        """Roll back a newly imported dataset if the enclosing operation fails."""
        ...

    def bind(self, dataset_id: str | None) -> WorkbookDataset:
        """Bind a known dataset to data inside the serialized worker command."""
        ...

    def close(self) -> None:
        """Release reader-owned file and parser resources."""
        ...


def open_excel_reader(path: Path, connection: duckdb.DuckDBPyConnection) -> ExcelReader:
    """Open an `OpenpyxlExcelReader` bound to `path` and the worker's DuckDB `connection`."""
    from rowside.data.excel.openpyxl_reader import OpenpyxlExcelReader

    return OpenpyxlExcelReader(path, connection)
