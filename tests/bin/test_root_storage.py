"""Tests for root-storage, validate's check that each contract in src/ keeps its storage in namespaces.

`root_storage` lists the root variables of a build: the state variables solc places in sequential slots. solc's storage
layout lists them, and never lists an ERC-7201 namespaced field. forge leaves the layout out of the build-info when it
would be empty, so a contract with no root variables has no layout at all. So a build that never asked for layouts has
to be an error, and so does one in which the known contract, built with the others and declaring root variables, has
none listed: bao-validate adds bin/solidity/KnownRootVariablesCanary.sol to its build for that.

The listing's tests run on build-infos written here in the shape forge writes. The last two build a project with the
real forge, from the project's folder, with the real known contract named by its path from there.
"""

import os
import subprocess

import pytest

from bao_base import BAO_BASE, log, storage_successor
from bao_base.root_storage import check, root_storage

KNOWN_SOURCE = BAO_BASE / "bin" / "solidity" / "KnownRootVariablesCanary.sol"


def _compiled(layouts, requested=("abi", "storageLayout")):
    """A build-info in the shape forge writes: `layouts` maps '<source>:<Name>' to that contract's storage entries."""
    contracts = {}
    for contract, storage in layouts.items():
        source, name = contract.split(":")
        entry: dict[str, object] = {"abi": []}
        if storage:
            entry["storageLayout"] = {"storage": storage, "types": {}}
        contracts.setdefault(source, {})[name] = entry
    return {
        "input": {"settings": {"outputSelection": {"*": {"*": list(requested)}}}},
        "output": {"contracts": contracts},
    }


def _variable(label, slot, offset=0):
    return {"label": label, "slot": slot, "offset": offset, "type": "t_uint256", "contract": "X"}


# forge writes one of these for a later `forge inspect`, beside the build-info holding the compiled output
_NO_COMPILED_OUTPUT = {"id": "dd58ffd9af95c782", "language": "Solidity", "source_id_to_path": {}}

# the contract built with the others that declares root variables, as bao-validate names it from a project's folder
_KNOWN = "lib/bao-base/bin/solidity/KnownRootVariablesCanary.sol:KnownRootVariablesCanary"
_KNOWN_LAYOUT = {_KNOWN: [_variable("first", "0"), _variable("second", "1")]}


def listed(build_infos, known=_KNOWN):
    """Each root variable `root_storage` finds, as `<source>:<Name> <variable> slot <slot> offset <offset>`."""
    return [str(variable) for variable in root_storage(build_infos, known)]


def test_contract_with_no_root_variables_is_not_listed():
    assert listed([_compiled({**_KNOWN_LAYOUT, "src/A.sol:A": []})]) == []


def test_contract_with_a_root_variable_is_listed():
    assert listed([_compiled({**_KNOWN_LAYOUT, "src/A.sol:A": [_variable("first", "0")]})]) == [
        "src/A.sol:A first slot 0 offset 0"
    ]


def test_every_root_variable_of_every_contract_is_listed():
    # a contract with none between two with several: each line belongs to its own contract, in slot order
    build_info = _compiled(
        {
            "src/A.sol:A": [_variable("first", "0"), _variable("second", "0", 20)],
            "src/A.sol:Empty": [],
            "src/B.sol:B": [_variable("third", "0"), _variable("fourth", "1")],
            **_KNOWN_LAYOUT,
        }
    )
    assert listed([build_info]) == [
        "src/A.sol:A first slot 0 offset 0",
        "src/A.sol:A second slot 0 offset 20",
        "src/B.sol:B third slot 0 offset 0",
        "src/B.sol:B fourth slot 1 offset 0",
    ]


def test_root_variables_are_listed_from_every_build_info():
    # a repository using two solc versions has contracts in separate files, and one left unread would look clean
    assert listed(
        [
            _compiled({"src/A.sol:A": [_variable("first", "0")]}),
            _compiled({**_KNOWN_LAYOUT, "src/B.sol:B": [_variable("second", "0")]}),
        ]
    ) == ["src/A.sol:A first slot 0 offset 0", "src/B.sol:B second slot 0 offset 0"]


def test_build_info_without_compiled_output_is_passed_over():
    assert listed([_NO_COMPILED_OUTPUT, _compiled({**_KNOWN_LAYOUT, "src/A.sol:A": [_variable("first", "0")]})]) == [
        "src/A.sol:A first slot 0 offset 0"
    ]


@pytest.mark.parametrize("build_infos", [[], [_NO_COMPILED_OUTPUT]])
def test_no_compiled_output_anywhere_is_an_error(build_infos):
    # nothing was read, which must not look like a build with no root variables
    with pytest.raises(log.Failure) as refused:
        root_storage(build_infos, _KNOWN)
    assert str(refused.value) == "no build-info holds compiled output"


def test_build_that_did_not_ask_for_storage_layouts_is_an_error():
    # every contract would have no layout, which must not look like a build with no root variables
    with pytest.raises(log.Failure) as refused:
        root_storage([_compiled({**_KNOWN_LAYOUT, "src/A.sol:A": []}, requested=("abi",))], _KNOWN)
    assert str(refused.value) == "a build-info did not ask solc for storageLayout"


def test_the_known_contract_is_left_out_of_the_listing():
    # its root variables are there to be found, not reported as a finding
    assert listed([_compiled({**_KNOWN_LAYOUT, "src/A.sol:A": [_variable("first", "0")]})]) == [
        "src/A.sol:A first slot 0 offset 0"
    ]


def test_a_build_without_the_known_contract_is_an_error():
    # without it, a build with no layouts at all could not be told from one with no root variables
    with pytest.raises(log.Failure) as refused:
        root_storage([_compiled({"src/A.sol:A": []})], _KNOWN)
    assert str(refused.value) == f"no build-info holds {_KNOWN}"


def test_a_build_listing_no_root_variables_for_the_known_contract_is_an_error():
    # forge asked solc for layouts and wrote none: every contract would look free of root variables
    with pytest.raises(log.Failure) as refused:
        root_storage([_compiled({_KNOWN: [], "src/A.sol:A": []})], _KNOWN)
    assert str(refused.value) == (
        f"the build-info lists no root variables for {_KNOWN}, given as a contract that declares them"
    )


def test_a_contract_with_the_known_name_at_another_path_is_listed():
    # a project's own contract of that name is checked like any other, and is not taken for the known contract
    build_info = _compiled(
        {**_KNOWN_LAYOUT, "src/KnownRootVariablesCanary.sol:KnownRootVariablesCanary": [_variable("x", "0")]}
    )
    assert listed([build_info]) == ["src/KnownRootVariablesCanary.sol:KnownRootVariablesCanary x slot 0 offset 0"]


@pytest.mark.parametrize(
    "written",
    [
        "./lib/bao-base/bin/solidity/KnownRootVariablesCanary.sol:KnownRootVariablesCanary",
        f"{os.getcwd()}/lib/bao-base/bin/solidity/KnownRootVariablesCanary.sol:KnownRootVariablesCanary",
    ],
)
def test_the_known_contract_is_found_however_its_path_is_written(written):
    # forge drops a leading ./ from the source it records, and validate names bao-base's folder as run finds it
    assert listed([_compiled({**_KNOWN_LAYOUT, "src/A.sol:A": []})], written) == []


# ── with the real forge ──────────────────────────────────────────────────────────────────────────────

SOURCE = """// SPDX-License-Identifier: MIT
pragma solidity 0.8.30;

contract Base {
    /// @custom:storage-location erc7201:example.storage.Base
    struct BaseStorage {
        uint64 initialized;
        mapping(address => uint256) balances;
    }
}

contract RootAndNamespaced is Base {
    uint256 public first;
    address public second;
}

contract OnlyNamespaced is Base {}
"""


@pytest.fixture
def built(tmp_path, monkeypatch):
    """The build-infos of a project holding SOURCE, built as bao-validate builds, and the known contract as named from
    the project's folder, which the test runs in, as validate runs in a project's."""
    (tmp_path / "foundry.toml").write_text("[profile.default]\n")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "Storage.sol").write_text(SOURCE)
    known = os.path.relpath(KNOWN_SOURCE, tmp_path)
    build = subprocess.run(
        ["forge", "build", "src", known]
        + ["--build-info", "--build-info-path", "build-info", "--extra-output", "storageLayout"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert build.returncode == 0, build.stdout + build.stderr
    monkeypatch.chdir(tmp_path)
    return storage_successor.compiled_build_infos("build-info"), f"{known}:KnownRootVariablesCanary"


def test_root_variables_are_listed_and_namespaced_fields_and_the_known_contract_are_not(built):
    build_infos, known = built

    assert listed(build_infos, known) == [
        "src/Storage.sol:RootAndNamespaced first slot 0 offset 0",
        "src/Storage.sol:RootAndNamespaced second slot 1 offset 0",
    ]


def test_a_root_variable_is_named_at_its_declaration(built):
    # each root variable of a contract checked is a problem at the line that declares it
    build_infos, known = built

    found = check(build_infos, ["src/Storage.sol:RootAndNamespaced", "src/Storage.sol:OnlyNamespaced"], known, "src/")

    assert [str(problem) for problem in found.problems] == [
        "src/Storage.sol:13: first is a root variable of RootAndNamespaced: slot 0, offset 0",
        "src/Storage.sol:14: second is a root variable of RootAndNamespaced: slot 1, offset 0",
    ]
