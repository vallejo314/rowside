"""Read-only `openpyxl` implementation of `ExcelReader` (`OpenpyxlExcelReader`).

Validates `.xlsx` packages through `WorkbookArchive`, previews bounded windows,
infers SQL column types across full selections, and imports admitted selections
into immutable DuckDB temp tables.
"""

from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import timedelta
from itertools import islice
from pathlib import Path
from typing import cast
from uuid import uuid4

import duckdb
from openpyxl import load_workbook
from openpyxl.cell.read_only import EmptyCell, ReadOnlyCell
from openpyxl.utils.datetime import CALENDAR_MAC_1904
from openpyxl.worksheet._read_only import ReadOnlyWorksheet

from rowside.data.excel.archive import CellMetadata, WorkbookArchive, workbook_errors
from rowside.data.excel.coordinates import range_address
from rowside.data.excel.values import (
    ExcelSqlType,
    ExcelValue,
    combined_type,
    normalize_value,
    preview_text,
    text_value,
    typed_value,
    unique_headers,
    value_type,
)
from rowside.data.row_display import display_value
from rowside.data.sql_identifiers import quoted_identifier
from rowside.domain.schema import Column
from rowside.domain.workbook import (
    FORMULA_CACHE_NOTICE,
    MAX_DATASET_BYTES,
    MAX_DATASET_CELLS,
    MAX_DATASET_COLUMNS,
    MAX_DATASETS,
    MAX_EXCEL_COLUMNS,
    MAX_EXCEL_ROWS,
    MAX_REGISTRY_BYTES,
    MAX_REGISTRY_CELLS,
    CellRectangle,
    WorkbookCatalog,
    WorkbookDataset,
    WorkbookError,
    WorkbookInspection,
    WorkbookPreview,
    WorkbookPreviewCell,
    WorkbookPreviewRequest,
    WorkbookSelection,
)

_MAX_INSPECTION_BYTES = 768 * 1024
_INSERT_BATCH_ROWS = 512


@dataclass(frozen=True)
class _DatasetEntry:
    """Track an admitted SQL table and its contribution to registry limits."""

    result: WorkbookDataset
    table_name: str
    cells: int
    content_bytes: int


@dataclass(frozen=True)
class _SelectedRegion:
    """Describe the selected rectangle and its header and totals interpretation."""

    rectangle: CellRectangle
    header_rows: int
    totals_rows: int
    declared_headers: tuple[str, ...] | None


@dataclass(frozen=True)
class _ColumnScan:
    """Keep inferred types and content accounting from the complete selection."""

    headers: tuple[str, ...]
    kinds: tuple[ExcelSqlType, ...]
    content_bytes: int
    notices: tuple[str, ...]


@dataclass(frozen=True)
class _SelectionProfile:
    """Keep inspection results with the inputs needed to materialize the selection."""

    inspection: WorkbookInspection
    worksheet: ReadOnlyWorksheet
    header_rows: int
    totals_rows: int
    kinds: tuple[ExcelSqlType, ...]
    content_bytes: int
    metadata: CellMetadata


class OpenpyxlExcelReader:
    """Read-only workbook reader and bounded per-worker DuckDB dataset registry.

    Validates the `.xlsx` archive before opening `openpyxl` with
    `read_only=True, data_only=True, keep_links=False` (reading saved formula
    results without recalculating). Tracks admitted datasets against
    `MAX_DATASETS`, `MAX_REGISTRY_CELLS`, and `MAX_REGISTRY_BYTES` and drops
    partially created temp tables on failure.
    """

    def __init__(self, path: Path, connection: duckdb.DuckDBPyConnection) -> None:
        """Validate the archive and open the read-only workbook, closing handles on failure."""
        self._connection = connection
        self._datasets: dict[str, _DatasetEntry] = {}
        self._selections: dict[str, str] = {}
        with workbook_errors(), ExitStack() as cleanup:
            self._archive = WorkbookArchive(path)
            cleanup.callback(self._archive.close)
            self._source_stream = path.open("rb")
            cleanup.callback(self._source_stream.close)
            self._workbook = load_workbook(self._source_stream, read_only=True, data_only=True, keep_links=False)
            cleanup.pop_all()

    def catalog(self) -> WorkbookCatalog:
        """Return the workbook's validated worksheet and native Table catalog."""
        return self._archive.catalog

    def preview(self, request: WorkbookPreviewRequest) -> WorkbookPreview:
        """Read a bounded coordinate window with clipped text, merge ranges, and formula flags.

        Clamps the window to Excel's sheet limits and marks each cell with
        `formula`, `missing_cache`, `error`, and `truncated` indicators without
        allocating a dataset slot.
        """
        sheet = self._archive.sheet(request.sheet_id)
        rectangle = CellRectangle(
            top=request.top,
            left=request.left,
            bottom=min(MAX_EXCEL_ROWS, request.top + request.rows - 1),
            right=min(MAX_EXCEL_COLUMNS, request.left + request.columns - 1),
        )
        with workbook_errors():
            metadata = self._archive.read_cell_metadata(
                request.sheet_id, rectangle, include_epoch_day=self._workbook.epoch == CALENDAR_MAC_1904
            )
            formulas = metadata.formulas
            worksheet = cast(ReadOnlyWorksheet, self._workbook[sheet.name])
            rows: list[tuple[WorkbookPreviewCell, ...]] = []
            for row_index, row in enumerate(self._cells(worksheet, rectangle), rectangle.top):
                cells: list[WorkbookPreviewCell] = []
                for column_index, cell in enumerate(row, rectangle.left):
                    coordinate = (row_index, column_index)
                    value = self._cell_value(cell, coordinate, metadata)
                    display = text_value(value) if isinstance(value, timedelta) else display_value(value)
                    truncated = False
                    if isinstance(display, str):
                        display, truncated = preview_text(display)
                    cells.append(
                        WorkbookPreviewCell(
                            value=display,
                            formula=coordinate in formulas,
                            missing_cache=formulas.get(coordinate) is False,
                            error=cell.data_type == "e",
                            truncated=truncated,
                        )
                    )
                rows.append(tuple(cells))
            return WorkbookPreview(
                rectangle=rectangle,
                rows=tuple(rows),
                merges=tuple(merge for merge in self._archive.merges[request.sheet_id] if rectangle.intersects(merge)),
            )

    def inspect(self, selection: WorkbookSelection) -> WorkbookInspection:
        """Validate and infer SQL column types for `selection` without creating a DuckDB table.

        Rejects selections exceeding 500,000 cells, 200 columns, 16 MiB of
        content and headers, or 768 KiB of inspection metadata, as well as
        merged-cell intersections, missing cached formula values, and Excel
        error cells (`WorkbookError`).
        """
        return self._profile(selection).inspection

    def materialize(self, selection: WorkbookSelection) -> WorkbookDataset:
        """Import `selection` into a typed DuckDB temp table or return an identical cached dataset.

        Canonicalizes `has_headers=True` for native Tables when deduplicating
        selections. Enforces `MAX_DATASETS`, `MAX_REGISTRY_CELLS`, and
        `MAX_REGISTRY_BYTES`, streams rows in 512-row batches, and maps DuckDB
        write failures to `WorkbookError("limit", ...)`.
        """
        canonical = (
            selection.model_copy(update={"has_headers": True}) if selection.table_name is not None else selection
        )
        key = canonical.model_dump_json()
        existing = self._selections.get(key)
        if existing is not None:
            return self._datasets[existing].result
        if len(self._datasets) >= MAX_DATASETS:
            raise WorkbookError(
                "limit",
                "Workbook has reached its selection limit; reuse a previously imported Table or range",
            )
        profile = self._profile(selection)
        rectangle = profile.inspection.rectangle
        if sum(entry.cells for entry in self._datasets.values()) + rectangle.cells > MAX_REGISTRY_CELLS:
            raise WorkbookError("limit", "Workbook selections exceed the shared one-million-cell limit")
        if sum(entry.content_bytes for entry in self._datasets.values()) + profile.content_bytes > MAX_REGISTRY_BYTES:
            raise WorkbookError("limit", "Workbook selections exceed the shared 32 MiB content limit")
        dataset_id = uuid4().hex
        table_name = f"spv_dataset_{dataset_id}"
        result = WorkbookDataset(dataset_id=dataset_id, **profile.inspection.model_dump())
        try:
            with workbook_errors():
                self._create_table(table_name, profile)
        except duckdb.Error as error:
            raise WorkbookError("limit", "Workbook selection could not be imported within worker limits") from error
        self._datasets[dataset_id] = _DatasetEntry(
            result=result,
            table_name=table_name,
            cells=rectangle.cells,
            content_bytes=profile.content_bytes,
        )
        self._selections[key] = dataset_id
        return result

    def bind(self, dataset_id: str | None) -> WorkbookDataset:
        """Point the `data` temp view at `dataset_id` for the current command.

        Raises `WorkbookError("selection_required", ...)` if `dataset_id` is
        `None`, or `WorkbookError("expired_dataset", ...)` if unknown.
        """
        if dataset_id is None:
            raise WorkbookError("selection_required", "Choose an Excel Table or cell range first")
        entry = self._datasets.get(dataset_id)
        if entry is None:
            raise WorkbookError("expired_dataset", "Workbook selection expired; choose the Table or range again")
        self._connection.execute(
            f"CREATE OR REPLACE TEMP VIEW data AS SELECT * FROM {quoted_identifier(entry.table_name)}"
        )
        return entry.result

    @contextmanager
    def stage(self, selection: WorkbookSelection) -> Iterator[WorkbookDataset]:
        """Materialize `selection` and roll back new imports if the enclosing block raises.

        Leaves previously cached selections intact when a later operation fails.
        """
        existing = set(self._datasets)
        dataset = self.materialize(selection)
        try:
            yield dataset
        except BaseException:
            if dataset.dataset_id not in existing:
                entry = self._datasets.pop(dataset.dataset_id)
                self._selections = {
                    key: value for key, value in self._selections.items() if value != dataset.dataset_id
                }
                self._connection.execute(f"DROP TABLE {quoted_identifier(entry.table_name)}")
            raise

    def close(self) -> None:
        """Close the workbook, source stream, and archive; DuckDB owns the temp tables."""
        try:
            self._workbook.close()
        finally:
            try:
                self._source_stream.close()
            finally:
                self._archive.close()

    def _profile(self, selection: WorkbookSelection) -> _SelectionProfile:
        """Validate a selection and collect the inputs for materialization."""
        sheet = self._archive.sheet(selection.sheet_id)
        region = self._selection(selection)
        rectangle = region.rectangle
        if rectangle.cells > MAX_DATASET_CELLS or rectangle.width > MAX_DATASET_COLUMNS:
            raise WorkbookError("limit", "Select at most 500,000 cells and 200 columns")
        for merge in self._archive.merges[selection.sheet_id]:
            if rectangle.intersects(merge):
                raise WorkbookError(
                    "merged_cells",
                    f"Selection intersects merged cells at {range_address(merge)}; choose an unmerged range",
                )
        with workbook_errors():
            validation_top = rectangle.top + (region.header_rows if region.declared_headers is not None else 0)
            validation_bottom = rectangle.bottom - region.totals_rows
            metadata = (
                self._archive.read_cell_metadata(
                    selection.sheet_id,
                    CellRectangle(
                        top=validation_top,
                        bottom=validation_bottom,
                        left=rectangle.left,
                        right=rectangle.right,
                    ),
                    include_epoch_day=self._workbook.epoch == CALENDAR_MAC_1904,
                )
                if validation_top <= validation_bottom
                else CellMetadata()
            )
            formulas = metadata.formulas
            missing = list(
                islice((_cell_address(row, column) for (row, column), present in formulas.items() if not present), 8)
            )
            if missing:
                raise WorkbookError(
                    "missing_cache",
                    "Formula results are missing at "
                    + ", ".join(missing[:8])
                    + ". Recalculate, save, and upload the workbook again.",
                )
            worksheet = cast(ReadOnlyWorksheet, self._workbook[sheet.name])
            scan = self._inspect(worksheet, region, metadata)
            columns = tuple(
                Column(name=name, data_type=kind) for name, kind in zip(scan.headers, scan.kinds, strict=True)
            )
            result = WorkbookInspection(
                sheet_name=sheet.name,
                rectangle=rectangle,
                columns=columns,
                row_count=rectangle.height - region.header_rows - region.totals_rows,
                warnings=(FORMULA_CACHE_NOTICE, *scan.notices),
            )
            if len(result.model_dump_json().encode("utf-8")) > _MAX_INSPECTION_BYTES:
                raise WorkbookError(
                    "limit", "Selection column metadata exceeds the preview limit; choose fewer columns"
                )
        return _SelectionProfile(
            inspection=result,
            worksheet=worksheet,
            header_rows=region.header_rows,
            totals_rows=region.totals_rows,
            kinds=scan.kinds,
            content_bytes=scan.content_bytes,
            metadata=metadata,
        )

    def _selection(self, selection: WorkbookSelection) -> _SelectedRegion:
        """Resolve native Table metadata or the custom range's header setting."""
        sheet = self._archive.sheet(selection.sheet_id)
        if selection.table_name is not None:
            for table in sheet.tables:
                if table.name == selection.table_name:
                    return _SelectedRegion(
                        rectangle=table.rectangle,
                        header_rows=table.header_rows,
                        totals_rows=table.totals_rows,
                        declared_headers=table.columns,
                    )
            raise WorkbookError("invalid_selection", "Table is unavailable; choose another Table")
        assert selection.rectangle is not None
        return _SelectedRegion(
            rectangle=selection.rectangle,
            header_rows=int(selection.has_headers),
            totals_rows=0,
            declared_headers=None,
        )

    def _inspect(
        self,
        worksheet: ReadOnlyWorksheet,
        region: _SelectedRegion,
        metadata: CellMetadata,
    ) -> _ColumnScan:
        """Scan data rows for column types, normalized names and retained text size.

        Native Table column names come from catalog metadata; custom-range
        headers come from the first row when enabled. Headers and totals are
        excluded from type inference. Normalized names count toward the
        content-byte limit.
        """
        rectangle = region.rectangle
        header_values: tuple[ExcelValue, ...] = (
            tuple(region.declared_headers) if region.declared_headers is not None else (None,) * rectangle.width
        )
        kinds: list[ExcelSqlType | None] = [None] * rectangle.width
        seen_types: list[set[ExcelSqlType]] = [set() for _ in kinds]
        unsafe_double: list[bool] = [False] * rectangle.width
        content_bytes = 0
        for row_index, row in enumerate(self._cells(worksheet, rectangle)):
            if row_index >= rectangle.height - region.totals_rows:
                continue
            if row_index == 0 and region.header_rows and region.declared_headers is not None:
                continue
            values = self._values(row, rectangle.top + row_index, rectangle.left, metadata)
            if row_index == 0 and region.header_rows:
                if region.declared_headers is None:
                    header_values = values
                continue
            for index, value in enumerate(values):
                kind = value_type(value)
                if kind is not None:
                    seen_types[index].add(kind)
                kinds[index] = combined_type(kinds[index], kind)
                if isinstance(value, int) and not isinstance(value, bool) and int(float(value)) != value:
                    unsafe_double[index] = True
                content_bytes += len((text_value(value) or "").encode("utf-8"))
            if content_bytes > MAX_DATASET_BYTES:
                raise WorkbookError("limit", "Selected cell content exceeds 16 MiB")
        headers, header_notices = unique_headers(header_values)
        content_bytes += sum(len(name.encode("utf-8")) for name in headers)
        if content_bytes > MAX_DATASET_BYTES:
            raise WorkbookError("limit", "Selected cell content and headers exceed 16 MiB")
        for index, kind in enumerate(kinds):
            if kind == "DOUBLE" and unsafe_double[index]:
                kinds[index] = "VARCHAR"
        mixed_notices = tuple(
            f"Column {headers[index]!r} contains mixed cell types and was imported as text."
            for index, kind in enumerate(kinds)
            if kind == "VARCHAR" and len(seen_types[index]) > 1
        )
        return _ColumnScan(
            headers=headers,
            kinds=tuple(kind or "VARCHAR" for kind in kinds),
            content_bytes=content_bytes,
            notices=(*header_notices, *mixed_notices),
        )

    def _create_table(self, table_name: str, profile: _SelectionProfile) -> None:
        columns = profile.inspection.columns
        rectangle = profile.inspection.rectangle
        kinds = profile.kinds
        definitions = ", ".join(f"{quoted_identifier(column.name)} {column.data_type}" for column in columns)
        self._connection.execute(f"CREATE TEMP TABLE {quoted_identifier(table_name)} ({definitions})")
        try:
            batch: list[tuple[ExcelValue, ...]] = []
            for row_index, row in enumerate(self._cells(profile.worksheet, rectangle)):
                if row_index < profile.header_rows or row_index >= rectangle.height - profile.totals_rows:
                    continue
                values = self._values(row, rectangle.top + row_index, rectangle.left, profile.metadata)
                batch.append(tuple(typed_value(value, kind) for value, kind in zip(values, kinds, strict=True)))
                if len(batch) >= _INSERT_BATCH_ROWS:
                    self._insert(table_name, batch, kinds)
                    batch.clear()
            if batch:
                self._insert(table_name, batch, kinds)
        except BaseException:
            self._connection.execute(f"DROP TABLE {quoted_identifier(table_name)}")
            raise

    def _insert(self, table_name: str, batch: list[tuple[ExcelValue, ...]], kinds: tuple[ExcelSqlType, ...]) -> None:
        expressions = ", ".join(f"unnest(?::{kind}[])" for kind in kinds)
        values = [list(column) for column in zip(*batch, strict=True)]
        self._connection.execute(f"INSERT INTO {quoted_identifier(table_name)} SELECT {expressions}", values)

    def _cells(
        self, worksheet: ReadOnlyWorksheet, rectangle: CellRectangle
    ) -> Iterator[tuple[ReadOnlyCell | EmptyCell, ...]]:
        rows = cast(
            Iterator[tuple[ReadOnlyCell | EmptyCell, ...]],
            worksheet.iter_rows(
                min_row=rectangle.top,
                max_row=rectangle.bottom,
                min_col=rectangle.left,
                max_col=rectangle.right,
            ),
        )
        try:
            for _ in range(rectangle.height):
                row = next(rows, ())
                yield row + (EmptyCell(),) * (rectangle.width - len(row))
        finally:
            close = getattr(rows, "close", None)
            if close is not None:
                close()

    def _values(
        self, row: tuple[ReadOnlyCell | EmptyCell, ...], row_index: int, left: int, metadata: CellMetadata
    ) -> tuple[ExcelValue, ...]:
        values: list[ExcelValue] = []
        for column, cell in enumerate(row, left):
            if cell.data_type == "e":
                raise WorkbookError(
                    "cell_error",
                    f"Selected cells contain an Excel error at {_cell_address(row_index, column)}; "
                    "correct it and upload again",
                )
            values.append(self._cell_value(cell, (row_index, column), metadata))
        return tuple(values)

    def _cell_value(
        self, cell: ReadOnlyCell | EmptyCell, coordinate: tuple[int, int], metadata: CellMetadata
    ) -> ExcelValue:
        """Restore selected-cell text and use provenance for 1904 day-zero dates."""
        value = metadata.text_values.get(coordinate, cell.value)
        if value is None and (cell.data_type == "str" or metadata.formulas.get(coordinate) is True):
            value = ""
        epoch = self._workbook.epoch if coordinate in metadata.epoch_day_cells else None
        return normalize_value(value, cell.number_format, date_epoch=epoch)


def _cell_address(row: int, column: int) -> str:
    return range_address(CellRectangle(top=row, bottom=row, left=column, right=column))
