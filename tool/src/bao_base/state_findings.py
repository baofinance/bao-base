"""What the record proves about the contracts a state file holds that the file does not say yet, and the writing of it
through the deploy's own writer, `script/deployment/StateFileUpdate.s.sol`.

The record (deployed.json) holds, for each contract it proved, the source in the compiler's form, the contract, and the
address of each library its code links. From it a state file takes:
- for an implementation entry: that source and contract, and the libraries it links, where the entry has no libraries
  or another source;
- for each library those entries link, or the libraries link in turn, that the file does not hold: an entry, its source
  and contract as the link names them, its links where the record proves the library, and the time of its creation,
  found on the chain;
- for a library entry with no links recorded: the links, where the record proves the library.

An entry whose recorded libraries differ from the record's is not overwritten: a deploy recorded them, and the
difference is a problem to report. So is a library whose creation the chain does not show.

A proxy takes the implementations it has run: the one its deploy recorded, then each its later `Upgraded` events name,
which Etherscan lists, each from the time of its block. The first event is the proxy's creation, and names either the
deploy's implementation or the deploy stub (`UUPSProxyDeployStub`), which a deploy through it then replaced by
writing the slot, with no event; so it is passed over. A creation event naming another implementation recorded for the
proxy, or a recorded list that is not how the events go on, is a problem.

A contract a dependency deployed, such as bao-base's pauser, is proved by the dependency's record: its source, its
contract and its links are taken from there, each path made this repository's by the dependency's own (bao-base's
`src/BaoPauser_v1.sol` is harbor's `lib/bao-base/src/BaoPauser_v1.sol`).

An implementation a proxy runs that no entry records takes one: the proxy it is for, or where several run it, the fields
their keys share, `*` in each field where they differ, and `*` alone where their keys have different numbers of fields;
its source, contract, links and creation from the record that proves it, this repository's or a dependency's; or,
where none does, the file and contract of the source Etherscan holds verified for it, the file as the deploying
project's compiler named it, and the time of its creation, found on the chain, its links coming from the record once
the recovery proves it. One no record proves and Etherscan holds no verified source for, or whose creation the chain does
not show, is a problem, and the file is not rewritten: the writer refuses a proxy running an implementation with no
entry.

An implementation BaoFactory created has a salt, which its deploy recorded in the state file of the repository that ran
it. An implementation entry added here takes the salt that a state file of this repository or of a dependency records
for its address, and so does an entry with none, such as one added before the dependency's state file recorded the
salt. Where none records one, the entry has none.

A file is not rewritten where the rewrite would drop a fact it holds. Schema 1 gave each proxy one `implementation`,
which hand edits set to a later implementation than its deploy's; schema 2 lists a proxy's implementations from its
deploy's, so that one must be among the implementations its events name. A schema-1 file with nothing to add is
rewritten all the same, so every file is in the newest schema.

An older state file, a `state.json` a deploy wrote before state files were named by their salt prefix, is taken into
the one state file beside it: each implementation it holds that the state file does not is added, for the proxy it
names or for every proxy, `*`, and the older file is retired, moved under `deprecated/` at its full path. One with no
state file beside it is left where it is. The cases that leave one as a problem are on `take_older_state_files`.

The Etherscan key is the one forge verifies with: forge's `etherscan` entry for the network names a variable, read
from the environment, else from the project's `.env`, as forge and bao-base's launcher read it. It is never printed.

Nothing here writes a state file. `write` hands the findings to the Solidity writer, the one code that writes the
format, which saves the file in the newest schema."""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from bao_base import BAO_BASE
from bao_base.deployment_baselines import Baseline, dependency_baselines, key
from bao_base.deployment_records import _archived, _not_ignored
from bao_base.deployment_recovery import checkouts_by_repository
from bao_base.forge_config import forge_config

LOGGER = logging.getLogger(__name__)

# Where an older state file goes once taken: under this folder at the repository's root, at its full path, as every
# parked file does (`deprecated/deployments/mainnet/state.json`). Nothing reads a state file there.
DEPRECATED = "deprecated"

# The writer, in bao-base, wherever bao-base is checked out.
WRITER = BAO_BASE / "script" / "deployment" / "StateFileUpdate.s.sol"

# keccak256("Upgraded(address)"), the event ERC-1967 proxies emit at each implementation they take.
UPGRADED = "0xbc7cd75a20ee27fd9adebab32041f755214dbc6bffa90cc0225b39da2e5c2d3b"

# Etherscan's API for every chain it serves, the chain named by `chainid`.
ETHERSCAN = "https://api.etherscan.io/v2/api"

# The most events Etherscan returns for one request.
PAGE = 1000

# What a proxy's history is: each implementation it took, lowercase, with the UTC time of its block.
History = list[tuple[str, str]]


class EtherscanRefused(Exception):
    """Etherscan answered a request with an error, or could not be reached."""


class UnreadableStateFile(Exception):
    """A state file does not hold what its schema says it holds."""


def _number(quantity: str) -> int:
    """The number an event of Etherscan's gives in hexadecimal. It writes zero with no digits, `0x`."""
    return 0 if quantity == "0x" else int(quantity, 16)


def upgrades(proxy: str, chain_id: int, fetch: Callable[[dict[str, str]], dict]) -> History:
    """Each implementation `proxy`'s `Upgraded` events name, in the order they were emitted, with the time of the
    block. `fetch(parameters)` is Etherscan's answer to a request."""
    answer = fetch(
        {
            "chainid": str(chain_id),
            "module": "logs",
            "action": "getLogs",
            "address": proxy,
            "topic0": UPGRADED,
            "fromBlock": "0",
            "toBlock": "latest",
            "page": "1",
            "offset": str(PAGE),
        }
    )
    if answer.get("status") != "1":
        if answer.get("message") == "No records found":
            return []
        raise EtherscanRefused(
            f"Etherscan refused the events of {proxy}: {answer.get('message')}: {answer.get('result')}"
        )
    events = answer["result"]
    if len(events) >= PAGE:
        raise EtherscanRefused(f"{proxy} has {len(events)} events, a full page: the rest would be another request")
    ordered = sorted(
        events, key=lambda e: (_number(e["blockNumber"]), _number(e["transactionIndex"]), _number(e["logIndex"]))
    )
    return [
        (
            "0x" + event["topics"][1][-40:].lower(),
            datetime.fromtimestamp(_number(event["timeStamp"]), tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        )
        for event in ordered
    ]


def verified_source(address: str, chain_id: int, fetch: Callable[[dict[str, str]], dict]) -> tuple[str, str] | None:
    """The file and the contract of the source Etherscan holds verified for the code at `address`, or None where it
    names neither. `fetch(parameters)` is Etherscan's answer to a request."""
    answer = fetch({"chainid": str(chain_id), "module": "contract", "action": "getsourcecode", "address": address})
    result = answer.get("result")
    if answer.get("status") != "1" or not isinstance(result, list) or not result:
        raise EtherscanRefused(f"Etherscan refused the source of {address}: {answer.get('message')}: {result}")
    if not result[0].get("ContractFileName") or not result[0].get("ContractName"):
        return None
    return result[0]["ContractFileName"], result[0]["ContractName"]


def etherscan_key(root: Path, network: str) -> str:
    """The key forge verifies with on `network`: its `etherscan` entry's key, or the variable that key names, read
    from the environment, else from `root`'s `.env`."""
    entry = (forge_config(root).get("etherscan") or {}).get(network)
    if not entry or not entry.get("key"):
        raise EtherscanRefused(f"forge's configuration has no etherscan key for {network}")
    named = re.fullmatch(r"\$\{(\w+)\}", entry["key"])
    if named is None:
        return entry["key"]
    variable = named.group(1)
    if os.environ.get(variable):
        return os.environ[variable]
    dotenv = root / ".env"
    if dotenv.is_file():
        for line in dotenv.read_text().splitlines():
            found = re.fullmatch(rf"\s*(?:export\s+)?{variable}\s*=\s*['\"]?([^'\"\s]*)['\"]?\s*", line)
            if found and found.group(1):
                return found.group(1)
    raise EtherscanRefused(
        f"the etherscan key for {network} is ${{{variable}}}, set neither in the environment nor in {dotenv}"
    )


def etherscan(key_of: Callable[[], str], attempts: int = 5) -> Callable[[dict[str, str]], dict]:
    """A fetch of Etherscan's answers, with the key `key_of` gives, read once. A rate limit is waited out, up to
    `attempts` tries; an answer that is not JSON is refused. An error names the request's parameters, never the key."""
    held: list[str] = []

    def fetch(parameters: dict[str, str]) -> dict:
        if not held:
            held.append(key_of())
        url = f"{ETHERSCAN}?{urllib.parse.urlencode({**parameters, 'apikey': held[0]})}"
        for attempt in range(attempts):
            try:
                with urllib.request.urlopen(url, timeout=30) as response:
                    body = response.read()
            except OSError as failed:
                raise EtherscanRefused(f"Etherscan could not be reached for {parameters}: {failed.__class__.__name__}")
            try:
                answer = json.loads(body)
            except json.JSONDecodeError:
                shown = body[:200].decode(errors="replace")
                raise EtherscanRefused(f"Etherscan answered {parameters} with what is not JSON: {shown}")
            if "rate limit" not in str(answer.get("result", "")).lower() or attempt == attempts - 1:
                return answer
            time.sleep(1 + attempt)
        raise ValueError(f"attempts is {attempts}: a fetch makes at least one")

    return fetch


@dataclass
class Findings:
    """What a state file takes, keyed by lowercase address, and what stops an entry being completed."""

    implementations: dict[str, dict[str, object]] = field(default_factory=dict)
    libraries: dict[str, dict[str, object]] = field(default_factory=dict)
    proxies: dict[str, list[dict[str, str]]] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)
    # Each schema-1 proxy whose `implementation` is a later one than its deploy's and not among those its history
    # names, with that implementation: the rewrite would drop it.
    drops: dict[str, str] = field(default_factory=dict)
    # Each implementation a proxy runs that no entry records and none could be made for: the writer would refuse it.
    unrecorded: list[str] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.implementations or self.libraries or self.proxies)

    def as_json(self) -> str:
        return json.dumps(
            {"implementations": self.implementations, "libraries": self.libraries, "proxies": self.proxies}, indent=2
        )


def state_files(root: Path) -> list[Path]:
    """Every state file under `deployments/` that git does not ignore: a local node's are its own."""
    deployments = root / "deployments"
    if not deployments.is_dir():
        return []
    present = [path for path in sorted(deployments.rglob("*.state.json")) if not _archived(path)]
    return _not_ignored(root, present)


def recorded_salts(root: Path) -> dict[str, str]:
    """The salt of each implementation BaoFactory created, keyed by `key`, as the state files of `root` and of each
    dependency checked out under it record it. Two salts for one contract are refused, naming the second's file: a
    salt and the factory give one address, so one of the two is wrong."""
    dependencies = [
        checkout for checkouts in checkouts_by_repository(root).values() for checkout in checkouts if checkout != root
    ]
    salts: dict[str, str] = {}
    for checkout in [root, *dependencies]:
        for state_file in state_files(checkout):
            document = json.loads(state_file.read_text())
            for address, entry in (document.get("implementations") or {}).items():
                if "salt" not in entry:
                    continue
                held = salts.setdefault(key(int(document["chainId"]), address), entry["salt"])
                if held != entry["salt"]:
                    raise UnreadableStateFile(
                        f"{os.path.relpath(state_file, root)}: {address} has the salt {entry['salt']}, and another"
                        f" state file gives it {held}"
                    )
    return salts


def _links(baseline: Baseline) -> list[str]:
    return sorted({address.lower() for address in baseline.libraries.values()})


def findings(
    document: dict,
    baselines: dict[str, Baseline],
    created: Callable[[str, str], str | None],
    history: Callable[[str], History] | None = None,
    verified: Callable[[str], tuple[str, str] | None] | None = None,
    elsewhere: dict[str, tuple[str, Baseline]] | None = None,
    salts: dict[str, str] | None = None,
) -> Findings:
    """What `document`, a state file read, takes from `baselines`, the record, and from `elsewhere`, the dependencies'
    records, each baseline with the prefix that makes its paths this repository's. `created(address, estimate)` is
    the time of a contract's creation, `YYYY-MM-DDTHH:MM:SSZ`, searched for near `estimate`, or None where the chain
    shows none. `history(proxy)` is the implementations a proxy took, from its events; with none, the proxies' events
    are not looked at. `verified(address)` is the file and contract of the source Etherscan holds verified for an
    implementation, or None; with none, the implementations proxies run with no entry are not looked at. `salts` is
    each salt a state file records (`recorded_salts`)."""
    found = Findings()
    chain_id = int(document["chainId"])

    def salt_of(address: str) -> dict[str, object]:
        """The `salt` field of the implementation at `address`, where a state file records its salt."""
        salt = (salts or {}).get(key(chain_id, address))
        return {} if salt is None else {"salt": salt}

    def proved(address: str) -> tuple[str, Baseline] | None:
        """The baseline proving the contract at `address`, this repository's or else a dependency's, with the prefix
        that makes its paths this repository's: none for this repository's own."""
        own = baselines.get(key(chain_id, address))
        if own is not None:
            return "", own
        return (elsewhere or {}).get(key(chain_id, address))

    # each library linked from here, with the link's `<file>:<Library>` in this repository's paths, and the time of
    # what links it
    linked: dict[str, tuple[str, str]] = {}

    def link(prefix: str, baseline: Baseline) -> None:
        for name, address in baseline.libraries.items():
            linked.setdefault(address.lower(), (prefix + name, baseline.deployTimestamp))

    for address, entry in (document.get("implementations") or {}).items():
        record = proved(address)
        if record is None:
            continue
        prefix, baseline = record
        link(prefix, baseline)
        wanted = _links(baseline)
        if "libraries" in entry and sorted(a.lower() for a in entry["libraries"]) != wanted:
            found.problems.append(
                f"{address} records the libraries {sorted(entry['libraries'])}, and its code links {wanted}"
            )
            continue
        salt = salt_of(address)
        if (
            "libraries" not in entry
            or entry["contractSource"] != prefix + baseline.source
            or (salt and "salt" not in entry)
        ):
            found.implementations[address.lower()] = {
                "contractSource": prefix + baseline.source,
                "contractType": baseline.contractType,
                "libraries": wanted,
                **salt,
            }

    implementations = document.get("implementations") or {}
    entries = {address.lower() for address in implementations}
    # each implementation a proxy runs that no entry records: the proxies that run it, and when one first took it
    unrecorded: dict[str, tuple[list[str], str]] = {}

    def run_by(proxy_id: str, listed: list[dict[str, str]]) -> None:
        for item in listed:
            address = item["address"].lower()
            if address not in entries:
                proxies, since = unrecorded.get(address, ([], item["since"]))
                if proxy_id not in proxies:
                    proxies.append(proxy_id)
                unrecorded[address] = (proxies, min(since, item["since"]))

    for proxy_id, proxy in (document.get("proxies") or {}).items():
        if document.get("schemaVersion") == 1:
            # a schema-1 proxy's deploy installed the implementation recorded for it at its own deployment time, or,
            # with none recorded then, its one `implementation`
            deploys = [
                address
                for address, entry in implementations.items()
                if entry.get("proxy") == proxy_id and entry.get("deploymentTime") == proxy.get("deploymentTime")
            ]
            recorded = [{"address": (deploys or [proxy["implementation"]])[0], "since": proxy["deploymentTime"]}]
        elif "implementationHistory" in proxy:
            recorded = proxy["implementationHistory"]
        else:
            raise UnreadableStateFile(
                f"the proxy {proxy_id} has no implementationHistory, which schema {document.get('schemaVersion')}"
                " gives every proxy"
            )
        run_by(proxy_id, recorded)
        ran = [entry["address"].lower() for entry in recorded]
        if history is not None:
            events = history(proxy["address"])
            if not events:
                found.problems.append(f"{proxy_id} has no Upgraded event, and a proxy's creation emits one")
                continue
            created_on = events[0][0]
            others = {
                address.lower()
                for address, entry in implementations.items()
                if entry.get("proxy") == proxy_id and address.lower() != ran[0]
            }
            if created_on in others:
                found.problems.append(
                    f"{proxy_id}'s creation names {created_on}, an implementation recorded for it other than {ran[0]},"
                    " which its deploy installed"
                )
                continue
            later = [(ran[0], recorded[0]["since"]), *events[1:]]
            if [address for address, _ in later[: len(ran)]] != ran:
                found.problems.append(
                    f"{proxy_id} records {ran}, and its Upgraded events name {[address for address, _ in later]}"
                )
                continue
            if len(later) > len(ran):
                found.proxies[proxy_id] = [*recorded, *({"address": a, "since": t} for a, t in later[len(ran) :])]
                run_by(proxy_id, found.proxies[proxy_id])
                ran = [address for address, _ in later]
        if "implementation" in proxy and proxy["implementation"].lower() not in ran:
            found.drops[proxy_id] = proxy["implementation"]

    if verified is not None:
        for address, (proxies, since) in sorted(unrecorded.items()):
            ran_by = proxies[0] if len(proxies) == 1 else f"{len(proxies)} proxies"
            keys = [proxy_id.split("::") for proxy_id in proxies]
            if len({len(key) for key in keys}) == 1:
                for_proxy = "::".join(field[0] if len(set(field)) == 1 else "*" for field in zip(*keys))
            else:
                for_proxy = "*"
            record = proved(address)
            if record is not None:
                prefix, baseline = record
                link(prefix, baseline)
                found.implementations[address] = {
                    "proxy": for_proxy,
                    "contractSource": prefix + baseline.source,
                    "contractType": baseline.contractType,
                    "libraries": _links(baseline),
                    "deploymentTime": baseline.deployTimestamp,
                    **salt_of(address),
                }
                continue
            named = verified(address)
            when = created(address, since) if named is not None else None
            if named is None:
                found.problems.append(
                    f"{address}, which {ran_by} ran, has no entry, no record proves it, and Etherscan holds no"
                    " verified source for it"
                )
                found.unrecorded.append(address)
            elif when is None:
                found.problems.append(
                    f"{address} ({named[1]}), which {ran_by} ran, has no entry, and the chain shows no creation of it"
                )
                found.unrecorded.append(address)
            else:
                found.implementations[address] = {
                    "proxy": for_proxy,
                    "contractSource": named[0],
                    "contractType": named[1],
                    "deploymentTime": when,
                    **salt_of(address),
                }

    held = {address.lower(): entry for address, entry in (document.get("libraries") or {}).items()}
    for address in held:
        record = proved(address)
        if record is not None:
            link(*record)

    # each library to add, and what it links in turn, until no new one is named
    pending = [address for address in linked if address not in held]
    while pending:
        address = pending.pop()
        name, estimate = linked[address]
        source, contract = name.rsplit(":", 1)
        when = created(address, estimate)
        if when is None:
            found.problems.append(f"{address} ({contract}) is linked, and the chain shows no creation of it")
            continue
        library: dict[str, object] = {"contractSource": source, "contractType": contract, "deploymentTime": when}
        record = proved(address)
        if record is not None:
            prefix, baseline = record
            library["libraries"] = _links(baseline)
            for nested, nested_address in baseline.libraries.items():
                nested_address = nested_address.lower()
                if nested_address not in linked:
                    linked[nested_address] = (prefix + nested, baseline.deployTimestamp)
                    pending.append(nested_address)
        found.libraries[address] = library

    for address, entry in held.items():
        record = proved(address)
        if record is not None and "libraries" not in entry:
            found.libraries[address] = {
                "contractSource": entry["contractSource"],
                "contractType": entry["contractType"],
                "libraries": _links(record[1]),
                "deploymentTime": entry["deploymentTime"],
            }
    return found


def write(
    root: Path,
    state_file: Path,
    found: Findings,
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> None:
    """`state_file` completed with `found` and saved in the newest schema, by the Solidity writer, run offline from
    `root`. The findings go through a file under `root`'s `tmp/`. A writer that fails raises, with its output."""
    handed = root / "tmp" / f"{state_file.name}.findings.json"
    handed.parent.mkdir(parents=True, exist_ok=True)
    handed.write_text(found.as_json())
    command = [
        "forge",
        "script",
        os.path.relpath(WRITER, root),
        "--sig",
        "run(string,string)",
        str(state_file),
        str(handed),
        "--ffi",
    ]
    done = run(command, cwd=root, capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise RuntimeError(f"{' '.join(command)} failed:\n{done.stdout}{done.stderr}")


def _older_state_files(root: Path) -> list[tuple[Path, dict, list[Path]]]:
    """Each older state file under `deployments/` that git does not ignore, with its document and the state files
    beside it. An older state file is a `state.json` holding implementations, as a deploy wrote it before state files
    were named by their salt prefix. A `state.json` of another shape, such as the aggregators' oracles, is not one."""
    present = [path for path in sorted((root / "deployments").rglob("state.json")) if not _archived(path)]
    beside = state_files(root)
    older: list[tuple[Path, dict, list[Path]]] = []
    for path in _not_ignored(root, present):
        document = json.loads(path.read_text())
        if document.get("implementations"):
            older.append((path, document, [state_file for state_file in beside if state_file.parent == path.parent]))
    return older


def take_older_state_files(
    root: Path, run: Callable[..., subprocess.CompletedProcess] = subprocess.run
) -> tuple[dict[str, str], list[str]]:
    """Each older state file under `root` taken into the one state file beside it, and retired: moved under
    `deprecated/` at its full path. Each implementation it holds that the state file does not is handed to the writer,
    for the proxy it names, or for every proxy, `*`. Returns the state file that took each older one, by their paths
    from `root`, and the problems that left one where it is.

    An older file with no state file beside it is left, and said: its folder has nothing to take it into. One is left as
    a problem where several state files are beside it, where it holds proxies or libraries, where its path under
    `deprecated/` exists already, where its chain is not the state file's, and where the state file holds one of its
    addresses as another contract."""
    taken: dict[str, str] = {}
    problems: list[str] = []
    for older, document, beside in _older_state_files(root):
        name = os.path.relpath(older, root)
        retired = root / DEPRECATED / name
        held_sections = [section for section in ("libraries", "proxies") if document.get(section)]
        if not beside:
            LOGGER.info(f"  {name}: an older state file, left where it is: no state file is beside it")
            continue
        if len(beside) > 1:
            names = ", ".join(os.path.relpath(path, root) for path in beside)
            problems.append(f"{name}: not taken: {len(beside)} state files are beside it, {names}")
            continue
        if held_sections:
            problems.append(f"{name}: not taken: it holds {' and '.join(held_sections)}")
            continue
        if retired.exists():
            problems.append(f"{name}: not taken: {os.path.relpath(retired, root)} exists already")
            continue
        taker = beside[0]
        taker_name = os.path.relpath(taker, root)
        into = json.loads(taker.read_text())
        if (document["network"], int(document["chainId"])) != (into["network"], int(into["chainId"])):
            problems.append(
                f"{name}: not taken into {taker_name}: it is for {document['network']} ({document['chainId']}), and"
                f" {taker_name} for {into['network']} ({into['chainId']})"
            )
            continue
        holding = {address.lower(): entry for address, entry in (into.get("implementations") or {}).items()}
        found = Findings()
        clashes: list[str] = []
        for address, entry in document["implementations"].items():
            held = holding.get(address.lower())
            if held is None:
                found.implementations[address.lower()] = {"proxy": "*", **entry}
            elif held.get("contractType") != entry.get("contractType"):
                clashes.append(
                    f"{name}: not taken into {taker_name}: {address} is {entry.get('contractType')} in it, and"
                    f" {held.get('contractType')} in {taker_name}"
                )
        if clashes:
            problems.extend(clashes)
            continue
        if found:
            write(root, taker, found, run)
        retired.parent.mkdir(parents=True, exist_ok=True)
        older.rename(retired)
        taken[name] = taker_name
        LOGGER.info(
            f"  {name}: taken into {taker_name}, {len(found.implementations)} implementation(s) added, and retired"
            f" to {os.path.relpath(retired, root)}"
        )
    return taken, problems


def complete(
    root: Path,
    baselines: dict[str, Baseline],
    created: Callable[[str, str, str], str | None],
    history: Callable[[str, str, int], History],
    verified: Callable[[str, str, int], tuple[str, str] | None],
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> list[str]:
    """Each state file under `root` completed with what `baselines` prove, the salts recorded and the proxies' events,
    and the problems that stopped an entry. `created(address, network, estimate)` finds a contract's creation;
    `history(proxy, network, chain id)` a proxy's implementations; `verified(address, network, chain id)` the file and
    contract of an implementation's verified source."""
    problems: list[str] = []
    elsewhere = dependency_baselines(root)
    salts = recorded_salts(root)
    for state_file in state_files(root):
        document = json.loads(state_file.read_text())
        network, chain_id = str(document["network"]), int(document["chainId"])
        name = os.path.relpath(state_file, root)
        try:
            found = findings(
                document,
                baselines,
                lambda address, estimate: created(address, network, estimate),
                lambda proxy: history(proxy, network, chain_id),
                lambda address: verified(address, network, chain_id),
                elsewhere,
                salts,
            )
        except UnreadableStateFile as unreadable:
            raise UnreadableStateFile(f"{name}: {unreadable}") from None
        problems.extend(f"{name}: {problem}" for problem in found.problems)
        if found.drops:
            problems.append(
                f"{name}: not rewritten: {len(found.drops)} proxies record an implementation their Upgraded events"
                f" do not name after their deploy's ({', '.join(sorted(found.drops))})"
            )
        elif found.unrecorded:
            problems.append(
                f"{name}: not rewritten: {len(found.unrecorded)} implementation(s) its proxies run have no entry, and"
                f" none could be made ({', '.join(found.unrecorded)})"
            )
        elif found or document.get("schemaVersion") != 2:
            write(root, state_file, found, run)
            LOGGER.info(
                f"  {name}: completed {len(found.implementations)} implementation(s), {len(found.libraries)}"
                f" librar{'y' if len(found.libraries) == 1 else 'ies'}, {len(found.proxies)} proxies' implementations",
            )
    return problems


def incomplete(root: Path, baselines: dict[str, Baseline]) -> list[tuple[str, int]]:
    """Each state file `complete` would change from the record, with how many entries, reading no chain: one in an
    older schema, whose entries the record completes, or whose proxies run an implementation it holds no entry for.
    An entry to add counts whether or not the chain shows its creation or Etherscan holds its source; the proxies'
    later implementations are the chain's to check. Then each older state file with a state file beside it, with its
    implementations: `take_older_state_files` takes it, or says why not."""
    counted: list[tuple[str, int]] = []
    elsewhere = dependency_baselines(root)
    salts = recorded_salts(root)
    for state_file in state_files(root):
        document = json.loads(state_file.read_text())
        try:
            found = findings(
                document,
                baselines,
                lambda address, estimate: estimate,
                verified=lambda address: ("", ""),
                elsewhere=elsewhere,
                salts=salts,
            )
        except UnreadableStateFile as unreadable:
            raise UnreadableStateFile(f"{os.path.relpath(state_file, root)}: {unreadable}") from None
        if found or document.get("schemaVersion") != 2:
            counted.append((os.path.relpath(state_file, root), len(found.implementations) + len(found.libraries)))
    counted.extend(
        (os.path.relpath(older, root), len(document["implementations"]))
        for older, document, beside in _older_state_files(root)
        if beside
    )
    return counted
