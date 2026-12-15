"""A script's deploy the node holds, found from forge's records of the script's broadcasts, or, for a script that sends
nothing, from the batches it saved. run-and-verify reads it to know whether to run the deploy and where its batches
start; verify-script, to give the deploy's check the transactions it replays.

forge writes a local run's record and a record of a run on the network the node forks to one folder, the chain's, so
every record is read, not only the newest. A script forge holds no record of, neither a broadcast nor a dry run, sends
nothing: its deploy is the newest save of its batches in the node's batch folder, at the block stamped with their
createdAt, the head the script built them at (`batch_execution.block_at`).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from bao_base import batch_execution, log
from bao_base.forge_config import forge_config


@dataclass(frozen=True)
class Deployed:
    """A script's deploy the node holds: forge's record of its broadcast, None for a deploy that sent no transaction;
    the hashes of the transactions the record names, in the order sent, none for a deploy that sent none; the block of
    its last transaction, or for one that sent none the block its batches were built at; and the batch files its run
    saved, in the order saved."""

    record: Path | None
    transactions: list[str]
    block: int
    saved: list[Path]


def deployed(script: str, network: str, local: bool) -> tuple[Deployed | None, str]:
    """The deploy of `script` that the node holds, the local node or `network`'s, and how that is known, a sentence. It
    is the newest of forge's records of the script's broadcasts whose every transaction the node holds a receipt of,
    each record read; its batch files are the script's in the node's batch folder, of the newest save time after
    forge's previous record of the script, a broadcast or a dry run, and not after this one: its own run's, none when
    its run saved none. Its run's batches in the pending batch folder, where run-script leaves a failed run's, stop the
    run, naming the moves that keep them and the pending state file, as run-script keeps a run's that deployed; nothing
    is moved. A script forge holds no record of, neither a broadcast nor a dry run, sends nothing: its deploy
    is its newest save in the node's batch folder, at the block stamped with the time the save's batches were built at,
    their createdAt; a save whose batches differ in that time, or whose time no block is stamped with, stops the run.
    None when there is none: forge recorded no broadcast of the script, or each record names no transaction, or one the
    node holds no receipt of; or, for a script that sends nothing, it saved no batch."""
    node = "local" if local else network
    folder = Path(forge_config(Path.cwd())["broadcast"]) / f"{script}.s.sol"
    batches = (Path("deployments") / "local" / network if local else Path("deployments") / network) / "batch"
    pending = batches.with_name("batch.pending")
    # a file whose name gives its script gives its time too: both are read from the one name
    times = {
        file: started
        for file in batches.glob("*.json")
        if batch_execution.script_of(file) == script and (started := batch_execution.saved_at(file)) is not None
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
            raise log.Failure(f"the batches {script} saved at {at} were built at different times: {listed}")
        time = built[saved[0]]
        block = batch_execution.block_at(node, time)
        if block is None:
            raise log.Failure(f"no block of {node} is stamped {time}, the time {saved[0]} was built at (its createdAt)")
        return Deployed(None, [], block, saved), (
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
    # when forge wrote each record of the script, a broadcast's or a dry run's, in milliseconds
    written = [
        json.loads(path.read_text())["timestamp"]
        for path in [*folder.glob("*/run-*.json"), *folder.glob("*/dry-run/run-*.json")]
        if not path.name.endswith("-latest.json")
    ]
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
        previous = max((time for time in written if time < record["timestamp"]), default=0)
        since = datetime.fromtimestamp(previous / 1000, timezone.utc)
        run = max((time for time in times.values() if since < time <= recorded), default=None)
        saved = sorted((file for file, time in times.items() if time == run), key=lambda file: file.stat().st_mtime_ns)
        left = sorted(
            file
            for file in pending.glob("*.json")
            if batch_execution.script_of(file) == script
            and (started := batch_execution.saved_at(file)) is not None
            and since < started <= recorded
        )
        if left:
            states = sorted(batches.parent.glob("*.state.json.pending"))
            moves = [
                *(f"mv {file} {batches}/" for file in left),
                *(f"mv {state} {state.with_suffix('')}" for state in states),
                f"rmdir {pending}",
            ]
            raise log.Failure(
                f"{path}, the deploy the node holds, has the batches its run saved in {pending}, where run-script "
                "leaves a failed run's; every transaction of the deploy is mined, so the run deployed. Once checked, "
                "keep them as run-script keeps a run's that deployed:\n" + "\n".join(f"  {move}" for move in moves)
            )
        how = (
            f"{path}, the newest of forge's {len(records)} records of the script's broadcasts whose every transaction "
            f"the node holds a receipt of, the last in block {block}"
        )
        return Deployed(path, [sent["hash"] for sent in record["transactions"]], block, saved), how
    return None, (
        f"none of forge's {len(records)} records of the script's broadcasts in {folder} names transactions the node "
        "holds a receipt of each"
    )
