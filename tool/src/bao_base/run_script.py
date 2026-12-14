"""Forge script runner, shared by every repo that builds on bao-base.

Runs a Solidity script with standardised environment and forge arguments: it resolves the network to
an RPC URL and chain id, hands the script its deployment state files, and promotes or discards the
pending state depending on whether the run broadcast. The script saves its batches in a pending folder,
which the runner moves into the batch folder when the run deploys: when forge succeeds, or when it fails once every
transaction it broadcast is mined with success, as when verifying on the explorer fails; the run then still fails. Any
other failed run leaves no batch there.
The script runs with forge's gas plus what memory up to forge's memory limit costs, so the memory
limit, not the gas, bounds its memory.

Nothing here is specific to one repo's contracts — a repo adds its own arguments in a thin wrapper
that delegates here (see harbor's script/deploy, which adds --peg/--collateral). That is why it lives
in bao-base rather than in any one consumer: a second copy would drift from the first.

Default entry point: run(string), the salt prefix, which is bao-base's own `Deployer.run`. The script
reads the network from its environment. A script on a signature of its own takes it through `--`,
which replaces the default --sig.

On a local node the runner first refuses a local state folder that does not describe the node
(`anvil_fork.local_state_refusal`), then prepares the node for the run: it has the node stamp each new block a slot after
the last (`anvil_fork.stamp_blocks_apart`), funds BaoFactory's owner by a transfer and, when the run sends as anvil's
default account, makes that account a BaoFactory operator. A run executes none of
the batches it saves: it ends by naming each, in the order saved, for its signer, or after a dry run,
which deployed nothing, for review only. A broadcast also prints the transactions it sent, read from
forge's record of the run, comma-separated as a check of the deploy takes them. A live broadcast that deployed then
writes the report of what the explorer holds verified (`etherscan_report`), beside the state file; a report the
explorer refuses fails the run, the deploy kept.

A broadcast to a live network is refused from a tree with uncommitted changes, submodules included: no
commit would hold the code it deploys. From a clean tree the run names its commit to the script
(`DEPLOY_SOURCE_COMMIT`), which records it on each entry it writes.

The work is split so that what gets run is decided by functions that decide nothing else:
`forge_arguments`, `forge_command`, `solidity_environment` and `script_gas_limit` are pure, take no
processes and touch no filesystem, so a test asserts the exact command and environment directly. Only
`main` runs anything.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from bao_base import anvil_fork, bao_base_run, etherscan_report, log, state_findings
from bao_base.forge_config import forge_config

# anvil's first development account: a local run without --account sends as it, unlocked.
ANVIL_SENDER = "0xf39Fd6e51aad88F6F4ce6aB8827279cffFb92266"

# BaoFactory's address, the same on every chain: `FactoryDeployer.baoFactory()`'s.
BAO_FACTORY = "0xD696E56b3A054734d4C6DCBD32E11a278b0EC458"

# What a local run sends BaoFactory's owner on the node (1 ETH, in wei), and how long it makes its sender
# an operator for (a year, far longer than a local node lives).
LOCAL_OWNER_FUNDING_WEI = "1000000000000000000"
LOCAL_OPERATOR_SECONDS = 365 * 24 * 60 * 60

# How often forge asks the explorer whether a contract it submitted is verified, and how many seconds apart: up to 5
# minutes a contract. forge's own 5 tries 5 seconds apart gave up on contracts still in the explorer's queue.
VERIFY_RETRIES = 30
VERIFY_DELAY_SECONDS = 10

# Safe rejects a longer description, so an over-long one is truncated rather than failing the batch
# at the end of a deployment.
MAX_DESCRIPTION = 256


@dataclass(frozen=True)
class Invocation:
    """One invocation of the runner, as the command line described it."""

    script_name: str
    salt: str
    network: str
    local: bool = False
    timestamp: bool = False
    broadcast: bool = False
    resume: bool = False
    account: str | None = None
    message: str | None = None
    # Everything after `--`, handed to forge verbatim. When it is non-empty the caller owns the
    # entry point and the default --sig is not applied.
    passthrough: tuple[str, ...] = ()

    @property
    def script_path(self) -> Path:
        """Where the script must live. The runner passes the same name to forge as `--tc`, so the
        file and the contract it holds have to agree — a rename of one is a rename of both."""
        return Path("script") / f"{self.script_name}.s.sol"

    @property
    def rpc_url(self) -> str:
        return "local" if self.local else self.network


class ArgumentParser(argparse.ArgumentParser):
    """argparse that fails the way the rest of this runner does: one ❌ line, exit 1.

    argparse's own default is a usage dump and exit 2, which reads as a different class of problem
    from the runner's own validation failures when both reach the same terminal."""

    def error(self, message: str) -> None:  # type: ignore[override]
        sys.exit(f"❌ {message}")


def parse_arguments(argv: list[str]) -> Invocation:
    """The command line, as an `Invocation`.

    `--` is split off before argparse sees it: argparse's own REMAINDER handling is order-sensitive
    and would swallow flags meant for the runner when they follow the script name."""
    if "--" in argv:
        split = argv.index("--")
        argv, passthrough = argv[:split], tuple(argv[split + 1 :])
    else:
        passthrough = ()

    parser = ArgumentParser(
        prog="run-script",
        description="Run a Solidity script with standardised environment and forge arguments.",
        epilog=(
            "Examples:\n"
            "  run-script Deploy_ETH_mainnet --salt harbor_v1 --network mainnet --broadcast\n"
            "  run-script Deploy_Legacy_mainnet --salt harbor_v1 --network mainnet "
            "-- --sig 'run(string,bool)' harbor_v1 false"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("script_name", help="Solidity script contract name, e.g. Deploy_ETH_mainnet")
    parser.add_argument("--network", required=True, help="Network name (mainnet, arbitrum, base)")
    parser.add_argument("--salt", required=True, help="Salt prefix, e.g. harbor_v1")
    parser.add_argument("--broadcast", action="store_true", help="Broadcast transactions on-chain")
    parser.add_argument("--account", help="Foundry keystore account name (required for non-local broadcast)")
    parser.add_argument("--local", action="store_true", help="Use a local anvil node, impersonating the sender")
    parser.add_argument("--timestamp", action="store_true", help="Timestamp the local state directory")
    parser.add_argument("--resume", action="store_true", help="Resume a previous broadcast")
    parser.add_argument("-m", "--message", help=f"Safe batch description (max {MAX_DESCRIPTION} chars)")

    parsed = parser.parse_args(argv)
    if parsed.timestamp and not parsed.local:
        sys.exit("❌ --timestamp requires --local")
    if parsed.broadcast and not parsed.local and not parsed.account:
        sys.exit("❌ --account required: a broadcast that is not --local signs with a keystore account")

    return Invocation(
        script_name=parsed.script_name,
        salt=parsed.salt,
        network=parsed.network,
        local=parsed.local,
        timestamp=parsed.timestamp,
        broadcast=parsed.broadcast,
        resume=parsed.resume,
        account=parsed.account,
        message=parsed.message,
        passthrough=passthrough,
    )


def deploy_state_dir(invocation: Invocation, root: Path, now: datetime) -> Path:
    """Where this run reads and writes deployment state.

    Local runs are kept apart from real ones so a throwaway anvil deployment can never be read back
    as the state of a real network; `--timestamp` separates successive local runs from each other."""
    if not invocation.local:
        return root / "deployments" / invocation.network
    subdir = "local"
    if invocation.timestamp:
        subdir = f"local-{now.strftime('%Y-%m-%dT%H:%M:%SZ')}"
    return root / "deployments" / subdir / invocation.network


def forge_arguments(invocation: Invocation) -> list[str]:
    """The mode flags for forge — everything decided by how the run was asked for rather than by
    which script it runs."""
    # The script's connection, the fork it simulates on and the endpoint it sends through, retries the
    # provider's refusals (HTTP 429, a rate limit) with a backoff rather than fail on the first.
    arguments = ["--rpc-url", invocation.rpc_url, "--fork-retries", "100", "--fork-retry-backoff", "5000"]

    if invocation.local:
        # Local accounts are impersonated rather than signed for, so forge is told to accept an
        # unlocked sender; an explicit --account still wins if one was given. A legacy transaction
        # needs no fee estimate: the estimate asks anvil for a fee history, anvil asks the provider for
        # the block it forked, and for a block far behind the head the provider answers HTTP 503 until
        # the request times out, so a fork of an old block could not broadcast.
        arguments += ["--unlocked", "--legacy"]
        if not invocation.account:
            arguments += ["--sender", ANVIL_SENDER]
    if invocation.account:
        arguments += ["--account", invocation.account]

    if invocation.broadcast:
        arguments.append("--broadcast")
        # Neither applies locally: there is no explorer to verify against, and no reason to pace
        # transactions for a node that mines them instantly. The explorer's verification queue can hold a contract for
        # minutes, so forge asks after each VERIFY_DELAY_SECONDS, VERIFY_RETRIES times, before it gives up on it.
        if not invocation.local:
            arguments += ["--slow", "--verify", "--retries", str(VERIFY_RETRIES), "--delay", str(VERIFY_DELAY_SECONDS)]

    if invocation.resume:
        arguments.append("--resume")

    arguments.append("--ffi")
    return arguments


def forge_command(invocation: Invocation) -> list[str]:
    """The complete forge command line.

    With a `--` pass-through the caller owns the entry point and the default signature is not added —
    two --sig flags would leave forge running whichever it saw last."""
    command = ["forge", "script", str(invocation.script_path), "--tc", invocation.script_name]
    if invocation.passthrough:
        command += list(invocation.passthrough)
    else:
        command += ["--sig", "run(string)", invocation.salt]
    return command + forge_arguments(invocation)


def safe_batch_description(invocation: Invocation) -> str:
    """The description recorded against a Safe batch, truncated to what Safe accepts."""
    description = invocation.message or f"{invocation.script_name} --salt {invocation.salt}"
    if len(description) > MAX_DESCRIPTION:
        description = description[: MAX_DESCRIPTION - 3] + "..."
    return description


def tree_refusal(invocation: Invocation, status: str) -> str | None:
    """Why the run is refused, or None: a broadcast to a live network from a tree whose `git status --porcelain
    --ignore-submodules=none` is `status`, when that lists any change, a submodule's included."""
    if not invocation.broadcast or invocation.local or not status.strip():
        return None
    return (
        f"❌ a broadcast to {invocation.network} is refused: the tree has uncommitted changes, so no commit holds"
        f" the code it would deploy:\n{status.rstrip()}"
    )


def source_commit(status: str, head: str) -> str:
    """The commit the run deploys from: `head` when `status`, the tree's `git status --porcelain
    --ignore-submodules=none`, lists no change, and "" when it lists one, as no commit then holds the code."""
    return head if not status.strip() else ""


def solidity_environment(invocation: Invocation, state_dir: Path, now: datetime, commit: str) -> dict[str, str]:
    """The environment the Solidity script reads.

    It reads state from one file and writes it to a `.pending` sibling, so that forge's simulation
    pass cannot pollute the file the broadcast pass reads — see `promote_or_discard`. It saves its
    batches in `batch.pending`, beside the batch folder they move into when the run succeeds. `commit` is
    the commit the run deploys from, "" where none holds its code."""
    return {
        "NETWORK": invocation.network,
        "DEPLOY_SOURCE_COMMIT": commit,
        "DEPLOY_STATE_DIR": str(state_dir),
        "DEPLOY_STATE_FILE_READ": str(state_dir / f"{invocation.salt}.state.json"),
        "DEPLOY_STATE_FILE_WRITE": str(state_dir / f"{invocation.salt}.state.json.pending"),
        "SAFE_BATCH_DIR": str(state_dir / "batch.pending"),
        "SAFE_BATCH_NAME": invocation.script_name,
        "SAFE_BATCH_TIMESTAMP": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "SAFE_BATCH_DESCRIPTION": safe_batch_description(invocation),
    }


def script_gas_limit(config: dict[str, Any]) -> int:
    """The gas the script runs with, from forge's configuration `config`: forge's `gas_limit`, plus the gas the EVM
    charges for memory up to forge's `memory_limit`, 3 a word plus the square of the words over 512. Memory alone never
    runs the script out of gas: forge's memory limit stops it first. Its computation keeps forge's budget."""
    words = config["memory_limit"] // 32
    return config["gas_limit"] + 3 * words + words * words // 512


def promote_or_discard(pending: Path, final: Path, broadcast: bool) -> str | None:
    """Settle the pending state file a successful run left behind, and say what was done.

    Only a broadcast run produces state worth keeping: a dry run's addresses were never deployed, so
    keeping them would leave a state file describing a chain that does not exist. Returns None when
    there was no pending file."""
    if not pending.is_file():
        return None
    if not broadcast:
        pending.unlink()
        return "removed .pending (dry run)"
    pending.replace(final)
    return f"promoted .pending -> {final}"


def this_runs_record(folder: Path, since_ms: int) -> tuple[Path, dict[str, Any]] | None:
    """forge's record in `folder` of a run started at `since_ms`, and where it is: None when no record there is from
    that run. After a broadcast forge writes `<function>-latest.json`, holding each transaction it sent, each library
    it linked (`<path>:<Name>:<address>`), and the time it was written, in milliseconds."""
    records = [
        path for path in sorted(folder.glob("*-latest.json")) if json.loads(path.read_text())["timestamp"] >= since_ms
    ]
    if not records:
        return None
    if len(records) > 1:
        sys.exit(f"❌ forge wrote more than one record since the run started: {', '.join(map(str, records))}")
    return records[0], json.loads(records[0].read_text())


def _cast(arguments: list[str], failure: str) -> str:
    """What `cast <arguments>` printed. A cast that fails stops the run, with `failure` and cast's own error."""
    done = subprocess.run(["cast", *arguments], capture_output=True, text=True, check=False)
    if done.returncode != 0:
        sys.exit(f"❌ {failure}: {done.stderr.strip() or f'cast exited {done.returncode}'}")
    return done.stdout.strip()


def _git(arguments: list[str]) -> str:
    """What `git <arguments>` printed, run in the project's root. A git that fails stops the run, with git's own
    error."""
    done = subprocess.run(["git", *arguments], capture_output=True, text=True, check=False)
    if done.returncode != 0:
        sys.exit(f"❌ git {' '.join(arguments)} failed: {done.stderr.strip() or f'git exited {done.returncode}'}")
    return done.stdout


def _banner(lines: list[str]) -> None:
    rule = "=" * 54
    print(rule, file=sys.stderr)
    for line in lines:
        print(line, file=sys.stderr)
    print(rule, file=sys.stderr)


def main(argv: list[str]) -> list[Path]:
    """Run the script `argv` names, and return the batch files the run saved, in the order saved, by their path from
    here. A run that fails stops the process."""
    if not Path("foundry.toml").is_file():
        sys.exit("❌ Run from project root")

    invocation = parse_arguments(argv)
    if not invocation.script_path.is_file():
        sys.exit(f"❌ Script not found: {invocation.script_path}")

    status = _git(["status", "--porcelain", "--ignore-submodules=none"])
    refusal = tree_refusal(invocation, status)
    if refusal is not None:
        sys.exit(refusal)
    commit = source_commit(status, _git(["rev-parse", "HEAD"]).strip())

    now = datetime.now(timezone.utc)
    state_dir = deploy_state_dir(invocation, Path.cwd(), now)

    chain_id = _cast(["chain-id", "--rpc-url", invocation.rpc_url], f"RPC failed: {invocation.rpc_url}")

    if invocation.local:
        refusal = anvil_fork.local_state_refusal(state_dir, Path.cwd() / "deployments" / invocation.network)
        if refusal is not None:
            sys.exit(refusal)
        anvil_fork.stamp_blocks_apart("local")
        print(f"  Local node: each new block is stamped {anvil_fork.BLOCK_SECONDS} s after the last", file=sys.stderr)
        # BaoFactory's owner pays for what is sent as it on the node: the operator grant below, and any
        # batch it signs. It is the owner the node's factory answers. It is funded by a transfer from the
        # node's first account, a transaction in a block of its own: a cheat such as anvil_setBalance
        # rewrites the state of the latest block, which can be the block a batch was executed in.
        owner = _cast(
            ["call", BAO_FACTORY, "owner()(address)", "--rpc-url", "local"],
            f"BaoFactory {BAO_FACTORY} did not answer owner() on the local node",
        )
        _cast(
            [
                "send",
                "--legacy",
                "--unlocked",
                "--from",
                ANVIL_SENDER,
                "--value",
                LOCAL_OWNER_FUNDING_WEI,
                "--rpc-url",
                "local",
                owner,
            ],
            f"the transfer to {owner} from {ANVIL_SENDER} was refused",
        )
        balance = _cast(["balance", owner, "--ether", "--rpc-url", "local"], f"the balance of {owner} was not read")
        print(f"  Local node: the factory owner {owner} holds {balance} ETH", file=sys.stderr)
        if not invocation.account:
            # BaoFactory deploys only for its owner or an operator, and only its owner can set an
            # operator: the node sends as the owner with no key. FactoryDeployer refuses a run with less
            # than OPERATOR_ALLOWANCE_MARGIN of its allowance left.
            _cast(
                [
                    "send",
                    "--legacy",
                    "--unlocked",
                    "--from",
                    owner,
                    "--rpc-url",
                    "local",
                    BAO_FACTORY,
                    "setOperator(address,uint256)",
                    ANVIL_SENDER,
                    str(LOCAL_OPERATOR_SECONDS),
                ],
                f"the operator grant to {ANVIL_SENDER} was refused",
            )
            print(f"  Local node: the sender {ANVIL_SENDER} is a BaoFactory operator for a year", file=sys.stderr)

    command = forge_command(invocation)
    config = forge_config(Path.cwd())
    gas = script_gas_limit(config)
    _banner(
        [
            f"  RUN SCRIPT: {invocation.script_name}",
            f"  Salt:       {invocation.salt}",
            f"  Network:    {invocation.network} ({invocation.rpc_url}, chainId: {chain_id})",
            f"  Broadcast:  {invocation.broadcast}",
            f"  Local:      {invocation.local}",
            f"  Commit:     {commit or 'none: the tree has uncommitted changes'}",
        ]
        + ([f"  Account:    {invocation.account}"] if invocation.account else [])
        + [
            f"  Gas:        {gas}: forge's {config['gas_limit']}, and memory to its limit, "
            f"{config['memory_limit']} bytes",
            f"  forge args: {' '.join(command[5:])}",
        ]
    )

    environment = solidity_environment(invocation, state_dir, now, commit)
    pending = Path(environment["DEPLOY_STATE_FILE_WRITE"])
    final = Path(environment["DEPLOY_STATE_FILE_READ"])
    if pending.is_file():
        print("  State:      cleaning up stale .pending from prior run", file=sys.stderr)
        pending.unlink()
    pending_batches = Path(environment["SAFE_BATCH_DIR"])
    if pending_batches.is_dir():
        print(f"  Batches:    cleaning up stale {pending_batches.name} from prior run", file=sys.stderr)
        shutil.rmtree(pending_batches)

    started = time.monotonic()
    # forge stamps its record of the run with the wall-clock time it wrote it
    since_ms = int(time.time() * 1000)
    completed = subprocess.run(command, env={**os.environ, **environment, "FOUNDRY_GAS_LIMIT": str(gas)})

    # forge's record of a broadcast, and where it is: the transactions it sent, and the receipt it holds of each mined;
    # no transaction, in the folder forge records in, where forge recorded none of this run. A run whose every
    # transaction is mined with success has deployed, though forge fails after, as when verifying on the explorer fails.
    folder = Path(config["broadcast"]) / invocation.script_path.name / chain_id
    found = this_runs_record(folder, since_ms) if invocation.broadcast else None
    no_record: dict[str, Any] = {"transactions": [], "receipts": []}
    where, record = found if found is not None else (folder, no_record)
    statuses = {receipt["transactionHash"]: receipt["status"] for receipt in record["receipts"]}
    mined = bool(record["transactions"]) and all(
        statuses.get(transaction.get("hash")) == "0x1" for transaction in record["transactions"]
    )
    if completed.returncode != 0 and not mined:
        if pending.is_file():
            print(f"  State:      .pending left for debugging at {pending}", file=sys.stderr)
        if pending_batches.is_dir():
            print(f"  Batches:    left for debugging in {pending_batches}", file=sys.stderr)
        _banner(["  FAILED"])
        sys.exit(1)
    if completed.returncode != 0:
        print(
            f"  forge exited {completed.returncode} once every transaction it sent was mined ({where}): the run"
            " deployed, so its state and batches are kept",
            file=sys.stderr,
        )

    settled = promote_or_discard(pending, final, invocation.broadcast)
    if settled:
        print(f"  State:      {settled}", file=sys.stderr)

    # The batches the run saved, moved into the batch folder, each keeping the time it was saved at
    batch_folder = state_dir / "batch"
    if pending_batches.is_dir():
        batch_folder.mkdir(parents=True, exist_ok=True)
        for batch in pending_batches.iterdir():
            batch.replace(batch_folder / batch.name)
        pending_batches.rmdir()

    elapsed = int(time.monotonic() - started)
    outcome = f"DEPLOYED, then forge exited {completed.returncode}: see above" if completed.returncode else "COMPLETE"
    _banner([f"  {outcome}", f"  Elapsed:    {elapsed // 60}m {elapsed % 60}s"])

    # The transactions this run sent, for a person to look at (`cast receipt`).
    if invocation.broadcast:
        sent: list[str] = []
        for number, transaction in enumerate(record["transactions"], start=1):
            if transaction.get("hash") is None:
                sys.exit(f"❌ forge's record {where} names transaction {number} with no hash")
            sent.append(transaction["hash"])
        if sent:
            print(f"\n  Deploy transactions: {','.join(sent)}", file=sys.stderr)
        else:
            print(
                f"\n  Deploy transactions: none: forge recorded no transaction of this run in {folder}", file=sys.stderr
            )

    # After a live broadcast that deployed, what the explorer holds verified, forge's `--verify` having submitted each
    # contract: the report beside the state file, updated where it does not show a contract verified
    reported = True
    if invocation.broadcast and not invocation.local:
        root = Path.cwd()
        fetch = etherscan_report.fetch_for(root, invocation.network)
        try:
            report = etherscan_report.write(
                root, invocation.network, invocation.salt, False, fetch, datetime.now(timezone.utc)
            )
            print(f"\n  Verification report: {report}", file=sys.stderr)
        except (etherscan_report.ReportRefused, state_findings.EtherscanRefused) as refused:
            print(f"\n  ❌ the verification report is not written: {refused}", file=sys.stderr)
            reported = False

    # The batches this run saved, each named <script>_<this run's timestamp>_<suffix>.json, in the
    # order the run wrote them. A dry run's can call contracts that were never deployed: they are
    # listed to be read, and no one is told to execute them.
    pattern = f"{invocation.script_name}_{environment['SAFE_BATCH_TIMESTAMP']}_*.json"
    saved = sorted(batch_folder.glob(pattern), key=lambda path: path.stat().st_mtime_ns)
    files = [str(path.relative_to(Path.cwd())) for path in saved]
    if files and not invocation.broadcast:
        print("\n  Saved by a dry run, for review: nothing was deployed", file=sys.stderr)
        print("\n".join(f"    {file}" for file in files), file=sys.stderr)
    if files and invocation.broadcast and invocation.local:
        print("\n  Next, on the node, as each batch's signer, in this order:", file=sys.stderr)
        for file in files:
            print(
                f"    {bao_base_run.typed(['run-batch', file, '--network', invocation.network, '--local'])}",
                file=sys.stderr,
            )
    if files and invocation.broadcast and not invocation.local:
        print("\n  Next, for the signers to execute in the Safe app, in this order:", file=sys.stderr)
        print("\n".join(f"    {file}" for file in files), file=sys.stderr)
    if completed.returncode != 0 or not reported:
        sys.exit(1)
    return [Path(file) for file in files]


@log.entry_point
def run_command_line() -> None:
    """`run run-script`: the script the command line's arguments name. A run that fails stops the process."""
    main(sys.argv[1:])
