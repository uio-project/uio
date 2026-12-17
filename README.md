# uio

`uio` runs agent jobs that are defined as files in your repository: on any forge, with any model. Agents, skills and prompts are plain markdown files with YAML frontmatter, checked in beside your code and run with nobody watching, from a pipeline or a timer. The [origin story](docs/16-about.md) covers how and why.

## Why uio?

Running an agent from a file in a repository is ordinary now. GitHub does it on
GitHub with Agentic Workflows, and the major coding assistants each have a
headless mode.
If your code lives on GitHub and that suits you, use it.

uio is for the other cases:

- **Your forge is not GitHub.** A self-hosted GitLab, Forgejo, or a server with
  nothing but a timer.
- **Your model is your choice.** Anthropic, any OpenAI-compatible endpoint,
  Gemini, or a local model through Ollama, with a fallback chain between them.
- **Your definitions should outlive the tool.** uio speaks the Model Context
  Protocol today, and its roadmap moves skills and project guidance to the open
  formats other tools read.
- **You want fences you can read.** An agent can be held to read-only file
  tools, a run stops at cost and turn limits kept outside the model, and a reply
  that was cut off or refused is a failed run, never a finished one.

| What you get today | |
|---|---|
| Definitions in git | Agents, skills, prompts and workflows as markdown files |
| Any model | Anthropic, OpenAI-compatible, Gemini and Ollama, with fallback |
| Read-only runs | File tools that cannot write, run a program or reach the network |
| Runs that edit without a shell | Write and edit tools, off unless named, that stay inside the working directory |
| Limits | Caps on cost and turns for each run |
| Cost records | A JSONL ledger and `uio cost` |
| Forge identities | Scoped GitHub App identities for planner, coder, reviewer and closer; GitLab through MCP |
| Sharing | Git-hosted registries |

Where it is going: one job file that says what a run may read, use and write;
writes that leave the run as a report or a patch and are applied outside it, so
the agent holds no credential; standard skills; and GitLab and Forgejo as
first-class forges. The [roadmap](docs/21-roadmap.md) says what is built and
what is not, and [positioning](docs/20-positioning.md) has the full comparison.

## Concepts

| Concept | What it is |
|---|---|
| **Agent** | A multi-turn tool-use loop that can execute shell commands and call MCP tools; defined in `*.agent.md` |
| **Skill** | A focused, composable subtask — same loop as an agent, but user-directed via `uio skill run`; defined in `*.skill.md` |
| **Prompt** | An LLM instruction that runs the same tool loop as an agent; defined in `*.prompt.md` |
| **Workflow** | A sequential pipeline of agent/skill/prompt steps with output chaining; defined in `*.workflow.md` |
| **Tool** | An external capability the model invokes mid-loop (MCP tools, `run_command`) — agent-directed, not user-directed |

See the [Glossary](docs/02-concepts.md#glossary) for precise definitions of all terms, including the skill vs tool distinction.

## Documentation

Full documentation lives in [`docs/`](docs/README.md) — covering installation, core concepts, a quickstart, CLI reference, configuration, providers, MCP integration, the chat REPL, cost ledger, registry, writing definitions, etc.

See [Use Cases](docs/15-use-cases.md) for end-to-end worked examples.

## Quickstart

```bash
pip install uio-ai

# Scaffold .uio/ and install bundled examples
uio init --examples

# Run one of the bundled examples
uio skill run summarise "Your text here"
uio agent run repo-health

# Inspect the full system prompt before running
uio explain agent repo-health

# Interactive streaming chat
uio chat

# View token spend
uio cost
```

Definitions live in `.uio/`:

```
my-project/
└── .uio/
    ├── agents/     my-agent.agent.md
    ├── skills/     my-skill.skill.md
    ├── prompts/    my-prompt.prompt.md
    ├── workflows/  my-workflow.workflow.md
    └── memory/
```

See [Writing Definitions](docs/12-writing-definitions.md) for the full file format and authoring guide.

## License

[GNU Affero General Public License v3.0](LICENSE)
