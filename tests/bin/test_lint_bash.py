"""lint-bash: the files it finds, what each mode runs on them, and what fails a run.

lint-bash takes a mode (`--lint`, `--check`, the default, or `--write`), flags it passes to the tool the mode
runs, and paths. A folder is searched for bash files, by extension and by the shebang on a file's first line; a
named file is checked whatever its name; no path searches the conventional source folders. `.lint-bash-ignore`
names files left unchecked. `--lint` runs shellcheck and bao-base's command-substitution check; `--check` and
`--write` run shfmt. Both tools are the versions bao-base's environment pins.

Each test runs lint-bash through `./run` on files written for it, with the real shellcheck and shfmt. A test that puts
a tool of its own first on PATH runs lint-bash's entry point instead: uv puts bao-base's environment, which holds the
pinned tools, before the PATH it is given.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from bao_base import BAO_BASE, lint_bash, log

RUN = BAO_BASE / "run"
# lint-bash's entry point, in the folder of the environment's commands
ENTRY_POINT = Path(sys.executable).parent / "bao-lint-bash"

BASH = "#!/usr/bin/env bash\n"
# a command substitution whose exit status nothing checks, and what the command-substitution check says of it
SUBSTITUTION = 'echo "today $(date)"\n'
FINDING = "Command substitution used as argument without error checking"


def run_lint_bash(cwd, *arguments, env=None, command=(str(RUN), "lint-bash")):
    """Run lint-bash with these arguments in `cwd`, started by `command`; return its exit status and combined output."""
    done = subprocess.run(
        [*command, *map(str, arguments)],
        cwd=cwd,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=120,
        env={
            **os.environ,
            # lint-bash's own lines are logged at the default verbosity; a quiet run of the suite exports a lower one
            "BAO_BASE_VERBOSITY": "0",
            **(env or {}),
        },
    )
    return done.returncode, done.stdout + done.stderr


def lint(tmp_path, body):
    """Run `--lint` over a folder holding one bash script with this body; return the combined output."""
    (tmp_path / "subject.sh").write_text(BASH + body)
    return run_lint_bash(tmp_path, "--lint", ".")[1]


# --- the command-substitution check ---------------------------------------------------------------------------
# It finds command substitutions by looking for `$(`, which also matches the `$((` that opens an arithmetic
# expansion. Arithmetic contains no command and so has no exit status to check: reporting it asks the author to
# put a `disable=command-substitution` comment on correct code, and every comment added for a false positive makes
# the real findings harder to pick out.


def test_arithmetic_expansion_is_not_reported(tmp_path):
    assert FINDING not in lint(tmp_path, 'index=1\necho "step $((index + 1))"\n')


def test_command_substitution_is_still_reported(tmp_path):
    # the control: without it, a check that reports nothing at all would pass the test above
    assert FINDING in lint(tmp_path, SUBSTITUTION)


@pytest.mark.parametrize(
    "body",
    [
        'today=$(date)\necho "${today}"\n',
        'echo "today $(date)" || exit 1\n',
        'report() {\n  echo "today $(date)" || return 1\n}\nreport\n',
        '# echo "today $(date)"\n',
        'echo "today $(date)" # lint-bash disable=command-substitution\n',
    ],
    ids=["assignment", "or-exit", "or-return", "comment", "disabled"],
)
def test_a_command_substitution_that_handles_its_status_is_not_reported(tmp_path, body):
    # an assignment's status can be checked on the next line, `|| exit` and `|| return` check it, a comment runs
    # nothing, and the disable comment marks a use its author accepts
    (tmp_path / "subject.sh").write_text(BASH + body)
    status, output = run_lint_bash(tmp_path, "--lint", "subject.sh")
    assert status == 0, output
    assert FINDING not in output


def test_a_command_substitution_finding_shows_where_it_is(tmp_path):
    # the file and line, the code, and an underline from the `$(` to the end of the line
    code = 'echo "today $(date)"'
    (tmp_path / "subject.sh").write_text(f"{BASH}{code}\n")
    output = run_lint_bash(tmp_path, "--lint", "subject.sh")[1]
    column = code.index("$(")
    assert "In subject.sh line 2:\n" in output, output
    assert f"\n  {code}\n" in output, output
    assert f"\n  {' ' * column}^{'-' * (len(code) - column - 1)}\n" in output, output


# --- shellcheck -------------------------------------------------------------------------------------------------


def test_a_shellcheck_warning_fails_the_lint(tmp_path):
    # a variable assigned and never used is a warning (SC2034)
    (tmp_path / "subject.sh").write_text(BASH + "unused=1\n")
    status, output = run_lint_bash(tmp_path, "--lint", "subject.sh")
    assert status != 0
    assert "SC2034" in output, output


def test_a_finding_below_warning_does_not_fail_the_lint(tmp_path):
    # an unquoted variable is information only (SC2086): findings below a warning are not reported
    (tmp_path / "subject.sh").write_text(BASH + 'words="a b"\necho $words\n')
    status, output = run_lint_bash(tmp_path, "--lint", "subject.sh")
    assert status == 0, output
    assert "SC2086" not in output, output


def test_a_posix_shell_script_is_checked_as_bash(tmp_path):
    # `[[` is undefined in POSIX sh (SC3010), but every script is checked as bash, whatever its shebang
    (tmp_path / "subject.sh").write_text('#!/bin/sh\nif [[ -n "${HOME}" ]]; then\n  echo home\nfi\n')
    status, output = run_lint_bash(tmp_path, "--lint", "subject.sh")
    assert status == 0, output


def test_optional_checks_are_enabled(tmp_path):
    # an uppercase variable never assigned is reported only by an optional check (SC2154)
    (tmp_path / "subject.sh").write_text(BASH + 'echo "${UNSET_UPPERCASE}"\n')
    status, output = run_lint_bash(tmp_path, "--lint", "subject.sh")
    assert status != 0
    assert "SC2154" in output, output


@pytest.mark.parametrize(
    "script",
    ["#!lib/bao-base/run\necho hello\n", "#!/usr/bin/env bash -e\necho hello\n"],
    ids=["SC2239-relative-shebang", "SC2096-two-shebang-parameters"],
)
def test_excluded_checks_are_not_reported(tmp_path, script):
    # a shebang naming bao-base's run by a relative path, and one passing a flag through env, are both meant
    (tmp_path / "subject").write_text(script)
    status, output = run_lint_bash(tmp_path, "--lint", "subject")
    assert status == 0, output


def test_a_sourced_file_is_followed(tmp_path):
    # a variable set in a sourced file is known where it is used: unfollowed, it is reported as never assigned
    settings = tmp_path / "settings.sh"
    settings.write_text(BASH + "shared_setting=1\n")
    (tmp_path / "subject.sh").write_text(f'{BASH}source "{settings}"\necho "${{shared_setting}}"\n')
    status, output = run_lint_bash(tmp_path, "--lint", "subject.sh")
    assert status == 0, output


def test_a_flag_given_to_lint_bash_reaches_shellcheck(tmp_path):
    # excluding the unused-variable check lets the script that fails the first shellcheck test pass
    (tmp_path / "subject.sh").write_text(BASH + "unused=1\n")
    status, output = run_lint_bash(tmp_path, "--lint", "--exclude=SC2034", "subject.sh")
    assert status == 0, output


def test_a_version_output_holding_no_version_stops_the_lint(tmp_path, monkeypatch):
    # The line before a tool's report names the version its --version prints. Output holding no version stops the
    # run, quoting the output. The tool is a stub in the folder lint-bash takes the environment's tools from.
    stub = tmp_path / "shellcheck"
    stub.write_text(BASH + "echo 'shellcheck, a build without a version'\n")
    stub.chmod(0o755)
    monkeypatch.setattr(lint_bash, "_TOOLS", tmp_path)

    with pytest.raises(log.Failure) as raised:
        lint_bash._version("shellcheck")

    said = "'shellcheck, a build without a version\\n'"
    assert str(raised.value) == f"shellcheck --version said {said}, which holds no version"


def test_both_checks_report_when_both_find_something(tmp_path):
    # a shellcheck failure does not stop the command-substitution check, and both findings are shown
    (tmp_path / "subject.sh").write_text(BASH + "unused=1\n" + SUBSTITUTION)
    status, output = run_lint_bash(tmp_path, "--lint", "subject.sh")
    assert status != 0
    assert "SC2034" in output, output
    assert FINDING in output, output


# --- which files are checked -----------------------------------------------------------------------------------

SHEBANGS = [
    "#!/bin/bash",
    "#!/usr/bin/env bash",
    "#!/bin/sh",
    "#!/usr/bin/env sh",
    "#!/usr/bin/env bats",
    "#!lib/bao-base/run",
]
CONVENTIONAL_FOLDERS = ["bin", "script", "scripts", "test", "tests"]


@pytest.mark.parametrize("extension", ["sh", "bash", "bats"])
def test_each_bash_extension_is_found_at_any_depth(tmp_path, extension):
    nested = tmp_path / "one" / "two"
    nested.mkdir(parents=True)
    (nested / f"subject.{extension}").write_text(SUBSTITUTION)
    assert FINDING in run_lint_bash(tmp_path, "--lint", ".")[1]


@pytest.mark.parametrize("shebang", SHEBANGS)
def test_each_listed_shebang_is_found(tmp_path, shebang):
    # most entry points in bin/ have no extension, and are found by the shebang on their first line
    (tmp_path / "subject").write_text(f"{shebang}\n{SUBSTITUTION}")
    assert FINDING in run_lint_bash(tmp_path, "--lint", ".")[1]


def test_a_script_without_extension_is_found_by_its_shebang(tmp_path):
    (tmp_path / "subject").write_text(BASH + SUBSTITUTION)
    assert FINDING in run_lint_bash(tmp_path, "--lint", ".")[1]


def test_a_shebang_after_the_first_line_does_not_make_a_bash_script(tmp_path):
    # the control: a search that took every file holding a shebang line would pass the test above.
    # The folder then holds no bash file, which is not an error: a run that failed would also print no finding.
    (tmp_path / "subject").write_text(f"not a script\n{BASH}{SUBSTITUTION}")
    status, output = run_lint_bash(tmp_path, "--lint", ".")
    assert status == 0, output
    assert FINDING not in output


def test_a_file_with_neither_extension_nor_shebang_is_not_checked(tmp_path):
    (tmp_path / "notes.txt").write_text(SUBSTITUTION)
    status, output = run_lint_bash(tmp_path, "--lint", ".")
    assert status == 0, output
    assert FINDING not in output


@pytest.mark.parametrize("folder", ["lib", "node_modules", ".git"])
@pytest.mark.parametrize(
    "name, text", [("subject.sh", SUBSTITUTION), ("subject", BASH + SUBSTITUTION)], ids=["extension", "shebang"]
)
def test_excluded_folders_are_not_searched(tmp_path, folder, name, text):
    # neither search looks inside these folders, at any depth: they hold other repositories' files and git's own
    excluded = tmp_path / "bin" / folder
    excluded.mkdir(parents=True)
    (excluded / name).write_text(text)
    status, output = run_lint_bash(tmp_path, "--lint", ".")
    assert status == 0, output
    assert FINDING not in output


def test_a_file_found_by_both_rules_is_reported_once(tmp_path):
    (tmp_path / "subject.sh").write_text(BASH + SUBSTITUTION)
    assert run_lint_bash(tmp_path, "--lint", ".")[1].count(FINDING) == 1


def test_a_named_file_is_checked_whatever_its_name(tmp_path):
    (tmp_path / "notes.txt").write_text(SUBSTITUTION)
    assert FINDING in run_lint_bash(tmp_path, "--lint", "notes.txt")[1]


def test_without_a_path_the_conventional_folders_are_checked(tmp_path):
    # each conventional folder that exists is searched, and another folder is not; files are named as found
    for folder in [*CONVENTIONAL_FOLDERS, "other"]:
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "subject.sh").write_text(SUBSTITUTION)
    output = run_lint_bash(tmp_path, "--lint")[1]
    for folder in CONVENTIONAL_FOLDERS:
        assert f"In {folder}/subject.sh line 1:" in output, output
    assert "other/subject.sh" not in output, output


@pytest.mark.parametrize("mode", ["--lint", "--check", "--write"])
def test_with_no_bash_file_each_mode_passes(tmp_path, mode):
    # finding nothing to check is not a failure, and the run says so
    (tmp_path / "notes.txt").write_text("not a script\n")
    status, output = run_lint_bash(tmp_path, mode, ".")
    assert status == 0, output
    assert "no bash files to check" in output, output


# --- .lint-bash-ignore -----------------------------------------------------------------------------------------


def ignore_project(tmp_path, ignore_lines):
    """A directory holding one failing script, plus the .lint-bash-ignore read from the WORKING dir."""
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "subject.sh").write_text(BASH + SUBSTITUTION)
    (tmp_path / ".lint-bash-ignore").write_text(ignore_lines)
    return tmp_path


def test_an_ignored_file_is_not_checked(tmp_path):
    # the search is given an absolute path, so it finds the file by one; the list names it by a relative one
    project = ignore_project(tmp_path, "bin/subject.sh\n")
    status, output = run_lint_bash(project, "--lint", project / "bin")
    assert status == 0, output
    assert FINDING not in output


def test_a_file_absent_from_the_ignore_list_is_still_checked(tmp_path):
    # the control: an ignore file that excluded everything would pass the test above for the wrong reason
    project = ignore_project(tmp_path, "# nothing ignored\n")
    status, output = run_lint_bash(project, "--lint", project / "bin")
    assert status != 0
    assert FINDING in output


def test_an_ignored_file_reached_by_a_relative_path_is_not_checked(tmp_path):
    project = ignore_project(tmp_path, "bin/subject.sh\n")
    status, output = run_lint_bash(project, "--lint", "bin")
    assert status == 0, output
    assert FINDING not in output


def test_an_ignored_file_named_as_a_path_is_not_checked(tmp_path):
    project = ignore_project(tmp_path, "bin/subject.sh\n")
    status, output = run_lint_bash(project, "--lint", "bin/subject.sh")
    assert status == 0, output
    assert FINDING not in output


def test_ignore_entries_take_comments_space_and_blank_lines(tmp_path):
    project = ignore_project(tmp_path, "# files left unchecked\n\n   bin/subject.sh   # until it is migrated\n\n")
    status, output = run_lint_bash(project, "--lint", "bin")
    assert status == 0, output
    assert FINDING not in output


def test_a_stale_ignore_entry_is_reported(tmp_path):
    # the list must not outlive what it excuses, so a path that no longer exists fails the run
    project = ignore_project(tmp_path, "bin/subject.sh\nbin/deleted-long-ago.sh\n")
    status, output = run_lint_bash(project, "--lint", project / "bin")
    assert status != 0
    assert "bin/deleted-long-ago.sh" in output


def test_every_stale_ignore_entry_is_reported_before_anything_is_checked(tmp_path):
    # each missing path is named, and the script the list does not name is left unchecked
    project = ignore_project(tmp_path, "bin/gone-first.sh\nbin/gone-second.sh\n")
    status, output = run_lint_bash(project, "--lint", "bin")
    assert status != 0
    assert "bin/gone-first.sh" in output, output
    assert "bin/gone-second.sh" in output, output
    assert FINDING not in output, output


# --- shfmt: --check and --write ---------------------------------------------------------------------------------
# shfmt's style here: two-space indent, and case arms indented under their case.

FORMATTED = (
    BASH + 'if true; then\n  echo yes\nfi\ncase "$1" in\n  start)\n    echo start\n    ;;\n'
    "  *)\n    echo other\n    ;;\nesac\n"
)
UNFORMATTED = (
    BASH + 'if true; then\n    echo yes\nfi\ncase "$1" in\nstart)\n  echo start\n  ;;\n*)\n  echo other\n  ;;\nesac\n'
)


def test_check_passes_a_formatted_file(tmp_path):
    (tmp_path / "subject.sh").write_text(FORMATTED)
    status, output = run_lint_bash(tmp_path, "--check", ".")
    assert status == 0, output


def test_check_fails_an_unformatted_file_and_shows_the_change(tmp_path):
    (tmp_path / "subject.sh").write_text(BASH + "if true; then\n    echo yes\nfi\n")
    status, output = run_lint_bash(tmp_path, "--check", ".")
    assert status != 0, output
    assert "-    echo yes" in output, output
    assert "+  echo yes" in output, output


def test_check_fails_case_arms_at_the_case_indent(tmp_path):
    # two-space indented throughout, so only the case arms' indent is at fault
    (tmp_path / "subject.sh").write_text(BASH + 'case "$1" in\nstart)\n  echo start\n  ;;\nesac\n')
    status, output = run_lint_bash(tmp_path, "--check", ".")
    assert status != 0, output


def test_check_is_the_default_mode(tmp_path):
    (tmp_path / "subject.sh").write_text(BASH + "if true; then\n    echo yes\nfi\n")
    status, output = run_lint_bash(tmp_path, ".")
    assert status != 0, output


def test_a_file_shfmt_cannot_parse_fails_the_check(tmp_path):
    (tmp_path / "subject.sh").write_text(BASH + "if true; then\n")
    status, output = run_lint_bash(tmp_path, "--check", ".")
    assert status != 0
    assert "subject.sh" in output, output


def test_write_formats_a_file_in_place(tmp_path):
    subject = tmp_path / "subject.sh"
    subject.write_text(UNFORMATTED)
    status, output = run_lint_bash(tmp_path, "--write", ".")
    assert status == 0, output
    assert subject.read_text() == FORMATTED


def test_a_flag_given_to_lint_bash_reaches_shfmt(tmp_path):
    # --simplify drops the quotes around a variable inside [[ ]], where no word splitting happens
    subject = tmp_path / "subject.sh"
    subject.write_text(BASH + 'if [[ "$1" == "x" ]]; then\n  echo x\nfi\n')
    status, output = run_lint_bash(tmp_path, "--write", "--simplify", ".")
    assert status == 0, output
    assert subject.read_text() == BASH + 'if [[ $1 == "x" ]]; then\n  echo x\nfi\n'


# --- the tools: the versions bao-base's environment pins -------------------------------------------------------


def test_the_pinned_shellcheck_runs_not_one_on_the_path(tmp_path, recording_stub):
    # every computer and CI lint with the one version bao-base's environment pins
    (tmp_path / "subject.sh").write_text(BASH + "echo hello\n")
    shellcheck = recording_stub("shellcheck", exit_code=3)
    status, output = run_lint_bash(
        tmp_path, "--lint", "subject.sh", env={"PATH": shellcheck.environ["PATH"]}, command=(str(ENTRY_POINT),)
    )
    assert status == 0, output
    assert shellcheck.calls() == [], output


def test_the_pinned_shfmt_runs_not_one_on_the_path(tmp_path, recording_stub):
    # every computer and CI format with the one version bao-base's environment pins
    (tmp_path / "subject.sh").write_text(FORMATTED)
    shfmt = recording_stub("shfmt", exit_code=3)
    status, output = run_lint_bash(
        tmp_path, "--check", "subject.sh", env={"PATH": shfmt.environ["PATH"]}, command=(str(ENTRY_POINT),)
    )
    assert status == 0, output
    assert shfmt.calls() == [], output


def test_shfmt_is_not_downloaded(tmp_path, recording_stub):
    # the shfmt bao-base's environment pins runs: none is fetched into the home folder. uv runs offline too, so
    # building the environment downloads nothing either. curl is not in the environment, so the stub is the curl a
    # lookup by name finds.
    home = tmp_path / "home"
    home.mkdir()
    (tmp_path / "subject.sh").write_text(FORMATTED)
    curl = recording_stub("curl", exit_code=3)
    status, output = run_lint_bash(
        tmp_path,
        "--check",
        "subject.sh",
        env={"HOME": str(home), "UV_OFFLINE": "1", "PATH": curl.environ["PATH"]},
    )
    assert status == 0, output
    assert curl.calls() == [], output
    assert not (home / ".local" / "bin" / "shfmt").exists()
