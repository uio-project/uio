"""Load and merge uio.toml project configuration."""

from __future__ import annotations

import os

try:
    import tomllib
except ImportError:
    try:
        import tomli as tomllib  # type: ignore[no-redef]
    except ImportError:
        tomllib = None  # type: ignore[assignment]

_DEFAULTS: dict = {
    "dirs": {
        "agents": ".uio/agents",
        "skills": ".uio/skills",
        "prompts": ".uio/prompts",
        "workflows": ".uio/workflows",
        "memory": ".uio/memory",
    },
    "runtime": {
        "default_provider": None,
        "routing_chain": None,
        "cost_ledger": "uio_cost.jsonl",
        "timeout": 300,
        "max_iterations": 10,
        "max_iterations_large": 25,
        "anthropic_max_tokens": 16000,
        "context_max_tokens": 8000,
    },
    "large_agents": {
        "names": [],
    },
    "attribution": {
        "enabled": True,
    },
    "registries": [],
    "mcp_plugins": [],
}

_STARTER_TOML = """\
[dirs]
agents    = ".uio/agents"
skills    = ".uio/skills"
prompts   = ".uio/prompts"
workflows = ".uio/workflows"
memory    = ".uio/memory"

[runtime]
# default_provider = "gemini"
# routing_chain = ["ollama", "openai", "gemini", "anthropic"]
cost_ledger          = "uio_cost.jsonl"
timeout              = 300
max_iterations       = 10   # small agents (summarise, comment, query)
max_iterations_large = 25   # large agents (github-coder, multi-step workflows)
# anthropic_max_tokens = 16000  # Anthropic only; also overridable per-agent via frontmatter
# context_max_tokens   = 8000   # token cap for context: glob injection (default 8000)

[large_agents]
# Agent names that always use the large model tier (in addition to
# any agents that set complexity: large in their frontmatter).
names = []

# [attribution]
# enabled = true   # set to false to suppress AI-authorship footers in vcs-identity agents

# [mcp.github]
# command = "npx -y @github/github-mcp-server stdio"

# [mcp.git]
# command = "npx -y @modelcontextprotocol/server-git /workspace"

# MCP plugin registry — external-provider servers loaded alongside bundled ones.
# 'type' declares the capability class (vcs, db, browser, search, chat, tracker, ci, …).
# 'env_keys' lists required environment variables; uio warns and skips if any are absent.
#
# [[mcp.plugins]]
# name    = "sequential-thinking"
# type    = "think"
# command = "npx -y @modelcontextprotocol/server-sequential-thinking"
#
# [[mcp.plugins]]
# name     = "gitlab"
# type     = "vcs"
# command  = "npx -y @gitlab/mcp-server stdio"
# env_keys = ["GITLAB_TOKEN"]
#
# [[mcp.plugins]]
# name     = "linear"
# type     = "tracker"
# command  = "npx -y @linear/mcp-server stdio"
# env_keys = ["LINEAR_API_KEY"]

# Remote registries — each entry is a Git repo with a registry.yaml manifest.
# Run 'uio registry search <query>' to find definitions.
# Run 'uio registry install <name>' to copy a definition into .uio/.
#
# [[registries]]
# name    = "official"
# url     = "https://github.com/uio-project/uio-registry"
# ref     = "main"           # branch, tag, or commit SHA
# enabled = true
# cache_ttl_hours = 24       # how long to keep the cached manifest
"""


def _coerce_attribution(attribution: dict) -> dict:
    """Ensure attribution.enabled is a bool.

    A user who writes ``enabled = "false"`` (a string) in TOML gets a truthy
    Python string, so attribution would silently remain active despite their
    intent.  We coerce any non-bool value: the empty string and ``"false"``
    (case-insensitive) become ``False``; everything else becomes ``True``.
    """
    enabled = attribution.get("enabled", True)
    if not isinstance(enabled, bool):
        enabled = str(enabled).strip().lower() not in ("false", "0", "no", "off", "")
    return {**attribution, "enabled": enabled}


def load_config(path: str = "uio.toml") -> dict:
    """Return merged config dict with built-in defaults."""
    raw: dict = {}
    if tomllib is not None and os.path.exists(path):
        with open(path, "rb") as f:
            raw = tomllib.load(f)

    mcp_raw = raw.get("mcp", {})
    # [[mcp.plugins]] entries are a list under the "plugins" key; extract them so they
    # don't get iterated as inline server entries by make_mcp_clients().
    mcp_plugins = [p for p in mcp_raw.get("plugins", []) if isinstance(p, dict)]
    mcp_inline = {k: v for k, v in mcp_raw.items() if k != "plugins"}

    return {
        "dirs": {**_DEFAULTS["dirs"], **raw.get("dirs", {})},
        "runtime": {**_DEFAULTS["runtime"], **raw.get("runtime", {})},
        "large_agents": {
            "names": raw.get("large_agents", {}).get("names", []),
        },
        "attribution": _coerce_attribution(
            {**_DEFAULTS["attribution"], **raw.get("attribution", {})}
        ),
        "mcp": mcp_inline,
        "mcp_plugins": mcp_plugins,
        "registries": raw.get("registries", []),
    }


def resolve_provider(flag: str | None, cfg: dict) -> str | None:
    """Return the provider to use, or ``None`` to auto-route.

    Order: the ``--provider`` flag, then the ``LLM_PROVIDER`` environment
    variable, then ``default_provider`` in ``uio.toml``.
    """
    return flag or os.environ.get("LLM_PROVIDER") or cfg["runtime"].get("default_provider")


def resolve_timeout(flag: int | None, definition_path: str, cfg: dict) -> int:
    """Return the per-command shell timeout for a run of *definition_path*.

    Order: the ``--timeout`` flag, then the definition's ``timeout:``
    frontmatter field, merged with its ``extends:`` parents, then ``timeout`` in
    ``uio.toml``.  A missing definition file, or a ``timeout:`` that is not a
    whole number of seconds above zero, falls through to ``uio.toml``;
    ``uio validate`` reports the latter.  A parent that cannot be resolved also
    falls through here: the run itself then ends with that error.
    """
    if flag:
        return flag
    if os.path.exists(definition_path):
        from uio.schema.parser import is_valid_timeout, load_definition

        try:
            fm, _ = load_definition(definition_path)
        except ValueError:
            return cfg["runtime"]["timeout"]
        value = fm.get("timeout")
        if is_valid_timeout(value):
            return value
    return cfg["runtime"]["timeout"]


def get_starter_toml() -> str:
    return _STARTER_TOML
