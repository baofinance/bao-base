"""anvil: a local node forked from a network at the block or the transaction the command names, with the local state
folder made to describe it.

`anvil --network <alias> (--block <block> | --tx <transaction>) [--before | --after] [--state empty|copy|keep]
[anvil options]` starts anvil forking the network foundry.toml's alias names, impersonating every account, its requests
to the provider paced and retried. Any other option goes to anvil as given.

A block is a number, which may hold `_`; `latest`, the chain's head; a name the repo's fork-block registry holds, the
blocks its tests fork at; `today`, the last block before the day began, a day beginning at 06:00 local time so that
every run on a day forks the same block; `yesterday` and `today-N`, counted back from today; a date, 06:00 on it; or a
time, local unless it names a zone. A block means the state after it, as forge's fork at a block does; `--before` gives
the block before.

A transaction is a hash, or a name the registry holds. It means the state before it, as forge's fork at a transaction
does; `--after` applies it.

The registry is read only when a name is given, from what `forge script script/ForkBlocks.s.sol --json` prints: the
repo's blocks contract, as bao-base's `ForkBlockListing` prints it. A repo without that script holds no names.

The local state folder, `deployments/local/<network>/`, must describe the node: a state file an earlier node left
records contracts this node does not hold. `--state` empties it, makes it a copy of `deployments/<network>/`'s state
files, or keeps it, the folder of the project the command runs in, which it names by its full path. Without `--state`
the question is asked, and it has no default answer. Emptying it and copying into it each clear its batch folder too.
A copy is refused where `deployments/<network>/` holds no state file: nothing is changed and no node starts.
The commands that run on the node (run-script, verify-script, verify-batch and run-batch, each with `--local`) refuse
a folder that records a contract the node holds no code at (`local_state_refusal`).

A node that mines on a timer is never started: run-batch mines each batch into one block, and refuses one.

anvil stamps a new block with the wall clock, and a fork gets no price feed updates: a node left between runs would
find each feed past its heartbeat, and every view that reads one would revert. The commands that send to the node have
it stamp each new block `BLOCK_SECONDS` after the last before they send (`stamp_blocks_apart`), so its clock moves by
its blocks alone. anvil takes this only as a request to a running node, which this command, ending as anvil itself, does
not make.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

from bao_base import bao_base_run, log

LOGGER = logging.getLogger(__name__)

# the script printing the repo's fork-block registry, as one line of JSON in what forge's --json prints
FORK_BLOCK_LISTING = Path("script") / "ForkBlocks.s.sol"
DAY_BEGINS_AT = 6  # o'clock, local time
DATE_FORMS = ("%Y-%m-%d", "%d-%b-%Y", "%b-%d-%Y")
TIME_FORMS = ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M%z", "%Y-%m-%dT%H:%M")
TRANSACTION_HASH = re.compile(r"0x[0-9a-fA-F]{64}")

# anvil's requests to the provider are paced and retried with a backoff when the provider refuses them (HTTP 429): on a
# fork of the head, a burst of fetches is refused otherwise, and the one request that fails reverts whatever needed it.
# Any of these options given, or --no-rate-limit, replaces all three.
PACING = ("--retries", "100", "--fork-retry-backoff", "5000", "--compute-units-per-second", "50")
PACING_OPTIONS = {"--retries", "--fork-retry-backoff", "--compute-units-per-second", "--no-rate-limit"}
TIMER_OPTIONS = {"--block-time", "-b"}

# The seconds between a node's blocks: the fewest that keep each block's time after the last's, as mainnet's are. A
# price feed the fork holds stays as fresh as the fork found it for as many blocks as its heartbeat has seconds.
BLOCK_SECONDS = 1


def _cast(arguments: list[str]) -> str:
    """What `cast <arguments>` printed. A cast that fails stops the run, with cast's own error."""
    done = subprocess.run(["cast", *arguments], capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise log.Failure(f"cast {' '.join(arguments)} failed: {done.stderr.strip() or f'exit {done.returncode}'}")
    return done.stdout.strip()


def stamp_blocks_apart(rpc: str) -> None:
    """Have the node `rpc` names stamp each new block `BLOCK_SECONDS` after the last, whatever the wall clock. A node
    that refuses stops the run, with cast's error."""
    _cast(["rpc", "anvil_setBlockTimestampInterval", str(BLOCK_SECONDS), "--rpc-url", rpc])


def _recorded(folder: Path) -> dict[str, tuple[str, str, str]]:
    """Each contract the state files in `folder` record, by its lowercase address: its file's name, what it is (a
    proxy by its key; an implementation or a library by its label, else its type) and its address as recorded."""
    recorded: dict[str, tuple[str, str, str]] = {}
    for file in sorted(folder.glob("*.json")):
        state = json.loads(file.read_text())
        for key, proxy in state.get("proxies", {}).items():
            recorded[proxy["address"].lower()] = (file.name, f"the proxy {key}", proxy["address"])
        for section, kind in (("implementations", "implementation"), ("libraries", "library")):
            for address, entry in state.get(section, {}).items():
                named = entry.get("label", entry["contractType"])
                recorded[address.lower()] = (file.name, f"the {kind} {named}", address)
    return recorded


def local_state_refusal(local: Path, source: Path) -> str | None:
    """What makes the local state folder `local` not describe the local node, foundry.toml's `local`: each contract its
    state files record, and the network's state files in `source` do not, that the node holds no code at. Only those
    contracts are asked about: the fork holds the network's. None when the node holds code at each. It ends with the
    command that starts a node the folder describes, as typed from here (`bao_base_run.typed`), the block to fork at
    left for its reader to name: a copy of the network's state files, or, where `source` holds none, an empty folder."""
    known = _recorded(source)
    missing = [
        f"  {file}: {what} at {address}"
        for lowered, (file, what, address) in _recorded(local).items()
        if lowered not in known and _cast(["code", address, "--rpc-url", "local"]) == "0x"
    ]
    if not missing:
        return None
    start = bao_base_run.typed(["anvil", "--network", local.name])
    state = "copy" if any(source.glob("*.json")) else "empty"
    return "\n".join(
        [
            f"{local.resolve()}/ does not describe the local node, which holds no code at these contracts it records:",
            *missing,
            f"  To start a node this folder describes: {start} --block <block> --state {state}",
        ]
    )


def _fork_block_registry() -> tuple[dict[str, int], dict[str, str]]:
    """The blocks and the transactions the repo's fork-block registry holds, by name, from the one line of JSON
    `forge script script/ForkBlocks.s.sol --json` prints in its logs. A repo without the script holds none. A forge that
    fails to run it, the registry refused included, stops the run with forge's own error."""
    if not FORK_BLOCK_LISTING.is_file():
        return {}, {}
    done = subprocess.run(
        ["forge", "script", str(FORK_BLOCK_LISTING), "--json"], capture_output=True, text=True, check=False
    )
    if done.returncode != 0:
        raise log.Failure(
            f"forge script {FORK_BLOCK_LISTING} failed: {done.stderr.strip() or f'exit {done.returncode}'}"
        )
    registry = json.loads(json.loads(done.stdout)["logs"][0])
    return registry["blocks"], registry["transactions"]


@log.entry_point
def main(argv: list[str] | None = None) -> None:
    """Start anvil at the fork point `argv`, by default the command line's arguments, names, once the local state
    folder describes it: the process becomes anvil. A refusal raises a Failure."""
    if not Path("foundry.toml").is_file():
        raise log.Failure("Run from project root")
    parser = argparse.ArgumentParser(
        prog="anvil", allow_abbrev=False, description="A local node forked from a network at a block or a transaction."
    )
    parser.add_argument("--network", required=True, help="the foundry.toml alias of the network forked, e.g. mainnet")
    parser.add_argument("--block", help="the block forked at: see the module's description")
    parser.add_argument("--tx", "--transaction", dest="transaction", help="the transaction forked before")
    around = parser.add_mutually_exclusive_group()
    around.add_argument("--before", dest="around", action="store_const", const="before", help="the state before it")
    around.add_argument("--after", dest="around", action="store_const", const="after", help="the state after it")
    parser.add_argument("--state", choices=("empty", "copy", "keep"), help="what becomes of the local state folder")
    arguments, passthrough = parser.parse_known_args(argv)
    network = arguments.network

    if any(word.split("=", 1)[0] in TIMER_OPTIONS for word in passthrough):
        raise log.Failure(
            "--block-time: a node that mines on a timer can mine a block while run-batch sends a batch, and "
            "run-batch refuses one"
        )
    if (arguments.block is None) == (arguments.transaction is None):
        raise log.Failure("give --block or --tx, one of them: the node forks at it")

    if arguments.transaction is not None:
        spec: str = arguments.transaction
        transaction = spec
        if not TRANSACTION_HASH.fullmatch(spec):
            _, transactions = _fork_block_registry()
            transaction = transactions.get(spec, spec)
            if not TRANSACTION_HASH.fullmatch(transaction):
                raise log.Failure(
                    f"'{spec}' is not a transaction hash or a transaction the fork-block registry names "
                    f"({', '.join(transactions) or 'none'})"
                )
        if arguments.around == "after":
            fork = ["--fork-transaction-hash", transaction]
            point = f"after transaction {transaction}"
        else:
            # anvil forks at the state after a transaction: the state before one is the state after the transaction
            # just ahead of it in its block, and for a block's first transaction the end of the block before
            block = int(_cast(["tx", transaction, "blockNumber", "--rpc-url", network]))
            index = int(_cast(["tx", transaction, "transactionIndex", "--rpc-url", network]))
            if index == 0:
                fork = ["--fork-block-number", str(block - 1)]
                point = f"at block {block - 1}, the end of the block before transaction {transaction}"
            else:
                ahead = _cast(
                    ["rpc", "eth_getTransactionByBlockNumberAndIndex", hex(block), hex(index - 1), "--rpc-url", network]
                )
                previous = json.loads(ahead)["hash"]
                fork = ["--fork-transaction-hash", previous]
                point = f"after transaction {previous}, just ahead of transaction {transaction}"
    else:
        spec = arguments.block
        found = ""
        if spec == "latest":
            block = None
        elif re.fullmatch(r"[0-9][0-9_]*", spec):
            block = int(spec.replace("_", ""))
        else:
            # A day begins at 06:00 local time: today is the latest 06:00 that has passed, yesterday and today-N count
            # days back from it, and a plain date is 06:00 on that date. A value with a time keeps its time.
            day = re.fullmatch(r"today(?:-(\d+))?|yesterday", spec)
            when = None
            if day:
                days_back = 1 if spec == "yesterday" else int(day.group(1) or 0)
                now = datetime.now()
                today = now.replace(hour=DAY_BEGINS_AT, minute=0, second=0, microsecond=0)
                if today > now:
                    today -= timedelta(days=1)
                when = today - timedelta(days=days_back)
            for form in () if day else DATE_FORMS + TIME_FORMS:
                try:
                    parsed = datetime.strptime(spec, form)
                except ValueError:
                    continue
                when = parsed.replace(hour=DAY_BEGINS_AT) if form in DATE_FORMS else parsed
                break
            if when is None:
                # neither a day, a date nor a time: a name, which only the registry can resolve
                blocks, _ = _fork_block_registry()
                if spec not in blocks:
                    raise log.Failure(
                        f"'{spec}' is not a block number, latest, a block the fork-block registry names "
                        f"({', '.join(blocks) or 'none'}), today, yesterday, today-N, a date (2026-07-04, 4-Jul-2026, "
                        "Jul-4-2026) or a time (2025-12-01T12:00:00Z)"
                    )
                block = blocks[spec]
            else:
                when = when.astimezone()  # a time that names no zone is local time
                if when.timestamp() > time.time():
                    raise log.Failure(f"{when:%Y-%m-%d %H:%M %z} is in the future")
                block = int(_cast(["find-block", str(int(when.timestamp())), "--rpc-url", network]))
                found = f", the last block before {when:%Y-%m-%d %H:%M %z}"
        if block is None and arguments.around == "before":
            # anvil counts a negative block back from the head
            fork, point = ["--fork-block-number", "-1"], "at the block before the latest"
        elif block is None:
            fork, point = [], "at the latest block"
        elif arguments.around == "before":
            fork, point = (
                ["--fork-block-number", str(block - 1)],
                f"at block {block - 1}, the block before {block}{found}",
            )
        else:
            fork, point = ["--fork-block-number", str(block)], f"at block {block}{found}"
    LOGGER.info(f"Forking {network} {point}")

    local = (Path("deployments") / "local" / network).resolve()
    source = (Path("deployments") / network).resolve()
    answer = arguments.state
    if answer is None:
        print(
            f"{local}/ must describe the node: empty it, copy {source}/'s state files into it, or keep it? "
            "[empty/copy/keep] ",
            end="",
            flush=True,
        )
        given = sys.stdin.readline().strip()
        print()
        if not given:
            raise log.Failure("no answer: the node was not started. --state empty|copy|keep answers without asking")
        if given not in ("empty", "copy", "keep"):
            raise log.Failure(f"'{given}' is not empty, copy or keep: the node was not started")
        answer = given
    copied = sorted(source.glob("*.json"))
    if answer == "copy" and not copied:
        raise log.Failure(f"{source}/ holds no state file to copy into {local}/: the node was not started")
    if answer in ("empty", "copy"):
        for file in local.glob("*.json"):
            file.unlink()
        if (local / "batch").is_dir():
            shutil.rmtree(local / "batch")
    if answer == "copy":
        local.mkdir(parents=True, exist_ok=True)
        for file in copied:
            shutil.copy2(file, local / file.name)
        LOGGER.info(f"Made {local}/ a copy of {source}/'s {len(copied)} state files, its batch folder cleared")
    if answer == "empty":
        LOGGER.info(f"Emptied {local}/ of its state files and its batch folder")
    if answer == "keep":
        LOGGER.info(f"Kept {local}/ as it is")

    pacing = [] if any(word.split("=", 1)[0] in PACING_OPTIONS for word in passthrough) else list(PACING)
    sys.stdout.flush()
    os.execvp("anvil", ["anvil", "--fork-url", network, "--auto-impersonate", *fork, *pacing, *passthrough])
