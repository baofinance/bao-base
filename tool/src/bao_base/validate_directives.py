"""validate_directives: a comment in a Solidity file that exempts its own line, or the next, from checks of validate.

A directive is a `//` comment, as slither's `// slither-disable-next-line <detector>` and solhint's
`// solhint-disable-next-line <rule>` are:

    // bao-validate-disable-next-line <check>[,<check>...] <reason>
    // bao-validate-disable-line <check>[,<check>...] <reason>

The first exempts the line after it, the second its own line, from each check it names by its id, one of `EXEMPTABLE`.
The reason is required: it is the one record of why the line is exempt. The checks of storage take no directive: their
remedy is the code, or the tag that documents its change. Nor does the directives' own check. A `///` comment is
NatSpec, and a directive's text inside a string or a `/* */` comment begins no `//` comment: neither is read. The `.sol`
files under `FOLDERS` are read.

`exempt` takes the checks a run made and returns them, each problem a directive exempts removed and the exemption
logged with its reason, followed by a check of the directives themselves. A comment that begins as a directive and is
not one, a directive that names no check, one with no reason, and one that names an id not in `EXEMPTABLE` are each a
problem, and exempt nothing. So is a directive that exempts no problem of a check it names, where that check ran. A
directive for a check that did not run is not judged, so a check run alone judges only its own.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from bao_base.checks import Check, Location, Problem
from bao_base.solidity_source import line_comments

LOGGER = logging.getLogger(__name__)

# The two forms of a directive.
DISABLE_NEXT_LINE = "bao-validate-disable-next-line"
DISABLE_LINE = "bao-validate-disable-line"

# A comment that begins so is read as a directive: a form misspelled is named, not passed over.
_PREFIX = "bao-validate-"

# The folders whose `.sol` files are read: every folder a check of validate reads.
FOLDERS = ("src", "script", "test")


class CheckId(StrEnum):
    """The id of each check validate runs, its `Check.id`: the name of the module that makes it, and of the file that
    explains it."""

    PINNED_PRAGMA = "pinned-pragma"
    UPGRADES_CORE = "upgrades-core"
    STORAGE_SUCCESSOR = "storage-successor"
    UPGRADE_REFERENCES = "upgrade-references"
    ROOT_STORAGE = "root-storage"
    CONSTRUCTOR_WRITES = "constructor-writes"
    NAMING = "naming"
    BARE_IMPORTS = "bare-imports"
    RELATIVE_IMPORTS = "relative-imports"
    IMPORT_DIRECTION = "import-direction"
    TEST_SETENV = "test-setenv"
    BROADCAST_SCOPE = "broadcast-scope"
    REINITIALIZER_ACCESS = "reinitializer-access"
    ROLE_BITS = "role-bits"
    SUPPORTS_INTERFACE = "supports-interface"
    VALIDATE_DIRECTIVES = "validate-directives"


# The ids a directive may name: every check but those of storage and the directives' own.
EXEMPTABLE = tuple(
    check_id
    for check_id in CheckId
    if check_id
    not in (
        CheckId.UPGRADES_CORE,
        CheckId.STORAGE_SUCCESSOR,
        CheckId.UPGRADE_REFERENCES,
        CheckId.VALIDATE_DIRECTIVES,
    )
)


@dataclass(frozen=True)
class Directive:
    """A directive written at `location`, which exempts line `target` of its file from each of `checks`, for
    `reason`."""

    location: Location
    target: int
    checks: tuple[str, ...]
    reason: str


def read(root: Path) -> tuple[list[Directive], list[Problem]]:
    """The directives in the `.sol` files under `root`'s `FOLDERS`, and a problem for each comment that begins as one
    and cannot be read as one. Such a comment is no directive: it exempts nothing."""
    directives = []
    problems = []
    for folder in FOLDERS:
        base = root / folder
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.sol")):
            file = path.relative_to(root).as_posix()
            for line, comment in line_comments(path.read_text(encoding="utf-8")):
                text = comment.strip()
                if not text.startswith(_PREFIX):
                    continue
                location = Location(file, line)
                form, *parts = text.split(maxsplit=2)
                if form not in (DISABLE_NEXT_LINE, DISABLE_LINE):
                    problems.append(
                        Problem(
                            location,
                            f"`{form}` is not a directive: a directive begins `{DISABLE_NEXT_LINE}` or `{DISABLE_LINE}`",
                        )
                    )
                    continue
                if not parts:
                    problems.append(
                        Problem(
                            location, f"the directive names no check: write `// {form} <check>[,<check>...] <reason>`"
                        )
                    )
                    continue
                names = parts[0]
                unknown = [name for name in names.split(",") if name not in EXEMPTABLE]
                problems.extend(
                    Problem(location, f"`{name}` is not a check a directive exempts: those are {', '.join(EXEMPTABLE)}")
                    for name in unknown
                )
                if len(parts) < 2:
                    problems.append(
                        Problem(location, f"the directive gives no reason for exempting a line from {names}")
                    )
                if unknown or len(parts) < 2:
                    continue
                target = line + 1 if form == DISABLE_NEXT_LINE else line
                directives.append(Directive(location, target, tuple(names.split(",")), parts[1]))
    return directives, problems


def exempt(checks: list[Check], root: Path) -> list[Check]:
    """`checks`, each without the problems a directive in `root` exempts, followed by the check of the directives."""
    directives, problems = read(root)
    at_target: dict[Location, list[Directive]] = {}
    for directive in directives:
        at_target.setdefault(Location(directive.location.file, directive.target), []).append(directive)

    used: set[tuple[Directive, str]] = set()
    exempted = []
    for check in checks:
        check_id = check.id
        if check_id is None:
            exempted.append(check)
            continue
        kept: list[str | Problem] = []
        for problem in check.problems:
            exempting = None
            if isinstance(problem, Problem):
                exempting = next(
                    (directive for directive in at_target.get(problem.location, []) if check_id in directive.checks),
                    None,
                )
                if exempting is not None:
                    used.add((exempting, check_id))
                    LOGGER.info(
                        f"{problem.location}: exempted from {check_id} by the directive at line "
                        f"{exempting.location.line}: {exempting.reason}"
                    )
            if exempting is None:
                kept.append(problem)
        exempted.append(check._replace(problems=kept))

    ran = {check.id for check in checks}
    problems.extend(
        Problem(directive.location, f"the directive exempts no problem of {name} on line {directive.target}")
        for directive in directives
        for name in directive.checks
        if name in ran and (directive, name) not in used
    )
    return [
        *exempted,
        Check(
            name="each bao-validate directive can be read, and exempts a problem of each check it names",
            problems=sorted(problems),
            id=CheckId.VALIDATE_DIRECTIVES,
        ),
    ]
