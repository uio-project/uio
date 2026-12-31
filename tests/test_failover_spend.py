"""What a provider spent before it failed mid-run is recorded, and counts toward max_cost_usd."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from uio.core.clients import LLMResponse, TokenUsage
from uio.core.runner import GuardrailError, run_agent
from uio.core.tools import ToolCall

_TC = ToolCall(name="run_command", args={"command": "echo x"}, call_id="t1")


def _run_args(tmp_path, frontmatter_extra: str = "") -> dict:
    defn = tmp_path / "test.agent.md"
    defn.write_text(
        f"---\nname: test-agent\ncomplexity: small\n{frontmatter_extra}---\nDo the task.\n"
    )
    return {
        "agent_name": "test-agent",
        "definition_path": str(defn),
        "no_mcp": True,
        "ledger_path": str(tmp_path / "ledger.jsonl"),
    }


def _client(*replies):
    client = MagicMock()
    client.build_history.return_value = [{"role": "user", "content": "begin"}]
    client.chat.side_effect = list(replies)
    client.usage = None
    return client


def _model(provider, complexity, override):
    return f"{provider}-model"


def test_failed_attempt_with_tokens_writes_its_own_entry(tmp_path):
    first = _client(
        LLMResponse(text=None, tool_calls=[_TC], usage=TokenUsage(100, 10)),
        Exception("401 Unauthorized"),
    )
    second = _client(LLMResponse(text="Done.", tool_calls=[], usage=TokenUsage(7, 3)))

    with (
        patch("uio.core.runner.make_client", side_effect=[first, second]),
        patch("uio.core.runner.select_provider_chain", return_value=["gemini", "openai"]),
        patch("uio.core.runner.select_model", side_effect=_model),
        patch("uio.core.runner.execute_tool", return_value="ok"),
        patch("uio.core.runner.write_cost_ledger") as mock_ledger,
    ):
        run_agent(**_run_args(tmp_path))

    assert mock_ledger.call_count == 2
    # Each entry names its own attempt and holds that attempt's tokens alone.
    assert mock_ledger.call_args_list[0].args[1:5] == ("gemini", "gemini-model", 100, 10)
    assert mock_ledger.call_args_list[1].args[1:5] == ("openai", "openai-model", 7, 3)


def test_failed_attempt_without_tokens_writes_no_entry(tmp_path):
    first = _client(Exception("401 Unauthorized"))
    second = _client(LLMResponse(text="Done.", tool_calls=[], usage=TokenUsage(7, 3)))

    with (
        patch("uio.core.runner.make_client", side_effect=[first, second]),
        patch("uio.core.runner.select_provider_chain", return_value=["gemini", "openai"]),
        patch("uio.core.runner.select_model", side_effect=_model),
        patch("uio.core.runner.write_cost_ledger") as mock_ledger,
    ):
        run_agent(**_run_args(tmp_path))

    mock_ledger.assert_called_once()
    assert mock_ledger.call_args.args[1] == "openai"


def test_earlier_attempts_count_toward_max_cost(tmp_path):
    first = _client(
        LLMResponse(text=None, tool_calls=[_TC], usage=TokenUsage(100, 10)),
        Exception("401 Unauthorized"),
    )
    # Alone, each attempt stays under the cap of 0.10; together they do not.
    second = _client(*[LLMResponse(text=None, tool_calls=[_TC], usage=TokenUsage(100, 10))] * 10)

    with (
        patch("uio.core.runner.make_client", side_effect=[first, second]),
        patch("uio.core.runner.select_provider_chain", return_value=["gemini", "openai"]),
        patch("uio.core.runner.execute_tool", return_value="ok"),
        patch("uio.core.runner.estimate_cost_usd", return_value=0.06),
    ):
        with pytest.raises(GuardrailError, match="max_cost_usd"):
            run_agent(**_run_args(tmp_path, "guardrails:\n  max_cost_usd: 0.10\n"))

    assert second.chat.call_count == 1


def test_no_further_provider_once_the_cap_is_reached(tmp_path):
    first = _client(LLMResponse(text=None, tool_calls=[_TC], usage=TokenUsage(100, 10)))

    with (
        patch("uio.core.runner.make_client", side_effect=[first, MagicMock()]) as mock_make,
        patch("uio.core.runner.select_provider_chain", return_value=["gemini", "openai"]),
        patch("uio.core.runner.execute_tool", side_effect=RuntimeError("tool broke")),
        # Exactly at the cap: not exceeded on the turn, but reached when the attempt fails.
        patch("uio.core.runner.estimate_cost_usd", return_value=0.05),
    ):
        with pytest.raises(GuardrailError, match="max_cost_usd"):
            run_agent(**_run_args(tmp_path, "guardrails:\n  max_cost_usd: 0.05\n"))

    assert mock_make.call_count == 1
