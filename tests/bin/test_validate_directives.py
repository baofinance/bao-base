"""Tests for validate's directives: a `//` comment that exempts its own line, or the next, from the checks it names.

`exempt` is asserted as a value: on checks built here, whose problems are at lines of files written to a repository in
a temporary folder. The directives' own check is the last of the checks `exempt` returns.
"""

import logging
from pathlib import Path

from bao_base import BAO_BASE
from bao_base.checks import Check, Location, Problem
from bao_base.validate_directives import EXEMPTABLE, CheckId, exempt


def source(*lines: str) -> str:
    """A Solidity file whose line 5 is the first of `lines`."""
    return "\n".join(["// SPDX-License-Identifier: MIT", "pragma solidity 0.8.30;", "", "// the lines", *lines, ""])


def repository(root: Path, files: dict[str, str]) -> Path:
    """`root`, holding each of `files` (repository-relative path to text)."""
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


def at(line: int, text: str = "a problem") -> Problem:
    """A problem at `line` of `src/A.sol`."""
    return Problem(Location("src/A.sol", line), text)


def check(check_id: CheckId, *problems: str | Problem) -> Check:
    """The check `check_id`, whose problems are `problems`."""
    return Check(f"the check {check_id}", problems=list(problems), id=check_id)


def run(root: Path, lines: list[str], *checks: Check) -> tuple[list[Check], Check]:
    """The checks `exempt` returns for `checks`, in a repository whose `src/A.sol` holds `lines` from line 5, and the
    directives' own check."""
    found = exempt(list(checks), repository(root, {"src/A.sol": source(*lines)}))
    return found[:-1], found[-1]


def locations(check: Check) -> list[Location | None]:
    """The location of each of `check`'s problems, None for one that has none."""
    return [problem.location if isinstance(problem, Problem) else None for problem in check.problems]


# ── a directive exempts the line it names, from the checks it names ────────────────────────────────


def test_a_next_line_directive_exempts_the_problem_on_the_next_line(tmp_path):
    # the line after the directive is exempt, and no other
    lines = [
        "// bao-validate-disable-next-line naming the file predates the convention",
        "contract B {}",
        "contract C {}",
    ]

    (naming,), directives = run(tmp_path, lines, check(CheckId.NAMING, at(6), at(7)))

    assert naming.problems == [at(7)]
    assert directives.problems == []


def test_a_same_line_directive_exempts_the_problem_on_its_line(tmp_path):
    # a directive at the end of a line exempts that line
    lines = ["contract B {} // bao-validate-disable-line naming the file predates the convention"]

    (naming,), directives = run(tmp_path, lines, check(CheckId.NAMING, at(5)))

    assert naming.problems == []
    assert directives.problems == []


def test_a_directive_exempts_only_the_checks_it_names(tmp_path):
    # another check's problem on the line stays
    lines = ["// bao-validate-disable-next-line naming the file predates the convention", "contract B {}"]

    (naming, pragma), directives = run(
        tmp_path, lines, check(CheckId.NAMING, at(6)), check(CheckId.PINNED_PRAGMA, at(6))
    )

    assert naming.problems == []
    assert pragma.problems == [at(6)]
    assert directives.problems == []


def test_a_directive_names_several_checks_by_commas(tmp_path):
    # each check a directive names is exempted on its line
    lines = ["// bao-validate-disable-next-line naming,pinned-pragma the file predates both", "contract B {}"]

    (naming, pragma), directives = run(
        tmp_path, lines, check(CheckId.NAMING, at(6)), check(CheckId.PINNED_PRAGMA, at(6))
    )

    assert naming.problems == []
    assert pragma.problems == []
    assert directives.problems == []


def test_an_exemption_is_logged_with_its_reason(tmp_path, caplog):
    # the run says which problem a directive exempted, and why
    caplog.set_level(logging.INFO)
    lines = ["// bao-validate-disable-next-line naming the file predates the convention", "contract B {}"]

    run(tmp_path, lines, check(CheckId.NAMING, at(6)))

    assert any(
        "src/A.sol:6" in message and "naming" in message and "the file predates the convention" in message
        for message in caplog.messages
    ), caplog.messages


# ── a directive that cannot be read as written is a problem, and exempts nothing ───────────────────


def test_a_directive_without_a_reason_is_a_problem(tmp_path):
    # the reason is the one record of why a line is exempt
    lines = ["// bao-validate-disable-next-line naming", "contract B {}"]

    (naming,), directives = run(tmp_path, lines, check(CheckId.NAMING, at(6)))

    assert naming.problems == [at(6)]
    assert directives.problems == [at(5, "the directive gives no reason for exempting a line from naming")]


def test_a_misspelled_directive_is_a_problem(tmp_path):
    # a comment that starts as a directive and is not one is named, not passed over
    lines = ["// bao-validate-disable-next naming the file predates the convention", "contract B {}"]

    (naming,), directives = run(tmp_path, lines, check(CheckId.NAMING, at(6)))

    assert naming.problems == [at(6)]
    assert locations(directives) == [Location("src/A.sol", 5)], directives.problems
    assert "`bao-validate-disable-next` is not a directive" in str(directives.problems[0]), directives.problems


def test_a_directive_naming_no_check_is_a_problem(tmp_path):
    # a directive with its form alone exempts nothing, and says what it lacks
    lines = ["// bao-validate-disable-next-line", "contract B {}"]

    (naming,), directives = run(tmp_path, lines, check(CheckId.NAMING, at(6)))

    assert naming.problems == [at(6)]
    assert locations(directives) == [Location("src/A.sol", 5)], directives.problems
    assert "the directive names no check" in str(directives.problems[0]), directives.problems


def test_a_directive_naming_an_unknown_check_is_a_problem(tmp_path):
    # the id is named, with the ids a directive can name
    lines = ["// bao-validate-disable-next-line nameing the file predates the convention", "contract B {}"]

    (naming,), directives = run(tmp_path, lines, check(CheckId.NAMING, at(6)))

    assert naming.problems == [at(6)]
    assert locations(directives) == [Location("src/A.sol", 5)], directives.problems
    text = str(directives.problems[0])
    assert "`nameing` is not a check a directive exempts" in text, text
    assert all(check_id in text for check_id in EXEMPTABLE), text
    assert CheckId.STORAGE_SUCCESSOR not in text, text


def test_a_directive_naming_a_check_that_takes_no_directive_is_a_problem(tmp_path):
    # a storage check takes no directive: its remedy is the code, or its own tag
    lines = ["// bao-validate-disable-next-line storage-successor the layout is checked by hand", "contract B {}"]

    _, directives = run(tmp_path, lines, check(CheckId.NAMING))

    assert locations(directives) == [Location("src/A.sol", 5)], directives.problems
    assert "`storage-successor` is not a check a directive exempts" in str(directives.problems[0])


def test_a_directive_that_exempts_nothing_is_a_problem(tmp_path):
    # a directive with no problem on its line, of a check that ran, would hide the next one written there
    lines = [
        "// bao-validate-disable-next-line naming the file predates the convention",
        "contract B {}",
        "contract C {}",
    ]

    (naming,), directives = run(tmp_path, lines, check(CheckId.NAMING, at(7)))

    assert naming.problems == [at(7)]
    assert directives.problems == [at(5, "the directive exempts no problem of naming on line 6")]


def test_a_directive_for_a_check_that_did_not_run_is_not_judged(tmp_path):
    # a check run alone judges only its own directives
    lines = ["// bao-validate-disable-next-line pinned-pragma the file predates the convention", "contract B {}"]

    _, directives = run(tmp_path, lines, check(CheckId.NAMING))

    assert directives.problems == []


# ── only a `//` comment is a directive ──────────────────────────────────────────────────────────────


def test_a_directive_in_a_string_or_a_block_comment_is_not_read(tmp_path):
    # the text of a directive inside a string or a /* */ comment is no `//` comment
    lines = [
        'string constant S = "// bao-validate-disable-line naming the file predates the convention";',
        "/* bao-validate-disable-next-line naming the file predates the convention */",
        "contract C {}",
    ]

    (naming,), directives = run(tmp_path, lines, check(CheckId.NAMING, at(5), at(7)))

    assert naming.problems == [at(5), at(7)]
    assert directives.problems == []


def test_a_directive_in_natspec_is_not_read(tmp_path):
    # a `///` comment is NatSpec, the documentation of the declaration after it
    lines = ["/// bao-validate-disable-next-line naming the file predates the convention", "contract B {}"]

    (naming,), directives = run(tmp_path, lines, check(CheckId.NAMING, at(6)))

    assert naming.problems == [at(6)]
    assert directives.problems == []


def test_a_problem_with_no_location_is_never_exempted(tmp_path):
    # a problem that names no line of source is no line a directive can name
    lines = ["// bao-validate-disable-next-line naming the file predates the convention", "contract B {}"]

    (naming,), _ = run(tmp_path, lines, check(CheckId.NAMING, "src/A.sol:6: a problem written as text"))

    assert naming.problems == ["src/A.sol:6: a problem written as text"]


# ── each check's id names its module and its explanation ────────────────────────────────────────────


def test_each_check_id_names_its_module():
    # a check is made by the module of its id's name, in bao_base's package, or by the script of that name in bin/
    unmade = [
        check_id
        for check_id in CheckId
        if not (BAO_BASE / "tool" / "src" / "bao_base" / f"{check_id.replace('-', '_')}.py").is_file()
        and not (BAO_BASE / "bin" / f"{check_id}.js").is_file()
    ]

    assert unmade == []


def test_each_check_id_has_its_explanation_and_no_file_is_left_over():
    # a problem links the file of its check's id, and a file that no check links is never read
    explanations = sorted(path.name for path in (BAO_BASE / "doc" / "checks").iterdir())

    assert explanations == sorted(f"{check_id}.md" for check_id in CheckId)
