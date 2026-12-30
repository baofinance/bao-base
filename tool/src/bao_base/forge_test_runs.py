"""The forge runs `run test`, `run gas`, `run coverage`, `run verify-script` and `run verify-batch` make.

One command each, built here, so that they agree on what every run gets and differ only in what each is
for. The entry points are `run_test`, `run_gas`, `run_coverage`, `run_verify_script` and `run_verify_batch`;
each of the first three hands its run's name and the command line's arguments to `main`, and the last two hand
theirs to `verify_script` and `verify_batch`.
tests/bin/test_forge_test_runs.py pins every command and setting below.

Every run gets:

- The verbosity BAO_BASE_VERBOSITY asks for, as -v, -vv and so on. Without it, test and coverage run with
  -v, and gas with -s, which shows a failing test's logs and nothing else.

- --no-dynamic-test-linking, which works around a forge defect that makes tests pass against source they
  cannot pass against. Dynamic test linking (on by default since forge 1.8.0) rewrites `new Contract(...)`
  in a test into a deploy performed at run time, so the test file no longer needs recompiling when only
  that contract's body changes - and the build cache stops recompiling it. When the rewrite is not applied
  to a contract the cache skips the recompile anyway, so the test keeps running the creation code compiled
  into it earlier. Verified on forge 1.8.1: an edited aggregator reported all tests passing with gas figures
  identical to the digit, against a return statement that could not produce them. Reported as
  https://github.com/foundry-rs/foundry/issues/16682, which forge 1.8.3 fixed for contracts in the src
  directory. A contract outside src - how harbor's tests reach bao-base in lib/ - still loses the change on
  1.8.3, however it is imported: https://github.com/foundry-rs/foundry/issues/16901. Both bodies are kept
  in bug-reports/. Remove this flag once forge fixes 16901 - not before.
  tests/toolchain/test_forge_dynamic_test_linking.py fails if this flag is removed while the defect stands.
  The gas run has its own cache (--cache-path cache/_gas), so it goes stale independently of the test run:
  verified on forge 1.8.1, an edited contract reported the SAME gas to the digit, which is the one number
  that run exists to measure and the one a regression baseline would then freeze.

- --nmp "script/**/*.t.sol": the tests under script/ are the checks of a script's deploy and batch, read on
  the node they ran on by verify-script and verify-batch, and not the project's test suite.

- --gas-limit 18446744073709551615: the block gas limit of a test's own chain, lifted to the maximum so
  that a setUp deploying a whole stack is not capped at forge's default of 2^30. A forked test takes the
  forked block's limit instead, whatever this says. A run setting, so it lives here rather than in a
  project's foundry.toml, where it would reach forge script as well.

- --disable-block-gas-limit: a forked test takes the forked block's gas limit (60M on mainnet) in place of
  the one above, and one call running a whole deploy or upgrade - what a script sends as many transactions
  - exceeds it. So does a setUp deploying a stack of contracts under coverage, the one run that compiles
  with the optimizer off (forge does that so line data maps back to source), which inflates every
  contract's deployed code and with it the 200 gas per byte charged to deposit that code - a 40KB contract
  costs over 8M gas to deploy. Either way the create halts out of gas and setUp reverts with no indication
  of why. Lifted by the runs alone: in foundry.toml it would reach a script's simulation too, where the
  check is what catches a transaction no block can hold; doctor refuses it there.

- The invariant settings, as environment variables, so that no project's foundry.toml has to carry them:
  a handler call that reverts fails the run - forge discards such a call unless told otherwise, and the run
  then passes however many revert, so a handler whose every call reverts proves nothing; and the shared
  tuning of 64 runs at depth 128 as defaults, which a caller raises for a longer run by hand, as in
  `FOUNDRY_INVARIANT_RUNS=5000 yarn test --match-contract SomeInvariant`. The first is not a default a
  caller can lower: a run that passed over reverts would be a pass that proves nothing.

- A results/ folder: tests write their regression output there, which forge's fs_permissions allow but do
  not create.

What each run is for:

- test: --deny never keeps the build cache. With warnings denied (foundry.toml's `deny = "warnings"`), forge
  1.8.4 keeps none, because cached artifacts do not carry the warnings a warm build would have to re-check
  (https://github.com/foundry-rs/foundry/pull/17202), so every run would recompile the whole project.
  Warnings are still printed; gas is the run that fails on them.
  tests/toolchain/test_forge_deny_warnings_cache.py fails if either half of that changes.
  A failure the provider caused is re-run once. forge writes each test's result to tmp/forge-test-results.json
  (--json-file), and when every failure in the run reads as the provider's - its JSON-RPC error ("server
  returned an error response"), forge's retries on its refusals exhausted ("Max retries exceeded"), the
  fork backend's read failing ("Failed to send/recv"), or a request that got no answer ("error sending
  request") - the run names each failure and runs forge again
  with the same arguments and `--match-contract` naming the failed suites, whole: a suite whose setUp failed
  has every test to run again. (forge's own `--rerun` records a test's failure but not a setUp's, and with
  nothing recorded runs everything.) The re-run's status is the run's. A failure that is not the provider's
  fails the run at once and re-runs nothing: a re-run would only delay a real failure, and would hide a test
  that fails on its own. The run ends by saying what it did: the provider's failures with each reason and
  whether the re-run passed or what still failed, or the failures it did not re-run, the provider's beside
  them, or that forge left no results file. A results file left by an earlier run is removed before forge
  runs, so one that is missing afterwards means forge wrote none.

- gas: the gas report, measured under --isolate, where every top-level call becomes its own transaction,
  with the fuzz seed pinned so two runs of the same code measure the same calls. `--no-match-test
  _notInGasReport` opts a test out of this run by name, the only selector forge offers: a many-iteration
  stress test can cost hundreds of times its neighbours while adding nothing the shorter tests do not
  already measure for the same functions. Such a test keeps that suffix; it still runs under test and
  coverage, where the iterations earn their keep. forge takes only the LAST --no-match-test, so a caller's
  own replaces this one rather than combining with it. --deny warnings makes this the run that fails on a
  compiler warning. Coverage cannot be the gate: it compiles with the optimizer off, and solc then warns
  that the larger contracts exceed the code size limit. Under denied warnings forge 1.8.4 keeps no cache,
  so this run always compiles in full and cache/_gas stays empty until forge caches again.
  The pinned seed alone does not fix the calls: forge also draws fuzz and invariant inputs from the
  constants in the deployed bytecode, so an edit to any contract changes them, and with them a function's
  measured maximum. A comment is enough, through the metadata hash solc appends to the bytecode. So this run
  sets FOUNDRY_FUZZ_INCLUDE_PUSH_BYTES and FOUNDRY_INVARIANT_INCLUDE_PUSH_BYTES to false, replacing a
  caller's own value: forge 1.9.0 has no flag for either. Measured in harbor-yield on forge 1.9.0: with the
  constants in, three edits to one library, the last to a comment alone, each changed how often an
  untouched function was called (1047 times before, then 1056, 1051 and 1054) and moved its maximum by up
  to 41k gas; with them out, the library before and after a change of behaviour gave the same maxima. The
  test and coverage runs keep forge's default, as the constants help the fuzzer find a bug.
  This removes the largest cause, not every one. With the constants out, an edit to the library still
  changed the invariant campaign by a call (1052 calls against 1053, and 1059 against 1060), and between two
  runs one maximum moved by 34k gas for a reason not found. A maximum that only a fuzz or invariant test
  reaches is less stable than one a deterministic test reaches, whose gas moved by 12 at most across a
  comment-only edit.

- coverage: --fuzz-seed 1: the baseline this run feeds (regression/coverage.txt) is compared exactly, so two
  runs of the same code must fuzz with the same inputs - an unpinned seed lets a branch that only some
  inputs reach come and go, and report a change that is not one. BAO_COVERAGE_RUN tells the Solidity code
  it is under coverage.

gas and coverage run deploy scripts whose logs go under BAO_DEPLOYMENT_LOGS_ROOT, a folder under tmp/ that
the run makes and removes. Neither is re-run on a provider failure: each reports one run, and a re-run's
report would be partial.

- verify (verify-script, verify-batch): the checks of a deploy and of a Safe batch, read on the node they ran on.
  Each takes the command line run-script and run-batch share (`command_line`): verify-script run-script's, the script
  by its path; verify-batch run-batch's, the batch file. Each reads its subject's block, BAO_CHECK_BLOCK, the block
  `--block` gives, or else: verify-script the deploy's, of its last transaction (`script_deploy.deployed`), as the node
  may have moved on since; verify-batch the block that executes the batch, the first after the deploy's to make its
  calls (`batch_execution.first_execution`). Each gives forge `-v` counted, then what follows `--`. Each runs
  the check contract named after the script, <Script>_Deploy or <Script>_Batch, wherever script/verify/ holds
  it. forge runs tests only from its configured test directory: a filter outside it, or one matching nothing,
  reports no tests and exits 0, a check that checks nothing and passes. So this points the test directory at
  script/verify (FOUNDRY_TEST), and fails unless forge's results show a test ran. Its build is out/_verify and
  cache/_verify: forge's cache records the test directory and starts afresh when it differs, so a shared build
  would recompile every file each time a verify run and the test run follow each other. Measured in harbor on
  forge 1.10.0: 335 files in 39 s to another test directory, 520 in 173 s back; the artifacts are the same in
  both builds. --deny never keeps that cache, as in the test run. Requests are paced at 50 compute units a
  second (--compute-units-per-second, which reaches a fork a test creates) for a provider that refuses a
  burst. forge's output goes to the terminal, which a caller saves as it saves run-script's and run-batch's,
  the run's own messages with it.
  The node is always named, `local` with --local and the network's alias without, as BAO_CHECK_NODE. The
  listing of the node's state file, deployments/[local/]<net>/<salt>.state.json, and of each of bao-base's for the
  network that the project's lib/bao-base holds (deployment_snap's), is written before forge runs and
  named as BAO_CHECK_LISTING; the folder of each check's readings is BAO_CHECK_FOLDER, which a run removes
  first, so the readings in it are this run's, and sorts after forge, for a person to compare; the batch file
  is BAO_CHECK_BATCH_FILE, for verify-script the last the deploy's run saved in the node's batch folder, none when
  it saved none. verify-batch first finds the batch's execution in the block (batch_execution),
  stopping before forge when the block holds none or when it reverted; then it
  writes the Transfer logs of the execution to transfers.tsv and its RolesUpdated logs to role-updates.tsv; and
  names their parties, parties.tsv, BAO_CHECK_PARTIES, for the check to read their entries. Each run prints what it
  names. Its files go in --out <folder>, by default tmp/verify/ and the check's name: forge writes each
  test's result there (results.json), and a failure the provider caused is re-run once, as the test run's are.
  Each failure a step acts on is printed with it: a check contract to write, the move that approves a received file,
  the diff tool's review of a received file and its approved file, or an approved file to fix. A received file with
  no approved file is no failure on the local node, where a check's first file is approved: it waits for approval,
  printed with the move that approves it. On a network it fails, as the network's check compares with the file
  approved on the local node. The run returns the steps with its exit status and whether a received file waits
  (`Verified`), for run-and-verify's summary.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import shlex
import shutil
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from bao_base import (
    anvil_fork,
    batch_execution,
    check_approval,
    command_line,
    deployment_snap,
    log,
    program,
    script_deploy,
)
from bao_base.provider_failures import reads_as_the_providers

LOGGER = logging.getLogger(__name__)

# where the test run has forge write each test's result, and where the gas run builds, which gas_usd
# reads each contract's ABI from
_TEST_RESULTS = "tmp/forge-test-results.json"
GAS_BUILD = "out/_gas"
# the build the checks of a deploy and a batch run from, its errors the ones a revert is named by
VERIFY_BUILD = "out/_verify"
# the most memory a check's EVM execution may take, 1 GiB, past forge's 128 MiB: a check holds its readings of both
# points until it ends, which grow with the contracts it reads
VERIFY_MEMORY_LIMIT = str(1 << 30)

_LIFTED = [
    "--gas-limit",
    "18446744073709551615",
    "--disable-block-gas-limit",
    "--no-dynamic-test-linking",
]
_EVERY_RUN = [*_LIFTED, "--nmp", "script/**/*.t.sol"]

# the folder forge's test directory is pointed at for the checks of the scripts' deploys and batches
CHECKS = Path("script/verify")

# what the verify runs tell the checks: the listing's path; the folder each check writes its readings to; the node a
# check reads, by its foundry.toml alias; the batch file; the block a batch is checked at, and the Transfer and the
# RolesUpdated logs of its execution there; the transactions the check replays, a batch's execution's or a deploy's;
# the transaction that follows a batch's execution in its block when one does, and the file the check writes the ether
# the execution moved to
LISTING_VARIABLE = "BAO_CHECK_LISTING"
FOLDER_VARIABLE = "BAO_CHECK_FOLDER"
NODE_VARIABLE = "BAO_CHECK_NODE"
BATCH_FILE_VARIABLE = "BAO_CHECK_BATCH_FILE"
BLOCK_VARIABLE = "BAO_CHECK_BLOCK"
PARTIES_VARIABLE = "BAO_CHECK_PARTIES"
TRANSACTIONS_VARIABLE = "BAO_CHECK_TRANSACTIONS"
FOLLOWING_VARIABLE = "BAO_CHECK_FOLLOWING"
ETHER_VARIABLE = "BAO_CHECK_ETHER"

# What the fields of a line the check writes to the ether file hold, in order (NodeCheck's `checkTheBatch`)
ETHER_FIELDS = "from, to, amount in wei"


@dataclass(frozen=True)
class Verified:
    """What a check's run ends with: its exit status; the step that acts on each failure that has one, or on a received
    file that waits for approval, a line each, in the order found, as printed beside it; how many tests forge ran, a run
    of none having checked nothing; and whether a received file waits for approval, which on the local node is no
    failure."""

    status: int
    next_steps: list[str]
    tests: int
    waiting: bool = False


def verbosity(environ: Mapping[str, str], quiet: str) -> str:
    """The verbosity flag: -v, -vv ... for BAO_BASE_VERBOSITY above zero, else `quiet`."""
    level = int(environ.get("BAO_BASE_VERBOSITY") or 0)
    return "-" + "v" * level if level > 0 else quiet


def command(run: str, environ: Mapping[str, str], arguments: Sequence[str], results: str = _TEST_RESULTS) -> list[str]:
    """The forge command the run `run` makes, with the caller's `arguments` after the run's own. The test and
    verify runs have forge write each test's result to `results`."""
    if run == "verify":
        own = [
            "forge",
            "test",
            verbosity(environ, "-v"),
            *_LIFTED,
            "--deny",
            "never",
            "--out",
            VERIFY_BUILD,
            "--cache-path",
            f"cache/_{run}",
            "--compute-units-per-second",
            "50",
            "--memory-limit",
            VERIFY_MEMORY_LIMIT,
            "--json-file",
            results,
        ]
    elif run == "test":
        own = [
            "forge",
            "test",
            verbosity(environ, "-v"),
            *_EVERY_RUN,
            "--deny",
            "never",
            "--summary",
            "--json-file",
            results,
        ]
    elif run == "gas":
        own = [
            "forge",
            "test",
            verbosity(environ, "-s"),
            "--out",
            GAS_BUILD,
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
    elif run == "coverage":
        own = [
            "forge",
            "coverage",
            verbosity(environ, "-v"),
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
    else:
        raise ValueError(f"no such run: {run}")
    return [*own, *arguments]


def invariant_settings(environ: Mapping[str, str]) -> dict[str, str]:
    """The invariant settings every run hands forge: the forced one, and the tuning as defaults a caller's
    own value replaces. An empty value counts as unset, as it does in a shell."""
    return {
        "FOUNDRY_INVARIANT_FAIL_ON_REVERT": "true",
        "FOUNDRY_INVARIANT_RUNS": environ.get("FOUNDRY_INVARIANT_RUNS") or "64",
        "FOUNDRY_INVARIANT_DEPTH": environ.get("FOUNDRY_INVARIANT_DEPTH") or "128",
    }


def _failures(results: Path) -> dict[str, dict[str, str]]:
    """The failed tests in forge's results file `results`, by suite, each with its reason."""
    failures: dict[str, dict[str, str]] = {}
    for suite, body in json.loads(results.read_text()).items():
        for test, outcome in body["test_results"].items():
            if outcome["status"] == "Failure":
                failures.setdefault(suite, {})[test] = outcome.get("reason") or ""
    return failures


def _count(failures: Mapping[str, Mapping[str, str]]) -> int:
    """The number of failed tests in `failures`."""
    return sum(len(tests) for tests in failures.values())


def _some(count: int, noun: str) -> str:
    """`count` of `noun`, in the plural when there is not exactly one: "1 test", "2 suites"."""
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def _say(heading: str, failures: Mapping[str, Mapping[str, str]]) -> None:
    """Say `heading` and a line per failed test in `failures`: its suite, its name and its reason's first line."""
    lines = [
        f"{suite} {test}: {reason.splitlines()[0] if reason else ''}"
        for suite, tests in failures.items()
        for test, reason in tests.items()
    ]
    LOGGER.info("\n".join([heading, *lines]))


def main(run: str, arguments: Sequence[str]) -> int:
    """Make the run `run` with the caller's `arguments`; forge's exit status."""
    environ = {**os.environ, **invariant_settings(os.environ)}
    Path("results").mkdir(exist_ok=True)
    logs_root: str | None = None
    Path("tmp").mkdir(exist_ok=True)
    if run in ("gas", "coverage"):
        # named from the working directory, as the tests' file permissions are
        logs_root = os.path.relpath(tempfile.mkdtemp(dir="tmp"))
        environ["BAO_DEPLOYMENT_LOGS_ROOT"] = logs_root
    if run == "gas":
        environ["FOUNDRY_FUZZ_INCLUDE_PUSH_BYTES"] = "false"
        environ["FOUNDRY_INVARIANT_INCLUDE_PUSH_BYTES"] = "false"
    if run == "coverage":
        environ["BAO_COVERAGE_RUN"] = "true"
    forge = command(run, environ, arguments)
    log.show_version("forge")
    try:
        if run == "test":
            return _with_a_rerun(forge, Path(_TEST_RESULTS), lambda call: _plain(call, environ))
        LOGGER.info("+ " + shlex.join(forge))
        return program.run(forge, env=environ)
    finally:
        if logs_root is not None:
            shutil.rmtree(logs_root, ignore_errors=True)


def _plain(forge: list[str], environ: Mapping[str, str]) -> int:
    """forge's exit status, its output left to the terminal. A forge a signal ended raises program.Stopped."""
    return program.run(forge, env=environ)


def _with_a_rerun(forge: list[str], results: Path, launch: Callable[[list[str]], int]) -> int:
    """Run `forge` through `launch`, and once more the suites it failed when the provider caused every failure;
    the last run's exit status. forge writes each test's result to `results`, which a run removes first."""
    LOGGER.info("+ " + shlex.join(forge))
    results.unlink(missing_ok=True)
    status = launch(forge)
    if status == 0:
        return status
    if not results.is_file():
        LOGGER.info("no results file; nothing re-run")
        return status
    failures = _failures(results)
    providers = {
        suite: {test: reason for test, reason in tests.items() if reads_as_the_providers(reason)}
        for suite, tests in failures.items()
    }
    providers = {suite: tests for suite, tests in providers.items() if tests}
    others = {
        suite: {test: reason for test, reason in tests.items() if not reads_as_the_providers(reason)}
        for suite, tests in failures.items()
    }
    others = {suite: tests for suite, tests in others.items() if tests}
    if others:
        _say(f"not re-run: {_count(others)} failed for reasons not the provider's:", others)
        if providers:
            _say(f"beside {_count(providers)} the provider failed:", providers)
        return status
    if providers:
        summary = f"the provider failed {_some(_count(providers), 'test')} in {_some(len(providers), 'suite')}"
        LOGGER.info(f"{summary}; re-running them once")
        # the suites by their contract names, which is what --match-contract matches
        names = "|".join(re.escape(suite.rsplit(":", 1)[-1]) for suite in providers)
        rerun = [*forge, "--match-contract", f"^({names})$"]
        LOGGER.info("+ " + shlex.join(rerun))
        results.unlink(missing_ok=True)
        status = launch(rerun)
        _say(f"{summary}; re-run once:", providers)
        if not results.is_file():
            LOGGER.info("re-run: no results file")
        elif still := _failures(results):
            _say(f"re-run: {_count(still)} still failed:", still)
        else:
            LOGGER.info("re-run: all passed")
    return status


def _sort_readings(checks: Path) -> None:
    """Sort each check's readings in `checks`, before and after, a line each, for a person to compare."""
    if checks.is_dir():
        for read in sorted(checks.glob("*/before.tsv")) + sorted(checks.glob("*/after.tsv")):
            read.write_text("".join(f"{line}\n" for line in sorted(read.read_text().splitlines()) if line))


def _tests_ran(results: Path) -> int:
    """How many tests forge's results file `results` holds; none when forge wrote none."""
    if not results.is_file():
        return 0
    return sum(len(body["test_results"]) for body in json.loads(results.read_text()).values())


def _block_number(text: str) -> int:
    """The block number `text`, the value given to --block, is: digits alone."""
    if not re.fullmatch(r"[0-9]+", text):
        raise argparse.ArgumentTypeError(f"takes a block number, not '{text}'")
    return int(text)


def _node_state(network: str, local: bool, salt: str) -> tuple[str, list[Path]]:
    """The node a check reads, by its foundry.toml alias, and the state files a check's listing is written from: the
    node's of the salt, and each of bao-base's for the network that the project's bao-base holds, each
    `<salt prefix>.state.json`, in the order of their names. A node
    state file that is not there stops the run, naming each salt its folder holds a state file of, and so does a local
    state folder that does not describe the local node (`anvil_fork.local_state_refusal`)."""
    node = "local" if local else network
    folder = Path("deployments") / "local" / network if local else Path("deployments") / network
    state = folder / f"{salt}.state.json"
    if not state.is_file():
        salts = sorted(path.name.removesuffix(".state.json") for path in folder.glob("*.state.json"))
        held = f"a state file for each of these salts: {', '.join(salts)}" if salts else "no state file"
        raise log.Failure(f"{state}: no such file\n{folder}/ holds {held}")
    if local:
        refusal = anvil_fork.local_state_refusal(folder, Path("deployments") / network)
        if refusal is not None:
            raise log.Failure(refusal)
    bao_base = Path("lib") / "bao-base" / "deployments" / network
    return node, [state, *sorted(path for path in bao_base.glob("*.state.json") if path.is_file())]


def _verify(
    contract: str,
    environ: Mapping[str, str],
    folder: Path,
    state_files: Sequence[Path],
    verbosity: int,
    arguments: Sequence[str],
    execution: Mapping[str, tuple[Path, str]],
    local: bool,
) -> Verified:
    """Run the check contract `contract`, wherever script/verify/ holds it, with `environ` naming what it reads and its
    files in `folder`: the listing written from `state_files`, its readings in checks/, forge's results. forge is given
    `-v` `verbosity` times, then `arguments`, the command line's after `--`, in their order. Then approve
    each check folder forge wrote, its changes and the lines of `execution` (each kind's section word to its file, as
    forge leaves it, and what its fields hold), on the local node when `local`. The run's exit status, a failure when no
    test ran or a check folder is not as approved, with how many tests ran and the step that acts on each failure: the
    approval's (`_approve`), which also says whether a received file waits for approval; or, for a run of no test given
    no `arguments`, the contract to write. A run of no test given `arguments` names them, and gives no step: they are
    what forge was given to match beside the contract."""
    folder.mkdir(parents=True, exist_ok=True)
    listing = folder / "listing.tsv"
    states = [json.loads(file.read_text()) for file in state_files]
    listing.write_text("\n".join(deployment_snap.listing_lines(states, deployment_snap.forge_inspect)) + "\n")
    checks = folder / "checks"
    # a folder an earlier run left would be read as this run's
    shutil.rmtree(checks, ignore_errors=True)
    LOGGER.info(f"listing:    {listing}, from {', '.join(map(str, state_files))}")
    LOGGER.info(f"readings:   {checks}")
    environ = {**environ, "FOUNDRY_TEST": str(CHECKS), LISTING_VARIABLE: str(listing), FOLDER_VARIABLE: str(checks)}
    results = folder / "results.json"
    given = [*command_line.verbosity_flag(verbosity), *arguments, "--match-contract", f"^{contract}$"]
    forge = command("verify", environ, given, results=str(results))
    log.show_version("forge")
    status = _with_a_rerun(forge, results, lambda call: _plain(call, environ))
    _sort_readings(checks)
    named = deployment_snap.state_names(states)
    tests = _tests_ran(results)
    if checks.is_dir():
        approval = _approve(contract, folder, results, execution, named, local)
    else:
        approval = Verified(0, [], tests)
    if status != 0:
        return Verified(status, approval.next_steps, tests)
    if tests == 0:
        nothing = f"forge ran no test of {contract} in {CHECKS}/: nothing was checked"
        if arguments:
            LOGGER.error(f"{nothing}\nforge was given, after --: {shlex.join(arguments)}")
            return Verified(1, [], tests)
        step = f"write: {contract}, a contract with a test, in {CHECKS}/"
        LOGGER.error(f"{nothing}\n{step}")
        return Verified(1, [step], tests)
    return approval


def _approve(
    contract: str,
    folder: Path,
    results: Path,
    execution: Mapping[str, tuple[Path, str]],
    named: Mapping[str, str],
    local: bool,
) -> Verified:
    """Compare each check folder in `folder`/checks with its approved file, `<contract>.<check>.approved.toml` beside
    the check's source (which forge's `results` name), a folder with none waiting for a reviewer's approval on the local
    node (`local`), where a check's first file is approved, and failing on a network, whose check compares with the file
    approved on the local node: the changes
    from the folder's before state to its after state, and the lines of each of `execution`'s files in a section of
    their own, named by the kind and opened by what its fields hold. Every
    address is named as the approved file names it, or proposed a name: an implementation's by the proxies the check
    read running it, as the check wrote it beside its readings (`implementations.tsv`); else the state files' (`named`,
    by lowercase address); else the check's own, written beside its readings (`names.tsv`); the block checked is a
    placeholder; a revert is
    written as its error where the check's build (`VERIFY_BUILD`) has it. The changes the approved file's rules took
    are listed in the folder's `ruled.tsv`. A folder not as
    approved is reported with the unified diff of the two, then each rule that takes no change for want of escaping, at
    its line. A failure when a folder is not as approved or an approved
    file has a problem, with the step that acts on each, printed beside it: the move that approves the received file,
    the diff tool's review of the two, or the approved file to fix; how many tests `results` holds; and whether a
    received file waits for approval."""
    ran = json.loads(results.read_text()) if results.is_file() else {}
    suites = [key for key in ran if key.endswith(f":{contract}")]
    if not suites:
        LOGGER.error(f"forge's results name no source of {contract}: no approved file to compare with")
        return Verified(1, [], _tests_ran(results))
    source = Path(suites[0].rsplit(":", 1)[0])
    kinds = {
        word: check_approval.Kind(fields, [line for line in file.read_text().splitlines() if line])
        for word, (file, fields) in execution.items()
    }
    errors = check_approval.build_errors(Path(VERIFY_BUILD))
    views = check_approval.build_views(Path(VERIFY_BUILD))
    status = 0
    steps: list[str] = []
    waiting = False
    for check in sorted(path for path in (folder / "checks").iterdir() if path.is_dir()):
        written = ("before.tsv", "after.tsv", "after-block.tsv", "names.tsv", "implementations.tsv")
        missing = [name for name in written if not (check / name).is_file()]
        if missing:
            LOGGER.error(f"{check}: no {' or '.join(missing)}, which a check writes")
            status = 1
            continue
        number, time = (check / "after-block.tsv").read_text().split()
        before, after, names, implementations = (
            (check / name).read_text().splitlines()
            for name in ("before.tsv", "after.tsv", "names.tsv", "implementations.tsv")
        )
        own, running = (
            {address.lower(): name for name, address in (line.split("\t") for line in lines if line)}
            for lines in (names, implementations)
        )
        approved = source.parent / f"{contract}.{check.name}.approved.toml"
        ruled = check / "ruled.tsv"
        try:
            check_approval.verify_check(
                check_approval.Readings(before, after, kinds),
                approved,
                ruled,
                {**own, **named, **running},
                {number: "<block>", time: "<block time>"},
                errors,
                views,
            )
        except check_approval.ApprovedFileRefused as refused:
            steps.append(f"fix: {refused.approved}")
            LOGGER.error(f"{refused}\n{steps[-1]}")
            status = 1
            continue
        except check_approval.NoApprovedFile as unapproved:
            steps.append(f"approve, once reviewed: mv {unapproved.received} {approved}")
            found = f"{check}: no approved file {approved}; this run's is {unapproved.received}"
            if local:
                waiting = True
                LOGGER.info(
                    "\n".join([f"{found}, waiting for your approval", *unapproved.diff.splitlines(), steps[-1]])
                )
            else:
                LOGGER.error("\n".join([found, *unapproved.diff.splitlines(), steps[-1]]))
                status = 1
        except check_approval.NotApproved as differs:
            # the reviewer's own diff tool, as git is set to open it, on the files themselves
            steps.append(f"review: git difftool --no-index --no-prompt {differs.received} {approved}")
            LOGGER.error(
                "\n".join(
                    [
                        f"{check}: not as {approved} approves; this run's is {differs.received}",
                        *differs.diff.splitlines(),
                        *(str(rule) for rule in differs.unescaped),
                        steps[-1],
                    ]
                )
            )
            status = 1
        else:
            LOGGER.info(f"approved:   {approved}")
        LOGGER.info(f"ruled:      {ruled}")
    return Verified(status, steps, _tests_ran(results), waiting)


def verify_script(argv: Sequence[str]) -> Verified:
    """`verify-script <script path> --salt <salt> --network <net> [--local] [--block <n>] [--out <folder>] [-v...] [--
    <forge arguments>]`: the checks of the script's deploy, the contract `<Script>_Deploy`, `<Script>` its file's name
    without .s.sol, read on the node at block n, by default the deploy's, of its last transaction, given the deploy's
    transactions (`script_deploy.deployed`). forge is given `-v` counted, then the arguments after `--`, in their order.
    A node that holds no deploy of the script raises a Failure. The run's exit status, with the step that acts on each
    failure (`_verify`)."""
    own, forge = command_line.split_at_double_dash(argv)
    parser = argparse.ArgumentParser(prog="verify-script", allow_abbrev=False)
    parser.add_argument("script", type=command_line.script_path)
    command_line.add_node_options(parser, salt_required=True)
    parser.add_argument("--block", type=_block_number)
    parser.add_argument("--out", type=Path)
    command_line.add_verbosity(parser)
    given = parser.parse_args(own)
    script = command_line.script_name(given.script)
    node, state_files = _node_state(given.network, given.local, given.salt)
    found, how = script_deploy.deployed(script, given.network, given.local)
    if found is None:
        raise log.Failure(f"{node} holds no deploy of {script}: {how}")
    if given.block is not None:
        block, which = given.block, "as --block gives it"
    else:
        block, which = found.block, "the deploy's block"
    contract = f"{script}_Deploy"
    folder = given.out if given.out is not None else Path("tmp") / "verify" / contract
    folder.mkdir(parents=True, exist_ok=True)
    transactions = folder / "transactions.tsv"
    transactions.write_text("".join(f"{transaction}\n" for transaction in found.transactions))
    environ = {
        **os.environ,
        **invariant_settings(os.environ),
        NODE_VARIABLE: node,
        BLOCK_VARIABLE: str(block),
        TRANSACTIONS_VARIABLE: str(transactions),
    }
    LOGGER.info(f"verify-script {given.script}: {contract}, read on {node}")
    LOGGER.info(f"deploy:     {how}")
    LOGGER.info(f"transactions: {transactions}, {_some(len(found.transactions), 'transaction')}")
    LOGGER.info(f"block:      {block}, {which}")
    # the last batch the deploy's run saved, the one its transactions queued: a later dry run's are not the deploy's
    if found.saved:
        environ[BATCH_FILE_VARIABLE] = str(found.saved[-1])
        LOGGER.info(f"batch file: {found.saved[-1]}")
    else:
        LOGGER.info("batch file: none: the deploy's run saved none")
    return _verify(contract, environ, folder, state_files, given.verbosity, forge, {}, given.local)


def verify_batch(argv: Sequence[str]) -> Verified:
    """`verify-batch <batch file> [--salt <salt>] --network <net> [--local] [--block <n>] [--out <folder>] [-v...] [--
    <forge arguments>]`: the checks of the batch, the contract `<Script>_Batch`, read on the node just after its
    execution in block `<n>`, by default the first block after its script's deploy that makes its calls
    (`batch_execution.first_execution`). The salt is the one the file names, which `--salt` must be. forge is given `-v`
    counted, then the arguments after `--`, in their order. A file, a node or a block that holds no such batch raises a
    Failure. The run's exit status, with the step that acts on each failure (`_verify`)."""
    own, forge = command_line.split_at_double_dash(argv)
    parser = argparse.ArgumentParser(prog="verify-batch", allow_abbrev=False)
    parser.add_argument("file", type=Path)
    command_line.add_node_options(parser, salt_required=False)
    parser.add_argument("--block", type=_block_number)
    parser.add_argument("--out", type=Path)
    command_line.add_verbosity(parser)
    given = parser.parse_args(own)
    file = given.file
    if not file.is_file():
        raise log.Failure(f"{file}: no such file")
    script = batch_execution.script_of(file)
    if script is None:
        raise log.Failure(f"{file.name} is not named as run-script names a batch file: <Script>_<time>[_<suffix>].json")
    salt = batch_execution.salt_of(file, given.salt)
    node, state_files = _node_state(given.network, given.local, salt)
    contract = f"{script}_Batch"
    calls = batch_execution.batch_calls(json.loads(file.read_text()))
    if given.block is not None:
        block, which = given.block, "as --block gives it"
    else:
        found, how = script_deploy.deployed(script, given.network, given.local)
        if found is None:
            raise log.Failure(f"{node} holds no deploy of {script}: {how}")
        executed_at, how = batch_execution.first_execution(file, found.block, node, given.local)
        if executed_at is None:
            raise log.Failure(f"{node} holds no execution of {file}: {how}")
        block, which = executed_at, f"the batch's block: {how}"
    LOGGER.info(f"verify-batch {file}: {contract}, read on {node} at block {block}")
    LOGGER.info(f"block:      {block}, {which}")
    transactions = batch_execution.block_transactions(node, block)
    executed = batch_execution.execution(transactions, calls)
    if executed is None:
        raise log.Failure(
            f"block {block} on {node} holds no execution of {file}'s {_some(len(calls), 'call')}: it holds "
            f"{_some(len(transactions), 'transaction')}, none of them the Safe's execution of those calls, and not "
            "exactly those calls from one sender"
        )
    receipts = [batch_execution.receipt(node, transaction) for transaction in executed]
    for transaction, receipt in zip(executed, receipts):
        if receipt["status"] != "0x1":
            raise log.Failure(f"transaction {transaction}, of the batch's execution in block {block}, reverted")
    LOGGER.info(f"execution:  {', '.join(executed)}")
    hashes = [transaction["hash"] for transaction in transactions]
    following = hashes[hashes.index(executed[-1]) + 1 :]
    if following:
        LOGGER.info(f"following:  {following[0]}")
    else:
        LOGGER.info(f"following:  none, the execution ends block {block}")
    folder = given.out if given.out is not None else Path("tmp") / "verify" / contract
    folder.mkdir(parents=True, exist_ok=True)
    transactions = folder / "transactions.tsv"
    transactions.write_text("".join(f"{transaction}\n" for transaction in executed))
    transfers = folder / "transfers.tsv"
    lines = batch_execution.transfers(receipts)
    transfers.write_text("".join(f"{line}\n" for line in lines))
    LOGGER.info(f"transfers:  {transfers}, {_some(len(lines), 'transfer')}")
    role_updates = folder / "role-updates.tsv"
    updates = batch_execution.role_updates(receipts)
    role_updates.write_text("".join(f"{line}\n" for line in updates))
    LOGGER.info(f"role updates: {role_updates}, {_some(len(updates), 'role update')}")
    parties = folder / "parties.tsv"
    logged = [party for line in lines for party in line.split("\t")[1:3]] + [line.split("\t")[1] for line in updates]
    # the zero address a mint comes from or a burn goes to holds no entry worth reading
    named = [party for party in dict.fromkeys(logged) if int(party, 16) != 0]
    parties.write_text("".join(f"{party}\n" for party in named))
    ether = folder / "ether.tsv"
    ether.write_text("")
    environ = {
        **os.environ,
        **invariant_settings(os.environ),
        NODE_VARIABLE: node,
        BLOCK_VARIABLE: str(block),
        BATCH_FILE_VARIABLE: str(file),
        PARTIES_VARIABLE: str(parties),
        TRANSACTIONS_VARIABLE: str(transactions),
        ETHER_VARIABLE: str(ether),
    }
    # the check reads just after the execution; a following transaction the caller's environment names is not this one's
    environ.pop(FOLLOWING_VARIABLE, None)
    if following:
        environ[FOLLOWING_VARIABLE] = following[0]
    execution = {
        "transfers": (transfers, batch_execution.TRANSFER_FIELDS),
        "roles": (role_updates, batch_execution.ROLE_UPDATE_FIELDS),
        "ether": (ether, ETHER_FIELDS),
    }
    return _verify(contract, environ, folder, state_files, given.verbosity, forge, execution, given.local)


@log.entry_point
def run_test() -> int:
    """`run test`: the test run, with the command line's arguments."""
    return main("test", sys.argv[1:])


@log.entry_point
def run_gas() -> int:
    """`run gas`: the gas run, with the command line's arguments."""
    return main("gas", sys.argv[1:])


@log.entry_point
def run_coverage() -> int:
    """`run coverage`: the coverage run, with the command line's arguments."""
    return main("coverage", sys.argv[1:])


@log.entry_point
def run_verify_script() -> int:
    """`run verify-script`: the checks of a script's deploy, with the command line's arguments."""
    return verify_script(sys.argv[1:]).status


@log.entry_point
def run_verify_batch() -> int:
    """`run verify-batch`: the checks of a batch, with the command line's arguments."""
    return verify_batch(sys.argv[1:]).status
