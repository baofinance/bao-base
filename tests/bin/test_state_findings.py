"""What a state file takes from the record, and the hand-over to the Solidity writer."""

from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "bin"))

import state_findings  # noqa: E402
from deployment_baselines import Baseline, key  # noqa: E402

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


def _never(address, estimate):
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
        INNER: {"contractSource": "src/lib/Inner.sol", "contractType": "Inner", "deploymentTime": "2025-12-16T13:04:59Z"},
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
        INNER: {"contractSource": "src/lib/Inner.sol", "contractType": "Inner", "deploymentTime": "2025-12-16T13:04:47Z"},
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
    assert json.loads(handed.read_text()) == {"implementations": found.implementations, "libraries": {}}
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


def test_complete_writes_each_incomplete_file_and_says_so(repo):
    _add(repo, "done.state.json", _document())
    _add(repo, "harbor_v1.state.json", _document({MINTER: _MINTER_ENTRY}))
    record = replace(_MINTER_RECORD, libraries={"src/minter/library/Config_v1.sol:Config_v1": CONFIG})
    said, run = [], _Run()

    problems = state_findings.complete(
        repo, _record(record), lambda address, chain, estimate: f"on {chain}", lambda _, line: said.append(line), run
    )

    assert problems == []
    assert [call[0][5] for call in run.calls] == [str(repo / "deployments" / "mainnet" / "harbor_v1.state.json")]
    assert said == ["  deployments/mainnet/harbor_v1.state.json: completed 1 implementation(s), 1 library"]


def test_a_file_whose_rewrite_would_drop_a_later_implementation_is_not_rewritten(repo):
    # Schema 1's one `implementation` names v2, a hand edit, where the proxy's deploy installed v1: schema 2 would keep
    # v1 alone, so the file stays as it is, and the run says why. A proxy still on its deploy's is no drop.
    v2 = "0x00000000000000000000000000000000000000bb"
    document = _document({MINTER: {**_MINTER_ENTRY, "deploymentTime": "2025-12-19T21:38:23Z"}})
    document["implementations"][v2] = {**_MINTER_ENTRY, "contractType": "Minter_v2", "deploymentTime": "2026-03-24T16:44:59Z"}
    document["implementations"]["0x00000000000000000000000000000000000000dd"] = {
        "proxy": "ETH::pool",
        "contractSource": "src/Pool.sol",
        "contractType": "Pool",
        "deploymentTime": "2025-12-19T21:38:23Z",
    }
    document["proxies"] = {
        "ETH::minter": {"implementation": v2, "deploymentTime": "2025-12-19T21:38:23Z"},
        "ETH::pool": {"implementation": "0x00000000000000000000000000000000000000DD", "deploymentTime": "2025-12-19T21:38:23Z"},
    }
    _add(repo, "harbor_v1.state.json", document)
    run = _Run()

    problems = state_findings.complete(repo, _record(_MINTER_RECORD), lambda *_: "t", lambda *_: None, run)

    assert run.calls == []
    assert problems == [
        "deployments/mainnet/harbor_v1.state.json: not rewritten: 1 proxies record a later implementation than their"
        " deploy's, whose history is not found yet (ETH::minter)"
    ]


def test_incomplete_counts_the_entries_each_file_would_take_reading_no_chain(repo):
    _add(repo, "done.state.json", _document())
    _add(repo, "harbor_v1.state.json", _document({MINTER: _MINTER_ENTRY}))

    assert state_findings.incomplete(repo, _record(_MINTER_RECORD)) == [("deployments/mainnet/harbor_v1.state.json", 3)]
