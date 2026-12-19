"""The check framework, shared by the two entrypoints that run checks.

`doctor` is developer-facing and runs every check. `workflow_copy` reports just its own
when run directly, which is how the test-foundry action reaches it — through `run`, so a CI workflow
needs no yarn, no node and no package.json script.

Both render through here rather than each printing its own way, so a check reads identically wherever
it fired — the same mark, the same wrapping, the same order of reasons. A second renderer would drift
from this one the first time either was touched.

`THEME` is the palette of `bao_base.log` as rich reads it. A check, and any other result a tool prints in
colour, prints through a rich Console on it, with the palette's marks.
"""

from __future__ import annotations

import textwrap
from collections.abc import Sequence
from typing import NamedTuple

from rich.console import Console
from rich.theme import Theme

from bao_base import log

THEME = Theme(log.STYLES)


class Location(NamedTuple):
    """A line of a source file: `file`, relative to the repository's root, and the line's number, counted from 1."""

    file: str
    line: int

    def __str__(self) -> str:
        return f"{self.file}:{self.line}"


class Problem(NamedTuple):
    """A problem found at `location`, printed `<file>:<line>: <text>`: the GNU form of an error message, which VS Code's
    terminal reads as a link to the line."""

    location: Location
    text: str

    def __str__(self) -> str:
        return f"{self.location}: {self.text}"


class Check(NamedTuple):
    """One check, ready to render. `why` states what it is for and `cost` what leaving it unfixed
    costs; both are read on the failing path, and `--verbose` puts `why` back on every check.

    Both are written as sentences that begin lowercase and are joined with a semicolon rather than a
    full stop, because neither is a sentence a reader meets on its own - `why` opens the explanation
    and `cost` continues it. Joining them with ". " read as "…is not a fault. so a disagreement
    means…" for as long as there have been costs, which only a failing check ever showed.

    Each of `problems` is a `Problem`, at the line of source it was found on, or text where there is no
    such line. `directive_id` is the id a `bao-validate` directive names to exempt a line from the
    check (`validate_directives`); None for a check no directive exempts."""

    name: str
    why: str
    cost: str
    problems: Sequence[str | Problem]
    directive_id: str | None = None


def stale_ignore_entry(check: str, file: str, reason: str) -> str:
    """The problem of a `.validate-ignore` entry that exempts `file` from `check`, which it passes: `reason` says how it
    passes."""
    return f'stale .validate-ignore entry: {check} "{file}" — {reason}, remove from .validate-ignore'


def wrap(text: str, indent: str, width: int, marker: str = "") -> list[str]:
    """One line of `text` wrapped to `width` under `indent`, ready to print.

    `width` is the console's own width: wrap wider than that and the terminal wraps the result at the
    true edge, dropping the indent from every continuation line and leaving the output ragged. Any
    leading whitespace `text` already carries is preserved and added to `indent`, so a problem block's
    own structure survives.

    No word is broken: not at a hyphen, and not where it is longer than the line, which it then runs
    past. A location, `<file>:<line>`, is one word, and only whole is it a link to its line.

    `marker` is a list bullet ("* ", "- ") placed once, on the first line; continuations align past
    it rather than stepping in further. Separating items by bullet rather than by blank line keeps
    each one visibly distinct without the vertical gaps, and a continuation that aligned under the
    bullet — or indented past it — would read as a nested item instead of the same one. An empty
    line stays empty."""
    own_indent = " " * (len(text) - len(text.lstrip()))
    prefix = indent + own_indent
    body = text.strip()
    if not body:
        return [""]
    return textwrap.wrap(
        body,
        width=max(width, len(prefix) + len(marker) + 20),
        initial_indent=prefix + marker,
        subsequent_indent=prefix + " " * len(marker),
        break_long_words=False,
        break_on_hyphens=False,
    )


def report(checks: list[Check], verbose: bool = False) -> None:
    """Print every check in the order given, then raise a Failure naming how many fired, if any did.

    A passing check is one line by default. The rationale is written for a reader who has not met the
    check before, and that reader exists on the first run; by the tenth it is eight paragraphs of
    prose to scroll past to reach the one thing that fired. `--verbose` is that reader's flag, and
    prints `why` for every check - which is what this did unconditionally until it was measured
    against a real run beside `verify-audit`, whose whole advantage was having no passing half.

    Raising from here rather than returning a flag is deliberate: every caller is a command whose
    exit status IS its result, and a caller that forgot to re-raise would report a clean run while
    printing failures. The command's entry point reports the Failure and exits 1."""
    console = Console(theme=THEME)

    failed = 0
    for check in checks:
        mark, style = (log.FAILED_MARK, "failed") if check.problems else (log.PASSED_MARK, "passed")
        console.print(f"{mark} {check.name}", style=style, markup=False)
        # Semicolon, not a full stop: `cost` continues `why`'s sentence and is written to.
        prose = f"{check.why}; {check.cost}" if check.problems else check.why if verbose else ""
        # Soft wrap: `wrap` has wrapped each line already, and rich would fold a word it let run past
        # the edge, a location among them.
        for line in wrap(prose, indent="    ", width=console.width) if prose else []:
            console.print(line, style=f"{style}.detail", markup=False, soft_wrap=True)
        if not check.problems:
            continue
        failed += 1
        # Bulleted rather than blank-line separated: each problem stays visibly distinct without the
        # vertical gaps, and a block's own indentation still carries its structure. `*` opens a
        # problem, `-` its details, so depth is readable at a glance rather than counted in spaces.
        for block in check.problems:
            for line in str(block).splitlines():
                marker = "* " if line == line.lstrip() else "- "
                for wrapped in wrap(line, indent="    ", width=console.width, marker=marker):
                    console.print(wrapped, style="failed.detail", markup=False, soft_wrap=True)

    if failed:
        raise log.Failure(f"{failed} of {len(checks)} checks failed")
