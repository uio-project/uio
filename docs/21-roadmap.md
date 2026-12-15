# Roadmap

> The road to 1.0: a truthful baseline → fenced jobs → open formats → any forge →
> evals and a front door. uio 1.0 is the promise that the job files people have
> written keep working, on whichever forge they use.

This is the narrative companion to the
[org project board](https://github.com/orgs/uio-project/projects/1). The board
is authoritative for status and order; this page explains the *why*. Decisions
are logged in [design decisions](18-design-decisions.md); the PM model (types,
labels, milestones, epics) is described in
[project management](project-management.md).

## Why the roadmap changed

The roadmap written in July 2026 aimed at a fleet-capable 1.0: a `uio serve`
daemon, a queue and a cluster. It was re-cut in December 2026
([#369](https://github.com/uio-project/uio/issues/369)) for two reasons.

- **Running agents from files in a repository became a product on GitHub
  itself.** GitHub Agentic Workflows became generally available in October 2026,
  and every major coding assistant has a headless mode. Off GitHub there is no
  equivalent: GitHub's product runs on GitHub, and GitLab's agent platform needs
  a paid tier.
- **uio got its first production consumer.** A private job runner on a
  self-hosted GitLab starts unattended, read-only runs on a schedule. In its
  first three weeks it found three faults the roadmap had not planned for
  ([#359](https://github.com/uio-project/uio/issues/359),
  [#361](https://github.com/uio-project/uio/issues/361),
  [#365](https://github.com/uio-project/uio/issues/365)) and used none of the
  features the roadmap had planned.

So the road now follows what real runs need, toward the place where nothing
else fits: **agent jobs defined as files in your repository, on any forge, with
any model.**

## Principles

1. **One fenced run per invocation.** uio is started by what a team already has:
   a pipeline schedule, a timer. It plans no daemon, queue or fleet of its own.
2. **The agent holds no credential.** What it may write is named in the job,
   leaves the run as data (a report, a comment, a patch) and is applied outside
   the run by something that holds the credential.
3. **Open formats first.** Where a standard exists, uio reads it as it is:
   Agent Skills, `AGENTS.md`, the Model Context Protocol. uio keeps a format of
   its own only for what has none, the agent and the job, and keeps it small.
4. **The forge is an adapter.** GitHub and GitLab first, Forgejo next. Nothing
   in uio's core names a forge.
5. **Real use decides.** A feature is on the road because a run needed it.

## The two-axis model

- **Milestones** answer *when*: `v0.2` through `v1.0`. Each has a gate, a
  condition that says it is done. None has a calendar date before 1.0.
- **Epics** answer *what initiative*: an epic tracks its children as sub-issues.

## Milestones

| Milestone | Theme | Gate |
|---|---|---|
| **v0.2 — Stability & DX** | A truthful baseline. Remove what does not work or does not fit (the standalone binaries, `uio chat`), fix what real runs exposed, refresh the security policy. | Every page of the docs describes something that works, and no release ships a piece that does not run. |
| **v0.3 — Fenced jobs** | One `*.job.md` says what a run may read, use and write. Write and edit tools confined to the working directory, typed outputs in an outbox, `uio job apply`, read-only by default, no credential in a run, a record of every run, a locked-down container. | The project's production consumer runs its report jobs and one patch job through uio's job layer, with the same results and cost as before and none of its own fence code left. |
| **v0.4 — Open formats** | Standard Agent Skills and `AGENTS.md` are read as they are, `*.skill.md` is replaced, schemas are published, and a registry can live on any git host. | A skill folder written for another tool loads unchanged, and uio ships no definition in a skill format of its own. |
| **v0.5 — Any forge** | A forge interface, GitHub behind it, GitLab as a first-class forge, Forgejo, delivery of an outbox, pipeline templates, and uio itself developed on a self-hosted GitLab. | One job file runs unchanged on two forges, and uio's own repository is one of the proofs. |
| **v0.6 — Evals & front door** | Definitions get tests (`uio eval`, recorded-run replay). A newcomer gets a docs site and ready-made jobs. | The shipped jobs carry eval suites that run in a pipeline without calling a model, and a ready-made job gives a newcomer a useful report on their own repository. |
| **v1.0** | The formats are frozen and published: job and agent files, the run record, the forge interface. | Everything above, proven on two forges. |

## How a fenced job runs

This is the design the `v0.3` and `v0.5` milestones build. Today uio has the
run in the middle and not yet the job file, the outbox or the apply step.

```
  pipeline schedule or timer
            │
            ▼
   ┌─────────────────┐   model calls only    ┌──────────────────────┐
   │   uio job run   │ ────────────────────▶ │    model endpoint    │
   │                 │                       │ key and budget live  │
   │ snapshot of the │                       │ here, not in the run │
   │ repo, granted   │                       └──────────────────────┘
   │ tools only, no  │
   │ credential      │
   └────────┬────────┘
            │ writes nothing outside its working directory
            ▼
     outbox: report · comment · patch          run record
            │
            ▼
   ┌─────────────────┐   caller's identity   ┌──────────────────────┐
   │  uio job apply  │ ────────────────────▶ │        forge         │
   │  no model       │                       │ comment, issue,      │
   └─────────────────┘                       │ change request       │
                                             └──────────────────────┘
```

- **Two steps, two sets of rights.** The run can reach the model and nothing
  else. The apply step can reach the forge and calls no model. An instruction
  hidden in a file the agent reads finds no credential to use.
- **The limits are outside the model.** Turns, cost, time and reply size are
  kept by the runtime, and a budget can be held at the model endpoint. A reply
  that was cut off or refused is a failed run, never a finished one.
- **A failed run delivers nothing.** Its partial text is kept for a person to
  read, and its outbox is marked so that the apply step refuses it.

## Epic map

| Epic | Initiative | Milestone |
|---|---|---|
| [Fenced jobs](https://github.com/uio-project/uio/issues/371) | Job files, write and edit tools, typed outputs, apply, read-only default, no credential, run records, sandbox, secrets, budgets | v0.3 |
| [Open formats](https://github.com/uio-project/uio/issues/372) | Agent Skills, `AGENTS.md`, published schemas, registries on any git host, `.mcp.json` | v0.4 |
| [Any forge](https://github.com/uio-project/uio/issues/373) | Forge interface, GitHub, GitLab, Forgejo, delivery, pipeline templates, development off GitHub | v0.5 |
| [Definitions get tests](https://github.com/uio-project/uio/issues/302) | `uio eval`, recorded-run replay | v0.6 |
| [Front door](https://github.com/uio-project/uio/issues/301) | Docs site, ready-made jobs, community health files | v0.6 |
| [1.0 readiness](https://github.com/uio-project/uio/issues/296) | The gates above, and frozen formats | v1.0 |

## What is not on the road

These were on the July 2026 roadmap and were closed as not planned in
[#369](https://github.com/uio-project/uio/issues/369), each with a note. Any of
them can come back when users ask for it.

- **A daemon, a queue and a fleet** (`uio serve`, `uio fleet`). A pipeline
  schedule or a timer starts a run, and a budget across runs is kept at the
  model endpoint.
- **Hosting definitions as MCP tools, and an A2A endpoint.** uio stays an MCP
  client.
- **An editor extension, standalone binaries and a Homebrew tap.** uio installs
  with pip or runs from its container image, and published schemas give any
  editor completion and validation.
- **Signing and provenance beyond PyPI's own attestations, DCO, REUSE and a
  formal RFC process.** Worth their upkeep once there are users and
  contributors who need them.

## What 1.0 means

1.0 is the promise that files keep working. Before it, formats may break, and
two planned changes do: the default set of tools becomes read-only
([#378](https://github.com/uio-project/uio/issues/378)), and `*.skill.md` is
replaced by standard skill folders
([#383](https://github.com/uio-project/uio/issues/383)). The
[1.0 readiness epic](https://github.com/uio-project/uio/issues/296) gates the
cut on the three themes above, on frozen and published formats
([#322](https://github.com/uio-project/uio/issues/322)), and on shipped
definitions that carry their own tests.
