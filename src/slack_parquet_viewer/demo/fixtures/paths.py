"""Keep local fixture locations independent of generation and download code."""

from pathlib import Path

DEFAULT_FIXTURE_PATH = Path("data/example-orders.parquet")
DEFAULT_CSV_FIXTURE_PATH = Path("data/example-orders.csv")
DEFAULT_JSON_FIXTURE_PATH = Path("data/example-orders.json")
UPLOAD_RECORD_PATH = Path(".tools/example-parquet-upload.json")
DOWNLOADED_FIXTURE_PATH = Path("data/slack-example-orders.parquet")
