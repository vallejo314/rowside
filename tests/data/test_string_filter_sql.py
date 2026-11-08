import duckdb
import pytest

from rowside.data.string_filter_sql import InvalidColumnError, string_filter_sql
from rowside.domain.string_filter import StringFilter, TextFilter, ValuesFilter


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        (None, [1, 2, 3, 4, 5, 6, 7, 8]),
        (ValuesFilter(kind="values", values=()), []),
        (ValuesFilter(kind="values", values=(None,)), [3]),
        (ValuesFilter(kind="values", values=("",)), [4]),
        (ValuesFilter(kind="values", values=("  ",)), [5]),
        (ValuesFilter(kind="values", values=("missing", "A", "A")), [1]),
        (ValuesFilter(kind="values", values=("A", None)), [1, 3]),
        (ValuesFilter(kind="values", values=("x' OR TRUE --",)), [6]),
        (TextFilter(kind="text", operator="equals", value="a"), [1]),
        (TextFilter(kind="text", operator="contains", value="%"), [7]),
        (TextFilter(kind="text", operator="contains", value="_"), [8]),
    ],
)
def test_string_filters_match_literal_values(model: StringFilter | None, expected: list[int]) -> None:
    with duckdb.connect(":memory:") as connection:
        connection.execute('CREATE TABLE choices (id INTEGER, "state""label" VARCHAR)')
        connection.executemany(
            "INSERT INTO choices VALUES (?, ?)",
            list(enumerate(["A", "B", None, "", "  ", "x' OR TRUE --", "100%", "a_b"], start=1)),
        )
        where, parameters = string_filter_sql(
            {'state"label': model} if model else {}, {'state"label': "VARCHAR"}, alias="result"
        )
        rows = connection.execute(f"SELECT id FROM choices AS result WHERE {where} ORDER BY id", parameters).fetchall()
        assert [row[0] for row in rows] == expected
        assert connection.execute("SELECT count(*) FROM choices").fetchone() == (8,)


@pytest.mark.parametrize("column", ["missing", "id"])
def test_string_filters_reject_unknown_or_nontext_columns(column: str) -> None:
    with pytest.raises(InvalidColumnError):
        string_filter_sql({column: ValuesFilter(kind="values", values=("A",))}, {"id": "INTEGER"}, alias="result")
