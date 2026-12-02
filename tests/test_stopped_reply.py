"""A reply the provider ended before the model was done, for a reason that asking again cannot
mend: a refusal or a content filter, a full context window. Every client reports it, and the run
ends with an error that names the reason. Nothing of such a reply is used as an answer."""

from __future__ import annotations

import importlib
import json
import textwrap
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from uio.core.clients import (
    _GEMINI_BLOCKED,
    _GEMINI_NOT_EARLY,
    CONTEXT_FULL,
    ENDED_EARLY,
    REFUSED,
    AnthropicClient,
    GeminiClient,
    LLMResponse,
    OpenAIClient,
    TokenUsage,
    Unfinished,
)
from uio.core.runner import (
    _MAX_DETAIL_CHARS,
    StoppedReplyError,
    TruncatedAnswerError,
    UnfinishedAnswerError,
    run_agent,
)
from uio.core.tools import ToolCall
from uio.core.workflow import run_workflow

HISTORY = [{"role": "user", "content": "go"}]
HALF = "The first half of an ans"


# ── Anthropic ────────────────────────────────────────────────────────────────────────────────


def anthropic_chat(content: list, stop_reason, **message) -> LLMResponse:
    client = AnthropicClient.__new__(AnthropicClient)
    client._model = "claude-opus-5-5"
    client._tools = []
    client._complexity = "large"
    client._max_tokens = 16000
    client._last_raw_content = []
    api = MagicMock()
    api.messages.stream.return_value.__enter__.return_value.get_final_message.return_value = (
        SimpleNamespace(content=content, usage=None, stop_reason=stop_reason, **message)
    )
    client._client = api
    return client.chat("sys", list(HISTORY))


def text_block(text: str):
    return SimpleNamespace(type="text", text=text)


@pytest.mark.parametrize(
    ("stop_reason", "unfinished"),
    [
        ("refusal", Unfinished(REFUSED, "refusal")),
        (
            "model_context_window_exceeded",
            Unfinished(CONTEXT_FULL, "model_context_window_exceeded"),
        ),
        # The output limit is mended by asking for the rest, so it is reported as truncated.
        ("max_tokens", None),
        ("end_turn", None),
        ("tool_use", None),
        ("stop_sequence", None),
        ("pause_turn", None),
        (None, None),
    ],
)
def test_anthropic_reports_a_reply_that_ended_early(stop_reason, unfinished):
    response = anthropic_chat([text_block(HALF)], stop_reason)
    assert response.unfinished == unfinished
    assert response.truncated is (stop_reason == "max_tokens")
    # The client hands on what came: it is the loop that must not use it.
    assert response.text == HALF


@pytest.mark.parametrize(
    ("stop_details", "detail"),
    [
        (
            SimpleNamespace(category="cyber", explanation="Declined by policy."),
            "cyber: Declined by policy.",
        ),
        (SimpleNamespace(category="bio", explanation=None), "bio"),
        (SimpleNamespace(category=None, explanation="No category."), "No category."),
        (SimpleNamespace(category=None, explanation=None), None),
        (SimpleNamespace(), None),  # neither field is promised
        (None, None),  # nor are the details themselves
    ],
)
def test_anthropic_says_what_a_refusal_came_with(stop_details, detail):
    response = anthropic_chat([text_block(HALF)], "refusal", stop_details=stop_details)
    assert response.unfinished == Unfinished(REFUSED, "refusal", detail)


def test_anthropic_refusal_is_decided_by_the_stop_reason_and_not_by_the_details():
    # Details on a reply that did not end on a refusal change nothing.
    details = SimpleNamespace(category="cyber", explanation="Declined by policy.")
    assert anthropic_chat([text_block("done")], "end_turn", stop_details=details).unfinished is None


def test_anthropic_refusal_before_any_output_has_no_text():
    response = anthropic_chat([], "refusal")
    assert response.text is None and response.tool_calls == []
    assert response.unfinished == Unfinished(REFUSED, "refusal")


def test_anthropic_refusal_part_of_the_way_through_a_tool_call_is_still_a_refusal():
    blocks = [
        text_block("Let me look. "),
        SimpleNamespace(type="tool_use", id="t1", name="run_command", input={"command": "rm -rf"}),
    ]
    response = anthropic_chat(blocks, "refusal")
    assert response.unfinished == Unfinished(REFUSED, "refusal")
    assert [call.name for call in response.tool_calls] == ["run_command"]


# ── OpenAI-compatible providers ──────────────────────────────────────────────────────────────


def openai_chat(finish, content=HALF, tool_calls=None, **message) -> LLMResponse:
    client = OpenAIClient.__new__(OpenAIClient)
    client._model = "m"
    client._tools = []
    client._output_schema = None
    api = MagicMock()
    api.chat.completions.create.return_value = SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content=content, tool_calls=tool_calls, **message),
                finish_reason=finish,
            )
        ],
        usage=None,
    )
    client._client = api
    return client.chat("sys", client.build_history("go"))


def openai_call(arguments: str):
    return SimpleNamespace(
        id="c1", function=SimpleNamespace(name="run_command", arguments=arguments)
    )


@pytest.mark.parametrize(
    ("finish", "unfinished"),
    [
        ("content_filter", Unfinished(REFUSED, "content_filter")),
        ("stop", None),
        ("length", None),
        ("tool_calls", None),
        ("function_call", None),
        (None, None),
    ],
)
def test_openai_reports_a_reply_its_content_filter_cut(finish, unfinished):
    response = openai_chat(finish)
    assert response.unfinished == unfinished
    assert response.truncated is (finish == "length")
    assert response.text == HALF


@pytest.mark.parametrize(
    ("refusal", "unfinished"),
    [
        ("I can't help with that.", Unfinished(REFUSED, "refusal", "I can't help with that.")),
        ("  I can't.\n", Unfinished(REFUSED, "refusal", "I can't.")),
        (None, None),
        ("", None),
        ("   ", None),
        (MagicMock(), None),  # a gateway that sends something other than text
    ],
)
def test_openai_reports_a_reply_the_model_declined(refusal, unfinished):
    # The refusal takes the place of the content, and the finish reason is an ordinary stop.
    response = openai_chat("stop", content=None, refusal=refusal)
    assert response.unfinished == unfinished


def test_openai_message_without_a_refusal_field_is_not_a_refusal():
    # An OpenAI-compatible server need not send the field at all.
    assert openai_chat("stop").unfinished is None


def test_openai_content_filter_wins_over_the_refusal_field():
    response = openai_chat("content_filter", refusal="I can't help with that.")
    assert response.unfinished == Unfinished(REFUSED, "content_filter")


@pytest.mark.parametrize(
    ("finish", "truncated", "unfinished"),
    [
        ("content_filter", False, Unfinished(REFUSED, "content_filter")),
        ("length", True, None),
    ],
)
def test_openai_reply_cut_inside_a_tool_call_says_why_it_ended(finish, truncated, unfinished):
    # Half a call's arguments are not JSON. Why the reply ended must still reach the loop.
    response = openai_chat(finish, tool_calls=[openai_call('{"command": "rm -rf buil')])
    assert response.truncated is truncated and response.unfinished == unfinished
    assert response.tool_calls == [ToolCall(name="run_command", args={}, call_id="c1")]


@pytest.mark.parametrize("finish", ["tool_calls", "stop"])
def test_openai_broken_arguments_in_a_whole_reply_are_still_an_error(finish):
    with pytest.raises(json.JSONDecodeError):
        openai_chat(finish, tool_calls=[openai_call('{"command": "rm -rf buil')])


def test_openai_whole_tool_call_is_read_as_before():
    response = openai_chat(
        "tool_calls", content=None, tool_calls=[openai_call('{"command": "ls"}')]
    )
    assert response.tool_calls == [
        ToolCall(name="run_command", args={"command": "ls"}, call_id="c1")
    ]
    assert response.unfinished is None and response.truncated is False


# ── Gemini ───────────────────────────────────────────────────────────────────────────────────


def gemini_chat(candidates, **response) -> LLMResponse:
    client = GeminiClient.__new__(GeminiClient)
    client._model = "m"
    client._types = MagicMock()
    client._func_decls = []
    client._output_schema = None
    api = MagicMock()
    response.setdefault("usage_metadata", None)
    api.models.generate_content.return_value = SimpleNamespace(candidates=candidates, **response)
    client._client = api
    return client.chat("sys", client.build_history("go"))


def gemini_candidate(finish, text: str | None = "half", **candidate):
    parts = [SimpleNamespace(text=text, function_call=None)] if text else []
    candidate.setdefault("content", SimpleNamespace(parts=parts))
    return SimpleNamespace(finish_reason=finish, **candidate)


BLOCKED = [
    "SAFETY",
    "RECITATION",
    "LANGUAGE",
    "BLOCKLIST",
    "PROHIBITED_CONTENT",
    "SPII",
    "IMAGE_SAFETY",
    "IMAGE_PROHIBITED_CONTENT",
    "IMAGE_RECITATION",
    "MODEL_ARMOR",
    "ESCALATION",
    "PUP_LIMITED_DISABLED",
]
NOT_FINISHED = [
    "OTHER",
    "MALFORMED_FUNCTION_CALL",
    "UNEXPECTED_TOOL_CALL",
    "TOO_MANY_TOOL_CALLS",
    "MISSING_THOUGHT_SIGNATURE",
    "MALFORMED_RESPONSE",
    "IMAGE_OTHER",
    "NO_IMAGE",
    "CONTINUATION",
    "A_REASON_ADDED_LATER",
]


@pytest.mark.parametrize("finish", BLOCKED)
def test_gemini_reports_a_reply_its_filters_blocked(finish):
    # The SDK gives an enum member; its name is what is compared.
    response = gemini_chat([gemini_candidate(SimpleNamespace(name=finish))])
    assert response.unfinished == Unfinished(REFUSED, finish)
    assert response.truncated is False


@pytest.mark.parametrize("finish", NOT_FINISHED)
def test_gemini_reports_any_other_end_that_is_not_a_natural_stop(finish):
    response = gemini_chat([gemini_candidate(SimpleNamespace(name=finish))])
    assert response.unfinished == Unfinished(ENDED_EARLY, finish)


@pytest.mark.parametrize(
    ("finish", "truncated"),
    [
        (SimpleNamespace(name="STOP"), False),
        (SimpleNamespace(name="MAX_TOKENS"), True),
        (SimpleNamespace(name="FINISH_REASON_UNSPECIFIED"), False),
        ("STOP", False),  # a plain string, as a dict response carries it
        (None, False),
        (MagicMock(), False),  # no name to read: nothing is known about how it ended
    ],
)
def test_gemini_natural_stop_and_output_limit_are_not_an_early_end(finish, truncated):
    response = gemini_chat([gemini_candidate(finish)])
    assert response.unfinished is None and response.truncated is truncated
    assert response.text == "half"


def test_gemini_finish_reason_as_a_plain_string_is_read_too():
    assert gemini_chat([gemini_candidate("SAFETY")]).unfinished == Unfinished(REFUSED, "SAFETY")


def test_gemini_classifies_every_finish_reason_the_sdk_has():
    # The members of the real enum, read the way the client reads them.
    from google.genai import types

    names = {member.name for member in types.FinishReason}
    assert {"STOP", "MAX_TOKENS", "SAFETY"} <= names
    assert set(BLOCKED) == set(_GEMINI_BLOCKED)
    for member in types.FinishReason:
        unfinished = gemini_chat([gemini_candidate(member)]).unfinished
        if member.name in _GEMINI_NOT_EARLY:
            assert unfinished is None, member.name
        elif member.name in _GEMINI_BLOCKED:
            assert unfinished == Unfinished(REFUSED, member.name), member.name
        else:
            assert unfinished == Unfinished(ENDED_EARLY, member.name), member.name


def test_every_gemini_block_reason_is_a_name_the_sdk_has():
    # A name in the list that the SDK does not have would be a slip of the pen.
    from google import genai
    from google.genai import types

    if tuple(int(part) for part in genai.__version__.split(".")[:2]) < (3, 6):
        pytest.skip("this google-genai is older than some of the reasons in the list")
    assert _GEMINI_BLOCKED <= {member.name for member in types.FinishReason}


def test_gemini_says_what_the_end_came_with():
    candidate = gemini_candidate(SimpleNamespace(name="SAFETY"), finish_message=" Blocked. ")
    assert gemini_chat([candidate]).unfinished == Unfinished(REFUSED, "SAFETY", "Blocked.")


@pytest.mark.parametrize("content", [None, SimpleNamespace(parts=None), SimpleNamespace()])
def test_gemini_blocked_reply_with_no_content_is_read_without_an_error(content):
    response = gemini_chat([gemini_candidate(SimpleNamespace(name="SAFETY"), content=content)])
    assert response.text is None and response.tool_calls == []
    assert response.unfinished == Unfinished(REFUSED, "SAFETY")


@pytest.mark.parametrize("candidates", [None, []])
@pytest.mark.parametrize(
    ("feedback", "unfinished"),
    [
        (
            SimpleNamespace(block_reason=SimpleNamespace(name="SAFETY")),
            Unfinished(REFUSED, "SAFETY", "the prompt was blocked"),
        ),
        (
            SimpleNamespace(
                block_reason=SimpleNamespace(name="OTHER"), block_reason_message="Not allowed."
            ),
            Unfinished(REFUSED, "OTHER", "the prompt was blocked: Not allowed."),
        ),
        (
            SimpleNamespace(block_reason="PROHIBITED_CONTENT"),
            Unfinished(REFUSED, "PROHIBITED_CONTENT", "the prompt was blocked"),
        ),
    ],
)
def test_gemini_reports_a_prompt_its_filters_blocked(candidates, feedback, unfinished):
    # A blocked prompt comes back with no candidate, and its tokens are still counted.
    usage = SimpleNamespace(prompt_token_count=40, candidates_token_count=0)
    response = gemini_chat(candidates, prompt_feedback=feedback, usage_metadata=usage)
    assert response.unfinished == unfinished
    assert response.text is None and response.tool_calls == []
    assert response.usage == TokenUsage(40, 0)


@pytest.mark.parametrize(
    "feedback", [None, SimpleNamespace(), SimpleNamespace(block_reason=None), MagicMock()]
)
def test_gemini_reply_with_no_candidate_and_no_reason_is_a_provider_failure(feedback):
    with pytest.raises(RuntimeError, match="no candidate"):
        gemini_chat([], prompt_feedback=feedback)


# ── the SDKs' own reply objects ──────────────────────────────────────────────────────────────
#
# The stand-ins above have whatever fields a test gives them, and the clients read every field
# with a default. A field name the SDK does not have would pass all of them. These replies are
# built from the SDKs' own types.


def sdk_anthropic_chat(**fields) -> LLMResponse:
    from anthropic.types import Message

    message = Message.construct(
        id="msg_1",
        type="message",
        role="assistant",
        model="claude-opus-5-5",
        content=[{"type": "text", "text": HALF}],
        stop_sequence=None,
        usage={"input_tokens": 3, "output_tokens": 2},
        **fields,
    )
    client = AnthropicClient.__new__(AnthropicClient)
    client._model = "claude-opus-5-5"
    client._tools = []
    client._complexity = "small"
    client._max_tokens = 16000
    client._last_raw_content = []
    api = MagicMock()
    api.messages.stream.return_value.__enter__.return_value.get_final_message.return_value = message
    client._client = api
    return client.chat("sys", list(HISTORY))


def sdk_openai_chat(finish: str, **message) -> LLMResponse:
    from openai.types.chat import ChatCompletion

    completion = ChatCompletion.construct(
        id="c1",
        object="chat.completion",
        created=1,
        model="m",
        choices=[
            {"index": 0, "finish_reason": finish, "message": {"role": "assistant", **message}}
        ],
    )
    client = OpenAIClient.__new__(OpenAIClient)
    client._model = "m"
    client._tools = []
    client._output_schema = None
    api = MagicMock()
    api.chat.completions.create.return_value = completion
    client._client = api
    return client.chat("sys", client.build_history("go"))


def sdk_gemini_chat(**fields) -> LLMResponse:
    from google.genai import types

    client = GeminiClient.__new__(GeminiClient)
    client._model = "m"
    client._types = MagicMock()
    client._func_decls = []
    client._output_schema = None
    api = MagicMock()
    api.models.generate_content.return_value = types.GenerateContentResponse.model_validate(fields)
    client._client = api
    return client.chat("sys", client.build_history("go"))


def test_anthropic_sdk_message_that_ended_on_a_refusal():
    details = {"type": "refusal", "category": "cyber", "explanation": "Declined by policy."}
    response = sdk_anthropic_chat(stop_reason="refusal", stop_details=details)
    assert response.unfinished == Unfinished(REFUSED, "refusal", "cyber: Declined by policy.")
    assert response.text == HALF and response.usage == TokenUsage(3, 2)


def test_anthropic_sdk_message_that_ended_on_a_refusal_without_details():
    response = sdk_anthropic_chat(stop_reason="refusal", stop_details=None)
    assert response.unfinished == Unfinished(REFUSED, "refusal")


def test_anthropic_sdk_message_that_ended_on_a_full_context_window():
    response = sdk_anthropic_chat(stop_reason="model_context_window_exceeded")
    assert response.unfinished == Unfinished(CONTEXT_FULL, "model_context_window_exceeded")


@pytest.mark.parametrize(("stop_reason", "truncated"), [("end_turn", False), ("max_tokens", True)])
def test_anthropic_sdk_message_that_did_not_end_early(stop_reason, truncated):
    response = sdk_anthropic_chat(stop_reason=stop_reason, stop_details=None)
    assert response.unfinished is None and response.truncated is truncated


def test_openai_sdk_completion_its_content_filter_cut():
    response = sdk_openai_chat("content_filter", content=HALF)
    assert response.unfinished == Unfinished(REFUSED, "content_filter") and response.text == HALF


def test_openai_sdk_completion_the_model_declined():
    response = sdk_openai_chat("stop", content=None, refusal="I can't help with that.")
    assert response.unfinished == Unfinished(REFUSED, "refusal", "I can't help with that.")


def test_openai_sdk_completion_cut_inside_a_tool_call():
    call = {
        "id": "c1",
        "type": "function",
        "function": {"name": "run_command", "arguments": '{"command": "rm -rf buil'},
    }
    response = sdk_openai_chat("content_filter", content=None, tool_calls=[call])
    assert response.unfinished == Unfinished(REFUSED, "content_filter")
    assert response.tool_calls == [ToolCall(name="run_command", args={}, call_id="c1")]


@pytest.mark.parametrize(("finish", "truncated"), [("stop", False), ("length", True)])
def test_openai_sdk_completion_that_did_not_end_early(finish, truncated):
    response = sdk_openai_chat(finish, content="done", refusal=None)
    assert response.unfinished is None and response.truncated is truncated


def test_gemini_sdk_response_its_filters_blocked_with_no_content():
    response = sdk_gemini_chat(candidates=[{"finish_reason": "SAFETY", "finish_message": "No."}])
    assert response.unfinished == Unfinished(REFUSED, "SAFETY", "No.")
    assert response.text is None and response.tool_calls == []


def test_gemini_sdk_response_the_provider_gave_up():
    candidate = {
        "content": {"role": "model", "parts": []},
        "finish_reason": "MALFORMED_FUNCTION_CALL",
    }
    response = sdk_gemini_chat(candidates=[candidate])
    assert response.unfinished == Unfinished(ENDED_EARLY, "MALFORMED_FUNCTION_CALL")


def test_gemini_sdk_response_to_a_blocked_prompt():
    response = sdk_gemini_chat(
        prompt_feedback={"block_reason": "SAFETY", "block_reason_message": "Not allowed."},
        usage_metadata={"prompt_token_count": 40},
    )
    assert response.unfinished == Unfinished(
        REFUSED, "SAFETY", "the prompt was blocked: Not allowed."
    )
    assert response.usage == TokenUsage(40, 0)


@pytest.mark.parametrize(("finish", "truncated"), [("STOP", False), ("MAX_TOKENS", True)])
def test_gemini_sdk_response_that_did_not_end_early(finish, truncated):
    candidate = {"content": {"role": "model", "parts": [{"text": "half"}]}, "finish_reason": finish}
    response = sdk_gemini_chat(candidates=[candidate])
    assert response.unfinished is None and response.truncated is truncated
    assert response.text == "half"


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
        patch("uio.core.runner.make_client", return_value=client) as make,
        patch("uio.core.runner.select_provider_chain", return_value=list(chain)),
        patch("uio.core.runner.execute_tool", execute),
    ):
        try:
            return run_agent(**definition(tmp_path, frontmatter))
        finally:
            client.providers_started = make.call_count


USAGE = TokenUsage(10, 5, 0, 0)
REFUSAL = Unfinished(REFUSED, "refusal", "cyber")
FULL = Unfinished(CONTEXT_FULL, "model_context_window_exceeded")
MALFORMED = Unfinished(ENDED_EARLY, "MALFORMED_FUNCTION_CALL")
CALL = ToolCall(name="run_command", args={"command": "rm -rf buil"}, call_id="t1")


def ended(unfinished: Unfinished, text: str | None = HALF, calls=()) -> LLMResponse:
    return LLMResponse(text=text, tool_calls=list(calls), usage=USAGE, unfinished=unfinished)


def cut(text: str | None) -> LLMResponse:
    return LLMResponse(text=text, tool_calls=[], usage=USAGE, truncated=True)


def whole(text: str) -> LLMResponse:
    return LLMResponse(text=text, tool_calls=[], usage=USAGE)


def calling(*calls: ToolCall) -> LLMResponse:
    return LLMResponse(text=None, tool_calls=list(calls), usage=USAGE)


def ledger_entry(tmp_path) -> dict:
    with open(tmp_path / "l.jsonl") as ledger:
        return json.loads(ledger.read().splitlines()[-1])


@pytest.mark.parametrize(
    ("unfinished", "said"),
    [
        (REFUSAL, "the provider declined or blocked the reply (anthropic: refusal, cyber)"),
        (
            Unfinished(REFUSED, "content_filter"),
            "the provider declined or blocked the reply (anthropic: content_filter)",
        ),
        (
            FULL,
            "the reply stopped because the model's context window was full"
            " (anthropic: model_context_window_exceeded):"
            " give the agent less to read, or a model with a larger window",
        ),
        (
            MALFORMED,
            "the provider ended the reply before the model was done"
            " (anthropic: MALFORMED_FUNCTION_CALL)",
        ),
        (
            # A kind this loop has no words for is still an end, and is still named.
            Unfinished("a_kind_added_later", "NEW_REASON"),
            "the provider ended the reply before the model was done (anthropic: NEW_REASON)",
        ),
    ],
)
def test_a_reply_the_provider_ended_is_an_error_that_names_the_reason(
    tmp_path, capsys, unfinished, said
):
    client = scripted_client(ended(unfinished))
    with pytest.raises(StoppedReplyError) as caught:
        run(client, tmp_path)
    error = caught.value
    assert str(error) == said
    assert (error.kind, error.reason, error.detail) == tuple(unfinished)
    # What was written is kept on the error, and nowhere else.
    assert error.partial == HALF
    printed = capsys.readouterr().out
    assert HALF not in printed and "Agent finished" not in printed
    assert f"[stopped] {said}" in printed
    # Asking again would end the same way: the model is not asked.
    assert client.chat.call_count == 1
    client.append_turn.assert_not_called()
    client.append_user_text.assert_not_called()


def test_a_reply_the_provider_ended_with_no_text_is_an_error_too(tmp_path):
    client = scripted_client(ended(REFUSAL, text=None))
    with pytest.raises(StoppedReplyError) as caught:
        run(client, tmp_path)
    assert caught.value.partial == ""


def test_both_ways_an_answer_can_be_unfinished_are_caught_as_one(tmp_path):
    assert issubclass(StoppedReplyError, UnfinishedAnswerError)
    assert issubclass(TruncatedAnswerError, UnfinishedAnswerError)
    # A caller that handles a cut-off answer alone does not take a refusal for one.
    assert not issubclass(StoppedReplyError, TruncatedAnswerError)
    with pytest.raises(UnfinishedAnswerError):
        run(scripted_client(ended(FULL)), tmp_path)


def test_a_reply_the_provider_ended_runs_none_of_its_tool_calls(tmp_path):
    client = scripted_client(ended(REFUSAL, text=None, calls=[CALL]), whole("Done."))
    execute = MagicMock(return_value="ok")
    with pytest.raises(StoppedReplyError):
        run(client, tmp_path, tool=execute)
    execute.assert_not_called()
    client.append_turn.assert_not_called()
    assert client.chat.call_count == 1


def test_a_reply_the_provider_ended_after_tool_turns_ends_the_run(tmp_path):
    first = ToolCall(name="run_command", args={"command": "ls"}, call_id="t0")
    client = scripted_client(calling(first), ended(FULL, calls=[CALL]), whole("Done."))
    execute = MagicMock(return_value="ok")
    with pytest.raises(StoppedReplyError, match="context window was full"):
        run(client, tmp_path, tool=execute)
    # The call of the whole turn ran. The one in the reply that was ended did not.
    assert [c.args[0] for c in execute.call_args_list] == [first]
    assert client.chat.call_count == 2


def test_the_cost_of_a_run_the_provider_ended_is_on_the_ledger(tmp_path):
    first = ToolCall(name="run_command", args={"command": "ls"}, call_id="t0")
    client = scripted_client(calling(first), ended(REFUSAL))
    with pytest.raises(StoppedReplyError):
        run(client, tmp_path)
    with open(tmp_path / "l.jsonl") as ledger:
        entries = [json.loads(line) for line in ledger.read().splitlines()]
    assert len(entries) == 1  # written once, not once by each handler on the way out
    assert entries[0]["prompt_tokens"] == 20 and entries[0]["completion_tokens"] == 10


@pytest.mark.parametrize("unfinished", [REFUSAL, FULL, MALFORMED])
def test_a_reply_the_provider_ended_is_not_retried_on_the_next_provider(tmp_path, unfinished):
    client = scripted_client(ended(unfinished), whole("An answer from the second provider."))
    with pytest.raises(StoppedReplyError):
        run(client, tmp_path, chain=("anthropic", "openai"))
    assert client.providers_started == 1  # the second provider was never started
    assert client.build_history.call_count == 1 and client.chat.call_count == 1


def test_a_provider_failure_still_moves_to_the_next_provider(tmp_path):
    client = scripted_client(RuntimeError("Gemini returned no candidate"), whole("Done."))
    assert run(client, tmp_path, chain=("gemini", "openai")) == "Done."
    assert client.providers_started == 2


def test_a_continuation_the_provider_ended_is_an_error_that_keeps_what_was_written(
    tmp_path, capsys
):
    client = scripted_client(cut("alpha\nbe"), ended(REFUSAL, text="beta gam"), whole("ma"))
    with pytest.raises(StoppedReplyError) as caught:
        run(client, tmp_path)
    assert caught.value.partial == "alpha\nbeta gam"
    assert client.chat.call_count == 2  # not asked for the rest a second time
    assert ledger_entry(tmp_path)["completion_tokens"] == 10
    # The first part was printed as it came. The part the provider ended is not.
    printed = capsys.readouterr().out
    assert "alpha" in printed and "beta gam" not in printed


def test_the_final_turn_at_the_cap_can_be_ended_by_the_provider_too(tmp_path, capsys):
    read = ToolCall(name="read_file", args={"path": "x"}, call_id="t1")
    client = scripted_client(calling(read), ended(FULL, text="From what was re"))
    with pytest.raises(StoppedReplyError) as caught:
        run(
            client,
            tmp_path,
            "builtin-tools: [read_file]\nguardrails:\n  max_turns: 1\n  final_turn: true\n",
        )
    assert caught.value.partial == "From what was re"
    assert ledger_entry(tmp_path)["completion_tokens"] == 10
    printed = capsys.readouterr().out
    assert "From what was re" not in printed and "Agent finished" not in printed


def test_a_long_explanation_is_kept_to_one_line_in_the_error(tmp_path):
    explanation = "This request was declined.\n\n" + "It touches a restricted area. " * 20
    client = scripted_client(ended(Unfinished(REFUSED, "refusal", explanation)))
    with pytest.raises(StoppedReplyError) as caught:
        run(client, tmp_path)
    message = str(caught.value)
    assert "\n" not in message
    shown = message.split("refusal, ", 1)[1].rsplit(")", 1)[0]
    assert shown.startswith("This request was declined. It touches a restricted area.")
    assert shown.endswith("…") and len(shown) <= _MAX_DETAIL_CHARS + 1
    assert caught.value.detail == explanation  # the whole of it stays on the error


def test_a_whole_answer_is_returned_as_before(tmp_path, capsys):
    client = scripted_client(whole("Done."))
    assert run(client, tmp_path) == "Done."
    printed = capsys.readouterr().out
    assert "Done." in printed and "Agent finished" in printed and "[stopped]" not in printed


def test_a_cut_off_answer_is_still_asked_for_again(tmp_path):
    client = scripted_client(cut("alpha\nbe"), whole("beta\ngamma"))
    assert run(client, tmp_path) == "alpha\nbeta\ngamma"


# ── the command line and workflows ───────────────────────────────────────────────────────────

STOPPED = StoppedReplyError(
    "the provider declined or blocked the reply (anthropic: refusal, cyber)", HALF, REFUSAL
)


@pytest.mark.parametrize(
    ("module", "group"),
    [
        ("uio.cli.agent", "agent_group"),
        ("uio.cli.skill", "skill_group"),
        ("uio.cli.prompt", "prompt_group"),
    ],
)
def test_the_command_line_reports_the_reply_the_provider_ended_and_fails(module, group):
    with patch(f"{module}.run_agent", side_effect=STOPPED):
        result = CliRunner().invoke(
            getattr(importlib.import_module(module), group), ["run", "writer"]
        )
    assert result.exit_code == 1
    output = result.output + (getattr(result, "stderr", "") or "")
    assert "Error: unfinished answer — the provider declined or blocked the reply" in output
    assert "(anthropic: refusal, cyber)" in output
    assert HALF not in output


def test_one_item_of_a_foreach_the_provider_ended_fails_the_command(tmp_path):
    def run_item(name, item, **kwargs):
        if item == "second":
            raise STOPPED

    with patch("uio.cli.agent.run_agent", side_effect=run_item):
        result = CliRunner().invoke(
            importlib.import_module("uio.cli.agent").agent_group,
            ["run", "writer", "--foreach", "first\nsecond\nthird"],
        )
    assert result.exit_code == 1
    output = result.output + (getattr(result, "stderr", "") or "")
    assert "[foreach] Error for item 'second': the provider declined or blocked the reply" in output
    assert "Unexpected error" not in output


WORKFLOW_CFG = {
    "runtime": {
        "default_provider": None,
        "timeout": 10,
        "max_iterations": 5,
        "max_iterations_large": 10,
        "cost_ledger": "uio_cost.jsonl",
        "routing_chain": None,
        "context_max_tokens": 1000,
        "anthropic_max_tokens": None,
    },
    "large_agents": {"names": []},
    "attribution": {"enabled": True},
    "mcp": {},
    "mcp_plugins": [],
}


def test_a_workflow_halts_at_the_step_the_provider_ended(tmp_path, capsys):
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    (workflows / "two.workflow.md").write_text(
        textwrap.dedent("""\
            ---
            name: two
            description: D.
            steps:
              - name: draft
                agent: drafter
                output: draft
              - name: review
                agent: reviewer
                arg: "{{ draft }}"
            ---
            Body.
        """)
    )
    cfg = dict(WORKFLOW_CFG)
    cfg["dirs"] = {
        "workflows": str(workflows),
        "agents": str(tmp_path / "agents"),
        "skills": str(tmp_path / "skills"),
        "prompts": str(tmp_path / "prompts"),
        "memory": None,
    }
    started: list[str] = []

    def run_step(name, arg, **kwargs):
        started.append(name)
        raise STOPPED

    with patch("uio.core.runner.run_agent", side_effect=run_step):
        with pytest.raises(SystemExit) as halted:
            run_workflow("two", None, cfg=cfg)
    assert halted.value.code == 1
    # The next step is never handed half an answer as if it were the whole.
    assert started == ["drafter"]
    errors = capsys.readouterr().err
    assert "Workflow halted at step 'draft': unfinished answer —" in errors
    assert "(anthropic: refusal, cyber)" in errors
