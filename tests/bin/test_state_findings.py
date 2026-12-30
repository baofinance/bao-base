"""What a state file takes from the record, and the hand-over to the Solidity writer."""

from __future__ import annotations

import json
import logging
import subprocess
from dataclasses import replace

import pytest

from bao_base import state_findings
from bao_base.deployment_baselines import Baseline, key, write_baselines

MINTER = "0x00000000000000000000000000000000000000aa"
CONFIG = "0x00000000000000000000000000000000000000c0"
INNER = "0x00000000000000000000000000000000000000c1"
SIZING = "0x00000000000000000000000000000000000000c2"


def _baseline(address: str, contract: str, source: str, libraries: dict[str, str] | None = None) -> Baseline:
    return Baseline(
        chainId=1,
        chain="mainnet",
        address=address,
        contractType=contract,
        source=source,
        stateFiles=["deployments/mainnet/harbor_v1.state.json"],
        commit="a" * 40,
        commitTimestamp="2025-12-19T20:00:00Z",
        deployBlock=24000000,
        deployTimestamp="2025-12-19T21:38:23Z",
        creationBytecodeKeccak256="b" * 64,
        compiler="0.8.30+commit.73712a01",
        settings={},
        sources={},
        submodules={},
        libraries=libraries or {},
        constructorArguments="",
    )


def _record(*baselines: Baseline) -> dict[str, Baseline]:
    return {key(b.chainId, b.address): b for b in baselines}


def _document(implementations: dict | None = None, libraries: dict | None = None) -> dict:
    return {
        "schemaVersion": 1,
        "network": "mainnet",
        "chainId": 1,
        "implementations": implementations or {},
        "libraries": libraries or {},
        "proxies": {},
    }


# The Minter in the remapped form, its libraries not recorded; its record linking two libraries, out of order.
_MINTER_ENTRY = {"proxy": "ETH::minter", "contractSource": "@harbor/minter/Minter_v1.sol", "contractType": "Minter_v1"}
_MINTER_RECORD = _baseline(
    MINTER,
    "Minter_v1",
    "src/minter/Minter_v1.sol",
    {
        "src/minter/library/Sizing.sol:Sizing": SIZING.upper().replace("0X", "0x"),
        "src/minter/library/Config_v1.sol:Config_v1": CONFIG,
    },
)


def _never(address, *_):
    """A creation finder that fails the test: `complete`'s, which is also told the network, and the one it hands on."""
    raise AssertionError(f"the chain was asked about {address}")


def test_an_implementation_takes_the_records_source_contract_and_libraries():
    found = state_findings.findings(
        _document({MINTER: _MINTER_ENTRY}, {CONFIG: {}, SIZING: {}}), _record(_MINTER_RECORD), _never
    )

    assert found.implementations == {
        MINTER: {
            "contractSource": "src/minter/Minter_v1.sol",
            "contractType": "Minter_v1",
            "libraries": [CONFIG, SIZING],
        }
    }


def test_a_complete_implementation_takes_nothing():
    # The record's source, and the same libraries in another case and order.
    entry = {**_MINTER_ENTRY, "contractSource": "src/minter/Minter_v1.sol", "libraries": [SIZING.upper(), CONFIG]}
    entry["libraries"][0] = SIZING.upper().replace("0X", "0x")
    libraries = {CONFIG: {"libraries": []}, SIZING: {"libraries": []}}
    found = state_findings.findings(_document({MINTER: entry}, libraries), _record(_MINTER_RECORD), _never)

    assert not found
    assert found.problems == []


def test_libraries_a_deploy_recorded_that_differ_from_the_code_are_a_problem_and_kept():
    entry = {**_MINTER_ENTRY, "contractSource": "src/minter/Minter_v1.sol", "libraries": [CONFIG]}
    found = state_findings.findings(
        _document({MINTER: entry}, {CONFIG: {}, SIZING: {}}), _record(_MINTER_RECORD), _never
    )

    assert found.implementations == {}
    assert found.problems == [f"{MINTER} records the libraries {[CONFIG]}, and its code links {[CONFIG, SIZING]}"]


def test_an_entry_the_record_has_not_proved_is_left_as_it_is():
    found = state_findings.findings(_document({MINTER: _MINTER_ENTRY}), _record(), _never)
    assert not found


def test_each_linked_library_is_added_with_its_creation_and_the_links_its_record_proves():
    # Config_v1 is proved and links Inner, which is not proved: both are added, Inner without links. Each creation is
    # searched for near the time of what links it.
    config = _baseline(CONFIG, "Config_v1", "src/minter/library/Config_v1.sol", {"src/lib/Inner.sol:Inner": INNER})
    record = replace(_MINTER_RECORD, libraries={"src/minter/library/Config_v1.sol:Config_v1": CONFIG})
    asked = []

    def created(address, estimate):
        asked.append((address, estimate))
        return "2025-12-16T13:04:59Z"

    found = state_findings.findings(_document({MINTER: _MINTER_ENTRY}), _record(record, config), created)

    assert found.libraries == {
        CONFIG: {
            "contractSource": "src/minter/library/Config_v1.sol",
            "contractType": "Config_v1",
            "deploymentTime": "2025-12-16T13:04:59Z",
            "libraries": [INNER],
        },
        INNER: {
            "contractSource": "src/lib/Inner.sol",
            "contractType": "Inner",
            "deploymentTime": "2025-12-16T13:04:59Z",
        },
    }
    assert sorted(asked) == [(CONFIG, "2025-12-19T21:38:23Z"), (INNER, "2025-12-19T21:38:23Z")]


def test_a_library_the_chain_shows_no_creation_of_is_a_problem():
    record = replace(_MINTER_RECORD, libraries={"src/minter/library/Config_v1.sol:Config_v1": CONFIG})
    found = state_findings.findings(_document({MINTER: _MINTER_ENTRY}), _record(record), lambda a, e: None)

    assert found.libraries == {}
    assert found.problems == [f"{CONFIG} (Config_v1) is linked, and the chain shows no creation of it"]


def test_a_held_library_with_no_links_recorded_takes_the_records_and_keeps_its_time():
    config = _baseline(CONFIG, "Config_v1", "src/minter/library/Config_v1.sol", {"src/lib/Inner.sol:Inner": INNER})
    held = {
        CONFIG: {
            "contractSource": "src/minter/library/Config_v1.sol",
            "contractType": "Config_v1",
            "deploymentTime": "2025-12-16T13:04:59Z",
        },
        INNER: {
            "contractSource": "src/lib/Inner.sol",
            "contractType": "Inner",
            "deploymentTime": "2025-12-16T13:04:47Z",
        },
    }
    found = state_findings.findings(_document(libraries=held), _record(config), _never)

    assert found.libraries == {CONFIG: {**held[CONFIG], "libraries": [INNER]}}


class _Run:
    """Stands in for the writer's process: records the command and where it ran, and answers `returncode`."""

    def __init__(self, returncode=0):
        self.returncode = returncode
        self.calls = []

    def __call__(self, command, **kwargs):
        self.calls.append((command, kwargs["cwd"]))
        return subprocess.CompletedProcess(command, self.returncode, stdout="out\n", stderr="err\n")


def test_write_hands_the_findings_to_the_solidity_writer_offline(tmp_path):
    state_file = tmp_path / "deployments" / "mainnet" / "harbor_v1.state.json"
    found = state_findings.Findings(implementations={MINTER: {"contractSource": "src/M.sol"}})
    run = _Run()

    state_findings.write(tmp_path, state_file, found, run)

    handed = tmp_path / "tmp" / "harbor_v1.state.json.findings.json"
    assert json.loads(handed.read_text()) == {"implementations": found.implementations, "libraries": {}, "proxies": {}}
    command, cwd = run.calls[0]
    assert cwd == tmp_path
    assert command[:2] == ["forge", "script"]
    assert command[2].endswith("script/deployment/StateFileUpdate.s.sol")
    assert command[3:] == ["--sig", "run(string,string)", str(state_file), str(handed), "--ffi"]
    assert "--rpc-url" not in command


def test_a_writer_that_fails_stops_with_its_output(tmp_path):
    found = state_findings.Findings(implementations={MINTER: {}})
    with pytest.raises(RuntimeError, match="failed:\nout\nerr"):
        state_findings.write(tmp_path, tmp_path / "x.state.json", found, _Run(returncode=1))


@pytest.fixture
def repo(tmp_path):
    """A repository with no state file, a local node's state file git ignores, and `add` to add tracked ones."""
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / ".gitignore").write_text("deployments/local*/\n")
    local = tmp_path / "deployments" / "local" / "mainnet" / "harbor_v1.state.json"
    local.parent.mkdir(parents=True)
    local.write_text(json.dumps(_document({MINTER: _MINTER_ENTRY})))
    return tmp_path


def _add(repo, name, document):
    path = repo / "deployments" / "mainnet" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document))
    return path


@pytest.mark.parametrize("files", [0, 1, 2])
def test_the_state_files_are_those_git_does_not_ignore(repo, files):
    names = [f"s{i}.state.json" for i in range(files)]
    for name in names:
        _add(repo, name, _document())
    assert [path.name for path in state_findings.state_files(repo)] == names


def _done() -> dict:
    return {**_document(), "schemaVersion": 2}


def test_complete_writes_each_incomplete_file_and_says_so(repo, caplog):
    _add(repo, "done.state.json", _done())
    _add(repo, "harbor_v1.state.json", _document({MINTER: _MINTER_ENTRY}))
    record = replace(_MINTER_RECORD, libraries={"src/minter/library/Config_v1.sol:Config_v1": CONFIG})
    run = _Run()
    caplog.set_level(logging.INFO)

    problems = state_findings.complete(
        repo,
        _record(record),
        lambda address, network, estimate: f"on {network}",
        _no_events,
        _no_source,
        run,
    )

    assert problems == []
    assert [call[0][5] for call in run.calls] == [str(repo / "deployments" / "mainnet" / "harbor_v1.state.json")]
    assert caplog.messages == [
        "  deployments/mainnet/harbor_v1.state.json: completed 1 implementation(s), 1 library, 0 proxies' implementations"
    ]


def test_a_schema_1_file_with_nothing_to_add_is_rewritten_in_the_newest(repo):
    _add(repo, "old.state.json", _document())
    run = _Run()

    state_findings.complete(repo, _record(), _never, _no_events, _no_source, run)

    assert [call[0][5] for call in run.calls] == [str(repo / "deployments" / "mainnet" / "old.state.json")]


def _no_events(*_):
    raise AssertionError("no proxy to ask about")


def _no_source(*_):
    raise AssertionError("no implementation without an entry to ask Etherscan about")


V2 = "0x00000000000000000000000000000000000000bb"
PAUSER = "0x00000000000000000000000000000000000000d8"
STUB = "0x00000000000000000000000000000000000000ee"


def _hand_edited() -> dict:
    """Schema 1: the Minter's proxy deployed with v1, its one `implementation` set to v2 by hand; a pool still on its
    deploy's."""
    document = _document({MINTER: {**_MINTER_ENTRY, "deploymentTime": "2025-12-19T21:38:23Z"}})
    document["implementations"][V2] = {
        **_MINTER_ENTRY,
        "contractType": "Minter_v2",
        "deploymentTime": "2026-03-24T16:44:59Z",
    }
    document["implementations"]["0x00000000000000000000000000000000000000dd"] = {
        "proxy": "ETH::pool",
        "contractSource": "src/Pool.sol",
        "contractType": "Pool",
        "deploymentTime": "2025-12-19T21:38:23Z",
    }
    document["proxies"] = {
        "ETH::minter": {"address": "0x1111", "implementation": V2, "deploymentTime": "2025-12-19T21:38:23Z"},
        "ETH::pool": {
            "address": "0x2222",
            "implementation": "0x00000000000000000000000000000000000000DD",
            "deploymentTime": "2025-12-19T21:38:23Z",
        },
    }
    return document


_EVENTS = {
    "0x1111": [(MINTER, "2025-12-19T21:38:35Z"), (V2, "2026-03-24T16:46:35Z")],
    "0x2222": [("0x00000000000000000000000000000000000000dd", "2025-12-19T21:38:35Z")],
}


def test_a_hand_edited_proxy_takes_the_implementations_its_events_name_from_its_deploys(repo):
    # The deploy's entry keeps its recorded time; each later one takes its block's. The pool ran only its deploy's.
    _add(repo, "harbor_v1.state.json", _hand_edited())
    run = _Run()

    problems = state_findings.complete(
        repo, _record(), _never, lambda proxy, network, chain_id: _EVENTS[proxy], _no_source, run
    )

    assert problems == []
    handed = json.loads((repo / "tmp" / "harbor_v1.state.json.findings.json").read_text())
    assert handed["proxies"] == {
        "ETH::minter": [
            {"address": MINTER, "since": "2025-12-19T21:38:23Z"},
            {"address": V2, "since": "2026-03-24T16:46:35Z"},
        ]
    }


def test_a_file_whose_rewrite_would_drop_a_later_implementation_is_not_rewritten(repo):
    # The events do not name v2 after the deploy's: schema 2 would keep v1 alone, so the file stays as it is, and the
    # run says why.
    _add(repo, "harbor_v1.state.json", _hand_edited())
    run = _Run()

    events = {**_EVENTS, "0x1111": [(MINTER, "2025-12-19T21:38:35Z")]}
    problems = state_findings.complete(
        repo, _record(), _never, lambda proxy, network, chain_id: events[proxy], _no_source, run
    )

    assert run.calls == []
    assert problems == [
        "deployments/mainnet/harbor_v1.state.json: not rewritten: 1 proxies record an implementation their Upgraded"
        " events do not name after their deploy's (ETH::minter)"
    ]


def _schema_2_proxy(recorded: list[str]) -> dict:
    document = _done()
    document["proxies"] = {
        "ETH::minter": {
            "address": "0x1111",
            "implementationHistory": [{"address": a, "since": "2025-12-19T21:38:23Z"} for a in recorded],
            "deploymentTime": "2025-12-19T21:38:23Z",
        }
    }
    return document


@pytest.mark.parametrize(
    "created_on", [MINTER, STUB], ids=["created on the deploy's", "created on the stub, replaced with no event"]
)
def test_the_history_is_the_deploys_then_each_later_event_keeping_a_return_to_an_earlier_one(created_on):
    # The creation's event is passed over; then the pauser, and the deploy's again.
    events = [(created_on, "t0"), (PAUSER, "t1"), (MINTER, "t2")]
    found = state_findings.findings(_schema_2_proxy([MINTER]), _record(), _never, lambda proxy: events)

    assert found.proxies == {
        "ETH::minter": [
            {"address": MINTER, "since": "2025-12-19T21:38:23Z"},
            {"address": PAUSER, "since": "t1"},
            {"address": MINTER, "since": "t2"},
        ]
    }


def test_a_proxy_whose_events_match_its_list_takes_nothing():
    found = state_findings.findings(
        _schema_2_proxy([MINTER, V2]), _record(), _never, lambda proxy: [(STUB, "t0"), (V2, "t1")]
    )
    assert not found


def _with_v2_recorded(document: dict) -> dict:
    document["implementations"] = {V2: {"proxy": "ETH::minter", "contractType": "Minter_v2"}}
    return document


@pytest.mark.parametrize(
    ("events", "problem"),
    [
        ([], "ETH::minter has no Upgraded event, and a proxy's creation emits one"),
        (
            [(V2, "t0")],
            f"ETH::minter's creation names {V2}, an implementation recorded for it other than {MINTER}, which its"
            " deploy installed",
        ),
        (
            [(MINTER, "t0"), (PAUSER, "t1")],
            f"ETH::minter records {[MINTER, V2]}, and its Upgraded events name {[MINTER, PAUSER]}",
        ),
    ],
    ids=["no events", "created on another recorded implementation", "a recorded one not named in its place"],
)
def test_events_that_contradict_the_record_are_a_problem(events, problem):
    found = state_findings.findings(
        _with_v2_recorded(_schema_2_proxy([MINTER, V2])), _record(), _never, lambda proxy: events
    )
    assert found.proxies == {}
    assert found.problems == [problem]


# The file and contract Etherscan's verified source names for the pauser, and its creation.
_PAUSER_SOURCE = ("src/BaoPauser_v1.sol", "BaoPauser_v1")
_PAUSER_CREATED = "2025-12-16T13:04:59Z"


@pytest.mark.parametrize(
    ("recorded", "estimate"),
    [([MINTER, PAUSER], "2025-12-19T21:38:23Z"), ([MINTER], "2026-03-21T14:43:11Z")],
    ids=["in its list", "added from its events"],
)
def test_an_implementation_a_proxy_runs_with_no_entry_takes_its_verified_source_and_creation(recorded, estimate):
    # The Minter has an entry and the pauser none. The pauser's entry is for the one proxy that runs it, with the file
    # and contract Etherscan names, and the creation the chain shows, searched for from when the proxy took it.
    document = _schema_2_proxy(recorded)
    document["implementations"] = {MINTER: _MINTER_ENTRY}
    asked = []

    def created(address, near):
        asked.append((address, near))
        return _PAUSER_CREATED

    found = state_findings.findings(
        document,
        _record(),
        created,
        lambda proxy: [(STUB, "t0"), (PAUSER, "2026-03-21T14:43:11Z")],
        {PAUSER: _PAUSER_SOURCE}.get,
    )

    assert found.implementations == {
        PAUSER: {
            "proxy": "ETH::minter",
            "contractSource": "src/BaoPauser_v1.sol",
            "contractType": "BaoPauser_v1",
            "deploymentTime": _PAUSER_CREATED,
        }
    }
    assert asked == [(PAUSER, estimate)]
    assert found.problems == []


@pytest.mark.parametrize(
    ("proxy_ids", "for_proxies"),
    [
        (["ETH::minter", "BTC::minter"], "*::minter"),
        (["ETH::fxUSD::minter", "BTC::fxUSD::minter", "BTC::stETH::minter"], "*::*::minter"),
        (["ETH::pegged", "ETH::fxUSD::minter"], "*"),
    ],
    ids=["two keys", "three keys", "keys of different lengths"],
)
def test_an_implementation_several_proxies_run_is_for_the_fields_their_keys_share_found_from_the_first_taking(
    proxy_ids, for_proxies
):
    # Several proxies ran the pauser, the second from earliest: its entry is for the fields their keys share, `*` in
    # each where they differ, and `*` alone where their keys have different numbers of fields. Its creation is searched
    # for from the earliest taking. Their lists are read with no events.
    takings = ["2026-03-21T14:43:11Z", "2026-03-20T10:00:00Z", "2026-03-22T09:00:00Z"]
    document = _done()
    document["proxies"] = {
        proxy_id: {
            "address": f"0x{(i + 1) * 0x1111:04x}",
            "implementationHistory": [{"address": PAUSER, "since": takings[i]}],
            "deploymentTime": takings[i],
        }
        for i, proxy_id in enumerate(proxy_ids)
    }
    asked = []

    def created(address, near):
        asked.append(near)
        return _PAUSER_CREATED

    found = state_findings.findings(document, _record(), created, verified={PAUSER: _PAUSER_SOURCE}.get)

    assert found.implementations[PAUSER]["proxy"] == for_proxies
    assert asked == ["2026-03-20T10:00:00Z"]


@pytest.mark.parametrize(
    ("source", "creation", "problem"),
    [
        (
            None,
            _PAUSER_CREATED,
            f"{PAUSER}, which ETH::minter ran, has no entry, no record proves it, and Etherscan holds no verified source"
            " for it",
        ),
        (
            _PAUSER_SOURCE,
            None,
            f"{PAUSER} (BaoPauser_v1), which ETH::minter ran, has no entry, and the chain shows no creation of it",
        ),
    ],
    ids=["no verified source", "no creation"],
)
def test_an_implementation_no_entry_can_be_made_for_is_a_problem_and_its_file_not_rewritten(
    repo, source, creation, problem
):
    # The writer refuses a proxy running an implementation with no entry, so the file stays as it is.
    _add(repo, "harbor_v1.state.json", _schema_2_proxy([PAUSER]))
    run = _Run()

    problems = state_findings.complete(
        repo,
        _record(),
        lambda *_: creation,
        lambda proxy, network, chain_id: [(STUB, "t0")],
        lambda *_: source,
        run,
    )

    assert run.calls == []
    assert problems == [
        f"deployments/mainnet/harbor_v1.state.json: {problem}",
        "deployments/mainnet/harbor_v1.state.json: not rewritten: 1 implementation(s) its proxies run have no entry,"
        f" and none could be made ({PAUSER})",
    ]


# bao-base's record of its pauser, as harbor reads it from its checkout at `lib/bao-base`.
_BAO_BASE = "lib/bao-base/"
_PAUSER_RECORD = _baseline(PAUSER, "BaoPauser_v1", "src/BaoPauser_v1.sol")


def _proved_by_bao_base(*baselines: Baseline) -> dict[str, tuple[str, Baseline]]:
    return {key(b.chainId, b.address): (_BAO_BASE, b) for b in baselines}


def test_an_implementation_a_dependency_proves_takes_its_facts_in_this_repositorys_paths():
    # The pauser bao-base deployed and proved: its source, contract, links and creation come from bao-base's record,
    # its path made harbor's; neither Etherscan nor the chain is asked.
    found = state_findings.findings(
        _schema_2_proxy([PAUSER]),
        _record(),
        _never,
        verified=_no_source,
        elsewhere=_proved_by_bao_base(_PAUSER_RECORD),
    )

    assert found.implementations == {
        PAUSER: {
            "proxy": "ETH::minter",
            "contractSource": "lib/bao-base/src/BaoPauser_v1.sol",
            "contractType": "BaoPauser_v1",
            "libraries": [],
            "deploymentTime": _PAUSER_RECORD.deployTimestamp,
        }
    }
    assert found.problems == []


def test_the_libraries_a_contract_a_dependency_proves_links_are_added_in_this_repositorys_paths():
    # The dependency's contract links one library, which links another: each is added, its path made harbor's, and
    # the links of the one the dependency's record proves are recorded.
    pauser = replace(_PAUSER_RECORD, libraries={"src/lib/Config.sol:Config": CONFIG})
    config = _baseline(CONFIG, "Config", "src/lib/Config.sol", {"src/lib/Inner.sol:Inner": INNER})

    found = state_findings.findings(
        _schema_2_proxy([PAUSER]),
        _record(),
        lambda address, estimate: _PAUSER_CREATED,
        verified=_no_source,
        elsewhere=_proved_by_bao_base(pauser, config),
    )

    assert found.implementations[PAUSER]["libraries"] == [CONFIG]
    assert found.libraries == {
        CONFIG: {
            "contractSource": "lib/bao-base/src/lib/Config.sol",
            "contractType": "Config",
            "deploymentTime": _PAUSER_CREATED,
            "libraries": [INNER],
        },
        INNER: {
            "contractSource": "lib/bao-base/src/lib/Inner.sol",
            "contractType": "Inner",
            "deploymentTime": _PAUSER_CREATED,
        },
    }


@pytest.mark.parametrize(
    ("source", "completed"),
    [("lib/bao-base/src/BaoPauser_v1.sol", False), ("src/BaoPauser_v1.sol", True)],
    ids=["in this repository's path: left", "in the dependency's path: completed"],
)
def test_an_entry_a_dependency_proves_is_completed_only_where_it_differs(source, completed):
    document = _schema_2_proxy([PAUSER])
    document["implementations"] = {
        PAUSER: {"proxy": "ETH::minter", "contractSource": source, "contractType": "BaoPauser_v1", "libraries": []}
    }

    found = state_findings.findings(
        document, _record(), _never, verified=_no_source, elsewhere=_proved_by_bao_base(_PAUSER_RECORD)
    )

    assert found.implementations == (
        {
            PAUSER: {
                "contractSource": "lib/bao-base/src/BaoPauser_v1.sol",
                "contractType": "BaoPauser_v1",
                "libraries": [],
            }
        }
        if completed
        else {}
    )


# ── the salt of an implementation BaoFactory created ──────────────────────────────────────────────────

_SALT = "harbor_v1::HarborPauser_v1"


@pytest.mark.parametrize(
    "elsewhere", [_proved_by_bao_base(_PAUSER_RECORD), {}], ids=["a dependency proves it", "Etherscan names its source"]
)
def test_an_implementation_added_takes_the_salt_a_state_file_records(elsewhere):
    # The pauser takes the salt recorded for it on this chain. V2, which no state file records a salt for, takes none,
    # though a contract at its address has one on another chain.
    found = state_findings.findings(
        _schema_2_proxy([PAUSER, V2]),
        _record(),
        lambda address, estimate: _PAUSER_CREATED,
        verified=lambda address: ("src/BaoPauser_v1.sol", "BaoPauser_v1"),
        elsewhere=elsewhere,
        salts={key(1, PAUSER): _SALT, key(10, V2): "s_v1::other"},
    )

    assert found.implementations[PAUSER]["salt"] == _SALT
    assert "salt" not in found.implementations[V2]


@pytest.mark.parametrize("recorded", [{}, {"salt": _SALT}], ids=["none recorded: completed", "recorded: left"])
def test_an_entry_with_no_salt_takes_the_one_a_state_file_records(recorded):
    # An entry written before the dependency's state file recorded the salt, complete in all else.
    document = _schema_2_proxy([PAUSER])
    entry = {"contractSource": "lib/bao-base/src/BaoPauser_v1.sol", "contractType": "BaoPauser_v1", "libraries": []}
    document["implementations"] = {PAUSER: {"proxy": "ETH::minter", **entry, **recorded}}

    found = state_findings.findings(
        document,
        _record(),
        _never,
        verified=_no_source,
        elsewhere=_proved_by_bao_base(_PAUSER_RECORD),
        salts={key(1, PAUSER): _SALT},
    )

    assert found.implementations == ({} if recorded else {PAUSER: {**entry, "salt": _SALT}})


def _with_bao_base(repo, tmp_path_factory, implementations: dict) -> None:
    """Mount `lib/bao-base`, a dependency whose record proves the pauser, and whose state file holds
    `implementations`."""
    origin = tmp_path_factory.mktemp("bao-base-origin")
    subprocess.run(["git", "init", "-q", str(origin)], check=True)
    write_baselines(origin, _record(_PAUSER_RECORD))
    _add(origin, "harbor_v1.state.json", {**_done(), "implementations": implementations})
    who = ["-c", "user.email=t@t", "-c", "user.name=test"]
    subprocess.run(["git", "add", "-A"], cwd=origin, check=True)
    subprocess.run(["git", *who, "commit", "-qm", "deployed"], cwd=origin, check=True)
    subprocess.run(
        ["git", "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(origin), "lib/bao-base"],
        cwd=repo,
        check=True,
        capture_output=True,
    )


def test_the_recorded_salts_are_this_repositorys_and_its_dependencies(repo, tmp_path_factory):
    # Each state file's own, on its own chain; an entry with no salt gives none.
    _with_bao_base(repo, tmp_path_factory, {PAUSER: {"salt": _SALT}, V2: {}})
    _add(repo, "harbor_v1.state.json", {**_done(), "chainId": 10, "implementations": {MINTER: {"salt": "s_v1::own"}}})

    assert state_findings.recorded_salts(repo) == {key(10, MINTER): "s_v1::own", key(1, PAUSER): _SALT}


def test_two_salts_recorded_for_one_contract_are_refused_naming_both(repo, tmp_path_factory):
    # A salt and the factory give one address, so one of the two is wrong, and nothing here says which.
    _with_bao_base(repo, tmp_path_factory, {PAUSER: {"salt": _SALT}})
    _add(repo, "harbor_v1.state.json", {**_done(), "implementations": {PAUSER: {"salt": "s_v1::other"}}})

    with pytest.raises(state_findings.UnreadableStateFile) as refused:
        state_findings.recorded_salts(repo)
    assert str(refused.value) == (
        f"lib/bao-base/deployments/mainnet/harbor_v1.state.json: {PAUSER} has the salt {_SALT}, and another state file"
        " gives it s_v1::other"
    )


def test_complete_and_incomplete_read_the_recorded_salts(repo, tmp_path_factory):
    # The entry lacks only the salt bao-base's state file records: the check counts it, and the write hands it over.
    _with_bao_base(repo, tmp_path_factory, {PAUSER: {"salt": _SALT}})
    document = _schema_2_proxy([PAUSER])
    entry = {"contractSource": "lib/bao-base/src/BaoPauser_v1.sol", "contractType": "BaoPauser_v1", "libraries": []}
    document["implementations"] = {PAUSER: {"proxy": "ETH::minter", **entry}}
    _add(repo, "harbor_v1.state.json", document)

    assert state_findings.incomplete(repo, _record()) == [("deployments/mainnet/harbor_v1.state.json", 1)]

    problems = state_findings.complete(
        repo, _record(), _never, lambda proxy, network, chain_id: [(PAUSER, "t0")], _no_source, _Run()
    )

    assert problems == []
    handed = json.loads((repo / "tmp" / "harbor_v1.state.json.findings.json").read_text())
    assert handed["implementations"] == {PAUSER: {**entry, "salt": _SALT}}


def test_a_schema_2_proxy_with_no_implementation_history_is_refused_naming_the_file_and_the_proxy(repo):
    # A file written before the list took its name.
    document = _schema_2_proxy([MINTER])
    document["proxies"]["ETH::minter"]["implementations"] = document["proxies"]["ETH::minter"].pop(
        "implementationHistory"
    )
    _add(repo, "harbor_v1.state.json", document)

    with pytest.raises(state_findings.UnreadableStateFile) as refused:
        state_findings.incomplete(repo, _record())
    assert str(refused.value) == (
        "deployments/mainnet/harbor_v1.state.json: the proxy ETH::minter has no implementationHistory, which schema 2"
        " gives every proxy"
    )


def _etherscan_hex(number: int) -> str:
    """`number` as Etherscan writes it in an event: zero has no digits. The sample of its `getLogs` documentation
    has it, for the first log of block 0xc48174."""
    return hex(number) if number else "0x"


def _log(implementation: str, block: int, transaction: int, index: int, seconds: int) -> dict:
    return {
        "topics": [state_findings.UPGRADED, "0x" + "0" * 24 + implementation[2:]],
        "blockNumber": _etherscan_hex(block),
        "transactionIndex": _etherscan_hex(transaction),
        "logIndex": _etherscan_hex(index),
        "timeStamp": _etherscan_hex(seconds),
    }


def test_upgrades_reads_the_events_in_the_order_emitted_with_each_blocks_time():
    asked = []

    def fetch(parameters):
        asked.append(parameters)
        # out of order; two in one transaction
        return {
            "status": "1",
            "message": "OK",
            "result": [_log(MINTER, 20, 0, 1, 1774454291), _log(PAUSER, 20, 0, 0, 1774454291), _log(V2, 10, 3, 0, 0)],
        }

    assert state_findings.upgrades("0x1111", 1, fetch) == [
        (V2, "1970-01-01T00:00:00Z"),
        (PAUSER, "2026-03-25T15:58:11Z"),
        (MINTER, "2026-03-25T15:58:11Z"),
    ]
    assert asked[0]["topic0"] == state_findings.UPGRADED
    assert (asked[0]["address"], asked[0]["chainid"], asked[0]["fromBlock"]) == ("0x1111", "1", "0")


def test_upgrades_of_a_proxy_with_no_events_is_none():
    answer = {"status": "0", "message": "No records found", "result": []}
    assert state_findings.upgrades("0x1111", 1, lambda _: answer) == []


@pytest.mark.parametrize(
    ("answer", "refusal"),
    [
        ({"status": "0", "message": "NOTOK", "result": "Invalid API Key"}, "NOTOK: Invalid API Key"),
        ({"status": "1", "message": "OK", "result": [_log(MINTER, 1, 0, 0, 0)] * 1000}, "a full page"),
    ],
    ids=["an error", "a full page"],
)
def test_upgrades_refuses_what_it_cannot_read_whole(answer, refusal):
    with pytest.raises(state_findings.EtherscanRefused, match=refusal):
        state_findings.upgrades("0x1111", 1, lambda _: answer)


def test_verified_source_is_the_file_and_contract_etherscan_names():
    asked = []

    def fetch(parameters):
        asked.append(parameters)
        return {
            "status": "1",
            "message": "OK",
            "result": [
                {"ContractName": "BaoPauser_v1", "ContractFileName": "src/BaoPauser_v1.sol", "SourceCode": "{{}}"}
            ],
        }

    assert state_findings.verified_source(PAUSER, 1, fetch) == _PAUSER_SOURCE
    assert [(p["module"], p["action"], p["address"], p["chainid"]) for p in asked] == [
        ("contract", "getsourcecode", PAUSER, "1")
    ]


def test_verified_source_of_an_unverified_contract_is_none():
    # Etherscan answers for code with no verified source with empty fields, as measured on mainnet.
    answer = {
        "status": "1",
        "message": "OK",
        "result": [{"ContractName": "", "ContractFileName": "", "SourceCode": ""}],
    }
    assert state_findings.verified_source(PAUSER, 1, lambda _: answer) is None


def test_verified_source_refuses_an_error():
    answer = {"status": "0", "message": "NOTOK", "result": "Invalid API Key"}
    with pytest.raises(state_findings.EtherscanRefused, match="NOTOK: Invalid API Key"):
        state_findings.verified_source(PAUSER, 1, lambda _: answer)


def _forge_etherscan(monkeypatch, key):
    monkeypatch.setattr(state_findings, "forge_config", lambda root: {"etherscan": {"mainnet": {"key": key}}})


def test_the_key_is_forges_own_where_it_names_no_variable(tmp_path, monkeypatch):
    _forge_etherscan(monkeypatch, "LITERALKEY")
    assert state_findings.etherscan_key(tmp_path, "mainnet") == "LITERALKEY"


def test_the_variable_forge_names_is_read_from_the_environment_first(tmp_path, monkeypatch):
    _forge_etherscan(monkeypatch, "${ETHERSCAN_KEY}")
    monkeypatch.setenv("ETHERSCAN_KEY", "FROMENVIRONMENT")
    (tmp_path / ".env").write_text("ETHERSCAN_KEY=FROMFILE\n")
    assert state_findings.etherscan_key(tmp_path, "mainnet") == "FROMENVIRONMENT"


def test_the_variable_forge_names_is_read_from_the_projects_env_file_else(tmp_path, monkeypatch):
    _forge_etherscan(monkeypatch, "${ETHERSCAN_KEY}")
    monkeypatch.delenv("ETHERSCAN_KEY", raising=False)
    (tmp_path / ".env").write_text('# keys\nOTHER=1\nexport ETHERSCAN_KEY="FROMFILE"\n')
    assert state_findings.etherscan_key(tmp_path, "mainnet") == "FROMFILE"


def test_a_key_set_nowhere_is_refused_naming_the_variable_and_the_file(tmp_path, monkeypatch):
    _forge_etherscan(monkeypatch, "${ETHERSCAN_KEY}")
    monkeypatch.delenv("ETHERSCAN_KEY", raising=False)
    with pytest.raises(state_findings.EtherscanRefused, match=r"\$\{ETHERSCAN_KEY\}, set neither in the environment"):
        state_findings.etherscan_key(tmp_path, "mainnet")


class _Response:
    def __init__(self, answer):
        self.body = json.dumps(answer).encode()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def read(self):
        return self.body


def test_a_rate_limit_is_waited_out_and_the_key_read_once(monkeypatch):
    answers: list[dict[str, object]] = [
        {"status": "0", "message": "NOTOK", "result": "Max calls per sec rate limit reached (5/sec)"}
    ]
    answers.append({"status": "1", "message": "OK", "result": []})
    urls = []

    def urlopen(url, timeout):
        urls.append(url)
        return _Response(answers.pop(0))

    monkeypatch.setattr(state_findings.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(state_findings.time, "sleep", lambda seconds: None)
    keys = []
    fetch = state_findings.etherscan(lambda: keys.append(1) or "SECRETKEY")

    assert fetch({"module": "logs"}) == {"status": "1", "message": "OK", "result": []}
    assert len(urls) == 2
    assert all("apikey=SECRETKEY" in url for url in urls)
    assert keys == [1]


# An answer that is not JSON, as a gateway's error page, is refused naming the request and the start of the answer.
def test_an_answer_that_is_not_json_is_refused_naming_the_request(monkeypatch):
    page = _Response({})
    page.body = b"<html>Bad Gateway</html>"
    monkeypatch.setattr(state_findings.urllib.request, "urlopen", lambda url, timeout: page)

    with pytest.raises(state_findings.EtherscanRefused) as refused:
        state_findings.etherscan(lambda: "SECRETKEY")({"module": "contract", "action": "getsourcecode"})

    assert "'action': 'getsourcecode'" in str(refused.value)
    assert "<html>Bad Gateway</html>" in str(refused.value)
    assert "SECRETKEY" not in str(refused.value)


def test_an_unreachable_etherscan_is_refused_without_the_key(monkeypatch):
    def urlopen(url, timeout):
        raise OSError(f"cannot reach {url}")

    monkeypatch.setattr(state_findings.urllib.request, "urlopen", urlopen)
    with pytest.raises(state_findings.EtherscanRefused) as refused:
        state_findings.etherscan(lambda: "SECRETKEY")({"module": "logs"})
    assert "SECRETKEY" not in str(refused.value)


def test_a_fetch_allowed_no_attempt_is_refused(monkeypatch):
    # A fetch makes at least one request: allowed none, it has no answer to give, and asks Etherscan nothing.
    urls = []
    monkeypatch.setattr(state_findings.urllib.request, "urlopen", lambda url, timeout: urls.append(url))

    with pytest.raises(ValueError) as refused:
        state_findings.etherscan(lambda: "SECRETKEY", attempts=0)({"module": "logs"})

    assert str(refused.value) == "attempts is 0: a fetch makes at least one"
    assert urls == []


def test_incomplete_counts_the_entries_each_file_would_take_reading_no_chain(repo):
    _add(repo, "done.state.json", _done())
    _add(repo, "harbor_v1.state.json", _document({MINTER: _MINTER_ENTRY}))

    assert state_findings.incomplete(repo, _record(_MINTER_RECORD)) == [("deployments/mainnet/harbor_v1.state.json", 3)]


def test_incomplete_counts_a_file_in_an_older_schema(repo):
    _add(repo, "old.state.json", _document())
    assert state_findings.incomplete(repo, _record()) == [("deployments/mainnet/old.state.json", 0)]


def test_incomplete_counts_an_implementation_a_proxy_runs_with_no_entry(repo):
    _add(repo, "harbor_v1.state.json", _schema_2_proxy([PAUSER]))
    assert state_findings.incomplete(repo, _record()) == [("deployments/mainnet/harbor_v1.state.json", 1)]


# ── an older state file: a deploy's `state.json`, named before state files took their salt prefix ──────

# The pauser as bao-base's deploy wrote it: for no proxy, under its address as the deploy spelt it. And an
# implementation for a proxy, which keeps it.
_PAUSER_SPELT = "0x00000000000000000000000000000000000000D8"
_OLDER_PAUSER = {
    "contractSource": "src/BaoPauser_v1.sol",
    "contractType": "BaoPauser_v1",
    "deploymentTime": "2026-03-21T13:44:18Z",
}
_OLDER_MINTER = {**_MINTER_ENTRY, "deploymentTime": "2025-12-19T21:38:23Z"}
_OLDER = "deployments/mainnet/state.json"
_TAKER = "deployments/mainnet/harbor_v1.state.json"


def _older(implementations: dict) -> dict:
    """An older state file's document, as bao-base's pauser deploy wrote it: schema 1, and implementations alone."""
    return {
        "schemaVersion": 1,
        "network": "mainnet",
        "chainId": 1,
        "lastUpdated": "2026-03-21T13:44:18Z",
        "implementations": implementations,
    }


def test_an_older_state_file_is_taken_into_its_folders_state_file_and_retired(repo):
    # The writer is given the one state file beside the older file, and each implementation the older file holds, for
    # the proxy it names or for every proxy, `*`, with its source, contract and time. The older file then moves under
    # deprecated/ at its full path, which retires it.
    older = _add(repo, "state.json", _older({_PAUSER_SPELT: _OLDER_PAUSER, MINTER: _OLDER_MINTER}))
    taker = _add(repo, "harbor_v1.state.json", _done())
    run = _Run()

    taken, problems = state_findings.take_older_state_files(repo, run)

    assert (taken, problems) == ({_OLDER: _TAKER}, [])
    assert [call[0][5] for call in run.calls] == [str(taker)]
    assert json.loads((repo / "tmp" / "harbor_v1.state.json.findings.json").read_text()) == {
        "implementations": {PAUSER: {"proxy": "*", **_OLDER_PAUSER}, MINTER: _OLDER_MINTER},
        "libraries": {},
        "proxies": {},
    }
    assert not older.exists()
    assert json.loads((repo / "deprecated" / _OLDER).read_text()) == _older(
        {_PAUSER_SPELT: _OLDER_PAUSER, MINTER: _OLDER_MINTER}
    )


def test_an_implementation_the_state_file_holds_as_the_same_contract_is_not_added_again(repo):
    # A run stopped between the writer and the move leaves the implementation in both files, spelt as each spells it.
    # The next run gives the writer nothing, and retires the older file.
    _add(repo, "state.json", _older({PAUSER: _OLDER_PAUSER}))
    _add(repo, "harbor_v1.state.json", {**_done(), "implementations": {_PAUSER_SPELT: {"proxy": "*", **_OLDER_PAUSER}}})
    run = _Run()

    taken, problems = state_findings.take_older_state_files(repo, run)

    assert (taken, problems, run.calls) == ({_OLDER: _TAKER}, [], [])
    assert (repo / "deprecated" / _OLDER).is_file()


def test_an_implementation_the_state_file_holds_as_another_contract_is_a_problem_and_the_files_left(repo):
    # One address cannot be two contracts: which file is wrong is the person's to find, so neither changes.
    older = _add(repo, "state.json", _older({PAUSER: _OLDER_PAUSER}))
    held = {**_done(), "implementations": {PAUSER: {**_OLDER_PAUSER, "proxy": "*", "contractType": "HarborPauser_v1"}}}
    taker = _add(repo, "harbor_v1.state.json", held)
    run = _Run()

    taken, problems = state_findings.take_older_state_files(repo, run)

    assert (taken, run.calls) == ({}, [])
    assert problems == [
        f"{_OLDER}: not taken into {_TAKER}: {PAUSER} is BaoPauser_v1 in it, and HarborPauser_v1 in {_TAKER}"
    ]
    assert json.loads(older.read_text()) == _older({PAUSER: _OLDER_PAUSER})
    assert json.loads(taker.read_text()) == held


def test_an_older_state_file_with_no_state_file_beside_it_is_left_and_said(repo, caplog):
    # A folder whose deploys all wrote the older file has nothing to take it into. That is no problem: it stays. The
    # ignored local node's state file is not beside it.
    older = _add(repo, "state.json", _older({PAUSER: _OLDER_PAUSER}))
    run = _Run()
    caplog.set_level(logging.INFO)

    assert state_findings.take_older_state_files(repo, run) == ({}, [])
    assert older.is_file() and run.calls == []
    assert caplog.messages == [f"  {_OLDER}: an older state file, left where it is: no state file is beside it"]


def test_an_older_state_file_with_several_state_files_beside_it_is_a_problem_and_left(repo):
    # Which of them takes it is the person's call.
    older = _add(repo, "state.json", _older({PAUSER: _OLDER_PAUSER}))
    _add(repo, "harbor_v1.state.json", _done())
    _add(repo, "harbor_v2.state.json", _done())
    run = _Run()

    taken, problems = state_findings.take_older_state_files(repo, run)

    assert (taken, run.calls) == ({}, [])
    assert problems == [
        f"{_OLDER}: not taken: 2 state files are beside it, {_TAKER}, deployments/mainnet/harbor_v2.state.json"
    ]
    assert older.is_file()


def test_an_older_state_file_of_another_chain_is_a_problem_and_left(repo):
    # Its network and chain id are not those of the file beside it, so its contracts are not that file's.
    older = _add(repo, "state.json", {**_older({PAUSER: _OLDER_PAUSER}), "network": "arbitrum", "chainId": 42161})
    _add(repo, "harbor_v1.state.json", _done())
    run = _Run()

    taken, problems = state_findings.take_older_state_files(repo, run)

    assert (taken, run.calls) == ({}, [])
    assert problems == [f"{_OLDER}: not taken into {_TAKER}: it is for arbitrum (42161), and {_TAKER} for mainnet (1)"]
    assert older.is_file()


@pytest.mark.parametrize("section", ["libraries", "proxies"])
def test_a_state_json_holding_proxies_or_libraries_is_a_problem_and_left(repo, section):
    # Only an older file's implementations are taken: a proxy or a library it holds would be lost with it.
    older = _add(repo, "state.json", {**_older({PAUSER: _OLDER_PAUSER}), section: {MINTER: {}}})
    _add(repo, "harbor_v1.state.json", _done())
    run = _Run()

    taken, problems = state_findings.take_older_state_files(repo, run)

    assert (taken, problems, run.calls) == ({}, [f"{_OLDER}: not taken: it holds {section}"], [])
    assert older.is_file()


def test_a_state_json_with_no_implementations_is_not_an_older_state_file(repo, caplog):
    # The aggregators' `state.json` holds oracles: it is a manifest of its own, left alone, and nothing is said of it.
    oracles = {
        "schemaVersion": 1,
        "network": "mainnet",
        "chainId": 1,
        "deploymentTime": "2026-01-03T00:00:00Z",
        "oracles": {"A_USD": {"name": "A/USD", "address": MINTER, "contractPath": "src/A.sol:A"}},
    }
    older = _add(repo, "state.json", oracles)
    _add(repo, "harbor_v1.state.json", _done())
    run = _Run()
    caplog.set_level(logging.INFO)

    assert state_findings.take_older_state_files(repo, run) == ({}, [])
    assert (caplog.messages, run.calls) == ([], [])
    assert json.loads(older.read_text()) == oracles


def test_an_older_state_file_whose_retired_path_holds_a_file_is_a_problem_and_left(repo):
    # The move never overwrites what is under deprecated/.
    older = _add(repo, "state.json", _older({PAUSER: _OLDER_PAUSER}))
    _add(repo, "harbor_v1.state.json", _done())
    parked = repo / "deprecated" / _OLDER
    parked.parent.mkdir(parents=True)
    parked.write_text("{}\n")
    run = _Run()

    taken, problems = state_findings.take_older_state_files(repo, run)

    assert (taken, problems, run.calls) == ({}, [f"{_OLDER}: not taken: deprecated/{_OLDER} exists already"], [])
    assert older.is_file() and parked.read_text() == "{}\n"


def test_incomplete_counts_an_older_state_file_a_state_file_beside_it_can_take(repo):
    # The check reads no chain. An older file with a state file beside it is counted with its implementations, so CI
    # fails until `--write` takes it. Alone in its folder, `--write` leaves it, so it is not counted.
    _add(repo, "state.json", _older({PAUSER: _OLDER_PAUSER, MINTER: _OLDER_MINTER}))
    assert state_findings.incomplete(repo, _record()) == []

    _add(repo, "harbor_v1.state.json", _done())

    assert state_findings.incomplete(repo, _record()) == [(_OLDER, 2)]
