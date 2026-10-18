"""Generate a workbook with native Tables and a separate loose cell block."""

from datetime import datetime, timedelta
from pathlib import Path

import xlsxwriter

from slack_parquet_viewer.demo.fixtures.paths import DEFAULT_XLSX_FIXTURE_PATH


def write_example_workbook(path: Path = DEFAULT_XLSX_FIXTURE_PATH) -> Path:
    """Write synthetic orders, rates, and a manual-range example for the picker."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with xlsxwriter.Workbook(path) as book:
        sheet = book.add_worksheet("Orders")
        money = book.add_format({"num_format": "$#,##0.00"})
        day = book.add_format({"num_format": "yyyy-mm-dd"})
        sheet.merge_range("B1:G1", "Synthetic orders — choose OrdersData, Rates, or B30:D35")
        sheet.set_column("B:G", 18)
        sheet.set_column("J:K", 16)
        rows = [
            [
                f"ORD-{index:03}",
                f"Customer {index % 5 + 1}",
                index % 4 + 1,
                12.5 + index,
                None,
                datetime(2026, 10, 1) + timedelta(days=index),
            ]
            for index in range(1, 21)
        ]
        sheet.add_table(
            "B4:G24",
            {
                "name": "OrdersData",
                "data": rows,
                "columns": [
                    {"header": "order_id"},
                    {"header": "customer"},
                    {"header": "quantity"},
                    {"header": "unit_price", "format": money},
                    {"header": "line_total", "format": money, "formula": "=[@quantity]*[@unit_price]"},
                    {"header": "ordered_at", "format": day},
                ],
            },
        )
        for index in range(1, 21):
            sheet.write_formula(index + 3, 5, "=[@quantity]*[@unit_price]", money, (index % 4 + 1) * (12.5 + index))
        sheet.add_table(
            "J4:K7",
            {
                "name": "Rates",
                "columns": [{"header": "region"}, {"header": "tax_rate"}],
                "data": [["North", 0.07], ["South", 0.08], ["West", 0.065]],
            },
        )
        sheet.write_row("B30", ["label", "amount", "active"])
        sheet.write_row("B31", ["001", 15, True])
        sheet.write_row("B32", ["002", 22, False])
        sheet.write_row("B34", ["003", 18, True])
        sheet.write_row("B35", ["004", 9, False])
        other = book.add_worksheet("Another sheet")
        other.write_row("A1", ["code", "description"])
        other.write_row("A2", ["A", "A separate selection on another sheet"])
        other.set_column("A:A", 12)
        other.set_column("B:B", 48)
        hidden = book.add_worksheet("Hidden example")
        hidden.write_column("A1", ["value", 10, 20])
        hidden.hide()
    return path


def main() -> None:
    """Generate the local workbook without contacting Slack."""
    print(write_example_workbook())


if __name__ == "__main__":
    main()
