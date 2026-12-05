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
  receipt of each: the newest such record (`_deployed`). forge writes a local run's record and a record of a run on the
  network the node forks to one folder, the chain's, so every record is read, not only the newest. The deploy's batches
  are those its run saved. A script forge holds no record of, neither a broadcast nor a dry run, sends nothing: its
  deploy is the newest save of its batches in the node's batch folder, at the block stamped with their createdAt, the
  head the script built them at (`batch_execution.block_at`).
- A batch is on the node when a block after the deploy's, or after the batch before it, makes its calls as verify-batch
  finds an execution (`_executed`). Only the blocks its signer acts in are searched (`batch_execution`).
On a network a batch the node does not hold stops the run, which does not fail: the Safe's signers execute it, and the
same command, run again, finds it and checks it.

Each step is a section of the run's output, headed by the step: the command that does it alone; whether it runs, and
how that is known; a check always runs, and says the block it reads; then what the step's own command prints, and the
step's result. A summary of each step's result ends the run; a local run's ends with the command that does the same on
the network.

A step that changes the node stops the run when it fails, as what follows needs it: the deploy, a deploy the node does
not hold after its run, or a batch of which nothing is applied. A check that fails does not: the batch still runs and
its check writes its received file, so one run leaves every file to review. The exit status fails when any step did.
"""

from __future__ import annotations

import json
import shlex
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import bao_base_run
import batch_execution
import forge_test_runs
import run_batch
import run_script
from forge_config import forge_config

# What a check's section says before its command runs
ALWAYS = "Always run: a check reads the node and changes nothing."

# How the summary marks a step's result: done, failed, or waiting on what the run does not do
PASSED, FAILED, WAITING = "✅", "❌", "⏸"


@dataclass(frozen=True)
class Deployed:
    """A script's deploy the node holds: forge's record of its broadcast, None for a deploy that sent no transaction;
    the block of its last transaction, or for one that sent none the block its batches were built at; and the batch
    files its run saved, in the order saved."""

    record: Path | None
    block: int
    saved: list[Path]


def _deployed(script: str, network: str, local: bool) -> tuple[Deployed | None, str]:
    """The deploy of `script` that the node holds, the local node or `network`'s, and how that is known, a sentence. It
    is the newest of forge's records of the script's broadcasts whose every transaction the node holds a receipt of,
    each record read; its batch files are the script's in the node's batch folder, of the newest save time not after
    the record. A script forge holds no record of, neither a broadcast nor a dry run, sends nothing: its deploy is its
    newest save in the node's batch folder, at the block stamped with the time the save's batches were built at, their
    createdAt; a save whose batches differ in that time, or whose time no block is stamped with, stops the run. None
    when there is none: forge recorded no broadcast of the script, or each record names no transaction, or one the node
    holds no receipt of; or, for a script that sends nothing, it saved no batch."""
    node = "local" if local else network
    folder = Path(forge_config(Path.cwd())["broadcast"]) / f"{script}.s.sol"
    batches = (Path("deployments") / "local" / network if local else Path("deployments") / network) / "batch"
    times = {
        file: batch_execution.saved_at(file)
        for file in batches.glob("*.json")
        if batch_execution.script_of(file) == script
    }
    if next(folder.rglob("*.json"), None) is None:
        unrecorded = f"forge holds no record of the script in {folder}, a broadcast or a dry run"
        if not times:
            return None, f"{unrecorded}, and {batches} holds no batch it saved"
        run = max(times.values())
        saved = sorted((file for file, time in times.items() if time == run), key=lambda file: file.stat().st_mtime_ns)
        built = {file: json.loads(file.read_text())["createdAt"] // 1000 for file in saved}
        at = f"{run:%Y-%m-%dT%H:%M:%SZ}"
        if len(set(built.values())) > 1:
            listed = ", ".join(f"{file} at {time}" for file, time in built.items())
            sys.exit(f"❌ the batches {script} saved at {at} were built at different times: {listed}")
        time = built[saved[0]]
        block = batch_execution.block_at(node, time)
        if block is None:
            sys.exit(f"❌ no block of {node} is stamped {time}, the time {saved[0]} was built at (its createdAt)")
        return Deployed(None, block, saved), (
            f"{unrecorded}, so it sends nothing: its deploy is its newest save of batches in {batches}, at {at}, built "
            f"at block {block}, the block stamped with their createdAt"
        )
    records = sorted(
        (path for path in folder.glob("*/*.json") if not path.name.endswith("-latest.json")),
        key=lambda path: json.loads(path.read_text())["timestamp"],
        reverse=True,
    )
    if not records:
        return None, f"forge holds no record of a broadcast of the script in {folder}"
    for path in records:
        record = json.loads(path.read_text())
        receipts = []
        for sent in record["transactions"]:
            receipt = batch_execution.receipt(node, sent["hash"])
            if receipt is None:
                break
            receipts.append(receipt)
        if not receipts or len(receipts) < len(record["transactions"]):
            continue
        block = max(int(receipt["blockNumber"], 16) for receipt in receipts)
        recorded = datetime.fromtimestamp(record["timestamp"] / 1000, timezone.utc)
        run = max((time for time in times.values() if time <= recorded), default=None)
        saved = sorted((file for file, time in times.items() if time == run), key=lambda file: file.stat().st_mtime_ns)
        how = (
            f"{path}, the newest of forge's {len(records)} records of the script's broadcasts whose every transaction "
            f"the node holds a receipt of, the last in block {block}"
        )
        return Deployed(path, block, saved), how
    return None, (
        f"none of forge's {len(records)} records of the script's broadcasts in {folder} names transactions the node "
        "holds a receipt of each"
    )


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
    """Print the heading of a step's section, `title`, and `lines` under it."""
    rule = "-" * 54
    print("", rule, f"  {title}", rule, *(f"  {line}" for line in lines), sep="\n", file=sys.stderr, flush=True)


def _result(summary: list[str], title: str, mark: str, result: str) -> None:
    """Print a step's result at the end of its section, and add it to `summary`, marked as it went."""
    print(f"  Result: {result}", file=sys.stderr, flush=True)
    summary.append(f"{mark} {title}: {result}")


def _checked(summary: list[str], title: str, status: int) -> bool:
    """A check's result, from its exit status, printed and added to `summary`: whether it failed."""
    _result(summary, title, PASSED if status == 0 else FAILED, "passed" if status == 0 else "failed, as printed above")
    return status != 0


def _summarize(script: str, where: str, lines: list[str]) -> None:
    """Print the summary that ends a run of `script` on `where`: `lines`, each step's result and what follows."""
    rule = "=" * 54
    heading = f"  RUN AND VERIFY: {script} on {where}"
    print("", rule, heading, *(f"  {line}" for line in lines), rule, sep="\n", file=sys.stderr)


def main(argv: Sequence[str]) -> int:
    """`run-and-verify <Script> --salt <salt> --network <net> [--local] [--broadcast] [--account <name>] <forge
    arguments>`: the run's exit status."""
    usage = (
        "❌ run-and-verify <Script> --salt <salt> --network <net> [--local] [--broadcast] [--account <name>] "
        "<forge arguments>..."
    )
    if not argv or argv[0].startswith("-"):
        sys.exit(usage)
    script = argv[0]
    values, flags, checked = forge_test_runs.front_options(
        argv[1:], ("--salt", "--network", "--account"), ("--local", "--broadcast")
    )
    for required in ("--salt", "--network"):
        if required not in values:
            sys.exit(f"❌ {required} is required\n{usage}")
    salt, network = values["--salt"], values["--network"]
    local, broadcast = "--local" in flags, "--broadcast" in flags
    node = "local" if local else network
    where = "the local node" if local else network
    on = ["--local"] if local else []
    options = [script, "--salt", salt, "--network", network]
    elsewhere = []
    if local:
        forge = f" {shlex.join(checked)}" if checked else ""
        again = bao_base_run.typed(["run-and-verify", *options, "--broadcast"])
        elsewhere.append(f"On {network}, the same: {again} --account {values.get('--account', '<name>')}{forge}")

    summary: list[str] = []
    title = f"run-script {script}"
    deploy = [
        *options,
        *on,
        *(["--broadcast"] if broadcast else []),
        *(["--account", values["--account"]] if "--account" in values else []),
    ]
    command = f"Command: {bao_base_run.typed(['run-script', *deploy])}"
    found, how = _deployed(script, network, local)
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
            _summarize(script, where, [*summary, *elsewhere])
            return 0
        landed, landed_how = _deployed(script, network, local)
        if landed is None:
            _result(summary, title, FAILED, f"{where} does not hold it after the run: {landed_how}")
            _summarize(script, where, [*summary, *elsewhere])
            return 1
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

    _summarize(script, where, [*summary, *elsewhere])
    return 1 if failed else 0
