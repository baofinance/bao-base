"""checks renders a check, and decides how much of it a reader is made to read.

The report is the product here - `yarn doctor` is read far more often than it is changed - so what is
asserted is what reaches the terminal, captured through rich rather than reasoned about. Every case
below is something that was wrong when it was read beside `yarn verify-audit`, whose whole advantage
was that it had no passing half.

Every tool's checks render through here, in the theme every tool's output shares.
"""

from __future__ import annotations

import io
import json
import tomllib

import json5
import pytest
from rich.color import ColorSystem
from rich.console import Console

from bao_base import BAO_BASE, log
from bao_base.checks import THEME, Check, Location, Problem, report, unreadable

PASSING = Check("a passing check", "why it is here", "what ignoring it costs", [])
FAILING = Check("a failing check", "why it is here", "what ignoring it costs", ["something: is wrong"])


def printed(checks: list[Check], capsys, verbose: bool = False) -> str:
    """What reaches the terminal. `report` raises a Failure when anything fired, which its tool's entry
    point turns into exit status 1, so it is caught here and the output returned."""
    with pytest.raises(log.Failure) if any(check.problems for check in checks) else _nothing():
        report(checks, verbose=verbose)
    return capsys.readouterr().out


class _nothing:
    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


def test_a_passing_check_is_one_line(capsys):
    # The rationale is written for a reader who has not met the check before, and that reader exists
    # on the first run. By the tenth it is prose to scroll past to reach the thing that fired.
    found = printed([PASSING], capsys)

    assert "a passing check" in found
    assert "why it is here" not in found, found


def test_verbose_says_what_every_check_is_for(capsys):
    # The first reader's flag, and exactly what this printed unconditionally before.
    found = printed([PASSING], capsys, verbose=True)

    assert "why it is here" in found, found


def test_a_failing_check_states_its_reason_without_being_asked(capsys):
    # A reader who does not know what a check is FOR cannot judge whether its failure is urgent or
    # cosmetic, so the one that fired carries its reason whatever the flag says.
    found = printed([FAILING], capsys)

    assert "why it is here" in found and "what ignoring it costs" in found, found
    assert "something: is wrong" in found


def test_the_reason_and_the_cost_are_one_sentence(capsys):
    # Both are written lowercase, to be read as one continuous explanation. Joining them with ". "
    # produced "…why it is here. what ignoring it costs" on every failing check there has ever been,
    # and only a failure ever showed it.
    found = printed([FAILING], capsys)

    assert "why it is here; what ignoring it costs" in found, found


def test_a_run_with_nothing_wrong_does_not_exit_non_zero(capsys):
    report([PASSING])  # no Failure to catch


def test_a_failing_check_raises_a_failure_naming_how_many_failed(capsys):
    # The caller is a command whose exit status IS its result, so this is raised here rather than
    # returned as a flag a caller could forget to re-raise; its entry point exits 1.
    with pytest.raises(log.Failure, match="^1 of 2 checks failed$"):
        report([PASSING, FAILING])


def test_a_located_problem_starts_with_its_file_and_line(monkeypatch, capsys):
    # `<file>:<line>: <text>`, the GNU form of an error message, which VS Code's terminal reads as a link to the line
    monkeypatch.setenv("COLUMNS", "1000")
    problem = Problem(Location("src/Token.sol", 6), "initializeFees is a reinitializer with no access check")

    found = printed([Check("a failing check", "why it is here", "what ignoring it costs", [problem])], capsys)

    assert "    * src/Token.sol:6: initializeFees is a reinitializer with no access check" in found.splitlines(), found


def test_a_location_is_never_split_across_lines(monkeypatch, capsys):
    # a location split over two lines is no link: the path holds hyphens, and is longer than the console is wide
    monkeypatch.setenv("COLUMNS", "40")
    location = Location("script/verify/upgrade-to-v4/UpgradeToV4Checks.sol", 12)

    found = printed([Check("a failing check", "why", "cost", [Problem(location, "a problem")])], capsys)

    assert any(f"{location}:" in line for line in found.splitlines()), found


def test_a_problem_with_no_location_prints_as_its_text(monkeypatch, capsys):
    # doctor's problems name no line of source, and print as they always have
    monkeypatch.setenv("COLUMNS", "1000")

    found = printed([FAILING], capsys)

    assert "    * something: is wrong" in found.splitlines(), found


@pytest.mark.parametrize(
    "parse, language, text, expected",
    [
        (
            json.loads,
            "JSON",
            '{\n  "a" 1\n}\n',
            "a.file:2: not valid JSON: Expecting ':' delimiter: line 2 column 7 (char 8)",
        ),
        (json5.loads, "JSON5", '{\n  "a" 1\n}\n', 'a.file:2: not valid JSON5: Unexpected "1" at column 7'),
        (
            tomllib.loads,
            "TOML",
            "a = 1\nb = [1 2]\n",
            "a.file:2: not valid TOML: Unclosed array (at line 2, column 8)",
        ),
    ],
    ids=["json", "json5", "tomllib"],
)
def test_a_file_its_parser_refuses_is_a_problem_at_the_line_the_parser_stopped_at(parse, language, text, expected):
    # the error is the parser's own, so a release of a parser that words its line another way fails here
    with pytest.raises(ValueError) as refused:
        parse(text)

    assert str(unreadable("a.file", language, refused.value)) == expected


@pytest.mark.parametrize(
    "parse, language, text, expected",
    [
        (json5.loads, "JSON5", "", "a.file: not valid JSON5: Empty strings are not legal JSON5"),
        (tomllib.loads, "TOML", "a = [\n", "a.file: not valid TOML: Invalid value (at end of document)"),
    ],
    ids=["an empty file, json5", "a file read to its end, tomllib"],
)
def test_a_file_its_parser_refuses_at_no_line_is_named_alone(parse, language, text, expected):
    # the parser gives no line, so none is claimed
    with pytest.raises(ValueError) as refused:
        parse(text)

    assert unreadable("a.file", language, refused.value) == expected


def test_a_problem_links_its_checks_explanation(monkeypatch, capsys):
    # each problem's first line ends with the path to the file that explains its check, relative to the folder the
    # command runs in, as a location is, so VS Code's terminal opens either: the check prints no prose of its own
    monkeypatch.setenv("COLUMNS", "1000")
    monkeypatch.chdir(BAO_BASE.parent)
    see = f", see {BAO_BASE.name}/doc/checks/naming.md"
    problems = [Problem(Location("src/A.sol", 6), "a problem"), "a problem with no line\n  its detail"]

    found = printed([Check("a failing check", problems=problems, id="naming")], capsys).splitlines()

    assert found[1:] == [
        f"    * src/A.sol:6: a problem{see}",
        f"    * a problem with no line{see}",
        "      - its detail",
    ]


class Terminal(io.StringIO):
    """A stream that says it is a terminal."""

    def isatty(self) -> bool:
        return True


@pytest.fixture
def colour_terminal(monkeypatch):
    """The environment of a terminal that shows colour, whatever the one the tests run in."""
    monkeypatch.setenv("TERM", "xterm")
    for name in ("NO_COLOR", "FORCE_COLOR", "COLORTERM"):
        monkeypatch.delenv(name, raising=False)


def test_a_check_shows_the_themes_marks_and_styles(colour_terminal, monkeypatch, capsys):
    # Every tool's checks look alike: a pass carries the palette's passed mark in its passed style, a
    # failure its failed ones.
    monkeypatch.setenv("FORCE_COLOR", "1")

    lines = printed([PASSING, FAILING], capsys).splitlines()

    assert lines[0] == THEME.styles["passed"].render(
        f"{log.PASSED_MARK} a passing check", color_system=ColorSystem.STANDARD
    ), lines
    assert lines[1] == THEME.styles["failed"].render(
        f"{log.FAILED_MARK} a failing check", color_system=ColorSystem.STANDARD
    ), lines


@pytest.mark.parametrize(
    "stream, no_colour, coloured",
    [(Terminal, False, True), (io.StringIO, False, False), (Terminal, True, False)],
    ids=["a terminal", "not a terminal", "NO_COLOR set"],
)
def test_a_result_is_coloured_only_on_a_terminal_and_never_with_NO_COLOR(
    colour_terminal, monkeypatch, stream, no_colour, coloured
):
    # A result follows the rule the log formatter follows for a message.
    if no_colour:
        monkeypatch.setenv("NO_COLOR", "1")
    shown = stream()

    Console(file=shown, theme=THEME).print("a result", style="passed")

    assert ("\x1b[" in shown.getvalue()) is coloured, shown.getvalue()
