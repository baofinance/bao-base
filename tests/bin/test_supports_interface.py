"""Tests for supports-interface, validate's check that each contract answers ERC-165 true for each interface it
inherits and false for every other, and that each caller asks in a way that can be answered.

The fixtures in test/fixtures/supports-interface are built once for the module with the real forge, as validate builds:
a build-info with syntax trees, in a project of the run's own (conftest's `forge_project`). Callers.sol asks for IFlat
and IInherits by their ids. Each test runs the check on that build, scoped to one fixture file, so that the check runs
its generated forge test in the project, and reads the problems it names for one contract, or the line it logs for a
contract that passes.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from bao_base import BAO_BASE, log, storage_successor
from bao_base import supports_interface as mod
from bao_base.checks import Location, Problem

FIXTURES = "test/fixtures/supports-interface"
CALLERS = f"{FIXTURES}/Callers.sol"
CONTRACTS = f"{FIXTURES}/Contracts.sol"
SCOPE = f"{FIXTURES}/Scope.sol"
SCRIPT = Path(sys.executable).parent / "bao-supports-interface"
# Each pytest-xdist worker runs the module fixture below, so each builds into a folder and cache of its own.
WORKER = os.environ.get("PYTEST_XDIST_WORKER", "main")


@pytest.fixture(scope="module")
def build_info(forge_project):
    """The build-info folder of a fresh build of the fixtures."""
    out = forge_project / "out" / "_supports_interface" / WORKER
    build = subprocess.run(
        ["forge", "build", FIXTURES, "--force", "--out", str(out)]
        + ["--cache-path", str(forge_project / "cache" / "_supports_interface" / WORKER)]
        + ["--build-info", "--build-info-path", str(out / "build-info")],
        cwd=forge_project,
        capture_output=True,
        text=True,
    )
    assert build.returncode == 0, build.stdout + build.stderr
    return out / "build-info"


@pytest.fixture(scope="module")
def run(forge_project, build_info):
    """The check of the fixtures' build, scoped to a fixture file, with the files given exempted: it writes its forge
    test beside the build, and runs it in the project."""
    build_infos = storage_successor.compiled_build_infos(str(build_info))

    def check(scope, checker_scope=()):
        return mod.check(build_infos, forge_project, build_info.parent / "supports-interface", scope, checker_scope)

    return check


def said(problem: Problem | str) -> str:
    """`problem` as its file and its text, `<file>:<text>`, the line left out: the tests of what a problem says read
    it so, and the tests of where read its location."""
    assert isinstance(problem, Problem), problem
    return f"{problem.location.file}:{problem.text}"


def problems_of(run, scope, contract):
    """The problems the check, scoped to the fixture file `scope`, names for its contract `contract`, each as `said`
    gives it."""
    return [said(problem) for problem in run(scope).problems if said(problem).startswith(f"{scope}:{contract}: ")]


def located(run, scope, contract):
    """The location of each problem the check, scoped to the fixture file `scope`, names for its contract
    `contract`."""
    return [
        problem.location
        for problem in run(scope).problems
        if isinstance(problem, Problem) and problem.text.startswith(f"{contract}: ")
    ]


def line_of(fixture, text):
    """The number of the line of the fixture file `fixture` that holds `text`."""
    lines = (BAO_BASE / fixture).read_text().splitlines()
    return next(number for number, line in enumerate(lines, start=1) if text in line)


def test_a_contract_that_answers_each_interface_it_inherits_passes(run, caplog):
    # AnswersFlat answers true for IFlat, IOther and IERC165, which it inherits, whether a caller asks for them or not,
    # and false for the build's other interfaces: the check says so
    caplog.set_level(log.INFO1, logger=mod.__name__)

    assert problems_of(run, CONTRACTS, "AnswersFlat") == []
    assert (
        f"{CONTRACTS}:AnswersFlat: answers true for each interface it inherits, and false for the others"
        in caplog.messages
    )


def test_an_interface_with_the_id_of_one_inherited_is_not_on_the_false_side(run):
    # ICopyOfFlat declares IFlat's functions, so has IFlat's id: AnswersFlat, which inherits IFlat, answers true for
    # that id, and is not named for ICopyOfFlat, which it does not inherit
    assert problems_of(run, CONTRACTS, "AnswersFlat") == []


def test_a_contract_that_answers_false_for_an_interface_it_inherits_is_named(run):
    # a caller that asks first refuses a contract that has the interface and answers false for it
    assert problems_of(run, CONTRACTS, "SilentOnFlat") == [
        f"{CONTRACTS}:SilentOnFlat: answers false for IFlat, which it inherits"
    ]


def test_an_interface_a_base_brings_is_in_the_set(run):
    # IERC5313, from OpenZeppelin's folder, comes to SilentOnABasesInterface through a base of the fixture's, and is
    # answered false
    assert problems_of(run, CONTRACTS, "SilentOnABasesInterface") == [
        f"{CONTRACTS}:SilentOnABasesInterface: answers false for IERC5313, which it inherits"
    ]


def test_an_interface_with_no_function_is_not_checked(run, caplog):
    # IEventsOnly's id is 0x00000000, which says nothing a caller could call: a contract that inherits it and answers
    # false for that id passes
    caplog.set_level(log.INFO1, logger=mod.__name__)

    assert problems_of(run, CONTRACTS, "InheritsAnInterfaceWithNoFunction") == []
    assert (
        f"{CONTRACTS}:InheritsAnInterfaceWithNoFunction: answers true for each interface it inherits, and false for "
        "the others" in caplog.messages
    )


def test_an_answer_its_linearization_loses_is_named(run):
    # its source names IFlat in a base's answer, but `super` reaches a later base that calls no `super`: the check reads
    # the answer by running the code, so it sees the false the source hides
    assert problems_of(run, CONTRACTS, "LostInLinearization") == [
        f"{CONTRACTS}:LostInLinearization: answers false for IFlat, which it inherits"
    ]


def test_a_contract_with_no_supports_interface_that_inherits_an_interface_is_named(run):
    # a caller's question reverts on a contract with no supportsInterface, though it has an interface to answer
    assert problems_of(run, CONTRACTS, "NoSupportsInterface") == [
        f"{CONTRACTS}:NoSupportsInterface: has no supportsInterface, and inherits IOther"
    ]


def test_a_contract_that_answers_true_for_an_interface_it_does_not_inherit_is_named(run):
    # the false side is every interface of the build that the contract does not inherit, IOther though no caller asks
    # for it: a caller that trusts the answer calls functions the contract may lack, or whose types differ
    assert problems_of(run, CONTRACTS, "ClaimsOther") == [
        f"{CONTRACTS}:ClaimsOther: answers true for IOther, which it does not inherit"
    ]


def test_a_contract_that_answers_true_for_the_invalid_id_is_named(run):
    # EIP-165 requires false for 0xffffffff
    assert problems_of(run, CONTRACTS, "AnswersTheInvalidId") == [
        f"{CONTRACTS}:AnswersTheInvalidId: answers true for 0xffffffff, which EIP-165 requires answered false"
    ]


def test_a_contract_that_links_a_library_is_read(run):
    # a contract's code holds a placeholder for each library it links: the check fills it, so the code runs
    assert problems_of(run, CONTRACTS, "LinksALibrary") == []


def test_a_caller_that_asks_for_an_interface_that_inherits_functions_is_named(run):
    # an interface's id leaves out the functions it inherits, so a true answer does not cover them
    assert problems_of(run, CALLERS, "AsksInherits") == [
        f"{CALLERS}:AsksInherits: asks for IInherits by its id, which leaves out the functions it inherits from "
        "IBaseOfInherits"
    ]


def test_a_caller_that_asks_through_erc165_checker_is_named(run):
    # ERC165Checker answers false for a call that fails, reading a cause into the failure: a caller asks directly
    assert problems_of(run, CALLERS, "AsksThroughChecker") == [
        f"{CALLERS}:AsksThroughChecker: asks through ERC165Checker, which answers false for a call that fails"
    ]


def test_a_caller_the_checker_scope_takes_is_refused_erc165_checker_alone(run):
    # the checker scope takes callers outside the scope for the ERC165Checker rule alone: there the caller that asks
    # through it is named, and the caller that asks for an interface that inherits functions is not
    assert [said(problem) for problem in run(SCOPE, checker_scope=(CALLERS,)).problems] == [
        f"{CALLERS}:AsksThroughChecker: asks through ERC165Checker, which answers false for a call that fails",
        f"{SCOPE}:ConcreteSilentOnFlat: answers false for IFlat, which it inherits",
    ]


def test_an_abstract_contract_and_one_outside_the_scope_are_not_checked(run):
    # of the scope file's two contracts that answer false for IFlat, the check names only the concrete one, and no
    # contract or caller of another fixture file
    assert [said(problem) for problem in run(SCOPE).problems] == [
        f"{SCOPE}:ConcreteSilentOnFlat: answers false for IFlat, which it inherits"
    ]


def test_an_answer_is_named_at_the_contracts_line(run):
    # a problem of a contract's answer is named at the contract's declaration
    assert located(run, CONTRACTS, "SilentOnFlat") == [
        Location(CONTRACTS, line_of(CONTRACTS, "contract SilentOnFlat "))
    ]


def test_a_caller_is_named_at_its_interface_id(run):
    # a problem of a caller is named at the line that asks: its `type(I).interfaceId`
    assert located(run, CALLERS, "AsksInherits") == [Location(CALLERS, line_of(CALLERS, "type(IInherits).interfaceId"))]


def test_the_command_reports_the_check_of_a_build_info_folder(forge_project, build_info, see):
    # the entry point, typed in the project, runs the check on the build-info folder, and fails naming each problem
    result = subprocess.run(
        [str(SCRIPT), str(build_info), "--scope", SCOPE],
        cwd=forge_project,
        env={**os.environ, "COLUMNS": "1000"},
        capture_output=True,
        text=True,
    )

    lines = result.stdout.splitlines()
    assert result.returncode == 1, result.stdout + result.stderr
    assert (
        f"    * {SCOPE}:{line_of(SCOPE, 'contract ConcreteSilentOnFlat ')}: ConcreteSilentOnFlat: answers false for "
        "IFlat, which it inherits" + see(forge_project, "supports-interface")
    ) in lines, result.stdout


def test_the_command_reads_directives(tmp_path):
    # run alone, the check takes a line a directive exempts out of its problems, as validate does: here, a caller that
    # asks through ERC165Checker, in a project of its own
    project = tmp_path / "project"
    (project / "src").mkdir(parents=True)
    (project / "foundry.toml").write_text("[profile.default]\n")
    (project / "src" / "ERC165Checker.sol").write_text(
        "// SPDX-License-Identifier: MIT\npragma solidity 0.8.30;\n\n"
        "library ERC165Checker {\n"
        "    function supportsInterface(address, bytes4) internal pure returns (bool) {\n"
        "        return false;\n"
        "    }\n"
        "}\n"
    )
    (project / "src" / "Asker.sol").write_text(
        "// SPDX-License-Identifier: MIT\npragma solidity 0.8.30;\n\n"
        'import {ERC165Checker} from "./ERC165Checker.sol";\n\n'
        "contract Asker {\n"
        "    function asks(address target) external pure returns (bool) {\n"
        "        // bao-validate-disable-next-line supports-interface the answer is advice, and decides nothing\n"
        "        return ERC165Checker.supportsInterface(target, 0x01ffc9a7);\n"
        "    }\n"
        "}\n"
    )
    build = subprocess.run(
        ["forge", "build", "src", "--build-info", "--build-info-path", "build-info"],
        cwd=project,
        capture_output=True,
        text=True,
    )
    assert build.returncode == 0, build.stdout + build.stderr

    result = subprocess.run(
        [str(SCRIPT), "build-info", "--scope", "src/"],
        cwd=project,
        env={**os.environ, "COLUMNS": "1000"},
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert (
        "✓ each contract in src/ answers supportsInterface true for each interface it inherits, and false for the "
        "others" in result.stdout.splitlines()
    ), result.stdout
