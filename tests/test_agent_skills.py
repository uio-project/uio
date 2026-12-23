"""Standard skill folders, selected by a run and opened only on request."""

from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from uio.cli.main import main
from uio.core.clients import LLMResponse
from uio.core.runner import run_agent
from uio.core.tools import ToolCall


def skill(root, name="report", description="Prepare a report."):
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {description}\n"
        "metadata:\n  local-path: /original/checkout\nallowed-tools: Bash\n---\n"
        "Read references/columns.md before drafting.\n",
        encoding="utf-8",
    )
    return folder


def run(tmp_path, fields, calls):
    definition = tmp_path / "writer.agent.md"
    definition.write_text(
        f"---\nname: writer\ndescription: A writer.\n{fields}\n---\nDraft a report.\n"
    )
    client = MagicMock()
    client.chat.side_effect = [LLMResponse(None, calls), LLMResponse("done", [])]
    with (
        patch("uio.core.runner.make_client", return_value=client) as make,
        patch("uio.core.runner.select_provider_chain", return_value=["anthropic"]),
        patch("uio.core.runner.select_model", return_value="fixture"),
    ):
        run_agent(
            "writer",
            definition_path=str(definition),
            no_mcp=True,
            ledger_path=str(tmp_path / "cost.jsonl"),
        )
    tools = [tool["name"] for tool in make.call_args.kwargs["tools"]]
    results = [output for _, output in client.append_turn.call_args.args[2]]
    return tools, client.chat.call_args_list[0].kwargs["system"], results


def test_only_selected_skills_are_offered_and_read_without_a_shell(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root = tmp_path / ".agents" / "skills"
    report = skill(root)
    (report / "references").mkdir()
    (report / "references" / "columns.md").write_text("account,items")
    skill(root, "other", "Unrelated workflow.")
    calls = [
        ToolCall("read_skill", {"name": "report"}, "one"),
        ToolCall("read_skill", {"name": "report", "path": "references/columns.md"}, "two"),
        ToolCall("read_skill", {"name": "other"}, "three"),
        ToolCall("run_command", {"command": "echo not-called"}, "four"),
    ]

    with patch("uio.core.tools.subprocess.run") as shell:
        tools, prompt, results = run(tmp_path, "skills: [report]\nbuiltin-tools: []", calls)

    assert tools == ["read_skill"]
    assert "report" in prompt and "Prepare a report." in prompt
    assert "Unrelated workflow." not in prompt and "columns.md" not in prompt
    assert "Read references/columns.md" in results[0]
    assert "/original/checkout" not in prompt + results[0]
    assert "account,items" in results[1]
    assert "not available" in results[2] and "not available" in results[3]
    shell.assert_not_called()


def test_omitting_skills_leaves_existing_runs_alone(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    skill(tmp_path / ".claude" / "skills")
    tools, prompt, results = run(tmp_path, "", [ToolCall("read_skill", {"name": "report"}, "t")])
    assert tools == ["run_command"]
    assert "Prepare a report." not in prompt and "read_skill" not in prompt
    assert results[0] == "Unknown tool: read_skill"


def test_enabled_local_registry_and_project_precedence(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "uio.toml").write_text(
        '[dirs]\nagent_skills = ["team"]\n'
        '[[registries]]\nname = "shared"\nurl = "https://example.org/shared"\nskills_dir = "vendor/skills"\n'
        '[[registries]]\nname = "old"\nurl = "https://example.org/old"\nskills_dir = "old"\nenabled = false\n'
    )
    skill(tmp_path / "team", description="Local version.")
    skill(tmp_path / "vendor/skills", description="Registry version.")
    skill(tmp_path / "vendor/skills", "format", description="Format a table.")
    skill(tmp_path / "old", "retired")
    tools, prompt, results = run(
        tmp_path, "skills: [report, format]", [ToolCall("read_skill", {"name": "format"}, "t")]
    )
    assert "read_skill" in tools and "run_command" in tools
    assert "Local version." in prompt and "Registry version." not in prompt
    assert "Format a table." in prompt and "columns.md" in results[0]
    with pytest.raises(ValueError, match="retired"):
        run(tmp_path, "skills: [retired]", [])


def test_validate_finds_installed_skill_without_uio_definitions(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    skill(tmp_path / ".github/skills", description=">-\n  Export a table\n  with a header.")
    result = CliRunner().invoke(main, ["validate"])
    assert result.exit_code == 0 and "1 definition file(s) valid" in result.output


@pytest.mark.parametrize(
    "header",
    [
        "name: wrong\ndescription: A report.",
        "name: report",
        "name: report\ndescription: 42",
        "name: report\ndescription: Test\ncompatibility: " + "x" * 501,
        "name: report\ndescription: Test\nmetadata: [one, two]",
    ],
)
def test_invalid_skill_is_reported_before_a_run(tmp_path, monkeypatch, header):
    monkeypatch.chdir(tmp_path)
    file = skill(tmp_path / ".agents/skills") / "SKILL.md"
    file.write_text(f"---\n{header}\n---\nRead the data.\n")
    result = CliRunner().invoke(main, ["validate"])
    assert result.exit_code == 1 and "SKILL.md" in result.output
    with pytest.raises(ValueError, match="SKILL.md"):
        run(tmp_path, "skills: [report]", [])


def test_validate_rejects_empty_instructions_and_bad_references(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    folder = skill(tmp_path / ".uio/skills")
    (folder / "SKILL.md").write_text("---\nname: report\ndescription: A report.\n---\n\n")
    agents = tmp_path / ".uio/agents"
    agents.mkdir(parents=True)
    (agents / "writer.agent.md").write_text(
        "---\nname: writer\ndescription: Test.\nskills: [missing]\n---\nWrite a report.\n"
    )
    result = CliRunner().invoke(main, ["validate"])
    assert result.exit_code == 1 and "instructions" in result.output and "missing" in result.output


def test_skill_reader_respects_pagination_and_guardrails(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    folder = skill(tmp_path / ".claude/skills")
    with (folder / "SKILL.md").open("a") as output:
        output.write("Next page.\n")
    call = ToolCall("read_skill", {"name": "report", "path": "./SKILL.md", "limit": 1}, "t")
    continuation = ToolCall("read_skill", {"name": "report", "offset": 9}, "second")
    _, _, results = run(tmp_path, "skills: [report]", [call, continuation])
    assert "columns.md" in results[0] and "read on from line 9" in results[0]
    assert results[1].strip() == "9\tNext page."
    assert "Next page" not in results[0] and "/original/checkout" not in results[0]
    _, _, results = run(
        tmp_path, "skills: [report]\nguardrails:\n  deny_tools: [read_skill]", [call]
    )
    assert "denied by guardrail" in results[0] and "columns.md" not in results[0]


def test_explain_previews_names_without_reading_instructions(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    skill(tmp_path / ".agents/skills", "報告-1", "Format a table.")
    agents = tmp_path / ".uio/agents"
    agents.mkdir(parents=True)
    (agents / "writer.agent.md").write_text(
        "---\nname: writer\ndescription: Test.\nskills: [報告-1]\nbuiltin-tools: []\n---\nWrite.\n",
        encoding="utf-8",
    )
    result = CliRunner().invoke(main, ["explain", "agent", "writer", "--raw"])
    assert result.exit_code == 0 and "報告-1: Format a table." in result.output
    assert "read_skill" in result.output and "no shell" in result.output
    assert "columns.md" not in result.output and "/original/checkout" not in result.output
