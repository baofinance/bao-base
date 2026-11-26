#!/usr/bin/env python3
"""The forge runs bin/test, bin/gas, bin/coverage and bin/run-verify make.

One command each, built here, so that the four agree on what every run gets and differ only in what each
is for. The entry points are the files `run` finds by the yarn script's name; each of the first three hands
its name and the caller's arguments to `main`, and run-verify hands its arguments to `campaign`.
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

- --nmp "script/**/*.t.sol": the tests under script/ are verification campaigns, run by hand through their
  own runner before a deployment, and not the project's test suite.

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
  returned an error response"), forge's retries on its refusals exhausted ("Max retries exceeded"), or the
  fork backend's read failing ("Failed to send/recv") - the run names each failure and runs forge again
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

- campaign (run-verify): one verification campaign, the tests of a deployment, upgrade or remediation
  about to be performed, which the test run leaves out. Each campaign is a folder in script/verify/, named by
  the campaign, and the run takes that name. forge runs tests only from its configured test directory: a
  filter outside it, or one matching nothing, reports no tests and exits 0, a check that checks nothing and
  passes. So this points the test directory at the campaign's folder (FOUNDRY_TEST), and fails unless forge's
  results show a test ran. It has a build of its own, out/_campaign
  and cache/_campaign: forge's cache records the test directory and starts afresh when it differs, so a shared
  build would recompile every file each time a campaign run and the test run follow each other. Measured in
  harbor on forge 1.10.0: 335 files in 39 s to the campaign's test directory, 520 in 173 s back; the
  artifacts are the same in both builds. --deny never keeps that cache, as in the test run. Requests are paced at 50 compute
  units a second (--compute-units-per-second, which reaches a fork a test creates) for a provider that
  refuses a burst. forge's output goes to the terminal, which a caller saves as it saves run-script's and
  run-batch's, the run's own messages with it. The run writes its files in one folder, --out <folder>, by
  default tmp/ and the campaign's name: forge writes each test's result there (results.json), and a
  failure the provider caused is re-run once, as the test run's are.
  Options before forge's arguments say where a batch ran, for a campaign that checks one where it ran:
  --network <net> as EXECUTED_ON, the network's foundry.toml alias, or with --local the local node's,
  `local`; --transactions <NAME>=<hash>[,<hash>...] as <NAME>_TRANSACTIONS, the batch's transactions in the
  order they ran, which the check replays (run-batch prints a local node's; on mainnet, the Safe's execution).
  With --state <file>, the listing of the deployment the state files hold (bin/deployment_snap.py's, with each
  --type <type> added) is written in the run's folder before forge runs (listing.tsv), as BAO_CHECK_LISTING,
  and BAO_CHECK_FOLDER names the folder each check writes its reads to (checks/<check>/); after forge, each
  check's reads before and after the batch are sorted, for a person to compare. A folder an earlier run left
  is removed first, so the reads in it are this run's.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

import deployment_snap
from provider_failures import reads_as_the_providers

# where the test run has forge write each test's result, and where the gas run builds, which bin/gas_usd.py
# reads each contract's ABI from
_TEST_RESULTS = "tmp/forge-test-results.json"
GAS_BUILD = "out/_gas"

_LIFTED = [
    "--gas-limit",
    "18446744073709551615",
    "--disable-block-gas-limit",
    "--no-dynamic-test-linking",
]
_EVERY_RUN = [*_LIFTED, "--nmp", "script/**/*.t.sol"]

# what the campaign run tells the checks: where the listing is and the folder each check writes its reads to
# the folder that holds the campaigns, each in a folder of its own named by the campaign
CAMPAIGNS = Path("script/verify")

LISTING_VARIABLE = "BAO_CHECK_LISTING"
FOLDER_VARIABLE = "BAO_CHECK_FOLDER"

# a --transactions value: a name, then one or more transaction hashes, comma-separated
_TRANSACTIONS = re.compile(r"([A-Z][A-Z0-9_]*)=(0x[0-9a-fA-F]{64}(?:,0x[0-9a-fA-F]{64})*)")


def _verbosity(environ: Mapping[str, str], quiet: str) -> str:
    """The verbosity flag: -v, -vv ... for BAO_BASE_VERBOSITY above zero, else `quiet`."""
    level = int(environ.get("BAO_BASE_VERBOSITY") or 0)
    return "-" + "v" * level if level > 0 else quiet


def command(run: str, environ: Mapping[str, str], arguments: Sequence[str], results: str = _TEST_RESULTS) -> list[str]:
    """The forge command the run `run` makes, with the caller's `arguments` after the run's own. The test and
    campaign runs have forge write each test's result to `results`."""
    if run == "campaign":
        own = [
            "forge",
            "test",
            _verbosity(environ, "-v"),
            *_LIFTED,
            "--deny",
            "never",
            "--out",
            "out/_campaign",
            "--cache-path",
            "cache/_campaign",
            "--compute-units-per-second",
            "50",
            "--json-file",
            results,
        ]
    elif run == "test":
        own = [
            "forge",
            "test",
            _verbosity(environ, "-v"),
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
            _verbosity(environ, "-s"),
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
            _verbosity(environ, "-v"),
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
    """Print `heading` and a line per failed test in `failures`: its suite, its name and its reason's first line."""
    print(heading, file=sys.stderr)
    for suite, tests in failures.items():
        for test, reason in tests.items():
            print(f"  {suite} {test}: {reason.splitlines()[0] if reason else ''}", file=sys.stderr)
    sys.stderr.flush()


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
    try:
        if run == "test":
            return _with_a_rerun(forge, Path(_TEST_RESULTS), lambda call: _plain(call, environ))
        print("+ " + shlex.join(forge), file=sys.stderr, flush=True)
        return subprocess.run(forge, env=environ, check=False).returncode
    finally:
        if logs_root is not None:
            shutil.rmtree(logs_root, ignore_errors=True)


def _plain(forge: list[str], environ: Mapping[str, str]) -> int:
    """forge's exit status, its output left to the terminal."""
    return subprocess.run(forge, env=environ, check=False).returncode


def _with_a_rerun(forge: list[str], results: Path, launch: Callable[[list[str]], int]) -> int:
    """Run `forge` through `launch`, and once more the suites it failed when the provider caused every failure;
    the last run's exit status. forge writes each test's result to `results`, which a run removes first."""
    print("+ " + shlex.join(forge), file=sys.stderr, flush=True)
    results.unlink(missing_ok=True)
    status = launch(forge)
    if status == 0:
        return status
    if not results.is_file():
        print("no results file; nothing re-run", file=sys.stderr, flush=True)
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
        print(f"{summary}; re-running them once", file=sys.stderr, flush=True)
        # the suites by their contract names, which is what --match-contract matches
        names = "|".join(re.escape(suite.rsplit(":", 1)[-1]) for suite in providers)
        rerun = [*forge, "--match-contract", f"^({names})$"]
        print("+ " + shlex.join(rerun), file=sys.stderr, flush=True)
        results.unlink(missing_ok=True)
        status = launch(rerun)
        _say(f"{summary}; re-run once:", providers)
        if not results.is_file():
            print("re-run: no results file", file=sys.stderr, flush=True)
        elif still := _failures(results):
            _say(f"re-run: {_count(still)} still failed:", still)
        else:
            print("re-run: all passed", file=sys.stderr, flush=True)
    return status


def _options(arguments: Sequence[str]) -> tuple[dict[str, list[str]], bool, list[str]]:
    """The campaign run's options at the front of `arguments`, each value-taking one's values in the order given,
    whether `--local` is among them, and the arguments after them, which are forge's."""
    values: dict[str, list[str]] = {"--out": [], "--network": [], "--transactions": [], "--state": [], "--type": []}
    local = False
    rest = list(arguments)
    while rest and (rest[0] in values or rest[0] == "--local"):
        option = rest.pop(0)
        if option == "--local":
            local = True
            continue
        if not rest:
            sys.exit(f"❌ {option} takes a value")
        values[option].append(rest.pop(0))
    return values, local, rest


def campaign(argv: Sequence[str]) -> int:
    """Run one campaign's tests, `run-verify <campaign> [options] <forge arguments>`; the run's exit status."""
    if len(argv) < 1:
        sys.exit(
            "❌ run-verify <campaign> [--out <folder>] [--network <net> [--local]] "
            "[--transactions <NAME>=<hash>[,<hash>...]]... [--state <file>... [--type <type>...]] <forge arguments>..."
        )
    name = argv[0]
    directory = CAMPAIGNS / name
    if not directory.is_dir():
        sys.exit(f"❌ no campaign {name}: {directory} is not a folder")
    values, local, arguments = _options(argv[1:])
    if not values["--network"] and (local or values["--transactions"]):
        sys.exit("❌ --local and --transactions name where a batch ran: they need --network")
    if values["--type"] and not values["--state"]:
        sys.exit("❌ --type adds a type to the listing --state writes: it needs --state")
    environ = {**os.environ, **invariant_settings(os.environ), "FOUNDRY_TEST": str(directory)}
    if values["--network"]:
        environ["EXECUTED_ON"] = "local" if local else values["--network"][-1]
    for given in values["--transactions"]:
        named = _TRANSACTIONS.fullmatch(given)
        if named is None:
            sys.exit(f"❌ --transactions takes <NAME>=<hash>[,<hash>...], each hash 32 bytes in hex, not '{given}'")
        environ[f"{named.group(1)}_TRANSACTIONS"] = named.group(2)

    folder = Path(values["--out"][-1]) if values["--out"] else Path("tmp") / name
    folder.mkdir(parents=True, exist_ok=True)
    checks = folder / "checks"
    if values["--state"]:
        states = [json.loads(Path(file).read_text()) for file in values["--state"]]
        listing = folder / "listing.tsv"
        listing.write_text(
            "\n".join(deployment_snap.listing_lines(states, deployment_snap.forge_inspect, values["--type"])) + "\n"
        )
        # a folder an earlier run left would be read as this run's
        shutil.rmtree(checks, ignore_errors=True)
        environ[LISTING_VARIABLE] = str(listing)
        environ[FOLDER_VARIABLE] = str(checks)
    Path("results").mkdir(exist_ok=True)
    results = folder / "results.json"
    forge = command("campaign", environ, arguments, results=str(results))
    status = _with_a_rerun(forge, results, lambda call: _plain(call, environ))
    if checks.is_dir():
        for read in sorted(checks.glob("*/before.tsv")) + sorted(checks.glob("*/after.tsv")):
            read.write_text("".join(f"{line}\n" for line in sorted(read.read_text().splitlines()) if line))
    if status != 0:
        return status
    ran = (
        sum(len(body["test_results"]) for body in json.loads(results.read_text()).values()) if results.is_file() else 0
    )
    if ran == 0:
        print(f"❌ forge ran no test in {directory}: the campaign checked nothing", file=sys.stderr, flush=True)
        return 1
    return status
