"""Main tool-use loop for agents, skills, and prompts."""

from __future__ import annotations

from dataclasses import dataclass
from functools import partial, wraps

import fnmatch
import glob as _glob
import json
import os
import sys
import threading
import time
from typing import Callable

from uio import __version__
from uio.core.attribution import build_attribution_instructions
from uio.core.clients import (
    CONTEXT_FULL,
    ENDED_EARLY,
    REFUSED,
    Unfinished,
    make_client,
    probe_tool_calling,
)
from uio.core.fs_tools import FS_TOOL_SCHEMAS, FS_WRITE_TOOLS
from uio.core.identities import KNOWN_ROLES
from uio.core.ledger import DEFAULT_LEDGER_PATH, estimate_cost_usd, write_cost_ledger
from uio.core.mcp import make_mcp_clients
from uio.core.memory import build_memory_section, clear_session_memory, estimate_tokens
from uio.core.routing import infer_complexity, select_model, select_provider_chain
from uio.core.tools import BUILTIN_TOOLS, DEFAULT_BUILTIN_TOOLS, DEFAULT_TIMEOUT, execute_tool
from uio.core.vcs import build_tool_alias_section
from uio.schema.parser import load_definition


class GuardrailError(Exception):
    """Raised when a per-definition guardrail limit is exceeded."""


class IdentityError(Exception):
    """Raised when VCS identity configuration or authentication fails."""


class UnfinishedAnswerError(Exception):
    """The run ended without its answer, and not through a failure of the provider.

    ``partial`` holds what was written, so a caller can keep it as an unfinished answer. It must
    never be taken for a finished one."""

    def __init__(self, message: str, partial: str) -> None:
        super().__init__(message)
        self.partial = partial


class TruncatedAnswerError(UnfinishedAnswerError):
    """The final answer was still cut off at the output limit after every continuation."""


class StoppedReplyError(UnfinishedAnswerError):
    """The provider ended a reply before the model was done, and not at the output limit: a
    refusal or a content filter, a full context window, a reply it gave up.

    ``kind`` is uio's word for what happened (``uio.core.clients.REFUSED``, ``CONTEXT_FULL``,
    ``ENDED_EARLY``), ``reason`` is the provider's own, and ``detail`` is anything else it said.
    ``partial`` is the text that came before the end. After a refusal it is to be thrown away."""

    def __init__(self, message: str, partial: str, unfinished: Unfinished) -> None:
        super().__init__(message, partial)
        self.kind = unfinished.kind
        self.reason = unfinished.reason
        self.detail = unfinished.detail


class ProviderExhaustedError(Exception):
    """Raised when all configured LLM providers have been tried and failed."""


_DEFAULT_MAX_ITERATIONS = 10
_DEFAULT_MAX_ITERATIONS_LARGE = 25

_RETRYABLE_SUBSTRINGS = (
    "503",
    "429",
    "UNAVAILABLE",
    "RESOURCE_EXHAUSTED",
    "Too Many Requests",
    "rate limit",
)
_MAX_CHAT_RETRIES = 3
_RETRY_BACKOFF = [5, 15, 30]  # seconds — enough for Gemini high-demand 503s to clear


def _is_retryable(exc: Exception) -> bool:
    msg = str(exc)
    return any(s in msg for s in _RETRYABLE_SUBSTRINGS)


def _build_context_section(globs: list[str], project_root: str, max_tokens: int) -> str:
    """Resolve file globs and return a ## Context block for the system prompt.

    Files that match no globs are silently skipped.  Once the running token total
    reaches *max_tokens* the current file is truncated with a marker and no further
    files are read.  Returns an empty string when nothing matches.
    """
    if not globs:
        return ""

    sections: list[str] = []
    total_tokens = 0
    cap_reached = False
    seen: set[str] = set()

    for pattern in globs:
        if cap_reached:
            break
        matched = sorted(_glob.glob(os.path.join(project_root, pattern), recursive=True))
        for fpath in matched:
            if cap_reached:
                break
            if not os.path.isfile(fpath):
                continue
            real = os.path.realpath(fpath)
            if real in seen:
                continue
            seen.add(real)
            try:
                with open(fpath, encoding="utf-8", errors="replace") as fh:
                    content = fh.read()
            except OSError:
                continue

            file_tokens = estimate_tokens(content)
            rel_path = os.path.relpath(fpath, project_root)
            remaining = max_tokens - total_tokens

            if file_tokens <= remaining:
                sections.append(f"### {rel_path}\n\n{content}")
                total_tokens += file_tokens
                if total_tokens >= max_tokens:
                    cap_reached = True
            else:
                cutoff = remaining * 4
                omitted = file_tokens - remaining
                sections.append(
                    f"### {rel_path}\n\n{content[:cutoff]}\n[truncated — {omitted} tokens omitted]"
                )
                cap_reached = True

    if not sections:
        return ""

    body = "\n\n---\n\n".join(sections)
    return f"## Context\n\n{body}\n\n"


def _inject_vcs_identity(frontmatter: dict) -> str | None:
    """Set credentials for a VCS identity agent; return the resolved role or None.

    Reads ``vcs-identity`` first; falls back to the deprecated ``github-identity``
    field with a warning.  When neither field is set this is a no-op.

    Only GitHub App authentication is implemented. Any other ``vcs-provider``
    value is rejected with a hard error.

    When a GitHub identity IS declared, App credentials are mandatory — no
    fallback to GITHUB_PERSONAL_ACCESS_TOKEN is permitted.
    """
    role = frontmatter.get("vcs-identity")
    if role is None:
        legacy = frontmatter.get("github-identity")
        if legacy:
            print(
                f"  [vcs-identity] Warning: 'github-identity' is deprecated —"
                f" use 'vcs-identity: {legacy}' instead.",
                file=sys.stderr,
            )
            role = legacy
    if not role:
        os.environ.pop("_UIO_APP_IDENTITY_ACTIVE", None)
        return None

    provider = frontmatter.get("vcs-provider", "github")

    if provider != "github":
        raise IdentityError(
            f"Error: vcs-provider '{provider}' is not supported — only 'github' is implemented.\n"
            f"  See docs/providers/ for the list of supported providers."
        )

    if role not in KNOWN_ROLES:
        raise IdentityError(
            f"Error: unsupported vcs-identity value '{role}' — must be one of {sorted(KNOWN_ROLES)}"
        )

    from uio.providers.github.app import (
        GitHubAppError,
        env_vars_present,
        get_token_for_identity,
    )

    if not env_vars_present(role):
        role_upper = role.upper()
        prefix = f"GITHUB_APP_{role_upper}_"
        missing = ", ".join(f"{prefix}{s}" for s in ("ID", "INSTALLATION_ID", "PRIVATE_KEY"))
        raise IdentityError(
            f"Error: 'vcs-identity: {role}' requires App credentials but env vars are not set.\n"
            f"  Missing: {missing}\n"
            f"  Falling back to GITHUB_PERSONAL_ACCESS_TOKEN is not permitted for identity agents.\n"
            f"  See docs/provisioning/ for setup instructions."
        )

    try:
        token = get_token_for_identity(role)
        os.environ["GH_TOKEN"] = token
        os.environ["_UIO_APP_IDENTITY_ACTIVE"] = "1"
        print(f"  [vcs-identity] authenticated as '{role}' GitHub App identity")
    except GitHubAppError as exc:
        raise IdentityError(
            f"Error: could not obtain GitHub App token for identity '{role}': {exc}\n"
            f"  Falling back to GITHUB_PERSONAL_ACCESS_TOKEN is not permitted for identity agents."
        ) from exc
    return role


# What a run sets in the environment for its identity.
_IDENTITY_ENV_VARS = ("GH_TOKEN", "_UIO_APP_IDENTITY_ACTIVE")
_identity_env_lock = threading.Lock()
_identity_env_runs = 0
_identity_env_saved: dict[str, str | None] = {}


def _restores_identity_env(func):
    """Put back what a run set in the environment for its identity, however the run ends.

    The steps of a workflow run in one process, so an App token left in ``GH_TOKEN`` would be the
    token of every step after it. A ``GH_TOKEN`` that was set before the run is there again after
    it, and one that was not is gone. Runs that overlap (``--foreach`` with concurrency) share the
    environment: the first to start saves it, and the last to end puts it back."""

    @wraps(func)
    def wrapper(*args, **kwargs):
        global _identity_env_runs
        with _identity_env_lock:
            if _identity_env_runs == 0:
                _identity_env_saved.clear()
                for name in _IDENTITY_ENV_VARS:
                    _identity_env_saved[name] = os.environ.get(name)
            _identity_env_runs += 1
        try:
            return func(*args, **kwargs)
        finally:
            with _identity_env_lock:
                _identity_env_runs -= 1
                if _identity_env_runs == 0:
                    for name, value in _identity_env_saved.items():
                        if value is None:
                            os.environ.pop(name, None)
                        else:
                            os.environ[name] = value

    return wrapper


@dataclass
class _Totals:
    """The tokens of one run so far, by kind."""

    prompt: int = 0
    completion: int = 0
    cache_read: int = 0
    cache_write: int = 0

    def add(self, usage) -> None:
        if usage:
            self.prompt += usage.prompt_tokens
            self.completion += usage.completion_tokens
            self.cache_read += usage.cache_read_tokens
            self.cache_write += usage.cache_write_tokens


def _record_cost(
    agent_name: str,
    provider: str,
    model: str,
    totals: _Totals,
    ledger_path: str,
    workflow: str | None,
    workflow_run_id: str | None,
    cost_callback,
) -> None:
    """Write the run's ledger entry and tell the caller what it cost."""
    write_cost_ledger(
        agent_name,
        provider,
        model,
        totals.prompt,
        totals.completion,
        ledger_path,
        workflow=workflow,
        workflow_run_id=workflow_run_id,
        cache_read_tokens=totals.cache_read,
        cache_write_tokens=totals.cache_write,
    )
    if cost_callback is not None:
        cost_callback(agent_name, provider, model, totals.prompt, totals.completion)


FINAL_TURN_NOTE = (
    "You have reached the limit on tool calls for this run, and no tool will run any more. "
    "Give your final answer now, from what you have already found, in the form your instructions "
    "ask for. Say plainly what you did not get to."
)

# A provider stops a reply at its output limit (max_tokens) without saying so in the text, and
# thinking counts toward that limit: a long answer after long thinking ends mid-sentence.
#
# The continuation starts the cut-off line again instead of carrying on in mid-line. Where a reply
# is cut is a token boundary, and the white space there is not reliably kept on either side: a
# continuation in mid-line was seen to turn "147 21609" into "14721609". A seam at the start of a
# line loses nothing.
CONTINUE_NOTE = (
    "Your answer was cut off at the output limit, in the middle of the line shown below. Write "
    "that line again from its beginning, in full, and carry on from there to the end of the "
    "answer. Do not repeat anything that came before that line, do not start over, and do not "
    "mention the interruption.\n\nThe line that was cut off:\n{line}"
)

CONTINUE_AFTER_LINE_NOTE = (
    "Your answer was cut off at the output limit, after the line shown below. Carry on with what "
    "follows that line, to the end of the answer. Do not repeat that line or anything before "
    "it, do not start over, and do not mention the interruption.\n\nThe last line you wrote:\n"
    "{line}"
)

RESTART_NOTE = (
    "Your reply was cut off at the output limit before any of the answer was written. Give your "
    "answer now, and keep the reasoning before it short."
)

CUT_OFF_CALL_NOTE = (
    "[not run: this reply was cut off at the output limit, so the arguments of this call may be "
    "incomplete. Make the call again, with less text before it.]"
)

# What a reply the provider ended early is called in the error, by kind. There is no rest of the
# answer to ask for after any of them, which sets them apart from a reply cut off at the output
# limit.
_STOPPED = {
    REFUSED: "the provider declined or blocked the reply",
    CONTEXT_FULL: "the reply stopped because the model's context window was full",
    ENDED_EARLY: "the provider ended the reply before the model was done",
}
_STOPPED_ADVICE = {
    CONTEXT_FULL: ": give the agent less to read, or a model with a larger window",
}
# A provider's explanation can run to a paragraph: the error keeps to one line.
_MAX_DETAIL_CHARS = 200

_MAX_CONTINUATIONS = 3
# How much of the cut-off line a continuation must repeat to count as having started it again.
_SEAM_PROBE_CHARS = 40


def _continue_note(written: str) -> str:
    """What to ask for after ``written``, an answer the provider cut off."""
    if not written.strip():
        return RESTART_NOTE
    head, _, line = written.rpartition("\n")
    if line.strip():
        return CONTINUE_NOTE.format(line=line)
    # The cut fell just after a line break: the last line is whole.
    last = next((ln for ln in reversed(head.splitlines()) if ln.strip()), "")
    return CONTINUE_AFTER_LINE_NOTE.format(line=last)


def _join_at_line(written: str, more: str) -> str:
    """Join a cut-off answer and its continuation.

    The continuation was asked to write the cut-off line again from its beginning. If it did,
    that line is dropped from what was written and the continuation follows the line break before
    it, so nothing is lost or doubled whatever became of the white space at the cut. If it carried
    on in mid-line instead, the two are joined as they are.

    The line keeps the indentation it was first written with. A reply often starts without its
    leading white space, so the line written again cannot be trusted for it, and a nested list
    item or a line of code that lost its indentation would mean something else."""
    if not written.strip():
        return more
    head, sep, line = written.rpartition("\n")
    probe = line.strip()[:_SEAM_PROBE_CHARS]
    if probe and more.lstrip().startswith(probe):
        indent = line[: len(line) - len(line.lstrip())]
        return head + sep + indent + more.lstrip()
    return written + more


def _end_if_stopped(provider: str, response, written: str = "") -> None:
    """End the run if the provider ended ``response`` before the model was done.

    A refusal, a content filter and a full context window all leave a reply that is not an
    answer, with or without text in it, and the same request would end the same way. So the
    model is not asked again and nothing of the reply is used: its text is not printed or
    returned, and its tool calls are not run. ``written`` is the answer so far, when this reply
    was the continuation of one."""
    stopped = response.unfinished
    if stopped is None:
        return
    said = stopped.reason
    if stopped.detail:
        detail = " ".join(stopped.detail.split())
        if len(detail) > _MAX_DETAIL_CHARS:
            detail = detail[:_MAX_DETAIL_CHARS].rstrip() + "…"
        said = f"{said}, {detail}"
    message = (
        f"{_STOPPED.get(stopped.kind, _STOPPED[ENDED_EARLY])} ({provider}: {said})"
        f"{_STOPPED_ADVICE.get(stopped.kind, '')}"
    )
    print(f"  [stopped] {message}")
    raise StoppedReplyError(message, _join_at_line(written, response.text or ""), stopped)


def _complete_answer(
    client, system_prompt: str, history: list, response, totals, provider: str
) -> str:
    """The final answer in full.

    While the provider cuts the answer at its output limit, what was written so far goes into the
    history and the model is asked for the rest, with every tool off. An answer that is still cut
    off after ``_MAX_CONTINUATIONS`` requests raises ``TruncatedAnswerError``: a caller must be
    able to tell an unfinished answer from a finished one. A continuation the provider ended
    early raises ``StoppedReplyError``."""
    answer = response.text or ""
    asked = 0
    while response.truncated:
        if asked == _MAX_CONTINUATIONS:
            raise TruncatedAnswerError(
                f"the answer was still cut off at the output limit after {asked} continuations:"
                " raise max_tokens for this agent",
                answer,
            )
        asked += 1
        print(
            "  [truncated] the answer was cut off at the output limit:"
            f" asking for the rest ({asked} of {_MAX_CONTINUATIONS})"
        )
        if response.text:
            # Only a turn that holds text goes into the history: one that is all reasoning is
            # not a turn to carry on from.
            client.append_turn(history, response, [])
        client.append_user_text(history, _continue_note(answer))
        response = client.chat(system=system_prompt, history=history, tools_enabled=False)
        totals.add(response.usage)
        _end_if_stopped(provider, response, written=answer)
        if response.text:
            print(response.text)
        answer = _join_at_line(answer, response.text or "")
    return answer


def resolve_builtin_tools(frontmatter: dict) -> tuple[str, ...]:
    """The built-in tools an agent is offered: its ``builtin-tools:`` list, or ``run_command``
    alone. (``tools:`` is left to the editors that share these files, as before.)"""
    names = frontmatter.get("builtin-tools")
    if names is None:
        return DEFAULT_BUILTIN_TOOLS
    if isinstance(names, str):
        names = [names]
    unknown = [n for n in names if n not in BUILTIN_TOOLS]
    if unknown:
        raise ValueError(
            f"unknown built-in tool(s) in 'builtin-tools': {unknown} — must be from {sorted(BUILTIN_TOOLS)}"
        )
    return tuple(dict.fromkeys(names))


def _describe_file_tools(builtin: tuple[str, ...]) -> str:
    """What the file tools of this run can do, for the preamble."""
    writers = [f"`{name}`" for name in builtin if name in FS_WRITE_TOOLS]
    if not writers:
        return (
            "They read files inside your working directory and\n"
            "nothing outside it; nothing here can change a file."
        )
    return (
        "They work on files inside your working directory\n"
        f"and nothing outside it. Only {' and '.join(writers)} can change a file."
    )


def _build_file_tools_preamble(builtin: tuple[str, ...], has_mcp: bool) -> str:
    """The preamble of an agent that has no shell: what it can do instead."""
    listed = ", ".join(f"`{name}`" for name in builtin) or "none"
    mcp_line = (
        "\n**`mcp__<server>__*`** — native MCP tools, listed in the tool schema.\n"
        if has_mcp
        else ""
    )
    return f"""\
## ℹ️ Runtime — Tools Available

You are running inside uio. There is no shell in this run: `run_command` does not exist.
The built-in tools you have: {listed}. {_describe_file_tools(builtin)}
{mcp_line}
---
"""


def _build_preamble(
    has_mcp: bool,
    shell_override: str | None = None,
    vcs_provider: str | None = None,
    builtin: tuple[str, ...] = DEFAULT_BUILTIN_TOOLS,
) -> str:
    """Build the runtime preamble injected before the agent system prompt.

    shell_override (from --shell) takes precedence over platform auto-detection so
    the LLM is told the correct shell syntax regardless of the host OS.

    vcs_provider, when set, appends a VCS tool alias table so the LLM knows that
    ``vcs__*`` abstract names map to the active provider's MCP tool names.
    """
    shell_name = shell_override or ("PowerShell" if sys.platform == "win32" else "bash/sh")
    alias_section = build_tool_alias_section(vcs_provider) if vcs_provider else ""
    if "run_command" not in builtin:
        return _build_file_tools_preamble(builtin, has_mcp) + alias_section
    file_tools = tuple(name for name in builtin if name in FS_TOOL_SCHEMAS)
    file_line = ""
    if file_tools:
        listed = ", ".join(f"`{name}`" for name in file_tools)
        file_line = f"\n**File tools**: {listed}. {_describe_file_tools(file_tools)}\n"
    if has_mcp:
        return f"""\
## ℹ️ Runtime — Tools Available

You are running inside uio. {"Three" if file_tools else "Two"} tool families are available:

**`run_command`** — execute any shell command (gh CLI, kubectl, s3cmd, etc.)
Shell: {shell_name} — emit {shell_name}-style commands only.

**`mcp__<server>__*`** — native MCP tools (typed JSON, full API coverage).
Active servers and their tool prefixes are listed in the tool schema.
Prefer MCP tools over `run_command` equivalents when a matching server is available.
{file_line}
---
{alias_section}"""
    only = (
        "The ONLY tools available are `run_command` and the file tools below."
        if file_tools
        else "The ONLY tool available is `run_command`."
    )
    return f"""\
## ⚠️ Runtime — MCP Tools Unavailable

You are running inside uio. {only}

MCP tools (mcp__github__*, etc.) do NOT exist in this runtime.
Calling them will return "Unknown tool" and waste an iteration — do not attempt them.

For ALL GitHub operations, use `run_command` with the `gh` CLI.
Shell: {shell_name} — emit {shell_name}-style commands only.
{file_line}
---
{alias_section}"""


def _resolve_output_schema(frontmatter: dict, definition_path: str) -> dict | None:
    """Resolve the ``schema:`` frontmatter field to a JSON Schema dict.

    Supports two forms:
    - An inline mapping (already a dict) — returned as-is.
    - A ``$ref`` string pointing to a ``.json`` file (relative to the definition
      file's directory) — loaded and returned.

    Returns ``None`` when the field is absent.
    Raises ``ValueError`` when ``$ref`` resolution fails.
    """
    schema_value = frontmatter.get("schema")
    if schema_value is None:
        return None

    if isinstance(schema_value, dict):
        # Inline $ref to a file — only the {"$ref": "path"} shorthand is resolved here.
        ref = schema_value.get("$ref")
        if ref and len(schema_value) == 1:
            # Pure {"$ref": "path.json"} — treat as file reference.
            schema_value = ref
        else:
            # Full inline schema object — use directly.
            return schema_value

    if isinstance(schema_value, str):
        # File reference (either a bare string or resolved from {"$ref": ...})
        ref_path = schema_value
        if not os.path.isabs(ref_path):
            ref_path = os.path.join(os.path.dirname(definition_path), ref_path)
        # Containment check: resolved path must stay within the definition file's directory.
        allowed_root = os.path.abspath(os.path.dirname(definition_path))
        if not os.path.abspath(ref_path).startswith(allowed_root + os.sep):
            raise ValueError(
                f"schema '$ref' path escapes the definition directory: {ref_path!r}"
                f" (must be inside {allowed_root!r})"
            )
        try:
            with open(ref_path, encoding="utf-8") as fh:
                return json.load(fh)
        except FileNotFoundError as exc:
            raise ValueError(
                f"schema '$ref' file not found: {ref_path!r} (referenced from {definition_path!r})"
            ) from exc
        except json.JSONDecodeError as exc:
            raise ValueError(f"schema '$ref' file is not valid JSON: {ref_path!r}: {exc}") from exc

    raise ValueError(
        f"'schema:' in {definition_path!r} must be a mapping or a '$ref' string,"
        f" got {type(schema_value).__name__}"
    )


@_restores_identity_env
def run_agent(
    agent_name: str,
    arg: str | None = None,
    provider: str | None = None,
    model: str | None = None,
    complexity: str | None = None,
    base_url: str | None = None,
    timeout: int = DEFAULT_TIMEOUT,
    no_mcp: bool = False,
    mcp_cfg: dict | None = None,
    mcp_plugins: "list[dict] | None" = None,
    definition_path: str | None = None,
    ledger_path: str = DEFAULT_LEDGER_PATH,
    large_agent_names: list[str] | None = None,
    shell_override: str | None = None,
    max_iterations: int = _DEFAULT_MAX_ITERATIONS,
    max_iterations_large: int = _DEFAULT_MAX_ITERATIONS_LARGE,
    anthropic_max_tokens: int | None = None,
    routing_chain: list[str] | None = None,
    memory_dir: str | None = None,
    context_max_tokens: int = 8000,
    attribution_enabled: bool = True,
    cost_callback: Callable[[str, str, str, int, int], None] | None = None,
    workflow: str | None = None,
    workflow_run_id: str | None = None,
) -> str | None:
    if definition_path is None:
        raise ValueError("definition_path must be provided")
    if not os.path.exists(definition_path):
        raise ValueError(f"Error: definition not found at {definition_path}")

    frontmatter, body = load_definition(definition_path)

    output_schema: dict | None = _resolve_output_schema(frontmatter, definition_path)

    role = _inject_vcs_identity(frontmatter)

    mcp_clients: dict = {}
    if not no_mcp:
        mcp_clients = make_mcp_clients(mcp_cfg or {}, plugins=mcp_plugins)

    builtin_tools = resolve_builtin_tools(frontmatter)
    fs_root = os.getcwd()
    all_tools = [BUILTIN_TOOLS[name] for name in builtin_tools]
    failed: list[str] = []
    for server_name, client in list(mcp_clients.items()):
        try:
            mcp_tools = client.list_tools()
            all_tools.extend(mcp_tools)
            print(f"  [mcp] '{server_name}' ready — {len(mcp_tools)} tools registered")
        except Exception as e:
            print(
                f"  [mcp] Warning: could not list tools for '{server_name}': {e}", file=sys.stderr
            )
            client.close()
            failed.append(server_name)
    for name in failed:
        del mcp_clients[name]

    # Inject the alias table when vcs-identity is set OR when capabilities includes "vcs".
    _caps = frontmatter.get("capabilities") or []
    if isinstance(_caps, str):
        _caps = [_caps]
    vcs_provider: str | None = None
    if role in KNOWN_ROLES or "vcs" in _caps:
        vcs_provider = frontmatter.get("vcs-provider", "github")

    preamble = _build_preamble(bool(mcp_clients), shell_override, vcs_provider, builtin_tools)

    memory_block = build_memory_section(memory_dir) if memory_dir else ""
    memory_suffix = ("\n\n" + memory_block.rstrip()) if memory_block else ""

    context_globs = frontmatter.get("context") or []
    if isinstance(context_globs, str):
        context_globs = [context_globs]
    context_block = _build_context_section(context_globs, os.getcwd(), context_max_tokens)

    user_message = "Begin your workflow now."
    if arg:
        user_message = f"Begin your workflow now. Argument: {arg}"

    resolved_complexity = infer_complexity(agent_name, frontmatter, complexity, large_agent_names)
    provider_chain = select_provider_chain(provider, resolved_complexity, routing_chain)
    # Frontmatter max_tokens overrides the project-level anthropic_max_tokens setting.
    resolved_max_tokens: int | None = frontmatter.get("max_tokens") or anthropic_max_tokens

    guardrails = frontmatter.get("guardrails") or {}
    guardrail_max_cost: float | None = guardrails.get("max_cost_usd")
    guardrail_max_turns: int | None = guardrails.get("max_turns")
    guardrail_deny_tools: list[str] = guardrails.get("deny_tools") or []
    guardrail_final_turn: bool = bool(guardrails.get("final_turn", False))

    # max_turns from frontmatter takes precedence over the global cap.
    cap = (
        guardrail_max_turns
        if guardrail_max_turns is not None
        else (max_iterations_large if resolved_complexity == "large" else max_iterations)
    )

    _clean_exit = False
    _agent_header = f"# Agent: {frontmatter.get('name', agent_name)}\n\n{body}"
    try:
        last_error: Exception | None = None
        # What the attempts on earlier providers cost: max_cost_usd is for the whole run.
        spent_before = 0.0
        for candidate_provider in provider_chain:
            resolved_model = select_model(candidate_provider, resolved_complexity, model)

            attribution_block = (
                build_attribution_instructions(
                    role,
                    frontmatter.get("name", agent_name),
                    __version__,
                    vcs_provider or "github",
                    model=resolved_model,
                )
                if role in KNOWN_ROLES and attribution_enabled
                else ""
            )
            system_prompt = (
                f"{preamble}{attribution_block}{context_block}{_agent_header}{memory_suffix}"
            )

            try:
                client = make_client(
                    candidate_provider,
                    resolved_model,
                    tools=all_tools,
                    base_url=base_url,
                    complexity=resolved_complexity,
                    max_tokens=resolved_max_tokens,
                    output_schema=output_schema,
                )
            except Exception as e:
                print(
                    f"  [router] {candidate_provider} init failed: {e}. Trying next...",
                    file=sys.stderr,
                )
                last_error = e
                continue

            if candidate_provider == "ollama" and not probe_tool_calling(client):
                print(
                    "  [router] ollama: tool-calling probe failed —"
                    " model does not return structured tool calls. Skipping.",
                    file=sys.stderr,
                )
                last_error = RuntimeError("ollama tool-calling probe failed")
                continue

            print(f"\n🤖 Agent: {frontmatter.get('name', agent_name)}")
            print(f"   Provider: {candidate_provider} / {resolved_model}  [{resolved_complexity}]")
            if arg:
                print(f"   Argument: {arg}")
            print()

            history = client.build_history(user_message)
            totals = _Totals()
            # Bound now, so the ledger names this attempt's provider and model, and its totals.
            _ledger = partial(
                _record_cost,
                agent_name,
                candidate_provider,
                resolved_model,
                totals,
                ledger_path,
                workflow,
                workflow_run_id,
                cost_callback,
            )

            try:
                for iteration in range(1, cap + 1):
                    print(f"[iteration {iteration}]")
                    for attempt in range(_MAX_CHAT_RETRIES):
                        try:
                            response = client.chat(system=system_prompt, history=history)
                            break
                        except Exception as e:
                            if _is_retryable(e) and attempt < _MAX_CHAT_RETRIES - 1:
                                wait = _RETRY_BACKOFF[attempt]
                                print(
                                    f"  [router] {candidate_provider} transient error"
                                    f" (attempt {attempt + 1}), retrying in {wait}s: {e}",
                                    file=sys.stderr,
                                )
                                time.sleep(wait)
                            else:
                                raise

                    totals.add(response.usage)
                    # Before anything of the reply is used: a reply the provider ended early is
                    # not printed as the answer, and none of its tool calls is run.
                    _end_if_stopped(candidate_provider, response)

                    if response.text:
                        print(response.text)

                    if not response.tool_calls:
                        answer = _complete_answer(
                            client, system_prompt, history, response, totals, candidate_provider
                        )
                        print("\n✅ Agent finished.")
                        _ledger()
                        _clean_exit = True
                        return answer

                    if guardrail_max_cost is not None:
                        running_cost = spent_before + estimate_cost_usd(
                            candidate_provider,
                            resolved_model,
                            totals.prompt,
                            totals.completion,
                            totals.cache_read,
                            totals.cache_write,
                        )
                        if running_cost > guardrail_max_cost:
                            _ledger()
                            raise GuardrailError(
                                f"max_cost_usd {guardrail_max_cost} exceeded"
                                f" (running cost ${running_cost:.6f})"
                            )

                    if response.truncated:
                        # The reply ran out of room inside a tool call, or just before one: what
                        # arrived may be half a call. Running it would act on arguments the model
                        # never finished writing.
                        print(
                            "  [truncated] the reply was cut off at the output limit before its"
                            " tool calls were complete: none was run"
                        )
                        client.append_turn(
                            history,
                            response,
                            [(tc, CUT_OFF_CALL_NOTE) for tc in response.tool_calls],
                        )
                        continue

                    tool_results = []
                    for tc in response.tool_calls:
                        denied = next(
                            (p for p in guardrail_deny_tools if fnmatch.fnmatch(tc.name, p)),
                            None,
                        )
                        if denied:
                            print(
                                f"  [guardrail] tool '{tc.name}' denied by deny_tools: {denied!r}"
                            )
                            tool_results.append(
                                (tc, f"[denied by guardrail deny_tools: {denied!r}]")
                            )
                        else:
                            tool_results.append(
                                (
                                    tc,
                                    execute_tool(
                                        tc,
                                        mcp_clients=mcp_clients,
                                        timeout=timeout,
                                        shell_override=shell_override,
                                        allowed=builtin_tools,
                                        fs_root=fs_root,
                                    ),
                                )
                            )
                    client.append_turn(history, response, tool_results)

                print(f"\n⚠️  Reached iteration cap ({cap}).")
                if guardrail_final_turn:
                    # One more turn with every tool turned off: the answer from what was found.
                    print("  [guardrail] final_turn: asking for the answer with tools off")
                    client.append_user_text(history, FINAL_TURN_NOTE)
                    response = client.chat(
                        system=system_prompt, history=history, tools_enabled=False
                    )
                    totals.add(response.usage)
                    _end_if_stopped(candidate_provider, response)
                    if (response.text or response.truncated) and not response.tool_calls:
                        if response.text:
                            print(response.text)
                        answer = _complete_answer(
                            client, system_prompt, history, response, totals, candidate_provider
                        )
                        print("\n✅ Agent finished on its final turn.")
                        _ledger()
                        _clean_exit = True
                        return answer
                print("   Stopping.")
                print(
                    f"   The agent did not finish. Increase max_iterations{'_large' if resolved_complexity == 'large' else ''}"
                    " in uio.toml or use --complexity to change the tier."
                )
                _ledger()
                _clean_exit = True
                return None

            except GuardrailError:
                raise
            except UnfinishedAnswerError:
                # Not a failure of the provider, so the next one is not tried. Another provider
                # would be cut off at the output limit the same way, and a refusal or a full
                # context window is an answer about this request, not an outage: passing the
                # request on would change who answered without anyone having asked for that.
                # The run is paid for all the same.
                _ledger()
                raise
            except Exception as e:
                # What this attempt spent is paid for: it goes into the ledger under this
                # provider and model, and counts toward max_cost_usd on the next provider.
                if totals.prompt or totals.completion or totals.cache_read or totals.cache_write:
                    _ledger()
                    spent_before += estimate_cost_usd(
                        candidate_provider,
                        resolved_model,
                        totals.prompt,
                        totals.completion,
                        totals.cache_read,
                        totals.cache_write,
                    )
                if guardrail_max_cost is not None and spent_before >= guardrail_max_cost:
                    raise GuardrailError(
                        f"max_cost_usd {guardrail_max_cost} reached after {candidate_provider}"
                        f" failed mid-run: {e} (running cost ${spent_before:.6f})"
                    ) from e
                print(
                    f"  [router] {candidate_provider} failed mid-run: {e}. Trying next...",
                    file=sys.stderr,
                )
                last_error = e
                continue

        raise ProviderExhaustedError(f"Error: all providers exhausted. Last error: {last_error}")
    finally:
        for client in mcp_clients.values():
            client.close()
        if memory_dir and _clean_exit:
            clear_session_memory(memory_dir)
