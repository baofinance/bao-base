"""
Tests for how bao-base runs its Python — which uv, which environment, and how a Python bin script's exit
status reaches its caller.

A script that runs and chooses a non-zero exit code has NOT failed to run, and the two must not be
conflated: the status has to reach the caller intact so a wrapper can tell "the tests reported a
regression" from "the tooling broke".
"""

import os
import shutil
import subprocess
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "run"
BAO_BASE = RUN.parent
# duration-of prints usage and exits 2 when given no command. Any bin script with a stable non-1,
# non-zero exit would do; what matters is that the value is distinguishable from a collapsed 1.
USAGE_EXIT_SCRIPT = "duration-of"
USAGE_EXIT_CODE = 2


def run_script(*args: str, path: str = os.environ["PATH"], cwd: Path = BAO_BASE) -> subprocess.CompletedProcess:
    return subprocess.run([str(RUN), *args], cwd=cwd, capture_output=True, text=True, env={**os.environ, "PATH": path})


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


def test_run_runs_the_uv_found_on_the_path(tmp_path):
    # `run` runs a Python script with the uv that uv's installer put on the PATH, and installs none of its own.
    path, calls = stub_uv(tmp_path)

    result = run_script("nothing-python", path=path)

    assert result.returncode == 0, result.stdout + result.stderr
    assert [Path(command[0]).name for _, command in uv_runs(calls, BAO_BASE)] == ["nothing-python.py"]


def test_a_bin_script_runs_in_bao_bases_root_environment(tmp_path):
    # Every bao-base script runs in the one environment built from bao-base's root pyproject.toml.
    path, calls = stub_uv(tmp_path)

    result = run_script("nothing-python", path=path)

    assert result.returncode == 0, result.stdout + result.stderr
    assert [project for project, _ in uv_runs(calls, BAO_BASE)] == [BAO_BASE]


def test_run_slither_runs_its_runner_in_bao_bases_root_environment(tmp_path):
    # `run slither` runs bin/slither in bao-base's one environment, so the slither it calls is that
    # environment's. Run from a folder of the test's own: the repository slither analyses is the one it is
    # run in.
    path, calls = stub_uv(tmp_path)
    work = tmp_path / "work"
    work.mkdir()

    result = run_script("slither", path=path, cwd=work)

    assert result.returncode == 0, result.stdout + result.stderr
    runs = uv_runs(calls, work)
    assert [(project, (work / command[0]).resolve()) for project, command in runs] == [
        (BAO_BASE, BAO_BASE / "bin" / "slither")
    ]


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

    result = run_script("nothing-python", path=without_uv)

    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert "uv is not on the PATH" in output, output


def test_script_exit_code_reaches_run_intact():
    # uv hands the script's own status to `run` rather than substituting one, which is what lets a caller
    # tell a reported regression from a broken tool. `run` itself then reports that status and exits 1
    # (it calls `error`, which exits) — so the code is asserted where it is delivered, in the reported status.
    result = run_script(USAGE_EXIT_SCRIPT)
    assert result.returncode != 0
    assert f"failed with code {USAGE_EXIT_CODE}" in (result.stdout + result.stderr)


def test_a_script_that_ran_is_not_reported_as_having_failed_to_run():
    # The old message asserted a cause it never checked. It fired for every failing pytest run too,
    # claiming the tooling broke when the tests had simply reported failures.
    result = run_script(USAGE_EXIT_SCRIPT)
    assert "Failed to run Python script" not in (result.stdout + result.stderr)


def test_successful_script_still_exits_zero():
    result = run_script("nothing-python")
    assert result.returncode == 0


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
