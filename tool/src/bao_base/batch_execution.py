"""A Safe batch's execution, found in the block it ran in, and the token transfers and the role updates it made.

A batch file holds the calls a batch makes, each a target, a value and data. It runs in one block, in one of two forms:
- On a local node, run-batch sends each call as a transaction of its own from the batch's signer: the block holds
  exactly the batch's transactions, each making one call, in order, from one sender.
- On a network, the Safe's signers execute it as one transaction: `execTransaction` (0x6a761202) to MultiSend, by
  delegatecall (operation 1), its data `multiSend(bytes)` (0x8d80ff0a) with the calls packed in it, each an operation
  byte, a 20-byte target, a 32-byte value, a 32-byte length and the data. A batch of one call can be executed directly:
  `execTransaction` to its target, by call (operation 0), with its data. Measured on mainnet on transaction
  0xd8e34b0a1d0678cfceff19187e37cd430c51173f18ed9bd251b851f443c11a56, the 29 calls of BTC::stETH's v3 upgrade packed
  through MultiSendCallOnly 1.4.1.

The block a batch ran in is one its signer acted in. Its signer's count of actions never falls and rises in each such
block: on a local node its transaction count, as run-batch sends each call from it; on a network its Safe's nonce,
which each Safe transaction raises by one. So `first_block_above` finds each such block by bisection on that count, and
`first_execution` searches them for the batch's execution.

A batch file names the salt it was built for in its `meta.name` (`salt_of`).

`salt_of`, `script_of`, `saved_at`, `batch_calls`, `unpack_multisend`, `safe_calls`, `execution`, `first_block_above`,
`transfers` and `role_updates` decide without running anything; `head`, `block_transactions`, `receipt`, `owner`,
`transaction_count` and `safe_nonce` ask the node through cast, and `first_execution` asks it through them.
"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

from bao_base import log

# a batch file's name, as run-script writes it: the script, the run's time, and a suffix naming the batch and its signer
_BATCH_FILE = re.compile(r"(?P<script>.+?)_(?P<time>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z)(?:_.+)?\.json")
_BATCH_TIME = "%Y-%m-%dT%H:%M:%SZ"
_EXEC_TRANSACTION = bytes.fromhex("6a761202")
_MULTI_SEND = bytes.fromhex("8d80ff0a")
_CALL, _DELEGATECALL = 0, 1
# keccak256("Transfer(address,address,uint256)"), the event an ERC-20 logs with its two parties indexed
TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
# keccak256("RolesUpdated(address,uint256)"), the event a contract with roles (BaoRoles) logs at each grant and removal,
# the holder and the roles it has after it indexed
ROLES_UPDATED = "0x715ad5ce61fc9595c7b415289d59cf203f23a94fa06f04af7e489a0a76e1fe26"
# The selectors of `owner()`, which a batch's first target answers with its signer, and a Safe's `nonce()`
_OWNER = "0x8da5cb5b"
_NONCE = "0xaffed0e0"

# What the fields of a line `transfers` writes hold, in order
TRANSFER_FIELDS = "token, from, to, amount in wei"

# What the fields of a line `role_updates` writes hold, in order
ROLE_UPDATE_FIELDS = "contract, holder, its roles after the update"

# a call: its target and data in lowercase hex, and its value in wei
Call = tuple[str, int, str]


def salt_of(batch_file: Path, given: str | None) -> str:
    """The salt `batch_file` names in meta.name, the one it was built for, which `given`, --salt where a command is given
    it, must be. A file that names none, or names another, stops the run."""
    named = json.loads(batch_file.read_text()).get("meta", {}).get("name")
    if not named:
        raise log.Failure(f"{batch_file} names no salt in meta.name")
    if given is not None and given != named:
        raise log.Failure(f"{batch_file} names the salt {named} in meta.name; --salt gives {given}")
    return named


def script_of(batch_file: Path) -> str | None:
    """The script that saved `batch_file`, from its name; None for a name run-script does not write."""
    named = _BATCH_FILE.fullmatch(batch_file.name)
    return named["script"] if named else None


def saved_at(batch_file: Path) -> datetime | None:
    """The time the run that saved `batch_file` started, in UTC, from its name; None for a name run-script does not
    write."""
    named = _BATCH_FILE.fullmatch(batch_file.name)
    return datetime.strptime(named["time"], _BATCH_TIME).replace(tzinfo=timezone.utc) if named else None


def batch_calls(content: dict) -> list[Call]:
    """The calls a Safe Transaction Builder file's content holds, in order."""
    return [(call["to"].lower(), int(call.get("value") or 0), call["data"].lower()) for call in content["transactions"]]


def _word(data: bytes, offset: int) -> int:
    return int.from_bytes(data[offset : offset + 32], "big")


def _bytes_at(data: bytes, offset: int) -> bytes:
    """The ABI-encoded `bytes` whose head is at `offset`: its length, then its content."""
    length = _word(data, offset)
    return data[offset + 32 : offset + 32 + length]


def unpack_multisend(packed: bytes) -> list[tuple[int, str, int, str]]:
    """The calls MultiSend packs: each operation, target, value and data, in order. Packing that does not end exactly at
    a call's end is refused."""
    calls = []
    at = 0
    while at < len(packed):
        if at + 85 > len(packed):
            raise ValueError(f"the packed calls end {len(packed) - at} bytes into a call's 85-byte head")
        operation = packed[at]
        target = "0x" + packed[at + 1 : at + 21].hex()
        value = int.from_bytes(packed[at + 21 : at + 53], "big")
        length = int.from_bytes(packed[at + 53 : at + 85], "big")
        if at + 85 + length > len(packed):
            raise ValueError(f"a call's data runs {at + 85 + length - len(packed)} bytes past the packed calls")
        calls.append((operation, target, value, "0x" + packed[at + 85 : at + 85 + length].hex()))
        at += 85 + length
    return calls


def safe_calls(transaction_input: str) -> list[Call] | None:
    """The calls a Safe's `execTransaction` makes: those it packs for MultiSend, or the one it makes directly. None for an
    input that is not `execTransaction`, or that delegatecalls anything but MultiSend's `multiSend`, or packs a
    delegatecall: a batch file holds calls only."""
    data = bytes.fromhex(transaction_input.removeprefix("0x"))
    if data[:4] != _EXEC_TRANSACTION or len(data) < 4 + 10 * 32:
        return None
    arguments = data[4:]
    target = "0x" + arguments[12:32].hex()
    value = _word(arguments, 32)
    inner = _bytes_at(arguments, _word(arguments, 64))
    operation = _word(arguments, 96)
    if operation == _CALL:
        return [(target, value, "0x" + inner.hex())]
    if operation != _DELEGATECALL or inner[:4] != _MULTI_SEND:
        return None
    packed = _bytes_at(inner[4:], _word(inner[4:], 0))
    unpacked = unpack_multisend(packed)
    if any(kind != _CALL for kind, *_ in unpacked):
        return None
    return [(to, value, call_data) for _kind, to, value, call_data in unpacked]


def execution(transactions: list[dict], calls: list[Call]) -> list[str] | None:
    """The hashes of the transactions in a block, as eth_getBlockByNumber gives them in full, that execute `calls`: the
    block's every transaction, when each makes one of the calls in order from one sender, as run-batch sends them on a
    local node; or the one Safe execution that makes them, on a network. None when the block holds no execution of
    them."""
    sent = [
        ((transaction["to"] or "").lower(), int(transaction["value"], 16), transaction["input"].lower())
        for transaction in transactions
    ]
    senders = {transaction["from"].lower() for transaction in transactions}
    if transactions and sent == calls and len(senders) == 1:
        return [transaction["hash"] for transaction in transactions]
    for transaction in transactions:
        if safe_calls(transaction["input"]) == calls:
            return [transaction["hash"]]
    return None


def first_block_above(count: Callable[[int], int], above: int, low: int, high: int) -> int:
    """The first block after `low`, to `high`, at which `count`, a number no later block has less of, is more than
    `above`, found by bisection: `count` is at most `above` at `low` and more at `high`, which bisection does not
    read."""
    while high - low > 1:
        middle = (low + high) // 2
        if count(middle) > above:
            high = middle
        else:
            low = middle
    return high


def first_execution(batch_file: Path, after: int, node: str, local: bool) -> tuple[int | None, str]:
    """The first block after `after`, to the head of `node`, that makes the calls of `batch_file` as `execution` finds
    them, and how that is known, a sentence; None when no block does. Only the blocks its signer acts in are searched,
    the signer owner() of its first call's target at `after`: each is found by bisection on its count of actions
    (`first_block_above`), its transaction count on the local node and its Safe's nonce on a network."""
    calls = batch_calls(json.loads(batch_file.read_text()))
    signer = owner(node, calls[0][0], after)
    reading = transaction_count if local else safe_nonce
    counted = "transaction count" if local else "Safe nonce"

    def count(block: int) -> int:
        return reading(node, signer, block)

    last_block = head(node)
    last = count(last_block)
    low, seen = after, count(after)
    acted: list[int] = []
    while seen < last:
        block = first_block_above(count, seen, low, last_block)
        if execution(block_transactions(node, block), calls) is not None:
            return block, (
                f"block {block} makes the batch's calls: the first block after {after} that does, of those {signer}'s "
                f"{counted} rises in"
            )
        acted.append(block)
        low, seen = block, count(block)
    rises = ", ".join(str(block) for block in acted) or "none"
    return None, (
        f"no block after {after}, up to the node's head at {last_block}, makes the batch's calls; {signer}'s {counted} "
        f"rises in blocks: {rises}"
    )


def transfers(receipts: list[dict]) -> list[str]:
    """The ERC-20 `Transfer` logs of `receipts`, in order, a line each, its fields `TRANSFER_FIELDS`, tab-separated."""
    lines = []
    for receipt in receipts:
        for receipt_log in receipt["logs"]:
            topics = [topic.lower() for topic in receipt_log["topics"]]
            if len(topics) == 3 and topics[0] == TRANSFER:
                parties = ["0x" + topics[1][-40:], "0x" + topics[2][-40:]]
                amount = str(int(receipt_log["data"], 16))
                lines.append("\t".join([receipt_log["address"].lower(), *parties, amount]))
    return lines


def role_updates(receipts: list[dict]) -> list[str]:
    """The `RolesUpdated` logs of `receipts`, in order, a line each, its fields `ROLE_UPDATE_FIELDS`, tab-separated."""
    lines = []
    for receipt in receipts:
        for receipt_log in receipt["logs"]:
            topics = [topic.lower() for topic in receipt_log["topics"]]
            if len(topics) == 3 and topics[0] == ROLES_UPDATED:
                holder = "0x" + topics[1][-40:]
                lines.append("\t".join([receipt_log["address"].lower(), holder, str(int(topics[2], 16))]))
    return lines


def _rpc(node: str, method: str, *parameters: str) -> object:
    """The node's answer to `method`, asked through cast. A cast that fails stops the run, with cast's own error."""
    command = ["cast", "rpc", method, *parameters, "--rpc-url", node]
    done = subprocess.run(command, capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise log.Failure(f"{' '.join(command)} failed: {done.stderr.strip() or f'exit {done.returncode}'}")
    return json.loads(done.stdout)


def head(node: str) -> int:
    """The number of the latest block of `node`."""
    return int(_rpc(node, "eth_blockNumber"), 16)  # type: ignore[arg-type]


def block_at(node: str, time: int) -> int | None:
    """The block of `node` stamped `time`, in seconds since the epoch; None when no block is. A block's time rises with
    its number, so the first block stamped `time` or later is found by bisection (`first_block_above`), from the
    genesis, stamped 0, to the head."""

    def stamped(block: int) -> int:
        return int(_rpc(node, "eth_getBlockByNumber", hex(block), "false")["timestamp"], 16)  # type: ignore[index]

    last = head(node)
    if stamped(last) < time:
        return None
    found = first_block_above(stamped, time - 1, 0, last)
    return found if stamped(found) == time else None


def block_transactions(node: str, block: int) -> list[dict]:
    """The transactions of block `block` on `node`, in full. A block the node does not hold stops the run."""
    found = _rpc(node, "eth_getBlockByNumber", hex(block), "true")
    if found is None:
        raise log.Failure(f"{node} holds no block {block}")
    return found["transactions"]  # type: ignore[index]


def receipt(node: str, transaction: str) -> dict:
    """The receipt of `transaction` on `node`."""
    return _rpc(node, "eth_getTransactionReceipt", transaction)  # type: ignore[return-value]


def _call(node: str, contract: str, selector: str, block: int) -> int:
    """The word `contract` answers the view `selector` with, at block `block` of `node`, as a number."""
    answer = _rpc(node, "eth_call", json.dumps({"to": contract, "data": selector}), hex(block))
    return int(answer, 16)  # type: ignore[arg-type]


def owner(node: str, contract: str, block: int) -> str:
    """The address `owner()` of `contract` answers at block `block` of `node`."""
    return f"0x{_call(node, contract, _OWNER, block):040x}"


def transaction_count(node: str, address: str, block: int) -> int:
    """How many transactions `address` has sent by block `block` of `node`."""
    return int(_rpc(node, "eth_getTransactionCount", address, hex(block)), 16)  # type: ignore[arg-type]


def safe_nonce(node: str, safe: str, block: int) -> int:
    """The nonce of the Safe `safe` at block `block` of `node`: how many Safe transactions it has executed."""
    return _call(node, safe, _NONCE, block)
