"""Tests for etherscan_report: the report of each contract's Etherscan verification, for the contracts a state
file holds. Etherscan is replaced by a fetch that answers as its contract API's `getsourcecode` does (replies measured
on mainnet, 2026-11-12) and records each question asked."""

import json
import re
from datetime import datetime, timezone
from pathlib import Path

import pytest

from bao_base import etherscan_report, state_findings

EXPLORER = "https://etherscan.io"
NOW = datetime(2026, 12, 5, 23, 34, 18, tzinfo=timezone.utc)

# What `getsourcecode` gives as the ABI of an address with no verified source
NOT_VERIFIED = "Contract source code not verified"

# What Etherscan answers a request with a key it does not accept
INVALID_KEY = {"status": "0", "message": "NOTOK", "result": "Invalid API Key (#err2)"}


def address(name: str) -> str:
    """A made-up address, distinct for each name, its hex digits in upper case: the report compares addresses ignoring
    case."""
    return "0x" + name.encode().hex().rjust(40, "0").upper()


PA, IA = address("PA"), address("IA")  # proxy A and its implementation: verified, shown ✓ in the previous report
PB, IB = address("PB"), address("IB")  # proxy B: its Source was ✗ in the previous report
PC, IC_OLD, IC_NEW = address("PC"), address("IC_OLD"), address("IC_NEW")  # proxy C: upgraded since the report
PD, ID = address("PD"), address("ID")  # proxy D: new since the report; its implementation is not verified
PE = address("PE")  # proxy E: the state file records no implementation for it
R1, R2, R3 = address("R1"), address("R2"), address("R3")  # remaining: ✓ before, ✗ before, new since the report


def state(
    proxies: dict[str, tuple[str, str | None]], remaining: list[str], network: str = "mainnet", chain_id: int = 1
) -> dict:
    """A state file: each proxy key to its address and the implementation it runs, the last of its history, and every
    implementation, the remaining ones included."""
    implementations = {
        implementation: {"proxy": key, "contractType": f"{key.split('::')[0]}_v1"}
        for key, (_, implementation) in proxies.items()
        if implementation
    }
    implementations.update({implementation: {"proxy": "old", "contractType": "Old_v1"} for implementation in remaining})
    return {
        "network": network,
        "chainId": chain_id,
        "proxies": {
            key: {"address": proxy, "implementationHistory": [{"address": implementation}] if implementation else []}
            for key, (proxy, implementation) in proxies.items()
        },
        "implementations": implementations,
    }


def tick(verified: bool, url: str) -> str:
    return f"[{'✓' if verified else '✗'}]({url})"


def proxy_row(key: str, proxy: str, implementation: str, ticks: str, explorer: str = EXPLORER) -> str:
    """A proxy row as the report writes it; `ticks` gives Source, Impl Linked, Proxy Flag and Impl Verified."""
    code, checker = f"{explorer}/address/{proxy}#code", f"{explorer}/proxyContractChecker?a={proxy}"
    source, linked, flag, verified = (t == "✓" for t in ticks)
    return (
        f"| [{key}]({code}) | {tick(source, code)} | {tick(linked, checker)} | {tick(flag, checker)} "
        f"| {tick(verified, f'{explorer}/address/{implementation}#code')} |"
    )


def remaining_row(implementation: str, verified: bool) -> str:
    code = f"{EXPLORER}/address/{implementation}#code"
    return f"| [old]({code}) | Old_v1 | {tick(verified, code)} |"


def report(proxy_rows: list[str], remaining_rows: list[str]) -> str:
    """A previous report, under the title of the reports harbor holds."""
    lines = [
        "# Harbor Minter Verification Report",
        "",
        "- **Updated:** 2026-01-01 00:00:00 UTC",
        "",
        "## Proxies",
        "",
        "| Role | Source | Impl Linked | Proxy Flag | Impl Verified |",
        "|------|--------|-------------|------------|---------------|",
        *proxy_rows,
    ]
    if remaining_rows:
        lines += ["", "## Remaining Implementations", "", "| Role | Contract | Verified |"]
        lines += ["|------|----------|----------|"]
        lines += remaining_rows
    return "\n".join(lines) + "\n"


# The tree of the main test: proxies A to E and remaining implementations R1 to R3, with the previous report below.
STATE = state(
    {
        "A::minter": (PA, IA),
        "B::minter": (PB, IB),
        "C::minter": (PC, IC_NEW),
        "D::minter": (PD, ID),
        "E::pegged": (PE, None),
    },
    [IC_OLD, R1, R2, R3],
)
PREVIOUS = report(
    [
        proxy_row("A::minter", PA, IA, "✓✓✓✓"),
        proxy_row("B::minter", PB, IB, "✗✓✓✓"),
        proxy_row("C::minter", PC, IC_OLD, "✓✓✓✓"),
        f"| [E::pegged]({EXPLORER}/address/{PE}#code) | - | - | - | - |",
    ],
    [remaining_row(R1, True), remaining_row(R2, False)],
)
# What Etherscan knows now: everything is verified except D's implementation and R2.
VERIFIED_PROXY = {"verified": True, "proxy": "1"}
ETHERSCAN = {
    PA: {**VERIFIED_PROXY, "implementation": IA},
    PB: {**VERIFIED_PROXY, "implementation": IB},
    PC: {**VERIFIED_PROXY, "implementation": IC_NEW},
    PD: {**VERIFIED_PROXY, "implementation": ID},
    **{implementation: {"verified": True} for implementation in (IA, IB, IC_OLD, IC_NEW, R1, R3)},
}
# Every question the report can ask about STATE: one for each address.
EVERY_QUERY = sorted(
    f"getsourcecode {contract}" for contract in (PA, PB, PC, PD, IA, IB, IC_NEW, ID, IC_OLD, R1, R2, R3)
)


class Etherscan:
    """A fetch that answers as Etherscan's `getsourcecode` does for `contracts`, each address's facts: verified, and
    for a proxy its flag and implementation; any other address as one with no verified source. `replies` answers a
    question, `<action> <address>`, with what it maps it to. Each request's parameters are kept in `requests`."""

    def __init__(self, contracts: dict, replies: dict | None = None):
        self.contracts = {contract.lower(): facts for contract, facts in contracts.items()}
        self.replies = replies or {}
        self.requests: list[dict[str, str]] = []

    def __call__(self, parameters: dict[str, str]) -> dict:
        self.requests.append(parameters)
        question = f"{parameters['action']} {parameters['address']}"
        if question in self.replies:
            return self.replies[question]
        facts = self.contracts.get(parameters["address"].lower(), {"verified": False})
        answer = {
            "ABI": "[]" if facts["verified"] else NOT_VERIFIED,
            "SourceCode": "contract C {}" if facts["verified"] else "",
            "Proxy": facts.get("proxy", "0"),
            "Implementation": facts.get("implementation", ""),
        }
        return {"status": "1", "message": "OK", "result": [answer]}

    def asked(self) -> list[str]:
        return sorted(f"{request['action']} {request['address']}" for request in self.requests)


def run(
    tmp_path: Path,
    every: bool = False,
    state_file: dict | None = STATE,
    previous: str | None = PREVIOUS,
    contracts: dict = ETHERSCAN,
    replies: dict | None = None,
    network: str = "mainnet",
) -> tuple[Path, Etherscan]:
    """The report written for a project in `tmp_path` holding the state file `test` of `network` when given, and the
    previous report when given; the report's path, and the fetch that answered."""
    folder = tmp_path / "deployments" / network
    folder.mkdir(parents=True, exist_ok=True)
    if state_file is not None:
        (folder / "test.state.json").write_text(json.dumps(state_file))
    if previous is not None:
        (folder / "test.state.md").write_text(previous)
    fetch = Etherscan(contracts, replies)
    written = etherscan_report.write(tmp_path, network, "test", every, fetch, NOW)
    assert written == Path("deployments") / network / "test.state.md"
    return tmp_path / written, fetch


def ticks(text: str, label: str) -> str:
    """The ✓ and ✗ of the report row whose first column is `label`, in column order."""
    rows = [line for line in text.splitlines() if line.startswith(f"| [{label}](")]
    assert len(rows) == 1, text
    return "".join(re.findall(r"\[(✓|✗)\]", rows[0]))


def remaining_ticks(text: str) -> dict[str, str]:
    """Each remaining implementation's address to its ✓ or ✗."""
    section = text.split("## Remaining Implementations", 1)[1]
    return {
        found.group(1): found.group(2)
        for found in re.finditer(
            r"^\| \[old\]\(\S+/address/(0x[0-9a-fA-F]{40})#code\) \| \S+ \| \[(✓|✗)\]", section, re.M
        )
    }


# The default run carries each ✓ of the previous report and asks about the rest: A's proxy columns and its
# implementation are carried; B's proxy is asked again for its ✗ Source and its implementation's ✓ is carried; C was
# upgraded, so its proxy and new implementation are asked about; D is new; E has no implementation to ask about. In
# the remaining table R1's ✓ is carried, R2's ✗ is asked again, R3 is new, and C's old implementation keeps the ✓ the
# proxy table showed for it. The report says what it covers and when it was updated.
def test_update_asks_etherscan_only_about_what_the_previous_report_does_not_show_verified(tmp_path):
    output, fetch = run(tmp_path)

    assert fetch.asked() == sorted(f"getsourcecode {contract}" for contract in (PB, PC, IC_NEW, PD, ID, R2, R3)), (
        fetch.asked()
    )
    text = output.read_text()
    assert text.startswith(
        "# Etherscan Verification Report\n\n- **Network:** mainnet (chainId: 1)\n- **Salt:** test\n"
        "- **Updated:** 2026-12-05 23:34:18 UTC\n- **State file:** deployments/mainnet/test.state.json\n"
    ), text
    assert ticks(text, "A::minter") == "✓✓✓✓", text
    assert ticks(text, "B::minter") == "✓✓✓✓", text
    assert proxy_row("C::minter", PC, IC_NEW, "✓✓✓✓") in text.splitlines(), text
    assert ticks(text, "D::minter") == "✓✓✓✗", text
    assert f"| [E::pegged]({EXPLORER}/address/{PE}#code) | - | - | - | - |" in text.splitlines(), text
    assert remaining_ticks(text) == {IC_OLD: "✓", R1: "✓", R2: "✗", R3: "✓"}, text
    assert not output.with_name("test.state.md.pending").exists()


# One proxy, all ✓ in the previous report for the same implementation: nothing is asked, and the row stays ✓.
def test_a_report_that_shows_everything_verified_needs_no_etherscan_query(tmp_path):
    output, fetch = run(
        tmp_path,
        state_file=state({"A::minter": (PA, IA)}, []),
        previous=report([proxy_row("A::minter", PA, IA, "✓✓✓✓")], []),
    )

    assert fetch.asked() == []
    assert ticks(output.read_text(), "A::minter") == "✓✓✓✓", output.read_text()


# The first run has no report to read: every contract is asked about, once, and the report is written.
def test_without_a_previous_report_update_asks_about_everything(tmp_path):
    output, fetch = run(tmp_path, previous=None)

    assert fetch.asked() == EVERY_QUERY, fetch.asked()
    assert ticks(output.read_text(), "D::minter") == "✓✓✓✗", output.read_text()


# All ignores the previous report: every contract is asked about, the ✓ ones included.
def test_all_asks_about_everything_whatever_the_previous_report_shows(tmp_path):
    _, fetch = run(tmp_path, every=True)

    assert fetch.asked() == EVERY_QUERY, fetch.asked()


# An implementation several proxies run, as a pauser is, is asked about once, and each proxy's row shows the answer.
def test_an_implementation_several_proxies_run_is_asked_about_once(tmp_path):
    pauser = address("PAUSER")
    output, fetch = run(
        tmp_path,
        state_file=state({"A::minter": (PA, pauser), "B::minter": (PB, pauser)}, []),
        previous=None,
        contracts={PA: {**VERIFIED_PROXY, "implementation": pauser}, PB: {**VERIFIED_PROXY, "implementation": pauser}},
    )

    assert fetch.asked() == sorted(f"getsourcecode {contract}" for contract in (PA, PB, pauser)), fetch.asked()
    assert (ticks(output.read_text(), "A::minter"), ticks(output.read_text(), "B::minter")) == ("✓✓✓✗", "✓✓✓✗")


# A proxy row with two marks instead of four: the report is refused before Etherscan is asked anything, naming the row,
# and the previous report stays as it was.
def test_a_report_row_that_cannot_be_read_stops_the_report_before_etherscan_is_asked(tmp_path):
    unreadable = f"| [A::minter]({EXPLORER}/address/{PA}#code) | [✓]({EXPLORER}/address/{PA}#code) | [✓](x) |"
    previous = report([unreadable], [])
    folder = tmp_path / "deployments" / "mainnet"

    with pytest.raises(etherscan_report.ReportRefused) as refused:
        run(tmp_path, previous=previous)

    assert unreadable in str(refused.value)
    assert (folder / "test.state.md").read_text() == previous


# An answer that is neither one about the address nor Etherscan's "not verified" is not shown as ✗: the report is
# refused, naming the action, the address and Etherscan's answer, and the previous report stays as it was.
@pytest.mark.parametrize(
    ("question", "reply", "said"),
    [
        (f"getsourcecode {PB}", INVALID_KEY, "status 0: Invalid API Key (#err2)"),
        (f"getsourcecode {ID}", INVALID_KEY, "status 0: Invalid API Key (#err2)"),
        (f"getsourcecode {R3}", INVALID_KEY, "status 0: Invalid API Key (#err2)"),
        (f"getsourcecode {PB}", {"status": "1", "message": "OK", "result": []}, "status 1: []"),
    ],
    ids=["proxy", "implementation", "remaining-implementation", "no-result"],
)
def test_an_etherscan_refusal_stops_the_report_and_keeps_the_previous_one(tmp_path, question, reply, said):
    folder = tmp_path / "deployments" / "mainnet"

    with pytest.raises(state_findings.EtherscanRefused) as refused:
        run(tmp_path, replies={question: reply})

    assert f"Etherscan {question}: {said}" in str(refused.value)
    assert (folder / "test.state.md").read_text() == PREVIOUS
    assert not (folder / "test.state.md.pending").exists()


# The report links the explorer of the state file's network and asks Etherscan about the chain the state file names.
def test_the_report_links_the_networks_explorer_and_asks_about_the_state_files_chain(tmp_path):
    arbiscan = "https://arbiscan.io"
    output, fetch = run(
        tmp_path,
        state_file=state({"A::minter": (PA, IA)}, [], network="arbitrum", chain_id=42161),
        previous=None,
        network="arbitrum",
    )

    assert proxy_row("A::minter", PA, IA, "✓✓✓✓", explorer=arbiscan) in output.read_text().splitlines()
    assert {request["chainid"] for request in fetch.requests} == {"42161"}


# The remaining implementations are listed in the order of their addresses' characters, upper-case hex digits before
# lower-case ones, as the reports harbor holds list them, so a report rewritten from one of those keeps its rows' order.
def test_the_remaining_implementations_are_listed_in_the_order_of_their_addresses_characters(tmp_path):
    lower, upper = "0x1a" + "0" * 38, "0x1F" + "0" * 38

    output, _ = run(tmp_path, state_file=state({}, [lower, upper]), previous=None)

    assert list(remaining_ticks(output.read_text())) == [upper, lower]


# A network whose explorer the report does not know, a state file that names another network than the one it is filed
# under, and a state file that is not there are refused, naming what was found; Etherscan is asked nothing.
def test_a_network_with_no_explorer_known_or_a_state_file_of_another_network_is_refused(tmp_path):
    for case, network, named, message in (
        ("unknown", "megaeth", "megaeth", "no explorer known for megaeth"),
        ("another", "mainnet", "arbitrum", "test.state.json is a state file of arbitrum, not mainnet"),
        ("missing", "mainnet", None, "no state file deployments/mainnet/test.state.json"),
    ):
        state_file = state({"A::minter": (PA, IA)}, [], network=named) if named is not None else None
        with pytest.raises(etherscan_report.ReportRefused) as refused:
            run(tmp_path / case, state_file=state_file, previous=None, network=network)
        assert message in str(refused.value), case


# The command writes the report beside the state file of the network and salt given, with Etherscan's answers through
# the key forge verifies with, and names it; `--all` asks about everything.
def test_the_command_writes_the_report_beside_the_state_file(tmp_path, monkeypatch, capsys):
    folder = tmp_path / "deployments" / "mainnet"
    folder.mkdir(parents=True)
    (folder / "test.state.json").write_text(json.dumps(STATE))
    (folder / "test.state.md").write_text(PREVIOUS)
    monkeypatch.chdir(tmp_path)
    fetches = []

    def fetch_for(root, network):
        fetches.append((root, network))
        return Etherscan(ETHERSCAN)

    monkeypatch.setattr(etherscan_report, "fetch_for", fetch_for)

    etherscan_report.main(["--network", "mainnet", "--salt", "test", "--all"])

    assert fetches == [(tmp_path, "mainnet")]
    said = capsys.readouterr().err
    assert said.startswith("INFO  Report written to: "), said
    assert "deployments/mainnet/test.state.md" in said
    text = (folder / "test.state.md").read_text()
    assert ticks(text, "B::minter") == "✓✓✓✓" and ticks(text, "D::minter") == "✓✓✓✗", text


# The command exits naming a refusal, the report's or Etherscan's, and leaves the previous report.
def test_the_command_exits_naming_a_refusal(tmp_path, monkeypatch, capsys):
    folder = tmp_path / "deployments" / "mainnet"
    folder.mkdir(parents=True)
    (folder / "test.state.json").write_text(json.dumps(STATE))
    (folder / "test.state.md").write_text(PREVIOUS)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        etherscan_report, "fetch_for", lambda root, network: Etherscan(ETHERSCAN, {f"getsourcecode {PB}": INVALID_KEY})
    )

    assert etherscan_report.main(["--network", "mainnet", "--salt", "test"]) == 1

    error = capsys.readouterr().err.splitlines()
    assert error[0].startswith("ERROR "), error
    assert error[1].startswith(f"      Etherscan getsourcecode {PB}: status 0: Invalid API Key"), error
    assert (folder / "test.state.md").read_text() == PREVIOUS
