# Frontmatter Schema Reference

Every uio definition file starts with a YAML frontmatter block delimited by `---`:

```
---
name: My Agent
description: Does something useful.
complexity: small
---

# Agent body starts here
```

The frontmatter is parsed by `uio/schema/parser.py`. Unknown keys produce a warning from `uio validate`; missing required fields produce an error that causes `uio validate` to exit non-zero.

---

## Common fields (all types)

These two fields are required on every definition regardless of type.

| Field | Type | Required | Description |
|---|---|---|---|
| `name` | string | Yes | Display name shown in `list` output and in the cost ledger |
| `description` | string | Yes | One-line summary shown in `list` output |

---

## Agent fields (`.agent.md`)

```yaml
---
name: My Agent
description: Does something useful.
complexity: small
capabilities:
  - vcs
  - thinking
timeout: 300
vcs-identity: planner
---
```

| Field | Type | Required | Default | Description |
|---|---|---|---|---|
| `name` | string | Yes | — | Display name |
| `description` | string | Yes | — | One-line summary |
| `complexity` | `large` \| `small` | No | `small` | Model tier selection — see below |
| `capabilities` | list of strings | No | — | Declares which tool families the agent uses. This is a *declaration*, not a callable — it does not make tools available; it documents intent and triggers runtime behaviour such as preamble injection. Enforced by `validate_definition()` — unknown capability values produce an error. Accepted values: `vcs`, `db`, `browser`, `search`, `chat`, `tracker`, `ci`, `cloud`, `docs`, `monitor`, `email`, `vector`, `container`, `fs`, `http`, `kv`, `git`, `thinking`. |
| `timeout` | integer (seconds) | No | `runtime.timeout` (300) | Per-command shell timeout for `run_command` calls. Overrides `runtime.timeout` in `uio.toml`; the `--timeout` flag overrides it. Must be a whole number of seconds above zero — `uio validate` reports any other value as an error |
| `vcs-identity` | `planner` \| `coder` \| `reviewer` \| `closer` | No | — | VCS App identity to obtain for this agent's repository operations — see below |
| `vcs-provider` | `github` \| `gitlab` | No | `github` | VCS platform targeted by `vcs-identity`; controls which MCP tool aliases are injected |
| `max_tokens` | integer | No | `16000` | Overrides `runtime.anthropic_max_tokens` for this agent; Anthropic provider only — see [`max_tokens`](#max_tokens) below |
| `skills` | list of strings | No | `[]` | [Agent Skills](#skills) this run can read |
| `builtin-tools` | list of strings | No | `[run_command]` | The built-in tools the agent is offered — see [`builtin-tools`](#builtin-tools) below |
| `guardrails` | mapping | No | — | Cost, turn, and tool guardrails — see [`guardrails`](#guardrails) below |
| `context` | string or list of strings | No | — | Glob pattern(s) whose matching files are injected as a `## Context` block in the system prompt; de-duplicated and truncated at `runtime.context_max_tokens` (default 8000) tokens — see [`context`](#context) below |
| `schema` | mapping or string | No | — | JSON Schema for structured output; instructs the provider to return validated JSON — see [`schema`](#schema) below |
| `extends` | string | No | — | Inherit frontmatter defaults and body from a named parent definition — see [`extends`](#extends) below |
| `github-identity` | `planner` \| `coder` \| `reviewer` \| `closer` | No | — | **Deprecated.** Use `vcs-identity` instead. Accepted as an alias for backwards compatibility. |

### Complexity tier resolution

The complexity tier controls which model is selected for a run. The resolution order is (highest priority first):

1. `--complexity` CLI flag
2. `complexity:` field in frontmatter
3. The agent's name appears in `[large_agents].names` in `uio.toml`
4. Default: `small`

Once the tier is resolved, the model is selected based on the provider:

| Provider | `large` | `small` |
|---|---|---|
| `gemini` | `gemini-2.5-flash` | `gemini-2.5-flash-lite` |
| `openai` | `gpt-4o` | `gpt-4o-mini` |
| `ollama` | `llama3.1:8b` | `llama3.1:8b` |

Use `complexity: large` for multi-step analysis tasks, code review, or anything where reasoning quality matters more than cost. Use `complexity: small` (the default) for most agents.

### `vcs-identity`

When set, uio obtains a short-lived VCS App installation token for the named identity before the agent's tool loop starts, and exports it as `GH_TOKEN`. Both the `gh` CLI and the GitHub MCP server read `GH_TOKEN`, so all VCS operations in the run execute as the declared App identity rather than the user's personal account.

| Value | Identity | Permitted operations |
|---|---|---|
| `planner` | AI Planner | Issue create/edit · Issue comments · PR comments |
| `coder` | AI Coder | Branch create · Commit/push · PR create |
| `reviewer` | AI Reviewer | PR review · Inline PR comments · Diff summary |
| `closer` | AI Closer | Verify acceptance criteria · Closing summaries · Issue close |

**Prerequisites:** three environment variables must be set for the chosen identity:

```
GITHUB_APP_PLANNER_ID               — App's numeric ID
GITHUB_APP_PLANNER_INSTALLATION_ID  — Installation ID for the target repo
GITHUB_APP_PLANNER_PRIVATE_KEY      — PEM key (literal or path to .pem file)
```

Replace `PLANNER` with `CODER`, `REVIEWER` or `CLOSER` for the other identities.

If the env vars are absent at run time, uio exits with an error listing the missing variables — falling back to `GITHUB_PERSONAL_ACCESS_TOKEN` / `GH_TOKEN` is not permitted for identity agents. An invalid identity value (anything other than `planner`, `coder`, `reviewer`, `closer`) also causes a hard error at startup.

`uio validate` warns (non-fatally) when `vcs-identity` is declared but the corresponding env vars are not set, so you can catch configuration drift in CI.

### `vcs-provider`

Defaults to `github`. Set to `gitlab` when the agent targets a GitLab instance. When set, uio injects a VCS tool alias table into the system prompt so the agent can use provider-neutral `vcs__*` tool names (e.g. `vcs__list_pull_requests`) that resolve to the correct MCP server's tools at runtime.

```yaml
vcs-identity: coder
vcs-provider: gitlab
```

Non-GitHub providers do not validate `vcs-identity` env vars at startup (env var names vary by installation).

### VCS tool aliases

The alias table is injected into the system prompt whenever **either** of these conditions is true:

- `capabilities` includes `"vcs"`, or
- `vcs-identity` is set to any recognised value (`planner`, `coder`, `reviewer`, `closer`)

> **Note:** `vcs-identity` is GitHub App authentication only. Combining `vcs-identity` with `vcs-provider: gitlab` causes a hard startup error. To target GitLab, use `capabilities: [vcs]` + `vcs-provider: gitlab` and omit `vcs-identity`.

When triggered, uio prepends a `## VCS Tool Aliases` preamble block to the system prompt. The block lists every abstract `vcs__*` name and the concrete MCP tool name it resolves to for the active provider. The LLM can then call `vcs__list_pull_requests` (for example) without knowing whether the underlying server is GitHub or GitLab.

**Prefer `vcs__*` names in agent bodies.** Using the abstract names keeps the definition portable — switching between providers requires only a `vcs-provider:` change in frontmatter, not a rewrite of the agent body.

The full alias table across both supported providers:

| Abstract name | GitHub concrete | GitLab concrete |
|---|---|---|
| `vcs__add_issue_comment` | `mcp__github__add_issue_comment` | `mcp__gitlab__create_note` |
| `vcs__create_branch` | `mcp__github__create_branch` | `mcp__gitlab__create_branch` |
| `vcs__create_issue` | `mcp__github__create_issue` | `mcp__gitlab__create_issue` |
| `vcs__create_or_update_file` | `mcp__github__create_or_update_file` | `mcp__gitlab__create_or_update_file` |
| `vcs__create_pull_request` | `mcp__github__create_pull_request` | `mcp__gitlab__create_merge_request` |
| `vcs__get_file_contents` | `mcp__github__get_file_contents` | `mcp__gitlab__get_file` |
| `vcs__get_issue` | `mcp__github__get_issue` | `mcp__gitlab__get_issue` |
| `vcs__get_pull_request` | `mcp__github__get_pull_request` | `mcp__gitlab__get_merge_request` |
| `vcs__list_branches` | `mcp__github__list_branches` | `mcp__gitlab__list_branches` |
| `vcs__list_issues` | `mcp__github__list_issues` | `mcp__gitlab__list_issues` |
| `vcs__list_pull_requests` | `mcp__github__list_pull_requests` | `mcp__gitlab__list_merge_requests` |
| `vcs__merge_pull_request` | `mcp__github__merge_pull_request` | GitHub only — no GitLab equivalent |
| `vcs__push_files` | `mcp__github__push_files` | `mcp__gitlab__push_files` |
| `vcs__search_code` | `mcp__github__search_code` | `mcp__gitlab__search` |
| `vcs__search_repositories` | `mcp__github__search_repositories` | GitHub only — no GitLab equivalent |
| `vcs__update_issue` | `mcp__github__update_issue` | `mcp__gitlab__update_issue` |

`vcs__merge_pull_request` and `vcs__search_repositories` have no GitLab equivalent; agents that use them must guard against GitLab deployments or omit those calls when `vcs-provider: gitlab` is set.

#### Worked example — provider-agnostic PR triage agent

The following agent uses only `vcs__*` names. It works on both GitHub and GitLab by changing one frontmatter line.

```markdown
---
name: pr-triage
description: Labels and summarises open pull requests by age and size.
complexity: small
capabilities:
  - vcs
vcs-provider: github   # switch to "gitlab" to target a GitLab instance
---

# Agent: pr-triage

You are a pull-request triage assistant. Scan all open pull requests and
produce a brief triage report grouped by urgency.

## Steps

1. Call `vcs__list_pull_requests` with `state: "open"` to retrieve open PRs.
2. For each PR, note: title, author, created date, and number of changed files
   (call `vcs__get_pull_request` if you need details).
3. Classify each PR:
   - **Stale** — open more than 14 days with no recent activity
   - **Large** — more than 50 files changed
   - **Ready** — recent activity, small diff, not yet reviewed
4. Print a Markdown table: PR number | title | author | age | classification.
5. Summarise the totals at the end (stale / large / ready / other).

Do not modify any PR. This is a read-only reporting task.
```

To retarget this agent at a GitLab instance, change the frontmatter to:

```yaml
vcs-provider: gitlab
```

No other edits are needed — `vcs__list_pull_requests` resolves to
`mcp__gitlab__list_merge_requests` automatically.

Before switching providers, make sure the GitLab MCP server is registered in `uio.toml` and `GITLAB_TOKEN` is set — see [GitLab setup in the providers reference](07-providers.md#gitlab).

### `github-identity` (deprecated)

`github-identity` is a deprecated alias for `vcs-identity`. It is still accepted by the parser for backwards compatibility, but new definitions should use `vcs-identity`.

See `docs/provisioning/` for setup instructions and `docs/github-permission-matrix.md` for the approved permission model.

### `max_tokens`

Overrides `runtime.anthropic_max_tokens` (default: 16000) for this specific agent definition. Only applies when the Anthropic provider is selected. Use this to raise the limit for agents that produce long outputs or lower it to constrain costs.

```yaml
---
name: long-output-agent
description: Generates a detailed report.
complexity: large
max_tokens: 32000
---
```

The limit covers the model's thinking as well as its answer, so a long answer after long reasoning can run out of room. When a final answer is cut off at the limit, uio asks the model for the rest, up to three times, and joins the parts. An answer that is still cut off after that ends the run with an error: it is never returned as a finished answer. Raising `max_tokens` saves the extra requests.

See `docs/07-providers.md` for full details on Anthropic token budgets and extended thinking.

### `guardrails`

Optional cost, turn, and tool-blocking limits that apply to a single agent definition. All sub-keys are optional; omit the entire block when none are needed.

| Sub-key | Type | Description |
|---|---|---|
| `max_cost_usd` | float | Abort the run if cumulative USD cost exceeds this value. The cost is checked after each tool-call turn using the provider's token pricing. |
| `max_turns` | integer | Cap the number of tool-call turns for this agent. Overrides the global `runtime.max_turns` setting. |
| `deny_tools` | list of strings | Glob patterns matched against tool names. Any tool whose name matches a pattern is blocked; the run continues and the tool call returns an error result instead of executing. |
| `final_turn` | boolean | When the run reaches its turn cap, ask the model once more with every tool turned off, so it answers from what it has found instead of ending with nothing. Default `false`. |

```yaml
---
name: safe-agent
description: Runs with strict cost and tool limits.
guardrails:
  max_cost_usd: 0.10
  max_turns: 5
  deny_tools:
    - "mcp__*__delete_*"
    - "run_command"
---
```

### `skills`

To reuse an [Agent Skill](https://agentskills.io/specification) already in
`.agents/skills/report/SKILL.md`, name its folder in `.uio/agents/writer.agent.md`.

```markdown
---
name: writer
description: Draft a report outline.
skills: [report]
builtin-tools: []
---
Read the report instructions and outline the required sections.
```

Run `uio validate` to check the frontmatter, instructions and references.
Preview the selected names and descriptions with `uio explain agent writer --raw`.
With a provider configured, `uio agent run writer --no-mcp` offers just `read_skill`.
The reader takes
`name` for the instructions and optionally `path` for a text file such as
`references/columns.md` under that skill. It returns numbered lines and accepts
`offset` and `limit`. Omit `offset` for the first page, then use the next line
number shown. Line numbers include the skipped header. It never executes a script. A skill's `allowed-tools`
cannot grant a shell. Omitting `builtin-tools` keeps the usual shell default.

uio looks for `<name>/SKILL.md` under `.uio/skills`, `.agents/skills`,
`.claude/skills` and `.github/skills` in that order, then in enabled
[local registry checkouts](11-registry.md#configuring-registries). The first
match wins. To replace the project search paths, set `agent_skills = ["team/skills"]`
under `[dirs]` in `uio.toml`. Keep all paths inside the project.

The same field works in `.skill.md` and `.prompt.md` definitions, including when
a workflow runs one. Existing `.skill.md` files still run with `uio skill run`.

### `builtin-tools`

The built-in tools the agent is offered. Without this key it gets `run_command`, the shell, as before. An agent that needs no shell names the file tools instead, and is then not offered the shell at all, nor told about one:

| Tool | What it does |
|---|---|
| `run_command` | Run a shell command (the default) |
| `read_file` | Read a text file, a page of 2,000 numbered lines at a time (`offset`, `limit`) |
| `list_files` | List the files matching a glob, such as `**/*.py` (at most 500) |
| `search_files` | Search file contents for a regular expression (at most 200 matches; `glob`, `ignore_case`) |
| `write_file` | Create a file, or replace the whole of one (`path`, `content`; at most 1,000,000 bytes). Missing directories are made |
| `edit_file` | Replace one exact piece of text (`path`, `old_text`, `new_text`; files of at most 1,000,000 bytes) |

The file tools work inside the run's working directory: a path that leads out of it, through `..`, an absolute path or a symbolic link, is refused. A call to a built-in tool the agent was not offered returns an error and runs nothing. MCP tools are unaffected.

`read_file`, `list_files` and `search_files` only read. `write_file` and `edit_file` can change files, so an agent has them only when its `builtin-tools` names them:

- `edit_file` changes nothing when `old_text` is absent from the file or occurs more than once, and tells the model which of the two it was. In a file whose lines all end in CRLF, the line ends of both texts are matched to the file's.
- A write lands whole or not at all. The file keeps its mode, and a write-protected file is refused.
- Nothing under a `.git` directory can be written. Git runs the programs its hooks and its configuration name, so a write there would run outside the agent's limits the next time someone uses git in that directory.
- The run's log has a line for every change made or refused, without the text itself. For an edit it says how many lines were replaced by how many.

```yaml
---
name: docs-checker
description: Compare the docs with the code.
complexity: large
builtin-tools: [read_file, list_files, search_files]
guardrails:
  max_turns: 60
  final_turn: true
---
```

An agent that corrects what it finds, still without a shell:

```yaml
---
name: docs-fixer
description: Correct the docs where they differ from the code.
complexity: large
builtin-tools: [read_file, list_files, search_files, edit_file]
guardrails:
  max_turns: 60
---
```

`tools:`, a key some editors use in files like these, is still ignored by uio.

### `context`

Inject file contents into the system prompt before the agent body. Accepts a single glob string or a list of glob strings. Matching files are read from the current working directory (the project root at run time), de-duplicated, and assembled into a `## Context` block that appears in the system prompt before the agent's body.

Injection is bounded by `runtime.context_max_tokens` (default: 8000 tokens). When the cap is reached the current file is truncated with a `[truncated — N tokens omitted]` marker and no further files are read. Files that cannot be opened (e.g. permission errors) are silently skipped.

```yaml
---
name: context-aware-agent
description: Reads project config before starting.
context:
  - "uio.toml"
  - "docs/*.md"
---
```

Use `**` for recursive matching (e.g. `"src/**/*.py"`).

A single glob can also be given as a plain string:

```yaml
context: "README.md"
```

### `schema`

Instructs the provider to return structured JSON output validated against a JSON Schema. When set, the provider's native structured-output mechanism is used (OpenAI `response_format`, Gemini `response_schema`).

The value can be an inline JSON Schema mapping:

```yaml
---
name: pr-status
description: Returns pass/fail status and a list of issues found.
schema:
  type: object
  properties:
    status:
      type: string
      enum: [pass, fail]
    issues:
      type: array
      items:
        type: string
  required: [status, issues]
---
```

Or a `$ref` to an external `.json` file. The path is resolved **relative to the definition file's own directory** and must remain within that directory (paths escaping via `../` are rejected at runtime):

```yaml
# .uio/agents/pr-status.agent.md
schema:
  $ref: pr-status-schema.json   # resolves to .uio/agents/pr-status-schema.json
```

A bare string is equivalent to `{$ref: ...}` and is the shortest form:

```yaml
schema: pr-status-schema.json
```

`uio validate` emits a warning when `schema:` is declared but the configured provider does not support structured output. Only `openai` and `gemini` are supported; `ollama` and `anthropic` do not support this field.

> **Note:** `schema:` is accepted on `.skill.md` and `.prompt.md` definitions as well, with identical semantics.

### `extends`

Inherit frontmatter defaults and body from a named parent definition. The parent is resolved by stem name within the same `.uio/` directory tree.

```yaml
---
name: strict-reviewer
description: Code reviewer with extra security checks.
extends: base-reviewer
---

## Additional checks

Also flag any use of `eval()` or `exec()` with untrusted input.
```

**Merge semantics:**

- **Frontmatter:** Parent values are the baseline; child values override them. `name`, `description`, and `extends` are always child-specific and never inherited.
- **Body:** The child body is appended after the parent body by default. Start the child body with `# Override` to replace the parent body entirely instead of appending.

```yaml
---
name: minimal-reviewer
description: Reviewer that replaces the parent body.
extends: base-reviewer
---

# Override

Only check for security issues. Ignore style and formatting entirely.
```

`uio validate` resolves all inheritance chains and warns on cycles or unresolvable parents. Multi-level chains (A → B → C) are supported.

> **Note:** `extends:` is accepted on `.skill.md` and `.prompt.md` definitions as well, with identical semantics.

---

## Skill fields (`.skill.md`)

```yaml
---
name: My Skill
description: Does one focused thing.
---
```

| Field | Type | Required | Default | Description |
|---|---|---|---|---|
| `name` | string | Yes | — | Display name |
| `description` | string | Yes | — | One-line summary |

Skills do not have a `complexity` field in frontmatter. When run standalone via `uio skill run`, the complexity defaults to `small` (overridable with `--complexity`). Skills are intentionally minimal — their scope should be small enough that the small model tier is appropriate.

---

## Prompt fields (`.prompt.md`)

```yaml
---
name: my-prompt
description: Answers a focused question about a codebase.
argument-hint: "[topic]"
invokable: true
---
```

| Field | Type | Required | Default | Description |
|---|---|---|---|---|
| `name` | string | Yes | — | Display name (also used as the CLI argument to `uio prompt run`) |
| `description` | string | Yes | — | One-line summary |
| `argument-hint` | string or list | No | — | Shown in `uio prompt list`; describes the expected positional argument |
| `invokable` | boolean | No | `false` | When `true`, a positional `ARG` passed to `uio prompt run <name> <arg>` is appended to the prompt body |

### `argument-hint` as a list

When a prompt accepts multiple argument forms, `argument-hint` can be a YAML list:

```yaml
argument-hint:
  - "[file-path]"
  - "[question]"
```

`uio prompt list` displays all variants.

### How `invokable` works

When `invokable: true` and `uio prompt run my-prompt "what is a closure?"` is run, the argument `"what is a closure?"` is appended as a new line at the end of the prompt body before the request is sent. There is no template interpolation — the body and the argument are concatenated literally. Write the body so it reads naturally with or without the appended argument:

```markdown
---
name: ask-docs
description: Ask a focused question about a codebase.
argument-hint: "[question]"
invokable: true
---

You are a precise technical writer. Answer the following question about this
codebase using only information visible in the source code. Be concise.

Question:
```

When run as `uio prompt run ask-docs "what does the cost ledger store?"`, the final line becomes `Question:\nwhat does the cost ledger store?`

---

## Validation

`uio validate` parses all definition files in the configured directories — agents, skills, prompts, and workflows (`*.workflow.md`) — and checks:

- **Error** (exits non-zero): `name` or `description` is missing or empty
- **Warning** (exits zero): a frontmatter key is not recognised by uio

Unknown keys are not errors — definition files are often shared with other tools (editors, other AI frameworks) that use their own frontmatter fields. uio reads only the keys it knows about and ignores the rest. The warning exists to surface typos in uio-specific keys (e.g. `Complexity: large` instead of `complexity: large`).

In addition, `uio validate` emits a **non-fatal warning** (exits zero) when `vcs-identity` (or the deprecated `github-identity`) is declared but the corresponding `GITHUB_APP_<ROLE>_*` env vars are absent. This flags configuration drift without blocking CI pipelines that run without App credentials.

---

## Annotated examples

### Full agent

```markdown
---
name: repo-health
description: Run tests, lint, TODO count, stale branches, and open PRs.
complexity: large
capabilities:
  - vcs
  - fs
timeout: 600
max_tokens: 32000
guardrails:
  max_cost_usd: 0.50
  deny_tools:
    - "mcp__*__delete_*"
---

# Agent: repo-health

Run a comprehensive health check on this Git repository and produce a
structured report. Check each of the following in order:

1. Run the test suite and report pass/fail counts and any failures.
2. Run the linter and report error and warning counts.
3. Count TODO/FIXME comments across all source files.
4. List branches with no commits in the last 30 days.
5. List open pull requests older than 7 days.

Produce a final Markdown report with a section for each item above.
Use `gh` CLI for GitHub operations.
```

### Agent with sequential thinking

```markdown
---
name: deep-review
description: Multi-step code review with externalised reasoning.
complexity: large
capabilities:
  - thinking
---

Before reviewing, use `mcp__sequential-thinking__sequentialthinking` to plan
your approach. Break the review into steps; revise earlier steps if new
information changes your assessment.

Then produce a structured review with: Summary, Issues Found, Suggestions.
```

### Full skill

```markdown
---
name: summarise
description: Summarise text or a file.
---

# Skill: Summarise

You are a precise summariser. When given text or a file path, produce a
concise summary in 1–3 sentences that captures the key points. Preserve
technical accuracy. Do not add information not present in the input.
```

### Full prompt

```markdown
---
name: ask-docs
description: Ask a focused question about a codebase.
argument-hint: "[question]"
invokable: true
---

You are a precise technical writer. Answer the following question about this
codebase using only information visible in the source code. Be concise and
cite the relevant file or function name where possible.

Question:
```
