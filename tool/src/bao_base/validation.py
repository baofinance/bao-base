"""validate: the checks a repository's Solidity passes before it is pushed.

`yarn validate`, run in a repository's root, builds the repository. A build that fails, or a build-info it cannot
reconcile, stops it. Every check then runs, and validate reports them all, in this order, and fails if one does. Each
check is named after its module, and explained in bao-base's `doc/checks/<check>.md`, which each of its problems links:

1. `pinned-pragma`: each deployable contract and library in `src/` pins one compiler version (`bin/pinned-pragma.js`).
   It reads the source, not the build: what a build produces depends on the compilers installed.
2. `upgrades-core`: OpenZeppelin's upgrades-core validates the build. The arguments given to validate are passed on to
   it. Its report is shown as it comes, and kept in `out/_validate/oz-validate.txt`, for the checks that read it.
3. `storage-successor`: each `@custom:bao-upgrades-from` link is a documented byte-compatible successor, each hardcoded
   namespace slot is its namespace's ERC-7201 slot, and each `@custom:bao-*` tag is one it reads, written as it reads it.
4. `upgrade-references`: the latest version of each versioned family in `src/` names its predecessor.
5. `root-storage`: each contract in `src/` that upgrades-core lists keeps its storage in namespaces.
6. `constructor-writes`: each contract in `src/` that upgrades-core lists writes in its constructor only what the
   constructor rule allows.
7. `naming`: each file in `src/` is named after the first contract or library it declares.
8. `bare-imports`: no import names a path under `src/`, `test/` or `script/` bare.
9. `relative-imports`: no import is relative.
10. `import-direction`: `src/` and `script/` import nothing from a `test/` folder.
11. `test-setenv`: no test calls `vm.setEnv`.
12. `broadcast-scope`: no config object is created inside a `vm.startBroadcast()` region.
13. `reinitializer-access`: every reinitializer in `src/` carries an access check.
14. `role-bits`: no two roles in a contract in `src/` share a bit, and each keeps its bit in later versions.
15. `supports-interface`: each contract in `src/` answers ERC-165 true for each interface it inherits, and false for
    the others, and no caller in `src/` or `script/` asks through OpenZeppelin's `ERC165Checker`.
16. `validate-directives`: each `bao-validate` directive can be read, and exempts a problem of each check it names.

Each problem is named at its file and line. A `// bao-validate-disable-next-line <check> <reason>` comment above the
line, or a `// bao-validate-disable-line <check> <reason>` comment on it, exempts the problem from the check it names
(`validate_directives`). A `.validate-ignore` left in the repository stops validate before the build, naming the file:
its entries are each written as a directive.

The build: `src/` and `script/` are built afresh into `out/_validate`, with build-info and storage layouts, together
with `KnownRootVariablesCanary`, a contract known to declare root variables. Every forge that validate runs uses a
cache of its own: `cache/_validate` for the build, and the folder of supports-interface for its forge test. The
build-info is then reconciled for upgrades-core (`reconcile`, which says why).

`reconcile` changes a build-info without running anything; `main` builds, runs the checks and reports them.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from bao_base import (
    BAO_BASE,
    bare_imports,
    broadcast_scope,
    constructor_writes,
    import_direction,
    log,
    naming,
    program,
    reinitializer_access,
    relative_imports,
    role_bits,
    root_storage,
    storage_successor,
    supports_interface,
    test_setenv,
    upgrade_references,
    upgrades_core,
)
from bao_base.checks import EXPLANATIONS, Check, Location, Problem, report
from bao_base.validate_directives import FOLDERS, CheckId, exempt

LOGGER = logging.getLogger(__name__)

# bao-base's bin folder, which holds the files of other languages validate runs: pinned-pragma.js and the canary.
BIN = BAO_BASE / "bin"

# validate's own build and cache, apart from the project's.
OUT = "out/_validate"
BUILD_INFO = f"{OUT}/build-info"
CACHE = "cache/_validate"

# upgrades-core's report, which the checks after it read.
REPORT = f"{OUT}/oz-validate.txt"

# The source of the contracts deployed, which the checks of a production contract read.
SCOPE = "src/"

# A contract known to declare root variables, built with the project: the listing of root variables refuses a build
# that lists none for it (its source says why).
CANARY = BIN / "solidity" / "KnownRootVariablesCanary.sol"

# A problem pinned-pragma.js prints: its mark, then `<file>:<line>: <text>`.
_PINNED_PRAGMA_PROBLEM = re.compile(rf"^{re.escape(log.FAILED_MARK)} (?P<file>[^:\s]+):(?P<line>\d+): (?P<text>.*)$")

# An upgrade annotation's line in a contract's documentation.
_UPGRADE_ANNOTATION = re.compile(r"^[ \t]*@custom:(?:oz|bao)-upgrades-from\b.*$\n?", re.MULTILINE)


class ReconcileError(log.Failure):
    """A source of a build-info's output that the reconcile cannot give content to."""


def reconcile(build_info: dict, root: Path) -> bool:
    """Make `build_info`, from a build of the repository at `root`, readable by OpenZeppelin's upgrades-core, and say
    whether it changed.

    Two fix-ups, both needed where a repository compiles a dependency (`lib/harbor`) whose deployed contracts import by
    bare `src/...` paths and name their own predecessors:

    1. Every source of the compiler's output has content in its input. forge records a file-level remapping that
       overrides another (an OpenZeppelin path redirected to bao-base's compatibility shim, a bare `src/...` import
       inside a dependency resolved to a second source name) in the output's sources and not the input's.
       upgrades-core reads the input content of every output source, before any `--exclude` applies, and fails on
       one with none. A source on disk takes the file's text. A source not on disk is a second name for a file that
       the input holds under its canonical `lib/...` name, and takes that file's text.
    2. No contract under `lib/` names a predecessor. upgrades-core and `storage-successor` resolve each contract's
       `@custom:oz-upgrades-from` or `@custom:bao-upgrades-from`, upgrades-core before its `--exclude` applies. A
       dependency's contract names its predecessor by a path in the dependency's own tree (`Minter_v3` names
       `src/minter/Minter_v2.sol:Minter_v2`), which this build does not compile, so the lookup fails. Those chains
       are the dependency's to validate, in its own CI. Both annotations are removed from the documentation of every
       contract under `lib/`, so each is assessed alone, and the `lib/**` exclusion then drops it.
    """
    inputs = (build_info.get("input") or {}).get("sources")
    if inputs is None:
        return False
    outputs = (build_info.get("output") or {}).get("sources") or {}
    changed = False
    for source in outputs:
        if source in inputs:
            continue
        path = root / source
        if path.exists():
            content = path.read_text(encoding="utf-8")
        else:
            canonical = [name for name in inputs if name.endswith("/" + source)]
            if len(canonical) != 1:
                raise ReconcileError(
                    f"reconcile: output source {source} is not on disk and matched {len(canonical)} input sources "
                    f"[{', '.join(canonical)}]"
                )
            content = inputs[canonical[0]]["content"]
        inputs[source] = {"content": content}
        changed = True

    for source, output in outputs.items():
        if not (source.startswith("lib/") and output and output.get("ast")):
            continue
        # every node of the source's syntax tree, walked without recursion: a tree can be deeper than Python's stack
        pending = [output["ast"]]
        while pending:
            node = pending.pop()
            if isinstance(node, list):
                pending.extend(node)
                continue
            if not isinstance(node, dict):
                continue
            if node.get("nodeType") == "ContractDefinition":
                documentation = node.get("documentation")
                if isinstance(documentation, str):
                    stripped = _UPGRADE_ANNOTATION.sub("", documentation)
                    if stripped != documentation:
                        node["documentation"] = stripped
                        changed = True
                elif isinstance(documentation, dict) and isinstance(documentation.get("text"), str):
                    stripped = _UPGRADE_ANNOTATION.sub("", documentation["text"])
                    if stripped != documentation["text"]:
                        documentation["text"] = stripped
                        changed = True
            pending.extend(value for value in node.values() if isinstance(value, (dict, list)))
    return changed


@log.entry_point
def main(argv: list[str] | None = None) -> int:
    """Build the repository the command is run in, run validate's checks on it, and report them all, with its
    directives read. `argv`, by default the command line's arguments, is passed on to upgrades-core."""
    argv = sys.argv[1:] if argv is None else argv
    root = Path.cwd()
    os.environ["FOUNDRY_CACHE_PATH"] = CACHE

    if (root / ".validate-ignore").exists():
        explained = os.path.relpath(EXPLANATIONS / f"{CheckId.VALIDATE_DIRECTIVES}.md")
        raise log.Failure(
            ".validate-ignore is not read: write each of its entries as a directive above the line it exempts, then "
            f"delete it; {explained} explains the directive"
        )

    found: list[Check] = []

    # pinned-pragma.js prints each problem it finds with its mark, and says its other lines
    pinned = subprocess.run(
        ["node", str(BIN / "pinned-pragma.js"), "src"], stdout=subprocess.PIPE, text=True, encoding="utf-8"
    )
    pragma_problems: list[str | Problem] = []
    for line in pinned.stdout.splitlines():
        if line.startswith(f"{log.FAILED_MARK} "):
            located = _PINNED_PRAGMA_PROBLEM.match(line)
            if located is None:
                raise log.Failure(f"pinned-pragma.js printed a problem with no file and line: {line}")
            pragma_problems.append(Problem(Location(located["file"], int(located["line"])), located["text"]))
        elif line:
            LOGGER.info(line.removeprefix(f"{log.PASSED_MARK} "))
    if pinned.returncode != 0 and not pragma_problems:
        pragma_problems.append(f"pinned-pragma.js exited {pinned.returncode}")
    found.append(
        Check(
            name="each deployable contract and library in src/ pins one compiler version",
            problems=pragma_problems,
            id=CheckId.PINNED_PRAGMA,
        )
    )

    if (root / OUT).exists():
        shutil.rmtree(root / OUT)
    (root / BUILD_INFO).mkdir(parents=True)
    build = [
        "forge",
        "build",
        "--out",
        OUT,
        "--build-info",
        "--build-info-path",
        BUILD_INFO,
        "--extra-output",
        "storageLayout",
        "--skip",
        "**/*.vy",
        "--skip",
        "**/*.t.sol",
        "--skip",
        "**/*.s.sol",
        "--force",
        "src",
        "script",
        str(CANARY),
    ]
    log.show_version("forge")
    LOGGER.info("+ " + shlex.join(build))
    status = program.run(build)
    if status != 0:
        raise log.Failure(f"forge build exited with status {status}")

    for path in sorted((root / BUILD_INFO).glob("*.json")):
        build_info = json.loads(path.read_text(encoding="utf-8"))
        if reconcile(build_info, root):
            path.write_text(json.dumps(build_info, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

    found.append(upgrades_core.check(root, BUILD_INFO, REPORT, argv))
    build_infos = storage_successor.compiled_build_infos(str(root / BUILD_INFO))
    found.extend(storage_successor.checks(build_infos, str(root)))
    bao_links = dict(storage_successor.links(build_infos))
    found.append(upgrade_references.check(root, root / REPORT, bao_links, SCOPE))
    reported = [f"{line['path']}:{line['name']}" for line in upgrade_references.contract_lines(root / REPORT)]
    found.append(root_storage.check(build_infos, reported, f"{CANARY}:KnownRootVariablesCanary", SCOPE))
    initializable = set(storage_successor.initializable(build_infos))
    found.append(constructor_writes.check(OUT, build_infos, reported, initializable, SCOPE))
    found.append(naming.check(root))
    found.append(bare_imports.check(root))
    found.append(relative_imports.check(root))
    found.append(import_direction.check(root))
    found.append(test_setenv.check(root))
    found.append(broadcast_scope.check(root, list(FOLDERS)))
    found.append(reinitializer_access.check(root))
    found.append(role_bits.check(build_infos, upgrade_references.predecessors(root / REPORT, bao_links), SCOPE))
    found.append(supports_interface.check(build_infos, root, root / OUT / supports_interface.WORK, SCOPE, ("script/",)))

    report(exempt(found, root))
    return 0
