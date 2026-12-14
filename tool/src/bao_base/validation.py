"""validate: the checks a repository's Solidity passes before it is pushed.

`yarn validate`, run in a repository's root, runs these steps in order, and stops at the first that fails:

1. Each deployable contract and library in `src/` pins one compiler version (`pinned-pragma.js`). It reads the
   source before the build: what a build produces depends on the compilers installed, and a pragma that allows
   more than one version is what makes it so.
2. `src/` and `script/` are built afresh into `out/_validate`, with build-info and storage layouts, together with
   `KnownRootVariablesCanary`, a contract known to declare root variables.
3. The build-info is reconciled for OpenZeppelin's upgrades-core (`reconcile`, which says why).
4. OpenZeppelin's upgrades-core validates the build. The arguments given to validate are passed on to it. Its
   report is kept in `out/_validate/oz-validate.txt`, for steps 6 and 7.
5. `storage-successor`: each `@custom:bao-upgrades-from` link is a documented byte-compatible successor. OpenZeppelin
   cannot verify a field widened in place inside a namespaced struct: solc does not expose a struct member's NatSpec,
   so `@custom:oz-retyped-from` cannot reach it (ethereum/solidity#12295, OpenZeppelin/openzeppelin-upgrades#802).
   A contract that widens one carries `@custom:bao-upgrades-from`, which OpenZeppelin ignores, and the struct
   carries `@custom:bao-retyped-from`.
6. `upgrade-references`: the latest version of each versioned family in `src/` names its predecessor. A contract in
   `script/` whose name ends in `_v<n>` is descriptive, not a version chain.
7. Each contract in `src/` that the report lists keeps its storage in namespaces, and writes in its constructor only
   what the constructor rule allows (below). These are rules for a production implementation: `lib/`, and a
   one-shot migrator or a verification helper in `script/`, are not checked. Neither is a contract whose file and
   name both hold `Stem`.
8. Each file in `src/` that declares a contract or a library is named after the first it declares.
9. No import names a path under `src/`, `test/` or `script/` bare: a bare path gives a type a second identity when
   another repository compiles the file.
10. No import is relative.
11. `import-direction`: `src/` and `script/` import nothing from a `test/` folder.
12. No test calls `vm.setEnv`, which changes the variable for every test running at the time.
13. `broadcast-scope`: no config object is created inside a `vm.startBroadcast()` region.
14. `reinitializer-access`: every reinitializer in `src/` carries an access check.

The constructor rule. A proxy never runs its implementation's constructor, so storage written there is absent from
the proxy's state. A constructor writes in one of three shapes:
- a beacon, whose runtime holds Solady's implementation slot, writes its implementation slot, once;
- a contract that inherits OpenZeppelin's `Initializable` writes once, to the `Initializable` slot: its
  `_disableInitializers()`. Inheritance is read from the build, not from the bytecode: a contract that forgets the
  call writes nothing, as a contract with no initializer does, and only its inheritance tells the two apart;
- any other contract writes nothing.

`.validate-ignore`, in the repository's root, exempts a file from one check. Each line is `<check> <file>`, and `#`
starts a comment. The checks are `VALID_CHECKS`. An entry for a file that passes its check is stale, and fails.

`reconcile` changes a build-info without running anything; `main` runs the steps and prints what each finds.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from bao_base import BAO_BASE, log

# bao-base's bin folder, which holds the files of other languages validate runs: pinned-pragma.js and the canary.
BIN = BAO_BASE / "bin"

# The checks a `.validate-ignore` entry can name.
VALID_CHECKS = (
    "naming",
    "pragma",
    "storage",
    "upgrades",
    "bare-imports",
    "relative-imports",
    "test-setenv",
    "broadcast-scope",
)

# validate's own build and cache, apart from the project's.
OUT = "out/_validate"
BUILD_INFO = f"{OUT}/build-info"
CACHE = "cache/_validate"

# upgrades-core's report, and the links storage-successor lists for upgrade-references.
REPORT = f"{OUT}/oz-validate.txt"
BAO_LINKS = f"{OUT}/bao-upgrade-links.txt"

# A contract known to declare root variables, built with the project: the listing of root variables refuses a build
# that lists none for it (its source says why).
CANARY = BIN / "solidity" / "KnownRootVariablesCanary.sol"

# OpenZeppelin's Initializable slot (ERC-7201): `cast index-erc7201 openzeppelin.storage.Initializable`.
INITIALIZABLE_SLOT = "f0c57e16840df040f15088dc2f81fe391c3923bec73e23a9662efc9c229c6a00"

# Solady UpgradeableBeacon's implementation slot. It is written in assembly, so no storage layout lists it.
BEACON_IMPLEMENTATION_SLOT = "911c5a209f08d5ec5e"

# A line of upgrades-core's report names a contract in its second field, after the pass mark. An "(upgrades from
# ...)" suffix names a predecessor, which has a line of its own.
_REPORTED_CONTRACT = re.compile(r"\.sol:[A-Za-z_][A-Za-z0-9_]*$")

# A contract whose file and name both hold `Stem`.
_STEM = re.compile(r"Stem.*\.sol:.*Stem")

# A line that declares a contract or a library, with the name declared.
_DECLARATION = re.compile(r"\s*(?:abstract\s+)?(?:contract|library)\s+(\w+)")

_BARE_IMPORT = re.compile(r'import\s.*"(?:src|test|script)/[^"]*"')
_RELATIVE_IMPORT = re.compile(r'import\s.*"(?:\.\.|\.)/[^"]*"')
_SET_ENV = re.compile(r"vm\.setEnv\s*\(")

# A line of `cast disassemble` that writes storage.
_SSTORE = re.compile(r"\bSSTORE\b", re.IGNORECASE)

# An upgrade annotation's line in a contract's documentation.
_UPGRADE_ANNOTATION = re.compile(r"^[ \t]*@custom:(?:oz|bao)-upgrades-from\b.*$\n?", re.MULTILINE)

_RED = "\033[31m"
_DIM = "\033[2m"
_PLAIN = "\033[0m"


class ReconcileError(Exception):
    """A source of a build-info's output that the reconcile cannot give content to."""


class ToolFailed(Exception):
    """A tool that validate runs, with no message of its own for the failure, exited with a failing status."""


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


def _header(title: str) -> None:
    print()
    print(title)
    print("-" * len(title))
    print()


def _error(message: str) -> int:
    """Report that a step failed, and give validate's exit status."""
    print(f"ERROR: {message}", file=sys.stderr)
    return 1


def _stale(check: str, file: str, reason: str) -> None:
    print(f'{_RED} ✘  stale .validate-ignore entry: {check} "{file}" — {reason}, remove from .validate-ignore{_PLAIN}')


def _ignored(subject: str, check: str, detail: str = "") -> None:
    print(f"{_DIM} ⚠  {subject}: {check} check ignored via .validate-ignore{detail}{_PLAIN}")


def _ignore_arguments(ignores: set[tuple[str, str]], check: str) -> list[str]:
    """The `--ignore <file>` arguments, for a tool that takes them, of each `.validate-ignore` entry for `check`."""
    return [argument for entry, file in sorted(ignores) if entry == check for argument in ("--ignore", file)]


def _tool(name: str) -> list[str]:
    """The command that runs bao-base's Python tool `name` under validate's own interpreter, which runs in bao-base's
    environment: its module, `bao_base.<name>` with each hyphen an underscore."""
    return [sys.executable, "-m", f"bao_base.{name.replace('-', '_')}"]


def _output(command: list[str], description: str, environment: dict[str, str]) -> str:
    """What `command` prints. A failing status raises `ToolFailed`, naming the command by `description`."""
    finished = subprocess.run(command, stdout=subprocess.PIPE, text=True, encoding="utf-8", env=environment)
    if finished.returncode != 0:
        raise ToolFailed(f"{description} exited with status {finished.returncode}")
    return finished.stdout


def _solidity_files(root: Path, folder: str, pattern: str = "*.sol") -> list[str]:
    """The files under `root/folder` that match `pattern`, as `root`-relative paths, sorted. None for a folder that
    is not there."""
    base = root / folder
    if not base.is_dir():
        return []
    return sorted(path.relative_to(root).as_posix() for path in base.rglob(pattern) if path.is_file())


def _lines_found(root: Path, file: str, pattern: re.Pattern[str]) -> list[str]:
    """Each line of `file` in which `pattern` is found, as `grep -n` prints it: `<number>:<line>`."""
    lines = (root / file).read_text(encoding="utf-8").split("\n")
    return [f"{number}:{line}" for number, line in enumerate(lines, start=1) if pattern.search(line)]


@log.entry_point
def main(argv: list[str] | None = None) -> int:
    """Run validate's steps in the repository the command is run in, and stop at the first that fails. `argv`, by
    default the command line's arguments, is passed on to upgrades-core."""
    argv = sys.argv[1:] if argv is None else argv
    sys.stdout.reconfigure(line_buffering=True)
    root = Path.cwd()
    environment = {**os.environ, "FOUNDRY_CACHE_PATH": CACHE}

    ignores: set[tuple[str, str]] = set()
    ignore_file = root / ".validate-ignore"
    if ignore_file.exists():
        unreadable = False
        for number, line in enumerate(ignore_file.read_text(encoding="utf-8").split("\n"), start=1):
            fields = line.split("#", 1)[0].split(maxsplit=1)
            if not fields:
                continue
            check = fields[0]
            file = fields[1].strip() if len(fields) > 1 else ""
            if check not in VALID_CHECKS:
                print(
                    f".validate-ignore:{number}: unknown check '{check}' (valid: {' '.join(VALID_CHECKS)})",
                    file=sys.stderr,
                )
                unreadable = True
            if not file or not (root / file).exists():
                print(f".validate-ignore:{number}: file does not exist: '{file}'", file=sys.stderr)
                unreadable = True
            ignores.add((check, file))
        if unreadable:
            return _error(".validate-ignore has errors — fix them before continuing")

    try:
        _header("checking deployable code pins one compiler version...")
        pinned = ["node", str(BIN / "pinned-pragma.js"), *_ignore_arguments(ignores, "pragma"), "src"]
        if subprocess.run(pinned, env=environment).returncode != 0:
            return _error(
                "pinned-pragma validate failed (a deployable contract or library allows more than one compiler version)"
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
        status = subprocess.run(build, env=environment).returncode
        if status != 0:
            return _error(f"forge build exited with status {status}")

        for path in sorted((root / BUILD_INFO).glob("*.json")):
            build_info = json.loads(path.read_text(encoding="utf-8"))
            if reconcile(build_info, root):
                path.write_text(json.dumps(build_info, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

        _header("running OpenZeppelin upgrades-core validate...")
        upgrades_core = [
            "npx",
            "@openzeppelin/upgrades-core",
            "validate",
            BUILD_INFO,
            "--exclude",
            "lib/**",
            "--exclude",
            "test/**",
            *argv,
        ]
        # the report is printed as it comes and kept, as `tee` would
        with (
            open(root / REPORT, "w", encoding="utf-8") as report,
            subprocess.Popen(
                upgrades_core, stdout=subprocess.PIPE, text=True, encoding="utf-8", env=environment
            ) as process,
        ):
            for line in process.stdout:
                sys.stdout.write(line)
                report.write(line)
        if process.returncode != 0:
            return _error("OpenZeppelin upgrades-core validate failed")

        _header("running bao storage-successor validate...")
        if subprocess.run([*_tool("storage-successor"), BUILD_INFO, "--root", "."], env=environment).returncode != 0:
            return _error(
                "bao storage-successor validate failed"
                " (a @custom:bao-upgrades-from link is not a documented byte-compatible successor)"
            )

        _header("checking version upgrade references...")
        links = subprocess.run(
            [*_tool("storage-successor"), BUILD_INFO, "--list"],
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env=environment,
        )
        (root / BAO_LINKS).write_text(links.stdout, encoding="utf-8")
        if links.returncode != 0:
            return _error("could not list the @custom:bao-upgrades-from links")
        references = [*_tool("upgrade-references"), REPORT, "--bao-links", BAO_LINKS, "--scope", "src/"]
        if subprocess.run(references, env=environment).returncode != 0:
            return _error(
                "the latest version of each versioned (_v2+) family must declare @custom:oz-upgrades-from or"
                " @custom:bao-upgrades-from its predecessor"
            )
        print()
        print("SUCCESS: (the latest version of each versioned upgradeable family references a predecessor)")

        _header("checking namespace-only storage policy...")
        contracts = [
            fields[1]
            for fields in (line.split() for line in (root / REPORT).read_text(encoding="utf-8").split("\n"))
            if len(fields) > 1 and _REPORTED_CONTRACT.search(fields[1])
        ]
        listing = subprocess.run(
            [*_tool("storage-successor"), BUILD_INFO, "--list-initializable"],
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env=environment,
        )
        if listing.returncode != 0:
            return _error("could not determine which contracts inherit Initializable")
        initializable = {line.strip() for line in listing.stdout.split("\n") if line.strip()}
        listing = subprocess.run(
            [
                *_tool("storage-successor"),
                BUILD_INFO,
                "--list-root-storage",
                "--known-root-variables",
                f"{CANARY}:KnownRootVariablesCanary",
            ],
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env=environment,
        )
        if listing.returncode != 0:
            return _error("could not list the root variables")
        # each line is `<source>:<Name> <variable> slot <slot> offset <offset>`
        root_variables: dict[str, list[str]] = {}
        for line in listing.stdout.split("\n"):
            fields = line.split(maxsplit=1)
            if fields:
                root_variables.setdefault(fields[0], []).append(fields[1].strip() if len(fields) > 1 else "")

        storage_failed = False
        for contract in contracts:
            if not contract.startswith("src/") or _STEM.search(contract):
                continue
            file = contract.split(":", 1)[0]
            failed = False

            variables = root_variables.get(contract, [])
            if ("storage", file) in ignores:
                if not variables:
                    _stale("storage", file, "check passes")
                    failed = True
                else:
                    _ignored(contract, "storage")
            elif variables:
                print(f"ERROR: Root storage in {contract}:")
                for variable in variables:
                    print(f"  {variable}")
                failed = True

            inspect = ["forge", "inspect", "--out", OUT, contract]
            creation = _output([*inspect, "bytecode"], f"forge inspect {contract} bytecode", environment)
            creation = creation.replace("\n", "")
            runtime = _output([*inspect, "deployedBytecode"], f"forge inspect {contract} deployedBytecode", environment)
            runtime = runtime.replace("\n", "")
            is_beacon = BEACON_IMPLEMENTATION_SLOT in runtime
            if ("upgrades", file) in ignores:
                if is_beacon:
                    _stale("upgrades", file, "beacon auto-detected")
                    failed = True
                else:
                    _ignored(contract, "upgrades")
            elif creation == "0x" or runtime == "0x":
                print(
                    "ERROR: Constructor does not call _disableInitializers(); (no creation/runtime bytecode)"
                    f" in {contract}"
                )
                failed = True
            else:
                # the whole creation code, because the slot can sit in the immutable data appended after the runtime
                references_slot = not is_beacon and INITIALIZABLE_SLOT in creation
                position = creation.lower().rfind(runtime.removeprefix("0x").lower())
                if position >= 0:
                    constructor = creation[:position]
                else:
                    print(
                        f"WARNING: Couldn't locate runtime inside creation for {contract}; scanning full creation code"
                    )
                    constructor = creation
                disassembly = _output(
                    ["cast", "disassemble", constructor], f"cast disassemble of {contract}'s constructor", environment
                )
                writes = sum(1 for line in disassembly.split("\n") if _SSTORE.search(line))
                problems = []
                if is_beacon:
                    if writes == 0:
                        problems.append(
                            f"Beacon constructor does not write implementation slot (no SSTORE) in {contract}"
                        )
                    elif writes > 1:
                        problems.append(f"Beacon constructor performs multiple SSTOREs in {contract}")
                elif contract in initializable:
                    if writes == 0:
                        problems.append(f"Constructor does not call _disableInitializers() (no SSTORE) in {contract}")
                    elif writes > 1:
                        problems.append(
                            f"Constructor performs multiple SSTOREs in {contract} (only Initializable write allowed)"
                        )
                    if not references_slot:
                        problems.append(f"Constructor does not reference Initializable slot (erc7201) in {contract}")
                else:
                    if writes > 0:
                        problems.append(
                            f"Constructor performs {writes} SSTORE(s) in {contract}"
                            " (does not inherit Initializable, so must write no storage)"
                        )
                    if references_slot:
                        problems.append(
                            f"Constructor references the Initializable slot (erc7201) in {contract},"
                            " which does not inherit Initializable"
                        )
                for problem in problems:
                    print(f"ERROR: {problem}")
                failed = failed or bool(problems)

            storage_failed = storage_failed or failed
            print(f" ✘  {contract}" if failed else f" ✔  {contract}")
            print()
        if storage_failed:
            print("ERROR: some contracts have root storage or constructor-initialized storage")
            return 1
        print("SUCCESS: (no contracts have root storage or constructor-initialized storage)")

        _header("checking source file conventions...")
        naming_failed = False
        for file in _solidity_files(root, "src"):
            declarations = (_DECLARATION.match(line) for line in (root / file).read_text(encoding="utf-8").split("\n"))
            declared = next((match.group(1) for match in declarations if match), None)
            if declared is None:
                continue  # an interface-only file
            name = Path(file).stem
            if ("naming", file) in ignores:
                if name == declared:
                    _stale("naming", file, "check passes")
                    naming_failed = True
                else:
                    _ignored(file, "naming", f" (filename '{name}', contract '{declared}')")
            elif name != declared:
                print(f" ✘  {file}: filename '{name}' does not match '{declared}'")
                naming_failed = True
        if naming_failed:
            print()
            print("ERROR: some source files have naming issues")
            return 1
        print("SUCCESS: (all source files follow naming conventions)")

        importing = [*_solidity_files(root, "src"), *_solidity_files(root, "script"), *_solidity_files(root, "test")]

        _header("checking for bare imports...")
        bare_failed = False
        for file in importing:
            if ("bare-imports", file) in ignores:
                _ignored(file, "bare-imports")
                continue
            found = _lines_found(root, file, _BARE_IMPORT)
            for line in found:
                print(f" ✘  {file}: bare import: {line}")
            if found:
                bare_failed = True
            else:
                print(f" ✓  {file}")
        if bare_failed:
            print()
            print("ERROR: bare imports found — use remapped prefixes (@bao/, @bao-test/, @bao-script/, etc.)")
            return 1
        print("SUCCESS: (no bare imports)")

        _header("checking for relative imports...")
        relative_failed = False
        for file in importing:
            if ("relative-imports", file) in ignores:
                _ignored(file, "relative-imports")
                continue
            for line in _lines_found(root, file, _RELATIVE_IMPORT):
                print(f" ✘  {file}: relative import: {line}")
                relative_failed = True
        if relative_failed:
            print()
            print("ERROR: relative imports found — use remapped prefixes (@bao/, @bao-test/, @bao-script/, etc.)")
            return 1
        print("SUCCESS: (no relative imports)")

        _header("checking src/ and script/ import nothing from a test/ folder...")
        if subprocess.run(_tool("import-direction"), env=environment).returncode != 0:
            return _error("import-direction validate failed (src/ or script/ imports from a test/ folder)")

        _header("checking for vm.setEnv in tests...")
        setenv_failed = False
        for file in [*_solidity_files(root, "test"), *_solidity_files(root, "script", "*.t.sol")]:
            if ("test-setenv", file) in ignores:
                _ignored(file, "test-setenv")
                continue
            for line in _lines_found(root, file, _SET_ENV):
                print(f" ✘  {file}: vm.setEnv: {line}")
                setenv_failed = True
        if setenv_failed:
            print()
            print(
                "ERROR: vm.setEnv found in tests. It changes the variable for every test running at the time."
                " Override the function that reads the variable instead."
            )
            return 1
        print("SUCCESS: (no vm.setEnv in tests)")

        _header("checking for config objects created inside a broadcast...")
        broadcast = [*_tool("broadcast-scope"), "src", "script", "test", *_ignore_arguments(ignores, "broadcast-scope")]
        if subprocess.run(broadcast, env=environment).returncode != 0:
            return _error(
                "broadcast-scope validate failed (a config object is created inside a vm.startBroadcast() region)"
            )

        _header("checking each reinitializer in src/ carries an access check...")
        if subprocess.run(_tool("reinitializer-access"), env=environment).returncode != 0:
            return _error("reinitializer-access validate failed (a reinitializer in src/ has no access check)")
    except (ReconcileError, ToolFailed) as failure:
        return _error(str(failure))
    return 0
