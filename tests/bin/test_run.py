"""
Tests for `run`, bao-base's starter, and the starters beside it in bin/: which uv they run, in which environment, what a
name runs, and how a tool's exit status and messages reach its caller.

A tool that runs and chooses a non-zero exit code has NOT failed to run, and the two must not be
conflated: the status has to reach the caller intact so a wrapper can tell "the tests reported a
regression" from "the tooling broke".
"""

import importlib
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from environment_commands import environment_calls, environment_command
from run_copies import PIN, copy_of_run

import bao_base

RUN = Path(__file__).resolve().parents[2] / "run"
BAO_BASE = RUN.parent
# bao-base's own uv, which the `run` that started these tests handed them, as it hands every tool.
REAL_UV = Path(os.environ["UV"])
# duration-of prints usage and exits 2 when given no command. Any tool with a stable non-1,
# non-zero exit would do; what matters is that the value is distinguishable from a collapsed 1.
USAGE_EXIT_SCRIPT = "duration-of"
USAGE_EXIT_CODE = 2
# extract-duration, given no input, writes nothing and exits 0: a tool that runs, succeeds and changes nothing.
QUIET_TOOL = "extract-duration"


def run_script(
    *args: str,
    path: str = os.environ["PATH"],
    cwd: Path = BAO_BASE,
    env: dict[str, str] | None = None,
    run: Path = RUN,
) -> subprocess.CompletedProcess:
    return subprocess.run(
        [str(run), *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        env={**os.environ, "PATH": path, **(env or {})},
    )


def uv_syncs(uv) -> list[list[str]]:
    """What the stub `uv` was asked to do in each call, from `sync` on: the flags before it set only how much uv
    says."""
    calls = uv.calls()
    assert calls, "bao-base's uv was not run"
    return [arguments[arguments.index("sync") :] for arguments in calls]


def uv_flags(uv) -> list[list[str]]:
    """The arguments the stub `uv` got before `sync`, for each call."""
    return [arguments[: arguments.index("sync")] for arguments in uv.calls()]


def bao_base_environment(folder: Path, tool: str = "validate", body: str = "") -> Path:
    """`folder`/environment, an environment of the test's own for `UV_PROJECT_ENVIRONMENT` to name: its bin/ holds the
    entry point `bao-<tool>`, which records each call (`environment_calls`), then runs the Python `body`. Returns it."""
    environment = folder / "environment"
    environment_command(environment, f"bao-{tool}", body)
    return environment


def with_a_stub_uv(tmp_path: Path, recording_stub, **stub) -> tuple[Path, Any]:
    """A copy of bao-base's starters in `tmp_path`/bao-base whose uv is a stub that records its calls, made with
    `stub`'s settings. Returns the copy's folder and the stub."""
    uv = recording_stub("bao-bases-uv", **stub)
    return copy_of_run(tmp_path / "bao-base", uv.folder / "bao-bases-uv"), uv


def run_where_uv_cannot_build(tmp_path: Path) -> tuple[Path, subprocess.CompletedProcess]:
    """`run tool` at the default verbosity, from a copy with bao-base's own uv, whose pyproject.toml declares
    `bao-tool` and that has no uv.lock: uv builds no environment without the lock it is told to keep to (--locked). It
    runs offline, so it reads only its cache. Returns the copy's folder, and what the run did."""
    root = copy_of_run(
        tmp_path / "bao-base",
        REAL_UV,
        '[project]\nname = "scratch"\nversion = "0"\nrequires-python = ">=3.11"\n'
        'dependencies = []\n\n[project.scripts]\nbao-tool = "scratch:main"\n',
    )
    result = run_script(
        "tool",
        cwd=tmp_path,
        run=root / "run",
        env={"BAO_BASE_VERBOSITY": "0", "UV_OFFLINE": "1", "UV_PROJECT_ENVIRONMENT": str(root / ".venv")},
    )
    return root, result


def test_run_builds_a_missing_environment_with_bao_bases_uv(tmp_path, recording_stub):
    # Where bao-base's environment has no folder, `run` has bao-base's uv build it from bao-base's root pyproject.toml
    # and its lock. The sync fails on a lock that does not match pyproject.toml (--locked), and, like `uv run`, keeps
    # what the lock does not name (--inexact). The stub builds nothing, so the tool is then missing.
    root, uv = with_a_stub_uv(tmp_path, recording_stub)

    result = run_script(
        "validate", cwd=tmp_path, run=root / "run", env={"UV_PROJECT_ENVIRONMENT": str(tmp_path / "missing")}
    )

    assert result.returncode == 127, result.stdout + result.stderr
    assert uv_syncs(uv) == [["sync", "--project", str(root), "--locked", "--inexact"]]


def test_run_hands_its_tool_bao_bases_uv_whatever_the_path_holds(tmp_path, recording_stub):
    # bao-base's uv is the one in its folder's .uv, at the version its uv.toml pins: a uv first on the PATH is not run,
    # and the tool is given bao-base's in UV.
    root, uv = with_a_stub_uv(tmp_path, recording_stub)
    on_the_path = recording_stub("uv")
    environment = bao_base_environment(tmp_path)

    built = run_script(
        "validate",
        path=on_the_path.environ["PATH"],
        cwd=tmp_path,
        run=root / "run",
        env={"UV_PROJECT_ENVIRONMENT": str(tmp_path / "missing")},
    )
    started = run_script(
        "validate",
        path=on_the_path.environ["PATH"],
        cwd=tmp_path,
        run=root / "run",
        env={"UV_PROJECT_ENVIRONMENT": str(environment)},
    )

    assert built.returncode == 127, built.stdout + built.stderr
    assert started.returncode == 0, started.stdout + started.stderr
    assert len(uv.calls()) == 1
    assert on_the_path.calls() == []
    assert environment_calls(environment)[0]["environment"]["UV"] == str(root / ".uv" / PIN / "uv")


def test_run_leaves_an_existing_environment_as_it_is(tmp_path, recording_stub):
    # `yarn setup` is the one command that brings an environment to its lock. Where bao-base's environment has a
    # folder, `run` runs no uv, and starts the tool at once.
    root, uv = with_a_stub_uv(tmp_path, recording_stub)
    environment = bao_base_environment(tmp_path)

    result = run_script("validate", cwd=tmp_path, run=root / "run", env={"UV_PROJECT_ENVIRONMENT": str(environment)})

    assert result.returncode == 0, result.stdout + result.stderr
    assert uv.calls() == []
    assert len(environment_calls(environment)) == 1


def test_a_tool_missing_from_the_environment_names_yarn_setup(tmp_path, recording_stub):
    # An environment built before a tool was added lacks the tool's entry point. `run` exits 127, as a shell does for a
    # command it does not find, and names the command that brings the environment to its lock.
    root, _ = with_a_stub_uv(tmp_path, recording_stub)
    environment = bao_base_environment(tmp_path)

    result = run_script("other", cwd=tmp_path, run=root / "run", env={"UV_PROJECT_ENVIRONMENT": str(environment)})

    assert result.returncode == 127, result.stdout + result.stderr
    assert f"other did not start: there is no {environment / 'bin' / 'bao-other'}. " in result.stderr, result.stderr
    assert "`yarn setup` brings the environment to its lock" in result.stderr, result.stderr


@pytest.mark.parametrize("state", ["missing", "without bao-lock"])
def test_run_starts_lock_whatever_state_bao_bases_environment_is_in(tmp_path, recording_stub, state):
    # lock brings bao-base's environment to its lock, so it cannot need that environment to start: `run` starts it from
    # bao-base's package, under its own python3, where the environment is missing and where it predates lock, and runs
    # no uv first. lock answers `--help` before it asks yarn anything.
    root, uv = with_a_stub_uv(tmp_path, recording_stub)
    environment = tmp_path / "missing" if state == "missing" else bao_base_environment(tmp_path)

    result = run_script(
        "lock", "--help", cwd=tmp_path, run=root / "run", env={"UV_PROJECT_ENVIRONMENT": str(environment)}
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.startswith("usage: yarn lock"), result.stdout
    assert uv.calls() == []


def test_run_starts_setup_where_the_environment_is_missing_and_builds_none_before_it(tmp_path, recording_stub):
    # setup builds bao-base's environment from its lock, exactly. `run` starts it where the environment is missing, and
    # builds none first: the one sync is setup's own. The git-dep and install-node setup runs first, by bao-base's
    # paths, are the copy's stand-ins.
    root, uv = with_a_stub_uv(tmp_path, recording_stub)
    environment_command(root, "git-dep")
    environment_command(root, "install-node")
    work = tmp_path / "work"
    subprocess.run(["git", "init", "-q", str(work)], check=True)

    result = run_script("setup", cwd=work, run=root / "run", env={"UV_PROJECT_ENVIRONMENT": str(tmp_path / "missing")})

    assert result.returncode == 0, result.stdout + result.stderr
    assert [(call["command"], call["arguments"]) for call in environment_calls(root)] == [
        ("git-dep", ["setup"]),
        ("install-node", []),
    ]
    assert uv_syncs(uv) == [["sync", "--locked", "--project", str(root)]]


def test_setup_and_lock_take_no_module_from_the_folder_they_are_typed_in(tmp_path, recording_stub):
    # The folder a command is typed in may hold a file with the name of a module of Python's own. `run` keeps that
    # folder off the path Python imports from, as it is off an entry point's: the folder's argparse.py, which lock
    # imports by that name, is not run.
    root, _ = with_a_stub_uv(tmp_path, recording_stub)
    work = tmp_path / "work"
    work.mkdir()
    ran = tmp_path / "ran"
    (work / "argparse.py").write_text(f"open({str(ran)!r}, 'w').close()\n")

    result = run_script(
        "lock", "--help", cwd=work, run=root / "run", env={"UV_PROJECT_ENVIRONMENT": str(tmp_path / "missing")}
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert not ran.exists()


def test_setup_and_lock_import_nothing_from_site_packages(tmp_path, recording_stub):
    # The python3 on the PATH can have bao-base's packages installed, as the one the tests run under has. `run` leaves
    # site-packages out, so a module setup or lock imports from there fails on every computer alike: here pytest, put
    # first in the copy's lock.
    root, _ = with_a_stub_uv(tmp_path, recording_stub)
    module = root / "tool" / "src" / "bao_base" / "lock.py"
    module.write_text("import pytest\n" + module.read_text())

    result = run_script(
        "lock", "--help", cwd=tmp_path, run=root / "run", env={"UV_PROJECT_ENVIRONMENT": str(tmp_path / "missing")}
    )

    assert result.returncode == 1, result.stdout + result.stderr
    assert "ModuleNotFoundError: No module named 'pytest'" in result.stderr, result.stderr


def test_a_tool_runs_in_bao_bases_root_environment(tmp_path, recording_stub):
    # Every bao-base tool runs in the one environment of bao-base's root pyproject.toml: the tool started is the entry
    # point in that environment.
    root, _ = with_a_stub_uv(tmp_path, recording_stub)
    environment = bao_base_environment(tmp_path)

    result = run_script("validate", cwd=tmp_path, run=root / "run", env={"UV_PROJECT_ENVIRONMENT": str(environment)})

    assert result.returncode == 0, result.stdout + result.stderr
    assert len(environment_calls(environment)) == 1


def test_the_tool_is_given_what_uv_run_gives_a_program(tmp_path, recording_stub):
    # The variables `uv run` sets for the program it starts, which `run` sets as it starts the tool itself: the
    # environment, its commands first on the PATH, and the uv, which `run setup` hands on.
    root, _ = with_a_stub_uv(tmp_path, recording_stub)
    environment = bao_base_environment(tmp_path)

    result = run_script("validate", cwd=tmp_path, run=root / "run", env={"UV_PROJECT_ENVIRONMENT": str(environment)})

    assert result.returncode == 0, result.stdout + result.stderr
    seen = environment_calls(environment)[0]["environment"]
    assert seen["VIRTUAL_ENV"] == str(environment)
    assert seen["PATH"] == f"{environment / 'bin'}{os.pathsep}{os.environ['PATH']}"
    assert seen["UV"] == str(root / ".uv" / PIN / "uv")


def test_a_name_runs_its_entry_point_with_the_arguments_unchanged(tmp_path, recording_stub):
    # `run <name>` runs the entry point `bao-<name>`, and every argument reaches it as typed, `-v` and `-q`
    # included: `run` takes none of them for itself.
    root, _ = with_a_stub_uv(tmp_path, recording_stub)
    environment = bao_base_environment(tmp_path)

    result = run_script(
        "validate",
        "--flag",
        "-v",
        "-vv",
        "-q",
        "--quiet",
        "a b",
        cwd=tmp_path,
        run=root / "run",
        env={"UV_PROJECT_ENVIRONMENT": str(environment)},
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert [call["arguments"] for call in environment_calls(environment)] == [
        ["--flag", "-v", "-vv", "-q", "--quiet", "a b"]
    ]


@pytest.mark.parametrize(
    ("verbosity", "flags"),
    [("-1", ["-q", "--no-progress"]), ("0", ["-q"]), ("1", ["-q"]), ("2", []), ("3", ["--verbose"])],
)
def test_uv_is_as_quiet_as_the_verbosity_asks(tmp_path, recording_stub, verbosity, flags):
    # BAO_BASE_VERBOSITY sets how much uv says, as it builds a missing environment: only its errors at 1 and below, more
    # as it rises.
    root, uv = with_a_stub_uv(tmp_path, recording_stub)

    run_script(
        "validate",
        cwd=tmp_path,
        run=root / "run",
        env={"BAO_BASE_VERBOSITY": verbosity, "UV_PROJECT_ENVIRONMENT": str(tmp_path / "missing")},
    )

    assert uv_flags(uv) == [flags]


def test_uvs_error_is_shown_at_the_default_verbosity(tmp_path):
    # When uv cannot build the environment, the tool never starts, and uv's error says why: here, that there is no
    # lock.
    _, result = run_where_uv_cannot_build(tmp_path)

    assert result.returncode != 0, result.stdout + result.stderr
    assert "Unable to find lockfile" in result.stderr, result.stderr


def test_a_sync_uv_could_not_do_is_reported_by_what_was_observed(tmp_path):
    # pyproject.toml declares the tool, but uv cannot build the environment, so the tool does not start. The line
    # after the run says what was observed: uv's exit code, and the environment it was bringing up to date. Nothing
    # says the tool is unknown.
    root, result = run_where_uv_cannot_build(tmp_path)

    report = f"tool did not start: uv exited {result.returncode} bringing the environment of {root} up to date\n"
    assert result.returncode != 0, result.stdout + result.stderr
    assert report in result.stderr, result.stderr


def test_a_lock_out_of_step_with_pyproject_stops_run_and_is_not_written(tmp_path):
    # Every uv command bao-base starts runs --locked: a uv.lock that does not match pyproject.toml stops `run` before
    # its tool starts, with uv's status, and the lock stays as it was. `yarn lock`, typed after the edit, writes it.
    # The starter is a copy with bao-base's own uv, and a project that has no dependencies, so uv needs nothing but its
    # own, offline.
    project = (
        '[project]\nname = "scratch"\nversion = "{version}"\nrequires-python = ">=3.11"\ndependencies = []\n\n'
        "[tool.uv]\npackage = false\n"
    )
    root = copy_of_run(tmp_path / "bao-base", REAL_UV, project.format(version="0"))
    subprocess.run([str(REAL_UV), "lock", "--offline", "--project", str(root)], check=True, capture_output=True)
    (root / "pyproject.toml").write_text(project.format(version="1"))
    lock = (root / "uv.lock").read_bytes()

    result = run_script(
        "tool",
        cwd=tmp_path,
        run=root / "run",
        env={"BAO_BASE_VERBOSITY": "0", "UV_OFFLINE": "1", "UV_PROJECT_ENVIRONMENT": str(root / ".venv")},
    )

    report = f"tool did not start: uv exited {result.returncode} bringing the environment of {root} up to date\n"
    assert result.returncode != 0, result.stdout + result.stderr
    assert report in result.stderr, result.stderr
    assert (root / "uv.lock").read_bytes() == lock


def test_a_sync_that_fails_ends_run_with_uvs_status_and_starts_no_tool(tmp_path, recording_stub):
    # uv could not build the missing environment: its status is run's, and the line after says what was observed.
    root, _ = with_a_stub_uv(tmp_path, recording_stub, exit_code=3)

    result = run_script(
        "validate", cwd=tmp_path, run=root / "run", env={"UV_PROJECT_ENVIRONMENT": str(tmp_path / "missing")}
    )

    assert result.returncode == 3, result.stdout + result.stderr
    line = f"      validate did not start: uv exited 3 bringing the environment of {root} up to date"
    assert line in result.stderr.splitlines(), result.stderr


def test_run_starts_the_tool_unbuffered(tmp_path, recording_stub):
    # A log that joins a tool's output and its messages holds them in the order they were written: run asks
    # Python for unbuffered streams. The variable is emptied first, as a test runner can set it.
    root, _ = with_a_stub_uv(tmp_path, recording_stub)
    environment = bao_base_environment(tmp_path)

    result = run_script(
        "validate",
        cwd=tmp_path,
        run=root / "run",
        env={"PYTHONUNBUFFERED": "", "UV_PROJECT_ENVIRONMENT": str(environment)},
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert environment_calls(environment)[0]["environment"]["PYTHONUNBUFFERED"] == "1"


def test_run_slither_runs_its_runner_in_bao_bases_root_environment(tmp_path, recording_stub):
    # `run slither` runs bao-base's slither runner in bao-base's one environment, so the slither it calls is
    # that environment's. Run from a folder of the test's own: the repository slither analyses is the one it
    # is run in.
    root, _ = with_a_stub_uv(tmp_path, recording_stub)
    environment = bao_base_environment(tmp_path, tool="slither")
    work = tmp_path / "work"
    work.mkdir()

    result = run_script("slither", cwd=work, run=root / "run", env={"UV_PROJECT_ENVIRONMENT": str(environment)})

    assert result.returncode == 0, result.stdout + result.stderr
    assert [call["arguments"] for call in environment_calls(environment)] == [[]]


def test_a_relative_project_environment_is_found_in_bao_base(tmp_path, recording_stub):
    # uv puts an environment that UV_PROJECT_ENVIRONMENT names by a relative path in the project's folder, wherever it
    # is run from, and `run` starts the tool from there. The starter is a copy, run from another folder.
    root, _ = with_a_stub_uv(tmp_path, recording_stub)
    environment = bao_base_environment(root)

    result = run_script("validate", cwd=tmp_path, run=root / "run", env={"UV_PROJECT_ENVIRONMENT": "environment"})

    assert result.returncode == 0, result.stdout + result.stderr
    assert len(environment_calls(environment)) == 1


def bin_ruff(root: Path, tmp_path: Path, environment: Path) -> subprocess.CompletedProcess:
    """`bin/ruff --version` of the copy `root`, as the editor starts it: from the repository it has open, a folder of
    `tmp_path`, with none of `run`'s settings, and `environment` bao-base's environment."""
    work = tmp_path / "work"
    work.mkdir()
    editor = {name: value for name, value in os.environ.items() if not name.startswith("BAO_BASE_")}
    return subprocess.run(
        [str(root / "bin" / "ruff"), "--version"],
        cwd=work,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        env={**editor, "UV_PROJECT_ENVIRONMENT": str(environment)},
    )


def test_bin_ruff_starts_the_ruff_of_bao_bases_environment_as_it_is(tmp_path, recording_stub):
    # The editor runs bin/ruff as its ruff. bin/ruff starts the ruff of bao-base's environment, whose pyproject.toml
    # holds ruff's version and settings, as `run` starts a tool: an environment that is there is used as it is, and
    # no uv runs. ruff is given the environment `uv run` would give it.
    root, uv = with_a_stub_uv(tmp_path, recording_stub)
    environment = tmp_path / "environment"
    environment_command(environment, "ruff")

    result = bin_ruff(root, tmp_path, environment)

    assert result.returncode == 0, result.stdout + result.stderr
    assert uv.calls() == []
    (call,) = environment_calls(environment)
    assert (call["arguments"], call["environment"]["VIRTUAL_ENV"]) == (["--version"], str(environment))


def test_bin_ruff_builds_a_missing_environment_with_bao_bases_uv_and_keeps_uv_off_its_output(tmp_path, recording_stub):
    # Where bao-base's environment has no folder, bin/ruff has bao-base's uv build it as `run` does: locked, keeping
    # what the lock does not name. The editor speaks to ruff over bin/ruff's standard output, so nothing uv prints
    # reaches it. The stub builds nothing, so ruff is then missing, and bin/ruff says so, naming the command that
    # builds it.
    root, uv = with_a_stub_uv(tmp_path, recording_stub, stdout="a line of uv's\n")
    missing = tmp_path / "missing"

    result = bin_ruff(root, tmp_path, missing)

    assert result.returncode == 127, result.stdout + result.stderr
    assert uv_syncs(uv) == [["sync", "--project", str(root), "--locked", "--inexact"]]
    assert result.stdout == ""
    assert (
        f"ruff did not start: there is no {missing / 'bin' / 'ruff'}. `yarn setup` brings bao-base's environment to "
        "its lock." in result.stderr
    ), result.stderr


def test_bin_uv_runs_bao_bases_uv_with_the_arguments_as_typed(tmp_path, recording_stub):
    # `yarn uv <argument ...>` runs bin/uv: bao-base's uv, whatever the PATH holds, with each argument as typed, in the
    # folder it is typed in.
    root, uv = with_a_stub_uv(tmp_path, recording_stub)
    on_the_path = recording_stub("uv")
    work = tmp_path / "work"
    work.mkdir()

    result = subprocess.run(
        [str(root / "bin" / "uv"), "lock", "--upgrade-package", "a b"],
        cwd=work,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        env=on_the_path.environ,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert uv.calls() == [["lock", "--upgrade-package", "a b"]]
    assert on_the_path.calls() == []


def test_bao_bases_starters_refuse_a_python_older_than_3_11(monkeypatch):
    # run, bin/ruff, bin/uv, bin/install-node and bin/git-dep start under the python3 on the PATH, and read uv.toml
    # with tomllib, which Python 3.11 brought. bao-base's package, which each imports first, refuses an older one,
    # naming it.
    monkeypatch.setattr(sys, "version_info", (3, 10, 18, "final", 0))

    with pytest.raises(SystemExit) as refused:
        importlib.reload(bao_base)

    assert (
        str(refused.value) == f"bao-base's starters need Python 3.11 or later as python3: {sys.executable} is 3.10.18."
    )


def test_the_tools_exit_code_is_runs_exit_code():
    # `run` exits with the tool's own status, which is what lets a caller tell a reported regression from a broken
    # tool. `run` also says which tool failed, and with what status.
    result = run_script(USAGE_EXIT_SCRIPT)

    assert result.returncode == USAGE_EXIT_CODE, result.stdout + result.stderr
    assert f"{USAGE_EXIT_SCRIPT} failed with exit code {USAGE_EXIT_CODE}" in result.stderr


def test_a_script_that_ran_is_not_reported_as_having_failed_to_run():
    # The old message asserted a cause it never checked. It fired for every failing pytest run too,
    # claiming the tooling broke when the tests had simply reported failures.
    result = run_script(USAGE_EXIT_SCRIPT)
    assert "Failed to run Python script" not in (result.stdout + result.stderr)


def test_a_tool_that_succeeds_exits_zero():
    result = run_script(QUIET_TOOL)
    assert result.returncode == 0, result.stdout + result.stderr


def test_an_unknown_name_is_reported():
    # A name with no entry point does not start, and `run` exits 127, as a shell does for a command it does not find.
    # The report names the entry point that is not there, in whichever environment uv uses, and the file that declares
    # the entry points.
    result = run_script("no-such-tool")

    assert result.returncode == 127, result.stdout + result.stderr
    report = (
        r"no-such-tool did not start: there is no /\S+/bin/bao-no-such-tool\. "
        rf"Each tool is an entry point declared in {re.escape(str(BAO_BASE / 'pyproject.toml'))}, and `yarn setup` "
        r"brings the environment to its lock\.\n"
    )
    assert re.search(report, result.stderr), result.stdout + result.stderr


def test_runs_lines_go_to_standard_error_with_the_time_taken():
    # The lines `run` writes before and after a tool go to standard error, so a tool's output can be piped
    # without them. The line after says how long the tool took, and when it started and finished.
    result = run_script(QUIET_TOOL, env={"BAO_BASE_VERBOSITY": "0"})

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout == ""
    time = r"\d\d-\w{3}-\d{4} \d\d:\d\d:\d\d\.\d\d"
    assert re.search(rf"took \d+\.\d\ds, started: {time}, finished: {time} \(UTC\)", result.stderr), result.stderr


UV_CACHE_PROBE = """
import os
import subprocess
from pathlib import Path


def test_the_uv_cache_does_not_depend_on_where_a_child_runs(tmp_path):
    said = subprocess.run([os.environ["UV"], "cache", "dir"], cwd=tmp_path, capture_output=True, text=True, check=True)
    assert Path(said.stdout.strip()).is_absolute(), said.stdout
"""


def test_a_script_sees_one_uv_cache_wherever_its_children_run(tmp_path):
    # A script's children inherit the environment `run` exports, and some run elsewhere: recovery
    # syncs each commit's toolchain inside that commit's temporary export. A relative cache path there
    # names an empty cache inside the export, so every sync downloaded everything again - thirteen
    # seconds each, seventy-six times, in the aggregators' recovery. uv reports a relative
    # `UV_CACHE_DIR` back unchanged, so the probe asks for an absolute path rather than comparing two.
    probe = tmp_path / "test_uv_cache_probe.py"
    probe.write_text(UV_CACHE_PROBE)

    result = run_script("pytest", str(probe))

    assert result.returncode == 0, result.stdout + result.stderr


def test_a_name_runs_its_entry_point_though_bin_holds_a_bash_file_of_that_name(tmp_path, recording_stub):
    # Every name runs its entry point, `bao-<name>`: a bash file of that name in bin/ is not run in its place. The
    # starter is a copy, with the package it logs with, in a folder whose bin/ holds a bash file of the test's own.
    root, _ = with_a_stub_uv(tmp_path, recording_stub)
    ran = tmp_path / "ran"
    bash_file = root / "bin" / "tool"
    bash_file.write_text(f'#!/usr/bin/env bash\ntouch "{ran}"\n')
    bash_file.chmod(0o755)
    environment = bao_base_environment(tmp_path, tool="tool")

    result = run_script("tool", cwd=tmp_path, run=root / "run", env={"UV_PROJECT_ENVIRONMENT": str(environment)})

    assert not ran.exists(), result.stdout + result.stderr
    assert len(environment_calls(environment)) == 1, result.stdout + result.stderr
    assert result.returncode == 0, result.stdout + result.stderr


def test_an_interrupt_is_left_to_the_tool(tmp_path):
    # Ctrl-C reaches the tool and `run` alike. `run` waits for the tool to finish with it, and exits with the tool's
    # status, without a traceback of its own. The tool answers the interrupt.
    ready = tmp_path / "ready"
    environment = bao_base_environment(
        tmp_path,
        body=(
            "import pathlib, signal, time\n"
            "def answer(*_):\n"
            "    print('interrupted', flush=True)\n"
            "    sys.exit(3)\n"
            "signal.signal(signal.SIGINT, answer)\n"
            f"pathlib.Path({str(ready)!r}).touch()\n"
            "while True:\n"
            "    time.sleep(0.1)\n"
        ),
    )
    process = subprocess.Popen(
        [str(RUN), "validate"],
        cwd=tmp_path,
        env={**os.environ, "UV_PROJECT_ENVIRONMENT": str(environment)},
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    # the tool alone decides when the run ends: there is no time limit
    while not ready.exists():
        assert process.poll() is None, process.communicate()
        time.sleep(0.05)

    os.killpg(process.pid, signal.SIGINT)
    stdout, stderr = process.communicate()

    assert process.returncode == 3, stdout + stderr
    assert "interrupted" in stdout
    assert "Traceback" not in stderr


def test_a_tool_a_signal_ended_ends_run_by_that_signal_and_is_named(tmp_path):
    # whatever started `run` learns how the tool ended, and the error names the signal, which no one at the terminal
    # asked for
    environment = bao_base_environment(tmp_path, body="import os, signal\nos.kill(os.getpid(), signal.SIGTERM)\n")

    result = run_script("validate", cwd=tmp_path, env={"UV_PROJECT_ENVIRONMENT": str(environment)})

    assert result.returncode == -signal.SIGTERM, result.stderr
    assert "      validate ended by SIGTERM" in result.stderr.splitlines(), result.stderr


def test_a_tool_ctrl_c_ended_ends_run_by_sigint_and_run_says_nothing_of_it(tmp_path):
    # the person at the terminal typed the Ctrl-C, and the signal `run` ends by records it
    environment = bao_base_environment(
        tmp_path,
        body="import os, signal\nsignal.signal(signal.SIGINT, signal.SIG_DFL)\nos.kill(os.getpid(), signal.SIGINT)\n",
    )

    result = run_script("validate", cwd=tmp_path, env={"UV_PROJECT_ENVIRONMENT": str(environment)})

    assert result.returncode == -signal.SIGINT, result.stderr
    assert "ERROR" not in result.stderr
    assert "Traceback" not in result.stderr


SIGTERM_PROBE = """
import os
import signal


def test_the_process_ends_by_sigterm():
    os.kill(os.getpid(), signal.SIGTERM)
"""


def test_a_real_tool_a_signal_ended_ends_run_by_that_signal(tmp_path):
    # The whole chain, with nothing stood in for: bao-base's uv brings the environment up to date, and the real
    # bao-pytest runs a test that ends its own process by SIGTERM. `run` ends by SIGTERM too.
    probe = tmp_path / "test_sigterm_probe.py"
    probe.write_text(SIGTERM_PROBE)

    result = run_script("pytest", str(probe))

    assert result.returncode == -signal.SIGTERM, result.stdout + result.stderr
    assert "      pytest ended by SIGTERM" in result.stderr.splitlines(), result.stderr
