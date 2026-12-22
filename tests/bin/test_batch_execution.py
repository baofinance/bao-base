"""Tests for batch_execution: a Safe batch's execution found in the block it ran in, and its token transfers.

The Safe's form is asserted on a measured execution: transaction 0xd8e34b0a…1a56 in mainnet block 26,427,184, which
executed the 29 calls of `fixtures/safe-execution/Upgrade_MarketsToV3_mainnet_2026-11-12T19:51:49Z_BTC::stETH@
harbor_multisig.json` through MultiSendCallOnly 1.4.1. Its input is `fixtures/safe-execution/execution-input.hex`.
Every other input is encoded here, as `execTransaction` encodes its arguments.
"""

import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from bao_base import batch_execution, log

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "safe-execution"
BATCH_FILE = FIXTURES / "Upgrade_MarketsToV3_mainnet_2026-11-12T19:51:49Z_BTC::stETH@harbor_multisig.json"
MEASURED_INPUT = (FIXTURES / "execution-input.hex").read_text().strip()
MULTI_SEND_CALL_ONLY = "0x9641d764fc13c8b624c04430c7356c1c7c8102e2"
TARGET = "0x" + "11" * 20
OTHER = "0x" + "22" * 20
SENDER = "0x" + "aa" * 20


def _word(value: int) -> bytes:
    return value.to_bytes(32, "big")


def _exec_transaction(to: str, value: int, data: bytes, operation: int) -> str:
    """An `execTransaction` input: to, value, data, operation, then no gas refund and one empty signature."""
    padded = data + b"\0" * (-len(data) % 32)
    head = [
        bytes(12) + bytes.fromhex(to[2:]),
        _word(value),
        _word(10 * 32),  # data's offset
        _word(operation),
        _word(0),
        _word(0),
        _word(0),
        bytes(32),
        bytes(32),
        _word(10 * 32 + 32 + len(padded)),  # signatures' offset
    ]
    body = _word(len(data)) + padded + _word(0)
    return "0x6a761202" + b"".join(head).hex() + body.hex()


def _multi_send(calls: list[tuple[int, str, int, bytes]]) -> bytes:
    """`multiSend(bytes)` data packing `calls`, each an operation, target, value and data."""
    packed = b"".join(
        bytes([operation]) + bytes.fromhex(to[2:]) + _word(value) + _word(len(data)) + data
        for operation, to, value, data in calls
    )
    padded = packed + b"\0" * (-len(packed) % 32)
    return bytes.fromhex("8d80ff0a") + _word(32) + _word(len(packed)) + padded


def _transaction(hash_: str, sender: str, to: str, value: int, data: str) -> dict:
    return {"hash": hash_, "from": sender, "to": to, "value": hex(value), "input": data}


# ── the batch file's name ─────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "name, script",
    [
        ("EmptyMarkets_SILVER_mainnet_2026-11-26T16:23:07Z_SILVER@harbor_multisig.json", "EmptyMarkets_SILVER_mainnet"),
        (
            "Upgrade_MarketsToV3_mainnet_2026-11-12T19:51:49Z_BTC::stETH@harbor_multisig.json",
            "Upgrade_MarketsToV3_mainnet",
        ),
        ("Deploy_Minter_v2_mainnet_2026-03-24T16:44:50Z_harbor_multisig.json", "Deploy_Minter_v2_mainnet"),
        ("UpdateVolatility_OGPlus_2026-01-15T21:56:04Z.json", "UpdateVolatility_OGPlus"),
    ],
)
def test_the_script_is_what_the_file_name_holds_before_the_runs_time(name, script):
    assert batch_execution.script_of(Path("deployments/mainnet/batch") / name) == script


@pytest.mark.parametrize("name", ["Deploy.json", "EmptyMarkets_SILVER_mainnet_SILVER.json", "notes.txt"])
def test_a_name_run_script_does_not_write_names_no_script(name):
    assert batch_execution.script_of(Path(name)) is None


# The time the run that saved a batch file started, in UTC, from the file's name; none for a name run-script does not
# write.
def test_saved_at_is_the_time_in_the_files_name():
    named = Path("EmptyMarkets_SILVER_mainnet_2026-11-26T16:23:07Z_SILVER@harbor_multisig.json")

    assert batch_execution.saved_at(named) == datetime(2026, 11, 26, 16, 23, 7, tzinfo=timezone.utc)
    assert batch_execution.saved_at(Path("Deploy.json")) is None


# The node's head is the number of its latest block, as the node answers eth_blockNumber through cast.
def test_head_is_the_nodes_latest_block_number(monkeypatch):
    asked = []

    def answer(command, **_):
        asked.append(command)
        return subprocess.CompletedProcess(command, 0, stdout='"0x65"\n', stderr="")

    monkeypatch.setattr(batch_execution.subprocess, "run", answer)

    assert batch_execution.head("local") == 101
    assert asked == [["cast", "rpc", "eth_blockNumber", "--rpc-url", "local"]]


# The signer's readings ask the node at the block given: owner() and a Safe's nonce() by eth_call, their selectors as
# `cast sig` gives them, the transaction count by eth_getTransactionCount.
def test_the_signers_readings_ask_the_node_at_the_block(monkeypatch):
    asked = []
    answers = iter(['"0x' + "00" * 12 + "99" * 20 + '"\n', '"0x9f"\n', '"0x' + "00" * 31 + '07"\n'])

    def answer(command, **_):
        asked.append(command)
        return subprocess.CompletedProcess(command, 0, stdout=next(answers), stderr="")

    monkeypatch.setattr(batch_execution.subprocess, "run", answer)

    assert batch_execution.owner("local", TARGET, 101) == "0x" + "99" * 20
    assert batch_execution.transaction_count("local", SENDER, 101) == 159
    assert batch_execution.safe_nonce("mainnet", SENDER, 101) == 7
    assert asked == [
        ["cast", "rpc", "eth_call", json.dumps({"to": TARGET, "data": "0x8da5cb5b"}), "0x65", "--rpc-url", "local"],
        ["cast", "rpc", "eth_getTransactionCount", SENDER, "0x65", "--rpc-url", "local"],
        ["cast", "rpc", "eth_call", json.dumps({"to": SENDER, "data": "0xaffed0e0"}), "0x65", "--rpc-url", "mainnet"],
    ]


# The first block after `low`, to `high`, at which a count that never falls passes the one given, found by bisection:
# with no block between the two, one, and many, wherever the count rises, reading no more blocks than bisection needs.
@pytest.mark.parametrize(
    "low, high, rise, reads",
    [(10, 11, 11, 0), (10, 12, 11, 1), (10, 12, 12, 1), (0, 1000, 1, 10), (0, 1000, 637, 10), (0, 1000, 1000, 10)],
)
def test_first_block_above_is_the_first_block_whose_count_passes(low, high, rise, reads):
    read = []

    def count(block):
        read.append(block)
        return 5 + (block >= rise)

    assert batch_execution.first_block_above(count, 5, low, high) == rise
    assert len(read) <= reads


# A chain of 41 blocks: the genesis stamped 0, then a block every 12 seconds, the head the last
STAMPS = [0, *(1_796_000_000 + 12 * number for number in range(1, 41))]


def _stamped_chain(monkeypatch):
    """A node holding the blocks `STAMPS` stamps, block n with STAMPS[n], its head the last; each block asked for is
    recorded in the list returned."""
    asked = []

    def answer(command, **_):
        if command[2] == "eth_blockNumber":
            stdout = json.dumps(hex(len(STAMPS) - 1))
        else:
            method, number, full = command[2:5]
            assert (method, full) == ("eth_getBlockByNumber", "false"), command
            block = int(number, 16)
            asked.append(block)
            stdout = json.dumps({"number": number, "timestamp": hex(STAMPS[block])})
        return subprocess.CompletedProcess(command, 0, stdout=stdout + "\n", stderr="")

    monkeypatch.setattr(batch_execution.subprocess, "run", answer)
    return asked


# The block a time stamps is found by bisection on the blocks' times, which rise with their numbers: the head, the block
# before it, and one far below it, reading no more blocks than bisection needs.
@pytest.mark.parametrize("block", [40, 39, 5])
def test_block_at_is_the_block_whose_timestamp_is_the_time(monkeypatch, block):
    asked = _stamped_chain(monkeypatch)

    assert batch_execution.block_at("local", STAMPS[block]) == block
    assert len(asked) <= 8


# A time no block is stamped with has no block: one between two blocks' times, and one after the head's.
def test_block_at_is_none_when_no_block_has_the_time(monkeypatch):
    _stamped_chain(monkeypatch)

    assert batch_execution.block_at("local", STAMPS[5] + 6) is None
    assert batch_execution.block_at("local", STAMPS[40] + 12) is None


# ── the Safe's form ───────────────────────────────────────────────────────────────────────────────


def test_the_measured_safe_execution_makes_exactly_its_batch_files_calls():
    calls = batch_execution.batch_calls(json.loads(BATCH_FILE.read_text()))

    assert len(calls) == 29
    assert batch_execution.safe_calls(MEASURED_INPUT) == calls


def test_multisend_unpacks_no_call_one_call_and_many_to_the_last_byte():
    assert batch_execution.unpack_multisend(b"") == []
    one = _multi_send([(0, TARGET, 5, b"\x12\x34")])[4 + 64 :][: 85 + 2]
    assert batch_execution.unpack_multisend(one) == [(0, TARGET, 5, "0x1234")]
    many = [(0, TARGET, 0, b"\x01"), (0, OTHER, 7, b""), (0, TARGET, 0, b"\x02\x03\x04")]
    packed = _multi_send(many)[4 + 64 :][: sum(85 + len(data) for *_, data in many)]
    assert batch_execution.unpack_multisend(packed) == [
        (0, TARGET, 0, "0x01"),
        (0, OTHER, 7, "0x"),
        (0, TARGET, 0, "0x020304"),
    ]


def test_packing_that_stops_inside_a_call_is_refused():
    packed = _multi_send([(0, TARGET, 0, b"\x01\x02")])[4 + 64 :][: 85 + 2]
    with pytest.raises(ValueError, match="the packed calls end 40 bytes into a call's 85-byte head"):
        batch_execution.unpack_multisend(packed[:40])
    with pytest.raises(ValueError, match="a call's data runs 1 bytes past the packed calls"):
        batch_execution.unpack_multisend(packed[:-1])


def test_a_batch_of_one_call_executed_directly_makes_that_call():
    made = batch_execution.safe_calls(_exec_transaction(TARGET, 3, b"\xab\xcd", 0))

    assert made == [(TARGET, 3, "0xabcd")]


def test_an_input_that_is_no_safe_execution_of_calls_makes_none():
    # another function; a delegatecall to anything but multiSend; MultiSend packing a delegatecall
    assert batch_execution.safe_calls("0xa9059cbb" + "00" * 64) is None
    assert batch_execution.safe_calls(_exec_transaction(TARGET, 0, b"\x01\x02\x03\x04", 1)) is None
    packed_delegatecall = _multi_send([(1, TARGET, 0, b"\x01")])
    assert batch_execution.safe_calls(_exec_transaction(MULTI_SEND_CALL_ONLY, 0, packed_delegatecall, 1)) is None


# ── the batch's execution in its block ────────────────────────────────────────────────────────────


def test_a_local_node_block_of_the_batchs_calls_from_one_sender_is_its_execution():
    calls = [(TARGET, 0, "0x01"), (OTHER, 0, "0x02")]
    block = [_transaction("0xa", SENDER, TARGET, 0, "0x01"), _transaction("0xb", SENDER, OTHER, 0, "0x02")]

    assert batch_execution.execution(block, calls) == ["0xa", "0xb"]


def test_a_local_node_block_that_is_not_exactly_the_batch_is_no_execution_of_it():
    calls = [(TARGET, 0, "0x01"), (OTHER, 0, "0x02")]
    first, second = _transaction("0xa", SENDER, TARGET, 0, "0x01"), _transaction("0xb", SENDER, OTHER, 0, "0x02")
    two_senders = [first, {**second, "from": "0x" + "bb" * 20}]
    one_call_differs = [first, {**second, "input": "0x03"}]
    another_order = [second, first]
    for block in ([], [first], two_senders, one_call_differs, another_order, [first, second, first]):
        assert batch_execution.execution(block, calls) is None, block


def test_a_network_block_holding_the_safes_execution_among_others_is_its_execution():
    calls = batch_execution.batch_calls(json.loads(BATCH_FILE.read_text()))
    block = [
        _transaction("0x1", OTHER, TARGET, 0, "0x"),
        _transaction("0x2", SENDER, "0x9babfc1a1952a6ed2cac1922bffe80c0506364a2", 0, MEASURED_INPUT),
        _transaction("0x3", OTHER, TARGET, 0, "0x"),
    ]

    assert batch_execution.execution(block, calls) == ["0x2"]


def test_a_network_block_whose_safe_execution_differs_in_one_call_is_no_execution_of_the_batch():
    calls = batch_execution.batch_calls(json.loads(BATCH_FILE.read_text()))
    target, value, data = calls[5]
    changed = [*calls[:5], (target, value, data[:-2] + ("00" if data[-2:] != "00" else "01")), *calls[6:]]
    block = [_transaction("0x2", SENDER, "0x9babfc1a1952a6ed2cac1922bffe80c0506364a2", 0, MEASURED_INPUT)]

    assert batch_execution.execution(block, changed) is None


# ── the block that executes the batch ─────────────────────────────────────────────────────────────

SIGNER = "0x" + "99" * 20


def _signer_acts(monkeypatch, rises, blocks, head=100):
    """A node whose head is `head`, whose blocks hold the transactions `blocks` maps them to (`batch` where a block makes
    the batch's calls), and where owner() of the batch's first target is `SIGNER`, whose count of actions rises by one
    at each of `rises`: its transaction count and its Safe nonce alike. Each count read is recorded in `asked`, by the
    reading."""
    asked = []
    monkeypatch.setattr(batch_execution, "head", lambda node: head)
    monkeypatch.setattr(batch_execution, "owner", lambda node, contract, block: SIGNER)
    for reading in ("transaction_count", "safe_nonce"):

        def count(node, address, block, reading=reading):
            assert address == SIGNER
            asked.append(reading)
            return sum(1 for rise in rises if rise <= block)

        monkeypatch.setattr(batch_execution, reading, count)
    monkeypatch.setattr(batch_execution, "block_transactions", lambda node, block: blocks.get(block, []))
    monkeypatch.setattr(
        batch_execution,
        "execution",
        lambda transactions, calls: ["0xe"] if transactions == ["batch"] else None,
    )
    return asked


# A batch is executed in the first block after the one given, up to the node's head, that makes its calls as
# verify-batch finds an execution. Only the blocks its signer acts in are searched, found by its count of actions: on
# the local node its transaction count, as run-batch sends each call from it; on a network its Safe's nonce. None when
# no such block makes the calls. How that is known names the blocks the signer acted in.
def test_the_first_execution_is_the_first_block_the_signer_acts_in_that_makes_the_batchs_calls(tmp_path, monkeypatch):
    file = tmp_path / "EmptyMarkets_SILVER_mainnet_2026-12-04T10:00:00Z_SILVER@harbor_multisig.json"
    file.write_text(json.dumps({"transactions": [{"to": TARGET, "value": "0", "data": "0x12345678"}]}))

    asked = _signer_acts(monkeypatch, [85, 92, 95], {92: ["other"], 95: ["batch"]})
    assert batch_execution.first_execution(file, 90, "local", True) == (
        95,
        f"block 95 makes the batch's calls: the first block after 90 that does, of those {SIGNER}'s transaction count "
        "rises in",
    )
    assert set(asked) == {"transaction_count"}

    asked = _signer_acts(monkeypatch, [93], {93: ["batch"]})
    assert batch_execution.first_execution(file, 90, "mainnet", False) == (
        93,
        f"block 93 makes the batch's calls: the first block after 90 that does, of those {SIGNER}'s Safe nonce rises in",
    )
    assert set(asked) == {"safe_nonce"}

    _signer_acts(monkeypatch, [85], {})
    assert batch_execution.first_execution(file, 90, "local", True) == (
        None,
        f"no block after 90, up to the node's head at 100, makes the batch's calls; {SIGNER}'s transaction count rises "
        "in blocks: none",
    )

    _signer_acts(monkeypatch, [92, 96], {92: ["other"], 96: ["other"]})
    assert batch_execution.first_execution(file, 90, "mainnet", False) == (
        None,
        f"no block after 90, up to the node's head at 100, makes the batch's calls; {SIGNER}'s Safe nonce rises in "
        "blocks: 92, 96",
    )


# ── the salt ──────────────────────────────────────────────────────────────────────────────────────


# A batch file names the salt it was built for in meta.name. --salt, where given, is a check of it: a salt the file does
# not name stops the run, naming both; so does a file that names none.
def test_a_batch_files_salt_is_its_meta_name_which_a_salt_given_must_match(tmp_path):
    file, unnamed = tmp_path / "named.json", tmp_path / "unnamed.json"
    file.write_text(json.dumps({"meta": {"name": "harbor_v1"}, "transactions": []}))
    unnamed.write_text(json.dumps({"meta": {}, "transactions": []}))

    assert batch_execution.salt_of(file, None) == "harbor_v1"
    assert batch_execution.salt_of(file, "harbor_v1") == "harbor_v1"
    with pytest.raises(log.Failure) as differs:
        batch_execution.salt_of(file, "harbor_v2")
    assert str(differs.value) == f"{file} names the salt harbor_v1 in meta.name; --salt gives harbor_v2"
    with pytest.raises(log.Failure) as none:
        batch_execution.salt_of(unnamed, None)
    assert str(none.value) == f"{unnamed} names no salt in meta.name"


# ── the transfers ─────────────────────────────────────────────────────────────────────────────────


def test_the_transfers_are_each_erc20_transfer_log_in_order():
    def topic(address: str) -> str:
        return "0x" + "00" * 12 + address[2:]

    receipts = [
        {
            "logs": [
                {"address": TARGET, "topics": [batch_execution.TRANSFER, topic(SENDER), topic(OTHER)], "data": hex(5)},
                {"address": TARGET, "topics": ["0x" + "ee" * 32, topic(SENDER)], "data": "0x"},
            ]
        },
        {
            "logs": [
                # an ERC-721 Transfer indexes its token id too: four topics, not a token amount
                {
                    "address": OTHER,
                    "topics": [batch_execution.TRANSFER, topic(SENDER), topic(OTHER), "0x" + "00" * 32],
                    "data": "0x",
                },
                {
                    "address": OTHER,
                    "topics": [batch_execution.TRANSFER, topic(OTHER), topic(SENDER)],
                    "data": hex(10**18),
                },
            ]
        },
    ]

    assert batch_execution.transfers(receipts) == [
        f"{TARGET}\t{SENDER}\t{OTHER}\t5",
        f"{OTHER}\t{OTHER}\t{SENDER}\t{10**18}",
    ]


# ── the role updates ──────────────────────────────────────────────────────────────────────────────


def test_the_role_updates_are_each_roles_updated_log_in_order():
    def holder(address: str) -> str:
        return "0x" + "00" * 12 + address[2:]

    def roles(value: int) -> str:
        return "0x" + f"{value:064x}"

    receipts = [
        {
            "logs": [
                {"address": TARGET, "topics": [batch_execution.ROLES_UPDATED, holder(SENDER), roles(3)], "data": "0x"},
                {"address": TARGET, "topics": [batch_execution.TRANSFER, holder(SENDER), holder(OTHER)], "data": "0x5"},
            ]
        },
        {
            "logs": [
                {"address": OTHER, "topics": ["0x" + "ee" * 32, holder(SENDER), roles(1)], "data": "0x"},
                {"address": OTHER, "topics": [batch_execution.ROLES_UPDATED, holder(OTHER), roles(0)], "data": "0x"},
            ]
        },
    ]

    assert batch_execution.role_updates(receipts) == [f"{TARGET}\t{SENDER}\t3", f"{OTHER}\t{OTHER}\t0"]
