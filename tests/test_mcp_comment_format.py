import asyncio

import pytest

from betonning import mcp_server
from test_mcp_server import agent_env  # noqa: F401


def run(coro):
    return asyncio.run(coro)


@pytest.mark.usefixtures("agent_env")
def test_comment_format_boundaries_and_existing_markdown():
    ref = run(mcp_server.create_item("SOS", "Report", plan_md="Review"))["ref"]
    short = "x" * 800
    assert run(mcp_server.comment_item(ref, short))["body_md"] == short
    with pytest.raises(RuntimeError, match="422"):
        run(mcp_server.comment_item(ref, "x" * 801))
    summary = "s" * 300
    evidence = "@person\n```python\nprint('hello')\n```\n" + "x" * 801
    result = run(mcp_server.comment_item(ref, evidence, summary_md=summary))
    assert result["body_md"] == f"{summary}\n\n<details><summary>Onderbouwing</summary>\n\n{evidence}\n\n</details>"
    with pytest.raises(RuntimeError, match="300"):
        run(mcp_server.comment_item(ref, evidence, summary_md="s" * 301))
    with pytest.raises(RuntimeError, match="300"):
        run(mcp_server.comment_item(ref, evidence, summary_md=" "))
    formatted = "Done.\n\n<details><summary>Evidence</summary>\n\n" + evidence + "\n\n</details>"
    assert run(mcp_server.comment_item(ref, formatted))["body_md"] == formatted
    comments = run(mcp_server.get_item(ref))["comments"]
    assert len(comments) == 3
