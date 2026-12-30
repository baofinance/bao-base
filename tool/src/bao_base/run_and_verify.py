"""The command run-and-verify: a script's deploy, its batches and their checks, in order, on the local node or on the
network, in one command.

`run-and-verify <script path> --salt <salt> --network <net> [--local] [--broadcast] [--account <name>] [-v...] [--
<the script's arguments>]` runs the four commands of a script's batches in order, on the local node with `--local`, as
each of them takes it (`command_line`): run-script deploys what the script's batches need and saves them;
verify-script checks the deploy at its block; then, for each batch the deploy saved, in the order saved, the batch is
executed and verify-batch checks it at the block it landed in. On the local node run-batch executes it; on a network
the Safe's signers do, from the file loaded in the Safe app. forge's verbosity, `-v` counted, goes to each step that
runs forge: the deploy and both checks. What follows `--` goes to the deploy, as run-script takes it: the script's
arguments. No check is given it: a check takes forge's arguments, where it is run alone. `--account` goes to
run-script, which signs a network's deploy with it.

Nothing is sent without `--broadcast`, as forge and run-script send nothing without it: the deploy is run-script's dry
run, which deploys nothing, and the run stops after it; a batch the local node does not hold is not run, and the run
stops there.

What the node holds already is not run again, so a run after a failed check, or after the Safe's signers executed a
batch, goes on from where the last one stopped, the checks run again. The node is read for it, not a record of the
command's own:
- The deploy is on the node when one of forge's records of the script's broadcasts names transactions the node holds a
  receipt of each: the newest such record (`script_deploy.deployed`). The deploy's batches are those its run saved.
- A script forge holds no record of, neither a broadcast nor a dry run, sends nothing. It is run each time, as a run
  changes nothing on the node: it builds what is left to do, and run-script saves a batch the node's batch folder
  does not hold already, unexecuted. Its deploy is then the newest save of its batches in that folder: the run's, or,
  when the run saved none, the one before.
- A batch is on the node when a block after the deploy's, or after the batch before it, makes its calls as verify-batch
  finds an execution (`batch_execution.first_execution`). Only the blocks its signer acts in are searched.
On a network a batch the node does not hold stops the run, which does not fail: the Safe's signers execute it, and the
same command, run again, finds it and checks it.

Each step is a section of the run's output, headed by the command that does the step alone, whole, as it is typed from
the folder the run is in (`bao_base_run.typed`): whether it runs, and how that is known; a check always runs, and says
the block it reads; then what the step's own command prints, and the step's result. No command executes a batch on a
network: that step is headed by its file, and says who executes it. A summary of each step's result ends the run, each
step named as its section is headed, under a failed check each step that acts on its failures, as the check printed
it; a local run's ends with the command that does the same on the network.

A step that changes the node stops the run when it fails, as what follows needs it: the deploy, a deploy the node does
not hold after its run, or a batch of which nothing is applied. A check that fails does not: the batch still runs and
its check writes its received file, so one run leaves every file to review. A check that ran no test does stop the
run: it read nothing, so no batch is executed after it. A check whose received file has no approved file to compare
with, on the local node, waits for approval and is no failure (`forge_test_runs`). The exit status fails when any step
did.
"""

from __future__ import annotations

import argparse
import logging
import shlex
import sys
from collections.abc import Sequence

from bao_base import (
    bao_base_run,
    batch_execution,
    command_line,
    forge_test_runs,
    log,
    run_batch,
    run_script,
    script_deploy,
)

LOGGER = logging.getLogger(__name__)

# What a check's section says before its command runs
ALWAYS = "Always run: a check reads the node and changes nothing."

# How the summary marks a step's result: done, failed, or waiting on what the run does not do
PASSED, FAILED, WAITING = log.PASSED_MARK, log.FAILED_MARK, "⏸"


def _section(title: str, *lines: str) -> None:
    """Say the heading of a step's section, `title`, with `lines` under it."""
    LOGGER.info("\n".join([title, *lines]))


def _result(summary: list[str], title: str, mark: str, result: str) -> None:
    """Say a step's result at the end of its section, and add it to `summary`, marked as it went."""
    LOGGER.info(f"Result: {result}")
    summary.append(f"{mark} {title}: {result}")


def _checked(summary: list[str], title: str, verified: forge_test_runs.Verified) -> bool:
    """A check's result, from its run, said and added to `summary`, each step that acts on a failure, or on a received
    file that waits for approval, under it: whether it failed, as a check that ran no test did."""
    failed = verified.status != 0 or verified.tests == 0
    if verified.tests == 0:
        mark, result = FAILED, "ran no test, so nothing was checked: the run stops"
    elif failed:
        mark, result = FAILED, "failed, as printed above"
    elif verified.waiting:
        mark, result = WAITING, "received file written, waiting for your approval"
    else:
        mark, result = PASSED, "passed"
    _result(summary, title, mark, result)
    summary.extend(f"  {step}" for step in verified.next_steps)
    return failed


def _end(script: str, where: str, lines: list[str], failed: bool) -> int:
    """End a run of `script` on `where` with its summary, `lines`, each step's result and what follows: the exit status
    0, or, when a step `failed`, the summary raised as the run's Failure."""
    summary = "\n".join([f"RUN AND VERIFY: {script} on {where}", *lines])
    if failed:
        raise log.Failure(summary)
    LOGGER.info(summary)
    return 0


@log.entry_point
def main(argv: Sequence[str] | None = None) -> int:
    """`run-and-verify <script path> --salt <salt> --network <net> [--local] [--broadcast] [--account <name>] [-v...]
    [-- <the script's arguments>]`: the run's exit status. `argv` is by default the command line's arguments."""
    argv = sys.argv[1:] if argv is None else argv
    own, following = command_line.split_at_double_dash(argv)
    parser = argparse.ArgumentParser(
        prog="run-and-verify",
        allow_abbrev=False,
        description="A script's deploy, its batches and their checks, in order; the script's arguments go after --.",
    )
    parser.add_argument(
        "script", type=command_line.script_path, help="the script's path, e.g. script/EmptyMarkets_SILVER_mainnet.s.sol"
    )
    command_line.add_node_options(parser, salt_required=True)
    parser.add_argument("--broadcast", action="store_true", help="send: without it the deploy is a dry run")
    parser.add_argument("--account", help="the keystore account that signs a network's deploy")
    command_line.add_verbosity(parser)
    arguments = parser.parse_args(own)
    script, name = str(arguments.script), command_line.script_name(arguments.script)
    salt, network = arguments.salt, arguments.network
    local, broadcast = arguments.local, arguments.broadcast
    verbosity = command_line.verbosity_flag(arguments.verbosity)
    # what the deploy is given after its own arguments: the script's
    scripts = ["--", *following] if following else []
    node = "local" if local else network
    where = "the local node" if local else network
    on = ["--local"] if local else []
    options = [script, "--salt", salt, "--network", network]
    elsewhere = []
    if local:
        passed = "".join(f" {shlex.quote(word)}" for word in [*verbosity, *scripts])
        again = bao_base_run.typed(["run-and-verify", *options, "--broadcast"])
        elsewhere.append(f"On {network}, the same: {again} --account {arguments.account or '<name>'}{passed}")

    summary: list[str] = []
    deploy = [
        *options,
        *on,
        *(["--broadcast"] if broadcast else []),
        *(["--account", arguments.account] if arguments.account else []),
        *verbosity,
        *scripts,
    ]
    title = bao_base_run.typed(["run-script", *deploy])
    found, how = script_deploy.deployed(name, network, local)
    if found is not None and found.record is not None:
        listed = [f"  {file}" for file in found.saved] or ["  none"]
        _section(
            title,
            f"Skipped: {where} holds this deploy already.",
            f"How it knows: {how}",
            "The batches that run saved, in order:",
            *listed,
        )
        summary.append(f"{PASSED} {title}: skipped, {where} holds it already")
        saved, deployed_at = found.saved, found.block
    else:
        if found is None:
            _section(title, f"Run: {where} does not hold this deploy.", f"How it knows: {how}")
        else:
            _section(title, "Run: the script sends no transaction, so it is run each time.", f"How it knows: {how}")
        ran = run_script.main(deploy)
        if not broadcast:
            _result(
                summary,
                title,
                WAITING,
                f"a dry run, which deploys nothing, so nothing to check; batches saved for review: {len(ran)}",
            )
            return _end(script, where, [*summary, *elsewhere], failed=False)
        landed, landed_how = script_deploy.deployed(name, network, local)
        if landed is None:
            _result(summary, title, FAILED, f"{where} does not hold it after the run: {landed_how}")
            return _end(script, where, [*summary, *elsewhere], failed=True)
        # the batches that follow are the deploy's as the node holds it: the run's, or the newest save's
        saved, deployed_at = landed.saved, landed.block
        if landed.record is not None:
            result = f"deployed, its last transaction in block {deployed_at}; batches saved: {len(ran)}"
        elif ran:
            result = (
                f"deployed, sending no transaction, its batches built at block {deployed_at}; batches saved: {len(ran)}"
            )
        else:
            result = (
                "ran, sending no transaction and saving no batch: its newest save, built at block "
                f"{deployed_at}, is what follows"
            )
        _result(summary, title, PASSED, result)

    verify = [*options, *on, "--block", str(deployed_at), *verbosity]
    title = bao_base_run.typed(["verify-script", *verify])
    _section(title, ALWAYS, f"It reads block {deployed_at}, the deploy's block.")
    verified = forge_test_runs.verify_script(verify)
    failed = _checked(summary, title, verified)
    if verified.tests == 0:
        return _end(script, where, [*summary, *elsewhere], failed)

    after = deployed_at
    for file in saved:
        # who executes the batch, where no command does
        signers: list[str] = []
        if local:
            title = bao_base_run.typed(["run-batch", str(file), "--salt", salt, "--network", network, "--local"])
        else:
            title = f"batch {file}"
            signers.append(
                f"Command: none: on {network} the Safe's signers execute it, from {file} loaded in the Safe app"
            )
        block, how = batch_execution.first_execution(file, after, node, local)
        if block is not None:
            _section(title, *signers, f"Skipped: {where} holds this batch already.", f"How it knows: {how}")
            summary.append(f"{PASSED} {title}: skipped, {where} holds it already, in block {block}")
        elif not local:
            _section(
                title,
                *signers,
                f"Waiting: {where} does not hold this batch.",
                f"How it knows: {how}",
                f"Next: the Safe's signers execute it; then run again: {bao_base_run.typed(['run-and-verify', *argv])}",
            )
            summary.append(f"{WAITING} {title}: waiting for the Safe's signers to execute it")
            break
        elif not broadcast:
            _section(title, f"Not run: {where} does not hold this batch.", f"How it knows: {how}")
            _result(summary, title, WAITING, "not run: run-batch sends, and the run has no --broadcast")
            break
        else:
            _section(title, f"Run: {where} does not hold this batch.", f"How it knows: {how}")
            block = run_batch.execute(file, network, None)
            if block is None:
                _result(summary, title, FAILED, "nothing of it applied, so the run stops")
                failed = True
                break
            _result(summary, title, PASSED, f"landed in block {block}")
        check = [str(file), "--salt", salt, "--network", network, *on, "--block", str(block), *verbosity]
        title = bao_base_run.typed(["verify-batch", *check])
        _section(title, ALWAYS, f"It reads block {block}, the batch's block.")
        verified = forge_test_runs.verify_batch(check)
        failed = _checked(summary, title, verified) or failed
        if verified.tests == 0:
            break
        after = block

    return _end(script, where, [*summary, *elsewhere], failed)
