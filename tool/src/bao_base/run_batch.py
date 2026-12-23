"""run-batch: a Safe batch file executed as its signer would, in one block, applied whole or not at all.

`run-batch <file> [--salt <salt>] --network <net> [--local]` mirrors run-script (`command_line`): the same switch names
where the batch runs, and `--salt` is a check of the salt the file names in meta.name. On a
network a batch is one Safe transaction, which the Safe's signers execute from the file loaded in the Safe app, so
without `--local` run-batch sends nothing and says so. Its calls land together in one block, or none of them does. On
the local node, foundry.toml's `local`, run-batch stands in for the signers: it sends each call of the batch as its own
transaction, from the batch's signer, impersonated, and then mines them all into one block. The signer is `owner()` of
the first call's target, or the address `--from` gives. The node's chain id must be the one the file names, and the
local state folder must describe the node (`anvil_fork.local_state_refusal`): a call to an address the node holds no
code at succeeds doing nothing. Before sending, run-batch has the node stamp each new block `anvil_fork.BLOCK_SECONDS`
after the last (`anvil_fork.stamp_blocks_apart`), so the batch's block is stamped by the node's blocks, not the wall
clock.

Each call is sent at its own nonce, counted on from the signer's, without waiting for the one before it, with automatic
mining off: the node estimates each call's gas on the state the calls before it leave. Then one block is mined. It must
hold exactly the batch's calls, in order, and each must succeed. Otherwise the batch's pending calls are dropped and the
node goes back to a snapshot taken before the batch, so nothing of it is applied. The node's mining mode is restored
whatever happened. A node that mines on a timer is refused: it can mine a block while the batch's calls are being sent.

A batch that lands whole prints its block and its transactions, in the order they ran, and the verify-batch command
that checks it at that block.

`read_batch`, `send_command` and `block_problem` decide without running anything; `execute` runs cast, and returns the
block the batch landed in.
"""

from __future__ import annotations

import argparse
import json
import logging
import subprocess
from dataclasses import dataclass
from pathlib import Path

from bao_base import anvil_fork, bao_base_run, batch_execution, command_line, log

LOGGER = logging.getLogger(__name__)

RPC = "local"


@dataclass(frozen=True)
class Call:
    """One call of a batch."""

    to: str
    data: str
    value: str


@dataclass(frozen=True)
class Batch:
    """A batch file: the salt it was built for, and its calls, in order."""

    path: Path
    description: str
    chain_id: str
    salt: str
    calls: tuple[Call, ...]


def read_batch(path: Path, salt: str | None) -> Batch:
    """The batch a Safe Transaction Builder file holds, built for the salt it names, which `salt`, where given, must be
    (`batch_execution.salt_of`). A file that is not there, holds no call, or names another salt stops the run."""
    if not path.is_file():
        raise log.Failure(f"{path}: no such file")
    content = json.loads(path.read_text())
    calls = tuple(
        Call(to=transaction["to"], data=transaction["data"], value=transaction.get("value", "0"))
        for transaction in content["transactions"]
    )
    if not calls:
        raise log.Failure(f"{path} holds no calls")
    return Batch(
        path=path,
        description=content.get("meta", {}).get("description", "-"),
        chain_id=content.get("chainId", "-"),
        salt=batch_execution.salt_of(path, salt),
        calls=calls,
    )


def send_command(call: Call, signer: str, nonce: int) -> list[str]:
    """The cast command that sends `call` as `signer` at `nonce`, returning once the node holds it.

    cast counts only mined transactions for a nonce, so each call is given its own. A legacy transaction needs no fee
    estimate, which a fork of an old block cannot answer."""
    return [
        "cast", "send", call.to, call.data, "--value", call.value, "--from", signer, "--unlocked", "--legacy",
        "--nonce", str(nonce), "--async", "--rpc-url", RPC,
    ]  # fmt: skip


def block_problem(held: list[str], sent: list[str]) -> str | None:
    """What is wrong with a block holding the transactions `held`, for a batch whose calls were sent as `sent`; None
    when it holds exactly those calls, in the order sent."""
    if held == sent:
        return None
    foreign = [transaction for transaction in held if transaction not in sent]
    if foreign:
        return f"holds transactions not in the batch: {', '.join(foreign)}"
    if len(held) < len(sent):
        return f"holds {len(held)} of the batch's {len(sent)} calls"
    return "holds the batch's calls in another order"


def _ask(arguments: list[str]) -> str:
    """What `cast <arguments>` printed for the node. A cast that fails stops the run, with cast's own error."""
    done = subprocess.run(["cast", *arguments, "--rpc-url", RPC], capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise log.Failure(f"cast {' '.join(arguments)} failed: {done.stderr.strip() or f'exit {done.returncode}'}")
    return done.stdout.strip()


def _rpc(method: str, *parameters: str) -> object:
    """The node's answer to `method`."""
    return json.loads(_ask(["rpc", method, *parameters]))


@log.entry_point
def main(argv: list[str] | None = None) -> int:
    """Execute the batch file `argv`, by default the command line's arguments, names on the local node, and return
    the exit status: 0 when the batch landed whole."""
    parser = argparse.ArgumentParser(
        prog="run-batch",
        description="Execute a Safe batch file as its signer would, in one block: on the local node, with --local.",
    )
    parser.add_argument("file", type=Path, help="a Safe Transaction Builder batch file, as run-script saves")
    command_line.add_node_options(parser, salt_required=False)
    parser.add_argument("--from", dest="signer", help="the signer, when not owner() of the first call's target")
    arguments = parser.parse_args(argv)

    batch = read_batch(arguments.file, arguments.salt)
    if not arguments.local:
        raise log.Failure(
            f"on {arguments.network} the Safe's signers execute the batch, from {batch.path} loaded in the Safe app; "
            "--local executes it on the local node"
        )
    return 0 if execute(arguments.file, arguments.network, arguments.signer) is not None else 1


def execute(file: Path, network: str, signer: str | None) -> int | None:
    """Execute the batch file `file`, for `network`, on the local node as `signer`, or as owner() of its first call's
    target when that is None, and return the block it landed in whole; None when nothing of it is applied, which is
    logged as an error. A refusal raises a Failure."""
    batch = read_batch(file, None)
    chain_id = _ask(["chain-id"])
    if chain_id != batch.chain_id:
        raise log.Failure(f"{batch.path} is for chain {batch.chain_id}, and the local node is chain {chain_id}")
    deployments = Path("deployments")
    refusal = anvil_fork.local_state_refusal(deployments / "local" / network, deployments / network)
    if refusal is not None:
        raise log.Failure(refusal)
    interval = _rpc("anvil_getIntervalMining")
    if interval:
        raise log.Failure(
            f"the local node mines a block every {interval} seconds (anvil_getIntervalMining): a batch is mined into "
            "one block only on a node that mines when told to"
        )
    automine = _rpc("anvil_getAutomine") is True
    anvil_fork.stamp_blocks_apart(RPC)
    if signer is None:
        first = batch.calls[0].to
        done = subprocess.run(
            ["cast", "call", first, "owner()(address)", "--rpc-url", RPC],
            capture_output=True,
            text=True,
            check=False,
        )
        if done.returncode != 0:
            raise log.Failure(
                f"{first}, the first call's target in {batch.path}, did not answer owner(): "
                f"{done.stderr.strip()}\n--from <address> names the batch's signer"
            )
        signer = done.stdout.strip()

    count = len(batch.calls)
    LOGGER.info(
        "\n".join(
            [
                f"RUN BATCH: {batch.path}",
                f"Description: {batch.description}",
                f"Chain ID:    {batch.chain_id}",
                f"Signer:      {signer}",
                f"Calls:       {count}",
            ]
        )
    )

    # Each call is sent without waiting for the one before it and the block is mined once, so the node estimates each
    # call on the state the earlier ones leave. What did not land whole is undone to the snapshot.
    before = int(_ask(["block-number"]))
    snapshot = _rpc("evm_snapshot")
    failure = None
    # the block the batch is mined in; it holds the whole batch when no failure is found
    block = None
    _rpc("evm_setAutomine", "false")
    try:
        nonce = int(_ask(["nonce", signer]))
        transactions = []
        for number, call in enumerate(batch.calls, start=1):
            done = subprocess.run(send_command(call, signer, nonce + number - 1), capture_output=True, text=True)
            if done.returncode != 0:
                failure = f"call {number} of {count}, to {call.to}, was refused: {done.stderr.strip()}"
                break
            transactions.append(done.stdout.strip())
            LOGGER.info(f"[{number}/{count}] {call.to} {call.data[:10]} sent")
        if failure is None:
            _rpc("evm_mine")
            block = int(_ask(["block-number"]))
            held = _rpc("eth_getBlockByNumber", hex(block), "false")["transactions"]  # type: ignore[index]
            problem = block_problem(held, transactions)
            if problem:
                failure = f"block {block} {problem}"
            else:
                for number, (call, transaction) in enumerate(zip(batch.calls, transactions), start=1):
                    if _rpc("eth_getTransactionReceipt", transaction)["status"] != "0x1":  # type: ignore[index]
                        failure = f"call {number} of {count}, to {call.to}, failed in block {block}"
                        break
        if failure is not None:
            _rpc("anvil_dropAllTransactions")
            reverted = _rpc("evm_revert", str(snapshot))
            if reverted is not True:
                raise log.Failure(f"{failure}\nevm_revert {snapshot} answered {json.dumps(reverted)}")
    finally:
        _rpc("evm_setAutomine", json.dumps(automine))

    if failure is not None:
        LOGGER.error(f"{failure}\nNothing of the batch is applied: the node is back at block {before}.")
        return None
    calls = "1 call" if count == 1 else f"{count} calls"
    check = [
        "verify-batch",
        str(batch.path),
        "--salt",
        batch.salt,
        "--network",
        network,
        "--local",
        "--block",
        str(block),
    ]
    LOGGER.info(
        "\n".join(
            [
                f"COMPLETE: block {block} holds the batch's {calls}",
                f"Transactions: {','.join(transactions)}",
                f"Its check:    {bao_base_run.typed(check)}",
            ]
        )
    )
    return block
