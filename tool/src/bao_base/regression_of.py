"""
Check one run's regression metric against the committed baseline, and update it only on a change.

`regression-of <type> [args...]` runs `<type>` (gas, coverage, sizes, ...), extracts the type's metric
from the run's output, and compares it against the baseline in `regression/<type>.txt`:
  regression-of gas       -> regression/gas.txt      (tolerance/ratchet merge via compare_gas)
  regression-of coverage  -> regression/coverage.txt  (exact-match: any difference is a change)
  regression-of sizes     -> regression/sizes.txt

It exits 1 when the file changed, printing the difference, and 0 when it did not: `yarn sizes && yarn gas`
stops at the first file that moved. A gas row is the function's average over every call the whole suite
makes, so a new test that calls a function in a new state moves its row with no source change. A run that fails ends
regression-of as it ended, with its exit status or by its signal (`bao_base.program`), and nothing is written.

The baseline read, the compare, and the write-only-on-change decision live in the shared `ratchet`
module, so this and `duration-of` do not each re-implement them. A missing baseline is not silently
regenerated: `ratchet.resolve` offers the git command that restores it.

The inner command runs as a subprocess, through `run`: it can be any tool, a bash one included, and its
`exit` ends only its own process. It prints as it does run on its own, on a terminal of its own when the console is
one (`logged_run`). Its log, `regression/<type>.log`, replaced each run, keeps what it printed on standard output and
standard error, as text, and the extract reads it.
"""

import argparse
import importlib.util
import logging
import os
import subprocess
import sys
from pathlib import Path

from bao_base import BAO_BASE, log, logged_run, ratchet, summary

LOGGER = logging.getLogger(__name__)


@log.entry_point
def main():
    parser = argparse.ArgumentParser(description=summary(__doc__))
    parser.add_argument("type", help="the run whose metric is checked: gas, coverage, sizes, ...")
    parser.add_argument("arguments", nargs=argparse.REMAINDER, help="the run's own arguments, flags included")
    parsed = parser.parse_args()
    regression_type = parsed.type
    extra_args = parsed.arguments
    regression_dir = Path("regression")
    regression_dir.mkdir(parents=True, exist_ok=True)
    regression_file = regression_dir / f"{regression_type}.txt"
    generated_log = regression_dir / f"{regression_type}.log"

    # Resolve the baseline BEFORE the run: a missing one fails fast (with the git command to restore
    # it) rather than after the often-long run. An empty string means the file is not tracked yet, so
    # this run writes the first version.
    try:
        baseline = ratchet.resolve(str(regression_file))
    except ratchet.BaselineMissing as missing:
        raise log.Failure(str(missing)) from missing

    # Run `<type> [args...]` via the dispatcher, its output shown on the console (the developer reads it live) and
    # kept in the log. A subprocess, not sourced - see the module note.
    LOGGER.log(log.INFO1, f"generating regression for {regression_type}...")
    generated_log.unlink(missing_ok=True)
    run_status = logged_run.run_logged(
        [os.environ.get("BAO_BASE_DIR", str(BAO_BASE)) + "/run", regression_type, *extra_args],
        generated_log,
        sys.stdout,
    ).status
    if run_status != 0:
        LOGGER.error(
            f"{regression_type} failed (exit code {run_status}). Fix the failing tests before running regression."
        )
        return run_status

    # Extract the type's metric. The module `bao_base.extract_<type>` reads the log on stdin and writes the
    # extracted values on stdout (one CLI contract for every type); a type with no extract module uses the
    # raw log as its own extract.
    module_name = regression_type.replace("-", "_")
    extract_module = f"bao_base.extract_{module_name}"
    log_text = generated_log.read_text(encoding="utf-8")
    if importlib.util.find_spec(extract_module) is not None:
        extraction = subprocess.run(
            [sys.executable, "-m", extract_module], input=log_text, capture_output=True, text=True
        )
        if extraction.returncode != 0:
            raise log.Failure(
                f"extract-{regression_type} failed (exit {extraction.returncode}). "
                f"Fix the extract before running regression.\n{extraction.stderr.rstrip()}"
            )
        extracted = extraction.stdout
    else:
        extracted = log_text

    # Compare against the baseline and update the file only on a change. gas has a compare module
    # (tolerance/ratchet); coverage and sizes have none, so any difference is a change.
    LOGGER.log(log.INFO1, f"checking {regression_type} against {regression_file}...")
    compare_module = f"bao_base.compare_{module_name}"
    try:
        verdict = ratchet.apply(
            str(regression_file),
            baseline,
            extracted,
            compare_module if importlib.util.find_spec(compare_module) is not None else None,
        )
    except ratchet.CompareFailed as failure:
        raise log.Failure(
            f"compare-{regression_type} failed (exit {failure.code}). Fix the merge before running regression.\n"
            f"{failure.report.rstrip()}"
        ) from failure

    if verdict.changed:
        raise log.Failure(
            f"The regression file {regression_file} changed. Review and commit it if the change is expected, or fix "
            f"the cause.\n{verdict.report.rstrip()}"
        )
    LOGGER.info(f"No changes detected in {regression_file}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
