"""Tests for bao-anvil: a local node forked from a network at a block or a transaction the command names, and the
local state folder made to describe it.

A block is a number, `latest` (the chain's head), a name the repo's fork-block registry holds (as forge prints it from
`script/ForkBlocks.s.sol`), a day, a date or a time. A day starts at 06:00 local time:
`--block today` is the last block before the start of today, so every run on a day forks the same block; `yesterday`
and `today-N` count days back from it, and a plain date is 06:00 on that date. A value with a time keeps its time. A
block means the state after it; `--before` gives the block before. A transaction means the state before it, as forge's
fork at a transaction does; `--after` applies it.

Hermetic: the entry runs in a made-up project folder, with `anvil`, `cast` and `forge` stubs on PATH that record each
command they are handed. The cast stub answers a time with FOUND_BLOCK, and a transaction with TRANSACTION_BLOCK, the
position STUB_INDEX gives (3 by default), and PREVIOUS as the transaction ahead of it. The forge stub answers the
registry's listing as forge does: one line of JSON on stdout whose logs hold the registry, or, when STUB_REFUSAL is set,
exit 1 and "Error: script failed: <the refusal>" on stderr.
"""

import json
import os
import subprocess
import sys
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from bao_base import anvil_fork

ANVIL = Path(sys.executable).parent / "bao-anvil"

FOUND_BLOCK = 26309019
TRANSACTION_BLOCK = 26204584
PREVIOUS = "0x" + "9" * 64
HASH = "0x" + "1" * 64
LISTED_TRANSACTION = "0xb8701591c0fa3ee44a9f42379d167261f70e0532f7c0cea6fcda26ef999df3db"
SECOND_TRANSACTION = "0x14ce80309b26d251b5e1e71c8aa03df677917cd627cf35b825767c97b3fcb84f"
DAY_STARTS_AT = time(6)
PACING = ["--retries", "100", "--fork-retry-backoff", "5000", "--compute-units-per-second", "50"]

# the registry the forge stub prints, as `forge script script/ForkBlocks.s.sol --json` prints a repo's
REGISTRY = {
    "blocks": {"shared-fork-block": 24699497, "usd-oracles-live": 26308489, "factory": 24046017},
    "transactions": {"btc-steth-exploit": LISTED_TRANSACTION, "eur-steth-exploit": SECOND_TRANSACTION},
}
LISTING = ["forge", "script", "script/ForkBlocks.s.sol", "--json"]

FORGE_ANSWERS = """if os.environ.get("STUB_REFUSAL"):
    print("Error: script failed: " + os.environ["STUB_REFUSAL"], file=sys.stderr)
    sys.exit(1)
registry = open(os.environ["STUB_REGISTRY"]).read()
print(json.dumps({"logs": [registry], "returns": {}, "success": True, "raw_logs": []}))
"""

NETWORK_FILE = {"saltPrefix": "harbor_v1", "writtenBy": "a mainnet run"}
EARLIER_LOCAL_FILE = {"saltPrefix": "harbor_v1", "writtenBy": "an earlier node"}
LOCAL_ONLY_FILE = {"saltPrefix": "pre1_3", "writtenBy": "an earlier node"}

STUB = """import json, os, sys
with open(os.environ["STUB_LOG"], "a") as log:
    log.write(json.dumps([{name!r}, *sys.argv[1:]]) + "\\n")
{body}"""

CAST_ANSWERS = f"""arguments = sys.argv[1:]
if arguments[0] == "find-block":
    print({FOUND_BLOCK})
elif arguments[0] == "tx" and arguments[2] == "blockNumber":
    print({TRANSACTION_BLOCK})
elif arguments[0] == "tx" and arguments[2] == "transactionIndex":
    print(os.environ.get("STUB_INDEX", "3"))
elif arguments[:2] == ["rpc", "eth_getTransactionByBlockNumberAndIndex"]:
    print(json.dumps({{"hash": "{PREVIOUS}"}}))
"""


def run(
    tmp_path: Path,
    *arguments: str,
    answer: str = "",
    zone: str | None = None,
    index: int = 3,
    registry: dict | None = REGISTRY,
    refusal: str | None = None,
    on_mainnet: bool = True,
) -> tuple[subprocess.CompletedProcess, Path, list[list[str]]]:
    """Run bao-anvil in a project folder whose fork-block registry is `registry`, with no script/ForkBlocks.s.sol for
    None, the listing refused with `refusal` when given, answering its question with `answer`, in the time zone `zone`,
    and return what it did, the local state folder, and each command the stubs were handed.

    deployments/mainnet holds one state file, or is not there where `on_mainnet` is false; deployments/local/mainnet
    holds an older copy of that file, a file of its own, and a batch folder."""
    project = tmp_path / "project"
    (project / "script").mkdir(parents=True)
    (project / "foundry.toml").write_text("[profile.default]\n")
    if registry is not None:
        (project / "script" / "ForkBlocks.s.sol").write_text("// the stub forge prints the registry\n")
    (tmp_path / "registry.json").write_text(json.dumps(registry or {}))
    network = project / "deployments" / "mainnet"
    local = project / "deployments" / "local" / "mainnet"
    (local / "batch").mkdir(parents=True)
    if on_mainnet:
        network.mkdir(parents=True)
        (network / "harbor_v1.state.json").write_text(json.dumps(NETWORK_FILE))
    (local / "harbor_v1.state.json").write_text(json.dumps(EARLIER_LOCAL_FILE))
    (local / "pre1_3.state.json").write_text(json.dumps(LOCAL_ONLY_FILE))
    (local / "batch" / "Deploy.json").write_text("{}")

    stubs = tmp_path / "stubs"
    stubs.mkdir()
    for name, body in (("anvil", ""), ("cast", CAST_ANSWERS), ("forge", FORGE_ANSWERS)):
        stub = stubs / name
        stub.write_text(f"#!{sys.executable}\n" + STUB.format(name=name, body=body))
        stub.chmod(0o755)

    log = tmp_path / "stub.log"
    environment = {
        **os.environ,
        "PATH": f"{stubs}{os.pathsep}{os.environ['PATH']}",
        "STUB_LOG": str(log),
        "STUB_INDEX": str(index),
        "STUB_REGISTRY": str(tmp_path / "registry.json"),
    }
    if refusal is not None:
        environment["STUB_REFUSAL"] = refusal
    if zone is not None:
        environment["TZ"] = zone
    done = subprocess.run(
        [str(ANVIL), *arguments],
        cwd=project,
        input=answer,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    commands = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    return done, local, commands


def anvil(commands: list[list[str]]) -> list[str]:
    """The arguments anvil was started with, the one time it was."""
    started = [command[1:] for command in commands if command[0] == "anvil"]
    assert len(started) == 1, commands
    return started[0]


def forked_at(commands: list[list[str]], network: str = "mainnet") -> list[str]:
    """The fork point anvil was started at: its arguments between the fork URL and impersonation, and the pacing."""
    arguments = anvil(commands)
    assert arguments[:3] == ["--fork-url", network, "--auto-impersonate"], arguments
    assert arguments[-len(PACING) :] == PACING, arguments
    return arguments[3 : -len(PACING)]


def state_files(local: Path) -> dict[str, dict]:
    return {file.name: json.loads(file.read_text()) for file in sorted(local.glob("*.json"))}


ON_MAINNET = ("--network", "mainnet", "--state", "keep")


# ── Blocks ────────────────────────────────────────────────────────────────────────────────────────


def test_a_block_number_forks_at_it(tmp_path):
    done, _, commands = run(tmp_path, *ON_MAINNET, "--block", "26_204_584")

    assert done.returncode == 0, done.stderr
    assert forked_at(commands) == ["--fork-block-number", "26204584"]
    assert "INFO  Forking mainnet at block 26204584" in done.stderr.splitlines(), done.stderr


def test_latest_forks_the_head(tmp_path):
    # anvil forks the head when given no block, and counts a negative block back from it
    for case, (arguments, fork_point, said) in enumerate(
        (
            ([], [], "Forking mainnet at the latest block"),
            (["--before"], ["--fork-block-number", "-1"], "Forking mainnet at the block before the latest"),
        )
    ):
        done, _, commands = run(tmp_path / str(case), *ON_MAINNET, "--block", "latest", *arguments)

        assert done.returncode == 0, done.stderr
        assert forked_at(commands) == fork_point, arguments
        assert f"INFO  {said}" in done.stderr.splitlines(), done.stderr


def test_before_a_block_forks_the_block_before_it(tmp_path):
    done, _, commands = run(tmp_path, *ON_MAINNET, "--block", "26204584", "--before")

    assert done.returncode == 0, done.stderr
    assert forked_at(commands) == ["--fork-block-number", "26204583"]
    assert "INFO  Forking mainnet at block 26204583, the block before 26204584" in done.stderr.splitlines(), done.stderr


def test_a_named_block_is_read_from_the_registry(tmp_path):
    # the registry is listed once, through forge, and no cast lookup is made
    for case, (name, block) in enumerate((("usd-oracles-live", "26308489"), ("factory", "24046017"))):
        done, _, commands = run(tmp_path / str(case), *ON_MAINNET, "--block", name)

        assert done.returncode == 0, done.stderr
        assert forked_at(commands) == ["--fork-block-number", block], name
        assert [command for command in commands if command[0] in ("forge", "cast")] == [LISTING], commands


def test_a_number_latest_or_a_hash_does_not_read_the_registry(tmp_path):
    # forge runs only for a value that may be a name
    for case, arguments in enumerate((["--block", "latest"], ["--block", "26_204_584"], ["--tx", HASH, "--after"])):
        done, _, commands = run(tmp_path / str(case), *ON_MAINNET, *arguments)

        assert done.returncode == 0, done.stderr
        assert [command for command in commands if command[0] == "forge"] == [], arguments


def test_a_registry_forge_refuses_stops_the_run_with_forges_error(tmp_path):
    refusal = "the fork-block registry names factory twice"
    done, _, commands = run(tmp_path, *ON_MAINNET, "--block", "factory", refusal=refusal)

    assert done.returncode == 1
    assert (
        f"      forge script script/ForkBlocks.s.sol failed: Error: script failed: {refusal}"
        in done.stderr.splitlines()
    ), done.stderr
    assert commands == [LISTING]


def test_a_name_in_a_repo_without_the_listing_script_is_refused_naming_none(tmp_path):
    done, _, commands = run(tmp_path, *ON_MAINNET, "--tx", "btc-steth-exploit", registry=None)

    assert done.returncode == 1
    assert (
        "      'btc-steth-exploit' is not a transaction hash or a transaction the fork-block registry names (none)"
        in done.stderr.splitlines()
    ), done.stderr
    assert commands == []


# ── Transactions ──────────────────────────────────────────────────────────────────────────────────


def test_a_transaction_means_the_state_before_it(tmp_path):
    # anvil forks at the state after a transaction: the state before one is the state after the transaction ahead of it
    # in its block, and for a block's first transaction the end of the block before. A hash, and two names the
    # registry gives.
    for case, (spec, transaction) in enumerate(
        ((HASH, HASH), ("btc-steth-exploit", LISTED_TRANSACTION), ("eur-steth-exploit", SECOND_TRANSACTION))
    ):
        done, _, commands = run(tmp_path / str(case), *ON_MAINNET, "--tx", spec)

        assert done.returncode == 0, done.stderr
        assert forked_at(commands) == ["--fork-transaction-hash", PREVIOUS], spec
        assert ["cast", "tx", transaction, "blockNumber", "--rpc-url", "mainnet"] in commands, commands
        assert (
            f"INFO  Forking mainnet after transaction {PREVIOUS}, just ahead of transaction {transaction}"
            in done.stderr.splitlines()
        ), done.stderr

    done, _, commands = run(tmp_path / "first", *ON_MAINNET, "--tx", HASH, index=0)

    assert done.returncode == 0, done.stderr
    assert forked_at(commands) == ["--fork-block-number", str(TRANSACTION_BLOCK - 1)]
    assert (
        f"INFO  Forking mainnet at block {TRANSACTION_BLOCK - 1}, the end of the block before transaction {HASH}"
        in done.stderr.splitlines()
    ), done.stderr


def test_after_a_transaction_applies_it(tmp_path):
    done, _, commands = run(tmp_path, *ON_MAINNET, "--transaction", "btc-steth-exploit", "--after")

    assert done.returncode == 0, done.stderr
    assert forked_at(commands) == ["--fork-transaction-hash", LISTED_TRANSACTION]
    assert [command for command in commands if command[0] == "cast"] == []
    assert f"INFO  Forking mainnet after transaction {LISTED_TRANSACTION}" in done.stderr.splitlines(), done.stderr


# ── What a run needs ──────────────────────────────────────────────────────────────────────────────


def test_a_block_or_a_transaction_is_required(tmp_path):
    for case, arguments in enumerate(([], ["--block", "latest", "--tx", HASH])):
        done, _, commands = run(tmp_path / str(case), *ON_MAINNET, *arguments)

        assert done.returncode == 1, arguments
        assert "      give --block or --tx, one of them: the node forks at it" in done.stderr.splitlines(), done.stderr
        assert commands == [], arguments


def test_a_network_is_required(tmp_path):
    done, _, commands = run(tmp_path, "--block", "latest", "--state", "keep")

    assert done.returncode == 2
    assert "anvil: error: the following arguments are required: --network" in done.stderr.splitlines(), done.stderr
    assert commands == []


def test_a_value_that_is_not_a_block_day_date_or_time_is_refused(tmp_path):
    done, _, commands = run(tmp_path, *ON_MAINNET, "--block", "someday", zone="Europe/London")

    assert done.returncode == 1
    assert (
        "      'someday' is not a block number, latest, a block the fork-block registry names (shared-fork-block, "
        "usd-oracles-live, factory), today, yesterday, today-N, a date (2026-07-04, 4-Jul-2026, Jul-4-2026) or a time "
        "(2025-12-01T12:00:00Z)"
    ) in done.stderr.splitlines(), done.stderr
    assert commands == [LISTING]

    done, _, commands = run(tmp_path / "tx", *ON_MAINNET, "--tx", "0x1234")

    assert done.returncode == 1
    assert (
        "      '0x1234' is not a transaction hash or a transaction the fork-block registry names (btc-steth-exploit, "
        "eur-steth-exploit)"
    ) in done.stderr.splitlines(), done.stderr
    assert commands == [LISTING]


# ── Days, dates and times ─────────────────────────────────────────────────────────────────────────


def zone_where_the_hour_is_now(hour: int) -> str:
    """A zone in which the local time is now in the given hour. The Etc/GMT zones keep no summer time and span every
    whole-hour offset from -12 to +14, so one of them is at any hour at any moment. (Their sign is inverted: Etc/GMT-9
    is nine hours ahead of UTC.)"""
    offset = (hour - datetime.now(timezone.utc).hour) % 24
    if offset > 14:
        offset -= 24
    return "Etc/GMT" if offset == 0 else f"Etc/GMT{-offset:+d}"


def start_of_day(zone: str, day) -> int:
    """The second at which a day began in a zone, as anvil hands it to `cast find-block`."""
    return int(datetime.combine(day, DAY_STARTS_AT, tzinfo=ZoneInfo(zone)).timestamp())


def found_block_from(commands: list[list[str]], second: int) -> None:
    """Assert that the block before `second` was looked up, and the node forked at the block the lookup answered."""
    assert commands[0] == ["cast", "find-block", str(second), "--rpc-url", "mainnet"], commands
    assert forked_at(commands) == ["--fork-block-number", str(FOUND_BLOCK)], commands


def test_today_is_the_last_block_before_six_this_morning(tmp_path):
    # In a zone where it is now midday, today began at 06:00 on today's date there
    zone = zone_where_the_hour_is_now(12)
    done, _, commands = run(tmp_path, *ON_MAINNET, "--block", "today", zone=zone)

    assert done.returncode == 0, done.stderr
    found_block_from(commands, start_of_day(zone, datetime.now(ZoneInfo(zone)).date()))


def test_before_six_in_the_morning_today_is_the_day_that_began_yesterday(tmp_path):
    # In a zone where it is now 03:00, the day that began at 06:00 yesterday is still today
    zone = zone_where_the_hour_is_now(3)
    done, _, commands = run(tmp_path, *ON_MAINNET, "--block", "today", zone=zone)

    assert done.returncode == 0, done.stderr
    found_block_from(commands, start_of_day(zone, datetime.now(ZoneInfo(zone)).date() - timedelta(days=1)))


def test_yesterday_and_today_minus_n_count_days_back_from_today(tmp_path):
    zone = zone_where_the_hour_is_now(12)
    today = datetime.now(ZoneInfo(zone)).date()

    for spec, days_back in (("yesterday", 1), ("today-1", 1), ("today-7", 7)):
        done, _, commands = run(tmp_path / spec, *ON_MAINNET, "--block", spec, zone=zone)

        assert done.returncode == 0, done.stderr
        found_block_from(commands, start_of_day(zone, today - timedelta(days=days_back)))


def test_a_plain_date_starts_at_six_in_the_morning_local_time(tmp_path):
    # London keeps summer time in July, so 06:00 there is 05:00 UTC: the time is local, not UTC
    for spec in ("2026-07-04", "4-Jul-2026", "Jul-4-2026"):
        done, _, commands = run(tmp_path / spec, *ON_MAINNET, "--block", spec, zone="Europe/London")

        assert done.returncode == 0, done.stderr
        found_block_from(commands, start_of_day("Europe/London", datetime(2026, 7, 4).date()))
        assert (
            f"INFO  Forking mainnet at block {FOUND_BLOCK}, the last block before 2026-07-04 06:00 +0100"
            in done.stderr.splitlines()
        ), done.stderr


def test_a_time_keeps_its_time(tmp_path):
    done, _, commands = run(tmp_path, *ON_MAINNET, "--block", "2025-12-01T12:00:00Z", zone="Europe/London")

    assert done.returncode == 0, done.stderr
    found_block_from(commands, int(datetime(2025, 12, 1, 12, tzinfo=timezone.utc).timestamp()))


def test_a_time_in_the_future_is_refused(tmp_path):
    done, _, commands = run(tmp_path, *ON_MAINNET, "--block", "2099-01-01", zone="Europe/London")

    assert done.returncode == 1
    assert "      2099-01-01 06:00 +0000 is in the future" in done.stderr.splitlines(), done.stderr
    assert commands == []


# ── What anvil is started with ────────────────────────────────────────────────────────────────────


def test_the_provider_is_paced_unless_pacing_is_given(tmp_path):
    # A burst of requests to the provider is refused (HTTP 429), and the one request that fails reverts whatever needed
    # it: anvil's requests are paced and retried. Any of the pacing options, or --no-rate-limit, replaces all three.
    for case, given in enumerate(
        (["--retries", "5"], ["--fork-retry-backoff", "1"], ["--compute-units-per-second=9"], ["--no-rate-limit"])
    ):
        done, _, commands = run(tmp_path / str(case), *ON_MAINNET, "--block", "latest", *given)

        assert done.returncode == 0, done.stderr
        assert anvil(commands) == ["--fork-url", "mainnet", "--auto-impersonate", *given], given


def test_anvil_options_are_passed_on(tmp_path):
    done, _, commands = run(tmp_path, *ON_MAINNET, "--block", "latest", "--port", "8546", "--silent")

    assert done.returncode == 0, done.stderr
    assert anvil(commands) == ["--fork-url", "mainnet", "--auto-impersonate", *PACING, "--port", "8546", "--silent"]


def test_a_node_that_mines_on_a_timer_is_never_started(tmp_path):
    # run-batch mines each batch into one block, and refuses a node that mines on a timer
    for case, given in enumerate((["--block-time", "3"], ["-b", "3"], ["--block-time=3"])):
        done, _, commands = run(tmp_path / str(case), *ON_MAINNET, "--block", "latest", *given)

        assert done.returncode == 1, given
        assert (
            "      --block-time: a node that mines on a timer can mine a block while run-batch sends a batch, and "
            "run-batch refuses one"
        ) in done.stderr.splitlines(), done.stderr
        assert commands == [], given


# ── The local state folder ────────────────────────────────────────────────────────────────────────


def test_empty_removes_the_local_state_files_and_batches(tmp_path):
    done, local, commands = run(tmp_path, "--network", "mainnet", "--block", "factory", "--state", "empty")

    assert done.returncode == 0, done.stderr
    assert state_files(local) == {}
    assert not (local / "batch").exists()
    anvil(commands)


def test_copy_replaces_the_local_state_files_with_the_networks(tmp_path):
    # mainnet's file replaces the older copy, the file mainnet has no counterpart of goes, and so do the batches: a
    # state file an earlier node left records contracts the new node does not hold
    done, local, commands = run(tmp_path, "--network", "mainnet", "--block", "latest", "--state", "copy")

    assert done.returncode == 0, done.stderr
    assert state_files(local) == {"harbor_v1.state.json": NETWORK_FILE}
    assert not (local / "batch").exists()
    anvil(commands)


def test_keep_leaves_the_local_state_folder_as_it_is(tmp_path):
    done, local, commands = run(tmp_path, "--network", "mainnet", "--block", "latest", "--state", "keep")

    assert done.returncode == 0, done.stderr
    assert state_files(local) == {"harbor_v1.state.json": EARLIER_LOCAL_FILE, "pre1_3.state.json": LOCAL_ONLY_FILE}
    assert (local / "batch" / "Deploy.json").exists()
    anvil(commands)


# The command names the folder it changed, and the folder it copied, by their full paths, so a node started from
# another project's folder shows in what it says.
def test_the_folder_changed_is_named_by_its_full_path(tmp_path):
    done, local, _ = run(tmp_path, "--network", "mainnet", "--block", "latest", "--state", "copy")

    copied = f"INFO  Made {local}/ a copy of {local.parents[1] / 'mainnet'}/'s 1 state files, its batch folder cleared"
    assert copied in done.stderr.splitlines(), done.stderr


# A project whose folder for the network holds no state file has nothing to copy: the run is refused, naming that folder
# by its full path, before the local state folder is changed or a node started. The option and the typed answer alike.
def test_copy_is_refused_where_the_network_has_no_state_files(tmp_path):
    for case, (arguments, answer) in enumerate(((["--state", "copy"], ""), ([], "copy\n"))):
        done, local, commands = run(
            tmp_path / str(case),
            "--network",
            "mainnet",
            "--block",
            "latest",
            *arguments,
            answer=answer,
            on_mainnet=False,
        )

        assert done.returncode == 1, arguments
        network = local.parents[1] / "mainnet"
        assert (
            f"      {network}/ holds no state file to copy into {local}/: the node was not started"
            in done.stderr.splitlines()
        ), done.stderr
        assert state_files(local) == {
            "harbor_v1.state.json": EARLIER_LOCAL_FILE,
            "pre1_3.state.json": LOCAL_ONLY_FILE,
        }, arguments
        assert (local / "batch" / "Deploy.json").exists(), arguments
        assert commands == [], arguments


def test_without_state_the_question_is_asked_and_nothing_starts_without_an_answer(tmp_path):
    # There is no default answer: only the one starting the node knows what its block holds of the deployments.
    project = tmp_path / "answered" / "project"
    question = (
        f"{project}/deployments/local/mainnet/ must describe the node: empty it, copy {project}/deployments/mainnet/'s "
        "state files into it, or keep it? [empty/copy/keep] "
    )
    done, local, commands = run(tmp_path / "answered", "--network", "mainnet", "--block", "latest", answer="copy\n")

    assert done.returncode == 0, done.stderr
    assert question in done.stdout, done.stdout
    assert state_files(local) == {"harbor_v1.state.json": NETWORK_FILE}
    anvil(commands)

    for case, (answer, refusal) in enumerate(
        (
            ("", "      no answer: the node was not started. --state empty|copy|keep answers without asking"),
            ("yes\n", "      'yes' is not empty, copy or keep: the node was not started"),
        )
    ):
        done, local, commands = run(tmp_path / str(case), "--network", "mainnet", "--block", "latest", answer=answer)

        assert done.returncode == 1, answer
        assert refusal in done.stderr.splitlines(), done.stderr
        assert state_files(local) == {
            "harbor_v1.state.json": EARLIER_LOCAL_FILE,
            "pre1_3.state.json": LOCAL_ONLY_FILE,
        }, answer
        assert commands == [], answer


# ── Whether the local state folder describes the node ─────────────────────────────────────────────

ON_MAINNET_PROXY = "0x" + "e1" * 20
EMPTIER_PROXY = "0x" + "a1" * 20
EMPTIER = "0x0Dab60d41dB6F37e99f3e1c03a64EE0b76c0AF0C"
EMPTIER_LIBRARY = "0x" + "1b" * 20


def _describes(
    tmp_path: Path, monkeypatch, held: set[str], network_recorded: bool = True
) -> tuple[str | None, Path, list[list[str]]]:
    """`local_state_refusal` run from `tmp_path` on a node holding code at `held`, for a local folder recording what
    the network's folder records, the proxy SILVER::minter, and a proxy, an implementation and a library of its own;
    with the local folder, and each command cast was handed. The network's folder is not there where
    `network_recorded` is false."""
    monkeypatch.chdir(tmp_path)
    source, local = tmp_path / "deployments" / "mainnet", tmp_path / "deployments" / "local" / "mainnet"
    on_mainnet = {"proxies": {"SILVER::minter": {"address": ON_MAINNET_PROXY}}, "implementations": {}, "libraries": {}}
    local.mkdir(parents=True)
    if network_recorded:
        source.mkdir(parents=True)
        (source / "harbor_v1.state.json").write_text(json.dumps(on_mainnet))
    (local / "harbor_v1.state.json").write_text(
        json.dumps(
            {
                "proxies": {**on_mainnet["proxies"], "SILVER::emptier": {"address": EMPTIER_PROXY}},
                "implementations": {
                    EMPTIER: {"label": "Minter_v2_Emptier(2026-12)", "contractType": "Minter_v2_Emptier"}
                },
                "libraries": {EMPTIER_LIBRARY: {"contractType": "EmptierLib"}},
            }
        )
    )
    commands: list[list[str]] = []

    def cast(command: list[str], **_: object) -> subprocess.CompletedProcess:
        commands.append(command)
        code = "0x6080" if command[2].lower() in {address.lower() for address in held} else "0x"
        return subprocess.CompletedProcess(command, 0, stdout=f"{code}\n", stderr="")

    monkeypatch.setattr(anvil_fork.subprocess, "run", cast)
    return anvil_fork.local_state_refusal(local, source), local, commands


# A local folder describes the node when the node holds code at each contract the folder records and the network's
# state files do not: those, and only those, are asked about, so a fresh copy costs no request.
def test_a_local_folder_describes_the_node_that_holds_each_contract_only_it_records(tmp_path, monkeypatch):
    refusal, _, commands = _describes(tmp_path, monkeypatch, {EMPTIER_PROXY, EMPTIER, EMPTIER_LIBRARY})

    assert refusal is None
    assert commands == [
        ["cast", "code", address, "--rpc-url", "local"] for address in (EMPTIER_PROXY, EMPTIER, EMPTIER_LIBRARY)
    ]


# A local folder recording contracts the node holds no code at is refused, naming the folder by its full path, each
# contract by its file, its kind, its key or label (its type where it has no label) and its address, and the command
# that starts a node the folder describes, whole, as typed from here, the block to fork at for the person to name.
def test_a_local_folder_recording_contracts_the_node_lacks_is_refused_naming_each(tmp_path, monkeypatch):
    refusal, local, _ = _describes(tmp_path, monkeypatch, set())

    assert refusal is not None
    *found, start = refusal.splitlines()
    assert found == [
        f"{local}/ does not describe the local node, which holds no code at these contracts it records:",
        f"  harbor_v1.state.json: the proxy SILVER::emptier at {EMPTIER_PROXY}",
        f"  harbor_v1.state.json: the implementation Minter_v2_Emptier(2026-12) at {EMPTIER}",
        f"  harbor_v1.state.json: the library EmptierLib at {EMPTIER_LIBRARY}",
    ]
    said = "  To start a node this folder describes: "
    assert start.startswith(said), start
    run, *command = start.removeprefix(said).split()
    assert (tmp_path / run).resolve() == Path(__file__).resolve().parents[2] / "run", run
    assert command == ["anvil", "--network", "mainnet", "--block", "<block>", "--state", "copy"], start


# Where the network has no state files there is nothing to copy, and an empty folder describes a fresh node: the command
# the refusal ends with empties it.
def test_the_refusal_says_to_empty_the_folder_where_the_network_has_no_state_files(tmp_path, monkeypatch):
    refusal, _, _ = _describes(tmp_path, monkeypatch, set(), network_recorded=False)

    assert refusal is not None
    start = refusal.splitlines()[-1]
    assert start.endswith("run anvil --network mainnet --block <block> --state empty"), start


# The node stamps each new block 1 second after the last, whatever the wall clock, asked through cast: its clock then
# moves by its blocks, by the least that keeps each block's time after the last's, and a price feed the fork holds,
# which nothing updates on the node, stays as fresh as the fork found it for as long as it can.
def test_stamp_blocks_apart_asks_the_node_for_a_block_every_second(monkeypatch):
    asked = []

    def answer(command, **_):
        asked.append(command)
        return subprocess.CompletedProcess(command, 0, stdout="null\n", stderr="")

    monkeypatch.setattr(anvil_fork.subprocess, "run", answer)

    anvil_fork.stamp_blocks_apart("local")

    assert asked == [["cast", "rpc", "anvil_setBlockTimestampInterval", "1", "--rpc-url", "local"]]
