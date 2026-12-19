"""bare-imports: no import names a path under `src/`, `test/` or `script/` bare.

A bare path gives a type a second identity when another repository compiles the file, and that repository's build
fails. An import names its file through the remapped prefix (`@bao/`, `@bao-test/`, `@bao-script/`). Each import is
named at its line, which a `bao-validate` directive naming `bare-imports` exempts. validate runs the check; it has no
command of its own.
"""

from __future__ import annotations

import re
from pathlib import Path

from bao_base.checks import Check
from bao_base.solidity_source import lines_matching, solidity_files
from bao_base.validate_directives import FOLDERS, CheckId

# An import of a path that starts with one of the folders.
_BARE_IMPORT = re.compile(r'import\s.*"(?:src|test|script)/[^"]*"')


def check(root: Path) -> Check:
    """The check of each file in `src/`, `script/` and `test/` of the repository at `root`, with each bare import as a
    problem at its line."""
    files = [file for folder in FOLDERS for file in solidity_files(root, folder)]
    return Check(
        name="no import names a path under src/, test/ or script/ bare",
        problems=lines_matching(root, files, _BARE_IMPORT),
        id=CheckId.BARE_IMPORTS,
    )
