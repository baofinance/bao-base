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


def stub_uv(tmp_path: Path) -> tuple[str, Path]:
    """A PATH whose first uv records each call's arguments, tab-separated, one call a line, and exits 0;
    and the file it records them in."""
    stub_dir = tmp_path / "stub"
    stub_dir.mkdir()
    calls = tmp_path / "calls"
    stub = stub_dir / "uv"
    stub.write_text(f'#!/usr/bin/env bash\nprintf \'%s\\t\' "$@" >>"{calls}"\necho >>"{calls}"\n')
    stub.chmod(0o755)
    return f"{stub_dir}{os.pathsep}{os.environ['PATH']}", calls


def uv_runs(calls: Path, cwd: Path) -> list[tuple[Path, list[str]]]:
    """Each `uv run --project <folder> <what> ...` the stub recorded: the folder, resolved from the `cwd` run
    was started in, and what uv was asked to run, with its arguments."""
    assert calls.exists(), "the uv first on the PATH was not run"
    runs = []
    for line in calls.read_text().splitlines():
        arguments = line.rstrip("\t").split("\t")
        if "run" in arguments:
            rest = arguments[arguments.index("run") + 1 :]
            assert rest[0] == "--project", line
            runs.append(((cwd / rest[1]).resolve(), rest[2:]))
    return runs


def uv_flags(calls: Path) -> list[list[str]]:
    """The arguments the stub recorded before `run`, for each call that ran something."""
    flags = []
    for line in calls.read_text().splitlines():
        arguments = line.rstrip("\t").split("\t")
        if "run" in arguments:
            flags.append(arguments[: arguments.index("run")])
    return flags


def test_run_runs_the_uv_found_on_the_path(tmp_path):
    # `run` runs a tool with the uv that uv's installer put on the PATH, and installs none of its own.
    path, calls = stub_uv(tmp_path)

    result = run_script("validate", path=path)

    assert result.returncode == 0, result.stdout + result.stderr
    assert [command[0] for _, command in uv_runs(calls, BAO_BASE)] == ["bao-validate"]


def test_a_tool_runs_in_bao_bases_root_environment(tmp_path):
    # Every bao-base tool runs in the one environment built from bao-base's root pyproject.toml.
    path, calls = stub_uv(tmp_path)

    result = run_script("validate", path=path)

    assert result.returncode == 0, result.stdout + result.stderr
    assert [project for project, _ in uv_runs(calls, BAO_BASE)] == [BAO_BASE]


def test_a_name_runs_its_entry_point_with_the_arguments_unchanged(tmp_path):
    # `run <name>` runs the entry point `bao-<name>`, and every argument reaches it as typed, `-v` and `-q`
    # included: `run` takes none of them for itself.
    path, calls = stub_uv(tmp_path)

    result = run_script("validate", "--flag", "-v", "-vv", "-q", "--quiet", "a b", path=path)

    assert result.returncode == 0, result.stdout + result.stderr
    assert uv_runs(calls, BAO_BASE) == [(BAO_BASE, ["bao-validate", "--flag", "-v", "-vv", "-q", "--quiet", "a b"])]


@pytest.mark.parametrize(
    ("verbosity", "flags"),
    [("-1", ["-qq", "--no-progress"]), ("0", ["-qq"]), ("1", ["-q"]), ("2", []), ("3", ["--verbose"])],
)
def test_uv_is_as_quiet_as_the_verbosity_asks(tmp_path, verbosity, flags):
    # BAO_BASE_VERBOSITY sets how much uv says: nothing at 0 and below, more as it rises.
    path, calls = stub_uv(tmp_path)

    result = run_script("validate", path=path, env={"BAO_BASE_VERBOSITY": verbosity})

    assert result.returncode == 0, result.stdout + result.stderr
    assert uv_flags(calls) == [flags]


def test_run_starts_the_tool_unbuffered(tmp_path):
    # A log that joins a tool's output and its messages holds them in the order they were written: run asks
    # Python for unbuffered streams. The variable is emptied first, as a test runner can set it.
    stub_dir = tmp_path / "stub"
    stub_dir.mkdir()
    seen = tmp_path / "seen"
    uv = stub_dir / "uv"
    uv.write_text(f'#!/usr/bin/env bash\nprintf %s "${{PYTHONUNBUFFERED-unset}}" >"{seen}"\n')
    uv.chmod(0o755)

    result = run_script(
        "validate", path=f"{stub_dir}{os.pathsep}{os.environ['PATH']}", env={"PYTHONUNBUFFERED": ""}
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert seen.read_text() == "1"


def test_run_slither_runs_its_runner_in_bao_bases_root_environment(tmp_path):
    # `run slither` runs bao-base's slither runner in bao-base's one environment, so the slither it calls is
    # that environment's. Run from a folder of the test's own: the repository slither analyses is the one it
    # is run in.
    path, calls = stub_uv(tmp_path)
    work = tmp_path / "work"
    work.mkdir()

    result = run_script("slither", path=path, cwd=work)

    assert result.returncode == 0, result.stdout + result.stderr
    assert uv_runs(calls, work) == [(BAO_BASE, ["bao-slither"])]


def test_bin_ruff_runs_the_ruff_of_bao_bases_environment(tmp_path):
    # The editor runs bin/ruff as its ruff, from the repository it has open, with none of `run`'s settings:
    # bin/ruff runs the ruff of bao-base's environment, whose pyproject.toml holds ruff's version and settings.
    path, calls = stub_uv(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    editor = {name: value for name, value in os.environ.items() if not name.startswith("BAO_BASE_")}

    result = subprocess.run(
        [str(BAO_BASE / "bin" / "ruff"), "--version"],
        cwd=work,
        capture_output=True,
        text=True,
        env={**editor, "PATH": path},
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert uv_runs(calls, work) == [(BAO_BASE, ["ruff", "--version"])]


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
    # A name with neither an entry point nor a bash tool in bin/ fails, and the report names it. uv itself says
    # nothing at the default verbosity, so `run` must.
    result = run_script("no-such-tool")

    assert result.returncode != 0
    assert "no tool named no-such-tool" in result.stderr, result.stdout + result.stderr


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


# A name with a bash file in bin/ runs that file in a bash of its own, which loads bin/run/logging first. These tests
# run a copy of the starter, in a folder holding a bash tool of the test's own.


def bao_base_with_bash_tools(tmp_path: Path, tools: dict[str, str]) -> Path:
    """A copy of bao-base's starter, what its bash path loads, and the package it logs with, holding the bash
    `tools` in its bin/; and the path of its `run`."""
    root = tmp_path / "bao-base"
    shutil.copytree(BAO_BASE / "bin" / "run", root / "bin" / "run")
    shutil.copytree(BAO_BASE / "tool" / "src" / "bao_base", root / "tool" / "src" / "bao_base")
    shutil.copy2(RUN, root / "run")
    for name, body in tools.items():
        tool = root / "bin" / name
        tool.write_text("#!/usr/bin/env bash\n" + body)
        tool.chmod(0o755)
    return root / "run"


def test_a_bash_tool_stops_at_its_first_failing_command(tmp_path):
    # A bash tool that sets -e stops at the first command that fails, and `run` passes its status on: a
    # failure partway through is not lost behind the commands after it.
    run = bao_base_with_bash_tools(tmp_path, {"failing": 'set -euo pipefail\nfalse\necho "after the failure"\n'})

    result = run_script("failing", run=run, cwd=tmp_path)

    assert "after the failure" not in result.stdout, result.stdout + result.stderr
    assert result.returncode == 1, result.stdout + result.stderr


def test_a_bash_tool_can_log_warn_and_error(tmp_path):
    # A bash tool keeps the functions bin/run/logging gives it, and `error` still stops it.
    body = 'log "a log line"\nwarn "a warning"\nerror "an error"\necho "after the error"\n'
    run = bao_base_with_bash_tools(tmp_path, {"logging-tool": body})

    result = run_script("logging-tool", run=run, cwd=tmp_path, env={"BAO_BASE_VERBOSITY": "0"})

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "a log line" in output, output
    assert "a warning" in output, output
    assert "an error" in output, output
    assert "after the error" not in output


def test_a_bash_tool_gets_its_arguments_unchanged(tmp_path):
    run = bao_base_with_bash_tools(tmp_path, {"arguments": "printf '<%s>' \"$@\"\n"})

    result = run_script("arguments", "a", "b c", "-v", "-q", run=run, cwd=tmp_path)

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.endswith("<a><b c><-v><-q>"), result.stdout


def test_a_bash_tool_finds_bao_bases_folders(tmp_path):
    # The bash tools reach bao-base through BAO_BASE_DIR and BAO_BASE_BIN_DIR.
    run = bao_base_with_bash_tools(tmp_path, {"folders": 'test -x "$BAO_BASE_DIR/run"\ntest -d "$BAO_BASE_BIN_DIR/run"\n'})

    result = run_script("folders", run=run, cwd=tmp_path)

    assert result.returncode == 0, result.stdout + result.stderr


def test_an_interrupt_is_left_to_the_tool(tmp_path):
    # Ctrl-C reaches the tool and `run` alike. `run` waits for the tool to finish with it, and exits with the tool's
    # status, without a traceback of its own.
    ready = tmp_path / "ready"
    body = "trap 'echo interrupted; exit 3' INT\ntouch \"$1\"\nwhile true; do sleep 0.1; done\n"
    run = bao_base_with_bash_tools(tmp_path, {"waiting": body})
    process = subprocess.Popen(
        [str(run), "waiting", str(ready)],
        cwd=tmp_path,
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
