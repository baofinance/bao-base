"""Tests for type-and-version, validate's check that each contract behind a proxy answers `typeAndVersion()` with its
own name.

The fixtures in test/fixtures/type-and-version are built once for the module with the real forge, as validate builds: a
build-info with syntax trees, in a project of the run's own (conftest's `forge_project`). Each test runs the check on
that build, scoped to one fixture file, and reads the problems it names for one contract, or the line it logs for a
contract that passes or a file it passes over.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from bao_base import log, storage_successor
from bao_base import type_and_version as mod

FIXTURES = "test/fixtures/type-and-version"
CASES = f"{FIXTURES}/Cases.sol"
SCOPE = f"{FIXTURES}/Scope.sol"
PASSES = f"{FIXTURES}/Passes.sol"
SCRIPT = Path(sys.executable).parent / "bao-type-and-version"
# Each pytest-xdist worker runs the module fixture below, so each builds into a folder and cache of its own.
WORKER = os.environ.get("PYTEST_XDIST_WORKER", "main")


@pytest.fixture(scope="module")
def build_info(forge_project):
    """The build-info folder of a fresh build of the fixtures."""
    out = forge_project / "out" / "_type_and_version" / WORKER
    build = subprocess.run(
        ["forge", "build", FIXTURES, "--force", "--out", str(out)]
        + ["--cache-path", str(forge_project / "cache" / "_type_and_version" / WORKER)]
        + ["--build-info", "--build-info-path", str(out / "build-info")],
        cwd=forge_project,
        capture_output=True,
        text=True,
    )
    assert build.returncode == 0, build.stdout + build.stderr
    return out / "build-info"


@pytest.fixture(scope="module")
def build_infos(build_info):
    return storage_successor.compiled_build_infos(str(build_info))


@pytest.fixture
def logged_at_info1(caplog):
    """`caplog`, holding what the check logs at INFO1, where it says each contract that passes."""
    caplog.set_level(log.INFO1, logger=mod.__name__)
    return caplog


def problems_of(build_infos, scope, contract):
    """The problems the check, scoped to the fixture file `scope`, names for its contract `contract`."""
    found = mod.check(build_infos, scope).problems
    return [problem for problem in found if problem.startswith(f"{scope}:{contract}: ")]


def test_a_contract_that_returns_its_own_name_passes(build_infos, logged_at_info1):
    # `return type(Named).name;` in Named itself passes, and the check says so
    assert problems_of(build_infos, CASES, "Named") == []
    assert f"{CASES}:Named: answers typeAndVersion() with its own name" in logged_at_info1.messages


@pytest.mark.parametrize("contract", ["Missing", "Internal"])
def test_a_contract_behind_a_proxy_without_type_and_version_is_named(build_infos, contract):
    # a caller cannot ask a contract with no typeAndVersion() of its own that it can call, internal included
    assert problems_of(build_infos, CASES, contract) == [f"{CASES}:{contract}: defines no external typeAndVersion()"]


def test_a_type_and_version_inherited_from_a_base_is_named(build_infos):
    # a base's typeAndVersion() answers with the base's name, not the name of the contract deployed
    assert problems_of(build_infos, CASES, "InheritsTheBases") == [
        f"{CASES}:InheritsTheBases: defines no external typeAndVersion() of its own; it inherits NamedBase's"
    ]


def test_a_type_and_version_that_returns_another_contracts_name_is_named(build_infos):
    # the copy into the next version that kept the old version's name answers as the old version
    assert problems_of(build_infos, CASES, "Copied") == [
        f"{CASES}:Copied: its typeAndVersion() is `return type(Named).name;`, not `return type(Copied).name;`"
    ]


def test_a_type_and_version_that_returns_a_literal_is_named(build_infos):
    # a literal is right until it is copied into the next version, so the compiler gives the name
    assert problems_of(build_infos, CASES, "Literal") == [
        f'{CASES}:Literal: its typeAndVersion() is `return "Literal";`, not `return type(Literal).name;`'
    ]


def test_a_type_and_version_of_more_than_one_statement_is_named(build_infos):
    # the check reads the one form, `return type(<the contract>).name;`, and names any other with its text
    assert problems_of(build_infos, CASES, "TwoStatements") == [
        f"{CASES}:TwoStatements: its typeAndVersion() is `name = type(TwoStatements).name; return name;`, not "
        "`return type(TwoStatements).name;`"
    ]


def test_a_type_and_version_with_no_statement_is_named(build_infos):
    # a body with no statement answers an empty name, and is named like any other form
    assert problems_of(build_infos, CASES, "EmptyBody") == [
        f"{CASES}:EmptyBody: its typeAndVersion() is ``, not `return type(EmptyBody).name;`"
    ]


def test_an_abstract_contract_a_contract_not_behind_a_proxy_and_one_outside_the_scope_are_not_checked(build_infos):
    # of the scope file's three contracts with no typeAndVersion(), the check names only the concrete one behind a
    # proxy, and none of the other fixture files' contracts
    assert mod.check(build_infos, SCOPE).problems == [f"{SCOPE}:BehindAProxy: defines no external typeAndVersion()"]


def test_a_file_exempted_is_passed_over(build_infos, caplog):
    # a contract deployed without typeAndVersion() is exempted by its file, and the check says it passed it over
    caplog.set_level("INFO", logger=mod.__name__)

    assert mod.check(build_infos, SCOPE, [SCOPE]).problems == []
    assert f"{SCOPE}:BehindAProxy: type-and-version check ignored via .validate-ignore" in caplog.messages


def test_an_exemption_for_a_file_whose_contracts_pass_is_stale(build_infos):
    # an ignore entry that exempts nothing is a problem, so the ignore file holds no dead entry
    assert mod.check(build_infos, PASSES, [PASSES]).problems == [
        f'stale .validate-ignore entry: type-and-version "{PASSES}" — check passes, remove from .validate-ignore'
    ]


def test_the_command_reports_the_check_of_a_build_info_folder(build_info):
    # the entry point runs the check on the build-info folder, and fails naming each problem
    result = subprocess.run(
        [str(SCRIPT), str(build_info), "--scope", SCOPE],
        env={**os.environ, "COLUMNS": "1000"},
        capture_output=True,
        text=True,
    )

    lines = result.stdout.splitlines()
    assert result.returncode == 1, result.stdout + result.stderr
    assert f"    * {SCOPE}:BehindAProxy: defines no external typeAndVersion()" in lines, result.stdout
