"""Tests for bao-validate, which `./run validate` runs, typed in bao-base or in a project that uses it.

Typed in a project that uses bao-base, validate runs in that project's folder. So it must reach bao-base's own files
through bao-base's folder, and never as paths read from the folder it runs in.

Each test runs validate through `run` in a small project in a temporary folder, outside bao-base. Every tool is the
real one except npx, and forge where a test says so. validate runs OpenZeppelin upgrades-core through npx, and a
folder with no node_modules of its own would download it. A stub `npx` first on PATH records its arguments, prints
the report the test gives it, and exits with the status the test gives it. By default it prints the report
upgrades-core gives for a project with no upgradeable contracts, and succeeds.

validate reports every check after the build, in one report: a check's line, `✓ <check>` or `✗ <check>`, and under a
failed one, each problem, `    * <file>:<line>: <problem>, see <explanation>`, the explanation being the file that
explains the check. The tests read the report as wide as its lines run, so none is wrapped.
"""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

BAO_BASE = Path(__file__).resolve().parents[2]

# What upgrades-core reports for a project with no upgradeable contracts.
NO_UPGRADEABLE_CONTRACTS = "\nSUCCESS (0 upgradeable contracts detected, 0 passed, 0 failed)"


def _report_passing(contract: str) -> str:
    """What upgrades-core reports for a project with one upgradeable contract, `<source>:<Name>`, that passes: a line
    with its mark, then the count, which upgrade-references compares with the lines."""
    return f"✔  {contract}\n\nSUCCESS (1 upgradeable contract detected, 1 passed, 0 failed)"


# Stands in for npx. It runs under this interpreter by its absolute path.
STUB_NPX = """#!{interpreter}
import json, sys
with open({arguments!r}, "w") as file:
    json.dump(sys.argv[1:], file)
print({report!r})
sys.exit({status})
"""

# Stands in for forge: runs the real one, then removes every storage layout from the build-info of validate's own
# build (written under out/_validate), as a forge would that asked solc for layouts and wrote none. Other builds keep
# theirs.
STUB_FORGE = """#!{interpreter}
import glob, json, subprocess, sys
arguments = sys.argv[1:]
status = subprocess.run([{forge!r}, *arguments]).returncode
if "--build-info-path" in arguments:
    folder = arguments[arguments.index("--build-info-path") + 1]
    if folder.startswith("out/_validate"):
        for path in glob.glob(folder + "/*.json"):
            with open(path) as file:
                build_info = json.load(file)
            for contracts in build_info.get("output", {{}}).get("contracts", {{}}).values():
                for contract in contracts.values():
                    contract.pop("storageLayout", None)
            with open(path, "w") as file:
                json.dump(build_info, file)
sys.exit(status)
"""

PLAIN_CONTRACT = """// SPDX-License-Identifier: MIT
pragma solidity 0.8.30;

contract Plain {
    function answer() external pure returns (uint256) {
        return 42;
    }
}
"""


def _stub(folder: Path, name: str, text: str) -> None:
    folder.mkdir(exist_ok=True)
    path = folder / name
    path.write_text(text)
    path.chmod(0o755)


def _project(tmp_path: Path, files: dict[str, str] | None = None) -> Path:
    """`tmp_path/project`, a project with one plain contract and `files` (project-relative path to text, written after
    the project's own)."""
    project = tmp_path / "project"
    (project / "src").mkdir(parents=True)
    (project / "script").mkdir()
    (project / "foundry.toml").write_text("[profile.default]\n")
    (project / "src" / "Plain.sol").write_text(PLAIN_CONTRACT)
    for name, text in (files or {}).items():
        path = project / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return project


def _validate(
    tmp_path: Path,
    stub: Path,
    files: dict[str, str] | None = None,
    report: str = NO_UPGRADEABLE_CONTRACTS,
    status: int = 0,
    arguments: tuple[str, ...] = (),
) -> subprocess.CompletedProcess:
    """Run validate with `arguments` in `_project(tmp_path, files)`, with `stub` first on PATH. The stub npx prints
    `report`, exits with `status`, and records its arguments in `tmp_path/npx-arguments.json`."""
    project = _project(tmp_path, files)
    _stub(
        stub,
        "npx",
        STUB_NPX.format(
            interpreter=sys.executable,
            arguments=str(tmp_path / "npx-arguments.json"),
            report=report,
            status=status,
        ),
    )
    return subprocess.run(
        [str(BAO_BASE / "run"), "validate", *arguments],
        cwd=project,
        env={
            **os.environ,
            "PATH": f"{stub}{os.pathsep}{os.environ['PATH']}",
            "COLUMNS": "1000",
            # validate's own lines are logged at the default verbosity; a quiet run of the suite exports a lower one
            "BAO_BASE_VERBOSITY": "0",
        },
        capture_output=True,
        text=True,
    )


def _solidity(body: str) -> str:
    """A Solidity file: the licence and the pinned pragma every test file opens with, then `body`."""
    return f"// SPDX-License-Identifier: MIT\npragma solidity 0.8.30;\n\n{body}"


def test_validate_passes_in_a_project_that_uses_bao_base(tmp_path):
    # validate typed in another project finds the files it runs from bao-base, and passes a project with nothing wrong
    result = _validate(tmp_path, tmp_path / "stub")

    assert result.returncode == 0, result.stdout + result.stderr


def test_validate_refuses_a_build_that_holds_no_storage_layouts(tmp_path):
    # forge leaves an empty layout out, so a build with none would make every contract look free of root variables
    stub = tmp_path / "stub"
    _stub(stub, "forge", STUB_FORGE.format(interpreter=sys.executable, forge=shutil.which("forge")))

    result = _validate(tmp_path, stub)

    assert result.returncode == 1, result.stdout + result.stderr
    assert "KnownRootVariablesCanary.sol:KnownRootVariablesCanary" in result.stderr, result.stdout + result.stderr


def test_forge_is_named_before_the_build(tmp_path, recording_stub):
    # A line naming forge and the version its --version prints comes just before the command validate hands forge. The
    # stub forge's build fails, so validate stops there.
    forge = recording_stub("forge", exit_code=1, version="forge Version: 1.10.1")

    result = _validate(tmp_path, forge.folder)

    lines = result.stderr.splitlines()
    started = next(index for index, line in enumerate(lines) if line.startswith("INFO  + forge build "))
    assert lines[started - 1] == "INFO  forge 1.10.1", result.stderr


def test_validate_refuses_a_script_that_imports_from_a_test_folder(tmp_path, see):
    # imports run one way: validate fails a project whose script/ imports from its test/ folder, naming the import
    files = {
        "foundry.toml": '[profile.default]\nremappings = ["@project-test/=test/"]\n',
        "test/Helper.sol": _solidity("contract Helper {}\n"),
        "script/Uses.sol": _solidity(
            'import {Helper} from "@project-test/Helper.sol";\n\ncontract Uses is Helper {}\n'
        ),
    }

    result = _validate(tmp_path, tmp_path / "stub", files)

    lines = result.stdout.splitlines()
    assert result.returncode == 1, result.stdout + result.stderr
    assert "✗ src/ and script/ import nothing from a test/ folder" in lines, result.stdout + result.stderr
    assert (
        '    * script/Uses.sol:4: imports "@project-test/Helper.sol", which is test/Helper.sol, in a test/ folder'
        + see(tmp_path / "project", "import-direction")
        in lines
    ), result.stdout + result.stderr


def test_validate_refuses_a_reinitializer_with_no_access_check(tmp_path, see):
    # a reinitializer runs once, for whoever calls it first: validate fails one with no access check, naming it
    files = {
        "src/Reinitializable.sol": _solidity(
            "contract Reinitializable {\n"
            "    modifier reinitializer(uint64 version) {\n"
            "        require(version > 1);\n"
            "        _;\n"
            "    }\n"
            "\n"
            "    function initializeAgain() external reinitializer(2) {}\n"
            "}\n"
        ),
    }

    result = _validate(tmp_path, tmp_path / "stub", files)

    lines = result.stdout.splitlines()
    assert result.returncode == 1, result.stdout + result.stderr
    assert "✗ every reinitializer in src/ carries an access check" in lines, result.stdout + result.stderr
    assert (
        "    * src/Reinitializable.sol:10: initializeAgain is a reinitializer with no access check"
        + see(tmp_path / "project", "reinitializer-access")
        in lines
    ), result.stdout + result.stderr


def test_validate_refuses_two_roles_on_one_bit(tmp_path, see):
    # granting one role grants every role on its bit: validate fails a contract in src/ whose roles share one, naming
    # the roles and the bit
    files = {
        "src/Shared.sol": _solidity(
            "contract Shared {\n"
            "    uint256 public constant FIRST_ROLE = 1 << 0;\n"
            "    uint256 public constant SECOND_ROLE = 1 << 0;\n"
            "}\n"
        ),
    }

    result = _validate(tmp_path, tmp_path / "stub", files)

    lines = result.stdout.splitlines()
    assert result.returncode == 1, result.stdout + result.stderr
    assert "✗ no two roles in a contract in src/ share a bit, and each keeps its bit in later versions" in lines, (
        result.stdout + result.stderr
    )
    assert (
        "    * src/Shared.sol:4: Shared: FIRST_ROLE and SECOND_ROLE share bit 0"
        + see(tmp_path / "project", "role-bits")
        in lines
    ), result.stdout + result.stderr


# A script that asks a contract through ERC165Checker. The check knows OpenZeppelin's library by its name, which the
# project's stand-in carries: the project has no OpenZeppelin library.
SCRIPT_ASKS_THROUGH_ERC165_CHECKER = {
    "foundry.toml": '[profile.default]\nremappings = ["@project-script/=script/"]\n',
    "script/ERC165Checker.sol": _solidity(
        "library ERC165Checker {\n"
        "    function supportsInterface(address, bytes4) internal pure returns (bool) {\n"
        "        return false;\n"
        "    }\n"
        "}\n"
    ),
    "script/Asker.sol": _solidity(
        'import {ERC165Checker} from "@project-script/ERC165Checker.sol";\n\n'
        "contract Asker {\n"
        "    function asks(address target) external pure returns (bool) {\n"
        "        return ERC165Checker.supportsInterface(target, 0x01ffc9a7);\n"
        "    }\n"
        "}\n"
    ),
}


def test_validate_refuses_a_script_that_asks_through_erc165_checker(tmp_path, see):
    # ERC165Checker answers false for a call that fails, and a script's guard decides a batch on the answer: validate
    # fails a script that asks through it, naming it
    result = _validate(tmp_path, tmp_path / "stub", SCRIPT_ASKS_THROUGH_ERC165_CHECKER)

    lines = result.stdout.splitlines()
    assert result.returncode == 1, result.stdout + result.stderr
    assert (
        "    * script/Asker.sol:8: Asker: asks through ERC165Checker, which answers false for a call that fails"
        + see(tmp_path / "project", "supports-interface")
        in lines
    ), result.stdout + result.stderr


# A caller that asks for IAsked by its id, and a contract that inherits IAsked and answers false for it. validate reads
# the answer by running the contract's code in a forge test, which reads the code from a file in the project's folder.
SILENT_ON_AN_INTERFACE_ASKED_FOR = {
    "foundry.toml": '[profile.default]\nremappings = ["@project/=src/"]\nfs_permissions = [{ access = "read", path = "./" }]\n',
    "src/IAsked.sol": _solidity(
        "interface IAsked {\n"
        "    function asked() external view returns (uint256);\n"
        "}\n\n"
        "interface IErc165 {\n"
        "    function supportsInterface(bytes4 interfaceId) external view returns (bool);\n"
        "}\n"
    ),
    "src/Asker.sol": _solidity(
        'import {IAsked, IErc165} from "@project/IAsked.sol";\n\n'
        "contract Asker {\n"
        "    function asks(address target) external view returns (bool) {\n"
        "        return IErc165(target).supportsInterface(type(IAsked).interfaceId);\n"
        "    }\n"
        "}\n"
    ),
    "src/Silent.sol": _solidity(
        'import {IAsked, IErc165} from "@project/IAsked.sol";\n\n'
        "contract Silent is IAsked, IErc165 {\n"
        "    function asked() external pure returns (uint256) {\n"
        "        return 1;\n"
        "    }\n\n"
        "    function supportsInterface(bytes4 interfaceId) external pure returns (bool) {\n"
        "        return interfaceId == type(IErc165).interfaceId;\n"
        "    }\n"
        "}\n"
    ),
}


def test_validate_refuses_a_contract_that_answers_false_for_an_interface_a_caller_asks_for(tmp_path, see):
    # a caller that asks a contract for an interface by its id refuses one that has it and answers false: validate
    # fails the contract, naming the caller
    result = _validate(tmp_path, tmp_path / "stub", SILENT_ON_AN_INTERFACE_ASKED_FOR)

    lines = result.stdout.splitlines()
    assert result.returncode == 1, result.stdout + result.stderr
    assert "✗ each contract in src/ answers supportsInterface truly for each interface a caller asks for by its id" in (
        lines
    ), result.stdout + result.stderr
    assert (
        "    * src/Silent.sol:6: Silent: answers false for IAsked, which it inherits, asked for by its id in "
        "src/Asker.sol:Asker" + see(tmp_path / "project", "supports-interface")
    ) in lines, result.stdout + result.stderr


def test_validate_passes_its_arguments_to_upgrades_core(tmp_path):
    # npx runs upgrades-core with npm's progress spinner off, so only upgrades-core prints to the report; upgrades-core
    # reads validate's own build, with lib/ and test/ excluded, then whatever the caller gave validate
    result = _validate(tmp_path, tmp_path / "stub", arguments=("--contract", "Plain"))

    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads((tmp_path / "npx-arguments.json").read_text()) == [
        "--no-progress",
        "@openzeppelin/upgrades-core",
        "validate",
        "out/_validate/build-info",
        "--exclude",
        "lib/**",
        "--exclude",
        "test/**",
        "--contract",
        "Plain",
    ]


def test_validate_reports_a_failing_upgrades_core_with_the_checks_after_it(tmp_path, see):
    # upgrades-core is one check of the report: it fails there, naming its kept report, and the checks after it run
    result = _validate(tmp_path, tmp_path / "stub", status=1)

    lines = result.stdout.splitlines()
    assert result.returncode == 1, result.stdout + result.stderr
    assert "✗ OpenZeppelin upgrades-core validates each upgradeable contract" in lines, result.stdout + result.stderr
    assert (
        "    * upgrades-core exited 1; its report is out/_validate/oz-validate.txt"
        + see(tmp_path / "project", "upgrades-core")
        in lines
    ), result.stdout
    assert "✓ no import is relative" in lines, result.stdout + result.stderr


def test_upgrades_core_writes_to_a_terminal_when_validate_writes_to_one(tmp_path, recording_stub, terminal):
    # so it prints its colours as it does run on its own; the report kept is what it printed
    npx = recording_stub("npx", stdout=NO_UPGRADEABLE_CONTRACTS, reports_its_terminal=True)
    project = _project(tmp_path)

    status, received = terminal.run(
        [str(BAO_BASE / "run"), "validate"], project, {**npx.environ, "BAO_BASE_VERBOSITY": "0"}
    )

    assert status == 0, received
    report = (project / "out" / "_validate" / "oz-validate.txt").read_text()
    assert "stdout is a terminal: True" in report, report
    assert "stderr is a terminal: True" in report, report


def test_the_report_holds_upgrades_cores_output_as_text(tmp_path):
    # upgrades-core colours its marks when it writes to a terminal: the report kept holds the text, whose contract lines
    # upgrade-references reads
    passing = _report_passing("src/Plain.sol:Plain")

    result = _validate(tmp_path, tmp_path / "stub", report=passing.replace("✔", "\x1b[32m✔\x1b[39m"))

    assert result.returncode == 0, result.stdout + result.stderr
    assert (tmp_path / "project" / "out" / "_validate" / "oz-validate.txt").read_text() == passing + "\n"


def test_validate_reports_every_failing_check_in_one_run(tmp_path):
    # every check after the build runs, so one run names every problem: here a misnamed file and a bare import
    files = {
        "src/Misnamed.sol": _solidity("contract Other {}\n"),
        "script/Uses.sol": _solidity('import {Plain} from "src/Plain.sol";\n\ncontract Uses is Plain {}\n'),
    }

    result = _validate(tmp_path, tmp_path / "stub", files)

    lines = result.stdout.splitlines()
    assert result.returncode == 1, result.stdout + result.stderr
    assert "✗ each file in src/ is named after the first contract or library it declares" in lines, result.stdout
    assert "✗ no import names a path under src/, test/ or script/ bare" in lines, result.stdout
    assert re.search(r"^      2 of \d+ checks failed$", result.stderr, re.MULTILINE), result.stderr


def test_validate_names_a_root_variable_at_its_declaration(tmp_path, see):
    # a production implementation keeps its storage in namespaces: a contract in src/ that upgrades-core reports, with
    # a variable at the root, fails, named at the variable's declaration
    files = {"src/Rooted.sol": _solidity("contract Rooted {\n    uint256 public total;\n}\n")}

    result = _validate(tmp_path, tmp_path / "stub", files, report=_report_passing("src/Rooted.sol:Rooted"))

    lines = result.stdout.splitlines()
    assert result.returncode == 1, result.stdout + result.stderr
    assert (
        "    * src/Rooted.sol:5: total is a root variable of Rooted: slot 0, offset 0"
        + see(tmp_path / "project", "root-storage")
        in lines
    ), result.stdout + result.stderr


def test_validate_names_a_constructor_write_at_the_constructor(tmp_path, see):
    # a proxy never runs its implementation's constructor: a contract in src/ that inherits nothing may write nothing
    # there, and fails, named at its constructor
    files = {
        "src/Writes.sol": _solidity(
            "contract Writes {\n"
            "    constructor() {\n"
            "        assembly {\n"
            "            sstore(0x1234, 1)\n"
            "        }\n"
            "    }\n"
            "}\n"
        ),
    }

    result = _validate(tmp_path, tmp_path / "stub", files, report=_report_passing("src/Writes.sol:Writes"))

    assert result.returncode == 1, result.stdout + result.stderr
    assert (
        "    * src/Writes.sol:5: the constructor of Writes performs 1 SSTORE(s); a contract that does not inherit "
        "Initializable writes no storage"
        + see(tmp_path / "project", "constructor-writes")
        in result.stdout.splitlines()
    ), result.stdout + result.stderr


def test_validate_names_a_misnamed_file_at_its_contract_line(tmp_path, see):
    # a file in src/ is named after the first contract or library it declares, and one that is not fails, named at
    # that declaration
    files = {"src/Misnamed.sol": _solidity("contract Other {}\n")}

    result = _validate(tmp_path, tmp_path / "stub", files)

    assert result.returncode == 1, result.stdout + result.stderr
    assert (
        "    * src/Misnamed.sol:4: filename 'Misnamed' does not match 'Other'" + see(tmp_path / "project", "naming")
        in result.stdout.splitlines()
    ), result.stdout + result.stderr


def test_validate_refuses_a_bare_import(tmp_path, see):
    # a bare src/ path gives a type a second identity when another repository compiles the file
    files = {"script/Uses.sol": _solidity('import {Plain} from "src/Plain.sol";\n\ncontract Uses is Plain {}\n')}

    result = _validate(tmp_path, tmp_path / "stub", files)

    assert result.returncode == 1, result.stdout + result.stderr
    assert (
        '    * script/Uses.sol:4: import {Plain} from "src/Plain.sol";' + see(tmp_path / "project", "bare-imports")
        in result.stdout.splitlines()
    ), result.stdout + result.stderr


def test_validate_refuses_a_relative_import(tmp_path, see):
    # an import names its file through a remapped prefix, never relative to the importing file
    files = {"script/Uses.sol": _solidity('import {Plain} from "../src/Plain.sol";\n\ncontract Uses is Plain {}\n')}

    result = _validate(tmp_path, tmp_path / "stub", files)

    lines = result.stdout.splitlines()
    assert result.returncode == 1, result.stdout + result.stderr
    assert "✗ no import is relative" in lines, result.stdout + result.stderr
    assert (
        '    * script/Uses.sol:4: import {Plain} from "../src/Plain.sol";'
        + see(tmp_path / "project", "relative-imports")
        in lines
    ), result.stdout + result.stderr


def test_validate_refuses_vm_setenv_in_a_test(tmp_path, see):
    # vm.setEnv changes the variable for every test running at the time
    files = {
        "test/SetsAVariable.t.sol": _solidity(
            'contract SetsAVariable {\n    function setUp() public {\n        vm.setEnv("NAME", "value");\n    }\n}\n'
        ),
    }

    result = _validate(tmp_path, tmp_path / "stub", files)

    lines = result.stdout.splitlines()
    assert result.returncode == 1, result.stdout + result.stderr
    assert "✗ no test calls vm.setEnv" in lines, result.stdout + result.stderr
    assert (
        '    * test/SetsAVariable.t.sol:6: vm.setEnv("NAME", "value");' + see(tmp_path / "project", "test-setenv")
        in lines
    ), result.stdout + result.stderr


def test_validate_exempts_a_problem_by_a_directive(tmp_path):
    # a directive on the line before a problem's takes that line out of the check it names, which then passes
    files = {
        "src/Misnamed.sol": _solidity(
            "// bao-validate-disable-next-line naming the file keeps the name it was deployed from\ncontract Other {}\n"
        )
    }

    result = _validate(tmp_path, tmp_path / "stub", files)

    lines = result.stdout.splitlines()
    assert result.returncode == 0, result.stdout + result.stderr
    assert "✓ each file in src/ is named after the first contract or library it declares" in lines, result.stdout
    assert "✓ each bao-validate directive can be read, and exempts a problem of each check it names" in lines


def test_validate_reports_a_directive_that_exempts_nothing(tmp_path, see):
    # a directive with no problem to exempt would hide the next problem written on its line: validate fails it, named
    # at the directive
    files = {
        "src/Named.sol": _solidity(
            "// bao-validate-disable-next-line naming the file keeps the name it was deployed from\ncontract Named {}\n"
        )
    }

    result = _validate(tmp_path, tmp_path / "stub", files)

    lines = result.stdout.splitlines()
    assert result.returncode == 1, result.stdout + result.stderr
    assert "✗ each bao-validate directive can be read, and exempts a problem of each check it names" in lines
    assert (
        "    * src/Named.sol:4: the directive exempts no problem of naming on line 5"
        + see(tmp_path / "project", "validate-directives")
        in lines
    ), result.stdout + result.stderr


def test_validate_refuses_a_validate_ignore_file(tmp_path):
    # directives in the source exempt a line: an ignore file left in a project stops validate before the build, named,
    # so its exemptions do not end without a word
    files = {".validate-ignore": "naming src/Plain.sol\n"}

    result = _validate(tmp_path, tmp_path / "stub", files)

    assert result.returncode == 1, result.stdout + result.stderr
    assert ".validate-ignore is not read: write each of its entries as a directive" in result.stderr, result.stderr
    assert not (tmp_path / "project" / "out" / "_validate").exists()
