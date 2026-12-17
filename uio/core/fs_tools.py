"""File tools: read a file, list files, search file contents, write a file, edit a file.

An agent that needs no shell gets these instead of ``run_command``: nothing here can run a program
or reach the network, and only ``write_file`` and ``edit_file`` can change anything. Every path is
resolved (symbolic links included) and must stay inside the root the run was given, which is the
agent's working directory.

The outputs are capped so that one call cannot fill the model's context: a file is read a page at
a time, and a listing or a search stops at a fixed number of entries and says that it stopped.

A write is whole or not at all: it is refused before anything changes, or the finished file takes
the path's name in one step.
"""

from __future__ import annotations

import fnmatch
import os
import re
import secrets
import shutil
from pathlib import Path

READ_DEFAULT_LINES = 2000
READ_MAX_CHARS = 100_000
LIST_MAX_ENTRIES = 500
SEARCH_MAX_MATCHES = 200
SEARCH_MAX_FILE_BYTES = 2_000_000
WRITE_MAX_BYTES = 1_000_000
_LINE_MAX_CHARS = 2000

READ_FILE_SCHEMA = {
    "name": "read_file",
    "description": (
        "Read a text file inside the working directory. Returns numbered lines, a page at a time: "
        f"{READ_DEFAULT_LINES} lines from `offset` (1-based) unless `limit` says otherwise."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "The file, relative to the working directory.",
            },
            "offset": {"type": "integer", "description": "The first line to return, from 1."},
            "limit": {"type": "integer", "description": "How many lines to return."},
        },
        "required": ["path"],
    },
}

LIST_FILES_SCHEMA = {
    "name": "list_files",
    "description": (
        "List the files inside the working directory that match a glob pattern, such as `**/*.py` "
        f"or `docs/*.md`. At most {LIST_MAX_ENTRIES} paths, sorted."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "pattern": {"type": "string", "description": "A glob pattern; `**` matches any depth."},
            "path": {
                "type": "string",
                "description": "A directory to search under (default: all).",
            },
        },
        "required": ["pattern"],
    },
}

SEARCH_FILES_SCHEMA = {
    "name": "search_files",
    "description": (
        "Search the text files inside the working directory for a regular expression (Python "
        f"syntax). Returns `path:line: text` for each match, at most {SEARCH_MAX_MATCHES}."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "pattern": {"type": "string", "description": "A regular expression."},
            "path": {
                "type": "string",
                "description": "A file or directory to search (default: all).",
            },
            "glob": {
                "type": "string",
                "description": "Only search files whose path matches this glob.",
            },
            "ignore_case": {"type": "boolean", "description": "Match without regard to case."},
        },
        "required": ["pattern"],
    },
}

WRITE_FILE_SCHEMA = {
    "name": "write_file",
    "description": (
        "Create a file inside the working directory, or replace the whole of one that is there. "
        "Missing directories are made. To change part of a file, use `edit_file` if you have it. "
        f"At most {WRITE_MAX_BYTES} bytes."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "The file, relative to the working directory.",
            },
            "content": {"type": "string", "description": "Everything the file is to hold."},
        },
        "required": ["path", "content"],
    },
}

EDIT_FILE_SCHEMA = {
    "name": "edit_file",
    "description": (
        "Replace one exact piece of text in a file inside the working directory. `old_text` must "
        "occur in the file exactly once: when it is absent, or occurs more than once, nothing is "
        "changed and the answer says which. Files of at most "
        f"{WRITE_MAX_BYTES} bytes."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "The file, relative to the working directory.",
            },
            "old_text": {
                "type": "string",
                "description": (
                    "The text to replace, exactly as it stands in the file, spaces included and "
                    "without the line numbers `read_file` puts in front. Take in enough of the "
                    "lines around it to make it unique."
                ),
            },
            "new_text": {
                "type": "string",
                "description": "The text to put in its place; empty to delete it.",
            },
        },
        "required": ["path", "old_text", "new_text"],
    },
}

FS_TOOL_SCHEMAS = {
    s["name"]: s
    for s in (
        READ_FILE_SCHEMA,
        LIST_FILES_SCHEMA,
        SEARCH_FILES_SCHEMA,
        WRITE_FILE_SCHEMA,
        EDIT_FILE_SCHEMA,
    )
}
# The file tools that can change a file. The others only read.
FS_WRITE_TOOLS = ("write_file", "edit_file")


class OutsideRoot(ValueError):
    pass


def _resolve(root: Path, given: str | None) -> Path:
    """The path asked for, resolved, or an error if it leaves the root."""
    if given is not None and (not isinstance(given, str) or "\0" in given):
        raise ValueError(f"{given!r} is not a path")
    root = root.resolve()
    try:
        target = (root / (given or ".")).resolve()
    except RuntimeError:  # Python 3.12 and older raise this for a link that leads to itself.
        raise ValueError(f"{given!r} is a symbolic link that leads to itself") from None
    if target != root and root not in target.parents:
        raise OutsideRoot(f"{given!r} is outside the working directory")
    return target


def _relative(root: Path, path: Path) -> str:
    return path.relative_to(root.resolve()).as_posix()


def _is_text(path: Path) -> bool:
    try:
        with path.open("rb") as handle:
            return b"\0" not in handle.read(8192)
    except OSError:
        return False


def _int(value, default: int, low: int) -> int:
    try:
        return max(low, int(value))
    except (TypeError, ValueError):
        return default


def read_file(root: Path, args: dict) -> str:
    path = _resolve(root, args.get("path"))
    if not path.is_file():
        return f"Error: {args.get('path')!r} is not a file"
    if not _is_text(path):
        return f"Error: {args.get('path')!r} is not a text file"
    offset = _int(args.get("offset"), 1, 1)
    limit = _int(args.get("limit"), READ_DEFAULT_LINES, 1)
    out: list[str] = []
    size, more, stopped = 0, False, False
    with path.open(encoding="utf-8", errors="replace") as handle:
        for number, line in enumerate(handle, 1):
            if number < offset:
                continue
            if number >= offset + limit:
                more = True
                break
            line = line.rstrip("\n")
            if len(line) > _LINE_MAX_CHARS:
                line = line[:_LINE_MAX_CHARS] + " […]"
            entry = f"{number:>6}\t{line}"
            if size + len(entry) > READ_MAX_CHARS:
                out.append(f"[stopped at {READ_MAX_CHARS} characters: read on from line {number}]")
                stopped = True
                break
            out.append(entry)
            size += len(entry) + 1
    if not out:
        return f"(the file has no line {offset})" if offset > 1 else "(the file is empty)"
    if more and not stopped:
        out.append(f"[more: read on from line {offset + limit}]")
    return "\n".join(out)


def _walk(root: Path, base: Path):
    """Every file under ``base``, sorted. A link that leads out of the root is left out."""
    top = root.resolve()
    for directory, subdirs, files in os.walk(base):
        subdirs.sort()
        for name in sorted(files):
            path = Path(directory) / name
            real = path.resolve()
            if real == top or top in real.parents:
                yield path


def list_files(root: Path, args: dict) -> str:
    pattern = args.get("pattern") or "**/*"
    base = _resolve(root, args.get("path"))
    if not base.is_dir():
        return f"Error: {args.get('path')!r} is not a directory"
    found = []
    for path in _walk(root, base):
        rel = _relative(root, path)
        if (
            fnmatch.fnmatch(rel, pattern)
            or fnmatch.fnmatch(_relative(base, path), pattern)
            or (pattern.startswith("**/") and fnmatch.fnmatch(path.name, pattern[3:]))
        ):
            found.append(rel)
            if len(found) == LIST_MAX_ENTRIES:
                found.append(f"[stopped at {LIST_MAX_ENTRIES} paths: narrow the pattern]")
                break
    return "\n".join(found) if found else "(no file matches)"


def search_files(root: Path, args: dict) -> str:
    try:
        regex = re.compile(
            args.get("pattern") or "", re.IGNORECASE if args.get("ignore_case") else 0
        )
    except re.error as exc:
        return f"Error: the pattern is not a valid regular expression: {exc}"
    base = _resolve(root, args.get("path"))
    glob = args.get("glob")
    files = [base] if base.is_file() else list(_walk(root, base)) if base.is_dir() else []
    if not files:
        return f"Error: {args.get('path')!r} does not exist"
    out = []
    for path in files:
        rel = _relative(root, path)
        if glob and not (fnmatch.fnmatch(rel, glob) or fnmatch.fnmatch(path.name, glob)):
            continue
        try:
            if path.stat().st_size > SEARCH_MAX_FILE_BYTES or not _is_text(path):
                continue
            with path.open(encoding="utf-8", errors="replace") as handle:
                for number, line in enumerate(handle, 1):
                    if regex.search(line):
                        text = line.rstrip("\n")
                        if len(text) > 300:
                            text = text[:300] + " […]"
                        out.append(f"{rel}:{number}: {text}")
                        if len(out) == SEARCH_MAX_MATCHES:
                            out.append(
                                f"[stopped at {SEARCH_MAX_MATCHES} matches: narrow the search]"
                            )
                            return "\n".join(out)
        except OSError:
            continue
    return "\n".join(out) if out else "(no match)"


def _text(args: dict, name: str) -> str:
    """An argument that must be there and be text. Left out is not the same as empty: a call
    without its `content` must not empty the file."""
    value = args.get(name)
    if not isinstance(value, str):
        raise ValueError(f"`{name}` is required and must be text")
    return value


def _writable(root: Path, given: str | None) -> Path:
    """The path a write may go to, resolved, or an error that says why it may not."""
    if not given:
        raise ValueError("`path` is required")
    path = _resolve(root, given)
    # Git runs programs that its own files name (hooks, `core.fsmonitor`), so whoever runs git in
    # this directory after the agent would run what the agent wrote there.
    if any(part.casefold() == ".git" for part in path.relative_to(root.resolve()).parts):
        raise ValueError(f"{given!r} is part of git's own data, which these tools do not write")
    if path.is_dir():
        raise ValueError(f"{given!r} is a directory")
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError(f"{given!r} is not a regular file")
    # Putting a new file in the old one's place needs no right to write the old one: ask for it.
    if path.exists() and not os.access(path, os.W_OK):
        raise ValueError(f"{given!r} is write-protected")
    return path


def _encode(text: str, given: str) -> bytes:
    try:
        data = text.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("the text holds characters that UTF-8 cannot write") from None
    if len(data) > WRITE_MAX_BYTES:
        raise ValueError(
            f"{given!r} would be {len(data)} bytes, over the limit of {WRITE_MAX_BYTES}:"
            " nothing was written"
        )
    return data


def _store(path: Path, data: bytes) -> None:
    """Put ``data`` at ``path``, whole or not at all.

    The new file is written beside the old one and takes its name in one step. A write that fails
    leaves the old file as it was, a link that appears at the path in the meantime is replaced and
    not followed, and a file outside the root that shares the old one's data (a hard link, which
    no path check can see) keeps its content.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.parent / f".uio-{secrets.token_hex(8)}.tmp"
    try:
        with open(temp, "xb") as handle:
            if path.exists():
                shutil.copymode(path, temp)
            handle.write(data)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def write_file(root: Path, args: dict) -> str:
    path = _writable(root, args.get("path"))
    data = _encode(_text(args, "content"), args["path"])
    done = "Replaced" if path.exists() else "Created"
    _store(path, data)
    return f"{done} {_relative(root, path)} ({len(data)} bytes)"


def _crlf(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\n", "\r\n")


def _occurrences(text: str, piece: str) -> int:
    """How often ``piece`` occurs, counting those that overlap, which ``str.count`` does not."""
    count, at = 0, text.find(piece)
    while at != -1:
        count += 1
        at = text.find(piece, at + 1)
    return count


def _line_count(text: str) -> int:
    return text.count("\n") + (not text.endswith("\n")) if text else 0


def edit_file(root: Path, args: dict) -> str:
    path = _writable(root, args.get("path"))
    given, old, new = args["path"], _text(args, "old_text"), _text(args, "new_text")
    if not path.is_file():
        return f"Error: {given!r} is not a file"
    size = path.stat().st_size
    if size > WRITE_MAX_BYTES:
        return f"Error: {given!r} is {size} bytes, over the limit of {WRITE_MAX_BYTES}"
    try:
        text = path.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        text = "\0"
    if "\0" in text:
        return f"Error: {given!r} is not a UTF-8 text file"
    if "\r\n" in text and text.count("\n") == text.count("\r\n"):
        # `read_file` does not show that the lines end in CRLF, so the model cannot know it.
        old, new = _crlf(old), _crlf(new)
    if not old:
        return "Error: `old_text` is empty: nothing was changed"
    if old == new:
        return "Error: `old_text` and `new_text` are the same: nothing was changed"
    found = _occurrences(text, old)
    if not found:
        return (
            f"Error: the text is absent from {given!r}: nothing was changed. It must match the"
            " file exactly, spaces included and without the line numbers `read_file` shows"
        )
    if found > 1:
        return (
            f"Error: the text is not unique in {given!r}, it occurs {found} times: nothing was"
            " changed. Take in more of the lines around it"
        )
    start = text.index(old)
    _store(path, _encode(text[:start] + new + text[start + len(old) :], given))
    line = text.count("\n", 0, start) + 1
    # The two counts let the model, and whoever reads the log, see lines that went missing.
    return (
        f"Edited {_relative(root, path)} at line {line}"
        f" (lines replaced: {_line_count(old)}, put in their place: {_line_count(new)})"
    )


_HANDLERS = {
    "read_file": read_file,
    "list_files": list_files,
    "search_files": search_files,
    "write_file": write_file,
    "edit_file": edit_file,
}


def execute_fs_tool(name: str, args: dict, root: str | os.PathLike) -> str:
    """Run one of the file tools. Errors come back as text for the model to read."""
    try:
        return _HANDLERS[name](Path(root), args or {})
    except ValueError as exc:  # OutsideRoot, and every argument a tool refuses
        return f"Error: {exc}"
    except OSError as exc:
        return f"Error: {exc.strerror or exc}"
