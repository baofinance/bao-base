"""naming: each file in `src/` is named after the first contract or library it declares.

A contract is found by its file's name: by a reader, and by a command that takes a path, such as
`forge inspect src/X.sol:X`. A file that declares no contract and no library is not checked. A misnamed file is named
at the line of its first declaration, which a `bao-validate` directive naming `naming` exempts. validate runs the
check; it has no command of its own.
"""

from __future__ import annotations

from pathlib import Path

from bao_base.checks import Check, Location, Problem
from bao_base.solidity_source import declarations, solidity_files
from bao_base.validate_directives import CheckId

# The folder whose files are checked.
FOLDER = "src"


def check(root: Path) -> Check:
    """The check of each file in `src/` of the repository at `root`, with each misnamed one as a problem at its first
    declaration."""
    problems = []
    for file in solidity_files(root, FOLDER):
        declared = declarations((root / file).read_text(encoding="utf-8"))
        if not declared:
            continue
        line, name = declared[0]
        stem = Path(file).stem
        if stem != name:
            problems.append(Problem(Location(file, line), f"filename '{stem}' does not match '{name}'"))
    return Check(
        name=f"each file in {FOLDER}/ is named after the first contract or library it declares",
        problems=problems,
        id=CheckId.NAMING,
    )
