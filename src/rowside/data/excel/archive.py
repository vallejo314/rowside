"""`.xlsx` ZIP/XML package validator and metadata reader.

Provides `WorkbookArchive`, `CellMetadata`, and `workbook_errors`. Enforces
archive member, expanded-size, XML depth/node, style, shared-string, and
catalog budgets with `defusedxml` before `openpyxl` opens the workbook.
"""

import posixpath
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Literal
from xml.etree.ElementTree import Element
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile
from zlib import error as zlib_error

from defusedxml.common import DefusedXmlException
from defusedxml.ElementTree import iterparse

from rowside.data.excel.coordinates import column_letters as column_letters
from rowside.data.excel.coordinates import parse_rectangle as parse_rectangle
from rowside.data.excel.coordinates import range_address as range_address
from rowside.data.excel.text import (
    decode_spreadsheet_text,
    escaped_text_value,
    read_escaped_shared_strings,
)
from rowside.domain.workbook import (
    MAX_EXCEL_COLUMNS,
    CellRectangle,
    WorkbookCatalog,
    WorkbookError,
    WorkbookSheet,
    WorkbookTable,
)

_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PACKAGE_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
_XLSX_CONTENT = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"
_MAX_PART_BYTES = 128 * 1024 * 1024
_MAX_EXPANDED_BYTES = 256 * 1024 * 1024
_MAX_METADATA_ITEMS = 10_000
_MAX_SHARED_STRING_ITEMS = 500_000
_MAX_SHARED_STRING_BYTES = 32 * 1024 * 1024
_MAX_STYLE_BYTES = 4 * 1024 * 1024
_MAX_STYLE_ITEMS = 10_000
_ZIP_FLAG_ENCRYPTED = 0x1


@dataclass
class CellMetadata:
    """Hold formula-cache presence, original text, and numeric day-zero provenance."""

    formulas: dict[tuple[int, int], bool] = field(default_factory=dict)
    text_values: dict[tuple[int, int], str] = field(default_factory=dict)
    epoch_day_cells: set[tuple[int, int]] = field(default_factory=set)


class WorkbookArchive:
    """Validated `.xlsx` ZIP archive and its bounded worksheet/Table metadata.

    Validates ZIP structure before reading XML: at most 4,096 members, 256 MiB
    expanded total, 128 MiB per part, 32 MiB / 500,000 shared strings, and
    4 MiB / 10,000 styles, stored/deflated only, with no encryption, macros, or
    path traversal.

    Parses internal package relationships with `defusedxml` (at most depth 64
    and 4M XML elements per XML part) and builds `catalog` (at most 100 unique
    sheets, 1,000 unique Tables, 512 KiB Table metadata, and 1 MiB catalog
    JSON) plus per-sheet merge rectangles and escaped shared-string overrides.
    Closes the ZIP handle if initialization fails. Callers should wrap both
    initialization and `read_cell_metadata` in `with workbook_errors():` to
    normalize raw ZIP/XML parser failures into `WorkbookError`.
    """

    def __init__(self, path: Path) -> None:
        """Validate the `.xlsx` archive and load its catalog and escaped shared strings."""
        self.zip = ZipFile(path)
        try:
            _validate_members(self.zip)
            self.paths: dict[str, str] = {}
            self.merges: dict[str, tuple[CellRectangle, ...]] = {}
            self._shared_string_path: str | None = None
            self.catalog = self._catalog()
            self._shared_strings = read_escaped_shared_strings(self.zip, self._shared_string_path)
        except BaseException:
            self.zip.close()
            raise

    def close(self) -> None:
        """Release the archive file handle."""
        self.zip.close()

    def sheet(self, sheet_id: str) -> WorkbookSheet:
        """Resolve a worksheet ID without accepting archive paths from callers."""
        for sheet in self.catalog.sheets:
            if sheet.sheet_id == sheet_id:
                return sheet
        raise WorkbookError("invalid_selection", "Worksheet is unavailable; choose another worksheet")

    def read_cell_metadata(
        self, sheet_id: str, rectangle: CellRectangle, *, include_epoch_day: bool = False
    ) -> CellMetadata:
        """Stream worksheet XML for cells intersecting `rectangle` and return their metadata.

        Records formula-cache presence, SpreadsheetML escape overrides for
        shared (`t="s"`) and inline (`t="inlineStr"`) strings, decoded text for
        all cached formula string (`t="str"`) cells, and, when
        `include_epoch_day=True` (for 1904-epoch workbooks), numeric `[0, 1)`
        cell coordinates. Raises `WorkbookError` if `sheet_id` is unknown or a
        cell has an invalid address; wrap in `workbook_errors()` to normalize
        raw ZIP or XML parser failures.
        """
        self.sheet(sheet_id)
        result = CellMetadata()
        with self.zip.open(self.paths[sheet_id]) as stream:
            for _event, node in iterparse(stream, events=("end",)):
                if node.tag == f"{{{_NS}}}c":
                    reference = node.get("r", "")
                    address = parse_rectangle(reference)
                    if address.cells != 1:
                        raise WorkbookError("invalid_workbook", "Workbook contains an invalid cell address")
                    if rectangle.intersects(address):
                        coordinate = (address.top, address.left)
                        value = node.find(f"{{{_NS}}}v")
                        cell_type = node.get("t", "n")
                        if node.find(f"{{{_NS}}}f") is not None:
                            result.formulas[coordinate] = value is not None and (
                                value.text is not None or cell_type == "str"
                            )
                        text: str | None = None
                        if cell_type == "s" and value is not None and value.text is not None:
                            text = self._shared_strings.get(int(value.text))
                        elif cell_type == "inlineStr":
                            inline = node.find(f"{{{_NS}}}is")
                            if inline is not None:
                                text = escaped_text_value(inline)
                        elif cell_type == "str" and value is not None:
                            text = decode_spreadsheet_text(value.text or "")
                        if text is not None:
                            result.text_values[coordinate] = text
                        if include_epoch_day and cell_type == "n" and value is not None and value.text is not None:
                            if 0 <= float(value.text) < 1:
                                result.epoch_day_cells.add(coordinate)
                    node.clear()
                elif node.tag == f"{{{_NS}}}row":
                    node.clear()
        return result

    def _catalog(self) -> WorkbookCatalog:
        """Resolve structural relationships without following external targets."""
        content_types = _nodes(self.zip, "[Content_Types].xml")
        workbook_path: str | None = None
        for node in content_types:
            content_type = node.get("ContentType", "")
            if "macroenabled" in content_type.casefold() or "vbaproject" in content_type.casefold():
                raise WorkbookError("invalid_workbook", "Only ordinary, unencrypted .xlsx workbooks are supported")
            if content_type == _XLSX_CONTENT:
                if workbook_path is not None:
                    raise WorkbookError("invalid_workbook", "Workbook package must declare one main workbook part")
                workbook_path = _target("", node.get("PartName", ""))
            if content_type.casefold().endswith("spreadsheetml.sharedstrings+xml"):
                path = _target("", node.get("PartName", ""))
                _validate_role_part(self.zip, path, "shared_strings")
                if self._shared_string_path is None:
                    self._shared_string_path = path
            if content_type.casefold().endswith("spreadsheetml.styles+xml"):
                style_path = _target("", node.get("PartName", ""))
                if style_path != "xl/styles.xml":
                    raise WorkbookError(
                        "invalid_workbook", "Workbook uses a stylesheet location unsupported by this reader"
                    )
                _validate_role_part(self.zip, style_path, "styles")
        if workbook_path is None:
            raise WorkbookError("invalid_workbook", "Only ordinary, unencrypted .xlsx workbooks are supported")
        root_relationships = _relationships(self.zip, "", {"officeDocument"})
        if workbook_path not in root_relationships.values():
            raise WorkbookError("invalid_workbook", "Workbook package relationships are invalid")
        relationships = _relationships(self.zip, workbook_path, {"worksheet"})
        sheets: list[WorkbookSheet] = []
        table_names: set[str] = set()
        sheet_names: set[str] = set()
        metadata_bytes = 0
        for node in _nodes(self.zip, workbook_path):
            if node.tag != f"{{{_NS}}}sheet":
                continue
            relation_id = node.get(f"{{{_REL}}}id", "")
            if relation_id not in relationships:
                continue  # Chartsheets and other non-worksheet objects are not datasets.
            sheet_id = node.get("sheetId", "")
            sheet_name = node.get("name", "")
            if sheet_name.casefold() in sheet_names:
                raise WorkbookError("invalid_workbook", "Workbook worksheet names must be unique")
            sheet_names.add(sheet_name.casefold())
            if sheet_id in self.paths or len(sheets) >= 100:
                raise WorkbookError("limit", "Workbook supports at most 100 distinct worksheets")
            path = relationships[relation_id]
            self.paths[sheet_id] = path
            table_ids: list[str] = []
            merges: list[CellRectangle] = []
            for child in _nodes(self.zip, path):
                if child.tag == f"{{{_NS}}}tablePart":
                    table_ids.append(child.get(f"{{{_REL}}}id", ""))
                elif child.tag == f"{{{_NS}}}mergeCell":
                    merges.append(parse_rectangle(child.get("ref", "")))
                if len(table_ids) + len(merges) > _MAX_METADATA_ITEMS:
                    raise WorkbookError("limit", "Worksheet contains too many Table or merge definitions")
            table_relationships = _relationships(self.zip, path, {"table"}) if table_ids else {}
            tables: list[WorkbookTable] = []
            for table_id in table_ids:
                table_path = table_relationships.get(table_id)
                if table_path is None:
                    raise WorkbookError("invalid_workbook", "Workbook Table relationships are invalid")
                table = _read_table(self.zip, table_path)
                metadata_bytes += len(table.name.encode("utf-8")) + sum(
                    len(name.encode("utf-8")) for name in table.columns
                )
                if metadata_bytes > 512 * 1024:
                    raise WorkbookError("limit", "Workbook Table metadata exceeds 512 KiB")
                if table.name.casefold() in table_names or len(table_names) >= 1000:
                    raise WorkbookError("limit", "Workbook requires unique Table names and at most 1,000 Tables")
                table_names.add(table.name.casefold())
                tables.append(table)
            self.merges[sheet_id] = tuple(merges)
            sheets.append(
                WorkbookSheet(
                    sheet_id=sheet_id,
                    name=node.get("name", ""),
                    hidden=node.get("state", "visible") != "visible",
                    tables=tuple(tables),
                )
            )
        if not sheets:
            raise WorkbookError("invalid_workbook", "Workbook has no supported worksheets")
        catalog = WorkbookCatalog(sheets=tuple(sheets))
        if len(catalog.model_dump_json().encode("utf-8")) > 1024 * 1024:
            raise WorkbookError("limit", "Workbook catalog exceeds 1 MiB")
        return catalog


@contextmanager
def workbook_errors() -> Iterator[None]:
    """Translate ZIP, XML, and workbook parser errors into `WorkbookError("invalid_workbook", ...)`.

    Passes existing `WorkbookError` instances through unchanged.
    """
    try:
        yield
    except WorkbookError:
        raise
    except (
        BadZipFile,
        NotImplementedError,
        zlib_error,
        KeyError,
        IndexError,
        OverflowError,
        OSError,
        ValueError,
        TypeError,
        DefusedXmlException,
        SyntaxError,
    ) as error:
        raise WorkbookError("invalid_workbook", "Workbook is malformed or cannot be read") from error


def _validate_members(archive: ZipFile) -> None:
    members = archive.infolist()
    if len(members) > 4096 or sum(member.file_size for member in members) > _MAX_EXPANDED_BYTES:
        raise WorkbookError("limit", "Workbook package exceeds the expanded-size or member limit")
    names: set[str] = set()
    actual_total = 0
    for member in members:
        name = member.filename
        if name in names or "\\" in name or name.startswith("/") or ".." in name.split("/"):
            raise WorkbookError("invalid_workbook", "Workbook contains invalid or duplicate package members")
        names.add(name)
        if member.flag_bits & _ZIP_FLAG_ENCRYPTED or "vbaproject" in name.casefold():
            raise WorkbookError("invalid_workbook", "Encrypted or macro-enabled workbooks are unsupported")
        if member.compress_type not in (ZIP_STORED, ZIP_DEFLATED):
            raise WorkbookError("invalid_workbook", "Workbook uses an unsupported ZIP compression method")
        part_limit = _MAX_PART_BYTES
        if name.endswith("sharedStrings.xml"):
            part_limit = _MAX_SHARED_STRING_BYTES
        elif name.endswith("styles.xml"):
            part_limit = _MAX_STYLE_BYTES
        if member.file_size > part_limit:
            raise WorkbookError("limit", "Workbook contains an XML part exceeding the import limit")
        actual = 0
        with archive.open(member) as stream:
            while chunk := stream.read(1024 * 1024):
                actual += len(chunk)
                actual_total += len(chunk)
                if actual > part_limit or actual_total > _MAX_EXPANDED_BYTES:
                    raise WorkbookError("limit", "Workbook exceeds the expanded-size limit")
        if name.endswith(("styles.xml", "sharedStrings.xml")):
            _validate_role_part(archive, name, "styles" if name.endswith("styles.xml") else "shared_strings")


def _validate_role_part(archive: ZipFile, path: str, role: Literal["styles", "shared_strings"]) -> None:
    part_limit = _MAX_STYLE_BYTES if role == "styles" else _MAX_SHARED_STRING_BYTES
    item_limit = _MAX_STYLE_ITEMS if role == "styles" else _MAX_SHARED_STRING_ITEMS
    tag = f"{{{_NS}}}{'xf' if role == 'styles' else 'si'}"
    if archive.getinfo(path).file_size > part_limit:
        raise WorkbookError("limit", "Workbook styles or shared strings exceed the part-size limit")
    count = 0
    for node in _nodes(archive, path):
        if node.tag == tag:
            count += 1
            if count > item_limit:
                raise WorkbookError("limit", "Workbook styles or shared strings exceed the item limit")


def _nodes(archive: ZipFile, path: str) -> Iterator[Element]:
    with archive.open(path) as stream:
        yield from _cleared_nodes(stream)


def _cleared_nodes(stream: IO[bytes]) -> Iterator[Element]:
    depth = 0
    count = 0
    for event, node in iterparse(stream, events=("start", "end")):
        if event == "start":
            depth += 1
            count += 1
            if depth > 64 or count > 4_000_000:
                raise WorkbookError("limit", "Workbook XML exceeds the structure limit")
        else:
            yield node
            node.clear()
            depth -= 1


def _relationships(archive: ZipFile, source: str, kinds: set[str]) -> dict[str, str]:
    path = posixpath.join(posixpath.dirname(source), "_rels", posixpath.basename(source) + ".rels")
    if path not in archive.namelist():
        raise WorkbookError("invalid_workbook", "Workbook is missing structural relationships")
    result: dict[str, str] = {}
    for node in _nodes(archive, path):
        if node.tag != f"{{{_PACKAGE_REL}}}Relationship" or node.get("Type", "").rsplit("/", 1)[-1] not in kinds:
            continue
        if node.get("TargetMode", "Internal") != "Internal":
            raise WorkbookError("invalid_workbook", "Workbook structural relationships must be internal")
        relation_id = node.get("Id", "")
        if not relation_id or relation_id in result or len(result) >= _MAX_METADATA_ITEMS:
            raise WorkbookError("invalid_workbook", "Workbook relationship identifiers are invalid")
        result[relation_id] = _target(source, node.get("Target", ""))
    return result


def _target(source: str, target: str) -> str:
    if not target or any(character in target for character in ("\\", ":", "?", "#", "\x00")):
        raise WorkbookError("invalid_workbook", "Workbook contains an invalid structural target")
    path = posixpath.normpath(
        target.lstrip("/") if target.startswith("/") else posixpath.join(posixpath.dirname(source), target)
    )
    if path in (".", "..") or path.startswith("../"):
        raise WorkbookError("invalid_workbook", "Workbook structural target leaves the package")
    return path


def _read_table(archive: ZipFile, path: str) -> WorkbookTable:
    attributes: dict[str, str] = {}
    columns: list[str] = []
    for node in _nodes(archive, path):
        if node.tag == f"{{{_NS}}}tableColumn":
            name = node.get("name", "")
            if len(name) > 512 or len(columns) >= MAX_EXCEL_COLUMNS:
                raise WorkbookError("limit", "Workbook Table column metadata exceeds the limit")
            columns.append(name)
        elif node.tag == f"{{{_NS}}}table":
            attributes = dict(node.attrib)
    rectangle = parse_rectangle(attributes.get("ref", ""))
    header_rows = int(attributes.get("headerRowCount", "1"))
    totals_rows = int(attributes.get("totalsRowCount", "0"))
    if rectangle.width != len(columns) or rectangle.height < header_rows + totals_rows:
        raise WorkbookError("invalid_workbook", "Workbook Table dimensions do not match its metadata")
    return WorkbookTable(
        name=attributes.get("displayName", attributes.get("name", "")),
        rectangle=rectangle,
        columns=tuple(columns),
        header_rows=header_rows,
        totals_rows=totals_rows,
    )
