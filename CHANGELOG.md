# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- An agent can change files without having a shell (#374):
  - **`write_file` and `edit_file`.** Two built-in tools, off unless `builtin-tools` names them.
    `write_file` creates a file or replaces the whole of one. `edit_file` replaces one exact piece
    of text, and changes nothing when that text is absent or occurs more than once, saying which.
    Both take at most 1,000,000 bytes.
  - **Confined like the tools that read.** Every path is resolved at the moment of the call, so
    `..`, an absolute path and a symbolic link that lead out of the working directory are refused,
    a link made during the run included. Nothing under `.git` can be written, because git runs what
    its hooks and configuration name.
  - **Whole or not at all.** A write that fails leaves the old file as it was. The file keeps its
    mode, and a write-protected one is refused.
  - **The runtime preamble** says which of an agent's tools can change a file. An agent that has
    the shell and file tools is told of both; it used to be told the shell was its only tool.

### Changed

- The roadmap and the positioning are re-cut (#369). uio is described as what it
  is for: agent jobs defined as files in a repository, on any forge, with any
  model. The README no longer says that other tools cannot run headless, and it
  separates what uio does today from what is planned. The road to 1.0 is now
  fenced jobs, open formats and any forge, each milestone with a gate in place
  of a date; the `uio serve` daemon and the fleet are no longer planned. The
  milestones in `.github/project.yml` are renamed to match, and the decision log
  records why. No behaviour changes with this entry.

### Fixed

- **`extends:` is applied when a definition runs.** A child agent, skill or prompt ran with its
  own frontmatter and body alone, without its parent's body, guardrails, built-in tools or
  identity, and nothing said so. A run now uses the merged definition, as the frontmatter docs
  describe it: `agent run`, `skill run`, `prompt run`, workflow steps, the definition's `timeout:`
  lookup and `uio explain`. A parent that cannot be found, or a cycle, ends the run with an error
  before any provider is called. `uio validate` still checks each file as it is written.
- **What a provider spent before it failed mid-run is kept.** The attempt used to leave no ledger
  entry, and `max_cost_usd` counted from zero again on the next provider. Such an attempt now
  writes its own ledger entry, under its provider and model and with its own tokens only, and
  `max_cost_usd` counts the whole run: when earlier attempts have already reached it, no further
  provider is tried and the run ends with the guardrail's error.
- Two settings the docs promised were never read:
  - **`LLM_PROVIDER`.** The environment variable now sets the default provider, as documented:
    the `--provider` flag wins over it, and it wins over `default_provider` in `uio.toml`. This
    holds for `agent run`, `skill run`, `prompt run`, `workflow run` and `chat`, and for the
    routing chain `uio config show` prints; `config show` also says where the provider came from.
  - **A definition's `timeout:`.** The frontmatter field was accepted and ignored. It now sets the
    per-command shell timeout for every run of that definition, workflow steps included: the
    `--timeout` flag wins over it, and it wins over `timeout` in `uio.toml`. `uio validate`
    reports a value that is not a whole number of seconds above zero as an error.
- The registry and memory commands now do what the docs say:
  - **`uio registry update` skips a registry with `enabled = false`**, as search and install do,
    and prints that it skipped it. It used to fetch it. Naming a disabled registry with
    `--registry` is an error, as it is for install.
  - **`uio registry install` warns on unknown frontmatter keys** in the installed file, with the
    same check `uio validate` uses. It used to check required fields and value types only.
  - **`uio validate` checks `registry.yaml`** when run in a registry repo directory, with the
    checks `uio registry update` applies to a fetched manifest. It used to read no manifest.
  - **A memory file without `name:` is named after its file without `.memory.md`**:
    `project-context.memory.md` is `project-context`, in `uio memory list`, `view` and `clear`
    and in the `## Persistent Memory` heading. It used to be `project-context.memory`.
- **`uio mcp init --for claude --global` no longer overwrites settings it cannot read.** A
  `~/.claude/settings.json` that was not readable, not UTF-8, not JSON, or not a JSON object was
  taken for empty and written back with `mcpServers` alone, so one stray comma cost the user every
  other setting. Such a file, or one whose `mcpServers` is not an object, is now left as it is and
  the command ends with an error that names the file and the reason (exit status 1), with
  `--force` and `--dry-run` as well. An empty file still counts as no settings. The merged file
  is written beside the old one and takes its place in one step, so an interrupted write leaves
  the old file whole; it keeps its mode, and a symbolic link at that path is followed.
- A path that cannot be one (a NUL byte in it, or a number) is answered with an error by the file
  tools. It used to raise, which the run took for a failure of the provider and went on to the next
  one in the chain (#374).
- A reply the provider ended early (#365):
  - **A refusal or a full context window is not an answer.** A reply that ended on Anthropic's
    `refusal` or `model_context_window_exceeded`, on `content_filter` or a refusal in the
    message from an OpenAI-compatible provider, or on one of Gemini's filter reasons (`SAFETY`
    and the rest) was returned as the finished answer, with whatever text came before the end.
    The run now ends with an error that names the provider's reason (exit status 1, a halted
    workflow step). The text is kept on the error and is neither printed nor returned, no tool
    call of such a reply is run, the model is not asked again and the next provider in the chain
    is not tried.
  - **Gemini's other early ends.** Any finish reason that is not `STOP`, such as
    `MALFORMED_FUNCTION_CALL`, ends the run the same way instead of passing as an empty answer.
    A prompt its filters blocked, which comes back with no candidate, is reported as blocked
    and no longer read as a provider failure, and a blocked reply with no content no longer
    raises an error of its own.
  - **A reply cut inside a tool call on an OpenAI-compatible provider.** Half-written arguments
    failed as invalid JSON before the reason the reply ended could be read. The reason now
    reaches the loop, for the output limit (#361) as well.
- Docs that had fallen behind the code, each checked against it:
  - A prompt runs the same tool loop as an agent, with `run_command` and MCP tools; it is not
    single-shot (CLI reference, concepts, internals, writing definitions, README).
  - `uio agent run` asks for no approval before a command and has no `--auto-approve`: only
    `uio chat` does (quickstart).
  - The `gh` extension is not probed for when the GitHub MCP server is started: the probe is
    the standalone binary, then the npm package. The extension still works when it is named as
    the command.
  - There are four App identities: `closer` was missing from the lists.
  - A registry's cache is fresh for 24 hours when `cache_ttl_hours` is not set, not for ever.
  - `uio config show`: the sample output and its description match what it prints, and it
    reports no MCP status. The "no registries" hint no longer sends the reader to it.
  - The container image holds the filesystem and sequential-thinking servers, and the GitHub
    server's binary in release images: not fetch, memory or git.
  - Workflows: how a step's output reaches a later step, and the `prompt` step field.
  - Internals: unknown frontmatter keys are warnings, the known-key list, the Anthropic client.
  - CLI reference: `prompt new`, `completion pwsh`, `cost --workflow`, and the ledger's
    `workflow` and `workflow_run_id` fields.
- A GitHub token no longer goes further than it should:
  - **The registry client sends it only to GitHub.** `GH_TOKEN`, `GITHUB_TOKEN` or
    `GITHUB_PERSONAL_ACCESS_TOKEN` went as a bearer header to whatever host a registry named, and
    a URL with `github.com` anywhere in it was taken for GitHub's. The token now goes only over
    https to `github.com`, `api.github.com` and `raw.githubusercontent.com`, matched as the whole
    host name, and it is not carried on to where a redirect points. The raw URL and the `--pin`
    commit lookup decide by the host name too. A registry on another host is fetched without a
    sign-in.
  - **An App token ends with its run.** A run with `vcs-identity` set `GH_TOKEN` and
    `_UIO_APP_IDENTITY_ACTIVE` and left them, so the later steps of a workflow, and the GitHub MCP
    server they started, ran with the App's token. Both are now put back when the run ends,
    however it ends: a `GH_TOKEN` set before is there again, and one that was not is gone.

## [0.2.1] - 2026-11-29

### Added

- Read-only agents on current Claude models (#359):
  - **Built-in file tools.** `read_file`, `list_files` and `search_files` only read, and stay
    inside the run's working directory: a path out of it, through `..` or a symbolic link, is
    refused.
  - **`builtin-tools:`.** This new frontmatter key chooses which built-in tools an agent is
    offered. Without it the agent gets `run_command`, as before. An agent offered only the file
    tools is neither given a shell nor told about one, and a call to a built-in tool it was not
    offered runs nothing. `tools:`, which some editors use in these files, is still ignored.
  - **`guardrails.final_turn`.** At the turn cap the model is asked once more, with every tool
    off, so a run that hits its limit answers from what it found instead of ending with nothing.
  - **A gateway in front of Anthropic.** `--base-url`, `ANTHROPIC_BASE_URL` and a bearer token
    (`ANTHROPIC_AUTH_TOKEN`, which alone makes the provider available) all reach the Anthropic
    provider.
  - **Prompt caching.** Every Anthropic call caches the system prompt, the tool list and the
    newest message, so each turn of a loop reads its history from the cache. The ledger records
    `cache_read_tokens` and `cache_write_tokens`, and the cost estimate prices them at a tenth
    of the input rate and at 1.25 times it.
- Roadmap restructure toward a fleet-capable 1.0 (#296): six release milestones
  (`v0.3` refocused as *Editor, CI & Evals*, `v0.4` as *Trust & Observability*,
  new `v0.5 — Serve & Events` and `v0.6 — Fleet`), a narrative roadmap
  (`docs/21-roadmap.md`), and the serve→fleet architecture decision — stateless
  `uio serve` workers on a pluggable durable queue (SQLite → Postgres
  `SKIP LOCKED`), a GitOps fleet manifest, transactional cost leases, and
  eval-gated canary rollout of definitions. New epics cover supply-chain trust,
  run-record observability, definition evals as CI artifacts, adaptive runtime,
  agent interop (MCP hosting, A2A), serve, and fleet. Adds
  `component:serve`/`component:fleet`/`component:eval` labels and a pytest guard
  for the declarative PM config (`tests/test_project_config.py`).
- GitHub-native project-management framework (#286): path-based `component:*` PR
  labeling, a versioned label set with sync workflow, Task/Epic/Spike issue
  templates, a label & issue-type taxonomy, an issue triage checklist, a dated
  decision-log format, and a project-setup runbook. Planner and closer agents
  now apply issue types/labels and append decision-log entries.
- Declarative project-management state (#286): `.github/project.yml` is the source
  of truth for org issue types, milestones, and the Project board's custom fields,
  reconciled by the `project-sync` workflow + `scripts/project-sync.sh`. Retired
  the M1–M7 phase milestones in favour of release-themed milestones (`v0.2`–`v1.0`).
- `.pre-commit-config.yaml` mirroring the CI ruff checks plus a conventional-commit
  hook (resolves the gap referenced by `CONTRIBUTING.md`).

### Changed

- Anthropic on Claude 5 (#359): the tier defaults are `claude-sonnet-5-5` (large) and
  `claude-haiku-5-5` (small). The cost table adds Fable 5.2, Opus 5.5, Sonnet 5.5 and Haiku 5.5.

### Fixed

- Extended thinking on current Claude models (#359): a `complexity: large` run sent a fixed
  `budget_tokens`, which Claude 4.7 and later refuse with a 400. Claude 4.6 and later now get
  adaptive thinking; older models keep the budget.
- A reply cut off at the output limit (#361):
  - **A final answer is finished.** A provider stops a reply at `max_tokens` without saying so
    in the text, and thinking counts toward the limit. uio took such a reply for a complete
    answer and reported success. It now asks for the rest, up to three times, and joins the
    parts at the start of the line that was cut, which keeps its indentation. An answer that
    is still cut off ends the run with an error (exit status 1) and is never returned as a
    finished one.
  - **A cut-off tool call is not run.** A reply that ran out of room with tool calls in it gets
    an error result for each call, and the model makes the calls again.
  - **Anthropic requests are streamed.** The SDK refused a plain request with `max_tokens` above
    about 21,000 before it was sent, so raising the limit in the frontmatter failed.
  - **Every text block of an Anthropic reply is kept**, not only the first.


## [0.2.0] - 2026-06-29

### Changed

- Migrated all repository references from the `jomkz/uio` org to `uio-project/uio`.
- Completed M6a controlled end-to-end pilot with the github-planner, github-coder, and github-reviewer GitHub App identities.

### Added

- `closer` agent for verifying acceptance criteria and closing parent issues/epics
- Code coverage reporting in CI
- CI workflow: pytest across Python 3.11–3.13, ruff lint/format checks
- Release workflow: build wheel + sdist, publish to PyPI via Trusted Publisher, create GitHub Release
- Issue templates: bug report and feature request (structured forms)
- Pull request template with checklist
- Dependabot: weekly pip and GitHub Actions dependency updates
- `CONTRIBUTING.md`: setup, workflow, style, commit, and PR guidelines
- `CHANGELOG.md`: this file

## [0.1.0] - 2025-01-01

### Added

- Initial release: provider-agnostic agent/skill/prompt runner
- CLI (`uio`) with `agent run`, `skill run`, `prompt run`, `chat`, `cost`, `init`, `registry` sub-commands
- Bundled examples and remote registry discovery
- Full documentation suite in `docs/`

[Unreleased]: https://github.com/uio-project/uio/compare/v0.2.1...HEAD
[0.2.1]: https://github.com/uio-project/uio/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/uio-project/uio/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/uio-project/uio/releases/tag/v0.1.0
