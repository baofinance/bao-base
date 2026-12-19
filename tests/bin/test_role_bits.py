"""Tests for role-bits, validate's check that no two roles in a contract share a bit, and that each role keeps its bit
in later versions.

The fixtures in test/fixtures/role-bits are built once for the module with the real forge, as validate builds: a
build-info with syntax trees, in a project of the run's own (conftest's `forge_project`). Each test runs the check on
that build, scoped to one fixture file, and reads the problems it names for one contract, or the line it logs for a
contract that passes. The tests give the check each contract's predecessor by name, as validate reads them from
upgrades-core's report and from storage-successor.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from bao_base import log, storage_successor
from bao_base import role_bits as mod
from bao_base.checks import Location, Problem

BAO_BASE = Path(__file__).resolve().parents[2]
FIXTURES = "test/fixtures/role-bits"
WITHIN = f"{FIXTURES}/Within.sol"
INHERITANCE_LIST = f"{FIXTURES}/InheritanceList.sol"
SCOPE = f"{FIXTURES}/Scope.sol"
VERSIONS = f"{FIXTURES}/Versions.sol"
SCRIPT = Path(sys.executable).parent / "bao-role-bits"
# Each pytest-xdist worker runs the module fixture below, so each builds into a folder and cache of its own.
WORKER = os.environ.get("PYTEST_XDIST_WORKER", "main")


@pytest.fixture(scope="module")
def build_info(forge_project):
    """The build-info folder of a fresh build of the fixtures."""
    out = forge_project / "out" / "_role_bits" / WORKER
    build = subprocess.run(
        ["forge", "build", FIXTURES, "--force", "--out", str(out)]
        + ["--cache-path", str(forge_project / "cache" / "_role_bits" / WORKER)]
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


def said(problem: Problem | str) -> str:
    """`problem` as its file and its text, `<file>:<text>`, the line left out: the tests of what a problem says read
    it so, and the tests of where read its location."""
    assert isinstance(problem, Problem), problem
    return f"{problem.location.file}:{problem.text}"


def problems_of(build_infos, scope, contract, predecessors=None):
    """The problems the check, scoped to the fixture file `scope`, names for its contract `contract`, each as `said`
    gives it."""
    found = (said(problem) for problem in mod.check(build_infos, predecessors or {}, scope).problems)
    return [problem for problem in found if problem.startswith(f"{scope}:{contract}: ")]


def located(build_infos, scope, contract):
    """The location of each problem the check, scoped to the fixture file `scope`, names for its contract
    `contract`."""
    found = mod.check(build_infos, {}, scope).problems
    return [
        problem.location
        for problem in found
        if isinstance(problem, Problem) and problem.text.startswith(f"{contract}: ")
    ]


def line_of(fixture, text):
    """The number of the line of the fixture file `fixture` that holds `text`."""
    lines = (BAO_BASE / fixture).read_text().splitlines()
    return next(number for number, line in enumerate(lines, start=1) if text in line)


def test_distinct_one_bit_roles_pass(build_infos, logged_at_info1):
    # each role on a bit of its own passes, and the check says each role's bit
    assert problems_of(build_infos, WITHIN, "Distinct") == []
    assert (
        f"{WITHIN}:Distinct: each role has a bit of its own: FIRST_ROLE bit 0, SECOND_ROLE bit 1"
        in logged_at_info1.messages
    )


def test_two_roles_on_one_bit_are_named(build_infos):
    # granting either role grants both: the problem names the roles, the bit, and where each is declared
    assert problems_of(build_infos, WITHIN, "Shared") == [
        f"{WITHIN}:Shared: FIRST_ROLE and SECOND_ROLE share bit 1\n"
        "  FIRST_ROLE: bit 1, constant of Shared\n"
        "  SECOND_ROLE: bit 1, constant of Shared"
    ]


def test_a_role_a_base_declares_is_counted(build_infos):
    # a base's role is a role of every contract that inherits it
    assert problems_of(build_infos, WITHIN, "DerivedOnBaseBit") == [
        f"{WITHIN}:DerivedOnBaseBit: BASE_ROLE and DERIVED_ROLE share bit 0\n"
        "  BASE_ROLE: bit 0, constant of BaseWithRole\n"
        "  DERIVED_ROLE: bit 0, constant of DerivedOnBaseBit"
    ]


def test_a_base_immutable_takes_the_bit_its_derived_contract_passes(build_infos, logged_at_info1):
    # harbor's reward bases: the distributor's immutables take the bits the pool gives through the accumulator's
    # constructor, and a private _X_ROLE is the role X_ROLE it gives
    assert problems_of(build_infos, WITHIN, "Pool") == []
    assert (
        f"{WITHIN}:Pool: each role has a bit of its own: "
        "MANAGER_ROLE bit 0, REBALANCER_ROLE bit 1, DEPOSITOR_ROLE bit 2, EXEMPT_ROLE bit 3"
    ) in logged_at_info1.messages


def test_a_base_immutable_given_another_roles_bit_is_named(build_infos):
    # a pool that gives its public rebalancer role to the base's manager role makes the two one role
    assert problems_of(build_infos, WITHIN, "PoolGivingAPublicRole") == [
        f"{WITHIN}:PoolGivingAPublicRole: MANAGER_ROLE and REBALANCER_ROLE share bit 1\n"
        "  MANAGER_ROLE: bit 1, immutable of Distributor, given by PoolGivingAPublicRole\n"
        "  REBALANCER_ROLE: bit 1, constant of PoolGivingAPublicRole"
    ]


def test_a_base_argument_in_the_inheritance_list_is_followed(build_infos, logged_at_info1):
    # a base's constructor arguments given in the inheritance list are read as those given in a constructor's header
    assert problems_of(build_infos, INHERITANCE_LIST, "PoolByInheritanceList") == []
    assert (
        f"{INHERITANCE_LIST}:PoolByInheritanceList: each role has a bit of its own: MANAGER_ROLE bit 0, "
        "DEPOSITOR_ROLE bit 2"
    ) in logged_at_info1.messages


def test_a_private_name_with_another_bit_is_named(build_infos):
    # _MANAGER_ROLE names the bit for the base's MANAGER_ROLE: a pool that gives the base another bit has one role on
    # two bits
    assert (
        f"{WITHIN}:PoolWithSwappedRoles: MANAGER_ROLE has bit 0 and bit 2\n"
        "  _MANAGER_ROLE: bit 0, constant of PoolWithSwappedRoles\n"
        "  MANAGER_ROLE: bit 2, immutable of Distributor, given by PoolWithSwappedRoles"
    ) in problems_of(build_infos, WITHIN, "PoolWithSwappedRoles")


@pytest.mark.parametrize(
    ("contract", "role", "value"),
    [("NoBit", "NONE_ROLE", "0b0"), ("TwoBits", "BOTH_ROLE", "0b11")],
)
def test_a_role_that_is_not_one_bit_is_named(build_infos, contract, role, value):
    # a role is one bit: a role of none checks nothing, and a role of two shares a bit with each role of either
    assert problems_of(build_infos, WITHIN, contract) == [
        f"{WITHIN}:{contract}: {role} is {value}, not one bit\n  {role}: {value}, constant of {contract}"
    ]


def test_a_role_set_at_deployment_is_named(build_infos):
    # a bit given by the deployed contract's own constructor parameter is not in the source, so the check cannot see it
    assert problems_of(build_infos, WITHIN, "SetAtDeployment") == [
        f"{WITHIN}:SetAtDeployment: MANAGER_ROLE is set at deployment, by SetAtDeployment's constructor parameter "
        "managerRole",
        f"{WITHIN}:SetAtDeployment: DEPOSITOR_ROLE is set at deployment, by SetAtDeployment's constructor parameter "
        "depositorRole",
    ]


def test_a_role_it_cannot_resolve_is_named(build_infos):
    # an expression outside what the check evaluates is named, with its file and line
    line = line_of(WITHIN, "HASHED_ROLE =")
    assert problems_of(build_infos, WITHIN, "Unevaluated") == [
        f'{WITHIN}:Unevaluated: HASHED_ROLE has a value the check cannot evaluate: keccak256("HASHED_ROLE"), at '
        f"{WITHIN}:{line}"
    ]


def test_a_role_in_storage_is_named(build_infos):
    # a role held in storage can change, so it is no role the check can read
    assert problems_of(build_infos, WITHIN, "Stored") == [
        f"{WITHIN}:Stored: STORED_ROLE is a storage variable; a role is a constant or an immutable"
    ]


@pytest.mark.parametrize(
    ("contract", "role", "origin"),
    [
        ("FileLevelOverlap", "FILE_LEVEL_ROLE", f"constant at file level in {WITHIN}"),
        ("LibraryOverlap", "LIBRARY_ROLE", "constant of library LibraryRoles"),
    ],
)
def test_a_role_declared_outside_the_contract_that_its_code_names_is_counted(build_infos, contract, role, origin):
    # a role the contract's code names is one of its roles, wherever it is declared
    assert problems_of(build_infos, WITHIN, contract) == [
        f"{WITHIN}:{contract}: {role} and OWN_ROLE share bit 0\n"
        f"  {role}: bit 0, {origin}\n"
        f"  OWN_ROLE: bit 0, constant of {contract}"
    ]


def test_an_unnamed_bit_is_named_at_its_use(build_infos):
    # every bit the contract uses has a role name, so no bit it checks is outside the check: one used without is named
    # at the line it is used on
    assert problems_of(build_infos, WITHIN, "UnnamedBit") == [
        f"{WITHIN}:UnnamedBit: _ROLE_3 is used without a role name"
    ]
    assert located(build_infos, WITHIN, "UnnamedBit") == [Location(WITHIN, line_of(WITHIN, "return _ROLE_3;"))]


def test_a_shared_bit_is_named_at_the_contracts_line(build_infos):
    # a problem of the contract's roles together is named at the contract's declaration
    assert located(build_infos, WITHIN, "Shared") == [Location(WITHIN, line_of(WITHIN, "contract Shared "))]


def test_an_abstract_contract_and_a_contract_outside_the_scope_are_not_checked(build_infos):
    # the check reads only concrete contracts in its scope: not the abstract contract beside the one it names, and not
    # the other fixture files' contracts
    assert [said(problem) for problem in mod.check(build_infos, {}, SCOPE).problems] == [
        f"{SCOPE}:ConcreteOverlap: FIRST_ROLE and SECOND_ROLE share bit 0\n"
        "  FIRST_ROLE: bit 0, constant of ConcreteOverlap\n"
        "  SECOND_ROLE: bit 0, constant of ConcreteOverlap"
    ]


def test_a_successor_that_keeps_each_bit_passes(build_infos, logged_at_info1):
    # a version that keeps each role's bit, and adds a role on a bit no earlier version used, passes
    assert problems_of(build_infos, VERSIONS, "Kept_v2", {"Kept_v2": "Kept_v1"}) == []
    assert f"{VERSIONS}:Kept_v2: its roles keep the bits of Kept_v1" in logged_at_info1.messages


def test_a_role_moved_to_another_bit_is_named(build_infos):
    # the proxy keeps each account's bits, so a role moved to another bit leaves its holders on the old one
    assert problems_of(build_infos, VERSIONS, "Moved_v2", {"Moved_v2": "Moved_v1"}) == [
        f"{VERSIONS}:Moved_v2: B_ROLE is bit 2; Moved_v1 has it at bit 1"
    ]


def test_a_bit_an_earlier_version_gave_is_not_given_to_another_role(build_infos):
    # a removed role is not revoked: the holders of B_ROLE's bit, given in v1 and absent in v2, would hold v3's C_ROLE
    predecessors = {"Reused_v3": "Reused_v2", "Reused_v2": "Reused_v1"}
    assert problems_of(build_infos, VERSIONS, "Reused_v3", predecessors) == [
        f"{VERSIONS}:Reused_v3: C_ROLE takes bit 1, which Reused_v1 gives B_ROLE"
    ]


def test_a_predecessor_that_is_not_a_contract_in_the_scope_is_named(build_infos):
    # a predecessor the check cannot read is named, not passed over
    assert problems_of(build_infos, VERSIONS, "Kept_v2", {"Kept_v2": "Absent_v1"}) == [
        f"{VERSIONS}:Kept_v2: its predecessor Absent_v1 matches 0 concrete contracts in {VERSIONS}; the check needs one"
    ]


def test_predecessors_that_return_to_a_contract_are_named(build_infos):
    # a chain of predecessors that returns to a contract has no first version: the check names it and stops there
    predecessors = {"Kept_v2": "Kept_v1", "Kept_v1": "Kept_v2"}
    assert problems_of(build_infos, VERSIONS, "Kept_v2", predecessors) == [
        f"{VERSIONS}:Kept_v2: its predecessors return to Kept_v2: Kept_v2, Kept_v1, Kept_v2"
    ]


def test_the_command_reports_the_check_of_a_build_info_folder(build_info, tmp_path, see):
    # the entry point reads the predecessors from an upgrades-core report and the build's bao links, runs the check on
    # the build-info folder, and fails naming each problem
    report = tmp_path / "oz-validate.txt"
    report.write_text(NO_UPGRADEABLE_CONTRACTS)

    result = subprocess.run(
        [str(SCRIPT), str(build_info), str(report), "--scope", SCOPE],
        cwd=BAO_BASE,
        env={**os.environ, "COLUMNS": "1000"},
        capture_output=True,
        text=True,
    )

    lines = result.stdout.splitlines()
    assert result.returncode == 1, result.stdout + result.stderr
    assert (
        f"    * {SCOPE}:{line_of(SCOPE, 'contract ConcreteOverlap')}: ConcreteOverlap: FIRST_ROLE and SECOND_ROLE "
        "share bit 0" + see(BAO_BASE, "role-bits") in lines
    ), result.stdout


# What upgrades-core reports for a build with no upgradeable contracts.
NO_UPGRADEABLE_CONTRACTS = "\nSUCCESS (0 upgradeable contracts detected, 0 passed, 0 failed)\n"


def test_the_command_reads_directives(tmp_path):
    # run alone, the check takes a line a directive exempts out of its problems, as validate does: here, a contract
    # whose two roles share a bit, in a project of its own
    project = tmp_path / "project"
    (project / "src").mkdir(parents=True)
    (project / "foundry.toml").write_text("[profile.default]\n")
    (project / "src" / "Shared.sol").write_text(
        "// SPDX-License-Identifier: MIT\npragma solidity 0.8.30;\n\n"
        "// bao-validate-disable-next-line role-bits the two roles are one role under two names\n"
        "contract Shared {\n"
        "    uint256 public constant FIRST_ROLE = 1 << 0;\n"
        "    uint256 public constant SECOND_ROLE = 1 << 0;\n"
        "}\n"
    )
    build = subprocess.run(
        ["forge", "build", "src", "--build-info", "--build-info-path", "build-info"],
        cwd=project,
        capture_output=True,
        text=True,
    )
    assert build.returncode == 0, build.stdout + build.stderr
    (project / "oz-validate.txt").write_text(NO_UPGRADEABLE_CONTRACTS)

    result = subprocess.run(
        [str(SCRIPT), "build-info", "oz-validate.txt", "--scope", "src/"],
        cwd=project,
        env={**os.environ, "COLUMNS": "1000"},
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert (
        "✓ no two roles in a contract in src/ share a bit, and each keeps its bit in later versions"
        in result.stdout.splitlines()
    ), result.stdout
