# Where uio Sits

> uio runs agent jobs that are defined as files in your repository, on any forge,
> with any model. It is for the run nobody watches: started by a pipeline or a
> timer, fenced, and recorded.

---

## The landscape

Running an agent from a file in a repository is ordinary now. Three kinds of
tool do it, and uio is not trying to replace the first two. (Checked in
December 2026.)

- **Interactive assistants.** Chat windows, editor plugins and terminal agents
  are what you open when you want to build something with a person steering.
  The major ones now also have a headless mode for scripts.
- **Automation built into a forge.** GitHub Agentic Workflows turns a markdown
  file in the repository into a GitHub Actions workflow: read-only by default,
  with writes passed through outputs the file declares. It is the right choice
  for a project that lives on GitHub. GitLab's agent platform does a similar
  job on GitLab's paid tiers.
- **Agent runtimes you host yourself.** Open harnesses run a tool loop against
  any model, and leave the fences and the pipeline wiring to you.

uio takes the forge-native model, a job as a file with fences and declared
writes, and removes the forge from it.

---

## When uio fits

- **Your forge is not GitHub.** A self-hosted GitLab of any tier, Forgejo, or a
  server with nothing but a timer.
- **Your model is your choice.** Anthropic, any OpenAI-compatible endpoint,
  Gemini, or a local model through Ollama, with a fallback chain between them
  and a gateway of your own in front if you run one.
- **Your data stays on your machines.** The run, its record and its output are
  files where you put them.
- **Your definitions should outlive the tool.** What you write for your agents
  should work elsewhere. uio speaks the Model Context Protocol today, and its
  [roadmap](21-roadmap.md) moves skills and project guidance to the open formats
  other tools read.

## When something else fits better

- **Your code is on GitHub and GitHub's runners and models suit you.** Use
  GitHub Agentic Workflows.
- **You want to build something with a person in the loop.** Use an interactive
  assistant. uio does not compete with them.
- **You need a long-lived service that holds conversations.** uio runs one job
  and exits.

---

## Comparison

| | Interactive assistant | Automation built into a forge | uio |
|---|---|---|---|
| Made for | A person steering | Unattended runs on that forge | Unattended runs anywhere |
| Started by | You | The forge's events and schedules | Any pipeline, timer or shell |
| Forge | Whichever you have checked out | Its own | GitHub and GitLab today; Forgejo [planned](21-roadmap.md) |
| Model | Mostly the vendor's | The engines the forge offers | Anthropic, OpenAI-compatible, Gemini, Ollama |
| Definitions | The tool's own files, plus open skills | Markdown workflows | Markdown files; open skill format [planned](21-roadmap.md) |
| How it writes | With your credential | Outputs the file declares, applied outside the agent | A scoped identity today; declared outputs [planned](21-roadmap.md) |
| Record of a run | The session | The workflow run | A cost ledger today; a full run record [planned](21-roadmap.md) |

---

## What uio does today

- **Definitions in git.** Agents, skills, prompts and workflows are markdown
  files with YAML frontmatter, reviewed and versioned like code.
- **Any model.** Four providers with a routing chain, retries and fallback
  ([providers](07-providers.md)).
- **Read-only runs.** An agent can be held to file tools that cannot write, run
  a program or reach the network ([frontmatter](04-frontmatter.md)).
- **Runs that edit without a shell.** Write and edit tools, off unless the
  definition names them, that stay inside the working directory.
- **Limits outside the model.** Caps on cost and turns, and a reply that was cut
  off or refused is a failed run, never a finished one.
- **Cost records.** A JSONL ledger for every run ([cost](10-cost.md)).
- **Scoped forge identities.** Separate GitHub App identities for planner,
  coder, reviewer and closer ([identities](17-github-app-identities.md)), and
  GitLab through MCP.
- **Sharing.** Git-hosted [registries](11-registry.md).

## What is planned

The [roadmap](21-roadmap.md) has the detail. In order:

1. **Fenced jobs.** One job file says what a run may read, use and write. The
   agent holds no credential: a report, a comment or a patch leaves the run as
   data and is applied outside it.
2. **Open formats.** Standard Agent Skills and `AGENTS.md`, read as they are.
3. **Any forge.** GitLab and Forgejo as first-class forges, with pipeline
   templates for each.
4. **Evals.** Tests for definitions, run in any pipeline.

---

## The risk: invisibility

uio is not competing for the same user at the same moment as an interactive
assistant or a forge's own automation. The risk is not displacement. It is that
the people it fits, on a self-hosted forge with their own models, never hear of
it. The docs site and the ready-made jobs on the roadmap exist to answer that.

If you are asking "how does this compare to the tool I already have open in my
terminal?", that is the wrong comparison. The right question is: "what runs an
agent on my own forge with nobody watching, holds no credential while it does,
and tells me what it did and what it cost?"

**See also:** [use cases](15-use-cases.md) · [cost ledger](10-cost.md) · [GitHub App identities](17-github-app-identities.md) · [registries](11-registry.md) · [roadmap](21-roadmap.md)
