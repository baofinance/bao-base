"""upgrade-references: the latest version of each upgradeable family names its predecessor.

Without `@custom:oz-upgrades-from`, OpenZeppelin validates a contract in ISOLATION and never checks its
storage layout is compatible with the version before it — a silent gap (a re-ordered or inserted
namespaced field would ship unverified). A contract may instead carry `@custom:bao-upgrades-from`, which
OpenZeppelin ignores and storage_successor verifies. Either names `<path>:<Family>_v<N>`, and a
contract declares at most one.

Only the LATEST version (the highest `_v<N>`, N >= 2, of its family) must name one: the upgrade still to
be performed is from the deployed version to the latest, and an older version's link re-checks an upgrade
already made. An older version may keep its annotation, and every annotation present is checked for form
here — but OpenZeppelin follows every one it finds, so what it names must still compile. Parking a
version therefore means deleting the annotation that names it.

Whether the latest names the version actually deployed (v3 never shipped, so v4 should name v2) is not
checked: the report holds names only.

`<Name>Initializer_v<N>` is a contract that brings a proxy to `<Name>_v<N>`, from an earlier version or from
none. Whatever its version, it names the predecessor `<Name>_v<N>` names, so the storage it writes is compared
with the layout its contract is compared with, and it names none where its contract names none. One whose
contract is not in the build fails. That its storage is its contract's own is storage_successor's check.

Reads the report of OpenZeppelin upgrades-core `validate`, which lists each upgradeable contract on a
line of its own and appends "(upgrades from <path>:<Name>)" exactly when the contract carries
`@custom:oz-upgrades-from`, and the bao links: validate gives them from storage-successor, and the
command reads the `<successor> <predecessor>` lines of `storage-successor --list`. Only contracts whose
path starts with `--scope` are audited: the discipline is for the production versioned contracts, not
for a script/ contract whose name happens to end in "_v<n>".

A problem is named at the contract's declaration, found in its file's text under the folder the check is given. No
`bao-validate` directive exempts one: the remedy is the annotation.

Exit 0 if every audited contract passes; 1 otherwise.
"""

import argparse
import logging
import re
import sys
from collections.abc import Mapping
from pathlib import Path

from bao_base import log
from bao_base.checks import Check, Location, Problem, report
from bao_base.solidity_source import declarations
from bao_base.validate_directives import CheckId

LOGGER = logging.getLogger(__name__)

# a contract line of the report: a pass/fail mark, the contract, and its predecessor when it names one
_CONTRACT_LINE = re.compile(
    r"^\s*[✔✘]\s+(?P<path>\S+\.sol):(?P<name>[A-Za-z_]\w*)"
    r"(?: \(upgrades from \S+\.sol:(?P<predecessor>[A-Za-z_]\w*)\))?\s*$"
)
# the report's closing count, against which the parsed lines are checked
_DETECTED = re.compile(r"\((?P<count>\d+) upgradeable contracts? detected")
_VERSIONED = re.compile(r"^(?P<family>.+)_v(?P<version>\d+)$")
_INITIALIZER = re.compile(r"^(?P<initialized>.+)Initializer(?P<version>_v\d+)$")


def initialized_contract(name: str) -> str | None:
    """The contract that the contract `name` brings a proxy to: `<Name>_v<N>` for `<Name>Initializer_v<N>`, and none
    for any other name."""
    named = _INITIALIZER.match(name)
    return None if named is None else f"{named['initialized']}{named['version']}"


def contract_lines(upgrades_core_report: Path) -> list[re.Match[str]]:
    """Each contract line of the report of OpenZeppelin upgrades-core at `upgrades_core_report`, with the contract's
    `path`, its `name`, and the `predecessor` it names, if any. A report whose count disagrees with its lines stops the
    run."""
    text = upgrades_core_report.read_text()
    contracts = [match for match in map(_CONTRACT_LINE.match, text.splitlines()) if match]
    detected = _DETECTED.search(text)
    if detected is None:
        raise log.Failure(f"{upgrades_core_report} has no 'upgradeable contracts detected' count")
    if int(detected["count"]) != len(contracts):
        raise log.Failure(
            f"{upgrades_core_report} reports {detected['count']} upgradeable contracts "
            f"but {len(contracts)} contract lines were read from it"
        )
    return contracts


def predecessors(upgrades_core_report: Path, bao_predecessor: Mapping[str, str]) -> dict[str, str]:
    """The predecessor each contract names, by name: from its `@custom:oz-upgrades-from`, which the report of
    OpenZeppelin upgrades-core at `upgrades_core_report` shows, or else from its `@custom:bao-upgrades-from`, which
    `bao_predecessor` gives."""
    named = dict(bao_predecessor)
    for contract in contract_lines(upgrades_core_report):
        if contract["predecessor"] is not None:
            named[contract["name"]] = contract["predecessor"]
    return named


def check(root: Path, upgrades_core_report: Path, bao_predecessor: Mapping[str, str], scope: str) -> Check:
    """The check of each upgradeable contract whose path starts with `scope`, in the report of OpenZeppelin
    upgrades-core at `upgrades_core_report`, with each contract that fails as a problem at its declaration in the
    repository at `root`. `bao_predecessor` gives the predecessor each contract that carries
    `@custom:bao-upgrades-from` names. A report whose count disagrees with its lines stops the run, and so does a
    contract that fails and is not declared on one line of its file."""
    contracts = contract_lines(upgrades_core_report)
    audited = [
        (contract, versioned)
        for contract in contracts
        if contract["path"].startswith(scope) and (versioned := _VERSIONED.match(contract["name"]))
    ]
    latest: dict[str, int] = {}
    for _contract, versioned in audited:
        latest[versioned["family"]] = max(latest.get(versioned["family"], 0), int(versioned["version"]))
    in_build = {contract["name"] for contract in contracts}
    named = predecessors(upgrades_core_report, bao_predecessor)
    failed: list[tuple[re.Match[str], str]] = []
    for contract, versioned in audited:
        name = contract["name"]
        family = versioned["family"]
        version = int(versioned["version"])
        oz_predecessor = contract["predecessor"]
        bao = bao_predecessor.get(name)
        predecessor = oz_predecessor if oz_predecessor is not None else bao
        if oz_predecessor is not None and bao is not None:
            failed.append(
                (
                    contract,
                    f"{name}: declares BOTH @custom:oz-upgrades-from and @custom:bao-upgrades-from — use exactly one",
                )
            )
        elif (initialized := initialized_contract(name)) is not None:
            expected = named.get(initialized)
            if initialized not in in_build:
                failed.append((contract, f"{name}: the build has no {initialized}, which its name says it initializes"))
            elif predecessor != expected:
                failed.append(
                    (
                        contract,
                        f"{name}: names {predecessor or 'no contract'} as its predecessor, and {initialized}, which "
                        f"it initializes, names {expected or 'no contract'}",
                    )
                )
            else:
                LOGGER.log(log.INFO1, f"{name} names the predecessor {initialized} names: {predecessor or 'none'}")
        elif predecessor is not None:
            tag = "oz" if oz_predecessor is not None else "bao"
            predecessor_versioned = _VERSIONED.match(predecessor)
            if predecessor_versioned is None or predecessor_versioned["family"] != family:
                failed.append(
                    (
                        contract,
                        f"{name}: @custom:{tag}-upgrades-from references a non-{family}_v* contract ({predecessor})",
                    )
                )
            else:
                LOGGER.log(log.INFO1, f"{name} upgrades from {predecessor}{' (bao)' if tag == 'bao' else ''}")
        elif version < 2:
            continue
        elif version < latest[family]:
            LOGGER.log(
                log.INFO1, f"{name} names no predecessor, which only the latest, {family}_v{latest[family]}, must"
            )
        else:
            failed.append(
                (
                    contract,
                    f"{name}: no @custom:oz-upgrades-from or @custom:bao-upgrades-from reference — "
                    "its storage layout is NOT validated against the deployed predecessor",
                )
            )
    problems = []
    for contract, text in failed:
        source = (root / contract["path"]).read_text(encoding="utf-8")
        lines = [line for line, declared in declarations(source) if declared == contract["name"]]
        if len(lines) != 1:
            raise log.Failure(
                f"{contract['path']} declares {contract['name']} on {len(lines)} lines; the check names one"
            )
        problems.append(Problem(Location(contract["path"], lines[0]), text))
    return Check(
        name=f"the latest version of each upgradeable family in {scope} names its predecessor",
        problems=problems,
        id=CheckId.UPGRADE_REFERENCES,
    )


@log.entry_point
def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="upgrade-references", description="Check versioned upgradeable contracts name their predecessor."
    )
    parser.add_argument("report", type=Path, help="the output of OpenZeppelin upgrades-core validate")
    parser.add_argument("--bao-links", type=Path, required=True, help="the output of storage-successor --list")
    parser.add_argument("--scope", required=True, help="audit only contracts whose path starts with this")
    args = parser.parse_args(argv)
    bao_predecessor = dict(line.split() for line in args.bao_links.read_text().splitlines() if line.strip())
    report([check(Path.cwd(), args.report, bao_predecessor, args.scope)])
    return 0


if __name__ == "__main__":
    sys.exit(main())
