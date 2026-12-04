"""Tests for bin/rehearsal.py, the command rehearse: a script's deploy and batches run and checked on the local node in
one command, a deploy or a batch the node holds already not run again. The four steps are each tested where they are
defined; here they are replaced by a recorder, and these test the order, what each step is handed, what a failure does,
and what the run says of each step. What the node holds is read through batch_execution, replaced here by what each
test says the node holds."""

import json
import os
from datetime import datetime, timezone
from pathlib import Path

import pytest

import rehearsal

SCRIPT = "EmptyMarkets_SILVER_mainnet"
FIRST, SECOND = (
    Path(f"deployments/local/mainnet/batch/{SCRIPT}_2026-12-04T00:00:00Z_{suffix}@harbor_multisig.json")
    for suffix in ("SILVER", "GOLD")
)
RECORD = Path(f"broadcast/{SCRIPT}.s.sol/1/run-latest.json")
ARGUMENTS = [SCRIPT, "--salt", "harbor_v1", "--network", "mainnet", "-vv"]

# The node's head after a deploy run here
DEPLOYED = 90

# How the recorder says it knows what the node holds
DEPLOY_HOW, BATCH_HOW = "the deploy's evidence", "the batch's evidence"

# A section's rule, as the run prints it
RULE = "-" * 54


class _Steps:
    """Stands in for the four steps and for what the node holds, recording each call in order. The node holds the deploy
    `found`, or none; each batch in the block `held` maps it to, or none; each answer comes with `DEPLOY_HOW` or
    `BATCH_HOW`. A deploy run saves `saved`, or fails when `deploy_fails`, and leaves the node's head at `DEPLOYED`;
    each batch run lands in the next of `blocks`, None for a batch of which nothing is applied; the deploy's check
    answers `deploy_check`, and each batch's check the next of `batch_checks`. The steps print nothing."""

    def __init__(
        self,
        monkeypatch,
        saved=(),
        blocks=(),
        found=None,
        held=None,
        deploy_fails=False,
        deploy_check=0,
        batch_checks=None,
    ):
        self.calls = []
        self.saved = list(saved)
        self.blocks = iter(blocks)
        self.found = found
        self.held = held or {}
        self.deploy_fails = deploy_fails
        self.deploy_check = deploy_check
        self.batch_checks = iter(batch_checks if batch_checks is not None else [0] * 2)
        monkeypatch.setattr(rehearsal.run_script, "main", self.deploy)
        monkeypatch.setattr(rehearsal.forge_test_runs, "verify_script", self.verify_script)
        monkeypatch.setattr(rehearsal.run_batch, "execute", self.execute)
        monkeypatch.setattr(rehearsal.forge_test_runs, "verify_batch", self.verify_batch)
        monkeypatch.setattr(rehearsal, "_deployed", lambda script, network: (self.found, DEPLOY_HOW))
        monkeypatch.setattr(rehearsal, "_executed", self.executed)
        monkeypatch.setattr(rehearsal.batch_execution, "head", lambda node: DEPLOYED)

    def deploy(self, argv):
        self.calls.append(("run-script", *argv))
        if self.deploy_fails:
            raise SystemExit(1)
        return self.saved

    def verify_script(self, argv):
        self.calls.append(("verify-script", *argv))
        return self.deploy_check

    def executed(self, file, after):
        self.calls.append(("search", str(file), after))
        return self.held.get(file), BATCH_HOW

    def execute(self, file, network, signer):
        self.calls.append(("run-batch", str(file), network, signer))
        return next(self.blocks)

    def verify_batch(self, argv):
        self.calls.append(("verify-batch", *argv))
        return next(self.batch_checks)

    def steps(self):
        """The four steps' calls, the searches of the node left out."""
        return [call for call in self.calls if call[0] != "search"]


def _deploy_check(block):
    return ("verify-script", SCRIPT, "--salt", "harbor_v1", "--network", "mainnet", "--local", "--block", str(block), "-vv")


def _check(file, block):
    return ("verify-batch", str(file), "--network", "mainnet", "--local", "--block", str(block), "-vv")


def _summary(printed):
    """The lines of the summary that ends a run."""
    lines = printed.splitlines()
    return lines[lines.index(f"  REHEARSAL: {SCRIPT}") + 1 : -1]


# On a node that holds neither: the deploy, broadcast; its check at the block it left the node at, the forge arguments
# after; the batch it saved, executed as owner() of its first target; the batch's check at the block it landed in.
def test_runs_the_four_steps_in_order_handing_each_what_the_last_produced(monkeypatch):
    steps = _Steps(monkeypatch, saved=[FIRST], blocks=[DEPLOYED + 1])

    assert rehearsal.main(ARGUMENTS) == 0
    assert steps.steps() == [
        ("run-script", SCRIPT, "--salt", "harbor_v1", "--network", "mainnet", "--local", "--broadcast"),
        _deploy_check(DEPLOYED),
        ("run-batch", str(FIRST), "mainnet", None),
        _check(FIRST, DEPLOYED + 1),
    ]


# Each batch the deploy saved is executed and checked in the order saved, each check at its own batch's block.
def test_executes_and_checks_each_batch_the_deploy_saved_in_order(monkeypatch):
    steps = _Steps(monkeypatch, saved=[FIRST, SECOND], blocks=[101, 102])

    assert rehearsal.main(ARGUMENTS) == 0
    assert steps.steps()[2:] == [
        ("run-batch", str(FIRST), "mainnet", None),
        _check(FIRST, 101),
        ("run-batch", str(SECOND), "mainnet", None),
        _check(SECOND, 102),
    ]


# A deploy the node holds is not run again: its check is at the block of its last transaction, and its batches are the
# ones its run saved.
def test_a_deploy_found_on_the_node_is_not_run_again(monkeypatch, capsys):
    steps = _Steps(monkeypatch, found=rehearsal.Deployed(RECORD, 80, [FIRST]), blocks=[81])

    assert rehearsal.main(ARGUMENTS) == 0
    assert steps.steps() == [_deploy_check(80), ("run-batch", str(FIRST), "mainnet", None), _check(FIRST, 81)]
    assert _summary(capsys.readouterr().err)[0] == f"  ✅ run-script {SCRIPT}: skipped, the node holds it already"


# A batch the node holds is not run again, and is checked at the block it is in. The node is searched for each batch
# after the deploy's block, then after the block of the batch before.
def test_a_batch_found_on_the_node_is_not_run_again_and_is_checked_at_its_block(monkeypatch, capsys):
    deployed = rehearsal.Deployed(RECORD, 80, [FIRST, SECOND])
    steps = _Steps(monkeypatch, found=deployed, held={FIRST: 84}, blocks=[85])

    assert rehearsal.main(ARGUMENTS) == 0
    assert steps.calls[1:] == [
        ("search", str(FIRST), 80),
        _check(FIRST, 84),
        ("search", str(SECOND), 84),
        ("run-batch", str(SECOND), "mainnet", None),
        _check(SECOND, 85),
    ]
    assert f"  ✅ run-batch {FIRST}: skipped, the node holds it already, in block 84" in _summary(
        capsys.readouterr().err
    )


# Each step is a section of its own, headed by the step as a command: a step the node holds says it is skipped and how
# that is known, the deploy naming the batches its run saved; a check says it always runs and the block it reads; each
# step run ends with its result.
def test_each_step_is_a_section_saying_whether_it_ran_and_how_that_is_known(monkeypatch, capsys):
    _Steps(monkeypatch, found=rehearsal.Deployed(RECORD, 80, [FIRST, SECOND]), held={FIRST: 84}, blocks=[85])
    always = "  Always run: a check reads the node and changes nothing."

    rehearsal.main(ARGUMENTS)

    expected = [
        *("", RULE, f"  run-script {SCRIPT}", RULE),
        "  Skipped: the node holds this deploy already.",
        f"  How it knows: {DEPLOY_HOW}",
        "  The batches that run saved, in order:",
        f"    {FIRST}",
        f"    {SECOND}",
        *("", RULE, f"  verify-script {SCRIPT} --block 80", RULE),
        always,
        "  It reads block 80, the block the deploy left the node at.",
        "  Result: passed",
        *("", RULE, f"  run-batch {FIRST}", RULE),
        "  Skipped: the node holds this batch already.",
        f"  How it knows: {BATCH_HOW}",
        *("", RULE, f"  verify-batch {FIRST} --block 84", RULE),
        always,
        "  It reads block 84, the block the batch is in.",
        "  Result: passed",
        *("", RULE, f"  run-batch {SECOND}", RULE),
        "  Run: the node does not hold this batch.",
        f"  How it knows: {BATCH_HOW}",
        "  Result: landed in block 85",
    ]
    assert capsys.readouterr().err.splitlines()[: len(expected)] == expected


# A deploy the node does not hold is run, saying so and how that is known, and ends with the block it left the node at.
def test_a_deploy_run_says_why_and_ends_with_its_result(monkeypatch, capsys):
    _Steps(monkeypatch, saved=[FIRST], blocks=[DEPLOYED + 1])

    rehearsal.main(ARGUMENTS)

    expected = [
        *("", RULE, f"  run-script {SCRIPT}", RULE),
        "  Run: the node does not hold this deploy.",
        f"  How it knows: {DEPLOY_HOW}",
        f"  Result: deployed, the node then at block {DEPLOYED}; batches saved: 1",
    ]
    assert capsys.readouterr().err.splitlines()[: len(expected)] == expected


# A deploy that fails stops the run with its own failure: nothing after it has a deploy to check or a batch to run.
def test_stops_when_the_deploy_fails(monkeypatch):
    steps = _Steps(monkeypatch, saved=[FIRST], blocks=[101], deploy_fails=True)

    with pytest.raises(SystemExit) as raised:
        rehearsal.main(ARGUMENTS)

    assert raised.value.code == 1
    assert [call[0] for call in steps.steps()] == ["run-script"]


# A batch of which nothing is applied stops the run, failing: it has no block to check, and a later batch would run on a
# node without it.
def test_stops_when_a_batch_fails_its_check_not_run(monkeypatch, capsys):
    steps = _Steps(monkeypatch, saved=[FIRST, SECOND], blocks=[None, 102])

    assert rehearsal.main(ARGUMENTS) == 1
    assert [call[0] for call in steps.steps()] == ["run-script", "verify-script", "run-batch"]
    assert "  Result: nothing of it applied, so the run stops" in capsys.readouterr().err.splitlines()


# A check that fails does not stop the run: the batch still runs and its check writes its received file. The run fails,
# its summary giving each step's result.
def test_goes_on_after_a_check_fails_and_fails_at_the_end(monkeypatch, capsys):
    steps = _Steps(monkeypatch, saved=[FIRST], blocks=[101], deploy_check=1, batch_checks=[1])

    assert rehearsal.main(ARGUMENTS) == 1
    assert [call[0] for call in steps.steps()] == ["run-script", "verify-script", "run-batch", "verify-batch"]
    assert _summary(capsys.readouterr().err) == [
        f"  ✅ run-script {SCRIPT}: deployed, the node then at block {DEPLOYED}; batches saved: 1",
        f"  ❌ verify-script {SCRIPT} --block {DEPLOYED}: failed, as printed above",
        f"  ✅ run-batch {FIRST}: landed in block 101",
        f"  ❌ verify-batch {FIRST} --block 101: failed, as printed above",
    ]


# A run without its script, its salt or its network is refused before any step, naming what is missing.
def test_refuses_without_its_salt_or_network(monkeypatch):
    steps = _Steps(monkeypatch, saved=[FIRST], blocks=[101])

    for argv, refusal in (
        ([], "❌ rehearse <Script>"),
        ([SCRIPT, "--network", "mainnet"], "❌ --salt is required"),
        ([SCRIPT, "--salt", "harbor_v1"], "❌ --network is required"),
    ):
        with pytest.raises(SystemExit) as raised:
            rehearsal.main(argv)
        assert str(raised.value).startswith(refusal), raised.value
    assert steps.calls == []


# ── what the node holds ───────────────────────────────────────────────────────────────────────────

RECORDED = datetime(2026, 12, 4, 10, 0, 30, tzinfo=timezone.utc)


def _project(tmp_path, monkeypatch, receipts, records=None):
    """A project in `tmp_path` whose forge records broadcasts in broadcast/, a record of the script on chain 1 by default
    (its transactions' hashes, the time written), and a node holding the receipt `receipts` maps each hash to."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(rehearsal, "forge_config", lambda root: {"broadcast": "broadcast"})
    monkeypatch.setattr(rehearsal.batch_execution, "receipt", lambda node, transaction: receipts.get(transaction))
    for chain, (hashes, written) in (records if records is not None else {"1": (["0xa", "0xb"], RECORDED)}).items():
        folder = tmp_path / "broadcast" / f"{SCRIPT}.s.sol" / chain
        folder.mkdir(parents=True)
        record = {"transactions": [{"hash": hash_} for hash_ in hashes], "timestamp": int(written.timestamp() * 1000)}
        (folder / "run-latest.json").write_text(json.dumps(record))


def _saved(tmp_path, time, *suffixes, script=SCRIPT):
    """Batch files of `script` a run at `time` saved in the node's batch folder, one second apart in the order given."""
    folder = tmp_path / "deployments" / "local" / "mainnet" / "batch"
    folder.mkdir(parents=True, exist_ok=True)
    files = []
    for order, suffix in enumerate(suffixes):
        file = folder / f"{script}_{time:%Y-%m-%dT%H:%M:%SZ}_{suffix}.json"
        file.write_text("{}")
        os.utime(file, (time.timestamp() + order, time.timestamp() + order))
        files.append(file.relative_to(tmp_path))
    return files


def _receipt(block):
    return {"blockNumber": hex(block)}


# The deploy is forge's newest broadcast of the script whose every transaction the node holds a receipt of; its block is
# that of its last transaction. How that is known names the record. A record of another chain, whose transaction the
# node does not hold, is passed over.
def test_deployed_is_the_newest_broadcast_whose_transactions_the_node_holds(tmp_path, monkeypatch):
    _project(
        tmp_path,
        monkeypatch,
        {"0xa": _receipt(11), "0xb": _receipt(12)},
        records={"1": (["0xa", "0xb"], RECORDED), "11155111": (["0xc"], RECORDED)},
    )
    files = _saved(tmp_path, datetime(2026, 12, 4, 10, 0, 0, tzinfo=timezone.utc), "SILVER@harbor_multisig")

    assert rehearsal._deployed(SCRIPT, "mainnet") == (
        rehearsal.Deployed(RECORD, 12, files),
        f"{RECORD}, forge's record of the script's last broadcast: the node holds a receipt of each transaction it "
        "names, the last in block 12",
    )


# No deploy when forge recorded no broadcast of the script, when its record names no transaction (a deploy that sent
# nothing), or when the node holds no receipt of one of its transactions; how that is known says which.
def test_deployed_is_none_without_a_broadcast_the_node_holds(tmp_path, monkeypatch):
    for name, records, receipts, how in (
        ("no record", {}, {}, f"forge holds no record of a broadcast of the script in broadcast/{SCRIPT}.s.sol"),
        (
            "no transaction",
            {"1": ([], RECORDED)},
            {},
            f"{RECORD} names no transaction: a deploy that sends none leaves nothing on the node to find",
        ),
        (
            "a receipt missing",
            {"1": (["0xa", "0xb"], RECORDED)},
            {"0xa": _receipt(11)},
            f"{RECORD}, forge's record of the script's last broadcast, names 0xb, which the node holds no receipt of",
        ),
    ):
        case = tmp_path / name
        case.mkdir()
        _project(case, monkeypatch, receipts, records=records)

        assert rehearsal._deployed(SCRIPT, "mainnet") == (None, how), name


# The deploy's batches are those its run saved, in the order saved: the script's batch files of the newest save time not
# after forge's record of the run. An earlier run's, a later dry run's, and another script's are not among them.
def test_deployed_takes_the_batches_its_run_saved_in_order(tmp_path, monkeypatch):
    _project(tmp_path, monkeypatch, {"0xa": _receipt(11), "0xb": _receipt(12)})
    _saved(tmp_path, datetime(2026, 12, 3, 9, 0, 0, tzinfo=timezone.utc), "SILVER@harbor_multisig")
    run = datetime(2026, 12, 4, 10, 0, 0, tzinfo=timezone.utc)
    files = _saved(tmp_path, run, "seed@harbor_multisig", "configure@harbor_multisig")
    _saved(tmp_path, run, "SILVER@harbor_multisig", script="EmptyMarkets_GOLD_mainnet")
    _saved(tmp_path, datetime(2026, 12, 4, 11, 0, 0, tzinfo=timezone.utc), "SILVER@harbor_multisig")

    found, _ = rehearsal._deployed(SCRIPT, "mainnet")

    assert found.saved == files


# A batch is executed in the first block after the one given, up to the node's head, that makes its calls as
# verify-batch finds an execution: in order from one sender. None when no block does. How that is known names the
# blocks searched.
def test_executed_is_the_first_block_after_holding_the_batchs_execution(tmp_path, monkeypatch):
    calls = [{"to": "0x" + "11" * 20, "value": "0", "data": "0x12345678"}]
    file = tmp_path / f"{SCRIPT}_2026-12-04T10:00:00Z_SILVER@harbor_multisig.json"
    file.write_text(json.dumps({"transactions": calls}))
    sent = {"to": calls[0]["to"], "value": "0x0", "input": calls[0]["data"], "from": "0x" + "99" * 20, "hash": "0xe"}
    other = {**sent, "input": "0x87654321", "hash": "0xf"}
    blocks = {91: [other], 92: [sent], 93: [sent]}
    monkeypatch.setattr(rehearsal.batch_execution, "block_transactions", lambda node, block: blocks.get(block, []))
    monkeypatch.setattr(rehearsal.batch_execution, "head", lambda node: 93)

    assert rehearsal._executed(file, 90) == (
        92,
        "block 92 makes the batch's calls, in order: the first block after 90 to make them",
    )
    assert rehearsal._executed(file, 93) == (
        None,
        "no block after 93, up to the node's head at 93, makes the batch's calls",
    )
    blocks[92] = [other]
    blocks[93] = [other]
    assert rehearsal._executed(file, 90) == (
        None,
        "no block after 90, up to the node's head at 93, makes the batch's calls",
    )
