"""Tests for supports-interface, validate's check that each contract answers ERC-165 truly for each interface a caller
asks for by its id, and that each such interface declares its functions.

The fixtures in test/fixtures/supports-interface are built once for the module with the real forge, as validate builds:
a build-info with syntax trees, in a project of the run's own (conftest's `forge_project`). Callers.sol asks for IFlat
and IInherits by their ids. Each test runs the check on that build, scoped to one fixture file, so that the check runs
its generated forge test in the project, and reads the problems it names for one contract, or the line it logs for a
contract that passes or a file it passes over.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from bao_base import log, storage_successor
from bao_base import supports_interface as mod

FIXTURES = "test/fixtures/supports-interface"
CALLERS = f"{FIXTURES}/Callers.sol"
CONTRACTS = f"{FIXTURES}/Contracts.sol"
SCOPE = f"{FIXTURES}/Scope.sol"
PASSES = f"{FIXTURES}/Passes.sol"
# the callers that ask for IFlat by its id, as each problem about IFlat names them
ASKERS_OF_FLAT = f"{CALLERS}:AsksFlat, {CALLERS}:AsksThroughChecker"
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

    def check(scope, ignored=(), checker_scope=()):
        return mod.check(
            build_infos, forge_project, build_info.parent / "supports-interface", scope, ignored, checker_scope
        )

    return check


def problems_of(run, scope, contract):
    """The problems the check, scoped to the fixture file `scope`, names for its contract `contract`."""
    return [problem for problem in run(scope).problems if problem.startswith(f"{scope}:{contract}: ")]


def test_a_contract_that_answers_the_interface_asked_for_passes(run, caplog):
    # AnswersFlat answers true for IFlat, which it inherits and AsksFlat asks for, and the check says so
    caplog.set_level(log.INFO1, logger=mod.__name__)

    assert problems_of(run, CONTRACTS, "AnswersFlat") == []
    assert f"{CONTRACTS}:AnswersFlat: answers truly for each interface asked for by its id" in caplog.messages


def test_a_contract_that_answers_false_for_an_interface_asked_for_it_inherits_is_named(run):
    # a caller that asks first refuses a contract that has the interface and answers false for it
    assert problems_of(run, CONTRACTS, "SilentOnFlat") == [
        f"{CONTRACTS}:SilentOnFlat: answers false for IFlat, which it inherits, asked for by its id in {ASKERS_OF_FLAT}"
    ]


def test_an_answer_its_linearization_loses_is_named(run):
    # its source names IFlat in a base's answer, but `super` reaches a later base that calls no `super`: the check reads
    # the answer by running the code, so it sees the false the source hides
    assert problems_of(run, CONTRACTS, "LostInLinearization") == [
        f"{CONTRACTS}:LostInLinearization: answers false for IFlat, which it inherits, asked for by its id in "
        f"{ASKERS_OF_FLAT}"
    ]


def test_a_contract_with_no_supports_interface_that_inherits_an_interface_asked_for_is_named(run):
    # a caller's question reverts on a contract with no supportsInterface
    assert problems_of(run, CONTRACTS, "NoSupportsInterface") == [
        f"{CONTRACTS}:NoSupportsInterface: has no supportsInterface, and inherits IFlat, asked for by its id in "
        f"{ASKERS_OF_FLAT}"
    ]


def test_a_contract_that_answers_true_for_an_interface_asked_for_it_does_not_inherit_is_named(run):
    # a caller that trusts the answer calls functions the contract may lack, or whose types differ
    assert problems_of(run, CONTRACTS, "ClaimsFlat") == [
        f"{CONTRACTS}:ClaimsFlat: answers true for IFlat, which it does not inherit, asked for by its id in "
        f"{ASKERS_OF_FLAT}"
    ]


def test_an_interface_named_only_in_a_supports_interface_is_not_asked_for(run):
    # INotAsked's id is named only inside a supportsInterface, an answer: no caller asks for it, so a contract that
    # inherits it need not answer it
    assert problems_of(run, CONTRACTS, "InheritsNotAskedSilent") == []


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
    assert run(SCOPE, checker_scope=(CALLERS,)).problems == [
        f"{CALLERS}:AsksThroughChecker: asks through ERC165Checker, which answers false for a call that fails",
        f"{SCOPE}:ConcreteSilentOnFlat: answers false for IFlat, which it inherits, asked for by its id in "
        f"{ASKERS_OF_FLAT}",
    ]


def test_an_abstract_contract_and_one_outside_the_scope_are_not_checked(run):
    # of the scope file's two contracts that answer false for IFlat, the check names only the concrete one, and no
    # contract or caller of another fixture file
    assert run(SCOPE).problems == [
        f"{SCOPE}:ConcreteSilentOnFlat: answers false for IFlat, which it inherits, asked for by its id in "
        f"{ASKERS_OF_FLAT}"
    ]


def test_a_file_exempted_is_passed_over(run, caplog):
    # an ignore entry passes a file over, and the check says so
    caplog.set_level("INFO", logger=mod.__name__)

    assert run(SCOPE, [SCOPE]).problems == []
    assert f"{SCOPE}:ConcreteSilentOnFlat: supports-interface check ignored via .validate-ignore" in caplog.messages


def test_an_exemption_for_a_file_whose_contracts_pass_is_stale(run):
    # an ignore entry that exempts nothing is a problem, so the ignore file holds no dead entry
    assert run(PASSES, [PASSES]).problems == [
        f'stale .validate-ignore entry: supports-interface "{PASSES}" — check passes, remove from .validate-ignore'
    ]


def test_the_command_reports_the_check_of_a_build_info_folder(forge_project, build_info):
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
        f"    * {SCOPE}:ConcreteSilentOnFlat: answers false for IFlat, which it inherits, asked for by its id in "
        f"{ASKERS_OF_FLAT}"
    ) in lines, result.stdout
