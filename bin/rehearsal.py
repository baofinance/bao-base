"""The command rehearse: a script's deploy and batches run and checked on the local node, in one command.

`rehearse <Script> --salt <salt> --network <net> [<forge arguments>]` runs, on the local node, the four commands of a
script's batch in order: run-script deploys what the script's batches need and saves them (`--local --broadcast`);
verify-script checks the deploy at the block it left the node at; then, for each batch the deploy saved, in the order
saved, run-batch executes it and verify-batch checks it at the block it landed in. The forge arguments (`-vv`) go to
both checks.

What the node holds already is not run again, so a run after a failed check goes on from where the last one stopped,
the checks run again. The node is read for it, not a record of rehearse's own, so a node started since holds none of it:
- The deploy is on the node when forge's record of the script's newest broadcast names transactions the node holds a
  receipt of each (`_deployed`). Its batches are those that run saved. A deploy that sent no transaction leaves no
  receipt, and is run again.
- A batch is on the node when a block after the deploy's, or after the batch before it, makes its calls as verify-batch
  finds an execution (`_executed`).

Each step is a section of the run's output, headed by the step as a command: whether it runs, and how that is known; a
check always runs, and says the block it reads; then what the step's own command prints, and the step's result. A
summary of each step's result ends the run.

A step that changes the node stops the run when it fails, as what follows needs it: the deploy, or a batch of which
nothing is applied. A check that fails does not: the batch still runs and its check writes its received file, so one run
leaves every file to review. The exit status fails when any step did.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import batch_execution
import forge_test_runs
import run_batch
import run_script
from forge_config import forge_config

# What a check's section says before its command runs
ALWAYS = "Always run: a check reads the node and changes nothing."


@dataclass(frozen=True)
class Deployed:
    """A script's deploy the node holds: forge's record of its broadcast, the block of its last transaction, and the
    batch files its run saved, in the order saved."""

    record: Path
    block: int
    saved: list[Path]


def _deployed(script: str, network: str) -> tuple[Deployed | None, str]:
    """The deploy of `script` the local node holds, and how that is known, a sentence. It is forge's newest record of a
    broadcast of the script whose every transaction the node holds a receipt of; its batch files are the script's in the
    node's batch folder of the newest save time not after the record. None when there is none: forge recorded no
    broadcast of the script, or each record names no transaction, or one the node holds no receipt of."""
    folder = Path(forge_config(Path.cwd())["broadcast"]) / f"{script}.s.sol"
    paths = sorted(folder.glob("*/*-latest.json"), key=lambda path: json.loads(path.read_text())["timestamp"])
    if not paths:
        return None, f"forge holds no record of a broadcast of the script in {folder}"
    passed = []
    for path in reversed(paths):
        record = json.loads(path.read_text())
        receipts = {sent["hash"]: batch_execution.receipt(run_batch.RPC, sent["hash"]) for sent in record["transactions"]}
        missing = [transaction for transaction, receipt in receipts.items() if receipt is None]
        if not receipts:
            passed.append(f"{path} names no transaction: a deploy that sends none leaves nothing on the node to find")
            continue
        if missing:
            passed.append(
                f"{path}, forge's record of the script's last broadcast, names {missing[0]}, which the node holds no "
                "receipt of"
            )
            continue
        block = max(int(receipt["blockNumber"], 16) for receipt in receipts.values())
        recorded = datetime.fromtimestamp(record["timestamp"] / 1000, timezone.utc)
        times = {
            file: batch_execution.saved_at(file)
            for file in (Path("deployments") / "local" / network / "batch").glob("*.json")
            if batch_execution.script_of(file) == script
        }
        run = max((time for time in times.values() if time <= recorded), default=None)
        saved = sorted((file for file, time in times.items() if time == run), key=lambda file: file.stat().st_mtime_ns)
        how = (
            f"{path}, forge's record of the script's last broadcast: the node holds a receipt of each transaction it "
            f"names, the last in block {block}"
        )
        return Deployed(path, block, saved), how
    return None, "; ".join(passed)


def _executed(file: Path, after: int) -> tuple[int | None, str]:
    """The first block after `after`, to the node's head, that makes the calls of the batch file `file` as verify-batch
    finds an execution (`batch_execution.execution`), and how that is known, a sentence; None when no block does."""
    calls = batch_execution.batch_calls(json.loads(file.read_text()))
    head = batch_execution.head(run_batch.RPC)
    for block in range(after + 1, head + 1):
        if batch_execution.execution(batch_execution.block_transactions(run_batch.RPC, block), calls) is not None:
            return block, f"block {block} makes the batch's calls, in order: the first block after {after} to make them"
    return None, f"no block after {after}, up to the node's head at {head}, makes the batch's calls"


def _section(title: str, *lines: str) -> None:
    """Print the heading of a step's section, `title`, and `lines` under it."""
    rule = "-" * 54
    print("", rule, f"  {title}", rule, *(f"  {line}" for line in lines), sep="\n", file=sys.stderr, flush=True)


def _result(summary: list[str], title: str, passed: bool, result: str) -> None:
    """Print a step's result at the end of its section, and add it to `summary`, marked as it went."""
    print(f"  Result: {result}", file=sys.stderr, flush=True)
    summary.append(f"{'✅' if passed else '❌'} {title}: {result}")


def _checked(summary: list[str], title: str, status: int) -> bool:
    """A check's result, from its exit status, printed and added to `summary`: whether it failed."""
    _result(summary, title, status == 0, "passed" if status == 0 else "failed, as printed above")
    return status != 0


def main(argv: Sequence[str]) -> int:
    """`rehearse <Script> --salt <salt> --network <net> <forge arguments>`: the run's exit status."""
    usage = "❌ rehearse <Script> --salt <salt> --network <net> <forge arguments>..."
    if not argv or argv[0].startswith("-"):
        sys.exit(usage)
    script = argv[0]
    values, _, checked = forge_test_runs.front_options(argv[1:], ("--salt", "--network"), ())
    for required in ("--salt", "--network"):
        if required not in values:
            sys.exit(f"❌ {required} is required\n{usage}")
    salt, network = values["--salt"], values["--network"]

    summary: list[str] = []
    title = f"run-script {script}"
    found, how = _deployed(script, network)
    if found is not None:
        listed = [f"  {file}" for file in found.saved] or ["  none"]
        _section(
            title,
            "Skipped: the node holds this deploy already.",
            f"How it knows: {how}",
            "The batches that run saved, in order:",
            *listed,
        )
        summary.append(f"✅ {title}: skipped, the node holds it already")
        saved, deployed_at = found.saved, found.block
    else:
        _section(title, "Run: the node does not hold this deploy.", f"How it knows: {how}")
        saved = run_script.main([script, "--salt", salt, "--network", network, "--local", "--broadcast"])
        deployed_at = batch_execution.head(run_batch.RPC)
        _result(summary, title, True, f"deployed, the node then at block {deployed_at}; batches saved: {len(saved)}")

    title = f"verify-script {script} --block {deployed_at}"
    _section(title, ALWAYS, f"It reads block {deployed_at}, the block the deploy left the node at.")
    status = forge_test_runs.verify_script(
        [script, "--salt", salt, "--network", network, "--local", "--block", str(deployed_at), *checked]
    )
    failed = _checked(summary, title, status)

    after = deployed_at
    for file in saved:
        title = f"run-batch {file}"
        block, how = _executed(file, after)
        if block is not None:
            _section(title, "Skipped: the node holds this batch already.", f"How it knows: {how}")
            summary.append(f"✅ {title}: skipped, the node holds it already, in block {block}")
        else:
            _section(title, "Run: the node does not hold this batch.", f"How it knows: {how}")
            block = run_batch.execute(file, network, None)
            if block is None:
                _result(summary, title, False, "nothing of it applied, so the run stops")
                failed = True
                break
            _result(summary, title, True, f"landed in block {block}")
        title = f"verify-batch {file} --block {block}"
        _section(title, ALWAYS, f"It reads block {block}, the block the batch is in.")
        status = forge_test_runs.verify_batch(
            [str(file), "--network", network, "--local", "--block", str(block), *checked]
        )
        failed = _checked(summary, title, status) or failed
        after = block

    rule = "=" * 54
    print("", rule, f"  REHEARSAL: {script}", *(f"  {line}" for line in summary), rule, sep="\n", file=sys.stderr)
    return 1 if failed else 0
