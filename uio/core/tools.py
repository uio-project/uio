"""Tool execution."""

from __future__ import annotations

import subprocess
import sys
from typing import TYPE_CHECKING, NamedTuple

from uio.core.agent_skills import AgentSkill, read_skill
from uio.core.fs_tools import FS_TOOL_SCHEMAS, FS_WRITE_TOOLS, execute_fs_tool

if TYPE_CHECKING:
    from uio.core.mcp import MCPClient

MAX_OUTPUT_BYTES = 32768
DEFAULT_TIMEOUT = 300

# Maps --shell choice names to [executable, flag] prefixes for subprocess.run.
_SHELL_MAP: dict[str, list[str]] = {
    "bash": ["bash", "-c"],
    "sh": ["sh", "-c"],
    "zsh": ["zsh", "-c"],
    "powershell": ["powershell.exe", "-Command"],
    "pwsh": ["pwsh", "-Command"],
}

SHELL_CHOICES: list[str] = list(_SHELL_MAP)


def _shell_args(command: str, shell_override: str | None = None) -> tuple:
    """Return (args, shell) for subprocess.run.

    On Windows, shell=True routes to cmd.exe which doesn't understand bash idioms.
    Route to powershell.exe instead so LLM-generated commands work correctly.
    Explicit shell_override (from --shell) always takes precedence.
    """
    if shell_override:
        prefix = _SHELL_MAP.get(shell_override)
        if prefix:
            return prefix + [command], False
    if sys.platform == "win32":
        return ["powershell.exe", "-Command", command], False
    return command, True


TOOL_SCHEMA = {
    "name": "run_command",
    "description": "Execute a shell command and return its stdout and stderr.",
    "parameters": {
        "type": "object",
        "properties": {
            "command": {"type": "string", "description": "The shell command to execute."}
        },
        "required": ["command"],
    },
}


# Every built-in tool, by name. An agent is offered `run_command` unless its frontmatter's
# `builtin-tools:` names others; the file tools stay inside the run's working directory, and only
# `write_file` and `edit_file` can change a file there.
BUILTIN_TOOLS: dict[str, dict] = {"run_command": TOOL_SCHEMA, **FS_TOOL_SCHEMAS}
DEFAULT_BUILTIN_TOOLS: tuple[str, ...] = ("run_command",)


class ToolCall(NamedTuple):
    name: str
    args: dict
    call_id: str


def execute_tool(
    tc: ToolCall,
    *,
    mcp_clients: "dict[str, MCPClient] | None" = None,
    timeout: int = DEFAULT_TIMEOUT,
    shell_override: str | None = None,
    allowed: "tuple[str, ...] | list[str] | None" = None,
    fs_root: str | None = None,
    skills: dict[str, AgentSkill] | None = None,
) -> str:
    """Run one tool call. ``allowed`` names the built-in tools this run was offered: a call to
    any other built-in tool is refused, so a model cannot reach the shell by naming it."""
    builtin_allowed = DEFAULT_BUILTIN_TOOLS if allowed is None else tuple(allowed)
    if tc.name in BUILTIN_TOOLS and tc.name not in builtin_allowed:
        return f"Error: the tool {tc.name!r} is not available in this run"
    if skills and tc.name == "read_skill":
        return read_skill(skills, tc.args)
    if tc.name in FS_TOOL_SCHEMAS:
        target = tc.args.get("path") or tc.args.get("pattern") or ""
        print(f"  [tool] {tc.name} {target}".rstrip())
        result = execute_fs_tool(tc.name, tc.args, fs_root or ".")
        if tc.name in FS_WRITE_TOOLS:
            # What changed, or why nothing did, belongs in the log of an unattended run.
            print(f"  [tool] {result}")
        return result
    if tc.name == "run_command":
        command = tc.args.get("command", "")
        print(f"  [tool] $ {command}")
        try:
            args, use_shell = _shell_args(command, shell_override)
            result = subprocess.run(
                args, shell=use_shell, capture_output=True, text=True, timeout=timeout
            )
            output = result.stdout + result.stderr
            if len(output) > MAX_OUTPUT_BYTES:
                output = "[output truncated]\n" + output[-MAX_OUTPUT_BYTES:]
            print(f"  [tool] exit={result.returncode}")
            return output or "(no output)"
        except subprocess.TimeoutExpired:
            return f"[command timed out after {timeout}s]"

    if mcp_clients:
        for server_name, client in mcp_clients.items():
            if tc.name.startswith(f"mcp__{server_name}__"):
                return client.call_tool(tc.name, tc.args)

    return f"Unknown tool: {tc.name}"
