"""The command run-and-verify: a script's deploy, its batches and their checks, in order, on the local node or on the
network, in one command.

`run-and-verify <Script> --salt <salt> --network <net> [--local] [--broadcast] [--account <name>] [<forge arguments>]`
runs the four commands of a script's batches in order, on the local node with `--local`, as each of them takes it:
run-script deploys what the script's batches need and saves them; verify-script checks the deploy at its block; then,
for each batch the deploy saved, in the order saved, the batch is executed and verify-batch checks it at the block it
landed in. On the local node run-batch executes it; on a network the Safe's signers do, from the file loaded in the Safe
app. The forge arguments (`-vv`) go to both checks; `--account` goes to run-script, which signs a network's deploy with
it.

Nothing is sent without `--broadcast`, as forge and run-script send nothing without it: the deploy is run-script's dry
run, which deploys nothing, and the run stops after it; a batch the local node does not hold is not run, and the run
stops there.

What the node holds already is not run again, so a run after a failed check, or after the Safe's signers executed a
batch, goes on from where the last one stopped, the checks run again. The node is read for it, not a record of the
command's own:
- The deploy is on the node when one of forge's records of the script's broadcasts names transactions the node holds a
  receipt of each: the newest such record (`script_deploy.deployed`). The deploy's batches are those its run saved. A
  script forge holds no record of, neither a broadcast nor a dry run, sends nothing: its deploy is the newest save of
  its batches in the node's batch folder.
- A batch is on the node when a block after the deploy's, or after the batch before it, makes its calls as verify-batch
  finds an execution (`_executed`). Only the blocks its signer acts in are searched (`batch_execution`).
On a network a batch the node does not hold stops the run, which does not fail: the Safe's signers execute it, and the
same command, run again, finds it and checks it.

Each step is a section of the run's output, headed by the step: the command that does it alone; whether it runs, and
how that is known; a check always runs, and says the block it reads; then what the step's own command prints, and the
step's result. A summary of each step's result ends the run, under a failed check each step that acts on its failures,
as the check printed it; a local run's ends with the command that does the same on the network.

A step that changes the node stops the run when it fails, as what follows needs it: the deploy, a deploy the node does
not hold after its run, or a batch of which nothing is applied. A check that fails does not: the batch still runs and
its check writes its received file, so one run leaves every file to review. The exit status fails when any step did.
"""

from __future__ import annotations

import argparse
import json
import logging
import shlex
import sys
from collections.abc import Sequence
from pathlib import Path

from bao_base import bao_base_run, batch_execution, forge_test_runs, log, run_batch, run_script, script_deploy

LOGGER = logging.getLogger(__name__)

# What a check's section says before its command runs
ALWAYS = "Always run: a check reads the node and changes nothing."

# How the summary marks a step's result: done, failed, or waiting on what the run does not do
PASSED, FAILED, WAITING = log.PASSED_MARK, log.FAILED_MARK, "⏸"


def _executed(file: Path, after: int, node: str, local: bool) -> tuple[int | None, str]:
    """The first block after `after`, to the head of `node`, that makes the calls of the batch file `file` as
    verify-batch finds an execution (`batch_execution.execution`), and how that is known, a sentence; None when no block
    does. Only the blocks its signer acts in are searched, the signer owner() of its first call's target at `after`:
    each is found by bisection on its count of actions, its transaction count on the local node and its Safe's nonce on
    a network."""
    calls = batch_execution.batch_calls(json.loads(file.read_text()))
    signer = batch_execution.owner(node, calls[0][0], after)
    reading = batch_execution.transaction_count if local else batch_execution.safe_nonce
    counted = "transaction count" if local else "Safe nonce"

    def count(block: int) -> int:
        return reading(node, signer, block)

    head = batch_execution.head(node)
    last = count(head)
    low, seen = after, count(after)
    acted: list[int] = []
    while seen < last:
        block = batch_execution.first_block_above(count, seen, low, head)
        if batch_execution.execution(batch_execution.block_transactions(node, block), calls) is not None:
            return block, (
                f"block {block} makes the batch's calls: the first block after {after} that does, of those {signer}'s "
                f"{counted} rises in"
            )
        acted.append(block)
        low, seen = block, count(block)
    rises = ", ".join(str(block) for block in acted) or "none"
    return None, (
        f"no block after {after}, up to the node's head at {head}, makes the batch's calls; {signer}'s {counted} rises "
        f"in blocks: {rises}"
    )


def _section(title: str, *lines: str) -> None:
    """Say the heading of a step's section, `title`, with `lines` under it."""
    LOGGER.info("\n".join([title, *lines]))


def _result(summary: list[str], title: str, mark: str, result: str) -> None:
    """Say a step's result at the end of its section, and add it to `summary`, marked as it went."""
    LOGGER.info(f"Result: {result}")
    summary.append(f"{mark} {title}: {result}")


def _checked(summary: list[str], title: str, verified: forge_test_runs.Verified) -> bool:
    """A check's result, from its run, said and added to `summary`, each step that acts on a failure under it:
    whether it failed."""
    passed = verified.status == 0
    _result(summary, title, PASSED if passed else FAILED, "passed" if passed else "failed, as printed above")
    summary.extend(f"  {step}" for step in verified.next_steps)
    return not passed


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
    """`run-and-verify <Script> --salt <salt> --network <net> [--local] [--broadcast] [--account <name>] <forge
    arguments>`: the run's exit status. `argv` is by default the command line's arguments."""
    argv = sys.argv[1:] if argv is None else argv
    parser = argparse.ArgumentParser(
        prog="run-and-verify",
        allow_abbrev=False,
        description="A script's deploy, its batches and their checks, in order; any other argument goes to the checks.",
    )
    parser.add_argument("script", help="the script's contract name, e.g. EmptyMarkets_SILVER_mainnet")
    parser.add_argument("--salt", required=True, help="the salt prefix, e.g. harbor_v1")
    parser.add_argument("--network", required=True, help="the network, e.g. mainnet")
    parser.add_argument("--local", action="store_true", help="on the local node, forked from the network")
    parser.add_argument("--broadcast", action="store_true", help="send: without it the deploy is a dry run")
    parser.add_argument("--account", help="the keystore account that signs a network's deploy")
    arguments, checked = parser.parse_known_args(argv)
    script, salt, network = arguments.script, arguments.salt, arguments.network
    local, broadcast = arguments.local, arguments.broadcast
    node = "local" if local else network
    where = "the local node" if local else network
    on = ["--local"] if local else []
    options = [script, "--salt", salt, "--network", network]
    elsewhere = []
    if local:
        forge = f" {shlex.join(checked)}" if checked else ""
        again = bao_base_run.typed(["run-and-verify", *options, "--broadcast"])
        elsewhere.append(f"On {network}, the same: {again} --account {arguments.account or '<name>'}{forge}")

    summary: list[str] = []
    title = f"run-script {script}"
    deploy = [
        *options,
        *on,
        *(["--broadcast"] if broadcast else []),
        *(["--account", arguments.account] if arguments.account else []),
    ]
    command = f"Command: {bao_base_run.typed(['run-script', *deploy])}"
    found, how = script_deploy.deployed(script, network, local)
    if found is not None:
        listed = [f"  {file}" for file in found.saved] or ["  none"]
        _section(
            title,
            command,
            f"Skipped: {where} holds this deploy already.",
            f"How it knows: {how}",
            "The batches that run saved, in order:",
            *listed,
        )
        summary.append(f"{PASSED} {title}: skipped, {where} holds it already")
        saved, deployed_at = found.saved, found.block
    else:
        _section(title, command, f"Run: {where} does not hold this deploy.", f"How it knows: {how}")
        saved = run_script.main(deploy)
        if not broadcast:
            _result(
                summary,
                title,
                WAITING,
                f"a dry run, which deploys nothing, so nothing to check; batches saved for review: {len(saved)}",
            )
            return _end(script, where, [*summary, *elsewhere], failed=False)
        landed, landed_how = script_deploy.deployed(script, network, local)
        if landed is None:
            _result(summary, title, FAILED, f"{where} does not hold it after the run: {landed_how}")
            return _end(script, where, [*summary, *elsewhere], failed=True)
        deployed_at = landed.block
        if landed.record is None:
            result = f"deployed, sending no transaction, its batches built at block {deployed_at}"
        else:
            result = f"deployed, its last transaction in block {deployed_at}"
        _result(summary, title, PASSED, f"{result}; batches saved: {len(saved)}")

    title = f"verify-script {script} --block {deployed_at}"
    verify = [*options, *on, "--block", str(deployed_at), *checked]
    _section(
        title,
        f"Command: {bao_base_run.typed(['verify-script', *verify])}",
        ALWAYS,
        f"It reads block {deployed_at}, the deploy's block.",
    )
    failed = _checked(summary, title, forge_test_runs.verify_script(verify))

    after = deployed_at
    for file in saved:
        title = f"run-batch {file}"
        if local:
            command = f"Command: {bao_base_run.typed(['run-batch', str(file), '--network', network, '--local'])}"
        else:
            command = f"Command: none: on {network} the Safe's signers execute it, from {file} loaded in the Safe app"
        block, how = _executed(file, after, node, local)
        if block is not None:
            _section(title, command, f"Skipped: {where} holds this batch already.", f"How it knows: {how}")
            summary.append(f"{PASSED} {title}: skipped, {where} holds it already, in block {block}")
        elif not local:
            _section(
                title,
                command,
                f"Waiting: {where} does not hold this batch.",
                f"How it knows: {how}",
                f"Next: the Safe's signers execute it; then run again: {bao_base_run.typed(['run-and-verify', *argv])}",
            )
            summary.append(f"{WAITING} {title}: waiting for the Safe's signers to execute it")
            break
        elif not broadcast:
            _section(title, command, f"Not run: {where} does not hold this batch.", f"How it knows: {how}")
            _result(summary, title, WAITING, "not run: run-batch sends, and the run has no --broadcast")
            break
        else:
            _section(title, command, f"Run: {where} does not hold this batch.", f"How it knows: {how}")
            block = run_batch.execute(file, network, None)
            if block is None:
                _result(summary, title, FAILED, "nothing of it applied, so the run stops")
                failed = True
                break
            _result(summary, title, PASSED, f"landed in block {block}")
        title = f"verify-batch {file} --block {block}"
        check = [str(file), "--network", network, *on, "--block", str(block), *checked]
        _section(
            title,
            f"Command: {bao_base_run.typed(['verify-batch', *check])}",
            ALWAYS,
            f"It reads block {block}, the batch's block.",
        )
        failed = _checked(summary, title, forge_test_runs.verify_batch(check)) or failed
        after = block

    return _end(script, where, [*summary, *elsewhere], failed)
