"""Tests for bao-reinitializer-access: a reinitializer carries an access check. Each function in `src/` with the
`reinitializer` modifier has a modifier whose name starts with `only`, other than the three of OpenZeppelin's that do
not check the caller.

`violations` is asserted as a value, on repositories built in a temporary folder. The command is run in one.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from bao_base.reinitializer_access import NOT_A_CALLER_CHECK, Violation, violations

REINITIALIZER_ACCESS = Path(sys.executable).parent / "bao-reinitializer-access"


def source(*lines: str) -> str:
    """A Solidity file whose line 5 is the first of `lines`, inside a contract."""
    return "\n".join(
        ["// SPDX-License-Identifier: MIT", "pragma solidity 0.8.30;", "", "contract C {", *lines, "}", ""]
    )


def repository(root: Path, files: dict[str, str]) -> Path:
    """`root`, holding each of `files` (repository-relative path to text)."""
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


# ── a reinitializer with an access check passes ─────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "access_check", ["onlyOwner", "onlyRoles(MARKET_ROLE)", "onlyOwnerOrRoles(MARKET_ROLE)", "onlySweeper"]
)
def test_a_reinitializer_with_an_access_check_passes(tmp_path, access_check):
    # a modifier whose name starts with `only` checks the caller, with its arguments or with none, before or after
    root = repository(
        tmp_path,
        {
            "src/Token.sol": source(
                f"    function initializeMarkets(address[] calldata minters) external reinitializer(2) {access_check} {{}}",
                f"    function initializeFees() external {access_check} reinitializer(3) {{}}",
            ),
        },
    )

    assert violations(root) == []


# ── a reinitializer with no access check is named ───────────────────────────────────────────────────


def test_a_reinitializer_with_no_access_check_is_named(tmp_path):
    # the file, the line of its `function` and its name
    root = repository(
        tmp_path,
        {"src/minter/Token.sol": source("", "    function initializeMarkets() external reinitializer(2) {}")},
    )

    assert violations(root) == [Violation("src/minter/Token.sol", 6, "initializeMarkets")]


@pytest.mark.parametrize("modifier", NOT_A_CALLER_CHECK)
def test_a_modifier_that_does_not_check_the_caller_is_no_access_check(tmp_path, modifier):
    # OpenZeppelin's onlyProxy, onlyDelegated and onlyInitializing start with `only` and let any caller through
    root = repository(
        tmp_path,
        {"src/Token.sol": source(f"    function initializeMarkets() external reinitializer(2) {modifier} {{}}")},
    )

    assert violations(root) == [Violation("src/Token.sol", 5, "initializeMarkets")]


def test_a_header_over_several_lines_is_read(tmp_path):
    # the modifiers are read from the whole header: one with its check on a later line passes, one with none is
    # named at the line of its `function`
    root = repository(
        tmp_path,
        {
            "src/Token.sol": source(
                "    function initializeMarkets(",
                "        address[] calldata minters",
                "    )",
                "        external",
                "        reinitializer(2)",
                "        onlyOwner",
                "    {}",
                "    function initializeFees(",
                "        uint256 feeRatio",
                "    )",
                "        external",
                "        reinitializer(3)",
                "    {}",
            ),
        },
    )

    assert violations(root) == [Violation("src/Token.sol", 12, "initializeFees")]


def test_each_reinitializer_without_an_access_check_is_named_in_order(tmp_path):
    # none in a repository with no src/, one in a file, and several across files, by file and then by line
    assert violations(repository(tmp_path / "empty", {"script/Deploy.s.sol": source()})) == []

    root = repository(
        tmp_path / "several",
        {
            "src/B.sol": source("    function second() external reinitializer(2) {}"),
            "src/A.sol": source(
                "    function first() external reinitializer(2) {}",
                "    function checked() external reinitializer(3) onlyOwner {}",
                "    function third() public reinitializer(4) {}",
            ),
        },
    )

    assert violations(root) == [
        Violation("src/A.sol", 5, "first"),
        Violation("src/A.sol", 7, "third"),
        Violation("src/B.sol", 5, "second"),
    ]


# ── what is not a reinitializer, and what is not read ───────────────────────────────────────────────


def test_an_initializer_is_not_read(tmp_path):
    # a deploy runs the initializer in the transaction that creates the proxy, so it needs no access check
    root = repository(
        tmp_path,
        {"src/Token.sol": source("    function initialize(address owner_) external initializer {}")},
    )

    assert violations(root) == []


def test_a_reinitializer_in_a_comment_or_a_body_is_not_read(tmp_path):
    # the word in a line comment, in a block comment or in a function's body is not a modifier of a header
    root = repository(
        tmp_path,
        {
            "src/Token.sol": source(
                "    // function initializeMarkets() external reinitializer(2) {}",
                "    /* function initializeFees() external reinitializer(3) {} */",
                "    function version() external view returns (uint64) {",
                "        return reinitializer(2);",
                "    }",
                "    function declared() external; // reinitializer(4)",
            ),
        },
    )

    assert violations(root) == []


def test_only_src_is_read(tmp_path):
    # script/, test/ and deprecated/ hold nothing that is deployed behind a proxy users call
    unchecked = source("    function initializeMarkets() external reinitializer(2) {}")
    root = repository(
        tmp_path,
        {
            "script/Deploy.s.sol": unchecked,
            "test/Token.t.sol": unchecked,
            "deprecated/src/Token.sol": unchecked,
        },
    )

    assert violations(root) == []


# ── the command ─────────────────────────────────────────────────────────────────────────────────────


def run_command(tmp_path: Path, files: dict[str, str]) -> subprocess.CompletedProcess:
    """Run reinitializer-access in a repository holding `files`. Its report is read as wide as its lines run, so
    none is wrapped."""
    root = repository(tmp_path / "repository", files)
    return subprocess.run(
        [str(REINITIALIZER_ACCESS)], cwd=root, env={**os.environ, "COLUMNS": "1000"}, capture_output=True, text=True
    )


def test_the_command_fails_naming_each_reinitializer_without_an_access_check(tmp_path, see):
    # the command reads the repository it is run in, names each reinitializer with no access check and fails
    result = run_command(
        tmp_path,
        {
            "src/Token.sol": source(
                "    function initializeMarkets() external reinitializer(2) onlyOwner {}",
                "    function initializeFees() external reinitializer(3) {}",
            ),
        },
    )

    lines = result.stdout.splitlines()
    assert result.returncode == 1, result.stdout + result.stderr
    assert "✗ every reinitializer in src/ carries an access check" in lines, result.stdout + result.stderr
    assert (
        "    * src/Token.sol:6: initializeFees is a reinitializer with no access check"
        + see(tmp_path / "repository", "reinitializer-access")
        in lines
    ), result.stdout + result.stderr


def test_the_command_passes_a_repository_whose_reinitializers_are_all_checked(tmp_path):
    # the command passes a repository whose every reinitializer has an access check, and whose directives it judges
    result = run_command(
        tmp_path,
        {"src/Token.sol": source("    function initializeMarkets() external reinitializer(2) onlyOwner {}")},
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.splitlines() == [
        "✓ every reinitializer in src/ carries an access check",
        "✓ each bao-validate directive can be read, and exempts a problem of each check it names",
    ], result.stdout


def test_the_command_reads_directives(tmp_path):
    # run alone, the check takes a line a directive exempts out of its problems, as validate does
    result = run_command(
        tmp_path,
        {
            "src/Token.sol": source(
                "    // bao-validate-disable-next-line reinitializer-access the upgrade calls it in its own transaction",
                "    function initializeFees() external reinitializer(3) {}",
            ),
        },
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert "✓ every reinitializer in src/ carries an access check" in result.stdout.splitlines(), result.stdout
