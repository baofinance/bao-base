"""solidity_source: what the checks that read Solidity source share.

`without_comments` gives a file's code with its comments removed, for a check that looks for a statement or a
modifier and must not find one in a comment. `line_comments` gives each `//` comment that is not NatSpec, with its
line, for a reader of comments that must not find one in a string.

`solidity_files`, `lines_matching` and `declarations` read a repository's files. `SourceTree` reads the syntax trees of
a build-info, and gives the `Location` of a node, so a check of the build names a problem's line as a check of the
text does.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from bao_base.checks import Location, Problem

# A syntax tree's node, as solc writes it in a build-info.
Node = dict[str, Any]

# A string literal, kept, or a comment, removed. One pattern for both, so a `//` in a string is not a comment.
_STRING_OR_COMMENT = re.compile(r'"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'|/\*.*?\*/|//[^\n]*', re.DOTALL)

# The declaration of a contract or a library, abstract or not, at the start of a line, with the name declared.
_DECLARATION = re.compile(r"^[ \t]*(?:abstract\s+)?(?:contract|library)\s+(\w+)", re.MULTILINE)


def without_comments(source: str) -> str:
    """`source` with each comment replaced by the newlines it held, so a line number still addresses the file."""

    def blank(match: re.Match) -> str:
        text = match.group(0)
        if text[0] in "\"'":
            return text
        return "\n" * text.count("\n")

    return _STRING_OR_COMMENT.sub(blank, source)


def line_comments(source: str) -> Iterator[tuple[int, str]]:
    """Each `//` comment of `source` that is not NatSpec (`///`): the number of its line, counted from 1, and its text
    after the `//`. A `//` inside a string or a `/* */` comment begins no comment."""
    for match in _STRING_OR_COMMENT.finditer(source):
        text = match.group(0)
        if not text.startswith("//") or text.startswith("///"):
            continue
        yield source.count("\n", 0, match.start()) + 1, text.removeprefix("//")


def solidity_files(root: Path, folder: str, pattern: str = "*.sol") -> list[str]:
    """The files under `root/folder` that match `pattern`, as `root`-relative paths, sorted. None for a folder that
    is not there."""
    base = root / folder
    if not base.is_dir():
        return []
    return sorted(path.relative_to(root).as_posix() for path in base.rglob(pattern) if path.is_file())


def lines_matching(root: Path, files: list[str], pattern: re.Pattern[str]) -> list[Problem]:
    """A problem at each line of `files`, given relative to `root`, in which `pattern` is found: the line's text,
    stripped."""
    problems = []
    for file in files:
        lines = (root / file).read_text(encoding="utf-8").split("\n")
        problems.extend(
            Problem(Location(file, number), line.strip())
            for number, line in enumerate(lines, start=1)
            if pattern.search(line)
        )
    return problems


def declarations(source: str) -> list[tuple[int, str]]:
    """Each contract and library `source` declares, abstract or not, in order: the number of its line, counted from 1,
    and its name. A declaration inside a comment is not one."""
    code = without_comments(source)
    return [(code.count("\n", 0, match.start(1)) + 1, match.group(1)) for match in _DECLARATION.finditer(code)]


def walk(root: object) -> Iterator[Node]:
    """Every node of the syntax tree under `root`, `root` included, walked without recursion: a tree can be deeper than
    Python's stack."""
    pending = [root]
    while pending:
        node = pending.pop()
        if isinstance(node, list):
            pending.extend(node)
        elif isinstance(node, dict):
            yield node
            pending.extend(value for value in node.values() if isinstance(value, (dict, list)))


class SourceTree:
    """The syntax trees of one build-info: each node by its id, each source's path by the index solc gives it, and
    each source's text, as UTF-8, whose bytes a node's `src` counts."""

    def __init__(self, build_info: dict[str, Any]) -> None:
        self.nodes: dict[int, Node] = {}
        self.paths: dict[int, str] = {}
        for path, source in build_info["output"]["sources"].items():
            self.paths[source["id"]] = path
            for node in walk(source["ast"]):
                if "id" in node and "nodeType" in node:
                    self.nodes[node["id"]] = node
        self.texts = {
            path: source["content"].encode("utf-8") for path, source in build_info["input"]["sources"].items()
        }

    def text(self, node: Node) -> str:
        """The source text of `node`."""
        start, length, source = (int(part) for part in node["src"].split(":"))
        return self.texts[self.paths[source]][start : start + length].decode("utf-8")

    def location(self, node: Node) -> Location:
        """Where `node` starts: its source's path, and the number of its line."""
        start, _length, source = (int(part) for part in node["src"].split(":"))
        path = self.paths[source]
        return Location(path, self.texts[path].count(b"\n", 0, start) + 1)
