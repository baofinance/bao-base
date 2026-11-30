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

A file is not rewritten where the rewrite would drop a fact it holds. Schema 1 gave each proxy one `implementation`,
which hand edits set to a later implementation than its deploy's; schema 2 lists a proxy's implementations from its
deploy's, each from the time it ran, and that time is not in the file. Such a proxy keeps its file in schema 1 until
the history of its implementations is found.

Nothing here writes a state file. `write` hands the findings to the Solidity writer, the one code that writes the
format, which saves the file in the newest schema."""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from deployment_baselines import Baseline, key
from deployment_records import _archived, _not_ignored

# The writer, beside this script in bao-base, wherever bao-base is checked out.
WRITER = Path(__file__).resolve().parent.parent / "script" / "deployment" / "StateFileUpdate.s.sol"


@dataclass
class Findings:
    """What a state file takes, keyed by lowercase address, and what stops an entry being completed."""

    implementations: dict[str, dict[str, object]] = field(default_factory=dict)
    libraries: dict[str, dict[str, object]] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)
    # Each schema-1 proxy whose `implementation` is a later one than its deploy's, with that implementation: the
    # rewrite would drop it.
    drops: dict[str, str] = field(default_factory=dict)

    def __bool__(self) -> bool:
        return bool(self.implementations or self.libraries)

    def as_json(self) -> str:
        return json.dumps({"implementations": self.implementations, "libraries": self.libraries}, indent=2)


def state_files(root: Path) -> list[Path]:
    """Every state file under `deployments/` that git does not ignore: a local node's are its own."""
    deployments = root / "deployments"
    if not deployments.is_dir():
        return []
    present = [path for path in sorted(deployments.rglob("*.state.json")) if not _archived(path)]
    return _not_ignored(root, present)


def _links(baseline: Baseline) -> list[str]:
    return sorted({address.lower() for address in baseline.libraries.values()})


def findings(
    document: dict,
    baselines: dict[str, Baseline],
    created: Callable[[str, str], str | None],
) -> Findings:
    """What `document`, a state file read, takes from `baselines`, the record. `created(address, estimate)` is the time
    of a library's creation, `YYYY-MM-DDTHH:MM:SSZ`, searched for near `estimate`, or None where the chain shows
    none."""
    found = Findings()
    chain_id = int(document["chainId"])

    def baseline_of(address: str) -> Baseline | None:
        return baselines.get(key(chain_id, address))

    # each library linked from here, with the link's `<file>:<Library>` and the time of what links it
    linked: dict[str, tuple[str, str]] = {}

    def link(baseline: Baseline) -> None:
        for name, address in baseline.libraries.items():
            linked.setdefault(address.lower(), (name, baseline.deployTimestamp))

    for address, entry in (document.get("implementations") or {}).items():
        baseline = baseline_of(address)
        if baseline is None:
            continue
        link(baseline)
        wanted = _links(baseline)
        if "libraries" in entry and sorted(a.lower() for a in entry["libraries"]) != wanted:
            found.problems.append(
                f"{address} records the libraries {sorted(entry['libraries'])}, and its code links {wanted}"
            )
            continue
        if "libraries" not in entry or entry["contractSource"] != baseline.source:
            found.implementations[address.lower()] = {
                "contractSource": baseline.source,
                "contractType": baseline.contractType,
                "libraries": wanted,
            }

    held = {address.lower(): entry for address, entry in (document.get("libraries") or {}).items()}
    for address in held:
        baseline = baseline_of(address)
        if baseline is not None:
            link(baseline)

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
        baseline = baseline_of(address)
        if baseline is not None:
            library["libraries"] = _links(baseline)
            for nested, nested_address in baseline.libraries.items():
                nested_address = nested_address.lower()
                if nested_address not in linked:
                    linked[nested_address] = (nested, baseline.deployTimestamp)
                    pending.append(nested_address)
        found.libraries[address] = library

    for address, entry in held.items():
        baseline = baseline_of(address)
        if baseline is not None and "libraries" not in entry:
            found.libraries[address] = {
                "contractSource": entry["contractSource"],
                "contractType": entry["contractType"],
                "libraries": _links(baseline),
                "deploymentTime": entry["deploymentTime"],
            }

    # a schema-1 proxy's deploy installed the implementation recorded for it at its own deployment time
    implementations = document.get("implementations") or {}
    for proxy_id, proxy in (document.get("proxies") or {}).items():
        if "implementation" not in proxy:
            continue
        deploys = [
            address
            for address, entry in implementations.items()
            if entry.get("proxy") == proxy_id and entry.get("deploymentTime") == proxy.get("deploymentTime")
        ]
        if deploys and deploys[0].lower() != proxy["implementation"].lower():
            found.drops[proxy_id] = proxy["implementation"]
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


def complete(
    root: Path,
    baselines: dict[str, Baseline],
    created: Callable[[str, str, str], str | None],
    say: Callable[[int, str], None],
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> list[str]:
    """Each state file under `root` completed with what `baselines` prove, and the problems that stopped an entry.
    `created(address, chain, estimate)` finds a library's creation on `chain`."""
    problems: list[str] = []
    for state_file in state_files(root):
        document = json.loads(state_file.read_text())
        chain = str(document["network"])
        found = findings(document, baselines, lambda address, estimate: created(address, chain, estimate))
        name = os.path.relpath(state_file, root)
        problems.extend(f"{name}: {problem}" for problem in found.problems)
        if found and found.drops:
            problems.append(
                f"{name}: not rewritten: {len(found.drops)} proxies record a later implementation than their deploy's,"
                f" whose history is not found yet ({', '.join(sorted(found.drops))})"
            )
        elif found:
            write(root, state_file, found, run)
            say(
                0,
                f"  {name}: completed {len(found.implementations)} implementation(s), "
                f"{len(found.libraries)} librar{'y' if len(found.libraries) == 1 else 'ies'}",
            )
    return problems


def incomplete(root: Path, baselines: dict[str, Baseline]) -> list[tuple[str, int]]:
    """Each state file `complete` would change, with how many entries, reading no chain: a library to add counts
    whether or not the chain shows its creation."""
    counted: list[tuple[str, int]] = []
    for state_file in state_files(root):
        found = findings(json.loads(state_file.read_text()), baselines, lambda address, estimate: estimate)
        if found:
            counted.append((os.path.relpath(state_file, root), len(found.implementations) + len(found.libraries)))
    return counted
