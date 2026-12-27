"""End-to-end tests for upgrade_references over REAL OpenZeppelin output.

The rule: only the latest version of each upgradeable family must name its predecessor, so an older
version can be parked once the annotation naming it is deleted; any annotation that is present must
name its own family, and a version carries at most one.

The harness builds the fixture families exactly as validate builds src (a fresh build-info), runs
OpenZeppelin upgrades-core validate and `storage-successor --list` on it, then runs the check validate
runs on their output with its scope set to one fixture file — so each test audits one family in
isolation, and the report format the check parses is the one OpenZeppelin actually writes.

Skipped if forge is unavailable.
"""

import os
import pathlib
import shutil
import subprocess
import sys

import pytest

from bao_base import log
from bao_base import upgrade_references as mod
from bao_base.checks import Location, Problem

ROOT = pathlib.Path(__file__).resolve().parents[2]  # bao-base root
FIXTURES = "test/fixtures/upgrade-references"
# Each pytest-xdist worker runs the module fixture below, so each builds into a folder and cache of its own,
# named by the worker. Shared, one worker's forced build cleared the folder another was reading, and its
# report overwrote the one another was reading. `main` is the one process of a run without workers.
WORKER = os.environ.get("PYTEST_XDIST_WORKER", "main")


@pytest.fixture(scope="module")
def inputs(forge_project):
    """The OpenZeppelin report and bao-link list for a fresh build of every fixture family, built in a project
    of the run's own (conftest's `forge_project`), never in the repository."""
    if shutil.which("forge") is None:
        pytest.skip("forge not available")
    out = forge_project / "out" / "_upgrade_references" / WORKER
    build_info = out / "build-info"
    subprocess.run(
        [
            "forge",
            "build",
            FIXTURES,
            "--force",
            "--out",
            str(out),
            "--cache-path",
            str(forge_project / "cache" / "_upgrade_references" / WORKER),
            "--build-info",
            "--build-info-path",
            str(build_info),
            "--extra-output",
            "storageLayout",
        ],
        cwd=forge_project,
        check=True,
        capture_output=True,
        text=True,
    )
    # OpenZeppelin itself must accept every fixture: each one is a failure of THIS audit only
    report = subprocess.run(
        ["npx", "@openzeppelin/upgrades-core", "validate", str(build_info)],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    bao_links = subprocess.run(
        [str(pathlib.Path(sys.executable).parent / "bao-storage-successor"), str(build_info), "--list"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    (out / "oz-validate.txt").write_text(report)
    (out / "bao-upgrade-links.txt").write_text(bao_links)
    return out / "oz-validate.txt", out / "bao-upgrade-links.txt"


def found(inputs, scope):
    """The problems the check finds in the family `scope` names, reading the fixtures' text in bao-base."""
    report, bao_links = inputs
    links = dict(line.split() for line in bao_links.read_text().splitlines() if line.strip())
    return mod.check(ROOT, report, links, scope).problems


def audit(inputs, scope):
    """The problems the check finds in the family `scope` names, as printed."""
    return [str(problem) for problem in found(inputs, scope)]


def test_middle_version_without_annotation_passes(inputs):
    # a parked predecessor leaves the middle version unannotated; only the latest must name one
    assert audit(inputs, f"{FIXTURES}/MiddleUnannotated.sol") == []


def test_latest_version_without_annotation_fails(inputs):
    # the latest version's layout would never be checked against the version before it
    failures = audit(inputs, f"{FIXTURES}/LatestUnannotated.sol")
    assert len(failures) == 1
    assert "LatestUnannotated_v3: no @custom:oz-upgrades-from" in failures[0]


def test_a_missing_reference_is_named_at_the_contracts_line(inputs):
    # the problem is named at the declaration of the contract that names no predecessor
    fixture = f"{FIXTURES}/LatestUnannotated.sol"
    lines = (ROOT / fixture).read_text().splitlines()
    line = next(number for number, text in enumerate(lines, start=1) if "contract LatestUnannotated_v3 " in text)

    assert [problem.location if isinstance(problem, Problem) else None for problem in found(inputs, fixture)] == [
        Location(fixture, line)
    ]


def test_older_version_may_keep_its_annotation(inputs):
    # keeping an older version's annotation is allowed, as long as what it names still resolves
    assert audit(inputs, f"{FIXTURES}/AllAnnotated.sol") == []


def test_annotation_naming_another_family_fails_on_any_version(inputs):
    # the form check applies to every annotation present, not only the latest version's
    failures = audit(inputs, f"{FIXTURES}/ForeignMiddle.sol")
    assert len(failures) == 1
    assert "ForeignMiddle_v2: @custom:oz-upgrades-from references a non-ForeignMiddle_v* contract" in failures[0]


def test_both_annotations_fail_on_any_version(inputs):
    # a version carries exactly one annotation, whichever version it is
    failures = audit(inputs, f"{FIXTURES}/BothMiddle.sol")
    assert len(failures) == 1
    assert "BothMiddle_v2: declares BOTH" in failures[0]


def test_contract_outside_scope_is_not_audited(inputs):
    # validate scopes the audit to src/, so a fixture's unannotated latest version is not audited there
    assert audit(inputs, "src/") == []


def test_single_version_family_needs_no_annotation(inputs):
    # a first version has no predecessor to name
    assert audit(inputs, f"{FIXTURES}/SingleVersion.sol") == []


def test_an_initializer_that_names_its_contracts_predecessor_passes(inputs):
    # `<Name>Initializer_v<N>` brings a proxy to `<Name>_v<N>`, so both upgrade from the same version
    assert audit(inputs, f"{FIXTURES}/InitializerSamePredecessor.sol") == []


def test_an_initializer_of_a_first_version_needs_no_annotation(inputs):
    # its contract has no predecessor to name, and so it has none
    assert audit(inputs, f"{FIXTURES}/InitializerOfAFirstVersion.sol") == []


@pytest.mark.parametrize(
    "fixture, version, named, expected",
    [
        ("InitializerOtherPredecessor", 3, "InitializerOtherPredecessor_v1", "InitializerOtherPredecessor_v2"),
        ("InitializerNoPredecessor", 2, "no contract", "InitializerNoPredecessor_v1"),
    ],
)
def test_an_initializer_that_names_another_predecessor_than_its_contract_fails(
    inputs, fixture, version, named, expected
):
    # its storage would be compared with another version's than its contract's is, or with none
    failures = audit(inputs, f"{FIXTURES}/{fixture}.sol")
    assert len(failures) == 1
    assert (
        f"{fixture}Initializer_v{version}: names {named} as its predecessor, and {fixture}_v{version}, which it "
        f"initializes, names {expected}" in failures[0]
    )


def test_an_initializer_with_no_contract_of_its_name_and_version_fails(inputs):
    # nothing says which storage it is to write
    failures = audit(inputs, f"{FIXTURES}/InitializerNoContract.sol")
    assert len(failures) == 1
    assert (
        "InitializerNoContractInitializer_v2: the build has no InitializerNoContract_v2, which its name says it "
        "initializes" in failures[0]
    )


@pytest.mark.parametrize(
    "name, initialized",
    [
        ("PoolInitializer_v4", "Pool_v4"),
        ("PoolInitializer_v12", "Pool_v12"),
        ("PoolInitializer", None),
        ("Pool_v4", None),
        ("PoolInitializerRead_v4", None),
        ("Initializer_v1", None),
    ],
)
def test_the_contract_an_initializer_is_named_for(name, initialized):
    # the name before `Initializer`, at the initializer's own version
    assert mod.initialized_contract(name) == initialized


def test_report_whose_count_disagrees_with_its_lines_is_refused(tmp_path):
    # a change in the report's format must stop the audit, not leave it reading nothing and passing
    report = tmp_path / "oz-validate.txt"
    report.write_text(" ✔  src/Foo_v2.sol:Foo_v2\n\nSUCCESS (2 upgradeable contracts detected, 2 passed, 0 failed)\n")
    with pytest.raises(log.Failure, match="reports 2 upgradeable contracts but 1 contract lines"):
        mod.check(tmp_path, report, {}, "src/")


def test_predecessors_joins_the_report_links_and_the_bao_links(tmp_path):
    # each contract's predecessor by name: from the report where the contract carries @custom:oz-upgrades-from, and
    # from storage-successor's links where it carries @custom:bao-upgrades-from
    report = tmp_path / "oz-validate.txt"
    report.write_text(
        " ✔  src/Foo_v2.sol:Foo_v2 (upgrades from src/Foo_v1.sol:Foo_v1)\n"
        " ✔  src/Foo_v1.sol:Foo_v1\n"
        "\nSUCCESS (2 upgradeable contracts detected, 2 passed, 0 failed)\n"
    )

    assert mod.predecessors(report, {"Bar_v2": "Bar_v1"}) == {"Foo_v2": "Foo_v1", "Bar_v2": "Bar_v1"}
