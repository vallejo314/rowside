"""Check the shared local StarRocks reader-password rule."""

import pytest

from sql.starrocks_demo.reader_password import validate_reader_password


@pytest.mark.parametrize("password", ["Aa0_" * 4, "Aa0-" * 4, "a" * 31, "a" * 32, "a" * 64])
def test_valid_reader_password_is_accepted(password: str) -> None:
    validate_reader_password(password)


@pytest.mark.parametrize("password", ["", "a" * 15, "a" * 15 + "!", "a" * 15 + "é", "a" * 16 + "\n", " " * 16])
def test_invalid_reader_password_is_rejected_without_echoing_it(password: str) -> None:
    with pytest.raises(ValueError, match="at least 16") as error:
        validate_reader_password(password)

    if password:
        assert password not in str(error.value)
