"""Tests for run_and_verify, the command run-and-verify: a script's deploy, its batches and their checks, on the
local node or on the network, in one command, a deploy or a batch the node holds already not run again. The four steps
are each tested where they are defined; here they are replaced by a recorder, and these test the order, what each step
is handed, what a failure or a wait does, and what the run says of each step. What the node holds is read through
batch_execution, replaced here by what each test says the node holds. A command is printed as `bao_base_run.typed`
writes it, replaced here by `$` and its arguments."""

import itertools
import json
from pathlib import Path

import pytest

from bao_base import forge_test_runs, log, run_and_verify, script_deploy

SCRIPT = "EmptyMarkets_SILVER_mainnet"
FIRST, SECOND = (
    Path(f"deployments/local/mainnet/batch/{SCRIPT}_2026-12-04T00:00:00Z_{suffix}@harbor_multisig.json")
    for suffix in ("SILVER", "GOLD")
)
RECORD = Path(f"broadcast/{SCRIPT}.s.sol/1/run-1796378430000.json")
# The transaction the record names
SENT = ["0x" + "aa" * 32]
OPTIONS = [SCRIPT, "--salt", "harbor_v1", "--network", "mainnet"]
LOCAL = [*OPTIONS, "--local", "--broadcast", "-vv"]
NETWORK = [*OPTIONS, "--broadcast", "--account", "deployer", "-vv"]

# The node's head after a deploy run here
DEPLOYED = 90

# How the recorder says it knows what the node holds
DEPLOY_HOW, BATCH_HOW = "the deploy's evidence", "the batch's evidence"

ALWAYS = "Always run: a check reads the node and changes nothing."

# What the node holds after a deploy run, unless a test says otherwise: the run, its last transaction at `DEPLOYED`
LANDS = object()

# What a check that passes answers
PASSES = forge_test_runs.Verified(0, [])


class _Steps:
    """Stands in for the four steps and for what the node holds, recording each call in order. The node holds the deploy
    `found`, or none, before a deploy runs, and `landed`, or none, after, by default the run with its last transaction
    at `DEPLOYED` and the batches it saved; each batch in the block `held` maps it to, or none; each answer comes with
    `DEPLOY_HOW` or `BATCH_HOW`. A deploy run saves `saved`, or fails when `deploy_fails`, and leaves the node's head at
    `DEPLOYED`; each batch run lands in the next of `blocks`, None for a batch of which nothing is applied; the deploy's
    check answers `deploy_check`, and each batch's check the next of `batch_checks`. The steps print nothing."""

    def __init__(
        self,
        monkeypatch,
        saved=(),
        blocks=(),
        found=None,
        landed=LANDS,
        held=None,
        deploy_fails=False,
        deploy_check=PASSES,
        batch_checks=None,
    ):
        self.calls = []
        self.saved = list(saved)
        self.blocks = iter(blocks)
        self.found = found
        self.landed = script_deploy.Deployed(RECORD, SENT, DEPLOYED, self.saved) if landed is LANDS else landed
        self.ran = False
        self.held = held or {}
        self.deploy_fails = deploy_fails
        self.deploy_check = deploy_check
        self.batch_checks = iter(batch_checks if batch_checks is not None else [PASSES] * 2)
        monkeypatch.setattr(run_and_verify.run_script, "main", self.deploy)
        monkeypatch.setattr(run_and_verify.forge_test_runs, "verify_script", self.verify_script)
        monkeypatch.setattr(run_and_verify.run_batch, "execute", self.execute)
        monkeypatch.setattr(run_and_verify.forge_test_runs, "verify_batch", self.verify_batch)
        monkeypatch.setattr(run_and_verify.script_deploy, "deployed", self.deployed)
        monkeypatch.setattr(run_and_verify, "_executed", self.executed)
        monkeypatch.setattr(run_and_verify.batch_execution, "head", lambda node: DEPLOYED)
        monkeypatch.setattr(run_and_verify.bao_base_run, "typed", lambda arguments: "$ " + " ".join(arguments))

    def deploy(self, argv):
        self.calls.append(("run-script", *argv))
        if self.deploy_fails:
            raise log.Failure("forge exited 1")
        self.ran = True
        return self.saved

    def deployed(self, script, network, local):
        return (self.landed if self.ran else self.found), DEPLOY_HOW

    def verify_script(self, argv):
        self.calls.append(("verify-script", *argv))
        return self.deploy_check

    def executed(self, file, after, node, local):
        self.calls.append(("search", str(file), after, node, local))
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
    return ("verify-script", *OPTIONS, "--local", "--block", str(block), "-vv")


def _check(file, block):
    return ("verify-batch", str(file), "--network", "mainnet", "--local", "--block", str(block), "-vv")


def _summary(printed, where="the local node"):
    """The lines of the summary that ends a run, under its heading, without their indentation: an info record, or the
    text of the error record when the run failed."""
    lines = printed.splitlines()
    start = [line[6:] for line in lines].index(f"RUN AND VERIFY: {SCRIPT} on {where}")
    return [line[6:] for line in itertools.takewhile(lambda line: line.startswith(" " * 6), lines[start + 1 :])]


# On a node that holds neither: the deploy, broadcast; its check at the block it left the node at, the forge arguments
# after; the batch it saved, executed as owner() of its first target; the batch's check at the block it landed in.
def test_runs_the_four_steps_in_order_handing_each_what_the_last_produced(monkeypatch):
    steps = _Steps(monkeypatch, saved=[FIRST], blocks=[DEPLOYED + 1])

    assert run_and_verify.main(LOCAL) == 0
    assert steps.steps() == [
        ("run-script", *OPTIONS, "--local", "--broadcast"),
        _deploy_check(DEPLOYED),
        ("run-batch", str(FIRST), "mainnet", None),
        _check(FIRST, DEPLOYED + 1),
    ]


# Each batch the deploy saved is executed and checked in the order saved, each check at its own batch's block.
def test_executes_and_checks_each_batch_the_deploy_saved_in_order(monkeypatch):
    steps = _Steps(monkeypatch, saved=[FIRST, SECOND], blocks=[101, 102])

    assert run_and_verify.main(LOCAL) == 0
    assert steps.steps()[2:] == [
        ("run-batch", str(FIRST), "mainnet", None),
        _check(FIRST, 101),
        ("run-batch", str(SECOND), "mainnet", None),
        _check(SECOND, 102),
    ]


# A deploy the node holds is not run again: its check is at the block of its last transaction, and its batches are the
# ones its run saved.
def test_a_deploy_found_on_the_node_is_not_run_again(monkeypatch, capsys):
    steps = _Steps(monkeypatch, found=script_deploy.Deployed(RECORD, SENT, 80, [FIRST]), blocks=[81])

    assert run_and_verify.main(LOCAL) == 0
    assert steps.steps() == [_deploy_check(80), ("run-batch", str(FIRST), "mainnet", None), _check(FIRST, 81)]
    assert _summary(capsys.readouterr().err)[0] == f"✓ run-script {SCRIPT}: skipped, the local node holds it already"


# A deploy run is checked at the block of its last transaction, which the node is searched for after the run: on a
# network other transactions follow it.
def test_a_deploy_run_is_checked_at_the_block_of_its_last_transaction(monkeypatch, capsys):
    steps = _Steps(
        monkeypatch, saved=[FIRST], landed=script_deploy.Deployed(RECORD, SENT, 88, [FIRST]), held={FIRST: 95}
    )

    assert run_and_verify.main(NETWORK) == 0
    assert steps.steps()[1] == ("verify-script", *OPTIONS, "--block", "88", "-vv")
    assert f"✓ run-script {SCRIPT}: deployed, its last transaction in block 88; batches saved: 1" in _summary(
        capsys.readouterr().err, "mainnet"
    )


# A batch the node holds is not run again, and is checked at the block it is in. The node is searched for each batch
# after the deploy's block, then after the block of the batch before.
def test_a_batch_found_on_the_node_is_not_run_again_and_is_checked_at_its_block(monkeypatch, capsys):
    deployed = script_deploy.Deployed(RECORD, SENT, 80, [FIRST, SECOND])
    steps = _Steps(monkeypatch, found=deployed, held={FIRST: 84}, blocks=[85])

    assert run_and_verify.main(LOCAL) == 0
    assert steps.calls[1:] == [
        ("search", str(FIRST), 80, "local", True),
        _check(FIRST, 84),
        ("search", str(SECOND), 84, "local", True),
        ("run-batch", str(SECOND), "mainnet", None),
        _check(SECOND, 85),
    ]
    assert f"✓ run-batch {FIRST}: skipped, the local node holds it already, in block 84" in _summary(
        capsys.readouterr().err
    )


# Each step is a section of its own, headed by the step: the command that does it alone; a step the node holds says it
# is skipped and how that is known, the deploy naming the batches its run saved; a check says it always runs and the
# block it reads; each step run ends with its result.
def test_each_step_is_a_section_naming_its_command_whether_it_ran_and_how_that_is_known(monkeypatch, capsys):
    _Steps(monkeypatch, found=script_deploy.Deployed(RECORD, SENT, 80, [FIRST, SECOND]), held={FIRST: 84}, blocks=[85])

    run_and_verify.main(LOCAL)

    expected = [
        f"INFO  run-script {SCRIPT}",
        f"      Command: $ run-script {' '.join(OPTIONS)} --local --broadcast",
        "      Skipped: the local node holds this deploy already.",
        f"      How it knows: {DEPLOY_HOW}",
        "      The batches that run saved, in order:",
        f"        {FIRST}",
        f"        {SECOND}",
        f"INFO  verify-script {SCRIPT} --block 80",
        f"      Command: $ verify-script {' '.join(OPTIONS)} --local --block 80 -vv",
        f"      {ALWAYS}",
        "      It reads block 80, the deploy's block.",
        "INFO  Result: passed",
        f"INFO  run-batch {FIRST}",
        f"      Command: $ run-batch {FIRST} --network mainnet --local",
        "      Skipped: the local node holds this batch already.",
        f"      How it knows: {BATCH_HOW}",
        f"INFO  verify-batch {FIRST} --block 84",
        f"      Command: $ verify-batch {FIRST} --network mainnet --local --block 84 -vv",
        f"      {ALWAYS}",
        "      It reads block 84, the batch's block.",
        "INFO  Result: passed",
        f"INFO  run-batch {SECOND}",
        f"      Command: $ run-batch {SECOND} --network mainnet --local",
        "      Run: the local node does not hold this batch.",
        f"      How it knows: {BATCH_HOW}",
        "INFO  Result: landed in block 85",
    ]
    assert capsys.readouterr().err.splitlines()[: len(expected)] == expected


# A deploy the node does not hold is run, saying so and how that is known.
def test_a_deploy_run_says_why_and_ends_with_its_result(monkeypatch, capsys):
    _Steps(monkeypatch, saved=[FIRST], blocks=[DEPLOYED + 1])

    run_and_verify.main(LOCAL)

    expected = [
        f"INFO  run-script {SCRIPT}",
        f"      Command: $ run-script {' '.join(OPTIONS)} --local --broadcast",
        "      Run: the local node does not hold this deploy.",
        f"      How it knows: {DEPLOY_HOW}",
        f"INFO  Result: deployed, its last transaction in block {DEPLOYED}; batches saved: 1",
    ]
    assert capsys.readouterr().err.splitlines()[: len(expected)] == expected


# A deploy run that sends no transaction is found after it by the batches it saved, and is checked at the block they
# were built at.
def test_a_deploy_run_that_sends_nothing_is_checked_at_the_block_its_batches_were_built_at(monkeypatch, capsys):
    built = script_deploy.Deployed(None, [], 77, [FIRST])
    steps = _Steps(monkeypatch, saved=[FIRST], landed=built, blocks=[78])

    assert run_and_verify.main(LOCAL) == 0
    assert steps.steps()[1] == _deploy_check(77)
    assert _summary(capsys.readouterr().err)[0] == (
        f"✓ run-script {SCRIPT}: deployed, sending no transaction, its batches built at block 77; batches saved: 1"
    )


# A broadcast whose deploy the node does not hold afterwards stops the run, failing, with how that is known: there is no
# block to check it at, and its batches would run on a node without it.
def test_a_broadcast_whose_deploy_is_not_found_afterwards_stops_the_run(monkeypatch, capsys):
    steps = _Steps(monkeypatch, saved=[FIRST], landed=None, blocks=[78])

    assert run_and_verify.main(LOCAL) == 1
    assert [call[0] for call in steps.steps()] == ["run-script"]
    assert _summary(capsys.readouterr().err)[0] == (
        f"✗ run-script {SCRIPT}: the local node does not hold it after the run: {DEPLOY_HOW}"
    )


# A deploy that fails stops the run with its own failure: nothing after it has a deploy to check or a batch to run.
def test_stops_when_the_deploy_fails(monkeypatch, capsys):
    steps = _Steps(monkeypatch, saved=[FIRST], blocks=[101], deploy_fails=True)

    assert run_and_verify.main(LOCAL) == 1
    assert [call[0] for call in steps.steps()] == ["run-script"]
    assert capsys.readouterr().err.splitlines()[-1] == "      forge exited 1"


# A batch of which nothing is applied stops the run, failing: it has no block to check, and a later batch would run on a
# node without it.
def test_stops_when_a_batch_fails_its_check_not_run(monkeypatch, capsys):
    steps = _Steps(monkeypatch, saved=[FIRST, SECOND], blocks=[None, 102])

    assert run_and_verify.main(LOCAL) == 1
    assert [call[0] for call in steps.steps()] == ["run-script", "verify-script", "run-batch"]
    assert "INFO  Result: nothing of it applied, so the run stops" in capsys.readouterr().err.splitlines()


# A check that fails does not stop the run: the batch still runs and its check writes its received file. The run fails,
# its summary giving each step's result, and under a failed check each step that acts on its failures.
def test_goes_on_after_a_check_fails_and_fails_at_the_end(monkeypatch, capsys):
    approve, review = "approve, once reviewed: mv a.received.toml a.approved.toml", "review: git difftool b c"
    steps = _Steps(
        monkeypatch,
        saved=[FIRST],
        blocks=[101],
        deploy_check=forge_test_runs.Verified(1, [approve, review]),
        batch_checks=[forge_test_runs.Verified(1, [])],
    )

    assert run_and_verify.main(LOCAL) == 1
    assert [call[0] for call in steps.steps()] == ["run-script", "verify-script", "run-batch", "verify-batch"]
    assert _summary(capsys.readouterr().err)[:6] == [
        f"✓ run-script {SCRIPT}: deployed, its last transaction in block {DEPLOYED}; batches saved: 1",
        f"✗ verify-script {SCRIPT} --block {DEPLOYED}: failed, as printed above",
        f"  {approve}",
        f"  {review}",
        f"✓ run-batch {FIRST}: landed in block 101",
        f"✗ verify-batch {FIRST} --block 101: failed, as printed above",
    ]


# A run without its script, its salt or its network is refused before any step, naming what is missing.
def test_refuses_without_its_salt_or_network(monkeypatch, capsys):
    steps = _Steps(monkeypatch, saved=[FIRST], blocks=[101])

    for argv, refusal in (
        ([], "run-and-verify: error: the following arguments are required: script, --salt, --network"),
        ([SCRIPT, "--network", "mainnet"], "run-and-verify: error: the following arguments are required: --salt"),
        ([SCRIPT, "--salt", "harbor_v1"], "run-and-verify: error: the following arguments are required: --network"),
    ):
        with pytest.raises(SystemExit) as raised:
            run_and_verify.main(argv)
        assert raised.value.code == 2
        assert refusal in capsys.readouterr().err.splitlines(), argv
    assert steps.calls == []


# Nothing is sent without --broadcast: the deploy is run-script's dry run, which deploys nothing, so the run stops after
# it, with nothing to check.
def test_a_run_without_broadcast_is_a_dry_run_of_the_deploy_and_stops_after_it(monkeypatch, capsys):
    steps = _Steps(monkeypatch, saved=[FIRST], blocks=[101])

    assert run_and_verify.main([*OPTIONS, "--local", "-vv"]) == 0
    assert steps.steps() == [("run-script", *OPTIONS, "--local")]
    assert _summary(capsys.readouterr().err)[0] == (
        f"⏸ run-script {SCRIPT}: a dry run, which deploys nothing, so nothing to check; batches saved for review: 1"
    )


# Without --broadcast a batch the local node does not hold is not run, and the run stops there; what the node holds is
# still checked.
def test_a_run_without_broadcast_runs_no_batch_the_node_does_not_hold(monkeypatch, capsys):
    steps = _Steps(monkeypatch, found=script_deploy.Deployed(RECORD, SENT, 80, [FIRST, SECOND]), blocks=[101])

    assert run_and_verify.main([*OPTIONS, "--local", "-vv"]) == 0
    assert steps.steps() == [_deploy_check(80)]
    assert _summary(capsys.readouterr().err)[2] == (
        f"⏸ run-batch {FIRST}: not run: run-batch sends, and the run has no --broadcast"
    )


# On a network each step runs without --local, the deploy with the account that signs it. The Safe's signers execute
# each batch, so none is run: each is searched for on the network and checked at its block.
def test_on_a_network_each_step_reads_the_network_and_no_batch_is_run(monkeypatch, capsys):
    deployed = script_deploy.Deployed(RECORD, SENT, 88, [FIRST, SECOND])
    steps = _Steps(monkeypatch, saved=[FIRST, SECOND], landed=deployed, held={FIRST: 95, SECOND: 97})

    assert run_and_verify.main(NETWORK) == 0
    assert steps.calls == [
        ("run-script", *OPTIONS, "--broadcast", "--account", "deployer"),
        ("verify-script", *OPTIONS, "--block", "88", "-vv"),
        ("search", str(FIRST), 88, "mainnet", False),
        ("verify-batch", str(FIRST), "--network", "mainnet", "--block", "95", "-vv"),
        ("search", str(SECOND), 95, "mainnet", False),
        ("verify-batch", str(SECOND), "--network", "mainnet", "--block", "97", "-vv"),
    ]
    assert f"      Command: none: on mainnet the Safe's signers execute it, from {FIRST} loaded in the Safe app" in (
        capsys.readouterr().err.splitlines()
    )


# On a network a batch the Safe's signers have not executed stops the run, which does not fail: it says what the
# signers do, and the command that, run again once they have, finds the batch and checks it. Later batches wait too.
def test_a_network_run_stops_at_a_batch_not_executed_naming_the_command_to_run_again(monkeypatch, capsys):
    steps = _Steps(monkeypatch, found=script_deploy.Deployed(RECORD, SENT, 80, [FIRST, SECOND]))

    assert run_and_verify.main(NETWORK) == 0
    assert [call[:2] for call in steps.calls] == [("verify-script", SCRIPT), ("search", str(FIRST))]
    printed = capsys.readouterr().err
    expected = [
        f"INFO  run-batch {FIRST}",
        f"      Command: none: on mainnet the Safe's signers execute it, from {FIRST} loaded in the Safe app",
        "      Waiting: mainnet does not hold this batch.",
        f"      How it knows: {BATCH_HOW}",
        f"      Next: the Safe's signers execute it; then run again: $ run-and-verify {' '.join(NETWORK)}",
    ]
    lines = printed.splitlines()
    start = lines.index(f"INFO  run-batch {FIRST}")
    assert lines[start : start + len(expected)] == expected
    assert _summary(printed, "mainnet")[-1] == f"⏸ run-batch {FIRST}: waiting for the Safe's signers to execute it"


# A local run ends with the command that does the same on the network, its account to be named; a network run does not.
def test_a_local_run_ends_with_the_command_that_does_the_same_on_the_network(monkeypatch, capsys):
    _Steps(monkeypatch, saved=[FIRST], blocks=[DEPLOYED + 1])

    run_and_verify.main(LOCAL)

    assert _summary(capsys.readouterr().err)[-1] == (
        f"On mainnet, the same: $ run-and-verify {' '.join(OPTIONS)} --broadcast --account <name> -vv"
    )

    _Steps(monkeypatch, saved=[FIRST], landed=script_deploy.Deployed(RECORD, SENT, 88, [FIRST]), held={FIRST: 95})
    run_and_verify.main(NETWORK)

    assert not any("On mainnet" in line for line in _summary(capsys.readouterr().err, "mainnet"))


SIGNER = "0x" + "99" * 20


def _signer_acts(monkeypatch, rises, blocks, head=100):
    """A node whose head is `head`, whose blocks hold the transactions `blocks` maps them to (`batch` where a block makes
    the batch's calls), and where owner() of the batch's first target is `SIGNER`, whose count of actions rises by one
    at each of `rises`: its transaction count and its Safe nonce alike. Each count read is recorded in `asked`, by the
    reading."""
    asked = []
    monkeypatch.setattr(run_and_verify.batch_execution, "head", lambda node: head)
    monkeypatch.setattr(run_and_verify.batch_execution, "owner", lambda node, contract, block: SIGNER)
    for reading in ("transaction_count", "safe_nonce"):

        def count(node, address, block, reading=reading):
            assert address == SIGNER
            asked.append(reading)
            return sum(1 for rise in rises if rise <= block)

        monkeypatch.setattr(run_and_verify.batch_execution, reading, count)
    monkeypatch.setattr(run_and_verify.batch_execution, "block_transactions", lambda node, block: blocks.get(block, []))
    monkeypatch.setattr(
        run_and_verify.batch_execution,
        "execution",
        lambda transactions, calls: ["0xe"] if transactions == ["batch"] else None,
    )
    return asked


# A batch is executed in the first block after the one given, up to the node's head, that makes its calls as
# verify-batch finds an execution. Only the blocks its signer acts in are searched, found by its count of actions: on
# the local node its transaction count, as run-batch sends each call from it; on a network its Safe's nonce. None when
# no such block makes the calls. How that is known names the blocks the signer acted in.
def test_executed_is_the_first_block_the_signer_acts_in_that_makes_the_batchs_calls(tmp_path, monkeypatch):
    file = tmp_path / f"{SCRIPT}_2026-12-04T10:00:00Z_SILVER@harbor_multisig.json"
    file.write_text(json.dumps({"transactions": [{"to": "0x" + "11" * 20, "value": "0", "data": "0x12345678"}]}))

    asked = _signer_acts(monkeypatch, [85, 92, 95], {92: ["other"], 95: ["batch"]})
    assert run_and_verify._executed(file, 90, "local", True) == (
        95,
        f"block 95 makes the batch's calls: the first block after 90 that does, of those {SIGNER}'s transaction count "
        "rises in",
    )
    assert set(asked) == {"transaction_count"}

    asked = _signer_acts(monkeypatch, [93], {93: ["batch"]})
    assert run_and_verify._executed(file, 90, "mainnet", False) == (
        93,
        f"block 93 makes the batch's calls: the first block after 90 that does, of those {SIGNER}'s Safe nonce rises in",
    )
    assert set(asked) == {"safe_nonce"}

    _signer_acts(monkeypatch, [85], {})
    assert run_and_verify._executed(file, 90, "local", True) == (
        None,
        f"no block after 90, up to the node's head at 100, makes the batch's calls; {SIGNER}'s transaction count rises "
        "in blocks: none",
    )

    _signer_acts(monkeypatch, [92, 96], {92: ["other"], 96: ["other"]})
    assert run_and_verify._executed(file, 90, "mainnet", False) == (
        None,
        f"no block after 90, up to the node's head at 100, makes the batch's calls; {SIGNER}'s Safe nonce rises in "
        "blocks: 92, 96",
    )
