"""Build validated empty query blocks."""

from polyfactory.factories.pydantic_factory import ModelFactory

from rowside.domain.query_result import CellValue
from rowside.domain.row_block import RowBlock
from rowside.domain.schema import Column


class EmptyRowBlockFactory(ModelFactory[RowBlock]):
    columns: tuple[Column, ...] = ()
    rows: tuple[tuple[CellValue, ...], ...] = ()
    start_row = 0
    end_of_result = True
