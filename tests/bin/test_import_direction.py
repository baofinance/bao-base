"""Tests for bao-import-direction: imports run one way. `test/` imports `script/` and `src/`, and `script/` imports
`src/`. Nothing in `src/` or `script/` imports from a `test/` folder, its own repository's or another's.

`violations` and `parse_remappings` are asserted as values, on repositories built in a temporary folder. The command
runs against a stub `forge` on PATH, which prints the remappings `forge remappings` would.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from bao_base import log
from bao_base.import_direction import Remapping, Violation, parse_remappings, violations

IMPORT_DIRECTION = Path(sys.executable).parent / "bao-import-direction"

# The remappings of a project whose dependency, in lib/dependency, has a test/ folder of its own.
REMAPPINGS = [
    Remapping("forge-std/", "lib/forge-std/src/"),
    Remapping("@project/", "src/"),
    Remapping("@project-script/", "script/"),
    Remapping("@project-test/", "test/"),
    Remapping("@dependency/", "lib/dependency/src/"),
    Remapping("@dependency-test/", "lib/dependency/test/"),
]

# What `forge remappings` prints for REMAPPINGS: one `prefix=target` a line.
FORGE_REMAPPINGS = "".join(f"{remapping.prefix}={remapping.target}\n" for remapping in REMAPPINGS)

# Stands in for forge. It answers `forge remappings` and refuses every other command.
STUB_FORGE = """#!{interpreter}
import sys
if sys.argv[1:] != ["remappings"]:
    sys.exit("stub forge: answers only `forge remappings`, given: " + " ".join(sys.argv[1:]))
sys.stdout.write({remappings!r})
"""


def source(*lines: str) -> str:
    """A Solidity file whose line 4 is the first of `lines`."""
    return "\n".join(
        ["// SPDX-License-Identifier: MIT", "pragma solidity 0.8.30;", "", *lines, "", "contract C {}", ""]
    )


def repository(root: Path, files: dict[str, str]) -> Path:
    """`root`, holding each of `files` (repository-relative path to text)."""
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


# ── imports that run the right way pass ─────────────────────────────────────────────────────────────


def test_src_and_script_importing_src_script_and_libraries_pass(tmp_path):
    # src/ imports src/ and a dependency's src/; script/ imports src/, script/ and forge-std: none is a test/ folder
    root = repository(
        tmp_path,
        {
            "src/Token.sol": source(
                'import {Base} from "@project/Base.sol";', 'import {Lib} from "@dependency/Lib.sol";'
            ),
            "script/Deploy.s.sol": source(
                'import {Token} from "@project/Token.sol";',
                'import {Builder} from "@project-script/Builder.sol";',
                'import {Script} from "forge-std/Script.sol";',
            ),
        },
    )

    assert violations(root, REMAPPINGS) == []


def test_a_check_in_script_verify_importing_forge_std_test_and_script_passes(tmp_path):
    # a check takes forge-std's Test as its base: forge-std keeps it in src/, which is not a test/ folder
    root = repository(
        tmp_path,
        {
            "script/verify/batch/Batch.t.sol": source(
                'import {Test} from "forge-std/Test.sol";',
                'import {Builder} from "@project-script/Builder.sol";',
            ),
        },
    )

    assert violations(root, REMAPPINGS) == []


def test_test_files_are_not_read(tmp_path):
    # test/ imports script/, src/ and test/ as it needs: the rule governs only what src/ and script/ import
    root = repository(
        tmp_path,
        {
            "test/Token.t.sol": source(
                'import {Token} from "@project/Token.sol";',
                'import {Builder} from "@project-script/Builder.sol";',
                'import {Helper} from "@project-test/Helper.sol";',
            ),
        },
    )

    assert violations(root, REMAPPINGS) == []


def test_deprecated_is_not_read(tmp_path):
    # deprecated/ keeps parked files under their original path, and forge builds none of them
    root = repository(
        tmp_path, {"deprecated/script/Old.s.sol": source('import {Helper} from "@project-test/Helper.sol";')}
    )

    assert violations(root, REMAPPINGS) == []


def test_a_commented_out_import_is_not_read(tmp_path):
    # an import in a line comment or a block comment, or a test/ path in a comment after an import, is not an import
    root = repository(
        tmp_path,
        {
            "script/Deploy.s.sol": source(
                '// import {A} from "@project-test/A.sol";',
                "/*",
                'import {B} from "@project-test/B.sol";',
                "*/",
                'import {C} from "@project/C.sol"; // as "@project-test/D.sol" did',
            ),
        },
    )

    assert violations(root, REMAPPINGS) == []


# ── an import into a test/ folder is named ──────────────────────────────────────────────────────────


def test_a_script_import_from_its_own_test_folder_is_named(tmp_path):
    # script/ importing its own repository's test/ folder is named by file, line, the import as written, and its path
    root = repository(
        tmp_path,
        {
            "script/Deploy.s.sol": source(
                'import {Token} from "@project/Token.sol";', 'import {Helper} from "@project-test/Helper.sol";'
            ),
        },
    )

    assert violations(root, REMAPPINGS) == [
        Violation("script/Deploy.s.sol", 5, "@project-test/Helper.sol", "test/Helper.sol")
    ]


def test_a_src_import_from_its_own_test_folder_is_named(tmp_path):
    # src/ is held to the same rule as script/
    root = repository(tmp_path, {"src/Token.sol": source('import {Helper} from "@project-test/Helper.sol";')})

    assert violations(root, REMAPPINGS) == [
        Violation("src/Token.sol", 4, "@project-test/Helper.sol", "test/Helper.sol")
    ]


def test_a_script_import_from_another_repositorys_test_folder_is_named(tmp_path):
    # a remapping whose target is a dependency's test/ folder reaches a test/ folder too
    root = repository(tmp_path, {"script/Deploy.s.sol": source('import {Mock} from "@dependency-test/Mock.sol";')})

    assert violations(root, REMAPPINGS) == [
        Violation("script/Deploy.s.sol", 4, "@dependency-test/Mock.sol", "lib/dependency/test/Mock.sol")
    ]


def test_three_imports_in_two_files_are_all_named(tmp_path):
    # every import into a test/ folder is named, two in one file and one in another, src/ before script/
    root = repository(
        tmp_path,
        {
            "script/Deploy.s.sol": source(
                'import {Helper} from "@project-test/Helper.sol";',
                'import {Token} from "@project/Token.sol";',
                'import {Mock} from "@dependency-test/Mock.sol";',
            ),
            "src/Token.sol": source('import {Helper} from "@project-test/Helper.sol";'),
        },
    )

    assert violations(root, REMAPPINGS) == [
        Violation("src/Token.sol", 4, "@project-test/Helper.sol", "test/Helper.sol"),
        Violation("script/Deploy.s.sol", 4, "@project-test/Helper.sol", "test/Helper.sol"),
        Violation("script/Deploy.s.sol", 6, "@dependency-test/Mock.sol", "lib/dependency/test/Mock.sol"),
    ]


def test_an_import_spanning_lines_is_named_at_its_first_line(tmp_path):
    # the formatter splits a long import over several lines: it is named at the line of its `import`
    root = repository(
        tmp_path,
        {"script/Deploy.s.sol": source("import {", "    A,", "    B", '} from "@project-test/AB.sol";')},
    )

    assert violations(root, REMAPPINGS) == [Violation("script/Deploy.s.sol", 4, "@project-test/AB.sol", "test/AB.sol")]


def test_the_longest_matching_prefix_resolves(tmp_path):
    # as the compiler does, the longest prefix an import starts with decides its path, whatever the order of remappings
    remappings = [Remapping("@lib/mocks/", "lib/x/test/mocks/"), Remapping("@lib/", "lib/x/src/")]
    root = repository(
        tmp_path,
        {
            "script/Deploy.s.sol": source(
                'import {Real} from "@lib/Real.sol";', 'import {Mock} from "@lib/mocks/Mock.sol";'
            ),
        },
    )

    assert violations(root, remappings) == [
        Violation("script/Deploy.s.sol", 5, "@lib/mocks/Mock.sol", "lib/x/test/mocks/Mock.sol")
    ]
    assert violations(root, list(reversed(remappings))) == violations(root, remappings)


def test_a_bare_import_is_read_from_the_root(tmp_path):
    # an import no remapping matches is read from the repository's root, as forge reads it
    root = repository(tmp_path, {"script/Deploy.s.sol": source('import {Helper} from "test/Helper.sol";')})

    assert violations(root, REMAPPINGS) == [Violation("script/Deploy.s.sol", 4, "test/Helper.sol", "test/Helper.sol")]


def test_a_relative_import_is_read_from_its_file(tmp_path):
    # an import starting with ./ or ../ is read from the importing file's folder
    root = repository(tmp_path, {"script/deploy/Deploy.s.sol": source('import {Helper} from "../../test/Helper.sol";')})

    assert violations(root, REMAPPINGS) == [
        Violation("script/deploy/Deploy.s.sol", 4, "../../test/Helper.sol", "test/Helper.sol")
    ]


# ── forge's remappings ──────────────────────────────────────────────────────────────────────────────


def test_parse_remappings_reads_forges_output():
    # `forge remappings` prints one `prefix=target` a line
    assert parse_remappings(FORGE_REMAPPINGS) == REMAPPINGS


def test_parse_remappings_refuses_a_context_remapping():
    # a remapping limited to the files under a context is not read: it is refused, naming the line
    with pytest.raises(log.Failure, match="lib/dependency/:@x/=lib/x/src/"):
        parse_remappings("forge-std/=lib/forge-std/src/\nlib/dependency/:@x/=lib/x/src/\n")


# ── the command ─────────────────────────────────────────────────────────────────────────────────────


def run_command(tmp_path: Path, files: dict[str, str]) -> subprocess.CompletedProcess:
    """Run import-direction in a repository holding `files`, with a stub forge first on PATH. Its report is read as
    wide as its lines run, so none is wrapped."""
    stub = tmp_path / "stub"
    stub.mkdir()
    forge = stub / "forge"
    forge.write_text(STUB_FORGE.format(interpreter=sys.executable, remappings=FORGE_REMAPPINGS))
    forge.chmod(0o755)
    root = repository(tmp_path / "repository", files)
    return subprocess.run(
        [str(IMPORT_DIRECTION)],
        cwd=root,
        env={**os.environ, "PATH": f"{stub}{os.pathsep}{os.environ['PATH']}", "COLUMNS": "1000"},
        capture_output=True,
        text=True,
    )


def test_the_command_fails_naming_each_import_into_a_test_folder(tmp_path, see):
    # the command reads the repository it is run in, with forge's remappings, names each import and fails
    result = run_command(
        tmp_path,
        {
            "src/Token.sol": source('import {Base} from "@project/Base.sol";'),
            "script/Deploy.s.sol": source('import {Mock} from "@dependency-test/Mock.sol";'),
        },
    )

    lines = result.stdout.splitlines()
    assert result.returncode == 1, result.stdout + result.stderr
    assert "✗ src/ and script/ import nothing from a test/ folder" in lines, result.stdout + result.stderr
    assert (
        '    * script/Deploy.s.sol:4: imports "@dependency-test/Mock.sol", which is lib/dependency/test/Mock.sol, in '
        "a test/ folder" + see(tmp_path / "repository", "import-direction") in lines
    ), result.stdout + result.stderr


def test_the_command_passes_a_repository_whose_imports_run_one_way(tmp_path):
    # the command passes a repository whose src/ and script/ import nothing from a test/ folder, and whose directives
    # it judges
    result = run_command(
        tmp_path,
        {
            "script/Deploy.s.sol": source('import {Token} from "@project/Token.sol";'),
            "test/Deploy.t.sol": source('import {Helper} from "@project-test/Helper.sol";'),
        },
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.splitlines() == [
        "✓ src/ and script/ import nothing from a test/ folder",
        "✓ each bao-validate directive can be read, and exempts a problem of each check it names",
    ], result.stdout


def test_the_command_reads_directives(tmp_path):
    # run alone, the check takes a line a directive exempts out of its problems, as validate does
    result = run_command(
        tmp_path,
        {
            "script/Deploy.s.sol": source(
                "// bao-validate-disable-next-line import-direction the mock stands in for a contract not deployed",
                'import {Mock} from "@dependency-test/Mock.sol";',
            ),
        },
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert "✓ src/ and script/ import nothing from a test/ folder" in result.stdout.splitlines(), result.stdout
