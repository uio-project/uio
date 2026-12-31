"""A run uses the definition with its extends: parents merged in."""

from __future__ import annotations

import textwrap
from unittest.mock import MagicMock, patch

import pytest

from uio.core.clients import LLMResponse
from uio.core.runner import GuardrailError, run_agent
from uio.core.tools import BUILTIN_TOOLS, ToolCall


def _write(directory, filename: str, content: str) -> str:
    directory.mkdir(parents=True, exist_ok=True)
    f = directory / filename
    f.write_text(textwrap.dedent(content))
    return str(f)


def _child(tmp_path, parent: str = "base") -> str:
    """A child agent with no guardrails and no tool list of its own."""
    return _write(
        tmp_path / ".uio" / "agents",
        "child.agent.md",
        f"""\
        ---
        name: child
        description: The child agent.
        extends: {parent}
        ---
        Child body.
        """,
    )


def _run_args(tmp_path, definition_path: str) -> dict:
    return {
        "agent_name": "child",
        "definition_path": definition_path,
        "no_mcp": True,
        "ledger_path": str(tmp_path / "ledger.jsonl"),
    }


def test_child_without_guardrail_stops_at_parent_cost_cap(tmp_path):
    _write(
        tmp_path / ".uio" / "agents",
        "base.agent.md",
        """\
        ---
        name: base
        description: The parent agent.
        guardrails:
          max_cost_usd: 0.000001
        ---
        Parent body.
        """,
    )
    child = _child(tmp_path)
    tc = ToolCall(name="run_command", args={"command": "echo x"}, call_id="t1")
    client = MagicMock()
    client.build_history.return_value = [{"role": "user", "content": "begin"}]
    client.chat.return_value = LLMResponse(text=None, tool_calls=[tc])
    client.usage = None

    with (
        patch("uio.core.runner.make_client", return_value=client),
        patch("uio.core.runner.select_provider_chain", return_value=["gemini"]),
        patch("uio.core.runner.execute_tool", return_value="ok"),
        patch("uio.core.runner.estimate_cost_usd", return_value=0.05),
    ):
        with pytest.raises(GuardrailError, match="max_cost_usd"):
            run_agent(**_run_args(tmp_path, child))

    assert client.chat.call_count == 1


def test_child_without_tool_list_gets_parent_tools(tmp_path):
    _write(
        tmp_path / ".uio" / "agents",
        "base.agent.md",
        """\
        ---
        name: base
        description: The parent agent.
        builtin-tools:
          - read_file
        ---
        Parent body.
        """,
    )
    child = _child(tmp_path)
    captured: dict = {}
    client = MagicMock()
    client.build_history.return_value = [{"role": "user", "content": "begin"}]

    def chat_capture(**kwargs):
        captured["system"] = kwargs.get("system", "")
        return LLMResponse(text="Done.", tool_calls=[])

    client.chat.side_effect = chat_capture
    client.usage = None

    with (
        patch("uio.core.runner.make_client", return_value=client) as mock_make,
        patch("uio.core.runner.select_provider_chain", return_value=["gemini"]),
    ):
        run_agent(**_run_args(tmp_path, child))

    assert mock_make.call_args.kwargs["tools"] == [BUILTIN_TOOLS["read_file"]]
    # The parent's body comes before the child's.
    assert captured["system"].index("Parent body.") < captured["system"].index("Child body.")


def test_missing_parent_ends_the_run_before_a_provider_is_called(tmp_path):
    child = _child(tmp_path, parent="no-such-parent")

    with (
        patch("uio.core.runner.make_client") as mock_make,
        patch("uio.core.runner.select_provider_chain", return_value=["gemini"]),
    ):
        with pytest.raises(ValueError, match="no-such-parent"):
            run_agent(**_run_args(tmp_path, child))

    mock_make.assert_not_called()
