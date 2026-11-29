"""A reply the provider cut off at its output limit: every client reports it, a final answer is
asked for again until it is whole, and a tool call that arrived cut off is not run."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from uio.core.clients import AnthropicClient, GeminiClient, LLMResponse, OpenAIClient, TokenUsage
from uio.core.runner import (
    _MAX_CONTINUATIONS,
    CONTINUE_AFTER_LINE_NOTE,
    CONTINUE_NOTE,
    CUT_OFF_CALL_NOTE,
    RESTART_NOTE,
    TruncatedAnswerError,
    _continue_note,
    _join_at_line,
    run_agent,
)
from uio.core.tools import ToolCall

# ── the clients say when a reply was cut off ────────────────────────────────────────────────


def anthropic_client(content: list, stop_reason: str, max_tokens: int = 16000):
    client = AnthropicClient.__new__(AnthropicClient)
    client._model = "claude-opus-5-5"
    client._tools = []
    client._complexity = "large"
    client._max_tokens = max_tokens
    client._last_raw_content = []
    api = MagicMock()
    api.messages.stream.return_value.__enter__.return_value.get_final_message.return_value = (
        SimpleNamespace(content=content, usage=None, stop_reason=stop_reason)
    )
    client._client = api
    return client, api


def text_block(text: str):
    return SimpleNamespace(type="text", text=text)


@pytest.mark.parametrize(
    ("stop_reason", "truncated"),
    [("max_tokens", True), ("end_turn", False), ("tool_use", False), (None, False)],
)
def test_anthropic_reports_a_reply_cut_at_max_tokens(stop_reason, truncated):
    client, _api = anthropic_client([text_block("half an ans")], stop_reason)
    assert client.chat("sys", [{"role": "user", "content": "go"}]).truncated is truncated


def test_anthropic_streams_so_a_large_max_tokens_is_not_refused():
    # A plain request above about 21,000 max_tokens is refused by the SDK before it is sent.
    client, api = anthropic_client([text_block("done")], "end_turn", max_tokens=48000)
    client.chat("sys", [{"role": "user", "content": "go"}])
    assert api.messages.stream.call_args.kwargs["max_tokens"] == 48000
    api.messages.create.assert_not_called()


def test_anthropic_joins_every_text_block_of_a_reply():
    blocks = [
        text_block("first part, "),
        SimpleNamespace(type="thinking", thinking="…", signature="s"),
        text_block("second part"),
    ]
    client, _api = anthropic_client(blocks, "end_turn")
    assert client.chat("sys", [{"role": "user", "content": "go"}]).text == "first part, second part"


def test_anthropic_gives_no_text_when_only_reasoning_came_back():
    client, _api = anthropic_client(
        [SimpleNamespace(type="thinking", thinking="…", signature="s")], "max_tokens"
    )
    response = client.chat("sys", [{"role": "user", "content": "go"}])
    assert response.text is None and response.truncated is True


@pytest.mark.parametrize(("finish", "truncated"), [("length", True), ("stop", False)])
def test_openai_reports_a_reply_cut_at_the_length_limit(finish, truncated):
    client = OpenAIClient.__new__(OpenAIClient)
    client._model = "m"
    client._tools = []
    client._output_schema = None
    api = MagicMock()
    api.chat.completions.create.return_value = SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content="half an ans", tool_calls=None),
                finish_reason=finish,
            )
        ],
        usage=None,
    )
    client._client = api
    assert client.chat("sys", client.build_history("go")).truncated is truncated


@pytest.mark.parametrize(("finish", "truncated"), [("MAX_TOKENS", True), ("STOP", False)])
def test_gemini_reports_a_reply_cut_at_max_tokens(finish, truncated):
    client = GeminiClient.__new__(GeminiClient)
    client._model = "m"
    client._types = MagicMock()
    client._func_decls = []
    client._output_schema = None
    api = MagicMock()
    api.models.generate_content.return_value = SimpleNamespace(
        candidates=[
            SimpleNamespace(
                content=SimpleNamespace(parts=[SimpleNamespace(text="half", function_call=None)]),
                # The SDK gives an enum member; its name is what is compared.
                finish_reason=SimpleNamespace(name=finish),
            )
        ],
        usage_metadata=None,
    )
    client._client = api
    assert client.chat("sys", client.build_history("go")).truncated is truncated


# ── the loop ─────────────────────────────────────────────────────────────────────────────────


def definition(tmp_path, frontmatter: str = "") -> dict:
    path = tmp_path / "writer.agent.md"
    path.write_text(f"---\nname: writer\ndescription: Writes.\n{frontmatter}---\nWrite it.\n")
    return {
        "agent_name": "writer",
        "definition_path": str(path),
        "no_mcp": True,
        "ledger_path": str(tmp_path / "l.jsonl"),
    }


def scripted_client(*responses: LLMResponse) -> MagicMock:
    client = MagicMock()
    client.build_history.return_value = [{"role": "user", "content": "begin"}]
    client.chat.side_effect = list(responses)
    return client


def run(client, tmp_path, frontmatter: str = "", chain=("anthropic",), tool=None):
    execute = tool or MagicMock(return_value="ok")
    with (
        patch("uio.core.runner.make_client", return_value=client),
        patch("uio.core.runner.select_provider_chain", return_value=list(chain)),
        patch("uio.core.runner.execute_tool", execute),
    ):
        return run_agent(**definition(tmp_path, frontmatter))


USAGE = TokenUsage(10, 5, 0, 0)


def cut(text: str | None) -> LLMResponse:
    return LLMResponse(text=text, tool_calls=[], usage=USAGE, truncated=True)


def whole(text: str) -> LLMResponse:
    return LLMResponse(text=text, tool_calls=[], usage=USAGE)


def test_a_cut_off_answer_is_asked_for_again_and_joined_at_the_cut_line(tmp_path):
    client = scripted_client(
        cut("The report begins.\nIt then st"), whole("It then stops here.\nThe end.")
    )
    out = run(client, tmp_path)
    assert out == "The report begins.\nIt then stops here.\nThe end."
    assert client.chat.call_count == 2
    # What was written goes into the history, then the request for the rest, with tools off.
    appended = client.append_turn.call_args.args
    assert appended[1].text == "The report begins.\nIt then st" and appended[2] == []
    assert client.append_user_text.call_args.args[1] == CONTINUE_NOTE.format(line="It then st")
    assert client.chat.call_args.kwargs["tools_enabled"] is False


def test_the_white_space_at_the_cut_is_not_lost(tmp_path):
    # A real run, joined in mid-line, gave "14721609": the space fell between the two replies.
    client = scripted_client(cut("146 21316\n147"), whole("147 21609\n148 21904"))
    assert run(client, tmp_path) == "146 21316\n147 21609\n148 21904"


def test_an_indented_line_keeps_its_indentation_across_the_cut(tmp_path):
    # The line written again came back without its indentation, as the start of a reply often
    # does. Joined as it came, the nested item became a top-level one and the code lost its block.
    client = scripted_client(
        cut("- parent\n  - child that was cu"), whole("- child that was cut here\n  - next child")
    )
    assert run(client, tmp_path) == "- parent\n  - child that was cut here\n  - next child"

    client = scripted_client(cut("def f(x):\n    return x +"), whole("    return x + 1\n"))
    assert run(client, tmp_path) == "def f(x):\n    return x + 1\n"


def test_an_answer_cut_off_several_times_is_joined_in_order(tmp_path):
    client = scripted_client(cut("one\ntw"), cut("two\nthr"), cut("three\nfo"), whole("four"))
    assert run(client, tmp_path) == "one\ntwo\nthree\nfour"
    assert client.chat.call_count == 1 + _MAX_CONTINUATIONS


def test_an_answer_of_one_line_is_written_again_whole(tmp_path):
    client = scripted_client(cut("The answer is forty"), whole("The answer is forty-two."))
    assert run(client, tmp_path) == "The answer is forty-two."


def test_a_continuation_that_carries_on_in_mid_line_is_joined_as_it_is(tmp_path):
    client = scripted_client(cut("alpha\nbeta gam"), whole("ma delta"))
    assert run(client, tmp_path) == "alpha\nbeta gamma delta"


def test_a_cut_just_after_a_line_break_asks_for_what_follows_the_last_line(tmp_path):
    client = scripted_client(cut("alpha\nbeta\n"), whole("gamma"))
    assert run(client, tmp_path) == "alpha\nbeta\ngamma"
    note = client.append_user_text.call_args.args[1]
    assert note == CONTINUE_AFTER_LINE_NOTE.format(line="beta")


def test_a_reply_cut_off_before_any_text_is_asked_for_afresh(tmp_path):
    client = scripted_client(cut(None), whole("The whole answer."))
    assert run(client, tmp_path) == "The whole answer."
    client.append_turn.assert_not_called()  # a turn with no text is not put into the history
    assert client.append_user_text.call_args.args[1] == RESTART_NOTE


def test_a_continuation_that_is_all_reasoning_is_asked_for_again(tmp_path):
    client = scripted_client(cut("alpha\nbe"), cut(None), whole("beta\ngamma"))
    assert run(client, tmp_path) == "alpha\nbeta\ngamma"
    assert client.append_turn.call_count == 1  # only the turn that held text
    notes = [c.args[1] for c in client.append_user_text.call_args_list]
    assert notes == [CONTINUE_NOTE.format(line="be")] * 2


def test_an_answer_still_cut_off_after_every_continuation_is_an_error(tmp_path):
    client = scripted_client(*[cut(f"part {n}\npa") for n in range(1 + _MAX_CONTINUATIONS)])
    with pytest.raises(TruncatedAnswerError, match="still cut off") as caught:
        run(client, tmp_path)
    assert caught.value.partial == "part 0\npart 1\npart 2\npart 3\npa"
    assert client.chat.call_count == 1 + _MAX_CONTINUATIONS
    # The run's cost is on the ledger although it ended in an error.
    with open(tmp_path / "l.jsonl") as ledger:
        entry = json.loads(ledger.read().splitlines()[-1])
    assert entry["completion_tokens"] == 5 * (1 + _MAX_CONTINUATIONS)


@pytest.mark.parametrize(
    ("written", "more", "joined"),
    [
        ("a\nb", "b and more\nc", "a\nb and more\nc"),  # the cut line, written again
        ("a\nb", "\n\nb and more", "a\nb and more"),  # leading blank lines do not hide it
        # The cut line keeps its own indentation, whether the line written again carries it,
        # drops it or changes it: a nested list item or a line of code must not move.
        ("a\n  b", "b and more", "a\n  b and more"),
        ("a\n  b", "  b and more\n  c", "a\n  b and more\n  c"),
        ("a\n  b", "      b and more", "a\n  b and more"),
        ("a\n\tb", "b and more", "a\n\tb and more"),
        ("  only li", "only line", "  only line"),
        ("a\nb c", "d e", "a\nb cd e"),  # carried on in mid-line: joined as it is
        ("a\nb\n", "c", "a\nb\nc"),  # the cut fell after a line break
        ("", "all of it", "all of it"),
        ("   ", "all of it", "all of it"),
        ("x" * 100, "x" * 100 + " and the rest", "x" * 100 + " and the rest"),  # a long line
    ],
)
def test_join_at_line(written, more, joined):
    assert _join_at_line(written, more) == joined


def test_the_note_names_the_cut_line_or_the_last_whole_one():
    assert _continue_note("") == RESTART_NOTE
    assert _continue_note(" \n") == RESTART_NOTE
    assert _continue_note("a\n| b | c") == CONTINUE_NOTE.format(line="| b | c")
    assert _continue_note("a\nb\n\n") == CONTINUE_AFTER_LINE_NOTE.format(line="b")


def test_an_unfinished_answer_is_not_retried_on_the_next_provider(tmp_path):
    client = scripted_client(*[cut("x") for _ in range(1 + _MAX_CONTINUATIONS)])
    with pytest.raises(TruncatedAnswerError):
        run(client, tmp_path, chain=("anthropic", "openai"))
    assert client.build_history.call_count == 1  # the second provider was never started


def test_a_whole_answer_is_returned_as_before(tmp_path):
    client = scripted_client(whole("Done."))
    assert run(client, tmp_path) == "Done."
    client.append_turn.assert_not_called()
    client.append_user_text.assert_not_called()


def test_a_cut_off_reply_with_tool_calls_runs_none_of_them(tmp_path):
    call = ToolCall(name="run_command", args={"command": "rm -rf buil"}, call_id="t1")
    client = scripted_client(
        LLMResponse(text=None, tool_calls=[call], usage=USAGE, truncated=True),
        whole("Done."),
    )
    execute = MagicMock(return_value="ok")
    assert run(client, tmp_path, tool=execute) == "Done."
    execute.assert_not_called()
    results = client.append_turn.call_args.args[2]
    assert results == [(call, CUT_OFF_CALL_NOTE)]


def test_a_complete_reply_with_tool_calls_still_runs_them(tmp_path):
    call = ToolCall(name="run_command", args={"command": "echo x"}, call_id="t1")
    client = scripted_client(LLMResponse(text=None, tool_calls=[call], usage=USAGE), whole("Done."))
    execute = MagicMock(return_value="ok")
    assert run(client, tmp_path, tool=execute) == "Done."
    execute.assert_called_once()


def test_the_final_turn_at_the_cap_is_continued_too(tmp_path):
    call = ToolCall(name="read_file", args={"path": "x"}, call_id="t1")
    client = scripted_client(
        LLMResponse(text=None, tool_calls=[call], usage=USAGE),
        cut("From what was read:\n- fir"),
        whole("- first this, then that."),
    )
    out = run(
        client,
        tmp_path,
        "builtin-tools: [read_file]\nguardrails:\n  max_turns: 1\n  final_turn: true\n",
    )
    assert out == "From what was read:\n- first this, then that."
    notes = [c.args[1] for c in client.append_user_text.call_args_list]
    assert notes[-1] == CONTINUE_NOTE.format(line="- fir")


@pytest.mark.parametrize(
    ("module", "group", "argv"),
    [
        ("uio.cli.agent", "agent_group", ["run", "writer"]),
        ("uio.cli.skill", "skill_group", ["run", "writer"]),
    ],
)
def test_the_command_line_reports_an_unfinished_answer_and_fails(module, group, argv):
    import importlib

    from click.testing import CliRunner

    error = TruncatedAnswerError("the answer was still cut off at the output limit", "half")
    with patch(f"{module}.run_agent", side_effect=error):
        result = CliRunner().invoke(getattr(importlib.import_module(module), group), argv)
    assert result.exit_code == 1
    assert "unfinished answer" in result.output + (getattr(result, "stderr", "") or "")
