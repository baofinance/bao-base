"""Tests for doctor — repo-health checks (remapping consistency + submodule-tree health).

The module guards its execution under `if __name__ == "__main__"`, so importing it is
side-effect-free. Pure functions are exercised directly; the git-based checks run against synthetic
repositories built in `tmp_path`, so the tests are isolated and repeatable. Each test names the single
behaviour it verifies.
"""

import json
import os
import pathlib
import re
import shlex
import shutil
import subprocess
import sys
import typing

import pytest
from environment_commands import called, environment_calls, environment_command, node_stand_ins

from bao_base import BAO_BASE, doctor, log
from bao_base.submodule_state import COOKBOOK_LEFT_BEHIND


def _git(repo: pathlib.Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)


def _init_repo(path: pathlib.Path) -> pathlib.Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-q")
    return path


# What a person's clone has and the test repositories lack, given by the environment so that a command runs as
# printed: the file transport, for the local repositories that stand for remotes, and the alias git finds `git dep`
# through, which `yarn setup` writes into a clone that holds the script.
_AS_IN_A_CLONE = {
    "GIT_CONFIG_COUNT": "2",
    "GIT_CONFIG_KEY_0": "protocol.file.allow",
    "GIT_CONFIG_VALUE_0": "always",
    "GIT_CONFIG_KEY_1": "alias.dep",
    "GIT_CONFIG_VALUE_1": f"!{BAO_BASE / 'bin' / 'git-dep'}",
}


def _run_as_typed(where: pathlib.Path, command: str) -> subprocess.CompletedProcess[str]:
    """`command` run as a person types it in `where`. yarn runs a script of a project through bao-base's `run`, and the
    test repositories have no package.json, so `yarn <script>` runs as `run <script>`."""
    if command.startswith("yarn "):
        command = f"{BAO_BASE / 'run'} {command.removeprefix('yarn ')}"
    return subprocess.run(
        command, shell=True, cwd=where, capture_output=True, text=True, env={**os.environ, **_AS_IN_A_CLONE}
    )


# The commit times doctor shows, as git formats them in UTC: a second route to the same text.
_IN_UTC = {**os.environ, "TZ": "UTC"}


def _shown(checkout: pathlib.Path, commit: str) -> str:
    """`commit` as doctor shows it: short, with the time it was committed, in UTC."""
    when = subprocess.run(
        ["git", "-C", str(checkout), "show", "-s", "--format=%cd", "--date=format-local:%Y-%m-%d %H:%M", commit, "--"],
        check=True,
        capture_output=True,
        text=True,
        env=_IN_UTC,
    ).stdout.strip()
    return f"{commit[:10]} ({when} UTC)"


def _shown_log(checkout: pathlib.Path, *selection: str) -> list[str]:
    """The commits `git log <selection>` lists, a line each as doctor shows them."""
    return subprocess.run(
        ["git", "-C", str(checkout), "log", "--format=%h %cd %s", "--date=format-local:%Y-%m-%d %H:%M UTC", *selection],
        check=True,
        capture_output=True,
        text=True,
        env=_IN_UTC,
    ).stdout.splitlines()


# ── strip_context_prefix: foundry's `context:prefix=target` reduces to the bare `prefix=target` ──
def test_strip_context_prefix_removes_foundry_context():
    assert doctor.strip_context_prefix("lib/harbor/:src/=lib/harbor/src/") == "src/=lib/harbor/src/"


def test_strip_context_prefix_passes_through_plain_remapping():
    assert doctor.strip_context_prefix("@bao/=lib/bao-base/src/") == "@bao/=lib/bao-base/src/"


# ── remapping_problems: foundry (context) vs wake (bare) are consistent once context is stripped ──
def test_remapping_problems_consistent_when_only_difference_is_foundry_context():
    foundry = ["lib/harbor/:src/=lib/harbor/src/", "@bao/=lib/bao-base/src/"]
    wake = ["src/=lib/harbor/src/", "@bao/=lib/bao-base/src/"]
    assert doctor.remapping_problems(foundry, wake) == []


def test_remapping_problems_reports_a_real_path_mismatch():
    foundry = ["@bao/=lib/bao-base/src/"]
    wake = ["@bao/=lib/harbor/lib/bao-base/src/"]
    problems = doctor.remapping_problems(foundry, wake)
    assert problems and "The remappings in foundry.toml and wake.toml are different" in problems[0]
    assert "@bao/=lib/bao-base/src/" in problems[0]  # foundry-only side
    assert "@bao/=lib/harbor/lib/bao-base/src/" in problems[0]  # wake-only side


# ── submodule_url_drift: .gitmodules url changed without `git submodule sync` → stale .git/config ──
def test_url_drift_detected_when_gitmodules_url_changes(tmp_path):
    sub = _init_repo(tmp_path / "sub")
    (sub / "a.txt").write_text("a")
    _git(sub, "add", ".")
    _git(sub, "commit", "-qm", "sub")
    host = _init_repo(tmp_path / "host")
    _git(host, "-c", "protocol.file.allow=always", "submodule", "add", str(sub), "lib/sub")
    _git(host, "commit", "-qm", "add sub")
    # change the committed url but do NOT `git submodule sync`, so .git/config stays stale
    _git(host, "config", "-f", ".gitmodules", "submodule.lib/sub.url", "https://example.com/moved.git")
    drift = doctor.submodule_url_drift(host)
    assert any("lib/sub" in display for display, _gm, _gc in drift)
    reported = "\n".join(doctor.submodule_url_drift_problems(host))
    assert (
        "Repair: git submodule sync --recursive (this copies the URLs from .gitmodules to the repository's config)"
        in reported
    ), reported
    # Typed as printed, it leaves nothing to report.
    subprocess.run("git submodule sync --recursive", shell=True, cwd=host, check=True, capture_output=True)
    assert doctor.submodule_url_drift_problems(host) == []


def test_url_drift_inside_a_dependency_is_not_reported(tmp_path):
    # A dependency's own .gitmodules and its nested checkouts are its business; only this repository's
    # submodule urls are this repository's to keep in step.
    host = _nest(tmp_path)
    dependency = host / "lib" / "dep"
    _git(dependency, "config", "-f", ".gitmodules", "submodule.lib/child.url", "https://example.com/moved.git")

    assert doctor.submodule_url_drift(host) == []


# ── remapping_problems (item 6): a wake entry carrying foundry's context syntax names the bare fix ──
def test_remapping_problems_flags_wake_context_syntax():
    foundry = ["lib/harbor/:src/=lib/harbor/src/"]
    wake = ["lib/harbor/:src/=lib/harbor/src/"]  # copied foundry's context form verbatim — Wake can't use it
    problems = doctor.remapping_problems(foundry, wake)
    assert problems
    assert "context remappings" in problems[0]
    assert "Use `src/=lib/harbor/src/` instead" in problems[0]


# ── claude_local_settings_problems: the machine-local settings file must stay out of the repo ──
# `.claude/settings.local.json` is a per-machine override. Committing it publishes one developer's
# permission grants to everyone and makes them a reviewable part of the source, which is how a loose
# rule outlives the session that needed it. Both halves are required: untracking without ignoring
# lets the next `git add .` bring it back, and ignoring an already-tracked file does nothing.
def _write_local_settings(repo: pathlib.Path, allow: list[str], *, tracked: bool = False) -> pathlib.Path:
    claude = repo / ".claude"
    claude.mkdir(parents=True, exist_ok=True)
    path = claude / "settings.local.json"
    path.write_text(json.dumps({"permissions": {"allow": allow, "deny": []}}))
    if tracked:
        _git(repo, "add", "-f", ".claude/settings.local.json")
        _git(repo, "commit", "-qm", "track settings")
    return path


def test_local_settings_clean_when_absent(tmp_path):
    repo = _init_repo(tmp_path / "host")
    assert doctor.claude_local_settings_problems(repo) == []


def test_local_settings_clean_when_present_and_ignored(tmp_path):
    repo = _init_repo(tmp_path / "host")
    _write_local_settings(repo, [])
    (repo / ".gitignore").write_text(".claude/settings.local.json\n")
    assert doctor.claude_local_settings_problems(repo) == []


def test_local_settings_flags_a_tracked_file(tmp_path):
    repo = _init_repo(tmp_path / "host")
    _write_local_settings(repo, [])
    _git(repo, "add", "-f", ".claude/settings.local.json")
    _git(repo, "commit", "-qm", "track it")
    problems = doctor.claude_local_settings_problems(repo)
    assert problems
    assert "git rm --cached" in problems[0]  # the repair must untrack, not just ignore


def test_local_settings_flags_present_but_not_ignored(tmp_path):
    # Only a rule inside the repo counts. A personal ~/.gitignore_global covers the author's machine
    # and nobody else's, so accepting it would report the repo protected while every teammate can
    # still commit the file — the exact route by which one gets committed. This machine HAS such a
    # global rule, so a check trusting `git check-ignore` alone passes here and fails for everyone.
    repo = _init_repo(tmp_path / "host")
    _write_local_settings(repo, [])
    problems = doctor.claude_local_settings_problems(repo)
    assert problems
    assert ".gitignore" in problems[0]


def test_local_settings_flags_a_file_a_negated_rule_unignores(tmp_path):
    # git applies the last rule that matches: a later `!` rule takes the file back out of the ignored set
    repo = _init_repo(tmp_path / "host")
    _write_local_settings(repo, [])
    (repo / ".gitignore").write_text(".claude/settings.local.json\n!.claude/settings.local.json\n")
    problems = doctor.claude_local_settings_problems(repo)
    assert problems
    assert "!.claude/settings.local.json" in problems[0]


# ── received_file_ignore_problems: a rule of the repository ignores the received file beside each approved file ──
def _approved_file(repo: pathlib.Path, name: str, *, tracked: bool = True) -> None:
    path = repo / "script" / "verify" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("names\nstate\nexecution\n")
    if tracked:
        _git(repo, "add", str(path.relative_to(repo)))
        _git(repo, "commit", "-qm", f"approve {name}")


def test_received_files_none_without_an_approved_file(tmp_path):
    repo = _init_repo(tmp_path / "host")
    assert doctor.received_file_ignore_problems(repo) == []


def test_received_files_clean_when_the_repository_ignores_them(tmp_path):
    # an approved file not yet committed counts too: its check's run leaves a received file all the same
    repo = _init_repo(tmp_path / "host")
    (repo / ".gitignore").write_text("*.received.*\n")
    _approved_file(repo, "Check.gold.approved.tsv")
    _approved_file(repo, "Check.silver.approved.tsv", tracked=False)
    assert doctor.received_file_ignore_problems(repo) == []


def test_received_files_flags_each_one_no_rule_ignores(tmp_path):
    repo = _init_repo(tmp_path / "host")
    _approved_file(repo, "Check.gold.approved.tsv")
    _approved_file(repo, "Check.silver.approved.tsv", tracked=False)
    (problem,) = doctor.received_file_ignore_problems(repo)
    assert "script/verify/Check.gold.received.tsv" in problem
    assert "script/verify/Check.silver.received.tsv" in problem
    assert "echo '*.received.*' >> .gitignore" in problem


def test_received_files_flags_one_a_negated_rule_unignores(tmp_path):
    repo = _init_repo(tmp_path / "host")
    (repo / ".gitignore").write_text("*.received.*\n!Check.gold.received.tsv\n")
    _approved_file(repo, "Check.gold.approved.tsv")
    _approved_file(repo, "Check.silver.approved.tsv")
    (problem,) = doctor.received_file_ignore_problems(repo)
    assert "script/verify/Check.gold.received.tsv" in problem
    assert "Check.silver.received.tsv" not in problem


def test_received_files_do_not_count_a_global_rule(tmp_path):
    # a rule outside the repository covers one computer: every other clone can still commit the file
    repo = _init_repo(tmp_path / "host")
    excludes = tmp_path / "global-ignore"
    excludes.write_text("*.received.*\n")
    _git(repo, "config", "core.excludesFile", str(excludes))
    _approved_file(repo, "Check.gold.approved.tsv")
    (problem,) = doctor.received_file_ignore_problems(repo)
    assert "script/verify/Check.gold.received.tsv" in problem


# ── claude_permission_scope_problems: three rule shapes that grant more than this repo's work needs ──
def test_permission_scope_clean_for_repo_scoped_rules(tmp_path):
    repo = _init_repo(tmp_path / "host")
    _write_local_settings(repo, ["Bash(forge build)", "Read(src/**)", "WebSearch"], tracked=True)
    assert doctor.claude_permission_scope_problems(repo) == []


def test_permission_scope_flags_a_path_outside_the_repo(tmp_path):
    repo = _init_repo(tmp_path / "host")
    _write_local_settings(repo, ["Read(//home/someone/github/other-project/**)"], tracked=True)
    problems = doctor.claude_permission_scope_problems(repo)
    assert problems
    assert "other-project" in problems[0]


def test_permission_scope_allows_the_claude_plans_repo(tmp_path):
    # CLAUDE.md *requires* committing to ~/.claude/plans after every plan update, so a rule reaching
    # it is the documented working mode, not an over-grant. Hardcoded rather than left to an ignore
    # file: a check that flags its own instructions gets switched off wholesale. Written with `~`,
    # which is the portable spelling — see the hardcoded-home test below.
    repo = _init_repo(tmp_path / "host")
    _write_local_settings(repo, ["Read(~/.claude/plans/**)"], tracked=True)
    assert doctor.claude_permission_scope_problems(repo) == []


def test_permission_scope_flags_a_hardcoded_home_path_even_when_the_scope_is_allowed(tmp_path):
    # The plans repo is exempt on SCOPE, but spelling it `/home/<user>/...` still ties the settings
    # file to one machine and one account. Scope and portability are independent defects, so the
    # exemption for the first must not suppress the second.
    repo = _init_repo(tmp_path / "host")
    _write_local_settings(repo, [f"Read(/{pathlib.Path.home()}/.claude/plans/**)"], tracked=True)
    problems = doctor.claude_permission_scope_problems(repo)
    assert problems
    assert "~" in problems[0]
    assert "outside this repository" not in problems[0]  # scope is fine; only the spelling is not


def test_permission_scope_reports_every_reason_a_rule_fails(tmp_path):
    # A rule can fail on more than one count, and reporting only the first sends the reader round the
    # loop again after they fix it.
    repo = _init_repo(tmp_path / "host")
    _write_local_settings(repo, [f"Read(/{pathlib.Path.home()}/github/elsewhere/**)"], tracked=True)
    problems = doctor.claude_permission_scope_problems(repo)
    assert problems
    assert "outside this repository" in problems[0]  # reason 1: scope
    assert "~" in problems[0]  # reason 2: machine-specific spelling


def test_permission_scope_flags_an_arbitrary_command_suffix(tmp_path):
    # `Bash(cd <repo> *)` matches `cd <repo> && rm -rf ~` — a trailing ` *` is a shell-continuation
    # hole, not an argument wildcard.
    repo = _init_repo(tmp_path / "host")
    _write_local_settings(repo, [f"Bash(cd {repo} *)"], tracked=True)
    problems = doctor.claude_permission_scope_problems(repo)
    assert problems
    assert any("&&" in p for p in problems)  # the message must explain WHY a trailing * is unsafe


def test_permission_scope_flags_a_wildcard_on_a_state_changing_command(tmp_path):
    repo = _init_repo(tmp_path / "host")
    _write_local_settings(repo, ["Bash(chmod:*)"], tracked=True)
    problems = doctor.claude_permission_scope_problems(repo)
    assert problems
    assert "chmod" in problems[0]


def test_permission_scope_names_the_line_of_a_settings_file_it_cannot_parse(tmp_path):
    # Its rules cannot be read, so the finding is where the parser stopped, as `<file>:<line>`, which VS Code opens.
    repo = _init_repo(tmp_path / "host")
    _write_local_settings(repo, [], tracked=True).write_text('{\n  "permissions" {}\n}\n')
    assert doctor.claude_permission_scope_problems(repo) == [
        '.claude/settings.local.json:2: not valid JSON: Unexpected "{" at column 17'
    ]


# ── tracked_but_ignored_problems: a .gitignore rule has no effect on an already-tracked file ──
def test_tracked_but_ignored_none_when_the_ignored_file_is_untracked(tmp_path):
    # The normal, healthy arrangement: the rule matches a file git never took under management.
    repo = _init_repo(tmp_path / "host")
    (repo / ".gitignore").write_text("*.log\n")
    (repo / "build.log").write_text("noise")
    _git(repo, "add", ".gitignore")
    _git(repo, "commit", "-qm", "ignore logs")
    assert doctor.tracked_but_ignored_problems(repo) == []


def test_tracked_but_ignored_flags_a_file_committed_before_its_ignore_rule(tmp_path):
    # The failure this catches: the file was committed first, so adding the rule later changes nothing
    # — git keeps tracking it and its edits keep landing in commits.
    repo = _init_repo(tmp_path / "host")
    (repo / "settings.local.json").write_text("{}")
    _git(repo, "add", "settings.local.json")
    _git(repo, "commit", "-qm", "add settings")
    (repo / ".gitignore").write_text("settings.local.json\n")
    _git(repo, "add", ".gitignore")
    _git(repo, "commit", "-qm", "ignore settings")

    problems = doctor.tracked_but_ignored_problems(repo)
    assert problems
    p = problems[0]
    assert "settings.local.json" in p
    assert ".gitignore:1" in p  # the rule that matches, so its author can judge which side is wrong
    assert "git rm --cached" in p  # untrack, keeping the working-tree copy


def test_tracked_but_ignored_lists_every_matching_file(tmp_path):
    # A wildcard rule usually catches a whole set; each tracked member must be named individually
    # rather than the report stopping at the first.
    repo = _init_repo(tmp_path / "host")
    for name in ("one.json", "two.json", "three.json"):
        (repo / name).write_text("{}")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "add generated files")
    (repo / ".gitignore").write_text("*.json\n")
    _git(repo, "add", ".gitignore")
    _git(repo, "commit", "-qm", "ignore generated files")

    problems = doctor.tracked_but_ignored_problems(repo)
    assert problems
    p = problems[0]
    assert "one.json" in p and "two.json" in p and "three.json" in p


# ── unused_file_problems: every Solidity file is reached from a test, a script or a tool-built directory ──
#
# Each test builds a small forge project in tmp_path, so the import graph read is the one forge resolves.
_SOLIDITY_HEADER = "// SPDX-License-Identifier: MIT\npragma solidity >=0.8.0;\n"


def _forge_project(root: pathlib.Path, files: dict[str, str]) -> pathlib.Path:
    """A git repo at `root` holding `files` (path -> body), each body given the licence and pragma lines."""
    _init_repo(root)
    for path, body in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(_SOLIDITY_HEADER + body)
    return root


def _used_by_a_test_and_a_script() -> dict[str, str]:
    return {
        "src/A.sol": "contract A {}\n",
        "src/B.sol": "contract B {}\n",
        "test/A.t.sol": 'import {A} from "../src/A.sol";\ncontract ATest {}\n',
        "script/Deploy.s.sol": 'import {B} from "../src/B.sol";\ncontract Deploy {}\n',
    }


def test_unused_files_none_when_every_file_is_reached(tmp_path):
    # files a test or a script imports are in use
    repo = _forge_project(tmp_path / "host", _used_by_a_test_and_a_script())
    assert doctor.unused_file_problems(repo) == []


def test_unused_files_none_in_a_project_with_no_sources(tmp_path):
    # forge compiles nothing and writes no cache, which is not a fault when there is nothing to compile
    repo = _init_repo(tmp_path / "host")
    assert doctor.unused_file_problems(repo) == []


def test_unused_files_lists_an_unimported_mock(tmp_path):
    repo = _forge_project(
        tmp_path / "host", _used_by_a_test_and_a_script() | {"test/mocks/MockC.sol": "contract MockC {}\n"}
    )
    problems = doctor.unused_file_problems(repo)
    assert len(problems) == 1
    assert "test/mocks/MockC.sol" in problems[0]
    assert "src/A.sol" not in problems[0]
    assert "src/B.sol" not in problems[0]


def test_unused_files_lists_a_dead_chain_whole(tmp_path):
    # a file imported only by an unused file is unused too, and is listed in the same run, not the next
    repo = _forge_project(
        tmp_path / "host",
        _used_by_a_test_and_a_script()
        | {
            "test/mocks/MockD.sol": "contract MockD {}\n",
            "test/helpers/Helper.sol": 'import {MockD} from "../mocks/MockD.sol";\ncontract Helper {}\n',
        },
    )
    problems = doctor.unused_file_problems(repo)
    assert len(problems) == 1
    lines = problems[0].splitlines()
    assert any(line.strip() == "test/helpers/Helper.sol" for line in lines)
    assert any("test/mocks/MockD.sol" in line and "used only by test/helpers/Helper.sol" in line for line in lines)


def test_unused_files_reads_an_import_listed_below_the_top_level(tmp_path):
    # forge tree lists a file's imports once, where the file first appears: here B's import of C appears only
    # inside the unused A's tree, and B's own top-level line is a bare "(*)"
    repo = _forge_project(
        tmp_path / "host",
        {
            "src/A.sol": 'import {B} from "./B.sol";\ncontract A {}\n',
            "src/B.sol": 'import {C} from "./C.sol";\ncontract B {}\n',
            "src/C.sol": "contract C {}\n",
            "test/B.t.sol": 'import {B} from "../src/B.sol";\ncontract BTest {}\n',
        },
    )
    problems = doctor.unused_file_problems(repo)
    assert len(problems) == 1
    listed = [line.strip() for line in problems[0].splitlines()[1:] if line.strip().startswith("src/")]
    assert listed == ["src/A.sol"]


@pytest.mark.parametrize("tag", ["oz-upgrades-from", "bao-upgrades-from"])
def test_unused_files_counts_an_upgrade_annotation_as_use(tmp_path, tag):
    # validate compiles the predecessor an upgrade annotation names, though nothing imports it
    repo = _forge_project(
        tmp_path / "host",
        {
            "src/Foo_v1.sol": "contract Foo_v1 {}\n",
            "src/Foo_v2.sol": f"/// @custom:{tag} src/Foo_v1.sol:Foo_v1\ncontract Foo_v2 {{}}\n",
            "test/Foo.t.sol": 'import {Foo_v2} from "../src/Foo_v2.sol";\ncontract FooTest {}\n',
        },
    )
    assert doctor.unused_file_problems(repo) == []


@pytest.mark.parametrize("directory", ["test/_sizes", "test/fixtures"])
def test_unused_files_tool_built_directories_are_entry_points(tmp_path, directory):
    # bao-sizes builds test/_sizes by path and the Python tests build test/fixtures by path, so what they
    # hold, and what it imports, is in use
    repo = _forge_project(
        tmp_path / "host",
        {
            "src/A.sol": "contract A {}\n",
            f"{directory}/Built.sol": 'import {A} from "../../src/A.sol";\ncontract Built {}\n',
        },
    )
    assert doctor.unused_file_problems(repo) == []


def test_unused_files_none_when_warnings_are_denied(tmp_path):
    # harbor and bao-base set deny = "warnings", under which forge keeps no build cache; the check must
    # not depend on one
    repo = _forge_project(tmp_path / "host", _used_by_a_test_and_a_script())
    (repo / "foundry.toml").write_text('[profile.default]\ndeny = "warnings"\n')
    assert doctor.unused_file_problems(repo) == []


def test_unused_files_reports_forge_tree_failing(tmp_path):
    # without the import graph nothing can be said, so forge's failure is this check's finding, not a crash
    repo = _forge_project(tmp_path / "host", _used_by_a_test_and_a_script())
    (repo / "foundry.toml").write_text("[profile.default\n")
    problems = doctor.unused_file_problems(repo)
    assert len(problems) == 1
    assert problems[0].startswith("forge tree failed")


def _with_forge_tree_output(monkeypatch, stdout: str) -> None:
    """Make `forge tree` print `stdout`; every other command runs for real."""
    real_run = subprocess.run

    def run(command, *args, **kwargs):
        if command[:2] == ["forge", "tree"]:
            return subprocess.CompletedProcess(command, 0, stdout=stdout, stderr="")
        return real_run(command, *args, **kwargs)

    monkeypatch.setattr(doctor.subprocess, "run", run)


def test_unused_files_reports_an_unrecognised_tree_line(tmp_path, monkeypatch):
    # the tree is a display format; a line it cannot read means the graph is unknown, not that nothing is unused
    repo = _forge_project(tmp_path / "host", {"src/A.sol": "contract A {}\n"})
    _with_forge_tree_output(monkeypatch, "src/A.sol >=0.8.0\n  something else\n")
    problems = doctor.unused_file_problems(repo)
    assert len(problems) == 1
    assert "a line doctor does not understand" in problems[0]
    assert "something else" in problems[0]


def test_unused_files_reports_a_tree_that_disagrees_with_the_disk(tmp_path, monkeypatch):
    # a source the tree does not list would be judged on no data at all
    repo = _forge_project(tmp_path / "host", {"src/A.sol": "contract A {}\n", "src/B.sol": "contract B {}\n"})
    _with_forge_tree_output(monkeypatch, "src/A.sol >=0.8.0\n")
    problems = doctor.unused_file_problems(repo)
    assert len(problems) == 1
    assert "src/B.sol" in problems[0]
    assert "on disk but not in forge tree" in problems[0]


def test_unused_file_check_runs_only_when_asked(tmp_path):
    # it cannot see uses from other repos or from Python, so a plain doctor run leaves it out
    repo = _init_repo(tmp_path / "host")
    by_default = {check.name for check in doctor.build_checks(repo, [], [], unused_files=False)}
    when_asked = {check.name for check in doctor.build_checks(repo, [], [], unused_files=True)}
    assert when_asked - by_default == {"no unused Solidity files"}


def test_every_check_function_is_registered(tmp_path, monkeypatch):
    # The guard for what actually went wrong: `tracked_but_ignored_problems` was written, tested by
    # hand, and then never added to the checks list, so it silently never ran. A check that exists
    # but is not registered is worse than one that does not exist — it reads as covered. Registered
    # means the function's findings reach a check, so each function is replaced by one returning a
    # marker of its own, and every marker must come out of `build_checks`. A function returning a
    # tuple of lists feeds one check per list, so it returns one marker per list.
    repo = _init_repo(tmp_path / "host")
    markers: set[str] = set()
    for name in dir(doctor):
        if name.startswith("_") or not name.endswith("_problems"):
            continue
        returned = typing.get_type_hints(getattr(doctor, name))["return"]
        per_check = typing.get_args(returned) if typing.get_origin(returned) is tuple else (returned,)
        lists = [[f"{name}[{index}]"] for index in range(len(per_check))]
        markers.update(marker for problems in lists for marker in problems)
        result = tuple(lists) if typing.get_origin(returned) is tuple else lists[0]
        monkeypatch.setattr(doctor, name, lambda *args, result=result, **kwargs: result)
    assert markers, "no check functions were found to stub"

    reported = {problem for check in doctor.build_checks(repo, [], [], unused_files=True) for problem in check.problems}
    assert markers <= reported, f"check functions whose findings reach no check: {sorted(markers - reported)}"


# ── scope is checked on TRACKED settings only: an untracked file is not the repository's business ──
def test_permission_scope_ignores_an_untracked_settings_file(tmp_path):
    # The check's whole justification is that these grants are published to everyone who clones and
    # outlive the session that needed them. That holds only while the file is in the index. Untracked,
    # it is one developer's own machine, and doctor is a repo-health tool. Checking it anyway also puts
    # the two checks in conflict: untracking is the fix the sibling check asks for, and it would leave
    # this one red forever — a permanently-red check is one people stop reading.
    repo = _init_repo(tmp_path / "host")
    _write_local_settings(repo, ["Read(//home/someone/elsewhere/**)"])  # untracked
    assert doctor.claude_permission_scope_problems(repo) == []


def test_permission_scope_flags_the_same_file_once_it_is_tracked(tmp_path):
    repo = _init_repo(tmp_path / "host")
    _write_local_settings(repo, ["Read(//home/someone/elsewhere/**)"], tracked=True)
    problems = doctor.claude_permission_scope_problems(repo)
    assert problems
    assert "elsewhere" in problems[0]


# ── submodule_problems: one finding per submodule, and silence about states that are normal ──
#
# It returns (versions, leftovers), split by what the reader must DO - a version is moved or staged, and
# a leftover is deleted - because that is what each check's title has to be true of. Which
# list a finding lands in is asserted here rather than taken on trust, so a finding cannot migrate to
# a check whose title does not describe it.
def _submodule_at(host: pathlib.Path, sub: pathlib.Path, path: str = "lib/sub") -> str:
    _git(host, "-c", "protocol.file.allow=always", "submodule", "add", str(sub), path)
    _git(host, "commit", "-qm", f"add {path}")
    return subprocess.run(
        ["git", "-C", str(host / path), "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()


def test_submodule_problems_says_nothing_when_every_claim_agrees(tmp_path):
    sub = _init_repo(tmp_path / "sub")
    (sub / "a.txt").write_text("a")
    _git(sub, "add", ".")
    _git(sub, "commit", "-qm", "content")
    host = _init_repo(tmp_path / "host")
    _submodule_at(host, sub)

    assert doctor.submodule_problems(host, []) == ([], [])


def test_a_folder_holding_unpushed_commits_is_kept_by_pushing_and_not_moved_back_past_them(tmp_path):
    # Making the repository point to a commit no remote holds breaks every other clone - the fault that
    # started this work. So keeping the folder's version means pushing it first. Going back is git dep's move to
    # the commit the repository points to, which takes the folder's branch back. Only that branch holds the commit,
    # so typed as printed it stops, and the folder stays where it is.
    sub = _init_repo(tmp_path / "sub")
    (sub / "a.txt").write_text("a")
    _git(sub, "add", ".")
    _git(sub, "commit", "-qm", "content")
    host = _init_repo(tmp_path / "host")
    recorded = _submodule_at(host, sub)
    (host / "lib" / "sub" / "a.txt").write_text("only here\n")
    _git(host / "lib" / "sub", "commit", "-qam", "only here")
    mine = _head(host / "lib" / "sub")

    problems, _ = doctor.submodule_problems(host, [])

    repair = next(line for line in problems[0].splitlines() if "Repair:" in line)
    assert "To keep the folder's version: push it (git -C lib/sub push), then git add lib/sub." in repair, repair
    going_back = f"git dep update lib/sub {recorded[:10]}"
    assert f"To go back to the version host points to: {going_back}." in repair, repair
    stopped = _run_as_typed(host, going_back)
    assert stopped.returncode == 1, stopped.stdout + stopped.stderr
    assert mine[:10] in stopped.stderr, stopped.stderr
    assert _head(host / "lib" / "sub") == mine


def test_submodule_problems_reports_one_finding_carrying_its_own_repair(tmp_path):
    # What replaced four checks reporting the same cause four ways with two contradictory repairs. A folder
    # moved to a newer commit than the repository points to is a move not yet added, and only the user
    # knows whether it was meant: the repair names keeping it and going back, and nothing else. The newer
    # commit is published, so `git add` is what keeps it.
    sub = _init_repo(tmp_path / "sub")
    (sub / "a.txt").write_text("a")
    _git(sub, "add", ".")
    _git(sub, "commit", "-qm", "content")
    host = _init_repo(tmp_path / "host")
    recorded = _submodule_at(host, sub)
    # The newer commit is the remote's, so nothing in the folder is only on this computer.
    commit_in(sub, "moved on")
    _git(host / "lib" / "sub", "pull", "-q", "--ff-only")
    moved = subprocess.run(
        ["git", "-C", str(host / "lib" / "sub"), "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()

    problems, leftovers = doctor.submodule_problems(host, [])

    assert len(problems) == 1 and leftovers == [], (problems, leftovers)
    assert problems[0].startswith("lib/sub: the folder has a newer commit than the one host points to"), problems[0]
    # The two commits arrive as aligned rows, the commit and its time first, then where it is.
    assert f"{_shown(host / 'lib' / 'sub', moved)}  in the lib/sub folder" in problems[0], problems[0]
    assert f"{_shown(host / 'lib' / 'sub', recorded)}  host points to" in problems[0], problems[0]
    assert (
        "Repair: To keep the folder's version: git add lib/sub (host then points to it). "
        f"To go back to the version host points to: git dep update lib/sub {recorded[:10]}."
    ) in problems[0], problems[0]
    # Typed as printed, keeping it leaves nothing to report.
    _typed(host, "git add lib/sub")
    assert doctor.submodule_problems(host, []) == ([], [])


# ── a nested tree: a dependency with a submodule of its own, and a second dependency beside it ──
def _nest(tmp_path: pathlib.Path) -> pathlib.Path:
    """A host with lib/dep -> lib/child, and lib/unlocked beside it."""
    return _nested_in(_init_repo(tmp_path / "host"), tmp_path / "remotes")


def _nested_in(host: pathlib.Path, remotes: pathlib.Path) -> pathlib.Path:
    """`host` given lib/dep -> lib/child, and lib/unlocked beside it, committed. The three repositories they are
    cloned from are made in `remotes`, each holding a.txt. lib/dep and lib/unlocked are on their branch, as git's
    add leaves a folder, and lib/child is on none, as git's update leaves one. Returns `host`."""
    for name in ("child", "dep", "unlocked"):
        repo = _init_repo(remotes / name)
        (repo / "a.txt").write_text("a")
        _git(repo, "add", ".")
        _git(repo, "commit", "-qm", "content")
    _git(remotes / "dep", "-c", "protocol.file.allow=always", "submodule", "add", str(remotes / "child"), "lib/child")
    _git(remotes / "dep", "commit", "-qm", "add child")
    for name in ("dep", "unlocked"):
        _git(host, "-c", "protocol.file.allow=always", "submodule", "add", str(remotes / name), f"lib/{name}")
    _git(host, "-c", "protocol.file.allow=always", "submodule", "update", "--init", "--recursive")
    _git(host, "commit", "-qm", "add deps")
    return host


def test_a_stray_clone_in_our_own_tree_is_reported(tmp_path):
    # Ours to delete, and invisible to everyone else. It is in no .gitmodules, so nothing that iterates
    # that would ever look at it.
    host = _nest(tmp_path)
    _init_repo(host / "lib" / "strayclone")

    versions, leftovers = doctor.submodule_problems(host, [])

    assert any(p.startswith("lib/strayclone:") and "is not a submodule" in p for p in leftovers), leftovers
    assert not any("strayclone" in p for p in versions), "a directory to delete is not a version to move"


def commit_in(checkout: pathlib.Path, message: str) -> None:
    """Move a checkout to a new commit of its own, off whatever its parent records."""
    (checkout / "a.txt").write_text(f"{message}\n")
    _git(checkout, "commit", "-qam", message)


def _three_deep(tmp_path: pathlib.Path) -> pathlib.Path:
    """A host with lib/dep -> lib/child -> lib/grandchild, each checked out."""
    remotes = tmp_path / "remotes"
    for name in ("grandchild", "child", "dep"):
        repo = _init_repo(remotes / name)
        (repo / "a.txt").write_text("a")
        _git(repo, "add", ".")
        _git(repo, "commit", "-qm", "content")
    for holder, held in (("child", "grandchild"), ("dep", "child")):
        _git(
            remotes / holder, "-c", "protocol.file.allow=always", "submodule", "add", str(remotes / held), f"lib/{held}"
        )
        _git(remotes / holder, "commit", "-qm", f"add {held}")
    host = _init_repo(tmp_path / "host")
    _git(host, "-c", "protocol.file.allow=always", "submodule", "add", str(remotes / "dep"), "lib/dep")
    _git(host, "-c", "protocol.file.allow=always", "submodule", "update", "--init", "--recursive")
    _git(host, "commit", "-qm", "add dep")
    return host


def _moved_to_a_commit_its_remote_has(folder: pathlib.Path, remote: pathlib.Path) -> str:
    """`folder` at a new commit of `remote`, which the folder's repository does not point to. Returns it."""
    commit_in(remote, "moved on")
    _git(folder, "fetch", "-q")
    _git(folder, "checkout", "-q", "--detach", "origin/HEAD")
    return _head(folder)


def test_every_folder_at_its_recorded_commit_at_every_depth_is_no_finding(tmp_path):
    assert doctor.submodule_problems(_three_deep(tmp_path), []) == ([], [])


@pytest.mark.parametrize(
    "remappings", [[], ["child/=lib/dep/lib/child/"]], ids=["no remapping", "a remapping reads it"]
)
def test_a_nested_folder_at_another_commit_is_a_finding_whatever_the_remappings(tmp_path, remappings):
    # Every folder is judged, at every depth, in the repository that points to it. lib/dep points to
    # lib/child's commit, so the finding names lib/dep. Keeping the folder's version is git's add, typed in lib/dep
    # from the top. Going back is git dep's move, typed in the project, which names the folder by its path.
    host = _nest(tmp_path)
    child = host / "lib" / "dep" / "lib" / "child"
    recorded = _head(child)
    moved = _moved_to_a_commit_its_remote_has(child, tmp_path / "remotes" / "child")

    problems, leftovers = doctor.submodule_problems(host, remappings)

    assert leftovers == []
    (finding,) = problems
    assert finding.splitlines()[0] == (
        "lib/dep/lib/child: the folder has a newer commit than the one lib/dep points to"
    ), finding
    assert f"{_shown(child, moved)}  in the lib/dep/lib/child folder" in finding, finding
    assert f"{_shown(child, recorded)}  lib/dep points to" in finding, finding
    assert finding.splitlines()[-1] == (
        "  Repair: To keep the folder's version: git -C lib/dep add lib/child (lib/dep then points to it). "
        f"To go back to the version lib/dep points to: git dep update lib/dep/lib/child {recorded[:10]}."
    ), finding
    # Typed as printed, keeping it leaves nothing to report.
    _typed(host, "git -C lib/dep add lib/child")
    assert doctor.submodule_problems(host, remappings) == ([], [])


def test_a_folder_three_levels_down_at_another_commit_is_a_finding(tmp_path):
    host = _three_deep(tmp_path)
    grandchild = host / "lib" / "dep" / "lib" / "child" / "lib" / "grandchild"
    recorded = _head(grandchild)
    _moved_to_a_commit_its_remote_has(grandchild, tmp_path / "remotes" / "grandchild")

    problems, _ = doctor.submodule_problems(host, [])

    (finding,) = problems
    assert finding.splitlines()[0] == (
        "lib/dep/lib/child/lib/grandchild: the folder has a newer commit than the one lib/dep/lib/child points to"
    ), finding
    going_back = f"git dep update lib/dep/lib/child/lib/grandchild {recorded[:10]}"
    assert f"To go back to the version lib/dep/lib/child points to: {going_back}." in finding, finding
    # Typed as printed, going back leaves nothing to report.
    _typed(host, going_back)
    assert doctor.submodule_problems(host, []) == ([], [])


def test_a_nested_folder_behind_its_record_is_updated_by_git_dep_typed_in_the_project(tmp_path):
    # lib/dep points to a newer commit of lib/child than the folder has. The repair is git dep's update, typed in the
    # project: a dependency that is not bao-base's has no alias for git dep. Typed as printed, it checks the newer
    # commit out, and nothing is left to report.
    host = _nest(tmp_path)
    child = host / "lib" / "dep" / "lib" / "child"
    older = _head(child)
    newer = _moved_to_a_commit_its_remote_has(child, tmp_path / "remotes" / "child")
    _git(host / "lib" / "dep", "add", "lib/child")
    _git(child, "checkout", "-q", "--detach", older)

    (finding,), _ = doctor.submodule_problems(host, [])

    assert _the_repair(finding) == "git dep update (this checks out the commits lib/dep points to)", finding
    _typed(host, _steps(_the_repair(finding))[0])
    assert _head(child) == newer
    assert doctor.submodule_problems(host, []) == ([], [])


@pytest.mark.parametrize(
    "emptied, counted",
    [
        ([("", "lib/unlocked")], "1 submodule folder"),
        ([("lib/dep", "lib/child"), ("", "lib/unlocked")], "2 submodule folders"),
    ],
    ids=["one, the repository's own", "two, one of them nested"],
)
def test_folders_not_checked_out_share_one_finding_and_one_repair(tmp_path, emptied, counted):
    # An empty folder is a finding at every depth, with or without a remapping. git dep's update, typed in the
    # repository, checks every one of them out, and writes the three git settings, which a folder checked out for
    # the first time has none of. The folders share one finding and that one repair.
    host = _nest(tmp_path)
    for parent, path in emptied:
        _git(host / parent, "submodule", "deinit", "-q", "-f", path)

    problems, leftovers = doctor.submodule_problems(host, [])

    assert leftovers == []
    assert problems == [
        "\n".join(
            [
                f"Nothing is checked out in {counted}:",
                *(f"  {(pathlib.PurePosixPath(parent) / path).as_posix()}" for parent, path in emptied),
                "  Repair: git dep update",
            ]
        )
    ]
    # Typed as printed, the repair leaves nothing to report.
    _repaired(host, problems[0])
    assert doctor.submodule_problems(host, []) == ([], [])


def test_the_repair_for_empty_folders_leaves_no_finding_for_their_settings(tmp_path, isolated):
    # A clone made without --recurse-submodules has every folder empty, and the three settings in the clone
    # only, as the cookbook's first commands leave them. The folders the update checks out are new
    # repositories, with no settings. Typed as printed, the repair leaves nothing to report in the folder
    # check or in the settings check: one paste, one clean run.
    remote = _nest(tmp_path)
    clone = tmp_path / "clone"
    _git(tmp_path, "clone", "-q", str(remote), str(clone))
    for setting in _THE_THREE:
        _git(clone, "config", *setting.split())
    (finding,), _ = doctor.submodule_problems(clone, [])
    assert doctor.submodule_setting_problems(clone) == [], "no folder is checked out, so none lacks a setting"

    _repaired(clone, finding)

    assert doctor.submodule_problems(clone, []) == ([], [])
    assert doctor.submodule_setting_problems(clone) == []


@pytest.mark.parametrize(
    "remappings, named",
    [
        ([], []),
        (["child/=lib/dep/lib/child/"], ["child/=lib/dep/lib/child/"]),
        (
            ["child/=lib/dep/lib/child/", "unlocked/=lib/unlocked/", "@child/src/=lib/dep/lib/child/src/"],
            ["child/=lib/dep/lib/child/", "@child/src/=lib/dep/lib/child/src/"],
        ),
    ],
    ids=["none", "one", "two, and one that reads another folder"],
)
def test_a_folder_not_checked_out_names_each_remapping_that_reads_it(tmp_path, remappings, named):
    # A remapping decides nothing about which folders are judged. It only tells the reader that the build
    # reads the empty folder.
    host = _nest(tmp_path)
    _git(host / "lib" / "dep", "submodule", "deinit", "-q", "-f", "lib/child")

    (finding,), _ = doctor.submodule_problems(host, remappings)

    assert finding.splitlines()[1:-1] == [
        "  lib/dep/lib/child",
        *(f"    the remapping {remapping} reads it: an import through it finds no file" for remapping in named),
    ]


def test_a_remapping_through_a_dependency_not_checked_out_is_named_at_that_dependency(tmp_path):
    # Nothing beneath an empty folder can be read, so the remapping is named at the folder that stops it.
    host = _nest(tmp_path)
    _git(host, "submodule", "deinit", "-q", "-f", "lib/dep")

    (finding,), _ = doctor.submodule_problems(host, ["child/=lib/dep/lib/child/"])

    assert finding.splitlines()[1:-1] == [
        "  lib/dep",
        "    the remapping child/=lib/dep/lib/child/ reads it: an import through it finds no file",
    ]


def test_an_old_repository_inside_a_nested_folder_is_not_reported(tmp_path):
    # The check for old git repositories reads the dependencies of the repository itself. One left inside a
    # nested folder is not named.
    host = _nest(tmp_path)
    _init_repo(host / "lib" / "dep" / "lib" / "child" / "lib" / "orphan")

    assert doctor.submodule_problems(host, []) == ([], [])


def test_a_dependency_at_the_wrong_version_with_leftovers_is_in_both_lists(tmp_path):
    # Two faults, two commands, and `condition` names only the more urgent of them. Reading leftovers
    # through it had the leftovers check report all-clear while the version finding beside it named a
    # stranded directory - one tree, two answers, which is what splitting the check must not cost.
    host = _nest(tmp_path)
    _init_repo(host / "lib" / "dep" / "lib" / "orphan")
    commit_in(host / "lib" / "dep", "moved on")

    versions, leftovers = doctor.submodule_problems(host, [])

    assert any(p.startswith("lib/dep: the folder has a newer commit than the one host points to") for p in versions), (
        versions
    )
    assert any(p.startswith("lib/dep: contains old git repositories") and "lib/orphan" in p for p in leftovers), (
        leftovers
    )
    # Each carries its own fault: the version finding does not name the old repositories, and the leftover
    # finding's repair is sync, which removes them.
    version_finding = next(p for p in versions if p.startswith("lib/dep:"))
    assert "lib/orphan" not in version_finding, version_finding
    # git removes nothing here by itself, and what is left can hold work: the repair names the cookbook's
    # procedure, which looks first.
    leftover = next(p for p in leftovers if p.startswith("lib/dep:"))
    assert "Repair: remove them as " in leftover, leftover
    assert 'doc/dependencies.md, "A nested folder that a new version no longer uses" says' in leftover, leftover


# ── no submodule is pointed back to an older commit than the last commit points to ─────────────────────
#
# `git add` on a submodule folder behind the last commit points the repository backwards: the editor's Stage on a
# submodule after a pull does it. The folder then has the commit the repository points to, so the folder check
# passes while the build uses the older version. Each test builds the state with git, as the editor would.

_POINTED_BACK = "no submodule is pointed back to an older commit than the last commit points to"
_FOLDER_CHECK = "every submodule folder is checked out, at the commit its repository points to"


def _head(checkout: pathlib.Path) -> str:
    return subprocess.run(
        ["git", "-C", str(checkout), "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()


def _point_back(repository: pathlib.Path, path: str) -> tuple[str, str]:
    """`path` in `repository` as the editor left lib/harbor's lib/bao-base: the last commit points it to a newer
    commit, and the folder and what is added to the one before, detached, with its branch on the newer. Returns
    (older, newer)."""
    folder = repository / path
    older = _head(folder)
    commit_in(folder, "newer")
    newer = _head(folder)
    # Only this path, so a path pointed back before keeps what was added for it.
    _git(repository, "commit", "-qm", f"{path} moved on", "--", path)
    _git(folder, "checkout", "-q", "--detach", older)
    _git(repository, "add", path)
    return older, newer


def _found(repo: pathlib.Path) -> dict[str, list[str]]:
    return {
        check.name: [str(problem) for problem in check.problems]
        for check in doctor.build_checks(repo, [], [], unused_files=False)
    }


def test_a_submodule_checked_out_inside_a_dependency_is_no_finding(tmp_path, isolated):
    # Every submodule is checked out at every depth (doc/dependencies.md), whether or not a remapping
    # reads it. So one inside a dependency, at the commit that dependency records and with the settings
    # every folder holds, is how a clone should be, and no check names it.
    host = _with_the_settings(_nest(tmp_path))

    naming_it = {
        name: problems for name, problems in _found(host).items() if "lib/dep/lib/child" in "\n".join(problems)
    }

    assert naming_it == {}


# ── every commit a submodule is pointed to is on a remote ──
def test_each_pointed_commit_no_remote_holds_is_reported_with_its_repair(tmp_path):
    # The folder check passes when the folder has the commit the repository points to, even when only this
    # computer has that commit. This check is for that case: for every folder at every depth, judged against
    # the repository that points to it, whatever the remappings. A dependency of the repository can also be
    # moved to a version a remote holds, by the cookbook's upgrade. A nested one's commit is its
    # dependency's to choose, so it is offered no move while a push can send it. lib/child is on no branch, as git's
    # update leaves it, and at its commit, so a push of the folder sends nothing and moving the folder is the repair.
    host = _nest(tmp_path)
    for checkout, parent, path in (
        (host / "lib" / "dep" / "lib" / "child", host / "lib" / "dep", "lib/child"),
        (host / "lib" / "dep", host, "lib/dep"),
    ):
        (checkout / "mine.txt").write_text("mine\n")
        _git(checkout, "add", "-A")
        _git(checkout, "commit", "-qm", "mine")
        _git(parent, "add", path)

    problems = doctor.unpublished_commit_problems(host)

    assert [problem.partition(": ")[0] for problem in problems] == ["lib/dep", "lib/dep/lib/child"], problems
    assert all("no remote holds" in problem.splitlines()[0] for problem in problems), problems
    of_the_repository = problems[0].splitlines()[-1]
    assert of_the_repository.startswith(
        "  Repair: push it (git -C lib/dep push), or move to a version a remote holds: "
    ), of_the_repository
    assert of_the_repository.endswith('doc/dependencies.md, "Move a dependency to a version"'), of_the_repository
    of_the_dependency = problems[1].splitlines()[-1]
    assert of_the_dependency.startswith("  Repair: move to a version a remote holds: "), problems[1]
    assert of_the_dependency.endswith('doc/dependencies.md, "Move a dependency to a version"'), problems[1]


def test_no_pointed_commit_is_reported_when_a_remote_holds_each(tmp_path):
    assert doctor.unpublished_commit_problems(_nest(tmp_path)) == []


def test_a_commit_of_the_branch_that_points_to_a_commit_no_remote_holds_is_reported(tmp_path):
    # git's push check judges every commit a push would send, not the last alone. An earlier commit of the branch
    # points lib/unlocked to a commit only this computer has; the last commit and the index point to one a remote
    # holds. The finding names that earlier commit, so the branch is mended before the push refuses it.
    host = _nest(tmp_path)
    unlocked = host / "lib" / "unlocked"
    commit_in(unlocked, "mine")
    mine = _head(unlocked)
    _git(host, "add", "lib/unlocked")
    _git(host, "commit", "-qm", "points to mine")
    pointing = _head(host)
    _git(unlocked, "checkout", "-q", "--detach", "origin/main")
    _git(host, "add", "lib/unlocked")
    _git(host, "commit", "-qm", "points back to the remote's")

    (problem,) = doctor.unpublished_commit_problems(host)

    assert problem.splitlines()[0] == (
        f"lib/unlocked: no remote holds {_shown(unlocked, mine)}, "
        f"the commit {host.name}'s commit {pointing[:10]} points to"
    )
    assert problem.splitlines()[-1] == "  Repair: push it (git -C lib/unlocked push)"


def test_no_submodule_pointed_back_passes(tmp_path):
    assert _found(_host_with_a_dependency(tmp_path))[_POINTED_BACK] == []


def test_a_dependency_pointed_back_fails_doctor_naming_both_ways_out(tmp_path):
    # The folder check passes - the folder has the commit host points to - so this check is what sees it.
    host = _host_with_a_dependency(tmp_path)
    older, newer = _point_back(host, "lib/sub")

    found = _found(host)

    sub = host / "lib" / "sub"
    assert found[_POINTED_BACK] == [
        f"lib/sub: host points it to {_shown(sub, older)}, older than {_shown(sub, newer)}, which host's last commit "
        "points to.\n"
        "  Repair: To go back to the last commit's version: git restore --staged lib/sub, then "
        "git dep update. If the older version is meant: git commit."
    ]
    assert found[_FOLDER_CHECK] == []


def test_two_dependencies_pointed_back_are_each_reported(tmp_path):
    host = _host_with_a_dependency(tmp_path)
    other = _init_repo(tmp_path / "other")
    (other / "a.txt").write_text("a")
    _git(other, "add", ".")
    _git(other, "commit", "-qm", "content")
    _submodule_at(host, other, "lib/other")
    _point_back(host, "lib/sub")
    _point_back(host, "lib/other")

    found = _found(host)[_POINTED_BACK]

    # In the order of their paths, git's, whatever order .gitmodules lists them in.
    assert [problem.partition(":")[0] for problem in found] == ["lib/other", "lib/sub"], found


def test_a_nested_folder_pointed_back_is_judged_in_the_dependency_that_points_to_it(tmp_path):
    # lib/dep points its lib/child back. Every folder is judged, at every depth, so it is reported, with git's
    # commands run in lib/dep. git dep's update, typed in the project, moves the folders at every depth. Typed as
    # printed, going back leaves nothing to report.
    host = _nest(tmp_path)
    older, newer = _point_back(host / "lib" / "dep", "lib/child")

    child = host / "lib" / "dep" / "lib" / "child"
    (finding,) = doctor.pointed_back_problems(host)
    assert finding == (
        f"lib/dep/lib/child: lib/dep points it to {_shown(child, older)}, older than {_shown(child, newer)}, which "
        "lib/dep's last commit points to.\n"
        "  Repair: To go back to the last commit's version: git -C lib/dep restore --staged lib/child, then "
        "git dep update. If the older version is meant: git -C lib/dep commit."
    )
    for step in _way_out(_the_repair(finding), "To go back to the last commit's version"):
        _typed(host, step)
    assert doctor.pointed_back_problems(host) == []
    assert _head(child) == newer


# ── every submodule folder that follows a branch is on a branch ───────────────────────────────────────────────
#
# A dependency whose entry in .gitmodules names a branch follows it: work in its folder goes on that branch, and git
# dep's update moves the folder with it. git's update, which a fresh clone and the editor's Discard on a submodule also
# run, leaves the folder on no branch, where a commit made goes on none. Doctor reports such a folder, and git dep's
# update puts it on its branch.

_ON_ITS_BRANCH = "every submodule folder that follows a branch is on a branch"


def _branch_of(folder: pathlib.Path) -> str:
    """The branch `folder` is on, or "" when it is on none."""
    return subprocess.run(
        ["git", "-C", str(folder), "branch", "--show-current"], check=True, capture_output=True, text=True
    ).stdout.strip()


def _follows_its_branch(repository: pathlib.Path, path: str) -> str:
    """`.gitmodules` in `repository` says `path` follows the branch its folder is on, which it returns."""
    branch = _branch_of(repository / path)
    _git(repository, "config", "-f", ".gitmodules", f"submodule.{path}.branch", branch)
    return branch


def _on_no_branch_finding(path: str, branch: str, update: str = "git dep update") -> str:
    """The finding for the folder `path`, on no branch while it follows `branch`, with `update`, the repair."""
    return f"{path}: the folder is on no branch, and follows the branch {branch}\n  Repair: {update}"


def test_a_folder_that_follows_a_branch_and_is_on_no_branch_is_reported(tmp_path):
    # lib/sub follows its branch, and is on no branch at the commit host points to, as git's update leaves it. The
    # folder check passes, so this check is what sees it. Typed as printed, git dep's update puts the folder on its
    # branch at that commit, and nothing is left to report.
    host = _host_with_a_dependency(tmp_path)
    folder = host / "lib" / "sub"
    branch = _follows_its_branch(host, "lib/sub")
    at = _head(folder)
    _git(folder, "switch", "-q", "--detach")

    found = _found(host)

    assert found[_ON_ITS_BRANCH] == [_on_no_branch_finding("lib/sub", branch)]
    assert found[_FOLDER_CHECK] == []
    _repaired(host, found[_ON_ITS_BRANCH][0])
    assert _found(host)[_ON_ITS_BRANCH] == []
    assert (_branch_of(folder), _head(folder)) == (branch, at)


def test_a_folder_on_the_branch_it_follows_or_on_another_passes(tmp_path):
    # On its branch is where git dep's update leaves it. On a branch of its own is work in the folder, on a branch.
    host = _host_with_a_dependency(tmp_path)
    _follows_its_branch(host, "lib/sub")

    on_its_branch = _found(host)[_ON_ITS_BRANCH]
    _git(host / "lib" / "sub", "switch", "-q", "-c", "feature")
    on_another = _found(host)[_ON_ITS_BRANCH]

    assert (on_its_branch, on_another) == ([], [])


def test_a_folder_that_follows_no_branch_on_no_branch_passes(tmp_path):
    # .gitmodules names no branch for lib/sub: on no branch is where git dep's update leaves it.
    host = _host_with_a_dependency(tmp_path)
    _git(host / "lib" / "sub", "switch", "-q", "--detach")

    assert _found(host)[_ON_ITS_BRANCH] == []


def test_a_nested_folder_that_follows_a_branch_and_is_on_no_branch_is_reported(tmp_path):
    # lib/dep's .gitmodules says lib/child follows its remote's branch, and lib/child is on no branch, as git's
    # update leaves it. Every folder is judged, at every depth. git dep's update, typed in the project, puts the
    # folder on its branch.
    host = _nest(tmp_path)
    child = host / "lib" / "dep" / "lib" / "child"
    branch = _branch_of(tmp_path / "remotes" / "child")
    _git(host / "lib" / "dep", "config", "-f", ".gitmodules", "submodule.lib/child.branch", branch)

    (finding,) = doctor.followed_branch_problems(host)

    assert finding == _on_no_branch_finding("lib/dep/lib/child", branch)
    _repaired(host, finding)
    assert doctor.followed_branch_problems(host) == []
    assert _branch_of(child) == branch


def test_the_project_itself_on_no_branch_is_reported_when_its_parent_names_a_branch(tmp_path):
    # Typed in lib/dep, the project is a folder that host lists, and host says it follows its branch: the case of
    # harbor-yield's lib/bao-base, 2026-12-15. The repair is git dep's update of host, typed in lib/dep, and typed as
    # printed it puts the project on its branch.
    host = _main_folder_with_a_dependency(tmp_path)
    dep = host / "lib" / "dep"
    branch = _follows_its_branch(host, "lib/dep")
    _git(dep, "switch", "-q", "--detach")
    here = doctor.Here(dep, dep)

    (finding,) = doctor.followed_branch_problems(dep, here, itself=True)

    assert finding == _on_no_branch_finding("this project", branch, "git -C ../.. dep update")
    _typed(dep, _the_repair(finding))
    assert doctor.followed_branch_problems(dep, here, itself=True) == []
    assert _branch_of(dep) == branch


def test_a_fresh_clone_is_reported_until_git_dep_update(tmp_path):
    # A recursive clone leaves every folder on no branch, lib/sub with it, whatever branch it follows. It is reported
    # until git dep's update, which the cookbook has typed after a clone, puts it on its branch.
    host = _host_with_a_dependency(tmp_path)
    branch = _follows_its_branch(host, "lib/sub")
    _git(host, "commit", "-qm", "lib/sub follows its branch", "--", ".gitmodules")
    fresh = tmp_path / "fresh"
    _git(tmp_path, "-c", "protocol.file.allow=always", "clone", "-q", "--recurse-submodules", str(host), str(fresh))

    (finding,) = _found(fresh)[_ON_ITS_BRANCH]

    assert finding == _on_no_branch_finding("lib/sub", branch)
    _typed(fresh, "git dep update")
    assert _found(fresh)[_ON_ITS_BRANCH] == []


def test_a_folder_off_its_record_or_pointed_back_is_left_to_those_checks(tmp_path):
    # One fault, one finding. Behind its record, the folder check reports it; pointed back, the check of what the
    # last commit points to does. Each of their repairs runs git dep's update, which also puts the folder on its
    # branch.
    host = _host_with_a_dependency(tmp_path)
    folder = host / "lib" / "sub"
    _follows_its_branch(host, "lib/sub")
    _git(host, "commit", "-qm", "lib/sub follows its branch", "--", ".gitmodules")
    older = _head(folder)
    commit_in(folder, "newer")
    _git(host, "commit", "-qm", "sub moved on", "--", "lib/sub")
    _git(folder, "checkout", "-q", "--detach", older)

    behind = _found(host)
    _git(host, "add", "lib/sub")
    pointed_back = _found(host)

    assert behind[_FOLDER_CHECK] != [] and behind[_ON_ITS_BRANCH] == []
    assert pointed_back[_POINTED_BACK] != [] and pointed_back[_ON_ITS_BRANCH] == []


# ── the project itself, against the repository that lists it ──────────────────────────────────────────────
#
# doctor typed inside a submodule checks a project that is itself a submodule: the repository that lists it can
# point it back, and it can be on no branch while that repository says it follows one. Both are reported for it, as
# "this project", with repairs typed where doctor was.


def test_doctor_reports_the_project_itself_pointed_back_in_the_repository_listing_it(tmp_path):
    # Typed in lib/dep, the repository listing it is the one above: git's commands and git dep's update climb the
    # folders to it.
    host = _main_folder_with_a_dependency(tmp_path)
    dep = host / "lib" / "dep"
    older, newer = _point_back(host, "lib/dep")

    found = {
        check.name: check.problems
        for check in doctor.build_checks(dep, [], [], unused_files=False, here=doctor.Here(dep, dep))
    }

    assert found[_POINTED_BACK] == [
        f"this project: host points it to {_shown(dep, older)}, older than {_shown(dep, newer)}, which host's last "
        "commit points to.\n"
        "  Repair: To go back to the last commit's version: git -C ../.. restore --staged lib/dep, then "
        "git -C ../.. dep update. If the older version is meant: git -C ../.. commit."
    ]


def test_a_hand_edited_file_in_a_dependency_is_not_a_finding(tmp_path):
    # Editing inside a dependency is what working in one looks like, not a defect.
    host = _nest(tmp_path)
    (host / "lib" / "dep" / "a.txt").write_text("edited by hand\n")

    assert [p for p in sum(doctor.submodule_problems(host, []), []) if p.startswith("lib/dep:")] == []


def test_an_unreadable_dependency_is_reported_in_gits_words(tmp_path):
    # With the gitdir unreadable nothing about the checkout can be compared, so git's refusal is the
    # finding, with the command that mends the gitdir - and no version claim nothing measured.
    host = _nest(tmp_path)
    _git(
        host,
        "config",
        "-f",
        str(host / ".git" / "modules" / "lib" / "dep" / "config"),
        "core.worktree",
        "../../../../nowhere/lib/dep",
    )

    problems = [p for p in doctor.submodule_problems(host, [])[0] if p.startswith("lib/dep:")]

    assert problems, "an unreadable dependency is a finding"
    assert problems[0].startswith("lib/dep: has a folder that git cannot read"), problems[0]
    assert "fatal:" in problems[0], problems[0]
    assert "Repair: git submodule update --init --recursive -- lib/dep" in problems[0], problems[0]
    assert "commit than the one" not in problems[0], f"no comparison can be claimed: {problems[0]}"


# ── remapping_target_problems: every remapping leads to a path a submodule provides ──
def test_a_remapping_no_submodule_provides_is_reported(tmp_path):
    # The two shapes found in harbor-yield: a path inside a dependency that declares nothing there
    # (ds-test, dropped by forge-std) and a path no submodule declares at all (@uniswap). Each resolves no
    # import, and a nested one would be checked out by nothing.
    host = _nest(tmp_path)
    remappings = ["ds-test/=lib/dep/lib/ds-test/src/", "@uniswap/v3-core/=lib/v3-core/", "dep/=lib/dep/"]

    problems = doctor.remapping_target_problems(host, remappings)

    assert len(problems) == 1, problems
    listed = [line.strip() for line in problems[0].splitlines()[1:] if not line.strip().startswith("Repair:")]
    assert listed == ["ds-test/=lib/dep/lib/ds-test/src/", "@uniswap/v3-core/=lib/v3-core/"], problems[0]
    assert "Repair: remove each one from foundry.toml and from wake.toml" in problems[0], problems[0]


def test_a_remapping_into_a_dependency_not_checked_out_is_not_called_dead(tmp_path):
    # The path is missing because its dependency is not checked out - a finding of its own, repaired by
    # sync - not because nothing provides it.
    host = _nest(tmp_path)
    _git(host, "submodule", "deinit", "-q", "-f", "lib/unlocked")

    assert doctor.remapping_target_problems(host, ["unlocked/=lib/unlocked/src/"]) == []


# ── wake_scope_problems: wake compiles only what forge builds ──
#
# wake compiles every Solidity file in the project that wake.toml's exclude_paths does not cover; forge
# builds only its source, test and script directories and what they import. Each test builds a project
# in tmp_path, so the directories read are the ones `forge config` resolves.
def _with_wake_excludes(repo: pathlib.Path, exclude_paths: list[str]) -> pathlib.Path:
    (repo / "wake.toml").write_text(f"[compiler.solc]\nexclude_paths = {json.dumps(exclude_paths)}\n")
    return repo


def _wake_scope_rows(problem: str) -> list[str]:
    """The rows of a wake-scope finding: every line between its heading and its repair, unindented."""
    return [line.strip() for line in problem.splitlines()[1:] if not line.strip().startswith("Repair:")]


def test_wake_scope_clean_when_only_forge_directories_hold_solidity(tmp_path):
    repo = _with_wake_excludes(_forge_project(tmp_path / "host", _used_by_a_test_and_a_script()), [])
    assert doctor.wake_scope_problems(repo) == []


def test_wake_scope_reports_a_directory_forge_does_not_build(tmp_path):
    # a parked file is outside forge's directories, so nothing builds it, but wake compiles it
    repo = _with_wake_excludes(
        _forge_project(
            tmp_path / "host", _used_by_a_test_and_a_script() | {"deprecated/src/Old.sol": "contract Old {}\n"}
        ),
        [],
    )
    problems = doctor.wake_scope_problems(repo)
    assert len(problems) == 1
    assert _wake_scope_rows(problems[0]) == ["deprecated  1 file"]
    assert "compiler.solc.exclude_paths in wake.toml" in problems[0]


def test_wake_scope_clean_once_the_directory_is_excluded(tmp_path):
    repo = _with_wake_excludes(
        _forge_project(
            tmp_path / "host", _used_by_a_test_and_a_script() | {"deprecated/src/Old.sol": "contract Old {}\n"}
        ),
        ["deprecated"],
    )
    assert doctor.wake_scope_problems(repo) == []


def test_wake_scope_names_each_directory_once_with_its_file_count(tmp_path):
    repo = _with_wake_excludes(
        _forge_project(
            tmp_path / "host",
            _used_by_a_test_and_a_script()
            | {
                "deprecated/src/Old.sol": "contract Old {}\n",
                "deprecated/script/OldDeploy.s.sol": "contract OldDeploy {}\n",
                "tmp/copy/src/A.sol": "contract A {}\n",
            },
        ),
        [],
    )
    problems = doctor.wake_scope_problems(repo)
    assert len(problems) == 1
    assert _wake_scope_rows(problems[0]) == ["deprecated  2 files", "tmp         1 file"]


def test_wake_scope_exclusion_covers_whole_directories_not_name_prefixes(tmp_path):
    # wake matches an exclusion against whole path components: `lib` covers lib/ and not library/
    repo = _with_wake_excludes(
        _forge_project(
            tmp_path / "host",
            _used_by_a_test_and_a_script()
            | {"lib/dep/Dep.sol": "contract Dep {}\n", "library/Helper.sol": "contract Helper {}\n"},
        ),
        ["lib"],
    )
    problems = doctor.wake_scope_problems(repo)
    assert len(problems) == 1
    assert _wake_scope_rows(problems[0]) == ["library  1 file"]


def test_wake_scope_skips_hidden_directories_and_files(tmp_path):
    # wake's search for Solidity files enters no directory, and matches no file, whose name starts with a dot
    repo = _with_wake_excludes(
        _forge_project(
            tmp_path / "host",
            _used_by_a_test_and_a_script()
            | {".cache/Hidden.sol": "contract Hidden {}\n", "notes/.Draft.sol": "contract Draft {}\n"},
        ),
        [],
    )
    assert doctor.wake_scope_problems(repo) == []


def test_wake_scope_follows_a_symlinked_directory(tmp_path):
    # wake's search follows a symlink to a directory, so Solidity reached through one is compiled
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "Linked.sol").write_text(_SOLIDITY_HEADER + "contract Linked {}\n")
    repo = _with_wake_excludes(_forge_project(tmp_path / "host", _used_by_a_test_and_a_script()), [])
    (repo / "linked").symlink_to(outside, target_is_directory=True)
    problems = doctor.wake_scope_problems(repo)
    assert len(problems) == 1
    assert _wake_scope_rows(problems[0]) == ["linked  1 file"]


def test_wake_scope_reads_the_directories_forge_builds_from_its_config(tmp_path):
    # which directories forge builds is forge's to say: with src = "contracts", src/ is no longer built
    repo = _with_wake_excludes(
        _forge_project(
            tmp_path / "host", {"contracts/A.sol": "contract A {}\n", "src/Stale.sol": "contract Stale {}\n"}
        ),
        [],
    )
    (repo / "foundry.toml").write_text('[profile.default]\nsrc = "contracts"\n')
    problems = doctor.wake_scope_problems(repo)
    assert len(problems) == 1
    assert _wake_scope_rows(problems[0]) == ["src  1 file"]


def test_wake_scope_names_the_shallowest_path_that_holds_no_forge_directory(tmp_path):
    # excluding a directory that holds one of forge's would hide that one from wake too, so the finding
    # names the path a level below it, or the file itself when the file sits directly beside forge's
    repo = _with_wake_excludes(
        _forge_project(
            tmp_path / "host",
            {
                "contracts/src/A.sol": "contract A {}\n",
                "contracts/legacy/Old.sol": "contract Old {}\n",
                "contracts/Loose.sol": "contract Loose {}\n",
            },
        ),
        [],
    )
    (repo / "foundry.toml").write_text('[profile.default]\nsrc = "contracts/src"\n')
    problems = doctor.wake_scope_problems(repo)
    assert len(problems) == 1
    assert _wake_scope_rows(problems[0]) == ["contracts/Loose.sol  1 file", "contracts/legacy     1 file"]


@pytest.mark.parametrize(
    ("wake_toml", "reported"),
    [
        (None, "wake.toml is missing"),
        ("[compiler.solc]\n", "does not set compiler.solc.exclude_paths"),
        ('[compiler.solc]\nexclude_paths = "lib"\n', "'lib'"),
        ("[compiler.solc]\nexclude_paths = [1]\n", "[1]"),
    ],
)
def test_wake_scope_reports_exclusions_it_cannot_read(tmp_path, wake_toml, reported):
    # without a list of paths what wake compiles is unknown, and wake's built-in default, used when the key
    # is absent, is wake's to change, so each is this check's finding rather than a guess
    repo = _forge_project(tmp_path / "host", _used_by_a_test_and_a_script())
    if wake_toml is not None:
        (repo / "wake.toml").write_text(wake_toml)
    problems = doctor.wake_scope_problems(repo)
    assert len(problems) == 1
    assert reported in problems[0]
    assert "doctor cannot tell which files wake compiles" in problems[0]


# ── remapping_detection_problems: forge uses only the remappings foundry.toml writes ──
#
# With auto_detect_remappings on, forge adds remappings it derives from the library directories it finds,
# nested ones inside dependencies included. Each test builds a project in tmp_path, so the value read is the
# one `forge config` resolves; the environment variable that overrides it is set or removed explicitly.
def _with_foundry_toml(repo: pathlib.Path, default_profile: str) -> pathlib.Path:
    (repo / "foundry.toml").write_text(f"[profile.default]\n{default_profile}")
    return repo


def test_remapping_detection_clean_when_forge_resolves_it_off(tmp_path, monkeypatch):
    monkeypatch.delenv("FOUNDRY_AUTO_DETECT_REMAPPINGS", raising=False)
    repo = _with_foundry_toml(
        _forge_project(tmp_path / "host", _used_by_a_test_and_a_script()), "auto_detect_remappings = false\n"
    )
    assert doctor.remapping_detection_problems(repo) == []


def test_remapping_detection_reported_at_forges_default(tmp_path, monkeypatch):
    # forge detects remappings unless told not to, so a foundry.toml that says nothing is a finding
    monkeypatch.delenv("FOUNDRY_AUTO_DETECT_REMAPPINGS", raising=False)
    repo = _with_foundry_toml(_forge_project(tmp_path / "host", _used_by_a_test_and_a_script()), "")
    problems = doctor.remapping_detection_problems(repo)
    assert len(problems) == 1
    assert "forge config gives auto_detect_remappings = true" in problems[0], problems[0]
    assert "Repair: set auto_detect_remappings = false in [profile.default] in foundry.toml" in problems[0], problems[0]


def test_remapping_detection_reads_what_forge_resolves_not_the_file(tmp_path, monkeypatch):
    # an environment variable overrides foundry.toml, and forge builds with what it resolves
    monkeypatch.setenv("FOUNDRY_AUTO_DETECT_REMAPPINGS", "true")
    repo = _with_foundry_toml(
        _forge_project(tmp_path / "host", _used_by_a_test_and_a_script()), "auto_detect_remappings = false\n"
    )
    problems = doctor.remapping_detection_problems(repo)
    assert len(problems) == 1
    assert "forge config gives auto_detect_remappings = true" in problems[0], problems[0]


def test_remapping_detection_reported_when_forge_does_not_report_it(tmp_path, monkeypatch):
    # a forge whose config does not carry the key leaves the question unanswered, which is a finding, not a pass
    monkeypatch.setattr(doctor, "forge_config", lambda repo_root: {})
    problems = doctor.remapping_detection_problems(tmp_path)
    assert len(problems) == 1
    assert "forge config does not give auto_detect_remappings" in problems[0], problems[0]


# ── bare_remapping_problems: no import goes through a bare src/, script/ or test/ path ──
#
# A bare path names a different file in each repository that compiles it, so no remapping may give one, with a
# context in front of it or without. Read from the lists the two files write: `forge config` leaves a bare
# remapping out of what it reports.
@pytest.mark.parametrize(
    ("foundry", "wake", "reported"),
    [
        ([], [], []),
        (["@own/=src/", "@own-test/=test/"], ["@own/=src/"], []),
        (["src/=src/"], [], ["foundry.toml: src/=src/"]),
        (["lib/dep/:script/=lib/dep/script/"], [], ["foundry.toml: lib/dep/:script/=lib/dep/script/"]),
        (
            ["src/=src/", "@own/=src/"],
            ["@own/=src/", "test/=lib/dep/test/", "script/=lib/dep/script/"],
            ["foundry.toml: src/=src/", "wake.toml: test/=lib/dep/test/", "wake.toml: script/=lib/dep/script/"],
        ),
    ],
    ids=["no remapping", "prefixed ones only", "a bare one", "a bare one under a context", "several, in both files"],
)
def test_bare_remappings_are_each_reported_with_the_file_that_lists_it(foundry, wake, reported):
    problems = doctor.bare_remapping_problems(foundry, wake)

    assert len(problems) == (1 if reported else 0), problems
    named = [line.strip() for line in problems[0].splitlines()[1:-1]] if problems else []
    assert named == reported, problems


def test_a_bare_remapping_finding_says_how_to_repair_it():
    problems = doctor.bare_remapping_problems(["src/=src/"], [])

    assert len(problems) == 1, problems
    assert problems[0].splitlines()[-1].strip().startswith("Repair: remove each one from the file that lists it"), (
        problems[0]
    )


# ── block_gas_limit_problems: a script's simulation keeps the block gas limit check ──
#
# disable_block_gas_limit in foundry.toml reaches every forge run, forge script included, whose simulation
# then no longer checks that each transaction fits a block. The test runs, which need the lift, ask for it on
# their command line. Read as remapping detection is: each test builds a project in tmp_path, so the
# value is the one `forge config` resolves, with the environment variable that overrides the file set or
# removed explicitly.
def test_block_gas_limit_clean_when_forge_keeps_the_check(tmp_path, monkeypatch):
    monkeypatch.delenv("FOUNDRY_DISABLE_BLOCK_GAS_LIMIT", raising=False)
    repo = _with_foundry_toml(_forge_project(tmp_path / "host", _used_by_a_test_and_a_script()), "")
    assert doctor.block_gas_limit_problems(repo) == []


def test_block_gas_limit_reported_when_the_file_lifts_it(tmp_path, monkeypatch):
    monkeypatch.delenv("FOUNDRY_DISABLE_BLOCK_GAS_LIMIT", raising=False)
    repo = _with_foundry_toml(
        _forge_project(tmp_path / "host", _used_by_a_test_and_a_script()), "disable_block_gas_limit = true\n"
    )
    problems = doctor.block_gas_limit_problems(repo)
    assert len(problems) == 1
    assert "forge config gives disable_block_gas_limit = true" in problems[0], problems[0]
    assert "Repair: remove disable_block_gas_limit from foundry.toml" in problems[0], problems[0]


def test_block_gas_limit_reads_what_forge_resolves_not_the_file(tmp_path, monkeypatch):
    # an environment variable lifts it for every forge run in that shell, forge script included
    monkeypatch.setenv("FOUNDRY_DISABLE_BLOCK_GAS_LIMIT", "true")
    repo = _with_foundry_toml(_forge_project(tmp_path / "host", _used_by_a_test_and_a_script()), "")
    problems = doctor.block_gas_limit_problems(repo)
    assert len(problems) == 1
    assert "forge config gives disable_block_gas_limit = true" in problems[0], problems[0]


def test_block_gas_limit_reported_when_forge_does_not_report_it(tmp_path, monkeypatch):
    # a forge whose config does not carry the key leaves the question unanswered, which is a finding, not a pass
    monkeypatch.setattr(doctor, "forge_config", lambda repo_root: {})
    problems = doctor.block_gas_limit_problems(tmp_path)
    assert len(problems) == 1
    assert "forge config does not give disable_block_gas_limit" in problems[0], problems[0]


# ── deny_warnings_problems: a build fails on a compiler warning ──
#
# The test runs pass their own --deny, so foundry.toml's `deny` reaches only a build made by hand and a
# script's build - where a warning would otherwise pass unseen. Read as the other settings are: from what
# `forge config` resolves, with the environment variable that overrides the file set or removed explicitly.
def test_deny_warnings_clean_when_forge_denies_them(tmp_path, monkeypatch):
    monkeypatch.delenv("FOUNDRY_DENY", raising=False)
    repo = _with_foundry_toml(_forge_project(tmp_path / "host", _used_by_a_test_and_a_script()), 'deny = "warnings"\n')
    assert doctor.deny_warnings_problems(repo) == []


def test_deny_warnings_reported_at_forges_default(tmp_path, monkeypatch):
    # forge lets a warning pass unless told otherwise, so a foundry.toml that says nothing is a finding
    monkeypatch.delenv("FOUNDRY_DENY", raising=False)
    repo = _with_foundry_toml(_forge_project(tmp_path / "host", _used_by_a_test_and_a_script()), "")
    problems = doctor.deny_warnings_problems(repo)
    assert len(problems) == 1
    assert 'forge config gives deny = "never"' in problems[0], problems[0]
    assert 'Repair: set deny = "warnings" in [profile.default] in foundry.toml' in problems[0], problems[0]


def test_deny_warnings_reads_what_forge_resolves_not_the_file(tmp_path, monkeypatch):
    monkeypatch.setenv("FOUNDRY_DENY", "never")
    repo = _with_foundry_toml(_forge_project(tmp_path / "host", _used_by_a_test_and_a_script()), 'deny = "warnings"\n')
    problems = doctor.deny_warnings_problems(repo)
    assert len(problems) == 1
    assert 'forge config gives deny = "never"' in problems[0], problems[0]


# ── compiler_cap_problems: the compiler cap is bao-base's ──
#
# Where no single version satisfies every file, forge splits a build and gives part of it the newest compiler
# installed. bao-base caps the compiler for every file, and a project that builds bao-base's sources caps it the same.
# Read from what `forge config` resolves in a project and in a bao-base, each built in tmp_path.
def _with_compiler_cap(repo: pathlib.Path, paths: str, version: str) -> pathlib.Path:
    return _with_foundry_toml(
        repo, f'\n[[profile.default.compilation_restrictions]]\npaths = "{paths}"\nversion = "{version}"\n'
    )


def test_compiler_cap_clean_when_the_project_caps_it_as_bao_base_does(tmp_path):
    bao_base = _with_compiler_cap(_forge_project(tmp_path / "bao-base", {}), "**/*.sol", "<=0.8.30")
    project = _with_compiler_cap(_forge_project(tmp_path / "host", {}), "**/*.sol", "<=0.8.30")
    assert doctor.compiler_cap_problems(project, bao_base) == []


def test_compiler_cap_reported_when_the_project_has_none(tmp_path):
    # the repair is bao-base's entry, with bao-base's version
    bao_base = _with_compiler_cap(_forge_project(tmp_path / "bao-base", {}), "**/*.sol", "<=0.8.30")
    project = _with_foundry_toml(_forge_project(tmp_path / "host", {}), "")
    problems = doctor.compiler_cap_problems(project, bao_base)
    assert len(problems) == 1
    assert "forge config gives no compiler cap for every file, where bao-base caps it at <=0.8.30" in problems[0], (
        problems[0]
    )
    assert '    paths = "**/*.sol"\n    version = "<=0.8.30"' in problems[0], problems[0]


def test_compiler_cap_reported_when_the_project_caps_it_at_another_version(tmp_path):
    bao_base = _with_compiler_cap(_forge_project(tmp_path / "bao-base", {}), "**/*.sol", "<=0.8.30")
    project = _with_compiler_cap(_forge_project(tmp_path / "host", {}), "**/*.sol", "<=0.8.33")
    problems = doctor.compiler_cap_problems(project, bao_base)
    assert len(problems) == 1
    assert (
        "forge config caps the compiler for every file at <=0.8.33, where bao-base caps it at <=0.8.30" in problems[0]
    ), problems[0]


def test_compiler_cap_counts_only_an_entry_for_every_file(tmp_path):
    # a cap on some paths leaves the compiler of every other file to forge
    bao_base = _with_compiler_cap(_forge_project(tmp_path / "bao-base", {}), "**/*.sol", "<=0.8.30")
    project = _with_compiler_cap(_forge_project(tmp_path / "host", {}), "src/**/*.sol", "<=0.8.30")
    problems = doctor.compiler_cap_problems(project, bao_base)
    assert len(problems) == 1
    assert "forge config gives no compiler cap for every file" in problems[0], problems[0]


def test_compiler_cap_reported_when_bao_base_has_none(tmp_path):
    # with nothing to compare the project with, the question is unanswered, which is a finding, not a pass
    bao_base = _with_foundry_toml(_forge_project(tmp_path / "host" / "lib" / "bao-base", {}), "")
    project = _with_compiler_cap(_forge_project(tmp_path / "host", {}), "**/*.sol", "<=0.8.30")
    problems = doctor.compiler_cap_problems(project, bao_base)
    assert len(problems) == 1
    assert (
        "forge config in bao-base (lib/bao-base) gives no compiler cap for every file, so doctor cannot tell which "
        "compiler bao-base's sources are tested with"
    ) in problems[0], problems[0]
    # the project repairs it by moving its bao-base, not by editing bao-base's files
    assert (
        "Repair: move lib/bao-base to a bao-base commit whose foundry.toml caps the compiler for every file"
        in (problems[0])
    ), problems[0]


def test_compiler_cap_in_bao_base_itself_reported_when_it_has_none(tmp_path):
    # bao-base's own run: the project is its own bao-base, and the repair is the entry itself
    repo = _with_foundry_toml(_forge_project(tmp_path / "bao-base", {}), "")
    problems = doctor.compiler_cap_problems(repo, repo)
    assert len(problems) == 1
    assert (
        "forge config gives no compiler cap for every file, so a build can give part of bao-base the newest "
        "compiler installed"
    ) in problems[0], problems[0]
    assert "Repair: in foundry.toml, after [profile.default]'s keys, add:" in problems[0], problems[0]
    assert '    [[profile.default.compilation_restrictions]]\n    paths = "**/*.sol"\n' in problems[0], problems[0]


def test_compiler_cap_reported_without_a_bao_base(tmp_path):
    project = _with_compiler_cap(_forge_project(tmp_path / "host", {}), "**/*.sol", "<=0.8.30")
    problems = doctor.compiler_cap_problems(project, None)
    assert len(problems) == 1
    assert "doctor finds no bao-base in this project" in problems[0], problems[0]


# ── foundry_lock_problems: no foundry.lock, in the index or on disk ──
#
# forge writes the lock when it installs: on `forge install` and `forge update`, which git's own commands replace
# here, and when build, test, coverage or script finds a dependency not checked out and installs it with every nested
# submodule. git leaves the lock as it was. Presence is the finding, whatever the lock says; the removal
# depends on what git knows of it, and git's update follows, to put back any folder forge moved.
def _with_tracked_lock(repo: pathlib.Path) -> pathlib.Path:
    (repo / "foundry.lock").write_text("{}")
    _git(repo, "add", "foundry.lock")
    _git(repo, "commit", "-qm", "lock")
    return repo


def test_lock_none_when_absent(tmp_path):
    assert doctor.foundry_lock_problems(_init_repo(tmp_path / "host")) == []


def test_a_tracked_lock_is_removed_with_git_rm(tmp_path):
    problems = doctor.foundry_lock_problems(_with_tracked_lock(_init_repo(tmp_path / "host")))
    assert len(problems) == 1
    assert problems[0].startswith("git tracks foundry.lock"), problems[0]
    assert "Repair: git rm foundry.lock, then git dep update" in problems[0], problems[0]


def test_a_tracked_lock_deleted_from_the_working_tree_is_still_a_finding(tmp_path):
    # the index still holds it, so the next checkout brings it back; git rm records the deletion
    repo = _with_tracked_lock(_init_repo(tmp_path / "host"))
    (repo / "foundry.lock").unlink()
    problems = doctor.foundry_lock_problems(repo)
    assert len(problems) == 1
    assert problems[0].startswith("git tracks foundry.lock, and the working tree does not have it"), problems[0]
    assert "Repair: git rm foundry.lock (this records the deletion), then git dep update" in problems[0], problems[0]


def test_an_untracked_lock_is_deleted(tmp_path):
    repo = _init_repo(tmp_path / "host")
    (repo / "foundry.lock").write_text("{}")
    problems = doctor.foundry_lock_problems(repo)
    assert len(problems) == 1
    assert problems[0].startswith("foundry.lock is in the working tree, and git does not track it"), problems[0]
    assert "Repair: rm foundry.lock, then git dep update" in problems[0], problems[0]


# ── inline_config_problems: no test sets its own fuzz or invariant parameters ──
#
# A `forge-config:` comment is applied last, for that test alone, over foundry.toml, the environment and the
# command line - so it replaces what yarn test, gas and coverage chose: the fuzz seed and runs, and the
# invariant settings. A setting that is the test's own, allow_internal_expect_revert, is not the runs' to
# choose and is left alone.
def test_inline_config_clean_without_forge_config_lines(tmp_path):
    repo = _forge_project(tmp_path / "host", _used_by_a_test_and_a_script())
    assert doctor.inline_config_problems(repo) == []


def test_inline_config_leaves_a_tests_own_setting_alone(tmp_path):
    repo = _forge_project(
        tmp_path / "host",
        _used_by_a_test_and_a_script()
        | {"test/B.t.sol": "/// forge-config: default.allow_internal_expect_revert = true\ncontract BTest {}\n"},
    )
    assert doctor.inline_config_problems(repo) == []


@pytest.mark.parametrize(
    "line",
    [
        "/// forge-config: default.invariant.fail-on-revert = true",
        "/// forge-config: default.invariant.fail-on-revert = false",
        "// forge-config: default.fuzz.runs = 10000",
        "/// forge-config: ci.fuzz.seed = 42",
        "/// forge-config: default.invariant.depth = 32",
    ],
)
def test_inline_config_reports_a_run_parameter_set_in_a_test(tmp_path, line):
    # any value is a finding: the run chose, and the line replaces its choice for this test
    repo = _forge_project(
        tmp_path / "host", _used_by_a_test_and_a_script() | {"test/B.t.sol": f"{line}\ncontract BTest {{}}\n"}
    )
    problems = doctor.inline_config_problems(repo)
    assert len(problems) == 1
    assert f"test/B.t.sol:3  {line.split(': ', 1)[1]}" in problems[0], problems[0]
    assert "Repair: delete each line" in problems[0], problems[0]


def test_inline_config_lists_every_line_in_test_and_script_sources(tmp_path):
    repo = _forge_project(
        tmp_path / "host",
        _used_by_a_test_and_a_script()
        | {
            "test/B.t.sol": (
                "/// forge-config: default.fuzz.runs = 10000\n"
                "contract BTest {\n"
                "    /// forge-config: default.fuzz.seed = 1\n"
                "    function testFuzz(uint256) public {}\n"
                "}\n"
            ),
            "script/C.t.sol": "/// forge-config: default.invariant.runs = 5\ncontract CTest {}\n",
        },
    )
    problems = doctor.inline_config_problems(repo)
    assert len(problems) == 1
    assert "script/C.t.sol:3  default.invariant.runs = 5" in problems[0], problems[0]
    assert "test/B.t.sol:3  default.fuzz.runs = 10000" in problems[0], problems[0]
    assert "test/B.t.sol:5  default.fuzz.seed = 1" in problems[0], problems[0]


# ── fork_endpoint_problems: every endpoint a fork names is in foundry.toml ──
#
# A test or script names the endpoint of a fork it creates by the alias of an entry in [rpc_endpoints]: the form
# that gives the fork the entry's retries (bug-reports/foundry-1-9-0-cheatcode-fork-retry-settings.md), and one
# forge fails the test at the fork's creation when no entry has the alias. The aliases are read where they are
# named: the source, test and script directories, and the bao-base test helpers a project's tests inherit. Each
# test builds a project in tmp_path, so the entries are the ones `forge config` resolves; a test gives the project
# no bao-base, and so no inherited helpers, unless it is about them, so the project's own naming is what is judged.
def _with_rpc_endpoints(repo: pathlib.Path, entries: str) -> pathlib.Path:
    (repo / "foundry.toml").write_text(f"[profile.default]\n\n[rpc_endpoints]\n{entries}")
    return repo


def test_fork_endpoints_clean_when_nothing_forks(tmp_path):
    repo = _with_rpc_endpoints(_forge_project(tmp_path / "host", _used_by_a_test_and_a_script()), "")
    assert doctor.fork_endpoint_problems(repo, None) == []


def test_fork_endpoints_clean_when_every_alias_named_has_an_entry(tmp_path):
    repo = _with_rpc_endpoints(
        _forge_project(
            tmp_path / "host",
            _used_by_a_test_and_a_script()
            | {
                "test/B.t.sol": 'contract BTest { function setUp() public { vm.createSelectFork("mainnet", 1); } }\n',
                "script/C.s.sol": 'contract C { function run() public { vm.createFork("local"); } }\n',
            },
        ),
        'mainnet = "http://127.0.0.1:1"\nlocal = "http://127.0.0.1:2"\n',
    )
    assert doctor.fork_endpoint_problems(repo, None) == []


def test_fork_endpoints_report_each_line_naming_an_alias_without_an_entry(tmp_path):
    repo = _with_rpc_endpoints(
        _forge_project(
            tmp_path / "host",
            _used_by_a_test_and_a_script()
            | {
                "test/B.t.sol": (
                    "contract BTest {\n"
                    '    function setUp() public { vm.createSelectFork("mainnet", 1); }\n'
                    '    function test() public { vm.createFork("arbitrum"); createSelectForkAtTransaction("mainnet", h); }\n'
                    "}\n"
                ),
                "script/C.s.sol": 'contract C { function run() public { vm.rpcUrl("local"); } }\n',
            },
        ),
        'local = "http://127.0.0.1:2"\n',
    )
    problems = doctor.fork_endpoint_problems(repo, None)
    assert len(problems) == 1
    assert 'test/B.t.sol:4  "mainnet"' in problems[0], problems[0]
    assert 'test/B.t.sol:5  "arbitrum"' in problems[0], problems[0]
    assert 'test/B.t.sol:5  "mainnet"' in problems[0], problems[0]
    assert "script/C.s.sol" not in problems[0], problems[0]
    assert "Repair: add an entry for each alias to [rpc_endpoints] in foundry.toml" in problems[0], problems[0]


def test_fork_endpoints_leave_a_literal_url_alone(tmp_path):
    # a URL names no entry: the fork gets forge's defaults, which is its author's choice, not a missing entry
    repo = _with_rpc_endpoints(
        _forge_project(
            tmp_path / "host",
            _used_by_a_test_and_a_script()
            | {
                "test/B.t.sol": 'contract BTest { function setUp() public { vm.createSelectFork("http://127.0.0.1:1"); } }\n'
            },
        ),
        "",
    )
    assert doctor.fork_endpoint_problems(repo, None) == []


def test_fork_endpoints_count_an_entry_in_table_form_whose_url_is_an_unset_variable(tmp_path, monkeypatch):
    # an entry carrying retries is a table, and its URL is read from the environment at the fork's creation: the
    # alias is there for forge whether or not the variable is set, as a project's are without its .env
    monkeypatch.delenv("DOCTOR_TEST_UNSET_RPC_URL", raising=False)
    repo = _with_rpc_endpoints(
        _forge_project(
            tmp_path / "host",
            _used_by_a_test_and_a_script()
            | {"test/B.t.sol": 'contract BTest { function setUp() public { vm.createSelectFork("mainnet", 1); } }\n'},
        ),
        'mainnet = { endpoint = "${DOCTOR_TEST_UNSET_RPC_URL}", retries = 2, retry_backoff = 100 }\n',
    )
    assert doctor.fork_endpoint_problems(repo, None) == []


def test_fork_endpoints_include_the_helpers_a_projects_tests_inherit(tmp_path):
    # BaoForkTest.forkMainnetWithBaoFactory and NodeCheck's reference block name their endpoint in bao-base's fork
    # helpers, which a project's tests and checks compile, so a project forking nowhere in its own sources still needs
    # that entry
    repo = _with_rpc_endpoints(_forge_project(tmp_path / "host", _used_by_a_test_and_a_script()), "")
    problems = doctor.fork_endpoint_problems(repo, BAO_BASE)
    assert len(problems) == 1
    assert "test/BaoForkTest.sol:" in problems[0], problems[0]
    assert "script/snap/NodeCheck.sol:" in problems[0], problems[0]
    assert '"mainnet"' in problems[0], problems[0]
    assert doctor.fork_endpoint_problems(_with_rpc_endpoints(repo, 'mainnet = "http://127.0.0.1:1"\n'), BAO_BASE) == []


# ── every fork in test code is at a registered block ───────────────────────────────────────────────────
# ForkBlockRegistry's createFork and createSelectFork take a fork only at a block or transaction the repo's fork-block
# registry holds, and a cheatcode fork in the test directory bypasses the registry. A repo adds an entry with each
# ForkBlock("<name>", ...) its blocks contract writes under the script directory. Each test builds a project in
# tmp_path.
_A_TEST_FORKING_THROUGH_BAOTEST = {
    "test/B.t.sol": 'contract BTest { function setUp() public { createSelectForkAtTransaction("mainnet", h); } }\n'
}


def _blocks_contract(entries: int, transactions: int = 0) -> str:
    """A blocks contract adding `entries` blocks and `transactions` transactions to the registry, one per line."""
    lines = [f'        entries[{i}] = ForkBlock("b{i}", {i + 1}, bytes32(0));' for i in range(entries)]
    lines += [
        f'        entries[{entries + i}] = ForkBlock("t{i}", 0, bytes32(uint256({i + 1})));'
        for i in range(transactions)
    ]
    return "contract BlocksContract {\n    function _forkBlocks() {\n" + "\n".join(lines) + "\n    }\n}\n"


def test_fork_blocks_count_clean_when_the_repo_adds_none(tmp_path):
    repo = _forge_project(tmp_path / "host", _used_by_a_test_and_a_script())
    assert doctor.fork_blocks_count_problems(repo) == []


def test_fork_blocks_count_clean_with_eight_entries_in_two_files_a_transaction_counting_as_one(tmp_path):
    repo = _forge_project(
        tmp_path / "host",
        _used_by_a_test_and_a_script()
        | {"script/BlocksA.sol": _blocks_contract(5, 1), "script/deep/BlocksB.sol": _blocks_contract(2)},
    )
    assert doctor.fork_blocks_count_problems(repo) == []


def test_fork_blocks_count_report_nine_entries_naming_each_file(tmp_path):
    repo = _forge_project(
        tmp_path / "host",
        _used_by_a_test_and_a_script()
        | {"script/BlocksA.sol": _blocks_contract(6, 1), "script/deep/BlocksB.sol": _blocks_contract(2)},
    )
    problems = doctor.fork_blocks_count_problems(repo)
    assert len(problems) == 1
    assert (
        "The repo adds 9 blocks and transactions to the fork-block registry, in script/BlocksA.sol (7), "
        "script/deep/BlocksB.sol (2); doctor's limit is 8." in problems[0]
    ), problems[0]


def test_fork_blocks_count_leaves_out_comment_lines_and_files_outside_the_script_directory(tmp_path):
    # a documentation line naming an entry adds none, and neither does a parent's registry under lib/ nor a test's
    # fixture registry under test/
    comments = (
        '// entries[0] = ForkBlock("a", 1, bytes32(0));\n/// ForkBlock("b", 2, bytes32(0))\n * ForkBlock("c", 3)\n'
    )
    repo = _forge_project(
        tmp_path / "host",
        _used_by_a_test_and_a_script()
        | {
            "script/Blocks.sol": _blocks_contract(8) + comments,
            "lib/parent/script/ParentBlocks.sol": _blocks_contract(9),
            "test/Fixture.t.sol": _blocks_contract(9),
        },
    )
    assert doctor.fork_blocks_count_problems(repo) == []


def test_fork_cheatcodes_clean_when_every_fork_goes_through_baotest(tmp_path):
    repo = _forge_project(tmp_path / "host", _used_by_a_test_and_a_script() | _A_TEST_FORKING_THROUGH_BAOTEST)
    assert doctor.fork_cheatcode_problems(repo) == []


def test_fork_cheatcodes_report_each_cheatcode_fork_in_the_test_directory(tmp_path):
    # the test directory only: a campaign under script/ forks the chain's head, or a capture's block, by the cheatcode
    repo = _forge_project(
        tmp_path / "host",
        _used_by_a_test_and_a_script()
        | {
            "test/B.t.sol": (
                "contract BTest {\n"
                '    function setUp() public { vm.createSelectFork("mainnet", 1); }\n'
                '    function test() public { _vm.createFork("mainnet"); createSelectFork("mainnet"); }\n'
                "    function testRoll() public { vm.rollFork(2); }\n"
                "}\n"
            ),
            "script/verify/C.t.sol": 'contract C { function setUp() public { vm.createSelectFork("mainnet"); } }\n',
        },
    )
    problems = doctor.fork_cheatcode_problems(repo)
    assert len(problems) == 1
    assert "test/B.t.sol:4  vm.createSelectFork" in problems[0], problems[0]
    assert "test/B.t.sol:5  _vm.createFork" in problems[0], problems[0]
    assert "test/B.t.sol:6  vm.rollFork" in problems[0], problems[0]
    assert "script/" not in problems[0], problems[0]
    assert "Repair: take the fork through ForkBlockRegistry's createFork or createSelectFork" in problems[0], problems[
        0
    ]


# ── ruff's settings extend bao-base's ──────────────────────────────────────────────────────────────────


def _consumer(tmp_path: pathlib.Path, pyproject: str | None) -> pathlib.Path:
    """A repository declaring bao-base at lib/bao-base, as a consumer does, with `pyproject` as its pyproject.toml."""
    repo = tmp_path / "consumer"
    (repo / "lib").mkdir(parents=True)
    (repo / "lib" / "bao-base").symlink_to(BAO_BASE, target_is_directory=True)
    (repo / ".gitmodules").write_text(
        '[submodule "lib/bao-base"]\n\tpath = lib/bao-base\n\turl = https://github.com/baofinance/bao-base.git\n'
    )
    if pyproject is not None:
        (repo / "pyproject.toml").write_text(pyproject)
    return repo


def test_ruff_settings_that_extend_bao_bases_pass(tmp_path):
    repo = _consumer(tmp_path, '[project]\nname = "consumer"\n\n[tool.ruff]\nextend = "lib/bao-base/pyproject.toml"\n')

    assert doctor.ruff_settings_problems(repo, repo / "lib" / "bao-base") == []


def test_no_ruff_settings_name_the_lines_to_add(tmp_path):
    # A pyproject.toml without [tool.ruff] is not ruff's: ruff passes over it, so there are no settings to extend.
    repo = _consumer(tmp_path, '[project]\nname = "consumer"\n')

    assert doctor.ruff_settings_problems(repo, repo / "lib" / "bao-base") == [
        "This repository has no ruff settings: no .ruff.toml, no ruff.toml and no [tool.ruff] in pyproject.toml.\n"
        '  Repair: add [tool.ruff] to pyproject.toml, with extend = "lib/bao-base/pyproject.toml"'
    ]


def test_ruff_settings_that_extend_nothing_name_the_line_to_add(tmp_path):
    repo = _consumer(tmp_path, '[project]\nname = "consumer"\n\n[tool.ruff]\nline-length = 100\n')

    assert doctor.ruff_settings_problems(repo, repo / "lib" / "bao-base") == [
        "[tool.ruff] in pyproject.toml does not extend bao-base's ruff settings.\n"
        '  Repair: add extend = "lib/bao-base/pyproject.toml" to [tool.ruff] in pyproject.toml'
    ]


def test_ruff_settings_that_extend_another_file_say_where_it_leads(tmp_path):
    repo = _consumer(tmp_path, '[tool.ruff]\nextend = "shared/ruff.toml"\n')

    assert doctor.ruff_settings_problems(repo, repo / "lib" / "bao-base") == [
        f'[tool.ruff] in pyproject.toml extends "shared/ruff.toml", which leads to {repo.resolve()}/shared/ruff.toml, '
        f"not to bao-base's {BAO_BASE / 'pyproject.toml'}.\n"
        '  Repair: set extend = "lib/bao-base/pyproject.toml" in [tool.ruff] in pyproject.toml'
    ]


def test_ruff_reads_ruff_toml_before_pyproject_toml(tmp_path):
    # ruff takes the first of .ruff.toml, ruff.toml and pyproject.toml in a folder, so the pyproject's extend is
    # never read here.
    repo = _consumer(tmp_path, '[tool.ruff]\nextend = "lib/bao-base/pyproject.toml"\n')
    (repo / "ruff.toml").write_text("line-length = 100\n")

    assert doctor.ruff_settings_problems(repo, repo / "lib" / "bao-base") == [
        "ruff.toml does not extend bao-base's ruff settings.\n"
        '  Repair: add extend = "lib/bao-base/pyproject.toml" to ruff.toml'
    ]


def test_bao_base_itself_has_nothing_to_extend(tmp_path):
    assert doctor.ruff_settings_problems(BAO_BASE, BAO_BASE) == []


# ── .claude/rules/bao-base links to bao-base's rules ────────────────────────────────────────────────────
#
# Claude Code measures a rule's `paths` from the folder that holds the rule's .claude folder, so bao-base's rules
# reach a project's files only through a link in the project's own .claude/rules. The link's text is what git
# commits, so the text is what each clone gets.

_RULES_LINK = ".claude/rules/bao-base"
_RULES_TARGET = "../../lib/bao-base/.claude/rules"


def _rules_consumer(tmp_path: pathlib.Path) -> pathlib.Path:
    """A git repository declaring bao-base at lib/bao-base, as `_consumer` builds it, with no .claude folder."""
    repo = _consumer(tmp_path, None)
    _git(repo, "init", "-q")
    return repo


def _with_rules_link(repo: pathlib.Path, target: str) -> None:
    (repo / ".claude" / "rules").mkdir(parents=True)
    (repo / _RULES_LINK).symlink_to(target)


def test_a_committed_rules_link_to_bao_bases_rules_passes(tmp_path):
    # The link git tracks, with the text that reaches bao-base's rules from the project's .claude/rules.
    repo = _rules_consumer(tmp_path)
    _with_rules_link(repo, _RULES_TARGET)
    _git(repo, "add", _RULES_LINK)

    assert doctor.claude_rules_link_problems(repo, repo / "lib" / "bao-base") == []


def test_bao_base_itself_needs_no_rules_link():
    # bao-base's rules are in its own .claude/rules, measured from bao-base's own folder.
    assert doctor.claude_rules_link_problems(BAO_BASE, BAO_BASE) == []


def test_a_bao_base_without_rules_is_reported(tmp_path):
    # A link to a folder that is not there is an error to Claude Code, so the missing folder is the finding.
    repo = _rules_consumer(tmp_path)
    (repo / "lib" / "bao-base").unlink()
    (repo / "lib" / "bao-base").mkdir()

    assert doctor.claude_rules_link_problems(repo, repo / "lib" / "bao-base") == [
        f"lib/bao-base has no .claude/rules for {_RULES_LINK} to link to."
    ]


def test_no_rules_link_names_the_commands_to_add_it(tmp_path):
    # With no link, Claude Code gives the project's files none of bao-base's rules.
    repo = _rules_consumer(tmp_path)

    assert doctor.claude_rules_link_problems(repo, repo / "lib" / "bao-base") == [
        f"There is no {_RULES_LINK}, so Claude Code gives this repository's files none of bao-base's rules.\n"
        f"  Repair: mkdir -p .claude/rules && ln -s {_RULES_TARGET} {_RULES_LINK} && git add {_RULES_LINK}"
    ]


@pytest.mark.parametrize("kind", ["folder", "file"])
def test_a_folder_in_place_of_the_rules_link_is_reported(tmp_path, kind):
    # A copy in place of the link is read as rules of the project's own, which stay as they are when bao-base's change.
    repo = _rules_consumer(tmp_path)
    if kind == "folder":
        (repo / _RULES_LINK).mkdir(parents=True)
    else:
        _write_files(repo, {_RULES_LINK: "a rule\n"})

    assert doctor.claude_rules_link_problems(repo, repo / "lib" / "bao-base") == [
        f"{_RULES_LINK} is a {kind}, not a link, so it does not change with bao-base's .claude/rules.\n"
        f"  Repair: rm -r {_RULES_LINK} && ln -s {_RULES_TARGET} {_RULES_LINK} && git add {_RULES_LINK}"
    ]


def test_a_rules_link_elsewhere_names_where_it_links(tmp_path):
    # An absolute link reaches bao-base's rules on this computer only: the text is judged, not where it leads.
    repo = _rules_consumer(tmp_path)
    elsewhere = str(BAO_BASE / ".claude" / "rules")
    _with_rules_link(repo, elsewhere)
    _git(repo, "add", _RULES_LINK)

    assert doctor.claude_rules_link_problems(repo, repo / "lib" / "bao-base") == [
        f"{_RULES_LINK} links to {elsewhere}, not to {_RULES_TARGET}.\n"
        f"  Repair: ln -sfn {_RULES_TARGET} {_RULES_LINK} && git add {_RULES_LINK}"
    ]


def test_an_untracked_rules_link_is_reported(tmp_path):
    # A link git does not track is on this computer only.
    repo = _rules_consumer(tmp_path)
    _with_rules_link(repo, _RULES_TARGET)

    assert doctor.claude_rules_link_problems(repo, repo / "lib" / "bao-base") == [
        f"git does not track {_RULES_LINK}, so no other clone has it.\n  Repair: git add {_RULES_LINK}"
    ]


@pytest.mark.parametrize("state", ["absent", "folder", "elsewhere", "untracked"])
def test_each_rules_link_repair_leaves_no_finding(tmp_path, state):
    # Each repair, run as printed in the repository's folder, leaves the link alone in git's index. The folder's
    # files are tracked, so its repair takes them out of the index too.
    repo = _rules_consumer(tmp_path)
    if state == "folder":
        _write_files(repo, {f"{_RULES_LINK}/solidity.md": "a rule\n"})
        _git(repo, "add", _RULES_LINK)
    elif state == "elsewhere":
        _with_rules_link(repo, str(BAO_BASE / ".claude" / "rules"))
        _git(repo, "add", _RULES_LINK)
    elif state == "untracked":
        _with_rules_link(repo, _RULES_TARGET)
    (problem,) = doctor.claude_rules_link_problems(repo, repo / "lib" / "bao-base")

    subprocess.run(["bash", "-c", problem.split("  Repair: ", 1)[1]], cwd=repo, check=True)

    assert doctor.claude_rules_link_problems(repo, repo / "lib" / "bao-base") == []
    index = subprocess.run(
        ["git", "-C", str(repo), "ls-files", "--stage", "--", ".claude"], capture_output=True, text=True, check=True
    ).stdout
    assert [(line.split()[0], line.split("\t")[1]) for line in index.splitlines()] == [("120000", _RULES_LINK)]


# ── a project is compared with its own bao-base ────────────────────────────────────────────────────────
#
# Six checks compare a project with bao-base's files: its copied workflows, its editor and ruff settings, its link to
# bao-base's rules, and the two fork checks, through the test helpers its tests inherit. Checked with -C the project is
# another copy's - harbor-yield's doctor checking lib/harbor - so each check reads the bao-base the project declares,
# not the copy doctor runs from. Each test builds its project in tmp_path, so the copy running is never the project's.

_NO_BAO_BASE = "This repository is not bao-base and has no bao-base submodule"


def _write_files(root: pathlib.Path, files: dict[str, str]) -> None:
    for path, body in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(body)


def test_doctor_compares_a_project_with_its_own_bao_base(tmp_path):
    bao_base = _init_repo(tmp_path / "bao-base")
    _write_files(
        bao_base,
        {
            ".claude/rules/solidity.md": "a rule\n",
            ".github/workflows/ci.yml": "jobs:\n  test:\n    steps:\n      - uses: ./.github/actions/test\n",
            ".vscode/settings.json": json.dumps(
                {"[python]": {"editor.defaultFormatter": "charliermarsh.ruff"}, "ruff.path": ["bin/ruff"]}
            ),
            "pyproject.toml": "[tool.ruff]\nline-length = 120\n",
            "test/BaoForkTest.sol": (
                'contract BaoForkTest { function f() internal { vm.createSelectFork("fixture-endpoint"); } }\n'
            ),
        },
    )
    _git(bao_base, "add", "-A")
    _git(bao_base, "commit", "-qm", "bao-base")
    project = _init_repo(tmp_path / "project")
    _submodule_at(project, bao_base, "lib/bao-base")
    _write_files(
        project,
        {
            ".github/workflows/ci.yml": "jobs:\n  test:\n    steps:\n      - uses: ./lib/bao-base/.github/actions/test\n",
            ".vscode/settings.json": json.dumps(
                {"[python]": {"editor.defaultFormatter": "charliermarsh.ruff"}, "ruff.path": ["lib/bao-base/bin/ruff"]}
            ),
            "pyproject.toml": '[tool.ruff]\nextend = "lib/bao-base/pyproject.toml"\n',
        },
    )
    _with_rules_link(project, _RULES_TARGET)
    _git(project, "add", _RULES_LINK)

    found = _found(project)

    assert found["workflows copied from bao-base match their originals"] == []
    assert found[".vscode/settings.json uses bao-base's Python environment, ruff and taplo rules"] == []
    assert found["ruff's settings extend bao-base's"] == []
    assert found[".claude/rules/bao-base links to bao-base's rules"] == []
    endpoints = "\n".join(found["every endpoint a fork names is in foundry.toml"])
    assert 'lib/bao-base/test/BaoForkTest.sol:1  "fixture-endpoint"' in endpoints, endpoints
    assert '"mainnet"' not in endpoints, "the running copy's BaoForkTest is not the project's"
    # the running copy caps the compiler; the project's bao-base has no foundry.toml, so no cap
    cap = "\n".join(found["the compiler cap is bao-base's"])
    assert "forge config in bao-base (lib/bao-base) gives no compiler cap for every file" in cap, cap


def test_a_project_declaring_no_bao_base_is_told_so_by_each_check_that_compares_with_it(tmp_path):
    # doctor -C on a dependency that does not use bao-base: there is nothing to compare its workflows and settings
    # with, which each of those checks says, and its tests inherit no helpers to read forks from.
    project = _init_repo(tmp_path / "project")
    _write_files(
        project,
        {".github/workflows/ci.yml": "jobs: {}\n", ".vscode/settings.json": "{}\n", "pyproject.toml": "[tool.ruff]\n"},
    )

    found = _found(project)

    for name in (
        "workflows copied from bao-base match their originals",
        ".vscode/settings.json uses bao-base's Python environment, ruff and taplo rules",
        "ruff's settings extend bao-base's",
        ".claude/rules/bao-base links to bao-base's rules",
    ):
        assert len(found[name]) == 1 and found[name][0].startswith(_NO_BAO_BASE), (name, found[name])
    assert found["every endpoint a fork names is in foundry.toml"] == []


# Editor settings that cannot be parsed are one finding, where the parser stopped, as `<file>:<line>`, which VS Code's
# terminal opens at the line.
def test_editor_settings_that_cannot_be_parsed_are_named_with_the_line(tmp_path):
    project = tmp_path / "project"
    bao_base = project / "lib" / "bao-base"
    _write_files(bao_base, {".vscode/settings.json": "{}\n"})
    _write_files(project, {".vscode/settings.json": '{\n  // the formatter\n  "ruff.path" []\n}\n'})

    assert doctor.vscode_settings_problems(project, bao_base) == [
        f'{project}/.vscode/settings.json:3: not valid JSON5: Unexpected "[" at column 15'
    ]


# The editor settings give Even Better TOML bao-base's taplo rules, `evenBetterToml.rules`, as they give it bao-base's
# ruff settings: the same value as bao-base's own settings. A project without the setting, or with other rules, is told
# which, and what bao-base's are.
def test_the_editor_settings_give_bao_bases_taplo_rules(tmp_path):
    key = "evenBetterToml.rules"
    rules = [{"include": ["**/*.approved.toml"], "formatting": {"array_auto_expand": False}}]
    other = [{"include": ["**/*.approved.toml"], "formatting": {"array_auto_expand": True}}]
    project = tmp_path / "project"
    bao_base = project / "lib" / "bao-base"
    python = {"[python]": {"editor.defaultFormatter": "charliermarsh.ruff"}}
    _write_files(bao_base, {".vscode/settings.json": json.dumps({**python, "ruff.path": ["bin/ruff"], key: rules})})
    ruff = {**python, "ruff.path": ["lib/bao-base/bin/ruff"]}

    for setting, expected in (
        ({key: rules}, []),
        ({}, [f'"{key}" is not set, but bao-base has {rules!r}']),
        ({key: other}, [f'"{key}" is {other!r}, but bao-base has {rules!r}']),
    ):
        _write_files(project, {".vscode/settings.json": json.dumps({**ruff, **setting})})
        assert doctor.vscode_settings_problems(project, bao_base) == expected, setting


# The editor's Python is bao-base's environment, the one bao-base's scripts run in, as its ruff is bao-base's ruff: a
# project reaches it through lib/bao-base/. Each environment's python is a link to the one uv Python they all share, so
# a project's own environment, on that same Python, does not pass for bao-base's. The path starts with
# ${workspaceFolder}/: VS Code also reads the setting outside any project, where it reports a path without the variable
# as one it cannot resolve.
def test_the_editor_python_is_bao_bases_environment(tmp_path):
    key = "python.defaultInterpreterPath"
    project = tmp_path.resolve() / "project"
    bao_base = project / "lib" / "bao-base"
    _write_files(tmp_path / "uv-python", {"bin/python3": ""})
    for environment in (bao_base / ".venv", project / ".venv"):
        (environment / "bin").mkdir(parents=True)
        (environment / "bin" / "python").symlink_to(tmp_path / "uv-python" / "bin" / "python3")
    python = {"[python]": {"editor.defaultFormatter": "charliermarsh.ruff"}}
    from_the_folder = "${workspaceFolder}/.venv/bin/python"
    _write_files(
        bao_base, {".vscode/settings.json": json.dumps({**python, "ruff.path": ["bin/ruff"], key: from_the_folder})}
    )
    ruff = {**python, "ruff.path": ["lib/bao-base/bin/ruff"]}
    bao_bases = [str(bao_base / ".venv" / "bin" / "python")]
    own = [str(project / ".venv" / "bin" / "python")]

    for setting, expected in (
        ({key: "${workspaceFolder}/lib/bao-base/.venv/bin/python"}, []),
        ({}, [f"\"{key}\" is not set, but bao-base has '{from_the_folder}'"]),
        (
            {key: from_the_folder},
            [
                f"\"{key}\" is '{from_the_folder}', which leads to {own}. bao-base has '{from_the_folder}', which "
                f"leads to {bao_bases}"
            ],
        ),
        (
            {key: "lib/bao-base/.venv/bin/python"},
            [f"\"{key}\" is 'lib/bao-base/.venv/bin/python', which does not start with '${{workspaceFolder}}/'"],
        ),
    ):
        _write_files(project, {".vscode/settings.json": json.dumps({**ruff, **setting})})
        assert doctor.vscode_settings_problems(project, bao_base) == expected, setting


# ── -C/--root: doctor typed as if in another folder ────────────────────────────────────────────────────
#
# `yarn doctor -C <path>` checks the project at <path> as if doctor were typed there, with this repository's copy of
# doctor: harbor-yield's doctor checking lib/harbor. <path> is read from the folder typed in, as git reads its -C, and
# the commands doctor prints are for typing in <path>. The flag is `--root`, with `-C` as its alias. build_checks is
# replaced by a recorder, so what is asserted is which project doctor checks, which remappings it reads there, and
# where its commands are typed.


def _configured(repo: pathlib.Path, remapping: str) -> pathlib.Path:
    """`repo` given the foundry.toml and wake.toml doctor reads, each listing `remapping`, and a file `commit_in`
    changes, all committed."""
    (repo / "foundry.toml").write_text(f'[profile.default]\nlibs = ["lib"]\nremappings = ["{remapping}"]\n')
    (repo / "wake.toml").write_text(f'[compiler.solc]\nremappings = ["{remapping}"]\n')
    (repo / "a.txt").write_text("a\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "configured")
    return repo


def _main_folder_with_a_dependency(tmp_path: pathlib.Path) -> pathlib.Path:
    """A project with its dependency checked out at lib/dep, each listing a remapping of its own."""
    dependency = _configured(_init_repo(tmp_path / "dep"), "dep-only/=src/")
    host = _configured(_init_repo(tmp_path / "host"), "host-only/=src/")
    _submodule_at(host, dependency, "lib/dep")
    return host.resolve()


def _recording_checks(monkeypatch, heres: list | None = None) -> list[tuple[pathlib.Path, list[str], list[str]]]:
    """build_checks replaced by one finding nothing, recording each (project, foundry, wake remappings) it is given,
    and into `heres`, when given, where its commands are typed."""
    checked: list[tuple[pathlib.Path, list[str], list[str]]] = []

    def record(repo_root, foundry_remappings, wake_remappings, unused_files, here):
        checked.append((repo_root, foundry_remappings, wake_remappings))
        if heres is not None:
            heres.append(here)
        return []

    monkeypatch.setattr(doctor, "build_checks", record)
    return checked


def _run_doctor(monkeypatch, where: pathlib.Path, *arguments: str) -> int | None:
    """doctor's command line, typed in `where` with `arguments`, as it is run when yarn does not run it; its exit
    status."""
    monkeypatch.chdir(where)
    monkeypatch.delenv("INIT_CWD", raising=False)
    monkeypatch.setattr(sys, "argv", ["doctor", *arguments])
    return doctor.main()


def test_doctor_minus_c_checks_the_project_at_the_path_as_if_typed_there(tmp_path, monkeypatch):
    # The project checked, the remappings read and the folder the commands are typed in are lib/dep's; without the
    # flag they are the main folder's.
    host = _main_folder_with_a_dependency(tmp_path)
    dep = host / "lib" / "dep"
    heres: list = []
    checked = _recording_checks(monkeypatch, heres)

    _run_doctor(monkeypatch, host, "--root", "lib/dep")
    _run_doctor(monkeypatch, host)

    assert checked == [
        (dep, ["dep-only/=src/"], ["dep-only/=src/"]),
        (host, ["host-only/=src/"], ["host-only/=src/"]),
    ]
    assert heres == [doctor.Here(dep, dep), doctor.Here(host, host)]


def test_doctor_root_and_its_alias_c_check_the_same_project(tmp_path, monkeypatch, capsys):
    host = _main_folder_with_a_dependency(tmp_path)
    checked = _recording_checks(monkeypatch)

    _run_doctor(monkeypatch, host, "--root", "lib/dep")
    by_root = capsys.readouterr().out
    _run_doctor(monkeypatch, host, "-C", "lib/dep")
    by_alias = capsys.readouterr().out

    assert checked[0] == checked[1] and checked[0][0] == host / "lib" / "dep", checked
    assert by_alias == by_root


def test_doctor_minus_c_says_first_where_its_commands_are_typed(tmp_path, monkeypatch, capsys):
    # Under -C the commands are for typing in <path>, not where doctor was typed, so the first line says so.
    host = _main_folder_with_a_dependency(tmp_path)
    _recording_checks(monkeypatch)

    _run_doctor(monkeypatch, host, "-C", "lib/dep")
    under_c = capsys.readouterr().out
    _run_doctor(monkeypatch, host)
    plain = capsys.readouterr().out

    assert under_c.startswith("Checked as if typed in lib/dep: type the commands below there.\n"), under_c
    assert "Checked as if typed in" not in plain, plain


def test_doctor_minus_c_reads_the_path_from_the_folder_typed_in(tmp_path, monkeypatch):
    # Typed in lib/dep, ../.. is the main folder. Typed in the main folder, src is a folder of the project: the project
    # is the main folder, and the commands are typed in src.
    host = _main_folder_with_a_dependency(tmp_path)
    (host / "src").mkdir()
    heres: list = []
    checked = _recording_checks(monkeypatch, heres)

    _run_doctor(monkeypatch, host / "lib" / "dep", "-C", "../..")
    _run_doctor(monkeypatch, host, "-C", "src")

    assert [project for project, _, _ in checked] == [host, host]
    assert heres == [doctor.Here(host, host), doctor.Here(host / "src", host)]


def test_doctor_minus_c_to_a_folder_not_checked_out_checks_the_repository_around_it(tmp_path, monkeypatch):
    # A clone has lib/dep declared and its folder empty. As git does there, doctor finds the repository around the
    # folder, the clone, and checks it: its folder check names lib/dep. Its commands are typed in lib/dep.
    host = _main_folder_with_a_dependency(tmp_path)
    clone = (tmp_path / "clone").resolve()
    _git(tmp_path, "clone", "-q", str(host), str(clone))
    heres: list = []
    checked = _recording_checks(monkeypatch, heres)

    _run_doctor(monkeypatch, clone, "-C", "lib/dep")

    assert [project for project, _, _ in checked] == [clone]
    assert heres == [doctor.Here(clone / "lib" / "dep", clone)]
    assert not (clone / "lib" / "dep" / ".git").exists()


def test_doctor_minus_c_stops_at_a_path_that_is_no_folder(tmp_path, monkeypatch, capsys):
    host = _main_folder_with_a_dependency(tmp_path)
    checked = _recording_checks(monkeypatch)

    assert _run_doctor(monkeypatch, host, "-C", "nowhere") == 1

    error = capsys.readouterr().err.splitlines()
    assert error[0].startswith("ERROR "), error
    assert error[1:] == [f"      -C nowhere: there is no folder {host / 'nowhere'}"]
    assert checked == []


def test_doctor_stops_at_a_missing_config_file_naming_it(tmp_path):
    # The remappings doctor compares are read from foundry.toml and wake.toml: without one, there is nothing to
    # compare, and the run stops naming the file.
    (tmp_path / "foundry.toml").write_text("")

    with pytest.raises(log.Failure, match=r"^Missing config file\(s\): wake\.toml\.$"):
        doctor.load_remappings(tmp_path)


# ── settings that make git push send tags nobody named ──
#
# `verify-audit --push` sends only the deployment tags the record derives. push.followTags, a mirroring remote,
# or a push refspec naming tags make a plain `git push` send other tags too, from this repository or from a
# dependency checkout, each a clone with its own config. Each test runs with an empty global config, so the
# settings of whoever runs it cannot reach it.


@pytest.fixture
def isolated(tmp_path, monkeypatch) -> pathlib.Path:
    """A global git config holding only an identity, in place of the user's. Returns its path."""
    global_config = tmp_path / "global.gitconfig"
    global_config.write_text("[user]\n\tname = test\n\temail = test@example.com\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(global_config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    return global_config


@pytest.fixture
def node_at_the_pin(tmp_path, monkeypatch) -> None:
    """Stand-ins for node and npm first on the PATH, at bao-base's pin and with yarn's launcher (node_stand_ins):
    `yarn setup`, typed as a repair, runs bin/install-node, which then installs nothing."""
    folder = tmp_path / "node-at-the-pin"
    node_stand_ins(folder)
    monkeypatch.setenv("PATH", f"{folder / 'bin'}{os.pathsep}{os.environ['PATH']}")


def _host_with_a_dependency(tmp_path: pathlib.Path) -> pathlib.Path:
    """A repository with one dependency checked out at lib/sub."""
    sub = _init_repo(tmp_path / "sub")
    (sub / "a.txt").write_text("a")
    _git(sub, "add", ".")
    _git(sub, "commit", "-qm", "content")
    host = _init_repo(tmp_path / "host")
    _submodule_at(host, sub)
    return host


def _repaired(host: pathlib.Path, problem: str) -> None:
    """Run the finding's repair, as printed, from the repository root. A repair that fails stops the test with what it
    printed."""
    repair = next(line for line in problem.splitlines() if line.startswith("  Repair: ")).removeprefix("  Repair: ")
    ran = _run_as_typed(host, repair)
    assert ran.returncode == 0, f"{repair}\n{ran.stdout}{ran.stderr}"


def test_push_follow_tags_is_a_finding_naming_where_it_is_set(tmp_path, isolated):
    # Set in the repository's own config: the repair unsets it there, and then nothing is found.
    host = _host_with_a_dependency(tmp_path)
    _git(host, "config", "push.followTags", "true")

    problems = doctor.tag_push_setting_problems(host)

    assert len(problems) == 1, problems
    lines = problems[0].splitlines()
    assert lines[0].startswith("push.followTags is true") and lines[0].endswith("read in 1 repository:"), problems[0]
    assert lines[1] == f"  {host.name}", problems[0]
    assert "  Repair: git config --file .git/config --unset push.followTags" in problems[0], problems[0]
    _repaired(host, problems[0])
    assert doctor.tag_push_setting_problems(host) == []


def test_push_follow_tags_set_globally_names_the_global_file(tmp_path, isolated):
    # One setting, read by every checkout: one finding, naming each checkout it reaches, a line each.
    host = _host_with_a_dependency(tmp_path)
    _git(host, "config", "--global", "push.followTags", "true")

    problems = doctor.tag_push_setting_problems(host)

    assert len(problems) == 1, problems
    lines = problems[0].splitlines()
    assert lines[0].startswith("push.followTags is true") and lines[0].endswith("read in 2 repositories:"), problems[0]
    assert lines[1:3] == [f"  {host.name}", "  lib/sub"], problems[0]
    assert f"  Repair: git config --file {isolated} --unset push.followTags" in problems[0], problems[0]
    _repaired(host, problems[0])
    assert doctor.tag_push_setting_problems(host) == []


def test_push_follow_tags_in_a_dependency_checkout_is_a_finding(tmp_path, isolated):
    # A dependency checkout pushes on its own, from its own config under the repository's .git/modules.
    host = _host_with_a_dependency(tmp_path)
    _git(host / "lib" / "sub", "config", "push.followTags", "true")

    problems = doctor.tag_push_setting_problems(host)

    assert len(problems) == 1, problems
    lines = problems[0].splitlines()
    assert lines[0].startswith("push.followTags is true") and lines[0].endswith("read in 1 repository:"), problems[0]
    assert lines[1] == "  lib/sub", problems[0]
    assert "  Repair: git config --file .git/modules/lib/sub/config --unset push.followTags" in problems[0]
    _repaired(host, problems[0])
    assert doctor.tag_push_setting_problems(host) == []


def test_no_setting_that_pushes_tags_passes(tmp_path, isolated):
    assert doctor.tag_push_setting_problems(_host_with_a_dependency(tmp_path)) == []


def test_a_setting_turned_off_later_is_not_a_finding(tmp_path, isolated):
    # git uses the last value it reads, so each clone's own false overrides the global true.
    host = _host_with_a_dependency(tmp_path)
    _git(host, "config", "--global", "push.followTags", "true")
    _git(host, "config", "push.followTags", "false")
    _git(host / "lib" / "sub", "config", "push.followTags", "false")

    assert doctor.tag_push_setting_problems(host) == []


def test_a_setting_from_the_environment_says_it_has_no_file(tmp_path, isolated, monkeypatch):
    # GIT_CONFIG_COUNT sets it for every git command run in that environment, and no file holds it.
    host = _host_with_a_dependency(tmp_path)
    for name, value in (
        ("GIT_CONFIG_COUNT", "1"),
        ("GIT_CONFIG_KEY_0", "push.followTags"),
        ("GIT_CONFIG_VALUE_0", "true"),
    ):
        monkeypatch.setenv(name, value)

    problems = doctor.tag_push_setting_problems(host)

    assert len(problems) == 1, problems
    assert "environment" in problems[0], problems[0]
    assert "--file" not in problems[0], problems[0]


def test_a_mirroring_remote_is_a_finding(tmp_path, isolated):
    # A mirror push sends every ref, and deletes each one there that this clone lacks, tags included.
    host = _host_with_a_dependency(tmp_path)
    _git(host, "remote", "add", "--mirror=push", "backup", str(tmp_path / "backup.git"))

    problems = doctor.tag_push_setting_problems(host)

    assert len(problems) == 1, problems
    lines = problems[0].splitlines()
    assert lines[0].startswith("remote backup mirrors") and lines[0].endswith("read in 1 repository:"), problems[0]
    assert lines[1] == f"  {host.name}", problems[0]
    assert "  Repair: git config --file .git/config --unset remote.backup.mirror" in problems[0], problems[0]
    _repaired(host, problems[0])
    assert doctor.tag_push_setting_problems(host) == []


@pytest.mark.parametrize("refspec", ["refs/tags/*:refs/tags/*", "+refs/*:refs/*"])
def test_a_push_refspec_naming_tags_is_a_finding(tmp_path, isolated, refspec):
    # Only the refspec that sends tags is named; the branch refspec beside it stays.
    host = _host_with_a_dependency(tmp_path)
    _git(host, "remote", "add", "origin", str(tmp_path / "origin.git"))
    _git(host, "config", "--add", "remote.origin.push", "refs/heads/main")
    _git(host, "config", "--add", "remote.origin.push", refspec)

    problems = doctor.tag_push_setting_problems(host)

    assert len(problems) == 1, problems
    lines = problems[0].splitlines()
    assert lines[0].startswith(f"remote origin pushes {refspec}") and lines[0].endswith("read in 1 repository:"), (
        problems[0]
    )
    assert lines[1] == f"  {host.name}", problems[0]
    _repaired(host, problems[0])
    assert doctor.tag_push_setting_problems(host) == []
    pushed = subprocess.run(
        ["git", "-C", str(host), "config", "--get-all", "remote.origin.push"], capture_output=True, text=True
    )
    assert pushed.stdout.split() == ["refs/heads/main"]


# ── deployment_tag_problems: origin holds each deployment tag the record derives, as it is here ──
#
# verify-audit and `--write` read only this clone, and CI reads only what was pushed, so a deployment tag
# made here and never pushed passes every local check. git keeps no copy of origin's tags, so this asks
# origin, once, and only in a repository with a deployed.json. A check that could not ask fails.


def _deploying_repo(tmp_path: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path, str, list[str]]:
    """A repository on `main`, origin's default branch, whose one commit origin holds, and a record of two deploys
    from it into two state files, each with its deployment tag made here. Returns the repository, origin, the
    commit, and the two tags."""
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True, capture_output=True)
    repo = _init_repo(tmp_path / "host")
    for arguments in (
        ("config", "user.email", "t@t"),
        ("config", "user.name", "test"),
        ("remote", "add", "origin", str(origin)),
        ("commit", "-q", "--allow-empty", "-m", "the deployed source"),
        ("branch", "-M", "main"),
        ("push", "-q", "origin", "main"),
    ):
        _git(repo, *arguments)
    head, tags = _two_deploys_recorded(repo)
    return repo, origin, head, tags


def _two_deploys_recorded(repo: pathlib.Path) -> tuple[str, list[str]]:
    """A record in `repo` of two deploys from the commit it is at into two state files, each with its deployment
    tag made here. Returns the commit and the two tags."""
    from dataclasses import replace

    from bao_base.deployment_baselines import add, derived_tags, make_tags, write_baselines
    from test_deployment_baselines import PAUSER

    head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    built = [
        replace(PAUSER, address=f"0x{digit * 40}", commit=head, stateFiles=[f"deployments/mainnet/{name}.json"])
        for digit, name in (("1", "one"), ("2", "two"))
    ]
    write_baselines(repo, add(add({}, built[0]), built[1]))
    tags = list(derived_tags(built))
    made = make_tags(repo, built, {tag: "a deploy" for tag in tags})
    assert made.created == tags, made
    return head, tags


def test_deployment_tags_none_without_a_record(tmp_path):
    # No record, no deployment tags to check: origin is not asked, so an origin out of reach is no finding.
    repo = _init_repo(tmp_path / "host")
    _git(repo, "remote", "add", "origin", str(tmp_path / "nowhere.git"))

    assert doctor.deployment_tag_problems(repo) == []


def test_doctor_reports_no_deployment_tag_off_the_default_branch(tmp_path):
    # The deployment tags are the default branch's: there, doctor lists the two origin lacks. On another branch
    # the record is that branch's, so what it derives says nothing of origin's tags, and doctor lists none.
    repo, origin, head, tags = _deploying_repo(tmp_path)
    assert len(doctor.deployment_tag_problems(repo)) == 2
    _git(repo, "checkout", "-q", "-b", "feature")

    assert doctor.deployment_tag_problems(repo) == []


def test_deployment_tags_none_when_origin_holds_each_as_here(tmp_path):
    repo, origin, head, tags = _deploying_repo(tmp_path)
    _git(repo, "push", "-q", "origin", *(f"refs/tags/{tag}" for tag in tags))

    assert doctor.deployment_tag_problems(repo) == []


def test_deployment_tags_lists_each_one_origin_lacks(tmp_path):
    # One of the two pushed: exactly the other is listed, with the push that publishes it.
    repo, origin, head, tags = _deploying_repo(tmp_path)
    _git(repo, "push", "-q", "origin", f"refs/tags/{tags[0]}")

    problems = doctor.deployment_tag_problems(repo)

    assert len(problems) == 1, problems
    assert tags[1] in problems[0] and "yarn verify-audit --push" in problems[0], problems
    assert tags[0] not in problems[0], problems


def test_deployment_tags_lists_one_origin_holds_differently(tmp_path):
    # Origin's copy is another object - here a lightweight tag of the same name - so CI reads a tag this
    # clone does not hold. Which copy is right is not doctor's to judge: the repair takes origin's, corrects
    # what the record does not derive, and publishes the result.
    repo, origin, head, tags = _deploying_repo(tmp_path)
    _git(repo, "push", "-q", "origin", *(f"refs/tags/{tag}" for tag in tags))
    _git(repo, "push", "-q", "-f", "origin", f"{head}:refs/tags/{tags[0]}")

    problems = doctor.deployment_tag_problems(repo)

    assert len(problems) == 1, problems
    assert tags[0] in problems[0] and "yarn verify-audit --pull --write --push" in problems[0], problems


def test_deployment_tags_lists_a_stale_tag_origin_holds(tmp_path):
    # Two names the record no longer derives, held only on origin: one the tool replaces - lightweight, on its
    # replacement's commit, which origin also holds - so deleting it loses nothing; and one on another commit, whose
    # deletion is the person's. Each repair is the one push that deletes it there.
    repo, origin, head, tags = _deploying_repo(tmp_path)
    _git(repo, "push", "-q", "origin", *(f"refs/tags/{tag}" for tag in tags))
    replaced = f"deploy/mainnet/one@{head[:10]}"
    _git(repo, "push", "-q", "origin", f"{head}:refs/tags/{replaced}")
    _git(repo, "commit", "-q", "--allow-empty", "-m", "another commit")
    other = "deploy/mainnet/one@1999-01-01T00-00-00Z"
    _git(repo, "push", "-q", "origin", f"HEAD:refs/tags/{other}")

    problems = doctor.deployment_tag_problems(repo)

    assert len(problems) == 2, problems
    about_replaced = next(problem for problem in problems if replaced in problem)
    about_other = next(problem for problem in problems if other in problem)
    assert f"{replaced} is now {tags[0]}, on the same commit." in about_replaced, about_replaced
    assert "Only origin holds it." in about_replaced, about_replaced
    assert _the_repair(about_replaced) == f"git push origin --delete refs/tags/{replaced}", about_replaced
    assert "deleting it is yours" in about_other, about_other
    assert _the_repair(about_other) == f"git push origin --delete refs/tags/{other}", about_other


def test_deployment_tags_lists_an_old_name_only_this_clone_holds(tmp_path):
    # A tag of the earlier naming, by commit, on its replacement's commit, and held only in this clone, as a fetch
    # leaves one after origin's copy is deleted. verify-audit fails on it, so doctor reports it: its repair is the
    # one deletion here, and typed, it leaves nothing to report.
    repo, origin, head, tags = _deploying_repo(tmp_path)
    _git(repo, "push", "-q", "origin", *(f"refs/tags/{tag}" for tag in tags))
    old = f"deploy/mainnet/one@{head[:10]}"
    _git(repo, "tag", old, head)

    (finding,) = doctor.deployment_tag_problems(repo)

    assert f"{old} is now {tags[0]}, on the same commit." in finding, finding
    assert "Only this clone holds it." in finding, finding
    assert _the_repair(finding) == f"git tag -d {old}", finding
    _typed(repo, _the_repair(finding))
    assert doctor.deployment_tag_problems(repo) == []


def test_deployment_tags_deletes_an_old_name_on_origin_first(tmp_path):
    # The old name here and on origin, its replacement on both. Origin's copy goes first: while origin holds it, each
    # fetch brings it back here. Both deletions lose nothing, so both are plain git, and typed, nothing is left.
    repo, origin, head, tags = _deploying_repo(tmp_path)
    old = f"deploy/mainnet/one@{head[:10]}"
    _git(repo, "tag", old, head)
    _git(repo, "push", "-q", "origin", *(f"refs/tags/{tag}" for tag in [*tags, old]))

    (finding,) = doctor.deployment_tag_problems(repo)

    assert "This clone and origin hold it." in finding and "each fetch brings it back" in finding, finding
    assert _the_repair(finding) == f"git push origin --delete refs/tags/{old}, then git tag -d {old}", finding
    for step in _steps(_the_repair(finding)):
        _typed(repo, step)
    assert doctor.deployment_tag_problems(repo) == []


def test_deployment_tags_has_the_tool_make_and_send_a_missing_replacement(tmp_path):
    # The old name here and on origin, its replacement in neither: deleting the old name would leave the deploy's
    # commit with no deployment tag. `--write` makes the replacement here and deletes the old name; `--push` then
    # sends the replacement and deletes the old name on origin, in one push. So `--write` comes first.
    repo, origin, head, tags = _deploying_repo(tmp_path)
    old = f"deploy/mainnet/one@{head[:10]}"
    _git(repo, "tag", old, head)
    _git(repo, "push", "-q", "origin", f"refs/tags/{old}", f"refs/tags/{tags[1]}")
    _git(repo, "tag", "-d", tags[0])

    problems = doctor.deployment_tag_problems(repo)

    about_old = next(problem for problem in problems if problem.startswith(old))
    assert f"{tags[0]} is not here" in about_old and f"Origin does not hold {tags[0]}" in about_old, about_old
    assert _the_repair(about_old) == "yarn verify-audit --write, then yarn verify-audit --push", about_old


def test_deployment_tags_has_the_tool_send_a_replacement_origin_lacks(tmp_path):
    # The old name here and on origin, its replacement only here: `--push` sends the replacement and deletes the old
    # name on origin in one push. Here the replacement is in place, so this clone's copy is a plain deletion.
    repo, origin, head, tags = _deploying_repo(tmp_path)
    old = f"deploy/mainnet/one@{head[:10]}"
    _git(repo, "tag", old, head)
    _git(repo, "push", "-q", "origin", f"refs/tags/{old}", f"refs/tags/{tags[1]}")

    problems = doctor.deployment_tag_problems(repo)

    about_old = next(problem for problem in problems if problem.startswith(old))
    assert _the_repair(about_old) == f"yarn verify-audit --push, then git tag -d {old}", about_old


def test_deployment_tags_has_the_person_delete_an_old_name_whose_copy_on_origin_is_not_the_tools(tmp_path):
    # The old name here as the tool made it, on origin with someone's own message, its replacement only here. `--push`
    # deletes on origin only a copy the tool wrote there, and refuses while another is held, so it is no repair: the
    # person deletes both copies with git, origin's first. Typed, nothing is left about the old name.
    repo, origin, head, tags = _deploying_repo(tmp_path)
    old = f"deploy/mainnet/one@{head[:10]}"
    _git(repo, "tag", "-a", "notes", "-m", "my own notes", head)
    _git(repo, "push", "-q", "origin", f"refs/tags/notes:refs/tags/{old}", f"refs/tags/{tags[1]}")
    _git(repo, "tag", "-d", "notes")
    _git(repo, "tag", old, head)

    problems = doctor.deployment_tag_problems(repo)

    about_old = next(problem for problem in problems if problem.startswith(old))
    assert "deleting it is yours" in about_old, about_old
    assert _the_repair(about_old) == f"git push origin --delete refs/tags/{old}, then git tag -d {old}", about_old
    for step in _steps(_the_repair(about_old)):
        _typed(repo, step)
    assert not any(old in problem for problem in doctor.deployment_tag_problems(repo))


def test_deployment_tags_lists_the_tag_of_a_state_file_that_is_gone(tmp_path):
    # A tag the tool made for a state file the repository does not hold and the record names no contract of, here
    # and on origin, on a commit origin's main holds. The tool deletes it: `--write` here, then `--push` on origin.
    repo, origin, head, tags = _deploying_repo(tmp_path)
    gone = "deploy/mainnet/retired@2025-06-01T00-00-00Z"
    _git(repo, "tag", "-a", gone, "-m", "a retired deploy\n\nRecorded-in: deployed.json", head)
    _git(repo, "push", "-q", "origin", *(f"refs/tags/{tag}" for tag in [*tags, gone]))

    (finding,) = doctor.deployment_tag_problems(repo)

    assert f"{gone}: its state file, deployments/mainnet/retired.json, is not in deployments/." in finding, finding
    assert "The tool deletes it. This clone and origin hold it." in finding, finding
    assert _the_repair(finding) == "yarn verify-audit --write, then yarn verify-audit --push", finding


def test_deployment_tags_fails_when_origin_cannot_be_asked(tmp_path):
    # A check that could not look must not pass: one finding, in git's words, which say where it looked.
    repo, origin, head, tags = _deploying_repo(tmp_path)
    nowhere = tmp_path / "nowhere.git"
    _git(repo, "remote", "set-url", "origin", str(nowhere))

    problems = doctor.deployment_tag_problems(repo)

    assert len(problems) == 1, problems
    assert "could not be asked" in problems[0] and str(nowhere) in problems[0], problems


# ── the three git settings for dependencies, submodule.recurse, and a commit an update would leave behind ──
#
# Each is judged in the repository and in every dependency folder that is checked out, at every depth: each folder
# is a repository with its own config, and a push or a commit can be made in any of them. `_nest` gives lib/dep
# with lib/child beneath it, and lib/unlocked beside it. Each test runs with an empty global config.

_THE_THREE = ("push.recurseSubmodules check", "diff.submodule log", "status.submoduleSummary true")
# A command that writes the three into every dependency folder, as the cookbook once gave it.
_IN_EVERY_FOLDER = (
    "git submodule foreach --quiet --recursive "
    "'git config push.recurseSubmodules check; git config diff.submodule log; git config status.submoduleSummary true'"
)
_EVERY_CHECKOUT = ("lib/dep", "lib/dep/lib/child", "lib/unlocked")


def _listed(*names: str) -> str:
    """Names as a finding lists the folders it names: a line each, indented under the first line."""
    return "".join(f"  {name}\n" for name in names)


def _with_the_settings(host: pathlib.Path) -> pathlib.Path:
    """Write the three settings as the cookbook has them typed: in the repository, then in every dependency folder."""
    for setting in _THE_THREE:
        _git(host, "config", *setting.split())
    subprocess.run(_IN_EVERY_FOLDER, shell=True, cwd=host, check=True, capture_output=True, text=True)
    return host


def test_the_three_settings_in_force_everywhere_pass(tmp_path, isolated):
    assert doctor.submodule_setting_problems(_with_the_settings(_nest(tmp_path))) == []


def test_a_folder_without_a_setting_is_named_with_the_command_that_sets_it(tmp_path, isolated, node_at_the_pin):
    # The repository lacks one setting. One folder lacks another. Two folders, one beneath the other, lack all
    # three, as folders do that were checked out after the settings were written. The repository's finding has
    # `yarn setup`, which a clone needs once. The folders that lack the same settings share one finding, naming
    # each folder on a line of its own, with git dep's setup. Run as printed, the repairs leave nothing to find.
    host = _with_the_settings(_nest(tmp_path))
    _git(host, "config", "--unset", "push.recurseSubmodules")
    _git(host / "lib" / "unlocked", "config", "--unset", "diff.submodule")
    for folder in (host / "lib" / "dep", host / "lib" / "dep" / "lib" / "child"):
        for setting in _THE_THREE:
            _git(folder, "config", "--unset", setting.split()[0])

    problems = doctor.submodule_setting_problems(host)

    assert problems == [
        f"{host.name}: push.recurseSubmodules is not set\n  Repair: yarn setup",
        "push.recurseSubmodules, diff.submodule and status.submoduleSummary are not set in 2 submodule folders:\n"
        + _listed("lib/dep", "lib/dep/lib/child")
        + "  Repair: git dep setup",
        "diff.submodule is not set in 1 submodule folder:\n" + _listed("lib/unlocked") + "  Repair: git dep setup",
    ]
    for problem in problems:
        _repaired(host, problem)
    assert doctor.submodule_setting_problems(host) == []


def test_a_clone_without_the_alias_for_git_dep_is_reported(tmp_path, isolated, node_at_the_pin):
    # The repository holds the script, as a project holds lib/bao-base/bin/git-dep, and has the three settings
    # everywhere, but not the alias git finds `git dep` through, which the repairs name. Typed as printed, the repair
    # writes it, and `git dep` then runs there.
    host = _with_the_settings(_nest(tmp_path))
    (host / "bin").mkdir()
    (host / "bin" / "git-dep").symlink_to(BAO_BASE / "bin" / "git-dep")

    problems = doctor.submodule_setting_problems(host)

    assert problems == [f"{host.name}: alias.dep is not set\n  Repair: yarn setup"]
    _repaired(host, problems[0])
    assert doctor.submodule_setting_problems(host) == []
    assert subprocess.run(["git", "dep", "help"], cwd=host, capture_output=True).returncode == 0


def test_a_setting_from_the_persons_own_config_counts(tmp_path, isolated):
    # What is judged is the value git uses in each folder. No folder holds the settings itself, and the person's
    # own config has all three: git uses them in every folder.
    host = _nest(tmp_path)
    for setting in _THE_THREE:
        _git(host, "config", "--global", *setting.split())

    assert doctor.submodule_setting_problems(host) == []


def test_a_wrong_value_is_named_with_the_file_that_sets_it(tmp_path, isolated):
    # First in the person's own config, which every folder reads: one finding, naming each folder it reaches, a
    # line each, and that file. Then in one folder's own config, which wins there over the person's: a finding
    # for that folder, naming its file. Each repair writes the cookbook's value into the file named.
    host = _nest(tmp_path)
    for setting in ("push.recurseSubmodules no", "diff.submodule log", "status.submoduleSummary true"):
        _git(host, "config", "--global", *setting.split())

    everywhere = doctor.submodule_setting_problems(host)

    assert everywhere == [
        "push.recurseSubmodules is no, where the cookbook has check, read in 4 repositories:\n"
        + _listed(host.name, *_EVERY_CHECKOUT)
        + f"  Set in {isolated}, your global config\n"
        f"  Repair: git config --file {isolated} push.recurseSubmodules check"
    ]
    _repaired(host, everywhere[0])
    assert doctor.submodule_setting_problems(host) == []

    _git(host / "lib" / "dep", "config", "diff.submodule", "short")
    in_one_folder = doctor.submodule_setting_problems(host)

    assert in_one_folder == [
        "diff.submodule is short, where the cookbook has log, read in 1 repository:\n"
        "  lib/dep\n"
        "  Set in .git/modules/lib/dep/config, the clone's own config\n"
        "  Repair: git config --file .git/modules/lib/dep/config diff.submodule log"
    ]
    _repaired(host, in_one_folder[0])
    assert doctor.submodule_setting_problems(host) == []


def test_no_submodule_recurse_setting_passes(tmp_path, isolated):
    assert doctor.submodule_recurse_problems(_nest(tmp_path)) == []


@pytest.mark.parametrize("value", ["true", "false"])
@pytest.mark.parametrize("place", ["the repository", "a folder beneath a dependency", "the person's own config"])
def test_submodule_recurse_is_a_finding_whatever_its_value(tmp_path, isolated, value, place):
    # With true, a branch switch discards an uncommitted edit in a dependency folder. With false, git can stop
    # making the push check. So either is a finding, wherever git reads it: in the repository's own config, in a
    # folder's, at any depth, and in the person's own, which every folder reads. The finding names the folders
    # it reaches, a line each, and the file. Run as printed, the repair leaves nothing to find.
    host = _nest(tmp_path)
    if place == "the repository":
        _git(host, "config", "submodule.recurse", value)
        reaches, file = (host.name,), ".git/config"
    elif place == "a folder beneath a dependency":
        _git(host / "lib" / "dep" / "lib" / "child", "config", "submodule.recurse", value)
        reaches, file = ("lib/dep/lib/child",), ".git/modules/lib/dep/modules/lib/child/config"
    else:
        _git(host, "config", "--global", "submodule.recurse", value)
        reaches, file = (host.name, *_EVERY_CHECKOUT), str(isolated)

    problems = doctor.submodule_recurse_problems(host)

    assert len(problems) == 1, problems
    lines = problems[0].splitlines()
    count = "1 repository" if len(reaches) == 1 else f"{len(reaches)} repositories"
    assert lines[:-2] == [f"submodule.recurse is set to {value}, read in {count}:", *(f"  {name}" for name in reaches)]
    assert lines[-2].startswith("  Set in "), problems[0]
    assert lines[-1] == f"  Repair: git config --file {file} --unset submodule.recurse", problems[0]
    _repaired(host, problems[0])
    assert doctor.submodule_recurse_problems(host) == []


def _a_commit_on_no_branch(folder: pathlib.Path) -> str:
    """Take the folder off its branch and commit there. Returns the commit, which no branch and no remote has."""
    _git(folder, "switch", "-q", "--detach")
    (folder / "work.txt").write_text("work\n")
    _git(folder, "add", ".")
    _git(folder, "commit", "-qm", "made on no branch")
    return _head(folder)


def _unreached_finding(path: str, folder: pathlib.Path, git_in: str = "") -> str:
    """The finding for the folder `path`, at one commit on no branch, no tag and no remote; `git_in` is how a git
    command reaches the folder, when not by `path`."""
    (line,) = _shown_log(folder, "HEAD", "--not", "--branches", "--tags", "--remotes")
    return (
        f"{path}: 1 commit is on no branch, no tag and no remote:\n"
        f"    {line}\n"
        f"  Repair: put it on a branch: {git_in or f'git -C {path}'} switch -c <branch>"
    )


@pytest.mark.parametrize("how", ["made in the folder", "fetched from another clone"])
def test_a_commit_on_no_branch_no_tag_and_no_remote_is_reported(tmp_path, isolated, how):
    # A move of the folder would leave such a commit for git's reflog alone to find, and git dep refuses that move,
    # wherever the commit came from: made in the folder on no branch, or fetched from another clone and checked out,
    # as git dep's push leaves a folder that follows no branch. In a folder beneath a dependency too. Typed with a
    # name for the branch, each repair leaves nothing to find.
    host = _nest(tmp_path)
    child, unlocked = host / "lib" / "dep" / "lib" / "child", host / "lib" / "unlocked"
    _a_commit_on_no_branch(child)
    if how == "made in the folder":
        _a_commit_on_no_branch(unlocked)
    else:
        work = tmp_path / "work"
        _git(tmp_path, "clone", "-q", str(tmp_path / "remotes" / "unlocked"), str(work))
        commit_in(work, "made elsewhere")
        _git(unlocked, "fetch", "-q", str(work), _head(work))
        _git(unlocked, "checkout", "-q", "--detach", _head(work))

    problems = doctor.unreached_commit_problems(host)

    assert problems == [_unreached_finding("lib/dep/lib/child", child), _unreached_finding("lib/unlocked", unlocked)]
    for problem in problems:
        _typed(host, _the_repair(problem).removeprefix("put it on a branch: ").replace("<branch>", "kept"))
    assert doctor.unreached_commit_problems(host) == []


def test_a_commit_a_tag_or_a_branch_holds_is_not_reported(tmp_path, isolated):
    # A tag holds a commit made on no branch. A branch holds a commit no remote has, in a folder somebody works in. A
    # remote holds the commit of a folder on no branch, as git's update leaves lib/dep/lib/child. A move of the folder
    # loses none of them.
    host = _nest(tmp_path)
    unlocked = host / "lib" / "unlocked"
    _git(unlocked, "tag", "kept", _a_commit_on_no_branch(unlocked))
    commit_in(host / "lib" / "dep", "work on a branch")

    assert doctor.unreached_commit_problems(host) == []


_COOKBOOK = pathlib.Path(__file__).resolve().parents[2] / "doc" / "dependencies.md"


def _cookbook_section(title: str) -> str:
    """The text of the cookbook's section `title`, up to the next section."""
    return _COOKBOOK.read_text().partition(f"## {title}\n")[2].partition("\n## ")[0]


def _cookbook_blocks(title: str) -> list[str]:
    """The commands of the cookbook's section `title`: each block, as it is typed."""
    return re.findall(r"```\n(.*?)\n```", _cookbook_section(title), re.DOTALL)


# ── every repair, done where doctor was typed ──────────────────────────────────────────────────────────────
#
# Doctor is typed in three places: a clone's top folder; a dependency's folder, where .git is a file that names
# the repository git keeps in the outer clone's git folder; and a folder inside a clone. Under -C, doctor checks as
# if typed in the folder -C names, which is one of these. A repair is for typing where doctor was typed. Each test
# below builds one finding in each place, does what its repair says, there, and then finds nothing.
#
# The cookbook's commands are typed in the project's own folder, as it says. They are tried in the two places
# that folder can be: a clone's top folder, and a dependency's folder.

_PLACES = ("top", "in-a-dependency", "in-a-subfolder")
_PROJECT_FOLDERS = ("top", "in-a-dependency")


class _Placed(typing.NamedTuple):
    """The project `host`, the folder doctor is typed in, what doctor composes its commands with there, and the
    folder git keeps host's repository in."""

    host: pathlib.Path
    typed: pathlib.Path
    here: typing.Any
    git_folder: pathlib.Path


def _placed_host(tmp_path: pathlib.Path, place: str) -> _Placed:
    """A project `host` holding a.txt, on its branch at the one commit its bare origin has, in one of `_PLACES`. In a
    dependency's folder, it is lib/host of an outer repository, which points to that commit. In a subfolder, doctor
    is typed in host's src."""
    tmp_path = tmp_path.resolve()
    origin = tmp_path / "remotes" / "host.git"
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True, capture_output=True)
    seed = _init_repo(tmp_path / "seed")
    (seed / "a.txt").write_text("a")
    _git(seed, "add", ".")
    _git(seed, "commit", "-qm", "host")
    _git(seed, "push", "-q", str(origin), "HEAD")
    if place in ("top", "in-a-subfolder"):
        host = tmp_path / "host"
        subprocess.run(["git", "clone", "-q", str(origin), str(host)], check=True, capture_output=True)
        typed = host if place == "top" else host / "src"
        typed.mkdir(exist_ok=True)
        return _Placed(host, typed, doctor.Here(typed, host), host / ".git")
    outer = _init_repo(tmp_path / "outer")
    _git(outer, "-c", "protocol.file.allow=always", "submodule", "add", str(origin), "lib/host")
    _git(outer, "commit", "-qm", "add host")
    host = outer / "lib" / "host"
    kept = outer / ".git" / "modules" / "lib" / "host"
    # A test that finds a folder git keeps gone is only as good as the folder named, so the name is checked.
    assert (kept / "HEAD").is_file(), f"git keeps no repository at {kept}"
    return _Placed(host, host, doctor.Here(host, host), kept)


def _typed(where: pathlib.Path, command: str) -> str:
    """Run `command` as a person types it, in `where`. Returns what it prints. A command that fails stops the test
    with what it printed."""
    ran = _run_as_typed(where, command)
    assert ran.returncode == 0, f"{command}\n{ran.stdout}{ran.stderr}"
    return ran.stdout


def _the_repair(finding: str) -> str:
    """The words after `Repair: ` in a finding."""
    (line,) = [line for line in finding.splitlines() if line.lstrip().startswith("Repair: ")]
    return line.lstrip().removeprefix("Repair: ")


def _steps(words: str) -> list[str]:
    """The commands of one way out, in order, from its words, "A, then B". A step in words names its command in
    brackets, "push it (git push)". A command can be followed by a remark in brackets, which is not typed."""
    steps = []
    for step in words.removesuffix(".").split(", then "):
        named = re.fullmatch(r"[a-z' ]+ \(((?:git|yarn) .+)\)", step)
        steps.append(named.group(1) if named else step.partition(" (")[0].strip())
    return steps


def _way_out(repair: str, opening: str) -> list[str]:
    """The commands of the way out that `opening` begins, in a repair that names more than one, each in a sentence
    of its own: "To keep ...: A. To go back ...: B."."""
    (sentence,) = [s for s in re.split(r"\. (?=[A-Z])", repair) if s.startswith(f"{opening}: ")]
    return _steps(sentence.removeprefix(f"{opening}: "))


def _accepting_pushes(remote: pathlib.Path) -> None:
    """Let a push update the branch that `remote`, a repository with a working tree, has checked out."""
    _git(remote, "config", "receive.denyCurrentBranch", "updateInstead")


@pytest.mark.parametrize("place", _PLACES)
def test_doctor_typed_in_each_place_composes_its_commands_for_typing_there(tmp_path, monkeypatch, place):
    # The `here` the tests below compose each repair with is the one doctor's command line makes, typed in that
    # place: the folder typed in, and the project around it.
    placed = _placed_host(tmp_path, place)
    _configured(placed.host, "host-only/=src/")
    heres: list = []
    checked = _recording_checks(monkeypatch, heres)

    _run_doctor(monkeypatch, placed.typed)

    assert [project for project, _, _ in checked] == [placed.host]
    assert heres == [placed.here]


@pytest.mark.parametrize("place", _PLACES)
def test_url_drift_repair_typed_where_doctor_ran_clears_it(tmp_path, place):
    # A URL changed in .gitmodules and not copied into the repository's config, which is what git fetches from. The
    # finding names that config in words true in every place, and its sync, typed as printed, copies the URL.
    placed = _placed_host(tmp_path, place)
    host = _nested_in(placed.host, tmp_path / "remotes")
    _git(host, "config", "-f", ".gitmodules", "submodule.lib/unlocked.url", str(tmp_path / "remotes" / "moved"))

    (finding,) = doctor.submodule_url_drift_problems(host, placed.here)

    assert ".git/config" not in finding, finding
    (sync,) = _steps(_the_repair(finding))
    _typed(placed.typed, sync)
    assert doctor.submodule_url_drift_problems(host, placed.here) == []


@pytest.mark.parametrize("place", _PLACES)
@pytest.mark.parametrize("way", ["To keep the folder's version", "To go back to the version host points to"])
def test_a_folder_at_a_newer_commit_is_repaired_either_way_typed_where_doctor_ran(tmp_path, place, way):
    # A move not added yet: keeping it adds it, and going back is git's update of the folder. The newer commit is
    # the remote's, so nothing is lost either way.
    placed = _placed_host(tmp_path, place)
    host = _nested_in(placed.host, tmp_path / "remotes")
    _moved_to_a_commit_its_remote_has(host / "lib" / "unlocked", tmp_path / "remotes" / "unlocked")

    (finding,), leftovers = doctor.submodule_problems(host, [], placed.here)

    assert leftovers == []
    for step in _way_out(_the_repair(finding), way):
        _typed(placed.typed, step)
    assert doctor.submodule_problems(host, [], placed.here) == ([], [])


@pytest.mark.parametrize("place", _PLACES)
@pytest.mark.parametrize("way", ["To keep the folder's version", "To go back to the version host points to"])
def test_a_folder_holding_a_commit_no_remote_has_is_kept_or_refused_typed_where_doctor_ran(tmp_path, place, way):
    # Keeping the folder's commit pushes it first, and then nothing is left to report. Going back would take the
    # commit off the folder's branch, and only this computer has it: git dep refuses, and moves nothing.
    placed = _placed_host(tmp_path, place)
    host = _nested_in(placed.host, tmp_path / "remotes")
    folder = host / "lib" / "unlocked"
    _accepting_pushes(tmp_path / "remotes" / "unlocked")
    commit_in(folder, "only here")
    made = _head(folder)

    (finding,), _ = doctor.submodule_problems(host, [], placed.here)

    steps = _way_out(_the_repair(finding), way)
    if way == "To keep the folder's version":
        for step in steps:
            _typed(placed.typed, step)
        assert doctor.submodule_problems(host, [], placed.here) == ([], [])
    else:
        (going_back,) = steps
        refused = _run_as_typed(placed.typed, going_back)
        assert refused.returncode == 1 and made[:10] in refused.stderr, refused.stderr
        assert _head(folder) == made


@pytest.mark.parametrize("place", _PLACES)
def test_a_folder_behind_the_commit_its_repository_points_to_is_updated_typed_where_doctor_ran(tmp_path, place):
    # The repository points to a newer commit than the folder has, as after a pull. The update checks it out.
    placed = _placed_host(tmp_path, place)
    host = _nested_in(placed.host, tmp_path / "remotes")
    folder = host / "lib" / "unlocked"
    older = _head(folder)
    _moved_to_a_commit_its_remote_has(folder, tmp_path / "remotes" / "unlocked")
    _git(host, "add", "lib/unlocked")
    _git(folder, "checkout", "-q", "--detach", older)

    (finding,), _ = doctor.submodule_problems(host, [], placed.here)

    (update,) = _steps(_the_repair(finding))
    _typed(placed.typed, update)
    assert doctor.submodule_problems(host, [], placed.here) == ([], [])


@pytest.mark.parametrize("place", _PLACES)
def test_a_folder_git_cannot_read_is_repaired_typed_where_doctor_ran(tmp_path, place):
    # The repository git keeps for the folder names a working tree that is not there. git's update writes it afresh.
    placed = _placed_host(tmp_path, place)
    host = _nested_in(placed.host, tmp_path / "remotes")
    kept_config = placed.git_folder / "modules" / "lib" / "unlocked" / "config"
    _git(host, "config", "-f", str(kept_config), "core.worktree", "../../../../nowhere/lib/unlocked")

    (finding,), _ = doctor.submodule_problems(host, [], placed.here)

    (update,) = _steps(_the_repair(finding))
    _typed(placed.typed, update)
    assert doctor.submodule_problems(host, [], placed.here) == ([], [])


@pytest.mark.parametrize("place", _PLACES)
def test_a_stray_clones_repair_names_its_folders_as_reached_from_where_doctor_ran(tmp_path, place):
    # A repository in lib/ that no .gitmodules names. Its repair names two folders to delete: the clone, and the
    # repository git keeps under the same name when there is one. A command typed where doctor was reaches each by
    # the name printed. Deleting the clone so named leaves nothing to report.
    placed = _placed_host(tmp_path, place)
    host = placed.host
    _init_repo(host / "lib" / "strayclone")

    _, (finding,) = doctor.submodule_problems(host, [], placed.here)

    named = re.fullmatch(r"delete (\S+), and the (\S+) folder if there is one", _the_repair(finding))
    assert named is not None, finding
    clone, kept = (placed.typed / name for name in named.groups())
    assert clone.resolve() == host / "lib" / "strayclone"
    assert kept.resolve() == placed.git_folder / "modules" / "lib" / "strayclone"
    shutil.rmtree(clone)
    assert doctor.submodule_problems(host, [], placed.here) == ([], [])


@pytest.mark.parametrize("place", _PLACES)
@pytest.mark.parametrize("way", ["To go back to the last commit's version", "If the older version is meant"])
def test_a_folder_pointed_back_is_repaired_either_way_typed_where_doctor_ran(tmp_path, place, way):
    # Going back puts back what the last commit points to, then updates the folder. Keeping the older version is a
    # commit, whose message the person writes: here it is given on the command line.
    placed = _placed_host(tmp_path, place)
    host = _nested_in(placed.host, tmp_path / "remotes")
    _point_back(host, "lib/unlocked")

    (finding,) = doctor.pointed_back_problems(host, placed.here)

    steps = _way_out(_the_repair(finding), way)
    if way == "If the older version is meant":
        steps = [f"{step} -qm 'the older version'" for step in steps]
    for step in steps:
        _typed(placed.typed, step)
    assert doctor.pointed_back_problems(host, placed.here) == []


@pytest.mark.parametrize("way", ["To go back to the last commit's version", "If the older version is meant"])
def test_the_project_pointed_back_by_the_repository_listing_it_is_repaired_typed_where_doctor_ran(tmp_path, way):
    # The project itself is a submodule here, and the outer repository points it back. Each way out runs as
    # printed, where doctor was typed.
    placed = _placed_host(tmp_path, "in-a-dependency")
    _point_back(placed.host.parents[1], "lib/host")

    (finding,) = doctor.pointed_back_problems(placed.host, placed.here, itself=True)

    steps = _way_out(_the_repair(finding), way)
    if way == "If the older version is meant":
        steps = [f"{step} -qm 'the older version'" for step in steps]
    for step in steps:
        _typed(placed.typed, step)
    assert doctor.pointed_back_problems(placed.host, placed.here, itself=True) == []


@pytest.mark.parametrize("place", _PLACES)
def test_a_folder_on_no_branch_that_follows_one_is_put_on_it_typed_where_doctor_ran(tmp_path, place):
    # git dep's update, typed as printed, puts the folder on its branch at the commit host points to.
    placed = _placed_host(tmp_path, place)
    host = _nested_in(placed.host, tmp_path / "remotes")
    folder = host / "lib" / "unlocked"
    branch = _follows_its_branch(host, "lib/unlocked")
    at = _head(folder)
    _git(folder, "switch", "-q", "--detach")

    (finding,) = doctor.followed_branch_problems(host, placed.here)

    _typed(placed.typed, _the_repair(finding))
    assert doctor.followed_branch_problems(host, placed.here) == []
    assert (_branch_of(folder), _head(folder)) == (branch, at)


@pytest.mark.parametrize("place", _PLACES)
def test_a_commit_no_remote_holds_is_pushed_typed_where_doctor_ran(tmp_path, place):
    # The repository points to a commit only this computer has. The push the repair names publishes it.
    placed = _placed_host(tmp_path, place)
    host = _nested_in(placed.host, tmp_path / "remotes")
    _accepting_pushes(tmp_path / "remotes" / "unlocked")
    commit_in(host / "lib" / "unlocked", "mine")
    _git(host, "add", "lib/unlocked")

    (finding,) = doctor.unpublished_commit_problems(host, placed.here)

    pushing = re.match(r"push it \((.+?)\)", _the_repair(finding))
    assert pushing is not None, finding
    _typed(placed.typed, pushing.group(1))
    assert doctor.unpublished_commit_problems(host, placed.here) == []


def _draft_in_unlocked(host: pathlib.Path) -> str:
    """A commit of lib/unlocked's own, on its branch, for host to record before it is amended. Returns it."""
    commit_in(host / "lib" / "unlocked", "draft")
    return _head(host / "lib" / "unlocked")


def _amended_and_pushed(host: pathlib.Path, remotes: pathlib.Path) -> str:
    """lib/unlocked's last commit amended, so that the commit it was is on no branch, and the amend pushed, so that a
    remote holds it, as a commit is amended after another repository recorded it. Returns the amend."""
    unlocked = host / "lib" / "unlocked"
    _accepting_pushes(remotes / "unlocked")
    (unlocked / "a.txt").write_text("amended\n")
    _git(unlocked, "commit", "-q", "--amend", "-am", "amended")
    _git(unlocked, "push", "-q", "origin", "HEAD")
    return _head(unlocked)


_NO_BRANCH = "  It is on no branch of lib/unlocked, so a push of the folder does not send it."


@pytest.mark.parametrize("place", _PLACES)
def test_a_commit_amended_away_after_the_last_commit_recorded_it_is_recorded_again_typed_where_doctor_ran(
    tmp_path, place
):
    # The last commit records a dependency commit that was then amended in the folder: the commit is on no branch,
    # so a push of the folder does not send it. Amending the last commit with the folder's commit, for that path
    # alone, mends it and leaves what else is staged as it was.
    placed = _placed_host(tmp_path, place)
    remotes = tmp_path / "remotes"
    host = _nested_in(placed.host, remotes)
    _draft_in_unlocked(host)
    _git(host, "add", "lib/unlocked")
    _git(host, "commit", "-qm", "points to the draft")
    amend = _amended_and_pushed(host, remotes)
    (host / "staged.txt").write_text("staged\n")
    _git(host, "add", "staged.txt")

    (finding,) = doctor.unpublished_commit_problems(host, placed.here)

    assert finding.splitlines()[2] == f"{_NO_BRANCH} The folder is at {_shown(host / 'lib' / 'unlocked', amend)}."
    recording = re.match(r"record the folder's commit in its place \((.+?)\)", _the_repair(finding))
    assert recording is not None, finding
    assert recording.group(1).endswith("commit --amend --no-edit -- lib/unlocked"), finding
    _typed(placed.typed, recording.group(1))
    assert doctor.unpublished_commit_problems(host, placed.here) == []
    assert _typed(host, "git diff --cached --name-only").split() == ["staged.txt"]


def test_a_commit_amended_away_after_the_index_recorded_it_is_staged_again(tmp_path):
    # The index records the commit amended away, and the last commit does not: staging the folder's commit mends it.
    host = _nest(tmp_path)
    _draft_in_unlocked(host)
    _git(host, "add", "lib/unlocked")
    amend = _amended_and_pushed(host, tmp_path / "remotes")

    (finding,) = doctor.unpublished_commit_problems(host)

    assert finding.splitlines()[2] == f"{_NO_BRANCH} The folder is at {_shown(host / 'lib' / 'unlocked', amend)}."
    assert _the_repair(finding).startswith("record the folder's commit in its place (git add lib/unlocked), or "), (
        finding
    )
    _typed(host, "git add lib/unlocked")
    assert doctor.unpublished_commit_problems(host) == []


def test_an_earlier_commits_record_of_a_commit_amended_away_is_not_reported(tmp_path):
    # An earlier commit of the branch records a commit amended away; the last commit records the amend. No push sends
    # the commit amended away, git's push check lets the branch through, and only a rewrite of the branch would change
    # that record: it is history, so it is not reported.
    host = _nest(tmp_path)
    _draft_in_unlocked(host)
    _git(host, "add", "lib/unlocked")
    _git(host, "commit", "-qm", "points to the draft")
    _amended_and_pushed(host, tmp_path / "remotes")
    _git(host, "add", "lib/unlocked")
    _git(host, "commit", "-qm", "points to the amend")

    assert doctor.unpublished_commit_problems(host) == []


@pytest.mark.parametrize(
    ("case", "repair"),
    [
        (
            "the commit before records it too",
            "record the folder's commit in its place (git commit --amend --no-edit -- lib/unlocked), or move to ",
        ),
        (
            "the last commit is pushed",
            "record the folder's commit in its place (git add lib/unlocked), then git commit, or move to ",
        ),
        ("the folder is at it", "move to "),
    ],
)
def test_a_commit_amended_away_that_the_last_commit_records_is_mended_in_the_last_commit(tmp_path, case, repair):
    # The last commit's record is what a clone of the repository gets, so it is mended there. While the last commit is
    # unpushed, an amend records the folder's commit in its place, also where the commit before records the same: that
    # one is history. Once the last commit is pushed, a new commit does, as an amend would replace a pushed commit.
    # Where the folder is at the commit amended away, recording the folder's commit would record the same one, so the
    # folder is moved to a version a remote holds.
    placed = _placed_host(tmp_path, "top")
    remotes = tmp_path / "remotes"
    host = _nested_in(placed.host, remotes)
    draft = _draft_in_unlocked(host)
    _git(host, "add", "lib/unlocked")
    _git(host, "commit", "-qm", "points to the draft")
    if case == "the commit before records it too":
        commit_in(host, "another change")
    if case == "the last commit is pushed":
        _git(host, "push", "-q", "origin", "HEAD")
    _amended_and_pushed(host, remotes)
    if case == "the folder is at it":
        _git(host / "lib" / "unlocked", "checkout", "-q", "--detach", draft)

    (finding,) = doctor.unpublished_commit_problems(host)

    assert finding.splitlines()[2].startswith(_NO_BRANCH.removesuffix(", so a push of the folder does not send it.")), (
        finding
    )
    assert _the_repair(finding).startswith(f"{repair}a version a remote holds: "), finding
    assert _the_repair(finding).endswith('doc/dependencies.md, "Move a dependency to a version"'), finding


@pytest.mark.parametrize("place", _PLACES)
def test_a_commit_on_no_branch_no_tag_and_no_remote_is_put_on_a_branch_typed_where_doctor_ran(tmp_path, place):
    # Typed as printed, with a name for the branch, the repair puts the commit on a branch, and nothing is left to
    # find. The folder stays at the commit.
    placed = _placed_host(tmp_path, place)
    host = _nested_in(placed.host, tmp_path / "remotes")
    made = _a_commit_on_no_branch(host / "lib" / "unlocked")

    (finding,) = doctor.unreached_commit_problems(host, placed.here)

    _typed(placed.typed, _the_repair(finding).removeprefix("put it on a branch: ").replace("<branch>", "kept"))
    assert doctor.unreached_commit_problems(host, placed.here) == []
    assert _head(host / "lib" / "unlocked") == made


@pytest.mark.parametrize("place", _PLACES)
def test_each_settings_repair_typed_where_doctor_ran_clears_it(tmp_path, isolated, node_at_the_pin, place):
    # None of the three settings anywhere: one finding for the project, and one for the folders. Then another value in
    # the project's own config and in a folder's: each names its file, and its repair sets the cookbook's value there.
    placed = _placed_host(tmp_path, place)
    host = _nested_in(placed.host, tmp_path / "remotes")

    for finding in doctor.submodule_setting_problems(host, placed.here):
        _typed(placed.typed, _the_repair(finding))
    assert doctor.submodule_setting_problems(host, placed.here) == []

    _git(host, "config", "diff.submodule", "short")
    _git(host / "lib" / "dep", "config", "diff.submodule", "short")
    other_values = doctor.submodule_setting_problems(host, placed.here)
    assert len(other_values) == 2, other_values
    for finding in other_values:
        _assert_names_its_config_from_where_typed(placed, finding)
        _typed(placed.typed, _the_repair(finding))
    assert doctor.submodule_setting_problems(host, placed.here) == []


def _assert_names_its_config_from_where_typed(placed: _Placed, finding: str) -> None:
    """A config that git keeps for the clone is named from where doctor was typed, in the repair and in the line
    that says where the setting is set, as `git dep` names it: never by its absolute path."""
    words = shlex.split(_the_repair(finding))
    file = words[words.index("--file") + 1]
    assert not os.path.isabs(file) and (placed.typed / file).is_file(), finding
    assert f"  Set in {file}, " in finding, finding


@pytest.mark.parametrize("place", _PLACES)
def test_submodule_recurse_repair_typed_where_doctor_ran_takes_it_out(tmp_path, isolated, place):
    # Set in the project's own config and in a folder's. Each repair takes it out of the file it names.
    placed = _placed_host(tmp_path, place)
    host = _nested_in(placed.host, tmp_path / "remotes")
    _git(host, "config", "submodule.recurse", "true")
    _git(host / "lib" / "dep", "config", "submodule.recurse", "false")

    findings = doctor.submodule_recurse_problems(host, placed.here)

    assert len(findings) == 2, findings
    for finding in findings:
        _assert_names_its_config_from_where_typed(placed, finding)
        _typed(placed.typed, _the_repair(finding))
    assert doctor.submodule_recurse_problems(host, placed.here) == []


@pytest.mark.parametrize("place", _PLACES)
def test_tag_push_repair_typed_where_doctor_ran_takes_it_out(tmp_path, isolated, place):
    # push.followTags in the project's own config and in a folder's. Each repair takes it out of the file it names.
    placed = _placed_host(tmp_path, place)
    host = _nested_in(placed.host, tmp_path / "remotes")
    _git(host, "config", "push.followTags", "true")
    _git(host / "lib" / "dep", "config", "push.followTags", "true")

    findings = doctor.tag_push_setting_problems(host, placed.here)

    assert len(findings) == 2, findings
    for finding in findings:
        _assert_names_its_config_from_where_typed(placed, finding)
        _typed(placed.typed, _the_repair(finding))
    assert doctor.tag_push_setting_problems(host, placed.here) == []


@pytest.mark.parametrize("place", _PLACES)
def test_a_stale_deployment_tags_repair_typed_where_doctor_ran_deletes_it_on_origin(tmp_path, place):
    # A tag origin holds on another commit, under a name the record no longer derives: deleting it is the person's,
    # with the push the repair names.
    placed = _placed_host(tmp_path, place)
    host = placed.host
    _, tags = _two_deploys_recorded(host)
    _git(host, "push", "-q", "origin", *(f"refs/tags/{tag}" for tag in tags))
    _git(host, "commit", "-q", "--allow-empty", "-m", "another commit")
    _git(host, "push", "-q", "origin", "HEAD:refs/tags/deploy/mainnet/one@1999-01-01T00-00-00Z")

    (finding,) = doctor.deployment_tag_problems(host, placed.here)

    _typed(placed.typed, _the_repair(finding))
    assert doctor.deployment_tag_problems(host, placed.here) == []


@pytest.mark.parametrize("place", _PLACES)
def test_an_old_names_repair_typed_where_doctor_ran_deletes_it_here_and_on_origin(tmp_path, place):
    # A tag of the earlier naming, here and on origin, with its replacement on both: each deletion, typed where doctor
    # was, acts on the project's repository.
    placed = _placed_host(tmp_path, place)
    host = placed.host
    head, tags = _two_deploys_recorded(host)
    old = f"deploy/mainnet/one@{head[:10]}"
    _git(host, "tag", old, head)
    _git(host, "push", "-q", "origin", *(f"refs/tags/{tag}" for tag in [*tags, old]))

    (finding,) = doctor.deployment_tag_problems(host, placed.here)

    for step in _steps(_the_repair(finding)):
        _typed(placed.typed, step)
    assert doctor.deployment_tag_problems(host, placed.here) == []


@pytest.mark.parametrize("place", _PLACES)
@pytest.mark.parametrize("state", ["committed", "deleted and still tracked", "not tracked"])
def test_each_foundry_lock_repair_typed_where_doctor_ran_takes_it_away(tmp_path, place, state):
    # Each state git can know the lock in has its own removal, then git dep's update.
    placed = _placed_host(tmp_path, place)
    host = _nested_in(placed.host, tmp_path / "remotes")
    (host / "foundry.lock").write_text("{}")
    if state != "not tracked":
        _git(host, "add", "foundry.lock")
        _git(host, "commit", "-qm", "lock")
    if state == "deleted and still tracked":
        (host / "foundry.lock").unlink()

    (finding,) = doctor.foundry_lock_problems(host, placed.here)

    for step in _steps(_the_repair(finding)):
        _typed(placed.typed, step)
    assert doctor.foundry_lock_problems(host, placed.here) == []


@pytest.mark.parametrize("place", _PLACES)
def test_each_local_settings_repair_typed_where_doctor_ran_clears_it(tmp_path, place):
    # Tracked, and matched by no ignore rule: one repair takes it out of the repository and keeps the file, the other
    # adds the rule to the project's .gitignore.
    placed = _placed_host(tmp_path, place)
    host = placed.host
    settings = _write_local_settings(host, [], tracked=True)

    findings = doctor.claude_local_settings_problems(host, placed.here)

    assert len(findings) == 2, findings
    for finding in findings:
        for step in _steps(_the_repair(finding)):
            _typed(placed.typed, step)
    assert doctor.claude_local_settings_problems(host, placed.here) == []
    assert settings.is_file()


@pytest.mark.parametrize("place", _PLACES)
def test_tracked_but_ignored_repair_typed_where_doctor_ran_stops_git_tracking_them(tmp_path, place):
    # A file git tracks that an ignore rule matches. The command the repair gives stops git tracking it.
    placed = _placed_host(tmp_path, place)
    host = placed.host
    (host / "build.log").write_text("noise")
    _git(host, "add", "build.log")
    (host / ".gitignore").write_text("*.log\n")
    _git(host, "add", ".gitignore")
    _git(host, "commit", "-qm", "a log, and a rule that ignores logs")

    (finding,) = doctor.tracked_but_ignored_problems(host, placed.here)

    (untracking,) = re.findall(r"`([^`]+)`", _the_repair(finding))
    _typed(placed.typed, untracking)
    assert doctor.tracked_but_ignored_problems(host, placed.here) == []


@pytest.mark.parametrize("place", _PROJECT_FOLDERS)
def test_the_cookbooks_commands_take_away_a_folder_a_new_version_left_behind(tmp_path, place):
    # lib/dep's new version no longer has lib/child: git leaves the folder, the repository it keeps for it, and
    # lib/dep's lines for it. Doctor's repair names the cookbook's section. Typed in the project, the section's look
    # finds no work, and its commands take all three away.
    placed = _placed_host(tmp_path, place)
    host = _nested_in(placed.host, tmp_path / "remotes")
    _git(tmp_path / "remotes" / "dep", "rm", "-q", "lib/child")
    _git(tmp_path / "remotes" / "dep", "commit", "-qm", "lib/child dropped")
    _git(host / "lib" / "dep", "pull", "-q")
    _git(host, "add", "lib/dep")
    kept = placed.git_folder / "modules" / "lib" / "dep" / "modules" / "lib" / "child"
    assert (kept / "HEAD").is_file()
    _, (finding,) = doctor.submodule_problems(host, [], placed.here)
    assert _the_repair(finding).endswith(f'"{COOKBOOK_LEFT_BEHIND}" says'), finding
    look, removal = (
        block.replace("<name>", "dep").replace("<gone>", "child") for block in _cookbook_blocks(COOKBOOK_LEFT_BEHIND)
    )

    assert _typed(host, look) == ""
    for command in removal.splitlines():
        _typed(host, command)

    assert doctor.submodule_problems(host, [], placed.here)[1] == []
    assert not kept.exists()
    assert _typed(host / "lib" / "dep", "git config --local --list --name-only").count("submodule.lib/child.") == 0


@pytest.mark.parametrize("place", _PROJECT_FOLDERS)
def test_the_cookbooks_commands_remove_a_dependency(tmp_path, place):
    # "Remove a dependency", typed in the project: the look finds no work, and the removal takes the folder, its
    # entry in .gitmodules, the repository git keeps for it and its lines in the settings.
    placed = _placed_host(tmp_path, place)
    host = _nested_in(placed.host, tmp_path / "remotes")
    kept = placed.git_folder / "modules" / "lib" / "unlocked"
    assert (kept / "HEAD").is_file()
    look, removal = (block.replace("<name>", "unlocked") for block in _cookbook_blocks("Remove a dependency")[:2])

    for command in look.splitlines():
        assert _typed(host, command) == ""
    for command in removal.splitlines():
        _typed(host, command)

    assert not (host / "lib" / "unlocked").exists()
    assert not kept.exists()
    assert "submodule.lib/unlocked." not in _typed(host, "git config --local --list --name-only")


@pytest.mark.parametrize("place", _PROJECT_FOLDERS)
def test_the_cookbooks_way_out_of_an_add_of_a_branch_the_remote_lacks(tmp_path, place):
    # git's add of a branch the remote does not have clones first, then stops, and leaves the folder and the
    # repository it keeps for it. The cookbook's command for that, typed in the project, takes both away, and the add
    # typed again with no branch goes through.
    placed = _placed_host(tmp_path, place)
    host = placed.host
    remote = _init_repo(tmp_path / "remotes" / "kit")
    (remote / "a.txt").write_text("a")
    _git(remote, "add", ".")
    _git(remote, "commit", "-qm", "kit")
    adding = f"git -c protocol.file.allow=always submodule add -b nosuch {remote} lib/kit"
    assert subprocess.run(adding, shell=True, cwd=host, capture_output=True).returncode != 0
    kept = placed.git_folder / "modules" / "lib" / "kit"
    assert (kept / "HEAD").is_file()
    (row,) = [
        line for line in _cookbook_section("What can go wrong").splitlines() if "cannot be created from it" in line
    ]
    command = re.findall(r"`([^`]+)`", row.split(" | ")[-1])[0].replace("<name>", "kit")

    _typed(host, command)

    assert not (host / "lib" / "kit").exists()
    assert not kept.exists()
    _typed(host, adding.replace(" -b nosuch", ""))


# ── the tools' versions, and the environments: each read through the tool's documented interface ──
#
# Each tool reads its version from a file in the repository's top folder. A repository that uses bao-base links each
# such file to bao-base's, so a version moves in bao-base, and `git dep update` carries it to the repository. The
# link's text is what git commits, so the text is what each clone gets.

# Each pin's link, with its text, read from the folder that holds the link
_PIN_LINKS = {
    ".nvmrc": "lib/bao-base/.nvmrc",
    ".python-version": "lib/bao-base/.python-version",
    "uv.toml": "lib/bao-base/uv.toml",
    ".yarnrc.yml": "lib/bao-base/.yarnrc.yml",
    ".yarn/releases": "../lib/bao-base/.yarn/releases",
}

# What a repository lacks without each pin's link
_WITHOUT_PIN = {
    ".nvmrc": "nothing names the Node that nvm and CI install",
    ".python-version": "uv builds this repository's environments with any Python that requires-python allows",
    "uv.toml": "uv runs here at any version",
    ".yarnrc.yml": "yarn runs here with none of bao-base's settings, at whatever version the PATH finds",
    ".yarn/releases": "yarn does not start: the yarnPath of .yarnrc.yml names a release in it",
}


def _pin_consumer(tmp_path: pathlib.Path, *, leave_out: str | None = None) -> pathlib.Path:
    """A git repository declaring bao-base at lib/bao-base, as `_consumer` builds it, with each of `_PIN_LINKS` but
    `leave_out` linked, and the links tracked."""
    repo = _consumer(tmp_path, None)
    _git(repo, "init", "-q")
    for link, text in _PIN_LINKS.items():
        if link != leave_out:
            (repo / link).parent.mkdir(parents=True, exist_ok=True)
            (repo / link).symlink_to(text)
            _git(repo, "add", link)
    return repo


def _copied(link: str) -> str:
    """The file a copy in place of `link` holds: yarn's release, for the release folder."""
    return f"{link}/yarn-4.5.0.cjs" if link == ".yarn/releases" else link


def test_pins_linked_to_bao_bases_pass(tmp_path):
    # Each pin is a link git tracks, with the text that reaches bao-base's pin. bao-base's pins are its own.
    repo = _pin_consumer(tmp_path)

    assert doctor.tool_pin_link_problems(repo, repo / "lib" / "bao-base") == []
    assert doctor.tool_pin_link_problems(BAO_BASE, BAO_BASE) == []


@pytest.mark.parametrize("link", _PIN_LINKS)
def test_a_missing_pin_link_names_what_the_repository_lacks(tmp_path, link):
    # Without the link, its tool reads no pin here.
    repo = _pin_consumer(tmp_path, leave_out=link)
    folder = "mkdir -p .yarn && " if link == ".yarn/releases" else ""

    assert doctor.tool_pin_link_problems(repo, repo / "lib" / "bao-base") == [
        f"There is no {link}, so {_WITHOUT_PIN[link]}.\n"
        f"  Repair: {folder}ln -s {_PIN_LINKS[link]} {link} && git add {link}"
    ]


@pytest.mark.parametrize("link", _PIN_LINKS)
def test_a_copied_pin_is_named_with_the_commands_that_link_it(tmp_path, link):
    # A copy stays as it is when bao-base's pin moves.
    repo = _pin_consumer(tmp_path, leave_out=link)
    _write_files(repo, {_copied(link): "a copy\n"})
    kind = "folder" if link == ".yarn/releases" else "file"

    assert doctor.tool_pin_link_problems(repo, repo / "lib" / "bao-base") == [
        f"{link} is a {kind}, not a link, so it does not change with bao-base's {link}.\n"
        f"  Repair: rm -r {link} && ln -s {_PIN_LINKS[link]} {link} && git add {link}"
    ]


@pytest.mark.parametrize("state", ["absent", "tracked copy"])
@pytest.mark.parametrize("link", _PIN_LINKS)
def test_each_pin_link_repair_leaves_no_finding(tmp_path, link, state):
    # Each repair, run as printed in the repository's folder, leaves the links alone in git's index. A tracked copy is
    # taken out of the index: yarn's release, committed in .yarn/releases, too.
    repo = _pin_consumer(tmp_path, leave_out=link)
    if state == "tracked copy":
        _write_files(repo, {_copied(link): "a copy\n"})
        _git(repo, "add", _copied(link))
    (problem,) = doctor.tool_pin_link_problems(repo, repo / "lib" / "bao-base")

    subprocess.run(["bash", "-c", problem.split("  Repair: ", 1)[1]], cwd=repo, check=True)

    assert doctor.tool_pin_link_problems(repo, repo / "lib" / "bao-base") == []
    index = subprocess.run(
        ["git", "-C", str(repo), "ls-files", "--stage"], capture_output=True, text=True, check=True
    ).stdout
    assert sorted((line.split()[0], line.split("\t")[1]) for line in index.splitlines()) == sorted(
        ("120000", pinned) for pinned in _PIN_LINKS
    )


def test_a_bao_base_without_a_pin_is_reported(tmp_path):
    # A link to a file that is not there gives its tool no pin, so the missing file is the finding.
    repo = _pin_consumer(tmp_path)
    (repo / "lib" / "bao-base").unlink()
    (repo / "lib" / "bao-base").mkdir()

    assert doctor.tool_pin_link_problems(repo, repo / "lib" / "bao-base") == [
        f"lib/bao-base has no {link} for {link} to link to." for link in _PIN_LINKS
    ]


def _project(folder: pathlib.Path) -> pathlib.Path:
    """`folder`, a repository's top folder with a pyproject.toml, a package.json, and Node 26.15.1 in .nvmrc.
    Returns it."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / ".nvmrc").write_text("26.15.1\n")
    (folder / "pyproject.toml").write_text(f'[project]\nname = "{folder.name}"\nversion = "0"\n')
    (folder / "package.json").write_text(json.dumps({"name": folder.name}))
    return folder


def test_the_node_that_runs_is_compared_with_bao_bases_pin(tmp_path, recording_stub, monkeypatch):
    # bao-base's bin/install-node, which `yarn setup` runs, installs the pinned Node through nvm. The version is asked
    # of the node that runs (`node --version` in the repository) and compared with bao-base's .nvmrc. The pinned
    # version passes. A process cannot change the Node of the terminal it runs in, so the repair says where the
    # installed one runs.
    bao_base = _project(tmp_path / "bao-base")
    repository = _project(tmp_path / "repository")
    monkeypatch.setenv("PATH", recording_stub("node", version="v22.12.0").environ["PATH"])

    other = doctor.node_version_problems(repository, bao_base)
    recording_stub("node", version="v26.15.1")
    pinned = doctor.node_version_problems(repository, bao_base)

    assert other == [
        "Node 22.12.0 runs here, and bao-base's .nvmrc pins 26.15.1.\n"
        "  Repair: yarn setup, or bao-base's bin/install-node, installs it with nvm; it runs in each terminal opened "
        "after, and here after nvm use"
    ]
    assert pinned == []


def test_an_environment_uv_finds_out_of_step_is_named_with_yarn_setup(tmp_path, stand_ins):
    # uv checks each environment against its lock and its Python pin itself, changing nothing. What it says is
    # reported as it said it, with the command that brings each environment to its lock.
    bao_base = _project(tmp_path / "bao-base")
    repository = _project(tmp_path / "repository")
    environment_command(stand_ins, "uv", "print('Would install 1 package'); sys.exit(1)")

    problems = doctor.python_environment_problems(repository, bao_base)

    assert problems == [
        f"{project}: `uv sync --locked --check` exited 1:\n    Would install 1 package\n"
        "  Repair: yarn setup. Where uv says above that the lockfile needs to be updated, yarn lock first."
        for project in (bao_base, repository)
    ]


def test_each_environment_is_checked_without_the_virtual_environment_doctor_runs_in(tmp_path, stand_ins):
    # bao-base's environment and the repository's own are each checked, with no `VIRTUAL_ENV`: doctor runs in
    # bao-base's environment, and uv warns of one that is not the project's.
    bao_base = _project(tmp_path / "bao-base")
    repository = _project(tmp_path / "repository")

    problems = doctor.python_environment_problems(repository, bao_base)

    assert problems == []
    assert [arguments for _, arguments, _ in called(stand_ins)] == [
        ["sync", "--locked", "--check", "--project", str(bao_base)],
        ["sync", "--locked", "--check", "--project", str(repository)],
    ]
    assert [call["environment"]["VIRTUAL_ENV"] for call in environment_calls(stand_ins)] == [None, None]


def test_mutable_installs_are_named(tmp_path, recording_stub, monkeypatch):
    # With enableImmutableInstalls, `yarn install` fails where package.json and yarn.lock disagree, as it always does
    # on CI. yarn is asked for the setting; a repository without it is named, with the command that sets it.
    repository = _project(tmp_path / "repository")
    monkeypatch.setenv("PATH", recording_stub("yarn", stdout="false\n").environ["PATH"])
    mutable = doctor.immutable_install_problems(repository)
    yarn = recording_stub("yarn", stdout="true\n")
    immutable = doctor.immutable_install_problems(repository)

    assert mutable == [
        "yarn install here can change yarn.lock: `yarn config get enableImmutableInstalls` says false.\n"
        "  Repair: yarn config set enableImmutableInstalls true"
    ]
    assert immutable == []
    assert yarn.calls()[-1] == ["config", "get", "enableImmutableInstalls"]


def test_no_yarn_on_the_path_is_named_with_the_launchers_install(tmp_path, monkeypatch):
    # With no yarn on the PATH, yarn cannot be asked for its settings, and no yarn script runs here. bao-base's
    # bin/install-node installs yarn's launcher, which starts the release .yarnrc.yml names.
    repository = _project(tmp_path / "repository")
    monkeypatch.setenv("PATH", str(tmp_path / "nothing"))

    assert doctor.immutable_install_problems(repository) == [
        "No yarn is on the PATH here to ask whether yarn install can change yarn.lock.\n"
        "  Repair: bao-base's bin/install-node installs yarn's launcher, which starts the release .yarnrc.yml names"
    ]
