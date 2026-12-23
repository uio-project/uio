"""Read a run's named Agent Skills from project-local folders, without installing anything."""

from __future__ import annotations

from pathlib import Path
from typing import NamedTuple
from unicodedata import normalize

import yaml

from uio.config import load_config
from uio.core.fs_tools import READ_FILE_SCHEMA, execute_fs_tool

READ_SKILL = {
    "name": "read_skill",
    "description": (
        "Read one of the listed skills. Omit path for its instructions, or give a text file "
        "relative to that skill's folder. This never runs a script."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "path": {"type": "string"},
            "offset": {
                "type": "integer",
                "description": "Original 1-based file line. Omit to start, then use the next line shown.",
            },
            "limit": READ_FILE_SCHEMA["parameters"]["properties"]["limit"],
        },
        "required": ["name"],
    },
}


class AgentSkill(NamedTuple):
    folder: Path
    description: str
    body_line: int


def skill_folders(cfg: dict) -> dict[str, Path]:
    """Project paths win over local registry checkouts. Never fetch during a run."""
    dirs = cfg["dirs"]
    default = [".uio/skills", ".agents/skills", ".claude/skills", ".github/skills"]
    roots = dirs.get("agent_skills", default)
    if not isinstance(roots, list):
        raise ValueError("dirs.agent_skills must be a list of directories")
    registries = [
        r["skills_dir"]
        for r in cfg.get("registries", [])
        if r.get("enabled", True) and "skills_dir" in r
    ]
    project = Path.cwd().resolve()
    folders = {}
    for directory in [*roots, *registries]:
        if not isinstance(directory, str) or not directory.strip():
            raise ValueError("Expected a skill directory in uio.toml")
        root = Path(directory).resolve()
        if not root.is_relative_to(project):
            raise ValueError(f"{directory}: skill directory must be inside the project")
        for file in sorted(root.glob("*/SKILL.md")):
            folders.setdefault(normalize("NFKC", file.parent.name), file.parent)
    return folders


def read_metadata(folder: Path, *, validate: bool = False) -> AgentSkill:
    """During a run stop at the closing delimiter. Only validate checks for a body."""
    file = folder / "SKILL.md"
    try:
        root = folder.resolve()
        if not root.is_relative_to(Path.cwd()) or not file.resolve().is_relative_to(root):
            raise ValueError("expected SKILL.md inside a project skill folder")
        with file.open(encoding="utf-8-sig") as stream:
            if stream.readline().rstrip() != "---":
                raise ValueError("expected YAML frontmatter")
            lines = []
            for number, line in enumerate(stream, 2):
                if line.rstrip() == "---":
                    break
                lines.append(line)
            else:
                raise ValueError("unterminated frontmatter")
            if validate and not any(line.strip() for line in stream):
                raise ValueError("expected instructions after the frontmatter")
        fields = yaml.safe_load("".join(lines))
        if not isinstance(fields, dict):
            raise ValueError("expected a YAML mapping")
        raw = fields.get("name")
        name = normalize("NFKC", raw.strip()) if isinstance(raw, str) else ""
        if (
            name != normalize("NFKC", folder.name)
            or not 1 <= len(name) <= 64
            or name != name.lower()
            or name.strip("-") != name
            or "--" in name
            or not name.replace("-", "").isalnum()
        ):
            raise ValueError("invalid skill name or name does not match its directory")
        description = fields.get("description")
        if not isinstance(description, str) or not description.strip() or len(description) > 1024:
            raise ValueError("expected a description of 1 to 1024 characters")
        if "compatibility" in fields:
            text = fields["compatibility"]
            if not isinstance(text, str) or not text.strip() or len(text) > 500:
                raise ValueError("expected compatibility of 1 to 500 characters")
        for key in ("license", "allowed-tools"):
            if key in fields and not isinstance(fields[key], str):
                raise ValueError(f"expected a string for {key}")
        metadata = fields.get("metadata", {})
        if not isinstance(metadata, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in metadata.items()
        ):
            raise ValueError("expected metadata to map strings to strings")
        return AgentSkill(root, " ".join(description.split()), number + 1)
    except (OSError, RuntimeError, ValueError, yaml.YAMLError) as exc:
        raise ValueError(f"{file}: {exc}") from exc


def select_folders(names: list[str], folders: dict[str, Path]) -> dict[str, Path]:
    if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
        raise ValueError("'skills' must be a list of skill names")
    selected = {}
    for requested in names:
        name = normalize("NFKC", requested)
        if name not in folders:
            raise ValueError(f"Agent Skill {name!r} not found")
        selected[name] = folders[name]
    return selected


def load_skills(frontmatter: dict, cfg: dict | None = None) -> dict[str, AgentSkill]:
    if "skills" not in frontmatter:
        return {}
    folders = select_folders(frontmatter["skills"], skill_folders(cfg or load_config()))
    return {name: read_metadata(folder) for name, folder in folders.items()}


def read_skill(skills: dict[str, AgentSkill], args: dict) -> str:
    """Use the ordinary paged text reader with just one skill as its root."""
    name = args.get("name")
    skill = skills.get(normalize("NFKC", name)) if isinstance(name, str) else None
    if skill is None:
        return "Error: skill not available in this run"
    request = {"path": "SKILL.md", **args}
    path = request["path"]
    if not isinstance(path, str):
        return "Error: path must be a string"
    try:
        instructions = (skill.folder / path).resolve() == (skill.folder / "SKILL.md").resolve()
    except (OSError, RuntimeError, ValueError):
        return "Error: invalid skill file path"
    if instructions:
        offset = request.get("offset", 1)
        if not isinstance(offset, int):
            return "Error: offset must be a line number"
        request["offset"] = max(skill.body_line, offset)
    return execute_fs_tool("read_file", request, skill.folder)
