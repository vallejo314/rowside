"""Check empty result block validation when the row range changes."""

import pytest
from pydantic import ValidationError

from tests.factories.row_block import EmptyRowBlockFactory


def test_empty_row_block_factory_validates_overrides() -> None:
    block = EmptyRowBlockFactory.build(start_row=5)

    assert block.columns == ()
    assert block.rows == ()
    assert block.start_row == 5
    assert block.end_of_result
    with pytest.raises(ValidationError, match="Every query result row"):
        EmptyRowBlockFactory.build(rows=((1,),))
