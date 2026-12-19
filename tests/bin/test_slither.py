"""
Tests for the slither runner `yarn slither` starts: how it calls slither, and what it makes of the answer.

A stub `slither` first on the PATH stands in for the real one. It records what it was given, and answers with
the output and status a test asks for.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

from bao_base import BAO_BASE

RUNNER = Path(sys.executable).parent / "bao-slither"

STUB_SLITHER = """#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

if sys.argv[1:] == ["--version"]:
    print("0.11.3")
    sys.exit(0)
Path(os.environ["STUB_SLITHER_CALL"]).write_text(json.dumps({
    "arguments": sys.argv[1:],
    "environment": {name: os.environ.get(name) for name in ("PYTHONHASHSEED", "FOUNDRY_OUT", "FOUNDRY_CACHE_PATH")},
    "stale": sorted(str(path) for path in Path(".").glob("*/_slither/stale")),
}))
sys.stdout.write(os.environ["STUB_SLITHER_OUTPUT"])
sys.exit(int(os.environ["STUB_SLITHER_STATUS"]))
"""


def run_slither(tmp_path: Path, *arguments: str, output: str = "", status: int = 0):
    """Run the runner in a repository folder of the test's own, against the stub. The folder holds what an earlier
    run left: a file in each of slither's build folders, and a log. Returns the run, what the stub was given, and the
    repository folder."""
    stub_dir = tmp_path / "stub"
    stub_dir.mkdir()
    stub = stub_dir / "slither"
    stub.write_text(STUB_SLITHER)
    stub.chmod(0o755)
    call = tmp_path / "call.json"
    work = tmp_path / "work"
    work.mkdir()
    for folder in ("out", "cache"):
        (work / folder / "_slither").mkdir(parents=True)
        (work / folder / "_slither" / "stale").write_text("from an earlier run")
    (work / "tmp").mkdir()
    (work / "tmp" / "slither.log").write_text("from an earlier run\n")
    result = subprocess.run(
        [str(RUNNER), *arguments],
        cwd=work,
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "PATH": f"{stub_dir}{os.pathsep}{os.environ['PATH']}",
            "STUB_SLITHER_CALL": str(call),
            "STUB_SLITHER_OUTPUT": output,
            "STUB_SLITHER_STATUS": str(status),
        },
    )
    assert call.exists(), result.stdout + result.stderr
    return result, json.loads(call.read_text()), work


def test_slither_analyses_the_repository_with_bao_bases_settings(tmp_path):
    # slither analyses the folder it is run in, with bao-base's slither.config.json, failing on any finding,
    # filtering out the repository's own dependencies by an anchored path, and the caller's arguments last.
    _, call, work = run_slither(tmp_path, "--json", "-")

    assert call["arguments"] == [
        ".",
        "--config",
        str(BAO_BASE / "slither.config.json"),
        "--foundry-out-directory",
        "out/_slither",
        "--filter-paths",
        f"BaoFixedOwnable,{work.resolve()}/lib",
        "--fail-pedantic",
        "--json",
        "-",
    ]


def test_slither_reads_its_artifacts_from_the_folder_forge_builds_into(tmp_path):
    # crytic_compile builds with forge, which honours FOUNDRY_OUT, then reads back from
    # --foundry-out-directory: the two name one folder.
    _, call, _ = run_slither(tmp_path)

    arguments = call["arguments"]
    assert arguments[arguments.index("--foundry-out-directory") + 1] == call["environment"]["FOUNDRY_OUT"]


def test_slither_builds_into_its_own_emptied_folders_under_out_and_cache(tmp_path):
    # `forge clean` empties the out and cache folders it is given, so slither is given folders of its own,
    # under the ones each repository already ignores, emptied before it starts.
    _, call, _ = run_slither(tmp_path)

    assert call["environment"]["FOUNDRY_OUT"] == "out/_slither"
    assert call["environment"]["FOUNDRY_CACHE_PATH"] == "cache/_slither"
    assert call["stale"] == []


def test_slither_runs_with_a_fixed_hash_seed(tmp_path):
    # A fixed hash seed makes slither's analysis the same on every platform.
    _, call, _ = run_slither(tmp_path)

    assert call["environment"]["PYTHONHASHSEED"] == "0"


def test_slithers_own_failure_is_the_runs_status(tmp_path):
    # slither's status, a finding's included, is the run's.
    result, _, _ = run_slither(tmp_path, status=3)

    assert result.returncode == 3, result.stdout + result.stderr


def test_a_parse_error_fails_a_run_slither_passed(tmp_path):
    # slither reports a source it cannot parse as an ERROR line, analyses what is left, and can exit 0: the run
    # fails, with one error whose further lines are slither's, written in the palette's colours alone.
    result, _, _ = run_slither(tmp_path, output="INFO:Slither:ok\nERROR:Slither:cannot parse A.sol\n")

    assert result.returncode == 1, result.stdout + result.stderr
    error = result.stderr.splitlines()[1:]
    assert error[0].startswith("ERROR "), result.stderr
    assert error[-1] == "      ERROR:Slither:cannot parse A.sol"
    assert "\x1b" not in result.stderr


def test_a_clean_run_passes_and_shows_slithers_output(tmp_path):
    # A run slither passes, with no ERROR line, passes, and slither's output is shown, after its version.
    result, _, _ = run_slither(tmp_path, output="INFO:Slither:. analyzed (1 contracts), 0 result(s) found\n")

    assert result.returncode == 0, result.stdout + result.stderr
    assert "0 result(s) found" in result.stdout
    assert result.stderr.splitlines() == ["INFO  slither 0.11.3"]


def test_a_coloured_error_line_still_fails_the_run(tmp_path):
    # slither colours its lines when it writes to a terminal: the check for an ERROR line reads the text
    result, _, _ = run_slither(tmp_path, output="\x1b[31mERROR:Slither:cannot parse A.sol\x1b[0m\n")

    assert result.returncode == 1, result.stdout + result.stderr
    assert result.stderr.splitlines()[-1] == "      ERROR:Slither:cannot parse A.sol", result.stderr


# ── how slither's output is shown and kept ────────────────────────────────────────────────────────
# slither writes to a terminal when the runner does, so it prints its colours as it does run on its own. Its output is
# kept as text in tmp/slither.log, replaced each run, which the check for an ERROR line reads.


def test_slither_writes_to_a_terminal_when_the_runner_writes_to_one(tmp_path, recording_stub, terminal):
    slither = recording_stub("slither", version="0.11.3", reports_its_terminal=True)
    work = tmp_path / "work"
    work.mkdir()

    status, received = terminal.run([str(RUNNER)], work, slither.environ)

    assert status == 0, received
    assert "stdout is a terminal: True" in received
    assert "stderr is a terminal: True" in received


def test_slithers_output_is_kept_in_tmp_slither_log(tmp_path):
    # the log of the run before is replaced
    result, _, work = run_slither(tmp_path, output="INFO:Slither:\x1b[32m. analyzed (3 contracts)\x1b[0m\n")

    assert result.returncode == 0, result.stdout + result.stderr
    assert (work / "tmp" / "slither.log").read_text() == "INFO:Slither:. analyzed (3 contracts)\n"
