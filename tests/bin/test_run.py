"""
Tests for `run`, bao-base's starter: which uv it runs, in which environment, what a name runs, and how a tool's
exit status and messages reach its caller.

A tool that runs and chooses a non-zero exit code has NOT failed to run, and the two must not be
conflated: the status has to reach the caller intact so a wrapper can tell "the tests reported a
regression" from "the tooling broke".
"""

import os
import re
import shutil
import signal
import subprocess
import time
from pathlib import Path

import pytest

RUN = Path(__file__).resolve().parents[2] / "run"
BAO_BASE = RUN.parent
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


def uv_runs(uv, cwd: Path) -> list[tuple[Path, list[str]]]:
    """Each `uv run --project <folder> <what> ...` the stub `uv` was called with: the folder, resolved from the `cwd`
    run was started in, and what uv was asked to run, with its arguments."""
    calls = uv.calls()
    assert calls, "the uv first on the PATH was not run"
    runs = []
    for arguments in calls:
        if "run" in arguments:
            rest = arguments[arguments.index("run") + 1 :]
            assert rest[0] == "--project", arguments
            runs.append(((cwd / rest[1]).resolve(), rest[2:]))
    return runs


def uv_flags(uv) -> list[list[str]]:
    """The arguments the stub `uv` got before `run`, for each call that ran something."""
    return [arguments[: arguments.index("run")] for arguments in uv.calls() if "run" in arguments]


def copy_of_run(tmp_path: Path, pyproject: str | None = None) -> Path:
    """A folder `bao-base` in `tmp_path` holding a copy of `run` and the package it logs with, which the copy takes for
    bao-base's root, and `pyproject` as its pyproject.toml when given. Returns the folder."""
    root = tmp_path / "bao-base"
    shutil.copytree(BAO_BASE / "tool" / "src" / "bao_base", root / "tool" / "src" / "bao_base")
    shutil.copy2(RUN, root / "run")
    if pyproject is not None:
        (root / "pyproject.toml").write_text(pyproject)
    return root


MISSING_PACKAGE = "no-such-package-for-bao-base-tests"


def run_where_uv_cannot_build(tmp_path: Path) -> tuple[Path, subprocess.CompletedProcess]:
    """`run tool` at the default verbosity, from a copy whose pyproject.toml declares `bao-tool` and depends on a
    package that does not exist. uv runs offline, so it reads only its cache, and cannot build the environment.
    Returns the copy's folder, and what the run did."""
    root = copy_of_run(
        tmp_path,
        '[project]\nname = "scratch"\nversion = "0"\nrequires-python = ">=3.11"\n'
        f'dependencies = ["{MISSING_PACKAGE}"]\n\n[project.scripts]\nbao-tool = "scratch:main"\n',
    )
    result = run_script(
        "tool",
        cwd=tmp_path,
        run=root / "run",
        env={"BAO_BASE_VERBOSITY": "0", "UV_OFFLINE": "1", "UV_PROJECT_ENVIRONMENT": str(root / ".venv")},
    )
    return root, result


def test_run_runs_the_uv_found_on_the_path(recording_stub):
    # `run` runs a tool with the uv that uv's installer put on the PATH, and installs none of its own.
    uv = recording_stub("uv")

    result = run_script("validate", path=uv.environ["PATH"])

    assert result.returncode == 0, result.stdout + result.stderr
    assert [command[0] for _, command in uv_runs(uv, BAO_BASE)] == ["bao-validate"]


def test_a_tool_runs_in_bao_bases_root_environment(recording_stub):
    # Every bao-base tool runs in the one environment built from bao-base's root pyproject.toml.
    uv = recording_stub("uv")

    result = run_script("validate", path=uv.environ["PATH"])

    assert result.returncode == 0, result.stdout + result.stderr
    assert [project for project, _ in uv_runs(uv, BAO_BASE)] == [BAO_BASE]


def test_a_name_runs_its_entry_point_with_the_arguments_unchanged(recording_stub):
    # `run <name>` runs the entry point `bao-<name>`, and every argument reaches it as typed, `-v` and `-q`
    # included: `run` takes none of them for itself.
    uv = recording_stub("uv")

    result = run_script("validate", "--flag", "-v", "-vv", "-q", "--quiet", "a b", path=uv.environ["PATH"])

    assert result.returncode == 0, result.stdout + result.stderr
    assert uv_runs(uv, BAO_BASE) == [(BAO_BASE, ["bao-validate", "--flag", "-v", "-vv", "-q", "--quiet", "a b"])]


@pytest.mark.parametrize(
    ("verbosity", "flags"),
    [("-1", ["-q", "--no-progress"]), ("0", ["-q"]), ("1", ["-q"]), ("2", []), ("3", ["--verbose"])],
)
def test_uv_is_as_quiet_as_the_verbosity_asks(recording_stub, verbosity, flags):
    # BAO_BASE_VERBOSITY sets how much uv says: only its errors at 1 and below, more as it rises.
    uv = recording_stub("uv")

    result = run_script("validate", path=uv.environ["PATH"], env={"BAO_BASE_VERBOSITY": verbosity})

    assert result.returncode == 0, result.stdout + result.stderr
    assert uv_flags(uv) == [flags]


def test_uvs_error_is_shown_at_the_default_verbosity(tmp_path):
    # When uv cannot build the environment, the tool never starts, and uv's error says why.
    _, result = run_where_uv_cannot_build(tmp_path)

    assert result.returncode != 0, result.stdout + result.stderr
    assert MISSING_PACKAGE in result.stderr, result.stderr


def test_a_tool_uv_could_not_start_is_reported_by_what_was_observed(tmp_path):
    # pyproject.toml declares the tool, but uv fails before it starts, so the environment holds no entry point. The
    # line after the run says what was observed: the exit code, the entry point that is not there, and the file that
    # declares the tools. Nothing says the tool is unknown.
    root, result = run_where_uv_cannot_build(tmp_path)

    report = (
        f"tool failed with exit code {result.returncode}. There is no {root / '.venv' / 'bin' / 'bao-tool'}. "
        f"Each tool is an entry point declared in {root / 'pyproject.toml'}.\n"
    )
    assert result.returncode != 0, result.stdout + result.stderr
    assert report in result.stderr, result.stderr


def test_run_starts_the_tool_unbuffered(tmp_path):
    # A log that joins a tool's output and its messages holds them in the order they were written: run asks
    # Python for unbuffered streams. The variable is emptied first, as a test runner can set it.
    stub_dir = tmp_path / "stub"
    stub_dir.mkdir()
    seen = tmp_path / "seen"
    uv = stub_dir / "uv"
    uv.write_text(f'#!/usr/bin/env bash\nprintf %s "${{PYTHONUNBUFFERED-unset}}" >"{seen}"\n')
    uv.chmod(0o755)

    result = run_script("validate", path=f"{stub_dir}{os.pathsep}{os.environ['PATH']}", env={"PYTHONUNBUFFERED": ""})

    assert result.returncode == 0, result.stdout + result.stderr
    assert seen.read_text() == "1"


def test_run_slither_runs_its_runner_in_bao_bases_root_environment(tmp_path, recording_stub):
    # `run slither` runs bao-base's slither runner in bao-base's one environment, so the slither it calls is
    # that environment's. Run from a folder of the test's own: the repository slither analyses is the one it
    # is run in.
    uv = recording_stub("uv")
    work = tmp_path / "work"
    work.mkdir()

    result = run_script("slither", path=uv.environ["PATH"], cwd=work)

    assert result.returncode == 0, result.stdout + result.stderr
    assert uv_runs(uv, work) == [(BAO_BASE, ["bao-slither"])]


def test_bin_ruff_runs_the_ruff_of_bao_bases_environment(tmp_path, recording_stub):
    # The editor runs bin/ruff as its ruff, from the repository it has open, with none of `run`'s settings:
    # bin/ruff runs the ruff of bao-base's environment, whose pyproject.toml holds ruff's version and settings.
    uv = recording_stub("uv")
    work = tmp_path / "work"
    work.mkdir()
    editor = {name: value for name, value in os.environ.items() if not name.startswith("BAO_BASE_")}

    result = subprocess.run(
        [str(BAO_BASE / "bin" / "ruff"), "--version"],
        cwd=work,
        capture_output=True,
        text=True,
        env={**editor, "PATH": uv.environ["PATH"]},
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert uv_runs(uv, work) == [(BAO_BASE, ["ruff", "--version"])]


def test_run_without_uv_on_the_path_stops_and_names_uv():
    # With no uv on the PATH, `run` stops and says so: it does not fetch one.
    without_uv = os.pathsep.join(
        folder for folder in os.environ["PATH"].split(os.pathsep) if shutil.which("uv", path=folder) is None
    )

    result = run_script(QUIET_TOOL, path=without_uv)

    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert "uv is not on the PATH" in output, output
    assert "https://docs.astral.sh/uv/" in output, output


def test_the_tools_exit_code_is_runs_exit_code():
    # uv hands the tool's own status to `run`, and `run` exits with it, which is what lets a caller tell a
    # reported regression from a broken tool. `run` also says which tool failed, and with what status.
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
    # A name with no entry point fails. The report names the entry point that is not there, in whichever environment
    # uv uses, and the file that declares the entry points. uv itself names only the program it could not start.
    result = run_script("no-such-tool")

    assert result.returncode != 0
    report = (
        rf"no-such-tool failed with exit code {result.returncode}\. There is no /\S+/bin/bao-no-such-tool\. "
        rf"Each tool is an entry point declared in {re.escape(str(BAO_BASE / 'pyproject.toml'))}\.\n"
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
import subprocess
from pathlib import Path


def test_the_uv_cache_does_not_depend_on_where_a_child_runs(tmp_path):
    said = subprocess.run(["uv", "cache", "dir"], cwd=tmp_path, capture_output=True, text=True, check=True)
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
    root = copy_of_run(tmp_path)
    ran = tmp_path / "ran"
    (root / "bin").mkdir()
    bash_file = root / "bin" / "tool"
    bash_file.write_text(f'#!/usr/bin/env bash\ntouch "{ran}"\n')
    bash_file.chmod(0o755)
    uv = recording_stub("uv")

    result = run_script("tool", path=uv.environ["PATH"], cwd=tmp_path, run=root / "run")

    assert not ran.exists(), result.stdout + result.stderr
    assert uv_runs(uv, tmp_path) == [(root.resolve(), ["bao-tool"])], result.stdout + result.stderr
    assert result.returncode == 0, result.stdout + result.stderr


def test_an_interrupt_is_left_to_the_tool(tmp_path):
    # Ctrl-C reaches the tool and `run` alike. `run` waits for the tool to finish with it, and exits with the tool's
    # status, without a traceback of its own. The tool is the uv `run` starts: a stub that answers the interrupt.
    ready = tmp_path / "ready"
    stub_dir = tmp_path / "stub"
    stub_dir.mkdir()
    uv = stub_dir / "uv"
    body = f"trap 'echo interrupted; exit 3' INT\ntouch \"{ready}\"\nwhile true; do sleep 0.1; done\n"
    uv.write_text("#!/usr/bin/env bash\n" + body)
    uv.chmod(0o755)
    process = subprocess.Popen(
        [str(RUN), "validate"],
        cwd=tmp_path,
        env={**os.environ, "PATH": f"{stub_dir}{os.pathsep}{os.environ['PATH']}"},
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    deadline = time.monotonic() + 30
    while not ready.exists():
        assert process.poll() is None, process.communicate()
        assert time.monotonic() < deadline, "the tool did not start"
        time.sleep(0.05)

    os.killpg(process.pid, signal.SIGINT)
    stdout, stderr = process.communicate(timeout=30)

    assert process.returncode == 3, stdout + stderr
    assert "interrupted" in stdout
    assert "Traceback" not in stderr
