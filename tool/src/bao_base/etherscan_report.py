"""etherscan-report: each contract a state file holds, and what Etherscan holds verified of it, written beside the state
file for a person to read.

`etherscan-report --network <net> --salt <salt> [--all]` reads `deployments/<net>/<salt>.state.json` and writes
`deployments/<net>/<salt>.state.md`: a row for each proxy, saying whether Etherscan holds its source verified, links it
to an implementation, flags it as a proxy, and holds verified the source of the implementation the state file says it
runs, the last of its history; then a row for each implementation no proxy runs, saying whether its source is verified.
Each mark links to the explorer's page that shows it. run-script writes the report after a live broadcast that deployed.

Etherscan's verification is permanent, so a ✓ stays true: by default the report carries each ✓ of the previous report
and asks Etherscan about the rest, a proxy's three marks where they were ✓ for the same proxy and implementation, an
implementation's mark from either table. `--all` asks about everything. Each address is asked about once a run, by
`getsourcecode`: its answer holds the ABI, "Contract source code not verified" where Etherscan holds no source, and for
a proxy the implementation it is linked to and its proxy flag. The key is the one forge verifies with
(`state_findings.etherscan_key`); the chain is the state file's.

A state file that is not there or is of another network, a network whose explorer is not known here, a row of the
previous report that cannot be read, and an answer of Etherscan's that is neither one about the address nor "not
verified" stop the report before it is written: the previous one stays.
"""

from __future__ import annotations

import argparse
import json
import logging
import re
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from bao_base import log, state_findings

LOGGER = logging.getLogger("bao_base.etherscan_report")

# Each network's explorer, whose pages the report links
EXPLORERS = {
    "mainnet": "https://etherscan.io",
    "sepolia": "https://sepolia.etherscan.io",
    "arbitrum": "https://arbiscan.io",
    "base": "https://basescan.org",
}

# What `getsourcecode` gives as the ABI of an address Etherscan holds no verified source for
NOT_VERIFIED = "Contract source code not verified"

# A mark of the report, ✓ or ✗, in the brackets of its link
MARK = re.compile(r"\[(✓|✗)\]")

# An address in a row of the report
ADDRESS = re.compile(r"0x[0-9a-fA-F]{40}")

# The marks of a proxy the state file records no implementation for
UNMARKED = "| - | - | - | - |"

# Etherscan's answer to a request, by its parameters
Fetch = Callable[[dict[str, str]], dict[str, Any]]


class ReportRefused(Exception):
    """The report cannot be written; the message says what was found."""


def fetch_for(root: Path, network: str) -> Fetch:
    """Etherscan's answers, with the key forge verifies with on `network` in the project at `root`."""
    return state_findings.etherscan(lambda: state_findings.etherscan_key(root, network))


def write(root: Path, network: str, salt: str, every: bool, fetch: Fetch, now: datetime) -> Path:
    """Write the report of the state file of `network` and `salt` in the project at `root` beside it, updated at `now`,
    with Etherscan's answers from `fetch`, asking about everything where `every`; return its path, from `root`."""
    state_file = Path("deployments") / network / f"{salt}.state.json"
    report = state_file.with_suffix(".md")
    if not (root / state_file).is_file():
        raise ReportRefused(f"no state file {state_file}")
    state = json.loads((root / state_file).read_text())
    if state.get("network") != network:
        raise ReportRefused(f"{state_file} is a state file of {state.get('network')}, not {network}")
    explorer = EXPLORERS.get(network)
    if explorer is None:
        raise ReportRefused(f"no explorer known for {network}: the report knows {', '.join(EXPLORERS)}")

    # What the previous report shows verified: each proxy and the implementation it ran, lowercase, where the proxy's
    # three marks are ✓; each implementation whose mark is ✓, from either table
    proxies_verified: set[tuple[str, str]] = set()
    implementations_verified: set[str] = set()
    previous = (root / report).read_text() if not every and (root / report).is_file() else ""
    for line in previous.splitlines():
        if not line.startswith("| ["):
            continue
        addresses = [found.lower() for found in ADDRESS.findall(line)]
        marks = MARK.findall(line)
        if len(marks) == 4 and len(addresses) == 5:
            # Role, Source, Impl Linked and Proxy Flag link the proxy; Impl Verified links the implementation
            if marks[:3] == ["✓"] * 3:
                proxies_verified.add((addresses[0], addresses[4]))
            if marks[3] == "✓":
                implementations_verified.add(addresses[4])
        elif len(marks) == 1 and len(addresses) == 2:
            # An implementation no proxy runs: Role and Verified both link it
            if marks[0] == "✓":
                implementations_verified.add(addresses[1])
        elif marks or not line.endswith(UNMARKED):
            raise ReportRefused(
                f"{report}: a row of {len(marks)} marks and {len(addresses)} addresses is not one the report writes: "
                f"{line}"
            )

    answers: dict[str, dict[str, Any]] = {}

    def source(address: str) -> dict[str, Any]:
        """Etherscan's `getsourcecode` answer about `address`, asked once a run."""
        if address.lower() not in answers:
            parameters = {"chainid": str(state["chainId"]), "module": "contract", "action": "getsourcecode"}
            answer = fetch({**parameters, "address": address})
            result = answer.get("result")
            if answer.get("status") != "1" or not isinstance(result, list) or len(result) != 1:
                raise state_findings.EtherscanRefused(
                    f"Etherscan getsourcecode {address}: status {answer.get('status')}: {result}"
                )
            answers[address.lower()] = result[0]
        return answers[address.lower()]

    def verified(implementation: str) -> bool:
        return implementation.lower() in implementations_verified or source(implementation)["ABI"] != NOT_VERIFIED

    def tick(shown: bool, url: str) -> str:
        return f"[{'✓' if shown else '✗'}]({url})"

    lines = [
        "# Etherscan Verification Report",
        "",
        f"- **Network:** {network} (chainId: {state['chainId']})",
        f"- **Salt:** {salt}",
        f"- **Updated:** {now:%Y-%m-%d %H:%M:%S} UTC",
        f"- **State file:** {state_file}",
        "",
        "## Verification Legend",
        "",
        "- **Source**: Proxy source code verified (links to code page)",
        "- **Impl Linked**: Implementation address linked on Etherscan (links to proxy checker)",
        "- **Proxy Flag**: Marked as proxy on Etherscan (links to proxy checker)",
        "- **Impl Verified**: Implementation source code verified (links to code page)",
        "",
        "## Proxies",
        "",
        "| Role | Source | Impl Linked | Proxy Flag | Impl Verified |",
        "|------|--------|-------------|------------|---------------|",
    ]
    running: set[str] = set()
    for key in sorted(state["proxies"]):
        entry = state["proxies"][key]
        proxy = entry["address"]
        history = entry.get("implementationHistory") or []
        implementation = history[-1]["address"] if history else entry.get("implementation")
        code = f"{explorer}/address/{proxy}#code"
        if implementation is None:
            lines.append(f"| [{key}]({code}) {UNMARKED}")
            continue
        running.add(implementation.lower())
        checker = f"{explorer}/proxyContractChecker?a={proxy}"
        if (proxy.lower(), implementation.lower()) in proxies_verified:
            source_verified, linked, flagged = True, True, True
        else:
            answer = source(proxy)
            source_verified = answer["ABI"] != NOT_VERIFIED
            linked, flagged = bool(answer.get("Implementation")), answer.get("Proxy") == "1"
        lines.append(
            f"| [{key}]({code}) | {tick(source_verified, code)} | {tick(linked, checker)} | {tick(flagged, checker)} "
            f"| {tick(verified(implementation), f'{explorer}/address/{implementation}#code')} |"
        )

    remaining = [address for address in sorted(state["implementations"]) if address.lower() not in running]
    if remaining:
        lines += [
            "",
            "## Remaining Implementations",
            "",
            "These implementations are recorded in the state file but are not currently",
            "used by any proxy (e.g., previous versions after upgrade, or implementations",
            "awaiting proxy deployment).",
            "",
            "| Role | Contract | Verified |",
            "|------|----------|----------|",
        ]
    for address in remaining:
        entry = state["implementations"][address]
        code = f"{explorer}/address/{address}#code"
        role, contract = entry.get("proxy", "-"), entry.get("contractType", "-")
        lines.append(f"| [{role}]({code}) | {contract} | {tick(verified(address), code)} |")

    pending = root / report.with_name(f"{report.name}.pending")
    pending.write_text("".join(f"{line}\n" for line in lines))
    pending.replace(root / report)
    return report


@log.entry_point
def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="etherscan-report",
        description="Write the report of what Etherscan holds verified of the contracts a state file holds.",
    )
    parser.add_argument("--network", required=True, help="the network, as the state files' folder names it")
    parser.add_argument("--salt", required=True, help="the salt prefix, as the state file's name holds it")
    parser.add_argument(
        "--all",
        action="store_true",
        help="ask Etherscan about everything, not only what the previous report does not show verified",
    )
    arguments = parser.parse_args(argv)
    root = Path.cwd()
    fetch = fetch_for(root, arguments.network)
    try:
        report = write(root, arguments.network, arguments.salt, arguments.all, fetch, datetime.now(UTC))
    except (ReportRefused, state_findings.EtherscanRefused) as refused:
        raise log.Failure(str(refused)) from refused
    LOGGER.info(f"Report written to: {report}")
