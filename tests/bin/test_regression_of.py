"""End-to-end tests for regression-of — the wrapper that checks a run's regression metric
against the committed baseline and updates it only on a change.

`regression-of <type>` is run as a subprocess against a stub `run` (installed via BAO_BASE_DIR,
exactly the seam production uses) that prints a canned log for the type and exits with a chosen code.
The REAL `extract_<type>`/`compare_<type>` modules process that log, so this exercises the true
pipeline: gas has a compare script (tolerance/ratchet); sizes has an extract script but no compare
script (exact-match fallback); a type with neither uses the raw log and exact-match.

The baseline states (present / working-copy deleted / staged deletion / never tracked) and the
"offer git, never run it" rule are covered at the unit level in test_ratchet.py; here they are checked
through the wrapper only far enough to prove it resolves up front and fails fast.
"""

import json
import os
import pathlib
import signal
import subprocess
import sys
import tempfile

REGRESSION_OF = pathlib.Path(sys.executable).parent / "bao-regression-of"

# A real gas table (as `run gas` would print it); extract-gas takes the Max column.
GAS_LOG = (
    "| src/minter/Minter_v3.sol:Minter_v3 Contract |                 |        |        |        |         |\n"
    "| Function Name                                | Min             | Avg    | Median | Max    | # Calls |\n"
    "| mintPeggedToken                              | 50000           | 60000  | 55000  | 80000  | 100     |\n"
    "| collateralRatio                              | 1000            | 1200   | 1100   | 1500   | 50      |\n"
)
# The same, with mintPeggedToken's Max raised far past tolerance -> a breach the merge must flag.
GAS_LOG_REGRESSED = GAS_LOG.replace("80000  | 100", "200000 | 100")
# A Contract table with no "Function Name" header: extract-gas raises -> exits non-zero.
MALFORMED_GAS_LOG = "| src/X.sol:X Contract |  |  |  |  |  |\n| foo | 1 | 2 | 3 | 4 | 5 |\n"
# A real sizes table; sizes has an extract script but NO compare-sizes.py, so it takes the fallback.
SIZES_LOG = (
    "| Contract | Runtime Size (B) | Runtime Margin (B) | Initcode Size (B) | Initcode Margin (B) |\n"
    "| MinimalStub | 1,828 | 23 | 2,295 | 500 |\n"
    "| OzStyleStub | 4,350 | 50 | 4,454 | 600 |\n"
)


def _git(base: pathlib.Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=base, check=True, capture_output=True)


def _init_repo(base: pathlib.Path) -> None:
    _git(base, "init", "-q")


def run_regression_of(base: pathlib.Path, regression_type: str, log: str, exit_code: int = 0):
    """Run regression-of.py <type> against a stub `run` that prints `log` and exits `exit_code`.

    Pointing BAO_BASE_DIR at the stub is the seam production uses — the wrapper invokes
    "$BAO_BASE_DIR/run" either way — so the real dispatch path is exercised.
    """
    stub = base / "run"
    stub.write_text(f"#!/usr/bin/env bash\ncat <<'LOG'\n{log}LOG\nexit {exit_code}\n")
    stub.chmod(0o755)
    return subprocess.run(
        [str(REGRESSION_OF), regression_type],
        cwd=base,
        env=dict(os.environ, BAO_BASE_DIR=str(base)),
        capture_output=True,
        text=True,
    )


def run_regression_of_against(base: pathlib.Path, run, regression_type: str, *arguments: str):
    """Run regression-of <type> [arguments...] in `base`, a git repository, against `run`, a recording stub of `run`."""
    return subprocess.run(
        [str(REGRESSION_OF), regression_type, *arguments],
        cwd=base,
        env=dict(os.environ, BAO_BASE_DIR=str(run.folder)),
        capture_output=True,
        text=True,
    )


def _repository(tmp_path: pathlib.Path) -> pathlib.Path:
    """An empty git repository in `tmp_path`, beside the recording stubs."""
    base = tmp_path / "repository"
    base.mkdir()
    _init_repo(base)
    return base


def _one_error(stderr: str) -> list[str]:
    """The lines of the one error record `stderr` holds, without their indentation; fails when it holds more."""
    first, *further = stderr.splitlines()
    assert first.startswith("ERROR "), stderr
    assert all(line.startswith("      ") for line in further), stderr
    return [line[6:] for line in further]


# ── gas: the compare-script (tolerance/ratchet) path ─────────────────────────


def test_gas_first_generation_writes_the_extracted_baseline():
    # No baseline yet -> every row is new -> written, and the run fails until it is committed.
    with tempfile.TemporaryDirectory() as directory:
        base = pathlib.Path(directory)
        _init_repo(base)
        result = run_regression_of(base, "gas", GAS_LOG)
        recorded = base / "regression" / "gas.txt"
        assert recorded.exists()
        assert "mintPeggedToken" in recorded.read_text()
        assert result.returncode == 1


def test_gas_no_change_holds_and_leaves_the_working_copy_untouched():
    # A held run must not rewrite the file: an uncommitted edit to the working copy survives, because
    # the baseline is the index and the merge writes only on a change.
    with tempfile.TemporaryDirectory() as directory:
        base = pathlib.Path(directory)
        _init_repo(base)
        run_regression_of(base, "gas", GAS_LOG)
        _git(base, "add", "regression/gas.txt")
        _git(base, "commit", "-q", "-m", "baseline")
        recorded = base / "regression" / "gas.txt"
        recorded.write_text(recorded.read_text() + "# uncommitted edit\n")

        result = run_regression_of(base, "gas", GAS_LOG)
        assert result.returncode == 0
        assert "# uncommitted edit" in recorded.read_text()
        assert result.stderr.splitlines() == ["INFO  No changes detected in regression/gas.txt"]


def test_gas_change_is_written_and_reported():
    # The change is one error: what changed, then the merge's report.
    with tempfile.TemporaryDirectory() as directory:
        base = pathlib.Path(directory)
        _init_repo(base)
        run_regression_of(base, "gas", GAS_LOG)
        _git(base, "add", "regression/gas.txt")
        _git(base, "commit", "-q", "-m", "baseline")

        result = run_regression_of(base, "gas", GAS_LOG_REGRESSED)
        assert result.returncode == 1
        error = _one_error(result.stderr)
        assert error[0] == (
            "The regression file regression/gas.txt changed. Review and commit it if the change is expected, or fix "
            "the cause."
        )
        assert any("mintPeggedToken" in line for line in error[1:]), result.stderr
        assert "200000" in (base / "regression" / "gas.txt").read_text()


def test_gas_staged_deletion_fails_fast_before_the_run():
    with tempfile.TemporaryDirectory() as directory:
        base = pathlib.Path(directory)
        _init_repo(base)
        run_regression_of(base, "gas", GAS_LOG)
        _git(base, "add", "regression/gas.txt")
        _git(base, "commit", "-q", "-m", "baseline")
        (base / "regression" / "gas.txt").unlink()
        _git(base, "add", "regression/gas.txt")  # stage the deletion

        result = run_regression_of(base, "gas", GAS_LOG)
        assert result.returncode == 1
        assert "git restore --staged --worktree regression/gas.txt" in result.stderr
        assert "Minter_v3" not in result.stdout  # fail-fast: the run never happened


# ── run and extract failures stop the pipeline ───────────────────────────────


def test_run_failure_is_reported_and_stops_before_writing():
    # regression-of exits with the run's status, as the run would on its own
    with tempfile.TemporaryDirectory() as directory:
        base = pathlib.Path(directory)
        _init_repo(base)
        result = run_regression_of(base, "gas", GAS_LOG, exit_code=3)
        assert result.returncode == 3
        assert _one_error(result.stderr) == [
            "gas failed (exit code 3). Fix the failing tests before running regression."
        ]
        assert not (base / "regression" / "gas.txt").exists()


def test_a_run_a_signal_ended_ends_regression_of_by_that_signal(tmp_path):
    # nothing is extracted or written, and regression-of says nothing of it: the signal is the report
    base = _repository(tmp_path)
    (base / "run").write_text("#!/usr/bin/env bash\nkill -TERM $$\n")
    (base / "run").chmod(0o755)

    result = subprocess.run(
        [str(REGRESSION_OF), "gas"],
        cwd=base,
        env=dict(os.environ, BAO_BASE_DIR=str(base)),
        capture_output=True,
        text=True,
    )

    assert result.returncode == -signal.SIGTERM, result.stderr
    assert result.stderr == ""
    assert not (base / "regression" / "gas.txt").exists()


def test_extract_failure_is_reported():
    # One error: what failed, then the extract's own standard error.
    with tempfile.TemporaryDirectory() as directory:
        base = pathlib.Path(directory)
        _init_repo(base)
        result = run_regression_of(base, "gas", MALFORMED_GAS_LOG)
        assert result.returncode == 1
        error = _one_error(result.stderr)
        assert error[0].startswith("extract-gas failed (exit 1)"), result.stderr
        assert any(line.startswith("Traceback") for line in error[1:]), result.stderr


def test_a_run_naming_no_type_is_refused_with_the_usage():
    result = subprocess.run([str(REGRESSION_OF)], capture_output=True, text=True)
    assert result.returncode == 2
    assert result.stderr.startswith("usage: bao-regression-of "), result.stderr
    assert "the following arguments are required: type" in result.stderr


def test_the_arguments_after_the_type_reach_the_run_flags_included(tmp_path, recording_stub):
    # forge's flags follow the type, and are the run's, not regression-of's.
    run = recording_stub("run")
    run_regression_of_against(_repository(tmp_path), run, "faketype", "--no-match-contract", "X", "-vv")
    assert run.calls() == [["faketype", "--no-match-contract", "X", "-vv"]]


# ── the fallback paths: no compare script (sizes), and no extract script either ──


def test_sizes_uses_the_exact_match_fallback():
    # sizes has an extract script but no compare-sizes.py -> any difference is a change; an identical
    # re-run holds.
    with tempfile.TemporaryDirectory() as directory:
        base = pathlib.Path(directory)
        _init_repo(base)
        # the sizes build's artifacts, from which extract-sizes reads each row's source
        for name in ("MinimalStub", "OzStyleStub"):
            artifact = base / "out" / "_sizes" / f"{name}.sol" / f"{name}.json"
            artifact.parent.mkdir(parents=True)
            artifact.write_text(
                json.dumps({"metadata": {"settings": {"compilationTarget": {f"src/{name}.sol": name}}}})
            )
        first = run_regression_of(base, "sizes", SIZES_LOG)
        recorded = base / "regression" / "sizes.txt"
        assert recorded.exists()
        assert "MinimalStub" in recorded.read_text()
        assert first.returncode == 1

        _git(base, "add", "regression/sizes.txt")
        _git(base, "commit", "-q", "-m", "baseline")
        held = run_regression_of(base, "sizes", SIZES_LOG)
        assert held.returncode == 0


def test_type_without_an_extract_script_uses_the_raw_log():
    # A type with no extract script uses the raw run log as its extract (and, with no compare script,
    # exact-match) - both fallbacks in one.
    with tempfile.TemporaryDirectory() as directory:
        base = pathlib.Path(directory)
        _init_repo(base)
        result = run_regression_of(base, "faketype", "raw output line\n")
        recorded = base / "regression" / "faketype.txt"
        assert recorded.exists()
        assert "raw output line" in recorded.read_text()
        assert result.returncode == 1


# ── plumbing ─────────────────────────────────────────────────────────────────


def test_inner_output_is_passed_through():
    with tempfile.TemporaryDirectory() as directory:
        base = pathlib.Path(directory)
        _init_repo(base)
        result = run_regression_of(base, "gas", GAS_LOG)
        assert "Minter_v3" in result.stdout  # the run's log reached the console


def test_only_the_regression_file_and_its_log_remain():
    with tempfile.TemporaryDirectory() as directory:
        base = pathlib.Path(directory)
        _init_repo(base)
        run_regression_of(base, "gas", GAS_LOG)
        assert sorted(p.name for p in (base / "regression").iterdir()) == ["gas.log", "gas.txt"]


# ── how the run is shown and kept ────────────────────────────────────────────
# The run writes to a terminal when regression-of does, so forge prints its colours and progress lines as it does run
# on its own. The log keeps the text the terminal shows, with what the run prints on standard error, and the extract
# reads it.


def test_the_run_writes_to_a_terminal_when_regression_of_writes_to_one(tmp_path, recording_stub, terminal):
    run = recording_stub("run", reports_its_terminal=True)
    base = _repository(tmp_path)

    terminal.run([str(REGRESSION_OF), "faketype"], base, dict(os.environ, BAO_BASE_DIR=str(run.folder)))

    log = (base / "regression" / "faketype.log").read_text()
    assert "stdout is a terminal: True" in log, log
    assert "stderr is a terminal: True" in log, log


def test_the_runs_log_holds_its_output_as_text(tmp_path, recording_stub):
    # no colour codes, and a line the run redrew in place is kept as it was last drawn
    run = recording_stub("run", stdout="\x1b[1;32mraw output line\x1b[0m\ncounting 1\rcounting 2\rcounted\n")
    base = _repository(tmp_path)

    run_regression_of_against(base, run, "faketype")

    assert (base / "regression" / "faketype.log").read_text() == "raw output line\ncounted\n"


def test_the_extract_reads_past_what_the_run_prints_on_standard_error(tmp_path, recording_stub):
    # the log holds the line the run prints on standard error, and gas's metric is the one its table alone gives
    run = recording_stub("run", stdout=GAS_LOG, stderr="INFO  Running: gas\n")
    base = _repository(tmp_path)
    alone = tmp_path / "the table alone"
    alone.mkdir()
    _init_repo(alone)

    run_regression_of_against(base, run, "gas")
    run_regression_of(alone, "gas", GAS_LOG)

    assert "INFO  Running: gas\n" in (base / "regression" / "gas.log").read_text()
    assert (base / "regression" / "gas.txt").read_text() == (alone / "regression" / "gas.txt").read_text()


def test_a_run_again_replaces_its_log(tmp_path, recording_stub):
    run = recording_stub("run", stdout="this run\n")
    base = _repository(tmp_path)
    (base / "regression").mkdir()
    (base / "regression" / "faketype.log").write_text("from an earlier run\n")

    run_regression_of_against(base, run, "faketype")

    assert (base / "regression" / "faketype.log").read_text() == "this run\n"
