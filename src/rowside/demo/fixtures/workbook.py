"""Synthetic `.xlsx` workbook fixture generator (`write_example_workbook`).

Creates an `Orders` sheet (native Tables `Rates` and `OrdersData` with cached
formula totals, plus a loose cell block at `B30:D35`), `Another sheet`, and
`Hidden example` (hidden) for workbook picker demos.
"""

from datetime import datetime, timedelta
from pathlib import Path

import xlsxwriter

from rowside.demo.fixtures.paths import DEFAULT_XLSX_FIXTURE_PATH


def write_example_workbook(path: Path = DEFAULT_XLSX_FIXTURE_PATH) -> Path:
    """Write the synthetic multi-sheet example workbook to `path` (creating parent dirs) and return `path`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with xlsxwriter.Workbook(path) as book:
        sheet = book.add_worksheet("Orders")
        money = book.add_format({"num_format": "$#,##0.00"})
        day = book.add_format({"num_format": "yyyy-mm-dd"})
        sheet.merge_range("B1:M1", "Synthetic orders — choose OrdersData, Rates, or B30:D35")
        sheet.set_column("B:M", 18)
        sheet.set_column("M:M", 42)
        sheet.set_column("P:Q", 16)
        rows = [
            [
                f"ORD-{index:03}",
                f"Customer {index % 5 + 1}",
                index % 4 + 1,
                12.5 + index,
                None,
                datetime(2026, 10, 1) + timedelta(days=index),
                ("new", "processing", "shipped", "cancelled")[index % 4],
                ("North", "South", "East", "West")[index % 4],
                ("store", "web", "partner")[index % 3],
                (index % 7) * 1.25,
                index % 11 == 0,
                "Customer requested a corrected invoice" if index % 13 == 0 else f"Synthetic order {index}",
            ]
            for index in range(1, 21)
        ]
        sheet.add_table(
            "B4:M24",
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
                    {"header": "status"},
                    {"header": "region"},
                    {"header": "sales_channel"},
                    {"header": "shipping_cost", "format": money},
                    {"header": "priority"},
                    {"header": "note"},
                ],
            },
        )
        for index in range(1, 21):
            sheet.write_formula(index + 3, 5, "=[@quantity]*[@unit_price]", money, (index % 4 + 1) * (12.5 + index))
        sheet.add_table(
            "P4:Q7",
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
    """Generate `DEFAULT_XLSX_FIXTURE_PATH` locally without contacting Slack and print its path."""
    print(write_example_workbook())


if __name__ == "__main__":
    main()
