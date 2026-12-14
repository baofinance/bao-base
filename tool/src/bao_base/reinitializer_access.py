"""reinitializer-access: a reinitializer carries an access check.

A deploy initializes a proxy in the transaction that creates it, so nobody else runs its initializer. OpenZeppelin's
`reinitializer(n)` marks a function that runs once more, later: at an upgrade, or when the owner completes a setup.
Unless the upgrade calls it in its own transaction, it is open from the moment it is installed, and it runs once for
whoever calls it first. So a reinitializer checks its caller.

`reinitializer-access`, run in a repository's root, reads every `.sol` file under `src/`. Each function whose header
has the `reinitializer` modifier and no access check is a problem of the check, named by file, line and name. An
access check is a modifier whose name starts with `only`: the convention of bao-base's ownership mixins, of Solady
and of OpenZeppelin (`onlyOwner`, `onlyRoles(...)`). Three of OpenZeppelin's modifiers start with `only` and check
something other than the caller, so they are no access check: `onlyDelegated`, `onlyInitializing`, `onlyProxy`.

A function's header is the text from `function` to the `{` that opens its body, or to the `;` that ends a declaration
with no body. Comments are removed before headers are read. A check made in the body (`_checkOwner()`) is not read:
the rule asks for the modifier, which a reader of the header sees. `script/`, `test/` and `deprecated/` are not read:
nothing there is deployed behind a proxy that users call.

`violations` decides; `check` gives the check that validate runs with its others, and `main` reports it alone.
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path

from bao_base import log
from bao_base.checks import Check, report
from bao_base.solidity_source import without_comments

# The folder whose contracts are read.
SOURCE_FOLDER = "src"

# The modifier that marks a function as a reinitializer.
REINITIALIZER = "reinitializer"

# Modifiers whose name starts with `only` and which check something other than the caller.
NOT_A_CALLER_CHECK = ("onlyDelegated", "onlyInitializing", "onlyProxy")

# A function's header: `function`, its name, and the text from its `(` to the `{` that opens its body or the `;`
# that ends a declaration with no body. A function type has no name, so it is not matched.
_FUNCTION_HEADER = re.compile(r"\bfunction\s+(\w+)\s*\(([^{;]*)[{;]")

# The reinitializer modifier, with the version it takes.
_REINITIALIZER = re.compile(rf"\b{REINITIALIZER}\s*\(")

# A modifier named as an access check is named: `only`, then a capital.
_ONLY_MODIFIER = re.compile(r"\bonly[A-Z]\w*")


@dataclass(frozen=True)
class Violation:
    """A reinitializer with no access check: `function`, declared at `line` of `file` (repository-relative)."""

    file: str
    line: int
    function: str


def violations(root: Path) -> list[Violation]:
    """Every reinitializer under `root`'s `src/` that has no access check, in the order they are found."""
    found = []
    for path in sorted((root / SOURCE_FOLDER).rglob("*.sol")):
        code = without_comments(path.read_text(encoding="utf-8"))
        for match in _FUNCTION_HEADER.finditer(code):
            header = match.group(2)
            if not _REINITIALIZER.search(header):
                continue
            if any(name not in NOT_A_CALLER_CHECK for name in _ONLY_MODIFIER.findall(header)):
                continue
            line = code.count("\n", 0, match.start()) + 1
            found.append(Violation(path.relative_to(root).as_posix(), line, match.group(1)))
    return found


def check(root: Path) -> Check:
    """The check that every reinitializer under `root`'s `src/` carries an access check, with each that does not as a
    problem."""
    return Check(
        name=f"every {REINITIALIZER} in {SOURCE_FOLDER}/ carries an access check",
        why=(
            f"a {REINITIALIZER} runs once, for whoever calls it first, and is open from the moment it is installed "
            "unless its upgrade calls it in the same transaction"
        ),
        cost=(
            "anyone can run it before the owner does, and set what it initializes; an access check is a modifier "
            f"whose name starts with `only`, other than {', '.join(NOT_A_CALLER_CHECK)}, which do not check the caller"
        ),
        problems=[
            f"{violation.file}:{violation.line}: {violation.function} is a {REINITIALIZER} with no access check"
            for violation in violations(root)
        ],
    )


@log.entry_point
def main(argv: list[str] | None = None) -> int:
    """Report the check of the repository the command is run in. `argv` is by default the command line's
    arguments."""
    argparse.ArgumentParser(
        prog="reinitializer-access", description="name each reinitializer in src/ that has no access check"
    ).parse_args(argv)
    report([check(Path.cwd())])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
