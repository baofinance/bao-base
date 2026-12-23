"""Tests for bao-run-batch: Safe batch files executed on the local node as their signer would, each batch mined into
one block and applied whole or not at all, as a Safe transaction is.

The pure parts (`read_batch`, `send_command`, `block_problem`) are asserted as values. The entry runs against a stub
`cast` on PATH, `run_batch_node.py`, which keeps a small node in a file: a test reads the node run-batch leaves behind,
the commands it sent, and what it printed.
"""

import itertools
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from bao_base import BAO_BASE, anvil_fork, run_batch

RUN_BATCH = Path(sys.executable).parent / "bao-run-batch"
NODE_STUB = Path(__file__).resolve().parent / "run_batch_node.py"

# The owner every target answers, and its count of mined transactions on the node.
OWNER = "0x000000000000000000000000000000000000dead"
FIRST_NONCE = 7
REVERT_REASON = "execution reverted: NotEnoughBalance"
FOREIGN = "0x" + "f" * 64


def target(index: int) -> str:
    """The target of call `index`."""
    return f"0x{index:040x}"


def batch_file(folder: Path, name: str, targets: range) -> Path:
    """A batch file in Safe's Transaction Builder format, as Deployer saves one: a call to each of `targets`."""
    file = folder / f"{name}.json"
    transactions = [{"to": target(i), "value": "0", "data": f"0x{i:08x}"} for i in targets]
    meta = {"name": "harbor_v1", "description": f"batch {name}"}
    file.write_text(json.dumps({"version": "1.0", "chainId": "1", "meta": meta, "transactions": transactions}))
    return file


def node_environment(tmp_path: Path, **node: object) -> dict[str, str]:
    """A node at block 100 on chain 1 whose fields `node` overrides, kept in `tmp_path`/node.json by the stub `cast`,
    which logs each command it is handed to `tmp_path`/cast.log: the environment variables that put the stub first on
    PATH and name its files."""
    state = {
        "chain_id": "1",
        "block": 100,
        "blocks": {},
        "transactions": {},
        "receipts": {},
        "nonces": {OWNER: FIRST_NONCE},
        "pending": [],
        "automine": True,
        "interval": None,
        "block_capacity": 1000,
        "foreign": None,
        "refused": [],
        "failing": [],
        "ownerless": [],
        "owner": OWNER,
        "snapshots": {},
        "next_snapshot": 0,
        "block_seconds": None,
        **node,
    }
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    cast = stubs / "cast"
    cast.write_text(f"#!{sys.executable}\n{NODE_STUB.read_text()}")
    cast.chmod(0o755)
    node_file = tmp_path / "node.json"
    node_file.write_text(json.dumps(state))
    return {
        "PATH": f"{stubs}{os.pathsep}{os.environ['PATH']}",
        "STUB_NODE": str(node_file),
        "STUB_LOG": str(tmp_path / "cast.log"),
    }


def run(
    tmp_path: Path,
    files: list[Path],
    *arguments: str,
    network: str | None = "mainnet",
    local: bool = True,
    **node: object,
) -> tuple[subprocess.CompletedProcess, dict, list[list[str]]]:
    """Run bao-run-batch on `files`, for `network` and with `--local` unless they say otherwise, against the node of
    `node_environment`, and return what it did, the node after it, and each command the stub was handed (without its
    `--rpc-url local`)."""
    environment = node_environment(tmp_path, **node)
    node_file, log = Path(environment["STUB_NODE"]), Path(environment["STUB_LOG"])
    where = (["--network", network] if network is not None else []) + (["--local"] if local else [])
    done = subprocess.run(
        [str(RUN_BATCH), *map(str, files), *where, *arguments],
        cwd=tmp_path,
        env={**os.environ, **environment},
        capture_output=True,
        text=True,
        check=False,
    )
    commands = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    for command in commands:
        assert command[-2:] == ["--rpc-url", "local"], command
    return done, json.loads(node_file.read_text()), [command[:-2] for command in commands]


def mined(node: dict, block: int) -> list[tuple[str, str, int]]:
    """Each transaction of `block`: its sender, its target and its nonce."""
    transactions = [node["transactions"][transaction] for transaction in node["blocks"].get(str(block), [])]
    return [(transaction["from"], transaction["to"], transaction["nonce"]) for transaction in transactions]


def sent(commands: list[list[str]]) -> list[str]:
    """The target of each `cast send`, in the order sent."""
    return [command[1] for command in commands if command[0] == "send"]


def _error(stderr: str) -> list[str]:
    """The lines of the one error record `stderr` holds, without their indentation."""
    lines = stderr.splitlines()
    starts = [index for index, line in enumerate(lines) if line.startswith("ERROR ")]
    assert len(starts) == 1, stderr
    return [line[6:] for line in itertools.takewhile(lambda line: line.startswith(" " * 6), lines[starts[0] + 1 :])]


# ── The pure parts ────────────────────────────────────────────────────────────────────────────────


def test_a_batch_file_reads_as_its_calls_in_order(tmp_path):
    batch = run_batch.read_batch(batch_file(tmp_path, "a", range(1, 4)), None)

    assert (batch.description, batch.salt) == ("batch a", "harbor_v1")
    assert batch.calls == tuple(run_batch.Call(to=target(i), data=f"0x{i:08x}", value="0") for i in range(1, 4))


def test_a_call_is_sent_as_the_signer_at_its_nonce_without_waiting():
    # --async returns once the node holds the transaction, so the next call is sent before this one is mined. cast
    # counts only mined transactions for a nonce, so each call is given its own. A legacy transaction needs no fee
    # estimate, which a fork of an old block cannot answer.
    command = run_batch.send_command(run_batch.Call(to=target(1), data="0x01", value="0"), OWNER, 9)

    assert command == [
        "cast", "send", target(1), "0x01", "--value", "0", "--from", OWNER, "--unlocked", "--legacy",
        "--nonce", "9", "--async", "--rpc-url", "local",
    ]  # fmt: skip


def test_a_block_is_the_batch_only_when_it_holds_exactly_its_calls_in_order():
    calls = ["0xa", "0xb", "0xc"]

    assert run_batch.block_problem(calls, calls) is None
    assert run_batch.block_problem(["0xa", "0xb"], calls) == "holds 2 of the batch's 3 calls"
    assert run_batch.block_problem(["0xf", "0xa", "0xb", "0xc"], calls) == "holds transactions not in the batch: 0xf"
    assert run_batch.block_problem(["0xb", "0xa", "0xc"], calls) == "holds the batch's calls in another order"


# ── A batch, executed ─────────────────────────────────────────────────────────────────────────────


def test_each_batch_is_mined_into_one_block_with_its_calls_in_order(tmp_path):
    # One call and three: every call in block 101, in the file's order, sent by owner() of the first call's target, at
    # the nonces counted on from its own.
    for count in (1, 3):
        case = tmp_path / str(count)
        case.mkdir()
        done, node, _ = run(case, [batch_file(case, "a", range(1, count + 1))])

        assert done.returncode == 0, done.stderr
        assert node["block"] == 101, count
        assert mined(node, 101) == [(OWNER, target(i), FIRST_NONCE + i - 1) for i in range(1, count + 1)]
        calls = "1 call" if count == 1 else f"{count} calls"
        assert f"INFO  COMPLETE: block 101 holds the batch's {calls}" in done.stderr.splitlines(), done.stderr


def test_a_completed_batch_prints_its_transactions_and_its_check(tmp_path):
    # The transactions of its block, in the order sent, and the verify-batch command that checks the batch at that
    # block, run through bao-base's runner by its path from the working directory. One call and three.
    for count in (1, 3):
        case = tmp_path / str(count)
        case.mkdir()
        file = batch_file(case, "a", range(1, count + 1))
        done, node, _ = run(case, [file])

        assert done.returncode == 0, done.stderr
        assert len(node["blocks"]["101"]) == count
        lines = done.stderr.splitlines()
        assert f"      Transactions: {','.join(node['blocks']['101'])}" in lines, done.stderr
        runner = os.path.relpath(BAO_BASE / "run", case)
        check = f"verify-batch {file} --salt harbor_v1 --network mainnet --local --block 101"
        assert f"      Its check:    {runner} {check}" in lines, lines


def test_the_node_stamps_blocks_apart_before_the_batch_is_sent(tmp_path):
    # The batch's block is then stamped by the node's blocks, not by the wall clock since the deploy: a price feed the
    # fork holds, which nothing updates on the node, goes stale only after its heartbeat's worth of blocks.
    done, node, commands = run(tmp_path, [batch_file(tmp_path, "a", range(1, 3))])

    assert done.returncode == 0, done.stderr
    assert node["block_seconds"] == anvil_fork.BLOCK_SECONDS
    paced = commands.index(["rpc", "anvil_setBlockTimestampInterval", str(anvil_fork.BLOCK_SECONDS)])
    assert paced < next(index for index, command in enumerate(commands) if command[0] == "send"), commands


def test_execute_returns_the_block_the_batch_landed_in(tmp_path, monkeypatch):
    # What a command that checks the batch at its block is handed; nothing when nothing of the batch is applied.
    monkeypatch.chdir(tmp_path)
    for name, node, landed in (("whole", {}, 101), ("refused", {"failing": [target(2)]}, None)):
        case = tmp_path / name
        case.mkdir()
        for variable, value in node_environment(case, **node).items():
            monkeypatch.setenv(variable, value)

        assert run_batch.execute(batch_file(case, "a", range(1, 3)), "mainnet", None) == landed, name


def test_a_failed_batch_prints_no_transactions(tmp_path):
    # Nothing of it is applied, so there is nothing for a check to read.
    done, _, _ = run(tmp_path, [batch_file(tmp_path, "a", range(1, 3))], failing=[target(2)])

    assert done.returncode == 1
    assert "Transactions:" not in done.stderr, done.stderr
    assert "Its check:" not in done.stderr, done.stderr


def test_two_files_are_refused(tmp_path):
    # One batch, one block, one check: a second file is an argument run-batch does not take, and nothing is sent.
    second = batch_file(tmp_path, "b", range(3, 4))
    done, node, commands = run(tmp_path, [batch_file(tmp_path, "a", range(1, 3)), second])

    assert done.returncode == 2
    assert f"run-batch: error: unrecognized arguments: {second}" in done.stderr.splitlines(), done.stderr
    assert commands == []
    assert node["block"] == 100


def test_a_file_that_is_not_there_or_holds_no_call_is_refused(tmp_path):
    missing = tmp_path / "missing.json"
    empty = batch_file(tmp_path, "empty", range(0))
    for case, (file, refusal) in enumerate(
        ((missing, f"      {missing}: no such file"), (empty, f"      {empty} holds no calls"))
    ):
        folder = tmp_path / str(case)
        folder.mkdir()
        done, node, commands = run(folder, [file])

        assert done.returncode == 1, file
        assert refusal in done.stderr.splitlines(), done.stderr
        assert commands == [], file
        assert node["block"] == 100, file


def test_without_local_nothing_is_sent_and_the_safe_app_is_named(tmp_path):
    # On a network the Safe's signers execute a batch: run-batch reads the file and touches no node.
    file = batch_file(tmp_path, "a", range(1, 3))
    done, node, commands = run(tmp_path, [file], local=False)

    assert done.returncode == 1
    assert (
        f"      on mainnet the Safe's signers execute the batch, from {file} loaded in the Safe app; --local executes "
        "it on the local node"
    ) in done.stderr.splitlines(), done.stderr
    assert commands == []
    assert node["block"] == 100


def test_a_batch_for_another_chain_than_the_nodes_is_refused(tmp_path):
    file = batch_file(tmp_path, "a", range(1, 3))
    done, node, commands = run(tmp_path, [file], chain_id="8453")

    assert done.returncode == 1
    assert f"      {file} is for chain 1, and the local node is chain 8453" in done.stderr.splitlines(), done.stderr
    assert commands == [["chain-id"]]
    assert node["block"] == 100


# A batch on a node its state folder does not describe is not sent: the folder records a contract the node holds no
# code at, so the batch it saved can call addresses the node holds nothing at, and such a call succeeds doing nothing.
def test_a_batch_on_a_node_its_state_folder_does_not_describe_is_not_sent(tmp_path):
    emptier = "0x0Dab60d41dB6F37e99f3e1c03a64EE0b76c0AF0C"
    for folder, proxies in (
        (tmp_path / "deployments" / "mainnet", {}),
        (tmp_path / "deployments" / "local" / "mainnet", {"SILVER::emptier": {"address": emptier}}),
    ):
        folder.mkdir(parents=True)
        (folder / "harbor_v1.state.json").write_text(json.dumps({"proxies": proxies}))
    file = batch_file(tmp_path, "a", range(1, 3))

    done, node, commands = run(tmp_path, [file])

    assert done.returncode == 1
    lines = done.stderr.splitlines()
    assert f"        harbor_v1.state.json: the proxy SILVER::emptier at {emptier}" in lines, done.stderr
    assert commands == [["chain-id"], ["code", emptier]]
    assert node["block"] == 100


# --salt is a check of the salt the file names in meta.name: the salt it names is taken, and another is refused, naming
# both, before anything is sent.
def test_a_salt_the_file_does_not_name_is_refused_before_anything_is_sent(tmp_path):
    taken, refused = tmp_path / "taken", tmp_path / "refused"
    taken.mkdir()
    refused.mkdir()
    done, _, _ = run(taken, [batch_file(taken, "a", range(1, 2))], "--salt", "harbor_v1")
    assert done.returncode == 0, done.stderr

    file = batch_file(refused, "a", range(1, 2))
    done, node, commands = run(refused, [file], "--salt", "harbor_v2")
    assert done.returncode == 1
    assert _error(done.stderr) == [f"{file} names the salt harbor_v1 in meta.name; --salt gives harbor_v2"]
    assert commands == []
    assert node["block"] == 100


def test_without_a_network_nothing_runs(tmp_path):
    done, _, commands = run(tmp_path, [batch_file(tmp_path, "a", range(1, 2))], network=None)

    assert done.returncode == 2
    assert "run-batch: error: the following arguments are required: --network" in done.stderr, done.stderr
    assert commands == []


def test_a_call_refused_at_its_estimate_leaves_nothing_of_the_batch_applied(tmp_path):
    # The batch's second call is refused at its estimate. Its first call, sent and pending, is dropped, and the node
    # goes back to the block before the batch, as a Safe transaction that reverts leaves nothing.
    done, node, commands = run(tmp_path, [batch_file(tmp_path, "b", range(2, 5))], refused=[target(3)])

    assert done.returncode == 1
    assert (node["block"], node["blocks"], node["pending"]) == (100, {}, [])
    assert node["nonces"][OWNER] == FIRST_NONCE
    assert sent(commands) == [target(2), target(3)]
    assert _error(done.stderr) == [
        f"call 2 of 3, to {target(3)}, was refused: Error: Failed to estimate gas: server returned an error "
        f"response: error code 3: {REVERT_REASON}",
        "Nothing of the batch is applied: the node is back at block 100.",
    ]


def test_a_call_that_fails_in_the_block_leaves_nothing_of_the_batch_applied(tmp_path):
    done, node, _ = run(tmp_path, [batch_file(tmp_path, "b", range(2, 5))], failing=[target(3)])

    assert done.returncode == 1
    assert node["block"] == 100
    assert "101" not in node["blocks"]
    assert node["nonces"][OWNER] == FIRST_NONCE
    assert _error(done.stderr) == [
        f"call 2 of 3, to {target(3)}, failed in block 101",
        "Nothing of the batch is applied: the node is back at block 100.",
    ]


def test_a_block_that_does_not_hold_exactly_the_batch_leaves_nothing_applied(tmp_path):
    # A block's gas holds only some of the calls, the rest left pending; or someone else's transaction is in it.
    # Each case is the node's settings, of mixed types, and the problem reported.
    cases: list[tuple[dict[str, Any], str]] = [
        ({"block_capacity": 2}, "block 101 holds 2 of the batch's 3 calls"),
        ({"foreign": FOREIGN}, f"block 101 holds transactions not in the batch: {FOREIGN}"),
    ]
    for case, (setting, problem) in enumerate(cases):
        folder = tmp_path / str(case)
        folder.mkdir()
        done, node, _ = run(folder, [batch_file(folder, "a", range(1, 4))], **setting)

        assert done.returncode == 1, setting
        assert (node["block"], node["blocks"], node["pending"]) == (100, {}, []), setting
        assert _error(done.stderr)[0] == problem, done.stderr


def test_the_mining_mode_is_restored_whatever_happens(tmp_path):
    # On a node that mines each transaction at once, and on one that mines when told to: after a batch completed, one
    # refused, and one that failed in its block. Each batch is mined as one block, so automatic mining is off for it.
    outcomes = {"completed": {}, "refused": {"refused": [target(2)]}, "failed": {"failing": [target(2)]}}
    for automine in (True, False):
        for outcome, setting in outcomes.items():
            folder = tmp_path / f"{automine}-{outcome}"
            folder.mkdir()
            done, node, commands = run(folder, [batch_file(folder, "a", range(1, 3))], automine=automine, **setting)

            assert node["automine"] is automine, (automine, outcome, done.stderr)
            assert ["rpc", "evm_setAutomine", "false"] in commands, (automine, outcome)


def test_a_node_that_mines_on_a_timer_is_refused(tmp_path):
    done, node, commands = run(tmp_path, [batch_file(tmp_path, "a", range(1, 2))], automine=False, interval=3)

    assert done.returncode == 1
    assert _error(done.stderr) == [
        "the local node mines a block every 3 seconds (anvil_getIntervalMining): a batch is mined into one block only "
        "on a node that mines when told to"
    ]
    assert sent(commands) == []
    assert node["automine"] is False
    assert [command for command in commands if command[:2] == ["rpc", "evm_setAutomine"]] == []


def test_from_names_the_signer(tmp_path):
    signer = "0x00000000000000000000000000000000000000aa"
    done, node, commands = run(tmp_path, [batch_file(tmp_path, "a", range(1, 2))], "--from", signer, nonces={signer: 3})

    assert done.returncode == 0, done.stderr
    assert mined(node, 101) == [(signer, target(1), 3)]
    assert [command for command in commands if command[0] == "call"] == []


def test_a_first_target_without_an_owner_is_refused(tmp_path):
    file = batch_file(tmp_path, "a", range(1, 3))
    done, node, commands = run(tmp_path, [file], ownerless=[target(1)])

    assert done.returncode == 1
    assert _error(done.stderr) == [
        f"{target(1)}, the first call's target in {file}, did not answer owner(): Error: could not decode output; "
        "did you specify the wrong function return data type?",
        "--from <address> names the batch's signer",
    ]
    assert sent(commands) == []
    assert node["automine"] is True


def test_without_a_file_nothing_runs(tmp_path):
    done, _, commands = run(tmp_path, [])

    assert done.returncode == 2
    assert "run-batch: error: the following arguments are required: file" in done.stderr, done.stderr
    assert commands == []
