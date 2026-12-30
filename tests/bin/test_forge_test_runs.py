"""Tests for the forge runs `run test`, `run gas` and `run coverage` make, built by forge_test_runs: the
command each run hands forge, the environment every run gets - so that no project's foundry.toml has to
carry it - and what reaches forge when an entry point is run.

The command is built by a function and tested as a value. Each entry point is then run from a throwaway
working directory with a stub `forge` first on PATH, which records the environment and the arguments it
was called with instead of running anything. Each test names the single behaviour it verifies.
"""

import json
import os
import pathlib
import signal
import subprocess
import sys
import tomllib
from collections.abc import Mapping

import pytest

from bao_base import forge_test_runs

# The folder of the environment's commands, which holds each run's entry point, `bao-<run>`.
_ENTRY_POINTS = pathlib.Path(sys.executable).parent
_RUNS = ["test", "gas", "coverage"]
_INVARIANT_SETTINGS = ("FOUNDRY_INVARIANT_FAIL_ON_REVERT", "FOUNDRY_INVARIANT_RUNS", "FOUNDRY_INVARIANT_DEPTH")
_EVERY_RUN = [
    "--gas-limit",
    "18446744073709551615",
    "--disable-block-gas-limit",
    "--no-dynamic-test-linking",
    "--nmp",
    "script/**/*.t.sol",
]

# answers `forge config --json` with a broadcast folder named `broadcast`, and `forge --version` as forge 1.10.1 does,
# recording neither; records each other call forge gets - its environment and its arguments, and what the run had made
# for it - as a
# line of JSON, prints a line, writes the results STUB_FORGE_RESULTS holds where --json-file says
# (STUB_FORGE_RERUN_RESULTS from its second call on, when set), writes the reads STUB_FORGE_CHECK holds as a
# check named `gold` would, runs nothing, and exits with the status STUB_FORGE_STATUS names, or
# STUB_FORGE_RERUN_STATUS from its second call on
_STUB_FORGE = """#!/usr/bin/env bash
if [[ "$1 $2" == "config --json" ]]; then echo '{"broadcast": "broadcast"}'; exit 0; fi
if [[ "$*" == "--version" ]]; then echo "forge Version: 1.10.1"; exit 0; fi
if [[ "$1" == "inspect" ]]; then printf 'Error: No contract found with the name `%s`\\n' "$2" >&2; exit 1; fi
python3 - "$@" <<'EOF'
import json, os, shutil, sys
argv = sys.argv[1:]
folder = os.environ.get("BAO_CHECK_FOLDER", "")
with open(os.environ["STUB_FORGE_RECORD"], "a") as record:
    record.write(json.dumps({
        "env": dict(os.environ),
        "argv": argv,
        "results_exists": os.path.isdir("results"),
        "logs_root_exists": os.path.isdir(os.environ.get("BAO_DEPLOYMENT_LOGS_ROOT", "")),
        "listing": open(os.environ["BAO_CHECK_LISTING"]).read() if os.environ.get("BAO_CHECK_LISTING") else None,
        "checks_left": sorted(os.listdir(folder)) if folder and os.path.isdir(folder) else None,
    }) + "\\n")
print("the stub forge ran")
calls = sum(1 for _ in open(os.environ["STUB_FORGE_RECORD"]))
results = os.environ.get("STUB_FORGE_RESULTS")
if calls > 1 and os.environ.get("STUB_FORGE_RERUN_RESULTS"):
    results = os.environ["STUB_FORGE_RERUN_RESULTS"]
if "--json-file" in argv and results:
    shutil.copy(results, argv[argv.index("--json-file") + 1])
if os.environ.get("STUB_FORGE_CHECK"):
    os.makedirs(os.path.join(folder, "gold"))
    for name, lines in json.loads(os.environ["STUB_FORGE_CHECK"]).items():
        with open(os.path.join(folder, "gold", name), "w") as read:
            read.write("\\n".join(lines) + "\\n")
EOF
if [[ $(wc -l <"$STUB_FORGE_RECORD") -gt 1 ]]; then exit "${STUB_FORGE_RERUN_STATUS:-0}"; fi
exit "${STUB_FORGE_STATUS:-0}"
"""


def _forge_saw(
    tmp_path: pathlib.Path,
    run: str,
    arguments: list[str] = [],
    env: dict[str, str] | None = None,
    status: int = 0,
    results: dict | None = None,
    rerun_status: int = 0,
    rerun_results: dict | None = None,
) -> dict:
    """Run bin/<run> with `arguments`, `env` set in its environment and a stub forge on PATH that exits with
    `status` (`rerun_status` from its second call on) and writes `results` (`rerun_results` from its second
    call on, when given), the JSON forge's --json-file writes, where the run asks; what forge's first call was called with, every call as "calls", the run's
    own exit status as "status" and what it printed as "stderr". The invariant settings are absent from the
    environment unless `env` sets them, so the test's shell does not leak into the result."""
    stub_dir = tmp_path / "stub"
    stub_dir.mkdir(exist_ok=True)
    stub = stub_dir / "forge"
    stub.write_text(_STUB_FORGE)
    stub.chmod(0o755)
    record = tmp_path / f"{run}.json"
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    process_env = {name: value for name, value in os.environ.items() if name not in _INVARIANT_SETTINGS}
    process_env.update(env or {})
    process_env["PATH"] = f"{stub_dir}{os.pathsep}{os.environ['PATH']}"
    process_env["STUB_FORGE_RECORD"] = str(record)
    process_env["STUB_FORGE_STATUS"] = str(status)
    process_env["STUB_FORGE_RERUN_STATUS"] = str(rerun_status)
    if results is not None:
        results_file = tmp_path / "results.json"
        results_file.write_text(json.dumps(results))
        process_env["STUB_FORGE_RESULTS"] = str(results_file)
    if rerun_results is not None:
        rerun_results_file = tmp_path / "rerun-results.json"
        rerun_results_file.write_text(json.dumps(rerun_results))
        process_env["STUB_FORGE_RERUN_RESULTS"] = str(rerun_results_file)
    result = subprocess.run(
        [str(_ENTRY_POINTS / f"bao-{run}"), *arguments],
        cwd=work,
        env=process_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert record.exists(), result.stdout + result.stderr
    calls = [json.loads(line) for line in record.read_text().splitlines()]
    return calls[0] | {"status": result.returncode, "calls": calls, "stderr": result.stderr}


def _results(**suites: Mapping[str, str | None]) -> dict:
    """forge's results file for `suites`, each a suite's name to its tests' failure reasons, None for a pass."""
    return {
        suite: {
            "duration": {"secs": 0, "nanos": 0},
            "test_results": {
                test: {"status": "Failure" if reason else "Success", "reason": reason} for test, reason in tests.items()
            },
            "warnings": [],
        }
        for suite, tests in suites.items()
    }


# the ways a provider failure reads, in forge's words: its JSON-RPC error, forge's retries exhausted on its
# refusals, the fork backend's read failing, and a request that got no answer: its connection reset, or timed out
_A_PROVIDERS_ERROR = (
    "vm.createSelectFork: could not instantiate forked environment with provider mainnet.infura.io; server "
    "returned an error response: error code -32603: precondition failure"
)
_RETRIES_EXHAUSTED = 'Max retries exceeded HTTP error 429 with body: {"code":-32005,"message":"Too Many Requests"}'
_A_READ_FAILED = "sharedbackend: Failed to send/recv `basic`"
_A_CONNECTION_RESET = (
    "vm.createSelectFork: could not instantiate forked environment with provider eth-mainnet.g.alchemy.com; failed to "
    "retrieve chain ID from fork endpoint; MPP HTTP request to https://eth-mainnet.g.alchemy.com/ failed: HTTP request "
    "failed: error sending request: error sending request: client error (Connect): Connection reset by peer (os error 104)"
)
_A_REQUEST_TIMED_OUT = (
    "vm.createFork: failed to get transaction 0xd8e3; could not get transaction 0xd8e3; MPP HTTP request to "
    "https://eth-mainnet.g.alchemy.com/ failed: HTTP request failed: error sending request: error sending request: "
    "operation timed out"
)
_AN_ASSERTION = "assertion failed: 1 != 2"
_A_REVERT = "revert: boom"


# ── command: what each run is for, as the arguments it hands forge ──
def test_the_test_run_keeps_its_build_cache_and_summarises():
    assert forge_test_runs.command("test", {}, []) == [
        "forge",
        "test",
        "-v",
        *_EVERY_RUN,
        "--deny",
        "never",
        "--summary",
        "--json-file",
        "tmp/forge-test-results.json",
    ]


def test_the_gas_run_measures_in_isolation_on_its_own_cache_and_fails_on_a_warning():
    assert forge_test_runs.command("gas", {}, []) == [
        "forge",
        "test",
        "-s",
        "--out",
        "out/_gas",
        "--cache-path",
        "cache/_gas",
        *_EVERY_RUN,
        "--no-match-test",
        "_notInGasReport",
        "--isolate",
        "--gas-report",
        "--fuzz-seed",
        "1",
        "--fuzz-runs",
        "64",
        "--deny",
        "warnings",
    ]


def test_the_coverage_run_pins_its_seed_and_reports_both_ways():
    assert forge_test_runs.command("coverage", {}, []) == [
        "forge",
        "coverage",
        "-v",
        *_EVERY_RUN,
        "--fuzz-seed",
        "1",
        "--report",
        "summary",
        "--report",
        "lcov",
        "--deny",
        "never",
    ]


@pytest.mark.parametrize("run", _RUNS)
def test_every_run_lifts_the_block_gas_limit(run):
    # a forked test takes the forked block's gas limit, which one call running a whole deploy or upgrade
    # exceeds; lifted by the run and never in foundry.toml, where it would reach a script's simulation
    assert "--disable-block-gas-limit" in forge_test_runs.command(run, {}, [])


@pytest.mark.parametrize("run", _RUNS)
def test_verbosity_follows_bao_base_verbosity(run):
    command = forge_test_runs.command(run, {"BAO_BASE_VERBOSITY": "3"}, [])
    assert "-vvv" in command
    assert "-v" not in command and "-s" not in command


@pytest.mark.parametrize("run", _RUNS)
def test_a_callers_arguments_follow_the_runs_own(run):
    assert forge_test_runs.command(run, {}, ["--match-contract", "X"])[-2:] == ["--match-contract", "X"]


# ── the entry points: what reaches forge ──
@pytest.mark.parametrize("run", _RUNS)
def test_forge_is_called_with_the_runs_command(tmp_path, run):
    seen = _forge_saw(tmp_path, run, ["--match-contract", "X"])
    assert seen["argv"] == forge_test_runs.command(run, {}, ["--match-contract", "X"])[1:]


@pytest.mark.parametrize("run", _RUNS)
def test_forges_exit_status_is_the_runs(tmp_path, run):
    assert _forge_saw(tmp_path, run, status=3)["status"] == 3


@pytest.mark.parametrize("run", _RUNS)
def test_the_results_folder_exists_before_forge_runs(tmp_path, run):
    # tests write their regression output under results/, which forge's fs_permissions allow but do not create
    assert _forge_saw(tmp_path, run)["results_exists"]


@pytest.mark.parametrize("run", ["gas", "coverage"])
def test_a_deploying_test_logs_under_a_folder_the_run_makes_and_removes(tmp_path, run):
    seen = _forge_saw(tmp_path, run)
    logs_root = seen["env"]["BAO_DEPLOYMENT_LOGS_ROOT"]
    assert logs_root.startswith("tmp/") and seen["logs_root_exists"], logs_root
    assert not (tmp_path / "work" / logs_root).exists()


def test_the_test_run_names_no_folder_for_deployment_logs(tmp_path):
    assert "BAO_DEPLOYMENT_LOGS_ROOT" not in _forge_saw(tmp_path, "test")["env"]


def test_coverage_tells_the_contracts_it_is_coverage(tmp_path):
    assert _forge_saw(tmp_path, "coverage")["env"]["BAO_COVERAGE_RUN"] == "true"


@pytest.mark.parametrize("run", ["test", "gas"])
def test_only_coverage_tells_the_contracts_it_is_coverage(tmp_path, run):
    assert "BAO_COVERAGE_RUN" not in _forge_saw(tmp_path, run)["env"]


# ── the gas run's fuzz inputs follow its seed alone, not the bytecode under test ──
_BYTECODE_CONSTANTS = ("FOUNDRY_FUZZ_INCLUDE_PUSH_BYTES", "FOUNDRY_INVARIANT_INCLUDE_PUSH_BYTES")


def test_the_gas_runs_fuzz_inputs_leave_out_the_bytecodes_constants(tmp_path):
    # forge adds the constants in the deployed bytecode to its fuzz inputs by default, so any edit to a
    # contract changes which calls the gas report measures; the run's numbers are a baseline, so a caller's
    # own setting is replaced
    seen = _forge_saw(tmp_path, "gas", env=dict.fromkeys(_BYTECODE_CONSTANTS, "true"))["env"]
    assert [seen[name] for name in _BYTECODE_CONSTANTS] == ["false", "false"]


@pytest.mark.parametrize("run", ["test", "coverage"])
def test_only_the_gas_run_leaves_the_bytecodes_constants_out(tmp_path, run):
    # the constants help the fuzzer find a bug, so the other runs hand forge whatever the caller set
    seen = _forge_saw(tmp_path, run, env=dict.fromkeys(_BYTECODE_CONSTANTS, "true"))["env"]
    assert [seen[name] for name in _BYTECODE_CONSTANTS] == ["true", "true"]


# ── the invariant settings every run gets, from the wrapper rather than from a project's foundry.toml ──
@pytest.mark.parametrize("run", _RUNS)
def test_a_handler_call_that_reverts_fails_the_run(tmp_path, run):
    # forge discards a reverting handler call unless told otherwise, and the run then passes however many
    # revert; every run tells it otherwise
    assert _forge_saw(tmp_path, run)["env"]["FOUNDRY_INVARIANT_FAIL_ON_REVERT"] == "true"


@pytest.mark.parametrize("run", _RUNS)
def test_a_caller_cannot_let_a_reverting_handler_call_pass(tmp_path, run):
    # a run that passed over reverts would be a pass that proves nothing, so the setting is not a default
    seen = _forge_saw(tmp_path, run, env={"FOUNDRY_INVARIANT_FAIL_ON_REVERT": "false"})
    assert seen["env"]["FOUNDRY_INVARIANT_FAIL_ON_REVERT"] == "true"


@pytest.mark.parametrize("run", _RUNS)
def test_invariant_runs_and_depth_default_to_the_shared_tuning(tmp_path, run):
    seen = _forge_saw(tmp_path, run)["env"]
    assert (seen["FOUNDRY_INVARIANT_RUNS"], seen["FOUNDRY_INVARIANT_DEPTH"]) == ("64", "128")


@pytest.mark.parametrize("run", _RUNS)
def test_a_caller_can_ask_for_a_longer_invariant_run(tmp_path, run):
    # the tuning is a default: a caller's own value reaches forge unchanged
    seen = _forge_saw(tmp_path, run, env={"FOUNDRY_INVARIANT_RUNS": "5000", "FOUNDRY_INVARIANT_DEPTH": "1000"})
    assert (seen["env"]["FOUNDRY_INVARIANT_RUNS"], seen["env"]["FOUNDRY_INVARIANT_DEPTH"]) == ("5000", "1000")


# ── the test run re-runs the suites a provider error failed, once, and says so ──
def test_the_test_run_writes_forges_results_under_tmp(tmp_path):
    seen = _forge_saw(tmp_path, "test")
    argv = seen["argv"]
    assert argv[argv.index("--json-file") + 1].startswith("tmp/")
    assert (tmp_path / "work" / "tmp").is_dir()


def test_a_test_run_without_a_failure_calls_forge_once(tmp_path):
    seen = _forge_saw(tmp_path, "test", results=_results(**{"test/A.t.sol:A": {"test_a()": None}}))
    assert len(seen["calls"]) == 1
    assert seen["status"] == 0


@pytest.mark.parametrize(
    "reason", [_A_PROVIDERS_ERROR, _RETRIES_EXHAUSTED, _A_READ_FAILED, _A_CONNECTION_RESET, _A_REQUEST_TIMED_OUT]
)
def test_failures_a_provider_error_caused_are_rerun_once_and_named(tmp_path, reason):
    # the failed suites are re-run whole, by name: a suite whose setUp failed has every test to run again, and
    # forge's own --rerun records a test's failure but not a setUp's
    results = _results(
        **{"test/A.t.sol:A": {"test_a()": reason, "test_b()": None}, "test/B.t.sol:B": {"setUp()": reason}}
    )
    seen = _forge_saw(tmp_path, "test", ["--match-path", "test/*"], status=1, results=results)
    first, second = seen["calls"]
    assert second["argv"] == [*first["argv"], "--match-contract", "^(A|B)$"]
    assert seen["status"] == 0
    assert "test/A.t.sol:A" in seen["stderr"] and "test/B.t.sol:B" in seen["stderr"], seen["stderr"]
    assert reason[:40] in seen["stderr"], seen["stderr"]


def test_a_rerun_that_fails_fails_the_run(tmp_path):
    results = _results(**{"test/A.t.sol:A": {"setUp()": _A_PROVIDERS_ERROR}})
    seen = _forge_saw(tmp_path, "test", status=1, results=results, rerun_status=2)
    assert len(seen["calls"]) == 2
    assert seen["status"] == 2


@pytest.mark.parametrize("reason", [_AN_ASSERTION, _A_REVERT])
def test_a_failure_that_is_not_a_provider_error_is_not_rerun(tmp_path, reason):
    results = _results(**{"test/A.t.sol:A": {"test_a()": reason, "test_b()": None}})
    seen = _forge_saw(tmp_path, "test", status=1, results=results)
    assert len(seen["calls"]) == 1
    assert seen["status"] == 1
    assert "re-running" not in seen["stderr"]


def test_a_provider_error_beside_another_failure_is_not_rerun(tmp_path):
    # the other failure is real, and a re-run would only delay it
    results = _results(
        **{"test/A.t.sol:A": {"test_a()": _A_PROVIDERS_ERROR}, "test/B.t.sol:B": {"test_b()": _AN_ASSERTION}}
    )
    seen = _forge_saw(tmp_path, "test", status=1, results=results)
    assert len(seen["calls"]) == 1
    assert seen["status"] == 1


def test_a_failed_run_that_left_no_results_is_not_rerun(tmp_path):
    # forge failed before it wrote any: a build error, say
    seen = _forge_saw(tmp_path, "test", status=1)
    assert len(seen["calls"]) == 1
    assert seen["status"] == 1


@pytest.mark.parametrize("run", ["gas", "coverage"])
def test_gas_and_coverage_never_rerun(tmp_path, run):
    # their report is of one run, and a re-run's would be partial
    results = _results(**{"test/A.t.sol:A": {"setUp()": _A_PROVIDERS_ERROR}})
    seen = _forge_saw(tmp_path, run, status=1, results=results)
    assert len(seen["calls"]) == 1
    assert seen["status"] == 1
    assert "--json-file" not in seen["argv"]


# ── Ctrl-C reaches forge and the run alike: the run waits for forge to end, however long it takes, and ends as forge
# ended, with its exit status or by the signal that ended it ──

# A forge that starts, writes `started` in the folder it runs in, and runs until a Ctrl-C, which `on_ctrl_c` answers
_FORGE_UNTIL_CTRL_C = """#!/usr/bin/env bash
if [[ "$*" == "--version" ]]; then echo "forge Version: 1.10.1"; exit 0; fi
{on_ctrl_c}
: >started
while :; do sleep 0.1; done
"""


def _test_run_stopped_by_ctrl_c(tmp_path, terminal, on_ctrl_c: str) -> tuple[int, str]:
    """`run test` on `terminal`, with a forge that runs until a Ctrl-C, typed once forge has started; the run's exit
    status and what the terminal received."""
    stub_dir = tmp_path / "stub"
    stub_dir.mkdir()
    (stub_dir / "forge").write_text(_FORGE_UNTIL_CTRL_C.format(on_ctrl_c=on_ctrl_c))
    (stub_dir / "forge").chmod(0o755)
    work = tmp_path / "work"
    work.mkdir()
    return terminal.run(
        [str(_ENTRY_POINTS / "bao-test")],
        work,
        {**os.environ, "PATH": f"{stub_dir}{os.pathsep}{os.environ['PATH']}"},
        interrupt_once=work / "started",
    )


def test_a_forge_that_takes_time_to_end_after_ctrl_c_is_waited_for_and_its_status_is_the_runs(tmp_path, terminal):
    status, received = _test_run_stopped_by_ctrl_c(tmp_path, terminal, "trap 'sleep 1; exit 7' INT")
    assert status == 7, received


def test_a_forge_ctrl_c_ends_ends_the_run_by_sigint_without_a_traceback(tmp_path, terminal):
    status, received = _test_run_stopped_by_ctrl_c(tmp_path, terminal, "")
    assert status == -signal.SIGINT, received
    assert "Traceback" not in received


# ── the run ends by saying what it re-ran and what it did not ──
def test_a_rerun_that_passed_is_reported_at_the_end(tmp_path):
    results = _results(
        **{"test/A.t.sol:A": {"setUp()": _A_PROVIDERS_ERROR}, "test/B.t.sol:B": {"test_b()": _A_READ_FAILED}}
    )
    passed = _results(**{"test/A.t.sol:A": {"test_a()": None}, "test/B.t.sol:B": {"test_b()": None}})
    seen = _forge_saw(tmp_path, "test", status=1, results=results, rerun_results=passed)
    lines = seen["stderr"].splitlines()
    summary = lines.index("INFO  the provider failed 2 tests in 2 suites; re-run once:")
    assert lines[summary + 1 :] == [
        f"      test/A.t.sol:A setUp(): {_A_PROVIDERS_ERROR}",
        f"      test/B.t.sol:B test_b(): {_A_READ_FAILED}",
        "INFO  re-run: all passed",
    ], seen["stderr"]


def test_a_rerun_that_failed_names_what_still_fails(tmp_path):
    results = _results(**{"test/B.t.sol:B": {"test_b()": _A_READ_FAILED}})
    still = _results(**{"test/B.t.sol:B": {"test_b()": _A_PROVIDERS_ERROR}})
    seen = _forge_saw(tmp_path, "test", status=1, results=results, rerun_status=1, rerun_results=still)
    assert seen["status"] == 1
    assert seen["stderr"].splitlines()[-4:] == [
        "INFO  the provider failed 1 test in 1 suite; re-run once:",
        f"      test/B.t.sol:B test_b(): {_A_READ_FAILED}",
        "INFO  re-run: 1 still failed:",
        f"      test/B.t.sol:B test_b(): {_A_PROVIDERS_ERROR}",
    ], seen["stderr"]


def test_failures_not_rerun_are_named_with_the_providers_beside_them(tmp_path):
    results = _results(
        **{
            "test/A.t.sol:A": {"test_a()": _A_PROVIDERS_ERROR},
            "test/C.t.sol:C": {"test_c()": _AN_ASSERTION, "test_d()": _A_REVERT},
        }
    )
    seen = _forge_saw(tmp_path, "test", status=1, results=results)
    assert seen["stderr"].splitlines()[-5:] == [
        "INFO  not re-run: 2 failed for reasons not the provider's:",
        f"      test/C.t.sol:C test_c(): {_AN_ASSERTION}",
        f"      test/C.t.sol:C test_d(): {_A_REVERT}",
        "INFO  beside 1 the provider failed:",
        f"      test/A.t.sol:A test_a(): {_A_PROVIDERS_ERROR}",
    ], seen["stderr"]


def test_a_failed_run_that_left_no_results_says_so(tmp_path):
    # a results file left by an earlier run is not read: forge wrote none this run, as after a build error
    stale = tmp_path / "work" / "tmp" / "forge-test-results.json"
    stale.parent.mkdir(parents=True)
    stale.write_text(json.dumps(_results(**{"test/A.t.sol:A": {"setUp()": _A_PROVIDERS_ERROR}})))
    seen = _forge_saw(tmp_path, "test", status=1)
    assert len(seen["calls"]) == 1
    assert seen["stderr"].splitlines()[-1] == "INFO  no results file; nothing re-run", seen["stderr"]


@pytest.mark.parametrize("run", _RUNS)
def test_each_run_names_forge_before_running_it(tmp_path, run):
    # A line naming forge and the version its --version prints comes just before the command the run hands forge.
    seen = _forge_saw(tmp_path, run, env={"BAO_BASE_VERBOSITY": "0"})

    lines = seen["stderr"].splitlines()
    started = next(index for index, line in enumerate(lines) if line.startswith("INFO  + forge "))
    assert lines[started - 1] == "INFO  forge 1.10.1", seen["stderr"]


def test_a_clean_run_prints_no_summary(tmp_path):
    seen = _forge_saw(tmp_path, "test", results=_results(**{"test/A.t.sol:A": {"test_a()": None}}))
    assert "re-run" not in seen["stderr"] and "provider" not in seen["stderr"], seen["stderr"]


# ── verify-script and verify-batch ───────────────────────────────────────────────────────────────────
# Each runs from a throwaway project with a stub forge and a stub cast on PATH. The stub cast answers
# eth_blockNumber, eth_getBlockByNumber, eth_getTransactionReceipt, eth_getTransactionCount, and eth_call of owner() and
# of a Safe's nonce(), from a node held in a file, as the real one prints them: null for a block or a receipt the node
# does not hold. A contract's owner() is the address the node's `owners` maps it to; an account's count of actions, its
# transaction count and its Safe's nonce alike, rises by one at each block the node's `actions` lists for it.

_STATE = {"proxies": {"GOLD::pool": {"address": "0x00000000000000000000000000000000000000A1"}}, "implementations": {}}
_SCRIPT = "EmptyMarkets_SILVER_mainnet"
# The script, by its path, as the checks are given it
_SCRIPT_PATH = f"script/{_SCRIPT}.s.sol"
_SILVER_BATCH = f"{_SCRIPT}_2026-11-26T16:23:07Z_SILVER@harbor_multisig.json"
_SAFE_EXECUTION = pathlib.Path(__file__).resolve().parent / "fixtures" / "safe-execution"
_MEASURED_BATCH = "Upgrade_MarketsToV3_mainnet_2026-11-12T19:51:49Z_BTC::stETH@harbor_multisig.json"
_TARGET_A = "0x" + "a1" * 20
_TARGET_B = "0x" + "b2" * 20
_SIGNER = "0x" + "5e" * 20
_TOKEN = "0x" + "70" * 20
# The transaction of the script's deploy forge records by default, the time it wrote the record, after every batch
# saved here, and the block the node holds the deploy's transactions in
_DEPLOY_TRANSACTION = "0x" + "d1" * 32
_RECORDED_MS = 1796378430000
_DEPLOY_BLOCK = 90
_TRANSFER_TOPIC = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
_ROLES_UPDATED_TOPIC = "0x715ad5ce61fc9595c7b415289d59cf203f23a94fa06f04af7e489a0a76e1fe26"
_STUB_CAST = """#!/usr/bin/env python3
import json, os, sys
arguments = sys.argv[1:]
with open(os.environ["STUB_CAST_RECORD"], "a") as record:
    record.write(json.dumps(arguments) + "\\n")
node = json.load(open(os.environ["STUB_NODE"]))
if arguments[:2] == ["rpc", "eth_blockNumber"]:
    print(json.dumps(node["head"]))
elif arguments[:2] == ["rpc", "eth_getBlockByNumber"]:
    print(json.dumps(node["blocks"].get(str(int(arguments[2], 16)))))
elif arguments[:2] == ["rpc", "eth_getTransactionReceipt"]:
    print(json.dumps(node["receipts"].get(arguments[2])))
elif arguments[:2] == ["rpc", "eth_getTransactionCount"]:
    block = int(arguments[3], 16)
    print(json.dumps(hex(sum(1 for rise in node["actions"][arguments[2].lower()] if rise <= block))))
elif arguments[:2] == ["rpc", "eth_call"]:
    call, block = json.loads(arguments[2]), int(arguments[3], 16)
    if call["data"] == "0x8da5cb5b":
        word = int(node["owners"][call["to"].lower()], 16)
    elif call["data"] == "0xaffed0e0":
        word = sum(1 for rise in node["actions"][call["to"].lower()] if rise <= block)
    else:
        sys.exit(f"stub cast: no view {call['data']}")
    print(json.dumps(f"0x{word:064x}"))
elif arguments[0] == "code":
    print(node.get("code", {}).get(arguments[1].lower(), "0x"))
else:
    sys.exit(f"stub cast: no command {arguments}")
"""


def _batch(calls: list[tuple[str, str]], salt: str = "harbor_v1") -> dict:
    """A Safe Transaction Builder file's content for `calls`, each a target and data, of the salt `salt`."""
    return {
        "version": "1.0",
        "chainId": "1",
        "meta": {"name": salt, "description": "SILVER: empty for a second genesis"},
        "transactions": [{"to": to, "value": "0", "data": data} for to, data in calls],
    }


def _sent(hash_: str, to: str, data: str, sender: str = _SIGNER) -> dict:
    """A transaction as eth_getBlockByNumber gives it in full."""
    return {"hash": hash_, "from": sender, "to": to, "value": "0x0", "input": data}


def _receipt(status: str = "0x1", logs: list[dict] | None = None) -> dict:
    return {"status": status, "logs": logs or []}


def _transfer_log(sender: str, receiver: str, amount: int) -> dict:
    def topic(address: str) -> str:
        return "0x" + "00" * 12 + address[2:]

    return {"address": _TOKEN, "topics": [_TRANSFER_TOPIC, topic(sender), topic(receiver)], "data": hex(amount)}


def _roles_log(contract: str, holder: str, roles: int) -> dict:
    """A `RolesUpdated` log of `contract`: `holder` has `roles` after it."""
    return {
        "address": contract,
        "topics": [_ROLES_UPDATED_TOPIC, "0x" + "00" * 12 + holder[2:], "0x" + f"{roles:064x}"],
        "data": "0x",
    }


def _verify_run(
    tmp_path: pathlib.Path,
    command: str,
    arguments: list[str],
    batches: dict[str, dict] | None = None,
    node: dict | None = None,
    results: dict | None = None,
    bao_base_states: tuple[str, ...] = (),
    readings: dict[str, list[str]] | None = None,
    status: int = 0,
    rerun_results: dict | None = None,
    local_state: dict | None = None,
    sent: tuple[str, ...] | None = (_DEPLOY_TRANSACTION,),
    monkeypatch: pytest.MonkeyPatch | None = None,
) -> dict:
    """Run bin/<command>, or with `monkeypatch` its function in this process, for what it returns (`verified`), with
    `arguments` in a project holding the script `_SCRIPT_PATH`, a state file of the salt harbor_v1 in its network's and
    its node's state folders (`local_state` in the node's), `batches` in the node's batch folder (name to content,
    saved in the order given), and bao-base's state files named in `bao_base_states` in its mainnet folder at
    lib/bao-base, the n-th recording the proxy `bao::<n>` at `_bao_base_proxy(n)`. forge holds a record
    of a broadcast of `_SCRIPT` naming the transactions `sent`, written at `_RECORDED_MS`, or none when `sent` is None.
    The stub forge exits with `status` on its first call, writes `results`, by default one test of the command's check
    passed, and `rerun_results` from its second call on, and, with `readings`, a check's readings, a file each; the
    stub cast answers from `node`, code only at the addresses its `code` holds, and the receipt of each of `sent` in
    block `_DEPLOY_BLOCK`. What forge and cast were called with, and the run's status, output and working directory."""
    work = tmp_path / "work"
    (work / "script" / "verify").mkdir(parents=True, exist_ok=True)
    (work / _SCRIPT_PATH).write_text("")
    node = {"blocks": {}, "receipts": {}, **(node or {})}
    if sent is not None:
        record = work / "broadcast" / f"{_SCRIPT}.s.sol" / "1" / f"run-{_RECORDED_MS}.json"
        record.parent.mkdir(parents=True)
        record.write_text(json.dumps({"transactions": [{"hash": hash_} for hash_ in sent], "timestamp": _RECORDED_MS}))
        receipt = {"blockNumber": hex(_DEPLOY_BLOCK), "status": "0x1", "logs": []}
        node["receipts"] = {**{hash_: receipt for hash_ in sent}, **node["receipts"]}
    for folder, state in (
        (work / "deployments" / "mainnet", _STATE),
        (work / "deployments" / "local" / "mainnet", local_state or _STATE),
    ):
        (folder / "batch").mkdir(parents=True, exist_ok=True)
        (folder / "harbor_v1.state.json").write_text(json.dumps(state))
    for number, name in enumerate(bao_base_states):
        bao_base = work / "lib" / "bao-base" / "deployments" / "mainnet"
        bao_base.mkdir(parents=True, exist_ok=True)
        (bao_base / name).write_text(json.dumps({"proxies": {f"bao::{number}": {"address": _bao_base_proxy(number)}}}))
    for when, (name, content) in enumerate((batches or {}).items()):
        file = work / "deployments" / "local" / "mainnet" / "batch" / name
        file.write_text(json.dumps(content))
        saved = 1_000_000_000 * (when + 1)
        os.utime(file, ns=(saved, saved))
    stub_dir = tmp_path / "stub"
    stub_dir.mkdir(parents=True, exist_ok=True)
    for name, body in (("forge", _STUB_FORGE), ("cast", _STUB_CAST)):
        (stub_dir / name).write_text(body)
        (stub_dir / name).chmod(0o755)
    (tmp_path / "node.json").write_text(json.dumps(node))
    check = f"{_SCRIPT}_{'Deploy' if command == 'verify-script' else 'Batch'}"
    passed = _results(**{f"script/verify/emptying/Silver.t.sol:{check}": {"test_a()": None}})
    results_file = tmp_path / "results.json"
    results_file.write_text(json.dumps(passed if results is None else results))
    env = {name: value for name, value in os.environ.items() if name not in _INVARIANT_SETTINGS}
    env.update(
        PATH=f"{stub_dir}{os.pathsep}{os.environ['PATH']}",
        STUB_FORGE_RECORD=str(tmp_path / "forge.json"),
        STUB_FORGE_RESULTS=str(results_file),
        STUB_FORGE_STATUS=str(status),
        STUB_CAST_RECORD=str(tmp_path / "cast.json"),
        STUB_NODE=str(tmp_path / "node.json"),
    )
    if rerun_results is not None:
        rerun_file = tmp_path / "rerun-results.json"
        rerun_file.write_text(json.dumps(rerun_results))
        env["STUB_FORGE_RERUN_RESULTS"] = str(rerun_file)
    if readings is not None:
        env["STUB_FORGE_CHECK"] = json.dumps(readings)
    record, cast_record = tmp_path / "forge.json", tmp_path / "cast.json"
    if monkeypatch is not None:
        for name in _INVARIANT_SETTINGS:
            monkeypatch.delenv(name, raising=False)
        for name, value in env.items():
            monkeypatch.setenv(name, value)
        monkeypatch.chdir(work)
        verified = getattr(forge_test_runs, command.replace("-", "_"))(arguments)
        calls = [json.loads(line) for line in record.read_text().splitlines()] if record.exists() else []
        return {"verified": verified, "calls": calls, "work": work}
    done = subprocess.run(
        [str(_ENTRY_POINTS / f"bao-{command}"), *arguments],
        cwd=work,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    calls = [json.loads(line) for line in record.read_text().splitlines()] if record.exists() else []
    casts = [json.loads(line) for line in cast_record.read_text().splitlines()] if cast_record.exists() else []
    return {
        "status": done.returncode,
        "stdout": done.stdout,
        "stderr": done.stderr,
        "calls": calls,
        "casts": casts,
        "work": work,
    }


_ON_THE_NODE = ["--salt", "harbor_v1", "--network", "mainnet", "--local"]


def test_a_verify_run_has_its_own_build_paces_its_requests_and_raises_the_memory_limit():
    # its own build: forge's cache starts afresh when the test directory differs, so a shared one would recompile
    # every file on each switch; requests are paced for a provider that refuses a burst; a check's memory may reach
    # 1 GiB, past forge's 128 MiB; the tests under script/ are left in, as the checks are there
    results = f"tmp/verify/{_SCRIPT}_Deploy/results.json"
    assert forge_test_runs.command("verify", {}, ["--match-contract", "X"], results=results) == [
        "forge", "test", "-v", "--gas-limit", "18446744073709551615", "--disable-block-gas-limit",
        "--no-dynamic-test-linking", "--deny", "never", "--out", "out/_verify", "--cache-path", "cache/_verify",
        "--compute-units-per-second", "50", "--memory-limit", "1073741824", "--json-file", results,
        "--match-contract", "X",
    ]  # fmt: skip


def test_verify_script_prints_forges_output_and_writes_no_log(tmp_path):
    # the caller saves the output, as it does run-script's and run-batch's, the run's own messages with it
    seen = _verify_run(tmp_path, "verify-script", [_SCRIPT_PATH, *_ON_THE_NODE])
    assert "the stub forge ran" in seen["stdout"]
    assert list(seen["work"].rglob("*.log")) == []


def test_verify_scripts_out_names_the_folder_its_files_go_in(tmp_path):
    # forge's results, the listing and the checks' readings, all in the one folder
    (call,) = _verify_run(tmp_path, "verify-script", [_SCRIPT_PATH, *_ON_THE_NODE, "--out", "elsewhere/silver"])[
        "calls"
    ]
    assert call["argv"][call["argv"].index("--json-file") + 1] == "elsewhere/silver/results.json"
    assert call["env"]["BAO_CHECK_LISTING"] == "elsewhere/silver/listing.tsv"
    assert call["env"]["BAO_CHECK_FOLDER"] == "elsewhere/silver/checks"


def test_a_verify_run_names_forge_before_running_it(tmp_path, monkeypatch):
    # A line naming forge and the version its --version prints comes just before the command the check hands forge.
    monkeypatch.setenv("BAO_BASE_VERBOSITY", "0")
    seen = _verify_run(tmp_path, "verify-script", [_SCRIPT_PATH, *_ON_THE_NODE])

    lines = seen["stderr"].splitlines()
    started = next(index for index, line in enumerate(lines) if line.startswith("INFO  + forge "))
    assert lines[started - 1] == "INFO  forge 1.10.1", seen["stderr"]


def test_verify_script_sorts_each_checks_readings_after_forge(tmp_path):
    # a check writes its readings in the order it read them; a folder an earlier run left is gone before forge runs
    folder = f"tmp/verify/{_SCRIPT}_Deploy"
    (tmp_path / "work" / folder / "checks" / "earlier").mkdir(parents=True)
    reads = {"before.tsv": ["b\t2", "a\t1"], "after.tsv": ["d\t4", "c\t3"], "changes.tsv": ["z", "y"]}
    seen = _verify_run(tmp_path, "verify-script", [_SCRIPT_PATH, *_ON_THE_NODE], readings=reads)

    (call,) = seen["calls"]
    assert call["checks_left"] is None
    gold = seen["work"] / folder / "checks" / "gold"
    assert (gold / "before.tsv").read_text() == "a\t1\nb\t2\n"
    assert (gold / "after.tsv").read_text() == "c\t3\nd\t4\n"
    # the changes keep the order the check found them in
    assert (gold / "changes.tsv").read_text() == "z\ny\n"


def test_verify_script_reruns_a_provider_failure_once(tmp_path):
    suite = f"script/verify/emptying/Silver.t.sol:{_SCRIPT}_Deploy"
    failed = _results(**{suite: {"setUp()": _A_PROVIDERS_ERROR}})
    passed = _results(**{suite: {"test_a()": None}})
    seen = _verify_run(
        tmp_path, "verify-script", [_SCRIPT_PATH, *_ON_THE_NODE], results=failed, status=1, rerun_results=passed
    )

    first, second = seen["calls"]
    assert second["argv"] == [*first["argv"], "--match-contract", f"^({_SCRIPT}_Deploy)$"]
    assert seen["status"] == 0, seen["stderr"]
    assert seen["stdout"].count("the stub forge ran") == 2


def test_verify_script_runs_the_scripts_deploy_check_on_the_node(tmp_path):
    # every check folder of script/verify/, the contract named after the script, its own build; the node, the listing of
    # the node's state file, the folder of its readings, each named in the environment and printed
    seen = _verify_run(tmp_path, "verify-script", [_SCRIPT_PATH, *_ON_THE_NODE, "-vv"])

    assert seen["status"] == 0, seen["stderr"]
    (call,) = seen["calls"]
    folder = f"tmp/verify/{_SCRIPT}_Deploy"
    results = f"{folder}/results.json"
    expected = forge_test_runs.command(
        "verify", {}, ["-vv", "--match-contract", f"^{_SCRIPT}_Deploy$"], results=results
    )
    assert call["argv"] == expected[1:]
    assert "out/_verify" in call["argv"] and "cache/_verify" in call["argv"]
    assert call["env"]["FOUNDRY_TEST"] == "script/verify"
    assert call["env"]["BAO_CHECK_NODE"] == "local"
    assert call["env"]["BAO_CHECK_LISTING"] == f"{folder}/listing.tsv"
    assert call["listing"].splitlines()[0] == "proxy\tGOLD::pool\t0x00000000000000000000000000000000000000A1"
    assert call["env"]["BAO_CHECK_FOLDER"] == f"{folder}/checks"
    lines = seen["stderr"].splitlines()
    assert f"INFO  verify-script {_SCRIPT_PATH}: {_SCRIPT}_Deploy, read on local" in lines, lines
    listing = f"INFO  listing:    {folder}/listing.tsv, from deployments/local/mainnet/harbor_v1.state.json"
    assert listing in lines, lines


# verify-script names the block it is given to the check, the block the deploy is checked at, and prints it. A block
# that is no number is refused before forge runs.
def test_verify_script_names_the_block_it_is_given_to_the_check(tmp_path):
    named = _verify_run(tmp_path / "named", "verify-script", [_SCRIPT_PATH, *_ON_THE_NODE, "--block", "95"])
    refused = _verify_run(tmp_path / "refused", "verify-script", [_SCRIPT_PATH, *_ON_THE_NODE, "--block", "latest"])

    assert named["calls"][0]["env"]["BAO_CHECK_BLOCK"] == "95"
    assert "INFO  block:      95, as --block gives it" in named["stderr"].splitlines(), named["stderr"]
    assert refused["calls"] == []
    assert refused["status"] == 2
    refusal = "verify-script: error: argument --block: takes a block number, not 'latest'"
    assert refusal in refused["stderr"].splitlines(), refused["stderr"]


# Without --block, verify-script names the deploy's block to the check, the block of its last transaction, and prints
# it: a block the caller's environment names is not the deploy's.
def test_verify_script_reads_the_deploys_block_by_default(tmp_path, monkeypatch):
    monkeypatch.setenv("BAO_CHECK_BLOCK", "7")
    seen = _verify_run(tmp_path, "verify-script", [_SCRIPT_PATH, *_ON_THE_NODE])

    assert seen["status"] == 0, seen["stderr"]
    assert seen["calls"][0]["env"]["BAO_CHECK_BLOCK"] == str(_DEPLOY_BLOCK)
    assert f"INFO  block:      {_DEPLOY_BLOCK}, the deploy's block" in seen["stderr"].splitlines(), seen["stderr"]


# Each check gives forge its verbosity, `-v` counted, then what follows `--`, in its order, before the check's own
# selection: an argument after `--` that a check takes itself is forge's.
@pytest.mark.parametrize("command", ["verify-script", "verify-batch"])
def test_each_check_gives_forge_its_verbosity_and_what_follows_double_dash(tmp_path, command):
    batch, node = _local_execution()
    if command == "verify-script":
        subject, check = [_SCRIPT_PATH, *_ON_THE_NODE], f"{_SCRIPT}_Deploy"
    else:
        subject = [f"deployments/local/mainnet/batch/{_SILVER_BATCH}", *_ON_THE_NODE, "--block", "101"]
        check = f"{_SCRIPT}_Batch"
    forge = ["--fuzz-seed", "3", "-vvv", "--block", "5"]
    seen = _verify_run(
        tmp_path, command, [*subject, "-v", "-v", "--", *forge], batches={_SILVER_BATCH: batch}, node=node
    )

    assert seen["status"] == 0, seen["stderr"]
    (call,) = seen["calls"]
    assert call["argv"][-8:] == ["-vv", *forge, "--match-contract", f"^{check}$"]


# A check on a node its state folder does not describe stops before forge runs, naming the contract the folder records
# and the node holds no code at.
def test_verify_on_a_node_its_state_folder_does_not_describe_stops_before_forge(tmp_path):
    emptier = "0x0Dab60d41dB6F37e99f3e1c03a64EE0b76c0AF0C"
    local_state = {**_STATE, "proxies": {**_STATE["proxies"], "SILVER::emptier": {"address": emptier}}}

    seen = _verify_run(tmp_path, "verify-script", [_SCRIPT_PATH, *_ON_THE_NODE], local_state=local_state)

    assert seen["status"] == 1
    assert f"        harbor_v1.state.json: the proxy SILVER::emptier at {emptier}" in seen["stderr"].splitlines(), seen[
        "stderr"
    ]
    assert seen["casts"] == [["code", emptier, "--rpc-url", "local"]]
    assert seen["calls"] == []


def _bao_base_proxy(number: int) -> str:
    """The address of the proxy the n-th of bao-base's state files records, in `_verify_run`."""
    return f"0x{'0' * 38}B{number + 1}"


@pytest.mark.parametrize("names", [("harbor_v1.state.json",), ("harbor_v1.state.json", "pre1_3.state.json")])
def test_verify_script_on_a_network_lists_each_of_bao_bases_state_files(tmp_path, names):
    # The listing is written from the node's state file and from each of bao-base's state files for the network,
    # each named <salt prefix>.state.json, in the order of their names.
    seen = _verify_run(
        tmp_path, "verify-script", [_SCRIPT_PATH, "--salt", "harbor_v1", "--network", "mainnet"], bao_base_states=names
    )

    assert seen["status"] == 0, seen["stderr"]
    (call,) = seen["calls"]
    assert call["env"]["BAO_CHECK_NODE"] == "mainnet"
    for number in range(len(names)):
        assert f"proxy\tbao::{number}\t{_bao_base_proxy(number)}" in call["listing"].splitlines()
    sources = ", ".join(
        ["deployments/mainnet/harbor_v1.state.json", *(f"lib/bao-base/deployments/mainnet/{name}" for name in names)]
    )
    assert f"INFO  listing:    tmp/verify/{_SCRIPT}_Deploy/listing.tsv, from {sources}" in seen["stderr"].splitlines()


def test_verify_script_lists_no_file_of_bao_bases_that_no_salt_prefix_names(tmp_path):
    # A state file is named <salt prefix>.state.json. A JSON file of another name in bao-base's folder for the
    # network is not one: the listing is not written from it, though it holds proxies as a state file does.
    seen = _verify_run(
        tmp_path,
        "verify-script",
        [_SCRIPT_PATH, "--salt", "harbor_v1", "--network", "mainnet"],
        bao_base_states=("harbor_v1.state.json", "state.json"),
    )

    assert seen["status"] == 0, seen["stderr"]
    (call,) = seen["calls"]
    listed = call["listing"].splitlines()
    assert f"proxy\tbao::0\t{_bao_base_proxy(0)}" in listed
    assert not [line for line in listed if "bao::1" in line], listed
    sources = "deployments/mainnet/harbor_v1.state.json, lib/bao-base/deployments/mainnet/harbor_v1.state.json"
    assert f"INFO  listing:    tmp/verify/{_SCRIPT}_Deploy/listing.tsv, from {sources}" in seen["stderr"].splitlines()


# verify-script names the last batch the deploy's run saved (`script_deploy.deployed`), the batch its transactions
# queued: a dry run after the broadcast saves newer batches, which are not the deploy's.
_LATER_DRY_RUN_BATCH = f"{_SCRIPT}_2026-12-04T11:00:00Z_SILVER@harbor_multisig.json"


def test_verify_script_names_the_last_batch_the_deploys_run_saved(tmp_path):
    first = f"{_SCRIPT}_2026-11-26T16:23:07Z_GOLD@harbor_multisig.json"
    batches = {
        first: _batch([(_TARGET_A, "0x01")]),
        _SILVER_BATCH: _batch([(_TARGET_A, "0x02")]),
        _LATER_DRY_RUN_BATCH: _batch([(_TARGET_A, "0x03")]),
    }
    seen = _verify_run(tmp_path, "verify-script", [_SCRIPT_PATH, *_ON_THE_NODE], batches=batches)

    assert seen["status"] == 0, seen["stderr"]
    last = f"deployments/local/mainnet/batch/{_SILVER_BATCH}"
    assert seen["calls"][0]["env"]["BAO_CHECK_BATCH_FILE"] == last
    assert f"INFO  batch file: {last}" in seen["stderr"].splitlines()


def test_verify_script_names_no_batch_when_the_deploys_run_saved_none(tmp_path):
    batches = {_LATER_DRY_RUN_BATCH: _batch([(_TARGET_A, "0x03")])}
    seen = _verify_run(tmp_path, "verify-script", [_SCRIPT_PATH, *_ON_THE_NODE], batches=batches)

    assert seen["status"] == 0, seen["stderr"]
    assert "BAO_CHECK_BATCH_FILE" not in seen["calls"][0]["env"]
    assert "INFO  batch file: none: the deploy's run saved none" in seen["stderr"].splitlines(), seen["stderr"]


# verify-script gives the check the transactions of the script's deploy the node holds (`script_deploy.deployed`), in
# the order sent, a hash a line in a file of its folder named in BAO_CHECK_TRANSACTIONS, which the check replays; it
# prints how it knows the deploy, and the file.
def test_verify_script_gives_the_check_the_deploys_transactions_in_the_order_sent(tmp_path):
    first, second = "0x" + "d1" * 32, "0x" + "d2" * 32
    seen = _verify_run(tmp_path, "verify-script", [_SCRIPT_PATH, *_ON_THE_NODE], sent=(first, second))

    assert seen["status"] == 0, seen["stderr"]
    (call,) = seen["calls"]
    folder = f"tmp/verify/{_SCRIPT}_Deploy"
    assert call["env"]["BAO_CHECK_TRANSACTIONS"] == f"{folder}/transactions.tsv"
    assert (seen["work"] / folder / "transactions.tsv").read_text() == f"{first}\n{second}\n"
    lines = seen["stderr"].splitlines()
    record = f"broadcast/{_SCRIPT}.s.sol/1/run-{_RECORDED_MS}.json"
    assert (
        f"INFO  deploy:     {record}, the newest of forge's 1 records of the script's broadcasts whose every "
        f"transaction the node holds a receipt of, the last in block {_DEPLOY_BLOCK}"
    ) in lines, lines
    assert f"INFO  transactions: {folder}/transactions.tsv, 2 transactions" in lines, lines


# A deploy that sent nothing (forge holds no record of the script; its deploy is its saved batches, at the block stamped
# with their createdAt) gives the check an empty file of transactions: the check replays none.
def test_verify_script_gives_the_check_no_transaction_for_a_deploy_that_sent_nothing(tmp_path):
    built = 1795710187  # 2026-11-26T16:23:07Z, the time the batch's name holds
    node = {"head": hex(2), "blocks": {"1": {"timestamp": hex(built)}, "2": {"timestamp": hex(built + 12)}}}
    batch = {**_batch([(_TARGET_A, "0x01")]), "createdAt": built * 1000}
    seen = _verify_run(
        tmp_path, "verify-script", [_SCRIPT_PATH, *_ON_THE_NODE], batches={_SILVER_BATCH: batch}, node=node, sent=None
    )

    assert seen["status"] == 0, seen["stderr"]
    folder = f"tmp/verify/{_SCRIPT}_Deploy"
    assert seen["calls"][0]["env"]["BAO_CHECK_TRANSACTIONS"] == f"{folder}/transactions.tsv"
    assert (seen["work"] / folder / "transactions.tsv").read_text() == ""
    assert f"INFO  transactions: {folder}/transactions.tsv, 0 transactions" in seen["stderr"].splitlines()


# A node that holds no deploy of the script stops verify-script before forge runs, saying how that is known: a check of
# the deploy reads what the deploy wrote.
def test_verify_script_stops_before_forge_when_the_node_holds_no_deploy_of_the_script(tmp_path):
    seen = _verify_run(tmp_path, "verify-script", [_SCRIPT_PATH, *_ON_THE_NODE], sent=None)

    assert seen["status"] == 1
    assert (
        f"      local holds no deploy of {_SCRIPT}: forge holds no record of the script in broadcast/{_SCRIPT}.s.sol, "
        "a broadcast or a dry run, and deployments/local/mainnet/batch holds no batch it saved"
    ) in seen["stderr"].splitlines(), seen["stderr"]
    assert seen["calls"] == []


def test_verify_script_that_ran_no_test_fails_naming_the_contract(tmp_path):
    seen = _verify_run(tmp_path, "verify-script", [_SCRIPT_PATH, *_ON_THE_NODE], results={})

    assert seen["status"] == 1
    lines = seen["stderr"].splitlines()
    error = lines.index(f"      forge ran no test of {_SCRIPT}_Deploy in script/verify/: nothing was checked")
    assert lines[error - 1].startswith("ERROR "), seen["stderr"]
    assert lines[error + 1] == f"      write: {_SCRIPT}_Deploy, a contract with a test, in script/verify/"


# A check run that ran no test gives its caller, as the step that acts on it, the check contract to write.
def test_verify_script_that_ran_no_test_gives_the_contract_to_write_as_the_next_step(tmp_path, monkeypatch):
    seen = _verify_run(tmp_path, "verify-script", [_SCRIPT_PATH, *_ON_THE_NODE], results={}, monkeypatch=monkeypatch)

    step = f"write: {_SCRIPT}_Deploy, a contract with a test, in script/verify/"
    assert seen["verified"] == forge_test_runs.Verified(1, [step], 0)


# A check run that ran no test, given forge's arguments after `--`, names them: they are what forge was given to match
# beside the check's contract, which may well be there. It gives its caller no contract to write.
def test_verify_script_that_ran_no_test_with_forge_arguments_names_them_and_no_contract_to_write(tmp_path, monkeypatch):
    arguments = [_SCRIPT_PATH, *_ON_THE_NODE, "-v", "--", "USD", "--fuzz-seed", "3"]
    said = _verify_run(tmp_path / "said", "verify-script", arguments, results={})

    assert said["status"] == 1
    lines = said["stderr"].splitlines()
    error = lines.index(f"      forge ran no test of {_SCRIPT}_Deploy in script/verify/: nothing was checked")
    assert lines[error - 1].startswith("ERROR "), said["stderr"]
    assert lines[error + 1] == "      forge was given, after --: USD --fuzz-seed 3"
    assert not any(line.strip().startswith("write: ") for line in lines), said["stderr"]

    given = _verify_run(tmp_path / "given", "verify-script", arguments, results={}, monkeypatch=monkeypatch)

    assert given["verified"] == forge_test_runs.Verified(1, [], 0)


# A check's run says how many tests forge ran, every suite's counted, whether forge passed or failed: its caller tells
# a check that ran none, which checked nothing, from one that ran and failed.
@pytest.mark.parametrize("status, reason", [(0, None), (1, _AN_ASSERTION)], ids=["passed", "failed"])
def test_a_check_run_says_how_many_tests_ran(tmp_path, monkeypatch, status, reason):
    results = _results(
        **{
            f"script/verify/emptying/Silver.t.sol:{_SCRIPT}_Deploy": {"test_a()": None, "test_b()": reason},
            "script/verify/emptying/Gold.t.sol:Another": {"test_c()": None},
        }
    )
    seen = _verify_run(
        tmp_path,
        "verify-script",
        [_SCRIPT_PATH, *_ON_THE_NODE],
        results=results,
        status=status,
        monkeypatch=monkeypatch,
    )

    assert seen["verified"] == forge_test_runs.Verified(status, [], 3)


@pytest.mark.parametrize(
    "arguments, status, refusal",
    [
        (
            [_SCRIPT_PATH, "--network", "mainnet"],
            2,
            "verify-script: error: the following arguments are required: --salt",
        ),
        (
            [_SCRIPT_PATH, "--salt", "harbor_v1"],
            2,
            "verify-script: error: the following arguments are required: --network",
        ),
        (
            [_SCRIPT_PATH, "--salt", "harbor_v2", "--network", "mainnet"],
            1,
            "      deployments/mainnet/harbor_v2.state.json: no such file",
        ),
        (
            ["script/Missing_mainnet.s.sol", *_ON_THE_NODE],
            2,
            "verify-script: error: argument script: script/Missing_mainnet.s.sol: no such file",
        ),
    ],
)
def test_verify_script_without_its_salt_its_network_its_script_or_its_state_file_is_refused(
    tmp_path, arguments, status, refusal
):
    seen = _verify_run(tmp_path, "verify-script", arguments)

    assert seen["status"] == status
    assert refusal in seen["stderr"].splitlines(), seen["stderr"]
    assert seen["calls"] == []


# A check given a salt the node's state folder holds no state file of is refused naming, under the file it looked for,
# each salt the folder does hold a state file of; for a folder that holds none, or is not there, that it holds none.
@pytest.mark.parametrize(
    "where, looked_for, held",
    [
        (
            ["--salt", "harbor", "--network", "mainnet", "--local"],
            "deployments/local/mainnet/harbor.state.json",
            "deployments/local/mainnet/ holds a state file for each of these salts: harbor_v1, pre1_3",
        ),
        (
            ["--salt", "harbor_v1", "--network", "sepolia"],
            "deployments/sepolia/harbor_v1.state.json",
            "deployments/sepolia/ holds no state file",
        ),
    ],
)
def test_a_check_given_a_salt_with_no_state_file_names_the_salts_its_folder_holds(tmp_path, where, looked_for, held):
    local = tmp_path / "work" / "deployments" / "local" / "mainnet"
    local.mkdir(parents=True)
    (local / "pre1_3.state.json").write_text(json.dumps(_STATE))

    seen = _verify_run(tmp_path, "verify-script", [_SCRIPT_PATH, *where])

    assert seen["status"] == 1
    lines = seen["stderr"].splitlines()
    refusal = lines.index(f"      {looked_for}: no such file")
    assert lines[refusal + 1] == f"      {held}", seen["stderr"]
    assert seen["calls"] == []


def _local_execution(differing: bool = False) -> tuple[dict, dict]:
    """The SILVER batch of two calls, and a node whose block 101 holds them from one signer, the second's data changed
    when `differing`, each transaction's receipt logging one transfer."""
    batch = _batch([(_TARGET_A, "0x01"), (_TARGET_B, "0x02")])
    hash_a, hash_b = "0x" + "a" * 64, "0x" + "b" * 64
    node = {
        "blocks": {
            "101": {
                "transactions": [
                    _sent(hash_a, _TARGET_A, "0x01"),
                    _sent(hash_b, _TARGET_B, "0x03" if differing else "0x02"),
                ]
            }
        },
        "receipts": {
            hash_a: _receipt(logs=[_transfer_log(_TARGET_A, _SIGNER, 7), _roles_log(_TARGET_A, _SIGNER, 3)]),
            hash_b: _receipt(logs=[_transfer_log(_SIGNER, _TARGET_B, 5)]),
        },
    }
    return batch, node


def test_verify_batch_on_a_node_finds_the_batch_in_its_block_and_runs_its_check(tmp_path):
    # the salt its file names, given, is taken
    batch, node = _local_execution()
    file = f"deployments/local/mainnet/batch/{_SILVER_BATCH}"
    seen = _verify_run(
        tmp_path,
        "verify-batch",
        [file, *_ON_THE_NODE, "--block", "101"],
        batches={_SILVER_BATCH: batch},
        node=node,
    )

    assert seen["status"] == 0, seen["stderr"]
    (call,) = seen["calls"]
    folder = f"tmp/verify/{_SCRIPT}_Batch"
    assert call["argv"][-2:] == ["--match-contract", f"^{_SCRIPT}_Batch$"]
    assert (call["env"]["BAO_CHECK_NODE"], call["env"]["BAO_CHECK_BLOCK"]) == ("local", "101")
    assert call["env"]["BAO_CHECK_BATCH_FILE"] == file
    assert (seen["work"] / folder / "transfers.tsv").read_text() == (
        f"{_TOKEN}\t{_TARGET_A}\t{_SIGNER}\t7\n{_TOKEN}\t{_SIGNER}\t{_TARGET_B}\t5\n"
    )
    assert (seen["work"] / folder / "role-updates.tsv").read_text() == f"{_TARGET_A}\t{_SIGNER}\t3\n"
    lines = seen["stderr"].splitlines()
    assert f"INFO  execution:  {'0x' + 'a' * 64}, {'0x' + 'b' * 64}" in lines, lines
    assert f"INFO  transfers:  {folder}/transfers.tsv, 2 transfers" in lines, lines
    assert f"INFO  role updates: {folder}/role-updates.tsv, 1 role update" in lines, lines
    assert ["rpc", "eth_getBlockByNumber", "0x65", "true", "--rpc-url", "local"] in seen["casts"]


# verify-batch gives the check the file to write the ether the execution moved to, empty until the check writes it.
def test_verify_batch_gives_the_check_the_file_for_the_ether_the_execution_moved(tmp_path):
    batch, node = _local_execution()
    seen = _verify_run(
        tmp_path,
        "verify-batch",
        [f"deployments/local/mainnet/batch/{_SILVER_BATCH}", "--network", "mainnet", "--local", "--block", "101"],
        batches={_SILVER_BATCH: batch},
        node=node,
    )

    (call,) = seen["calls"]
    folder = f"tmp/verify/{_SCRIPT}_Batch"
    assert call["env"]["BAO_CHECK_ETHER"] == f"{folder}/ether.tsv"
    assert (seen["work"] / folder / "ether.tsv").read_text() == ""


# verify-batch gives the check the parties of the execution, so it reads their entries: each transfer's sender and
# receiver and each role update's holder, once each, in the order logged, transfers first. The zero address a mint
# comes from or a burn goes to is no party.
def test_verify_batch_gives_the_check_the_parties_of_the_executions_transfers_and_role_updates(tmp_path):
    batch, node = _local_execution()
    node["receipts"]["0x" + "b" * 64]["logs"].append(_transfer_log(_SIGNER, "0x" + "00" * 20, 1))
    seen = _verify_run(
        tmp_path,
        "verify-batch",
        [f"deployments/local/mainnet/batch/{_SILVER_BATCH}", "--network", "mainnet", "--local", "--block", "101"],
        batches={_SILVER_BATCH: batch},
        node=node,
    )

    assert seen["status"] == 0, seen["stderr"]
    (call,) = seen["calls"]
    folder = f"tmp/verify/{_SCRIPT}_Batch"
    assert call["env"]["BAO_CHECK_PARTIES"] == f"{folder}/parties.tsv"
    assert (seen["work"] / folder / "parties.tsv").read_text() == f"{_TARGET_A}\n{_SIGNER}\n{_TARGET_B}\n"
    assert {"BAO_CHECK_TRANSFERS", "BAO_CHECK_ROLE_UPDATES"}.isdisjoint(call["env"])


_APPROVED_FOLDER = "script/verify/emptying"
_GOLD_READINGS = {
    "before.tsv": ["GOLD::pool\tcount()\t5"],
    "after.tsv": ["GOLD::pool\tcount()\t7", "GOLD::pool\tupdatedAt\t200"],
    "after-block.tsv": ["100\t200"],
    "names.tsv": [],
    "implementations.tsv": [],
}

# The lines opening a received text's names, rules and state sections: each word, then what its entries' fields hold
_NAMES_LINE = "names = [ # name, address"
_RULES_LINE = (
    "rules = [ # contract, reading, before, after: each a regular expression matching the whole field, which can refer"
    " to a group an earlier one captures; then taken, how many changes the rule took"
)
_STATE_LINE = "state = [ # contract, reading, value before, value after"


# The received text proposes each address's name: the state files' (a proxy's key), else the check's own, from the
# names it wrote beside its readings.
def test_verify_proposes_the_state_files_names_and_the_checks_own(tmp_path):
    (tmp_path / "work" / _APPROVED_FOLDER).mkdir(parents=True)
    pool, multisig = "0x00000000000000000000000000000000000000A1", "0x" + "9b" * 20
    readings = {
        "before.tsv": [f"GOLD::pool\towner()\t{pool}"],
        "after.tsv": [f"GOLD::pool\towner()\t{multisig}"],
        "after-block.tsv": ["100\t200"],
        "names.tsv": [f"harbor_multisig\t{multisig}", f"the_pool\t{pool}"],
        "implementations.tsv": [],
    }
    seen = _verify_run(tmp_path, "verify-script", [_SCRIPT_PATH, *_ON_THE_NODE], readings=readings)

    received = seen["work"] / _APPROVED_FOLDER / f"{_SCRIPT}_Deploy.gold.received.toml"
    assert received.read_text() == (
        f"{_NAMES_LINE}\n  ['GOLD::pool', '{pool}'], # proposed\n  ['harbor_multisig', '{multisig}'], # proposed\n"
        f"]\n\n{_RULES_LINE}\n]\n\n{_STATE_LINE}\n  ['GOLD::pool', 'owner()', 'GOLD::pool', 'harbor_multisig'],\n]\n"
    ), seen["stderr"]


# The received text proposes an implementation's name from the proxies the check read running it, which the check
# wrote beside its readings, over the state files' label, made from every proxy they record running it.
def test_verify_proposes_the_checks_implementation_names_over_the_state_files_labels(tmp_path):
    (tmp_path / "work" / _APPROVED_FOLDER).mkdir(parents=True)
    implementation = "0x" + "c1" * 20
    local_state = {
        **_STATE,
        "implementations": {implementation: {"label": "CheckPool(*::*::pool)", "contractType": "CheckPool"}},
    }
    readings = {
        **_GOLD_READINGS,
        "before.tsv": [],
        "after.tsv": [f"GOLD::pool\tERC-1967 implementation\t{implementation} (CheckPool)"],
        "implementations.tsv": [f"CheckPool(GOLD::*::pool)\t{implementation}"],
    }
    seen = _verify_run(
        tmp_path,
        "verify-script",
        [_SCRIPT_PATH, *_ON_THE_NODE],
        node={"code": {implementation: "0x60"}},
        readings=readings,
        local_state=local_state,
    )

    received = seen["work"] / _APPROVED_FOLDER / f"{_SCRIPT}_Deploy.gold.received.toml"
    assert received.read_text() == (
        f"{_NAMES_LINE}\n  ['CheckPool(GOLD::*::pool)', '{implementation}'], # proposed\n"
        f"]\n\n{_RULES_LINE}\n]\n\n{_STATE_LINE}\n"
        "  ['GOLD::pool', 'ERC-1967 implementation', '(absent)', 'CheckPool(GOLD::*::pool) (CheckPool)'],\n]\n"
    ), seen["stderr"]


# The received text writes a revert as the error the check's build has for it, read from the build's artifacts.
def test_verify_names_a_revert_by_the_checks_build(tmp_path):
    (tmp_path / "work" / _APPROVED_FOLDER).mkdir(parents=True)
    artifact = tmp_path / "work" / forge_test_runs.VERIFY_BUILD / "Genesis_v1.sol" / "Genesis_v1.json"
    artifact.parent.mkdir(parents=True)
    artifact.write_text(json.dumps({"abi": [{"type": "error", "name": "GenesisIsNotEnded", "inputs": []}]}))
    readings = {**_GOLD_READINGS, "after.tsv": ["GOLD::pool\tcount()\treverted 0xb4309ee2"]}
    seen = _verify_run(tmp_path, "verify-script", [_SCRIPT_PATH, *_ON_THE_NODE], readings=readings)

    received = seen["work"] / _APPROVED_FOLDER / f"{_SCRIPT}_Deploy.gold.received.toml"
    assert "  ['GOLD::pool', 'count()', '5', 'reverted GenesisIsNotEnded()']," in received.read_text().splitlines(), (
        seen["stderr"]
    )


# A view's raw answer, a struct, is decoded by the view's outputs in the check's build, a reading a field.
def test_verify_writes_a_views_struct_answer_by_the_checks_build(tmp_path):
    (tmp_path / "work" / _APPROVED_FOLDER).mkdir(parents=True)
    artifact = tmp_path / "work" / forge_test_runs.VERIFY_BUILD / "Pool_v1.sol" / "Pool_v1.json"
    artifact.parent.mkdir(parents=True)
    fields = [{"type": "uint256", "name": "amount"}, {"type": "uint256", "name": "unlocks"}]
    outputs = [{"type": "tuple", "name": "", "components": fields}]
    view = {"type": "function", "name": "terms", "stateMutability": "view", "inputs": [], "outputs": outputs}
    artifact.write_text(json.dumps({"abi": [view]}))
    readings = {**_GOLD_READINGS, "after.tsv": [f"GOLD::pool\tterms()\t0x{5:064x}{9:064x}"]}
    seen = _verify_run(tmp_path, "verify-script", [_SCRIPT_PATH, *_ON_THE_NODE], readings=readings)

    received = seen["work"] / _APPROVED_FOLDER / f"{_SCRIPT}_Deploy.gold.received.toml"
    assert "  ['GOLD::pool', 'terms().amount', '(absent)', '5']," in received.read_text().splitlines(), seen["stderr"]


# A check folder without a file its check writes, as a check that failed part way leaves it, fails the command, naming
# the file.
@pytest.mark.parametrize("written", ["before.tsv", "after.tsv", "after-block.tsv", "names.tsv", "implementations.tsv"])
def test_verify_fails_on_a_check_folder_without_a_file_its_check_writes(tmp_path, written):
    (tmp_path / "work" / _APPROVED_FOLDER).mkdir(parents=True)
    readings = {name: lines for name, lines in _GOLD_READINGS.items() if name != written}
    seen = _verify_run(tmp_path, "verify-script", [_SCRIPT_PATH, *_ON_THE_NODE], readings=readings)

    assert seen["status"] == 1
    assert f"gold: no {written}, which a check writes\n" in seen["stderr"], seen["stderr"]


# On the local node, where a check's first file is approved, a check folder with no approved file beside the check's
# source is no failure: it waits for the reviewer's approval. verify passes, leaving the received text beside where it
# goes: the changes from the check folder's before state to its after state, the block's time as its placeholder. It
# writes no approved file, and prints, as information and not as an error, the received text and the move that
# approves it, in place of a diff tool's review.
def test_verify_on_the_local_node_waits_for_approval_without_an_approved_file(tmp_path):
    (tmp_path / "work" / _APPROVED_FOLDER).mkdir(parents=True)
    seen = _verify_run(tmp_path, "verify-script", [_SCRIPT_PATH, *_ON_THE_NODE], readings=_GOLD_READINGS)

    approved = seen["work"] / _APPROVED_FOLDER / f"{_SCRIPT}_Deploy.gold.approved.toml"
    received = seen["work"] / _APPROVED_FOLDER / f"{_SCRIPT}_Deploy.gold.received.toml"
    assert seen["status"] == 0, seen["stderr"]
    assert not approved.exists()
    assert received.read_text() == (
        f"{_NAMES_LINE}\n]\n\n{_RULES_LINE}\n]\n\n{_STATE_LINE}\n  ['GOLD::pool', 'count()', '5', '7'],\n"
        "  ['GOLD::pool', 'updatedAt', '(absent)', '<block time>'],\n]\n"
    )
    lines = seen["stderr"].splitlines()
    shown = [str(path.relative_to(seen["work"])) for path in (received, approved)]
    check = f"tmp/verify/{_SCRIPT}_Deploy/checks/gold"
    waits = f"INFO  {check}: no approved file {shown[1]}; this run's is {shown[0]}, waiting for your approval"
    assert waits in lines, seen["stderr"]
    assert "      +  ['GOLD::pool', 'count()', '5', '7']," in lines, seen["stderr"]
    assert f"      approve, once reviewed: mv {shown[0]} {shown[1]}" in lines, seen["stderr"]
    assert not [line for line in lines if "difftool" in line], seen["stderr"]
    assert not [line for line in lines if line.startswith("ERROR")], seen["stderr"]


# On a network a check folder with no approved file fails: the network's check compares with the file approved on the
# local node, so none there means the check was not run on the local node first. The received text is left as on the
# local node, and the error names the move that approves it.
def test_verify_on_a_network_fails_without_an_approved_file(tmp_path):
    (tmp_path / "work" / _APPROVED_FOLDER).mkdir(parents=True)
    on_the_network = ["--salt", "harbor_v1", "--network", "mainnet"]
    seen = _verify_run(tmp_path, "verify-script", [_SCRIPT_PATH, *on_the_network], readings=_GOLD_READINGS)

    approved = seen["work"] / _APPROVED_FOLDER / f"{_SCRIPT}_Deploy.gold.approved.toml"
    received = seen["work"] / _APPROVED_FOLDER / f"{_SCRIPT}_Deploy.gold.received.toml"
    assert seen["status"] == 1, seen["stderr"]
    assert not approved.exists()
    assert received.is_file()
    lines = seen["stderr"].splitlines()
    shown = [str(path.relative_to(seen["work"])) for path in (received, approved)]
    check = f"tmp/verify/{_SCRIPT}_Deploy/checks/gold"
    assert f"      {check}: no approved file {shown[1]}; this run's is {shown[0]}" in lines, seen["stderr"]
    assert f"      approve, once reviewed: mv {shown[0]} {shown[1]}" in lines, seen["stderr"]
    assert [line for line in lines if line.startswith("ERROR")], seen["stderr"]


# Each check folder not as approved gives verify's caller the step that acts on it, as printed beside it: with no
# approved file, on the local node, the move that approves the received file once reviewed, the run passing and
# waiting for it; with one that holds other changes, the diff tool's review of the two; with one refused, the approved
# file to fix. A run that passes gives none.
def test_verify_gives_its_caller_the_step_that_acts_on_each_check_not_as_approved(tmp_path, monkeypatch):
    held = {
        "none": None,
        "other": "names = [\n]\nrules = [\n]\nstate = [\n  ['GOLD::pool', 'count()', '5', '8'],\n]\n",
        "refused": "names = [\n",
        "same": (
            "names = [\n]\nrules = [\n]\nstate = [\n  ['GOLD::pool', 'count()', '5', '7'],\n"
            "  ['GOLD::pool', 'updatedAt', '(absent)', '<block time>'],\n]\n"
        ),
    }
    approved = f"{_APPROVED_FOLDER}/{_SCRIPT}_Deploy.gold.approved.toml"
    received = f"{_APPROVED_FOLDER}/{_SCRIPT}_Deploy.gold.received.toml"
    verified = {}
    for case, text in held.items():
        (tmp_path / case / "work" / _APPROVED_FOLDER).mkdir(parents=True)
        if text is not None:
            (tmp_path / case / "work" / approved).write_text(text)
        run = _verify_run(
            tmp_path / case,
            "verify-script",
            [_SCRIPT_PATH, *_ON_THE_NODE],
            readings=_GOLD_READINGS,
            monkeypatch=monkeypatch,
        )
        verified[case] = run["verified"]

    assert verified == {
        "none": forge_test_runs.Verified(0, [f"approve, once reviewed: mv {received} {approved}"], 1, waiting=True),
        "other": forge_test_runs.Verified(1, [f"review: git difftool --no-index --no-prompt {received} {approved}"], 1),
        "refused": forge_test_runs.Verified(1, [f"fix: {approved}"], 1),
        "same": forge_test_runs.Verified(0, [], 1),
    }


# A rule of the approved file that takes no change because its text is not escaped is printed at its line,
# `<file>:<line>:`, after the diff, so it stands beside the step that acts on it.
def test_verify_prints_a_rule_whose_text_is_not_escaped_between_the_diff_and_the_step(tmp_path):
    approved = tmp_path / "work" / _APPROVED_FOLDER / f"{_SCRIPT}_Deploy.gold.approved.toml"
    approved.parent.mkdir(parents=True)
    approved.write_text(
        "names = [\n]\nrules = [\n  ['GOLD::pool', 'count()', '5', '7', 1],\n]\n"
        "state = [\n  ['GOLD::pool', 'updatedAt', '(absent)', '<block time>'],\n]\n"
    )

    seen = _verify_run(tmp_path, "verify-script", [_SCRIPT_PATH, *_ON_THE_NODE], readings=_GOLD_READINGS)

    assert seen["status"] == 1, seen["stderr"]
    lines = seen["stderr"].splitlines()
    step = next(index for index, line in enumerate(lines) if line.startswith("      review: git difftool"))
    named = f"      {_APPROVED_FOLDER}/{approved.name}:4: the rule takes no change; with `count\\(\\)` for `count()`, "
    assert lines[step - 1].startswith(named), seen["stderr"]
    assert "      +  ['GOLD::pool', 'count()', '5', '7']," in lines[: step - 1], seen["stderr"]


# An approved file holding the received text, notes aside, passes.
def test_verify_passes_when_the_approved_file_holds_the_received_text(tmp_path):
    approved = tmp_path / "work" / _APPROVED_FOLDER / f"{_SCRIPT}_Deploy.gold.approved.toml"
    approved.parent.mkdir(parents=True)
    approved.write_text(
        "names = [\n]\nrules = [\n]\nstate = [\n  ['GOLD::pool', 'count()', '5', '7'], # the batch's count\n"
        "  ['GOLD::pool', 'updatedAt', '(absent)', '<block time>'],\n]\n"
    )

    seen = _verify_run(tmp_path, "verify-script", [_SCRIPT_PATH, *_ON_THE_NODE], readings=_GOLD_READINGS)

    assert seen["status"] == 0, seen["stderr"]
    assert not approved.with_name(f"{_SCRIPT}_Deploy.gold.received.toml").exists()


# verify lists the changes each rule of the approved file took in the check folder's ruled.tsv, and prints its path.
def test_verify_lists_the_changes_the_rules_took_in_the_check_folder(tmp_path):
    approved = tmp_path / "work" / _APPROVED_FOLDER / f"{_SCRIPT}_Deploy.gold.approved.toml"
    approved.parent.mkdir(parents=True)
    approved.write_text("names = [\n]\nrules = [\n  ['GOLD::pool', '.*', '.*', '.*', 2],\n]\nstate = [\n]\n")

    seen = _verify_run(tmp_path, "verify-script", [_SCRIPT_PATH, *_ON_THE_NODE], readings=_GOLD_READINGS)

    assert seen["status"] == 0, seen["stderr"]
    ruled = f"tmp/verify/{_SCRIPT}_Deploy/checks/gold/ruled.tsv"
    assert (seen["work"] / ruled).read_text() == (
        "GOLD::pool\t.*\t.*\t.*\t2\nGOLD::pool\tcount()\t5\t7\nGOLD::pool\tupdatedAt\t(absent)\t<block time>\n"
    )
    assert f"INFO  ruled:      {ruled}" in seen["stderr"].splitlines(), seen["stderr"]


# A batch's received text holds its execution: each transfer and role update it logged, every address named, a
# section for each kind after the state, `transfers`, `roles` and `ether`, its word followed by what its lines' fields
# hold: a transfer's and a role update's as the logs are written, the ether's as the check writes it.
def test_verify_batch_approves_the_executions_transfers_and_role_updates(tmp_path):
    (tmp_path / "work" / _APPROVED_FOLDER).mkdir(parents=True)
    batch, node = _local_execution()
    seen = _verify_run(
        tmp_path,
        "verify-batch",
        [f"deployments/local/mainnet/batch/{_SILVER_BATCH}", "--network", "mainnet", "--local", "--block", "101"],
        batches={_SILVER_BATCH: batch},
        node=node,
        readings=_GOLD_READINGS,
    )

    received = seen["work"] / _APPROVED_FOLDER / f"{_SCRIPT}_Batch.gold.received.toml"
    text = received.read_text()
    assert [line for line in text.splitlines() if " = [" in line][3:] == [
        "transfers = [ # token, from, to, amount in wei",
        "roles = [ # contract, holder, its roles after the update",
        "ether = [ # from, to, amount in wei",
    ], text
    read = tomllib.loads(text)
    assert [len(read[word]) for word in ("transfers", "roles", "ether")] == [2, 1, 0]
    executed = [field for word in ("transfers", "roles") for entry in read[word] for field in entry]
    assert all("0x" not in field for field in executed), executed


# verify-batch gives the check the execution's transactions, a hash a line in their order, so it can replay them to
# find the slots they wrote.
def test_verify_batch_gives_the_check_the_executions_transactions(tmp_path):
    batch, node = _local_execution()
    seen = _verify_run(
        tmp_path,
        "verify-batch",
        [f"deployments/local/mainnet/batch/{_SILVER_BATCH}", "--network", "mainnet", "--local", "--block", "101"],
        batches={_SILVER_BATCH: batch},
        node=node,
    )

    assert seen["status"] == 0, seen["stderr"]
    (call,) = seen["calls"]
    folder = f"tmp/verify/{_SCRIPT}_Batch"
    assert call["env"]["BAO_CHECK_TRANSACTIONS"] == f"{folder}/transactions.tsv"
    assert (seen["work"] / folder / "transactions.tsv").read_text() == f"{'0x' + 'a' * 64}\n{'0x' + 'b' * 64}\n"


# verify-batch names the transaction that follows the execution in its block, where the check reads the state just
# after the execution: a Safe execution between two other transactions is followed by the later one.
def test_verify_batch_gives_the_check_the_transaction_after_the_execution_in_its_block(tmp_path):
    content = json.loads((_SAFE_EXECUTION / _MEASURED_BATCH).read_text())
    measured = (_SAFE_EXECUTION / "execution-input.hex").read_text().strip()
    execution, following = "0x" + "e" * 64, "0x" + "2" * 64
    node = {
        "blocks": {
            "26427184": {
                "transactions": [
                    _sent("0x" + "1" * 64, _TARGET_A, "0x", sender=_TARGET_B),
                    _sent(execution, "0x9babfc1a1952a6ed2cac1922bffe80c0506364a2", measured),
                    _sent(following, _TARGET_B, "0x", sender=_TARGET_A),
                ]
            }
        },
        "receipts": {execution: _receipt()},
    }
    seen = _verify_run(
        tmp_path,
        "verify-batch",
        [f"deployments/local/mainnet/batch/{_MEASURED_BATCH}", "--network", "mainnet", "--block", "26427184"],
        batches={_MEASURED_BATCH: content},
        node=node,
    )

    assert seen["status"] == 0, seen["stderr"]
    assert seen["calls"][0]["env"]["BAO_CHECK_FOLLOWING"] == following
    assert f"INFO  following:  {following}" in seen["stderr"].splitlines()


# run-batch's execution is its block's every transaction: verify-batch names no following one, and drops one the
# caller's environment names, which is not this execution's.
def test_verify_batch_names_no_following_transaction_when_the_execution_ends_its_block(tmp_path, monkeypatch):
    monkeypatch.setenv("BAO_CHECK_FOLLOWING", "0x" + "f" * 64)
    batch, node = _local_execution()
    seen = _verify_run(
        tmp_path,
        "verify-batch",
        [f"deployments/local/mainnet/batch/{_SILVER_BATCH}", "--network", "mainnet", "--local", "--block", "101"],
        batches={_SILVER_BATCH: batch},
        node=node,
    )

    assert seen["status"] == 0, seen["stderr"]
    assert "BAO_CHECK_FOLLOWING" not in seen["calls"][0]["env"]
    assert "INFO  following:  none, the execution ends block 101" in seen["stderr"].splitlines()


def test_verify_batch_stops_before_forge_when_the_block_holds_no_execution_of_the_batch(tmp_path):
    batch, node = _local_execution(differing=True)
    file = f"deployments/local/mainnet/batch/{_SILVER_BATCH}"
    seen = _verify_run(
        tmp_path,
        "verify-batch",
        [file, "--network", "mainnet", "--local", "--block", "101"],
        batches={_SILVER_BATCH: batch},
        node=node,
    )

    assert seen["status"] == 1
    assert (
        f"      block 101 on local holds no execution of {file}'s 2 calls: it holds 2 transactions, none of them the "
        "Safe's execution of those calls, and not exactly those calls from one sender"
    ) in seen["stderr"].splitlines(), seen["stderr"]
    assert seen["calls"] == []


def test_verify_batch_on_a_network_finds_the_safes_execution_among_the_blocks_transactions(tmp_path):
    # the measured execution of BTC::stETH's v3 upgrade, between two other transactions of its block
    content = json.loads((_SAFE_EXECUTION / _MEASURED_BATCH).read_text())
    measured = (_SAFE_EXECUTION / "execution-input.hex").read_text().strip()
    execution = "0x" + "e" * 64
    node = {
        "blocks": {
            "26427184": {
                "transactions": [
                    _sent("0x" + "1" * 64, _TARGET_A, "0x", sender=_TARGET_B),
                    _sent(execution, "0x9babfc1a1952a6ed2cac1922bffe80c0506364a2", measured),
                    _sent("0x" + "2" * 64, _TARGET_B, "0x", sender=_TARGET_A),
                ]
            }
        },
        "receipts": {execution: _receipt()},
    }
    seen = _verify_run(
        tmp_path,
        "verify-batch",
        [f"deployments/local/mainnet/batch/{_MEASURED_BATCH}", "--network", "mainnet", "--block", "26427184"],
        batches={_MEASURED_BATCH: content},
        node=node,
    )

    assert seen["status"] == 0, seen["stderr"]
    assert seen["calls"][0]["env"]["BAO_CHECK_NODE"] == "mainnet"
    assert seen["calls"][0]["argv"][-1] == "^Upgrade_MarketsToV3_mainnet_Batch$"
    assert f"INFO  execution:  {execution}" in seen["stderr"].splitlines()
    assert ["rpc", "eth_getTransactionReceipt", execution, "--rpc-url", "mainnet"] in seen["casts"]


def test_verify_batch_stops_when_the_execution_reverted(tmp_path):
    batch, node = _local_execution()
    node["receipts"]["0x" + "b" * 64]["status"] = "0x0"
    file = f"deployments/local/mainnet/batch/{_SILVER_BATCH}"
    seen = _verify_run(
        tmp_path,
        "verify-batch",
        [file, "--network", "mainnet", "--local", "--block", "101"],
        batches={_SILVER_BATCH: batch},
        node=node,
    )

    assert seen["status"] == 1
    assert (
        f"      transaction {'0x' + 'b' * 64}, of the batch's execution in block 101, reverted"
        in seen["stderr"].splitlines()
    )
    assert seen["calls"] == []


def _signer_acts_in(node: dict, blocks: list[int]) -> dict:
    """`node`, at its head at block 102, where owner() of the SILVER batch's first target is `_SIGNER`, whose
    transaction count rises in `blocks`."""
    return {**node, "head": hex(102), "owners": {_TARGET_A: _SIGNER}, "actions": {_SIGNER: blocks}}


# Without --block, verify-batch reads the block that executes the batch: the first after the deploy's block that makes
# its calls, of those its signer acts in (`batch_execution.first_execution`). It prints how that is known.
def test_verify_batch_reads_the_block_that_executes_the_batch_by_default(tmp_path):
    batch, node = _local_execution()
    file = f"deployments/local/mainnet/batch/{_SILVER_BATCH}"
    seen = _verify_run(
        tmp_path,
        "verify-batch",
        [file, *_ON_THE_NODE],
        batches={_SILVER_BATCH: batch},
        node=_signer_acts_in(node, [101]),
    )

    assert seen["status"] == 0, seen["stderr"]
    assert seen["calls"][0]["env"]["BAO_CHECK_BLOCK"] == "101"
    assert (
        f"INFO  block:      101, the batch's block: block 101 makes the batch's calls: the first block after "
        f"{_DEPLOY_BLOCK} that does, of those {_SIGNER}'s transaction count rises in"
    ) in seen["stderr"].splitlines(), seen["stderr"]


# Without --block, a node that holds no execution of the batch after its deploy stops verify-batch before forge runs,
# saying how that is known; so does a node that holds no deploy of the batch's script.
def test_verify_batch_without_a_block_stops_when_the_node_holds_no_execution_of_the_batch(tmp_path):
    batch, node = _local_execution()
    file = f"deployments/local/mainnet/batch/{_SILVER_BATCH}"
    seen = _verify_run(
        tmp_path, "verify-batch", [file, *_ON_THE_NODE], batches={_SILVER_BATCH: batch}, node=_signer_acts_in(node, [])
    )

    assert seen["status"] == 1
    assert (
        f"      local holds no execution of {file}: no block after {_DEPLOY_BLOCK}, up to the node's head at 102, makes "
        f"the batch's calls; {_SIGNER}'s transaction count rises in blocks: none"
    ) in seen["stderr"].splitlines(), seen["stderr"]
    assert seen["calls"] == []


def test_verify_batch_without_a_block_stops_when_the_node_holds_no_deploy_of_its_script(tmp_path):
    batch, node = _local_execution()
    file = tmp_path / "work" / "elsewhere" / _SILVER_BATCH
    file.parent.mkdir(parents=True)
    file.write_text(json.dumps(batch))
    seen = _verify_run(
        tmp_path,
        "verify-batch",
        [f"elsewhere/{_SILVER_BATCH}", *_ON_THE_NODE],
        node=_signer_acts_in(node, [101]),
        sent=None,
    )

    assert seen["status"] == 1
    assert (
        f"      local holds no deploy of {_SCRIPT}: forge holds no record of the script in broadcast/{_SCRIPT}.s.sol, "
        "a broadcast or a dry run, and deployments/local/mainnet/batch holds no batch it saved"
    ) in seen["stderr"].splitlines(), seen["stderr"]
    assert seen["calls"] == []


@pytest.mark.parametrize(
    "arguments, status, refusal",
    [
        (["--local", "--block", "101"], 2, "verify-batch: error: the following arguments are required: --network"),
        (
            ["--salt", "harbor_v2", "--network", "mainnet", "--local", "--block", "101"],
            1,
            f"deployments/local/mainnet/batch/{_SILVER_BATCH} names the salt harbor_v1 in meta.name; --salt gives "
            "harbor_v2",
        ),
        (
            ["--network", "mainnet", "--local", "--block", "latest"],
            2,
            "verify-batch: error: argument --block: takes a block number, not 'latest'",
        ),
        (["--network", "mainnet", "--local", "--block", "102"], 1, "local holds no block 102"),
    ],
)
def test_verify_batch_without_a_network_given_a_salt_its_file_does_not_name_or_a_block_not_held_is_refused(
    tmp_path, arguments, status, refusal
):
    batch, node = _local_execution()
    seen = _verify_run(
        tmp_path,
        "verify-batch",
        [f"deployments/local/mainnet/batch/{_SILVER_BATCH}", *arguments],
        batches={_SILVER_BATCH: batch},
        node=node,
    )

    assert seen["status"] == status
    # a refusal is a line of its own, or the text of an error record, indented under its level
    assert refusal in [line.strip() for line in seen["stderr"].splitlines()], seen["stderr"]
    assert seen["calls"] == []


def test_verify_batch_refuses_a_file_not_named_as_run_script_names_a_batch(tmp_path):
    seen = _verify_run(
        tmp_path,
        "verify-batch",
        ["deployments/local/mainnet/batch/Deploy.json", "--network", "mainnet", "--local", "--block", "101"],
        batches={"Deploy.json": _batch([(_TARGET_A, "0x01")])},
    )

    assert seen["status"] == 1
    assert (
        "      Deploy.json is not named as run-script names a batch file: <Script>_<time>[_<suffix>].json"
        in seen["stderr"].splitlines()
    )
    assert (seen["calls"], seen["casts"]) == ([], [])
