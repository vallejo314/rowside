"""Print the example message used by the demo without connecting to Slack."""

import json

from slack_parquet_viewer.demo.message.preview import render_example_preview
from slack_parquet_viewer.demo.message.sample import example_inspection


def main() -> None:
    """Print the fixed example as JSON for local inspection of Slack blocks."""
    file_info, query_result = example_inspection()
    print(json.dumps(render_example_preview(file_info, query_result), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
