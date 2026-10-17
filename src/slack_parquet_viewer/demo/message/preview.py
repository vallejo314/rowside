"""Label example data before passing it to the shared Slack renderer."""

from slack_parquet_viewer.domain.file_info import FileInfo
from slack_parquet_viewer.domain.query_result import QueryResult
from slack_parquet_viewer.ui.preview import render_preview


def render_example_preview(file_info: FileInfo, query_result: QueryResult) -> dict[str, object]:
    """Build the demo message without implying that a Slack file was read.

    Args:
        file_info: Metadata supplied by the example fixture.
        query_result: Fixture rows to display using the shared renderer's limits.

    Returns:
        A Slack message with an example-data label and a notice about its source.
    """
    return render_preview(
        file_info,
        query_result,
        title="Example data",
        description="This demo does not read the selected Slack file.",
        row_label="example rows",
    )
