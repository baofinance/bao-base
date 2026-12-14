"""
Record how long a run's test suites took, then check that against the committed baseline.

TEMPORARILY DISABLED at the return in `main`: it currently runs its inner command and reports that
command's status, measuring nothing. Everything below describes what it does once restored.

Usage: duration-of <command> [args...]
  duration-of test                                       -> regression/test-duration.txt
  duration-of regression-of gas                          -> regression/gas-duration.txt
  duration-of regression-of gas --no-match-contract 'X'  -> regression/gas-duration.txt

Duration is a DIMENSION of any run that executes tests, not a regression type of its own, so this
decorates a run from the outside rather than living inside `regression-of` — which covers the plain
`test` run (that does not use `regression-of` at all) and leaves `sizes` alone (a build has no
suites to time).

The inner command runs as a subprocess, through `run`. `regression-of` exits 1 as a NORMAL outcome
whenever a regression file changes, and that exit ends only its own process: the timings survive at
exactly the moment a regression is being reported.
"""

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from bao_base import BAO_BASE, extract_duration, log, ratchet

COMPARE = "bao_base.compare_duration"


def measure_name(args):
    """Name the measure after the run: the last positional argument before the first flag.

    `regression-of gas --no-match-contract 'RangeIntegral'` is named for `gas`, not for the trailing
    regex — so the name survives pass-through flags, which is why it is not simply the last argument.
    """
    positional = []
    for arg in args:
        if arg.startswith("-"):
            break
        positional.append(arg)
    if not positional:
        raise ValueError(f"no command to run in {args!r}")
    return positional[-1]


@log.entry_point
def main():
    parser = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    parser.add_argument("command", help="the run to time: a target of `run`")
    parser.add_argument("arguments", nargs=argparse.REMAINDER, help="the run's own arguments, flags included")
    parsed = parser.parse_args()
    args = [parsed.command, *parsed.arguments]

    # TEMPORARILY OFF, so everything below is unreachable: a fork suite's figure measures RPC
    # round-trip time rather than the code, and has swung 10x run to run on cache state and provider
    # latency alone - the size of the band compare_duration judges against. Remove this return to
    # restore it, along with the --ignore in pyproject.toml holding test_duration_of.py out of pytest.
    return subprocess.call([os.environ.get("BAO_BASE_DIR", str(BAO_BASE)) + "/run", *args])

    name = measure_name(args)
    regression_dir = Path("regression")
    regression_dir.mkdir(parents=True, exist_ok=True)
    regression_file = regression_dir / f"{name}-duration.txt"

    # Resolve the baseline BEFORE running: a missing one fails fast, with the git command to restore
    # it, rather than after the wrapped run (which may be long). An empty string means the file is not
    # tracked yet, so this run writes the first version.
    try:
        baseline = ratchet.resolve(str(regression_file))
    except ratchet.BaselineMissing as missing:
        raise log.Failure(str(missing)) from missing

    # Tee the run's output: the developer still reads it live, and the copy is what gets measured.
    # A temp file rather than a second persistent log, so this needs no knowledge of where the
    # wrapped command keeps its own (`regression-of` already writes one) and cannot collide with it.
    with tempfile.TemporaryDirectory() as scratch:
        captured = Path(scratch) / "run.log"
        with open(captured, "w", encoding="utf-8") as copy:
            process = subprocess.Popen(
                [os.environ.get("BAO_BASE_DIR", str(BAO_BASE)) + "/run", *args],
                stdout=subprocess.PIPE,
                text=True,
                encoding="utf-8",
            )
            for line in process.stdout:
                sys.stdout.write(line)
                copy.write(line)
            run_status = process.wait()

        extracted = extract_duration.render(extract_duration.parse_suites(captured.read_text(encoding="utf-8")))

    if not extracted:
        # A run with no test suites measures no durations; nothing to record or compare.
        return run_status

    try:
        verdict = ratchet.apply(str(regression_file), baseline, extracted, COMPARE)
    except ratchet.CompareFailed as failure:
        raise log.Failure(f"compare-duration failed (exit {failure.code})\n{failure.report.rstrip()}") from failure

    # A failing run matters more than a duration change, so its status is the one that survives.
    if run_status != 0:
        return run_status
    if verdict.changed:
        raise log.Failure(
            f"{regression_file} changed. Review and stage it if the change is expected, or fix the cause.\n"
            f"{verdict.report.rstrip()}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
