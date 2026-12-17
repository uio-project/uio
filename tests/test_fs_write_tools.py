"""The tools that change files: what they write, what they refuse, and that a refusal or a failure
leaves everything as it was."""

from __future__ import annotations

import os
import stat
import sys
from unittest.mock import MagicMock, patch

import pytest

from uio.core import fs_tools
from uio.core.clients import LLMResponse, TokenUsage
from uio.core.fs_tools import FS_TOOL_SCHEMAS, FS_WRITE_TOOLS, execute_fs_tool
from uio.core.runner import _build_preamble, run_agent
from uio.core.tools import BUILTIN_TOOLS, DEFAULT_BUILTIN_TOOLS, ToolCall, execute_tool
from uio.schema.parser import validate_definition

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX links and modes")


@pytest.fixture
def root(tmp_path):
    work = tmp_path / "work"
    (work / "src").mkdir(parents=True)
    (work / "src" / "a.py").write_text("import os\n\ndef alpha():\n    return 1\n")
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "secret.txt").write_text("outside the root\n")
    return work


def run(name: str, root, **args) -> str:
    return execute_fs_tool(name, args, root)


def snapshot(top) -> dict:
    """Every path under ``top`` with its content, so that a test can say nothing changed."""
    return {
        str(p.relative_to(top)): p.read_bytes() if p.is_file() else None
        for p in sorted(top.rglob("*"))
    }


# ── write_file ─────────────────────────────────────────────────────────────────


def test_write_file_creates_a_file_and_the_directories_it_needs(root):
    assert run("write_file", root, path="docs/new/page.md", content="# Café\n") == (
        "Created docs/new/page.md (8 bytes)"
    )
    assert (root / "docs/new/page.md").read_bytes() == "# Café\n".encode()


def test_write_file_replaces_the_whole_file_and_leaves_nothing_beside_it(root):
    assert run("write_file", root, path="src/a.py", content="x = 1\r\n") == (
        "Replaced src/a.py (7 bytes)"
    )
    assert (root / "src/a.py").read_bytes() == b"x = 1\r\n"
    assert os.listdir(root / "src") == ["a.py"]


def test_write_file_takes_an_empty_text_but_not_a_missing_one(root):
    before = snapshot(root)
    assert "`content` is required" in run("write_file", root, path="src/a.py")
    assert "`content` is required" in run("write_file", root, path="src/a.py", content=None)
    assert snapshot(root) == before
    assert run("write_file", root, path="src/a.py", content="") == "Replaced src/a.py (0 bytes)"
    assert (root / "src/a.py").read_bytes() == b""


def test_write_file_stops_at_its_size_cap_counted_in_bytes(root, monkeypatch):
    monkeypatch.setattr(fs_tools, "WRITE_MAX_BYTES", 4)
    before = snapshot(root)
    out = run("write_file", root, path="new/big.txt", content="ééé")
    assert "would be 6 bytes, over the limit of 4" in out
    assert snapshot(root) == before
    assert run("write_file", root, path="fits.txt", content="éé") == "Created fits.txt (4 bytes)"


def test_write_file_refuses_text_that_utf8_cannot_hold(root):
    before = snapshot(root)
    assert "UTF-8 cannot write" in run("write_file", root, path="a.txt", content="\ud800")
    assert snapshot(root) == before


# ── edit_file ──────────────────────────────────────────────────────────────────


def test_edit_file_replaces_the_one_piece_of_text(root):
    out = run("edit_file", root, path="src/a.py", old_text="    return 1", new_text="    return 2")
    assert out == "Edited src/a.py at line 4 (lines replaced: 1, put in their place: 1)"
    assert (root / "src/a.py").read_text() == "import os\n\ndef alpha():\n    return 2\n"


def test_edit_file_deletes_with_an_empty_new_text(root):
    assert "Edited" in run(
        "edit_file", root, path="src/a.py", old_text="import os\n\n", new_text=""
    )
    assert (root / "src/a.py").read_text() == "def alpha():\n    return 1\n"


@pytest.mark.parametrize(
    ("old", "new", "counts"),
    [
        ("import os\n\ndef alpha():", "def alpha():", "replaced: 3, put in their place: 1"),
        ("import os\n", "import os\nimport re\n", "replaced: 1, put in their place: 2"),
        ("import os\n", "", "replaced: 1, put in their place: 0"),
    ],
)
def test_edit_file_says_how_many_lines_went_and_came(root, old, new, counts):
    """A model that drops a line by mistake can see it in the answer, and so can the log."""
    assert counts in run("edit_file", root, path="src/a.py", old_text=old, new_text=new)


@pytest.mark.parametrize(
    ("content", "old", "message"),
    [
        ("one two\n", "three", "the text is absent"),
        ("one two\n", "One", "the text is absent"),
        ("one one\n", "one", "not unique in 'f.txt', it occurs 2 times"),
        ("aaa", "aa", "not unique in 'f.txt', it occurs 2 times"),  # they overlap
        ("one\n", "", "`old_text` is empty"),
        ("one\n", "new", "are the same"),
    ],
)
def test_edit_file_changes_nothing_and_says_why(root, content, old, message):
    (root / "f.txt").write_text(content)
    before = snapshot(root)
    out = run("edit_file", root, path="f.txt", old_text=old, new_text="new")
    assert out.startswith("Error: ") and message in out and "nothing was changed" in out
    assert snapshot(root) == before


def test_edit_file_needs_both_texts(root):
    before = snapshot(root)
    assert "`new_text` is required" in run("edit_file", root, path="src/a.py", old_text="import os")
    assert "`old_text` is required" in run("edit_file", root, path="src/a.py", new_text="x")
    assert snapshot(root) == before


def test_edit_file_matches_across_lines_that_end_in_crlf_and_keeps_them(root):
    """`read_file` shows no carriage return, so the model sends plain line feeds."""
    (root / "dos.txt").write_bytes(b"one\r\ntwo\r\nthree\r\n")
    out = run("edit_file", root, path="dos.txt", old_text="one\ntwo", new_text="1\n2\n2b")
    assert out == "Edited dos.txt at line 1 (lines replaced: 2, put in their place: 3)"
    assert (root / "dos.txt").read_bytes() == b"1\r\n2\r\n2b\r\nthree\r\n"


def test_edit_file_leaves_mixed_line_ends_alone(root):
    (root / "mixed.txt").write_bytes(b"one\r\ntwo\nthree\n")
    assert "Edited" in run("edit_file", root, path="mixed.txt", old_text="two\n", new_text="2\n")
    assert (root / "mixed.txt").read_bytes() == b"one\r\n2\nthree\n"


@pytest.mark.parametrize("data", [b"caf\xe9 one\n", b"\x89PNG\0one"])
def test_edit_file_refuses_what_is_not_utf8_text(root, data):
    """Decoding with replacement characters and writing that back would damage the file."""
    (root / "f.bin").write_bytes(data)
    assert "not a UTF-8 text file" in run(
        "edit_file", root, path="f.bin", old_text="one", new_text=""
    )
    assert (root / "f.bin").read_bytes() == data


def test_edit_file_holds_the_size_cap_before_and_after(root, monkeypatch):
    monkeypatch.setattr(fs_tools, "WRITE_MAX_BYTES", 10)
    (root / "big.txt").write_text("0123456789+")
    (root / "ok.txt").write_text("0123456789")
    before = snapshot(root)
    assert "is 11 bytes, over the limit of 10" in run(
        "edit_file", root, path="big.txt", old_text="+", new_text=""
    )
    assert "would be 11 bytes, over the limit of 10" in run(
        "edit_file", root, path="ok.txt", old_text="0", new_text="00"
    )
    assert snapshot(root) == before


def test_edit_file_does_not_create_a_file(root):
    before = snapshot(root)
    assert "is not a file" in run("edit_file", root, path="no.txt", old_text="a", new_text="b")
    assert snapshot(root) == before


# ── where a write may go ───────────────────────────────────────────────────────


def both(root, path: str) -> list[str]:
    """Try to change ``path`` with each tool; the text to replace is the outside file's own."""
    return [
        run("write_file", root, path=path, content="changed\n"),
        run("edit_file", root, path=path, old_text="outside", new_text="changed"),
    ]


def test_a_path_that_leaves_the_root_is_refused(root, tmp_path):
    before = snapshot(tmp_path)
    for path in (
        "../outside/secret.txt",
        "src/../../new.txt",
        str(tmp_path / "outside/secret.txt"),
    ):
        assert all("outside the working directory" in out for out in both(root, path))
    assert snapshot(tmp_path) == before


def test_an_absolute_path_inside_the_root_is_taken(root):
    assert run("write_file", root, path=str(root / "b.txt"), content="b") == (
        "Created b.txt (1 bytes)"
    )


@posix_only
def test_a_link_that_leads_out_is_refused_also_when_it_was_made_during_the_run(root, tmp_path):
    assert "Created" in run("write_file", root, path="sub/ok.txt", content="first")
    os.symlink(tmp_path / "outside" / "secret.txt", root / "file-link")
    os.symlink(tmp_path / "outside", root / "dir-link")
    os.symlink(tmp_path / "outside" / "not-there.txt", root / "dangling")
    (root / "sub" / "ok.txt").unlink()
    (root / "sub").rmdir()
    os.symlink(tmp_path / "outside", root / "sub")  # a directory written to a moment ago
    before = snapshot(tmp_path / "outside")
    for path in ("file-link", "dir-link/secret.txt", "dir-link/new.txt", "dangling", "sub/ok.txt"):
        assert all("outside the working directory" in out for out in both(root, path)), path
    assert snapshot(tmp_path / "outside") == before


@posix_only
def test_a_link_that_stays_inside_is_followed_and_kept(root):
    os.symlink("src/a.py", root / "link.py")
    assert run("write_file", root, path="link.py", content="y\n") == "Replaced src/a.py (2 bytes)"
    assert (root / "link.py").is_symlink() and (root / "src/a.py").read_text() == "y\n"


@posix_only
def test_a_link_to_itself_is_refused(root):
    os.symlink("loop", root / "loop")
    assert all(out.startswith("Error: ") for out in both(root, "loop"))
    assert (root / "loop").is_symlink()


@posix_only
def test_a_hard_link_to_a_file_outside_does_not_carry_the_write_out(root, tmp_path):
    secret = tmp_path / "outside" / "secret.txt"
    os.link(secret, root / "hard.txt")
    assert "Edited" in run("edit_file", root, path="hard.txt", old_text="outside", new_text="in")
    assert (root / "hard.txt").read_text() == "in the root\n"
    assert secret.read_text() == "outside the root\n"


@pytest.mark.parametrize(
    "path", [".git/hooks/pre-commit", ".git", ".GIT/config", "sub/.git/config"]
)
def test_gits_own_files_are_refused(root, path):
    """Git runs what its hooks and its config name, so a write there is a way out of the fence."""
    before = snapshot(root)
    assert "git's own data" in run("write_file", root, path=path, content="#!/bin/sh\n")
    assert snapshot(root) == before


def test_files_that_only_look_like_gits_own_are_written(root):
    for path in (".gitignore", ".github/workflows/ci.yml", "docs/.git.md"):
        assert "Created" in run("write_file", root, path=path, content="x")


@posix_only
def test_gits_own_files_are_refused_through_a_link(root):
    (root / ".git").mkdir()
    (root / ".git" / "config").write_text("[core]\n")
    os.symlink(".git", root / "g")
    assert "git's own data" in run(
        "edit_file", root, path="g/config", old_text="[core]", new_text="[core]\nfsmonitor = x"
    )
    assert (root / ".git" / "config").read_text() == "[core]\n"


@pytest.mark.parametrize(
    ("path", "message"),
    [
        ("src", "is a directory"),
        (".", "is a directory"),
        ("", "`path` is required"),
        (None, "`path` is required"),
        ("a\0b", "is not a path"),
        (5, "is not a path"),
        ("src/a.py/b.txt", "Error: "),  # a file where a directory would have to be
    ],
)
def test_a_path_that_names_no_file_is_refused(root, path, message):
    before = snapshot(root)
    for out in both(root, path):
        assert out.startswith("Error: ") and message in out
    assert snapshot(root) == before


@pytest.mark.parametrize("name", ["read_file", "list_files", "search_files"])
@pytest.mark.parametrize("path", ["a\0b", 5])
def test_a_path_that_is_none_is_an_answer_for_the_read_tools_too(root, name, path):
    """It used to raise, which the runner took for a failure of the provider."""
    assert "is not a path" in run(name, root, path=path, pattern="x")


# ── how a write lands ──────────────────────────────────────────────────────────


@posix_only
def test_the_mode_of_the_file_is_kept_and_a_new_file_follows_the_umask(root):
    script = root / "run.sh"
    script.write_text("#!/bin/sh\necho one\n")
    script.chmod(0o750)
    assert "Edited" in run("edit_file", root, path="run.sh", old_text="one", new_text="two")
    assert stat.S_IMODE(script.stat().st_mode) == 0o750
    old = os.umask(0o027)
    try:
        run("write_file", root, path="new.txt", content="x")
    finally:
        os.umask(old)
    assert stat.S_IMODE((root / "new.txt").stat().st_mode) == 0o640


@posix_only
@pytest.mark.skipif(getattr(os, "geteuid", lambda: 1)() == 0, reason="root may write anything")
def test_a_write_protected_file_is_not_replaced(root):
    (root / "src/a.py").chmod(0o444)
    before = snapshot(root)
    assert "write-protected" in run("write_file", root, path="src/a.py", content="x")
    assert "write-protected" in run(
        "edit_file", root, path="src/a.py", old_text="import os", new_text="x"
    )
    assert snapshot(root) == before


@posix_only
def test_a_pipe_is_refused_and_not_waited_on(root):
    os.mkfifo(root / "pipe")
    assert all("not a regular file" in out for out in both(root, "pipe"))


def test_a_write_that_fails_leaves_the_old_file_and_no_other(root, monkeypatch):
    def full(*_args):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(fs_tools.os, "replace", full)
    before = snapshot(root)
    assert run("write_file", root, path="src/a.py", content="x") == "Error: No space left on device"
    assert snapshot(root) == before


# ── the grant ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("allowed", [None, ("run_command",), ("read_file", "list_files")])
@pytest.mark.parametrize("name", FS_WRITE_TOOLS)
def test_a_run_without_the_grant_cannot_write(root, name, allowed):
    before = snapshot(root)
    args = {"path": "src/a.py", "content": "x", "old_text": "import os", "new_text": "x"}
    out = execute_tool(ToolCall(name, args, "1"), allowed=allowed, fs_root=str(root))
    assert out == f"Error: the tool {name!r} is not available in this run"
    assert snapshot(root) == before


def test_the_grant_of_one_write_tool_is_not_the_grant_of_the_other(root):
    tc = ToolCall("write_file", {"path": "src/a.py", "content": "x"}, "1")
    assert "not available" in execute_tool(tc, allowed=("edit_file",), fs_root=str(root))


def test_a_granted_write_lands_and_is_in_the_log_without_its_content(root, capsys):
    tc = ToolCall("write_file", {"path": "n.txt", "content": "the content"}, "1")
    out = execute_tool(tc, allowed=("write_file",), fs_root=str(root))
    assert out == "Created n.txt (11 bytes)" and (root / "n.txt").read_text() == "the content"
    log = capsys.readouterr().out
    assert "[tool] write_file n.txt" in log and "[tool] Created n.txt (11 bytes)" in log
    assert "the content" not in log


def test_the_write_tools_are_known_and_off_by_default():
    assert set(FS_WRITE_TOOLS) <= set(FS_TOOL_SCHEMAS) <= set(BUILTIN_TOOLS)
    assert DEFAULT_BUILTIN_TOOLS == ("run_command",)
    good = {"name": "w", "description": "d", "builtin-tools": ["read_file", *FS_WRITE_TOOLS]}
    assert validate_definition("w.agent.md", good) == []


def test_an_agent_edits_a_file_in_its_working_directory(root, tmp_path, monkeypatch):
    """The whole way: the frontmatter's grant, the loop, the working directory, the answer."""
    path = tmp_path / "editor.agent.md"
    path.write_text(
        "---\nname: editor\ndescription: Edits.\nbuiltin-tools: [edit_file]\n---\nEdit, then stop.\n"
    )
    calls = [
        ToolCall("edit_file", {"path": "src/a.py", "old_text": "1", "new_text": "2"}, "t1"),
        ToolCall("write_file", {"path": "src/a.py", "content": "gone"}, "t2"),
    ]
    client = MagicMock()
    client.build_history.return_value = []
    client.chat.side_effect = [
        LLMResponse(text=None, tool_calls=calls, usage=TokenUsage(1, 1, 0, 0)),
        LLMResponse(text="done", tool_calls=[], usage=TokenUsage(1, 1, 0, 0)),
    ]
    monkeypatch.chdir(root)
    with (
        patch("uio.core.runner.make_client", return_value=client),
        patch("uio.core.runner.select_provider_chain", return_value=["anthropic"]),
    ):
        out = run_agent(
            "editor",
            definition_path=str(path),
            no_mcp=True,
            ledger_path=str(tmp_path / "l.jsonl"),
        )
    results = [text for _, text in client.append_turn.call_args_list[0].args[2]]
    assert out == "done"
    assert results == [
        "Edited src/a.py at line 4 (lines replaced: 1, put in their place: 1)",
        "Error: the tool 'write_file' is not available in this run",
    ]
    assert (root / "src/a.py").read_text().endswith("return 2\n")


# ── what the agent is told ─────────────────────────────────────────────────────


def test_the_preamble_says_which_tools_can_change_a_file():
    reads = _build_preamble(False, builtin=("read_file", "list_files"))
    assert "nothing here can change a file" in reads
    edits = _build_preamble(False, builtin=("read_file", "edit_file"))
    assert "There is no shell in this run" in edits
    assert "Only `edit_file` can change a file" in edits and "nothing here can" not in edits
    writes = _build_preamble(False, builtin=("read_file", "write_file", "edit_file"))
    assert "Only `write_file` and `edit_file` can change a file" in writes


@pytest.mark.parametrize("has_mcp", [False, True])
def test_the_preamble_of_a_run_with_the_shell_names_its_file_tools(has_mcp):
    alone = _build_preamble(has_mcp, "bash")
    assert "ile tools" not in alone
    mixed = _build_preamble(has_mcp, "bash", builtin=("run_command", "edit_file"))
    assert "**File tools**: `edit_file`." in mixed and "`run_command`" in mixed
    assert "The ONLY tool available" not in mixed and "Two tool families" not in mixed
