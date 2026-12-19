"""import-direction: imports run one way. `test/` imports `script/` and `src/`, and `script/` imports `src/`.

`script/` is to `test/` what `src/` is: it holds the deploy code and the code that checks a deploy, and the tests in
`test/` import both. So nothing in `src/` or `script/` imports from a `test/` folder, its own repository's or another's
(bao-base's `.claude/rules/solidity.md`). An import from `test/` would make deploy code depend on code that tests
are free to change, and would compile test code into every repository that builds the deploy code.

`import-direction`, run in a repository's root, reads every `.sol` file under `src/` and `script/` and resolves each
import as the compiler does: an import starting with `./` or `../` from the importing file's folder; otherwise by the
remapping with the longest prefix it starts with, from `forge remappings`; otherwise from the root. An import whose path
has a folder named `test` is a problem of the check, named by file, line, the import as written and the path it
resolves to, and the command fails. `deprecated/` is not read: forge builds nothing there.

Comments are removed before imports are read, so an import in a comment is not one. A remapping limited to a context
(`context:prefix=target`) stops the run, naming it: none of bao-base's repositories has one.

A `bao-validate` directive naming `import-direction` exempts an import's line.

`parse_remappings` and `violations` decide without running anything; `check` runs `forge remappings`, and validate
runs it with its other checks. `main` reports it alone, with the directives read.
"""

from __future__ import annotations

import argparse
import posixpath
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from bao_base import log
from bao_base.checks import Check, Location, Problem, report
from bao_base.solidity_source import without_comments
from bao_base.validate_directives import CheckId, exempt

# The folders whose imports are read, in the order they are reported.
IMPORTING_FOLDERS = ("src", "script")

# A folder of this name holds tests.
TEST_FOLDER = "test"

# An import statement, at the start of a line or after another statement, and the path it names (its one string
# literal). It may span lines.
_IMPORT = re.compile(r"(?:^|(?<=[;}]))[ \t]*(import)\b[^;]*?[\"']([^\"']+)[\"'][^;]*;", re.MULTILINE)


@dataclass(frozen=True)
class Remapping:
    """An import path starting with `prefix` is read from `target`, with the rest of the path appended."""

    prefix: str
    target: str


@dataclass(frozen=True)
class Violation:
    """An import into a test folder: `file` (repository-relative) imports `imported` at `line`, which is `resolved`."""

    file: str
    line: int
    imported: str
    resolved: str


def parse_remappings(text: str) -> list[Remapping]:
    """The remappings `forge remappings` printed, one `prefix=target` a line. Refuses a context remapping."""
    remappings = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        prefix, separator, target = line.partition("=")
        if not separator:
            raise log.Failure(f"not a remapping: {line}")
        if ":" in prefix:
            raise log.Failure(f"a remapping limited to a context, which import-direction does not read: {line}")
        remappings.append(Remapping(prefix, target))
    return remappings


def _imports(source: str) -> list[tuple[int, str]]:
    """(line of its `import`, path as written) for each import statement in `source`."""
    code = without_comments(source)
    return [(code.count("\n", 0, match.start(1)) + 1, match.group(2)) for match in _IMPORT.finditer(code)]


def _resolve(importer: str, imported: str, remappings: list[Remapping]) -> str:
    """The repository-relative path that `imported`, written in the file `importer`, is read from."""
    if imported.startswith(("./", "../")):
        return posixpath.normpath(posixpath.join(posixpath.dirname(importer), imported))
    matches = [remapping for remapping in remappings if imported.startswith(remapping.prefix)]
    if not matches:
        return posixpath.normpath(imported)
    remapping = max(matches, key=lambda candidate: len(candidate.prefix))
    return posixpath.normpath(remapping.target + imported[len(remapping.prefix) :])


def violations(root: Path, remappings: list[Remapping]) -> list[Violation]:
    """Every import from a file under `root`'s `src/` or `script/` into a test folder, in the order they are found."""
    found = []
    for folder in IMPORTING_FOLDERS:
        for path in sorted((root / folder).rglob("*.sol")):
            importer = path.relative_to(root).as_posix()
            for line, imported in _imports(path.read_text(encoding="utf-8")):
                resolved = _resolve(importer, imported, remappings)
                if TEST_FOLDER in PurePosixPath(resolved).parts:
                    found.append(Violation(importer, line, imported, resolved))
    return found


def check(root: Path) -> Check:
    """The check that no file under `src/` or `script/` of the repository at `root` imports from a test folder, with
    each import that does as a problem. It runs `forge remappings` in `root`; a forge that fails stops the run."""
    done = subprocess.run(["forge", "remappings"], cwd=root, capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise log.Failure("\n".join([f"forge remappings exited {done.returncode}", *done.stderr.splitlines()]))
    return Check(
        name=f"src/ and script/ import nothing from a {TEST_FOLDER}/ folder",
        problems=[
            Problem(
                Location(violation.file, violation.line),
                f'imports "{violation.imported}", which is {violation.resolved}, in a {TEST_FOLDER}/ folder',
            )
            for violation in violations(root, parse_remappings(done.stdout))
        ],
        id=CheckId.IMPORT_DIRECTION,
    )


@log.entry_point
def main(argv: list[str] | None = None) -> int:
    """Report the check of the repository the command is run in, with its directives read. `argv` is by default the
    command line's arguments."""
    argparse.ArgumentParser(
        prog="import-direction", description="name each import from src/ or script/ into a test/ folder"
    ).parse_args(argv)
    report(exempt([check(Path.cwd())], Path.cwd()))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
