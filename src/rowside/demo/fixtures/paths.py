"""Keep local fixture locations independent of generation and download code."""

from pathlib import Path

from rowside.settings import DEFAULT_POST_RECORD_DIRECTORY

DEFAULT_FIXTURE_PATH = Path("data/example-orders.parquet")
DEFAULT_CSV_FIXTURE_PATH = Path("data/example-orders.csv")
DEFAULT_JSON_FIXTURE_PATH = Path("data/example-orders.json")
DEFAULT_XLSX_FIXTURE_PATH = Path("data/example-workbook.xlsx")
UPLOAD_RECORD_PATH = Path(DEFAULT_POST_RECORD_DIRECTORY) / "example-parquet-upload.json"
DOWNLOADED_FIXTURE_PATH = Path("data/slack-example-orders.parquet")
