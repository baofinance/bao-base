"""relative-imports: no import is relative.

Each import names its file one way, through the remapped prefix (`@bao/`, `@bao-test/`, `@bao-script/`), so a search
for a file's imports finds them all, and none is missed when the file moves or is renamed. Each relative import is
named at its line, which a `bao-validate` directive naming `relative-imports` exempts. validate runs the check; it has
no command of its own.
"""

from __future__ import annotations

import re
from pathlib import Path

from bao_base.checks import Check
from bao_base.solidity_source import lines_matching, solidity_files
from bao_base.validate_directives import FOLDERS, CheckId

# An import of a path that starts with `./` or `../`.
_RELATIVE_IMPORT = re.compile(r'import\s.*"(?:\.\.|\.)/[^"]*"')


def check(root: Path) -> Check:
    """The check of each file in `src/`, `script/` and `test/` of the repository at `root`, with each relative import
    as a problem at its line."""
    files = [file for folder in FOLDERS for file in solidity_files(root, folder)]
    return Check(
        name="no import is relative",
        problems=lines_matching(root, files, _RELATIVE_IMPORT),
        id=CheckId.RELATIVE_IMPORTS,
    )
