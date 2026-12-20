"""The scratch repositories the `git dep` tests run in, and how a test types a command.

Each test gets its own remotes and its own clone, built with real git and served from paths on disk:

    shared, deep   no dependencies
    base           stands for bao-base: it holds the `bin/git-dep` under test and a `doc/dependencies.md`
    dep            has lib/shared and lib/bao-base, at an earlier commit of base whose cookbook differs
    tool           has lib/deep, and the tags v1 and v2. v2 records a newer lib/deep, and adds lib/shared
    kit            has lib/deep and lib/bao-base, the tag v1, and a newer commit that records a newer lib/deep
    proj           has lib/bao-base, lib/dep (following main), lib/shared and lib/tool (at v1)
    outer          has lib/proj: made only where the project is a dependency's folder

Nothing has kit as a dependency: it is what a test adds.

The remotes are bare, so a push works. A seed is a work clone of a remote that stands for a teammate: a
change is committed there and pushed. `world.project` is the project under test, with everything checked
out, in one of two places:

    top               a clone of proj: the project is the clone's top folder
    in-a-dependency   a clone of outer: the project is its folder lib/proj, on its branch main, as the
                      cookbook has a dependency's folder for work in it. There .git is a file, and git keeps
                      the project's repository in the outer clone's git folder

A test types `git dep ...` through git once a first `setup` by path has written the alias. The tests of
that first run type the path. The fixtures that build a world are in conftest.py.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import NamedTuple

from environment_commands import environment_command

BAO_BASE = Path(__file__).resolve().parents[3]
SCRIPT = BAO_BASE / "bin" / "git-dep"
# The script imports bao-base's package, by the package's folder: the package's own files it needs.
PACKAGE = Path("tool") / "src" / "bao_base"
PACKAGE_FILES = ("__init__.py", "dependency_folders.py", "uv_environment.py", "log.py", "program.py")
COOKBOOK = BAO_BASE / "doc" / "dependencies.md"
EARLIER_COOKBOOK = "# Dependencies: a cookbook\n\nThe cookbook as an earlier bao-base had it.\n"

# Every dependency folder of the clone, at every depth, as typed from its top folder.
FOLDERS = (
    "lib/bao-base",
    "lib/dep",
    "lib/dep/lib/bao-base",
    "lib/dep/lib/shared",
    "lib/shared",
    "lib/tool",
    "lib/tool/lib/deep",
)
# The command that runs the script by its path, typed in the clone's top folder.
BY_PATH = "lib/bao-base/bin/git-dep"

# The last commands a run prints when it writes the settings, typed in the clone's top folder: the cookbook's
# three settings and the alias, for the repository and then for every dependency folder.
FOREACH = (
    "git config push.recurseSubmodules check; git config diff.submodule log; "
    "git config status.submoduleSummary true; "
    'if [ -e bin/git-dep ]; then git config alias.dep "!bin/git-dep"; '
    'elif [ -e lib/bao-base/bin/git-dep ]; then git config alias.dep "!lib/bao-base/bin/git-dep"; fi'
)
WRITING_THE_SETTINGS = [
    "$ git config push.recurseSubmodules check",
    "$ git config diff.submodule log",
    "$ git config status.submoduleSummary true",
    "$ git config alias.dep '!lib/bao-base/bin/git-dep'",
    f"$ git submodule foreach --quiet --recursive '{FOREACH}'",
]


# The three settings of the cookbook, which every clone holds in the repository and in each dependency folder.
THE_THREE = {"push.recurseSubmodules": "check", "diff.submodule": "log", "status.submoduleSummary": "true"}


def printed(done: subprocess.CompletedProcess[str]) -> list[str]:
    """The git commands a run printed before it ran them."""
    return [line for line in done.stdout.splitlines() if line.startswith("$ ")]


def git(where: Path, *arguments: str) -> str:
    """What git prints for a command that must succeed, run in `where`."""
    return subprocess.run(["git", *arguments], cwd=where, check=True, capture_output=True, text=True).stdout.strip()


def typed(where: Path, command: str) -> subprocess.CompletedProcess[str]:
    """Run a command line exactly as a person types it, in the folder `where`."""
    return subprocess.run(command, shell=True, cwd=where, capture_output=True, text=True)


def commit(seed: Path, subject: str) -> str:
    """Change the seed's own file, commit everything in the seed, and push. Returns the commit."""
    with (seed / f"{seed.name}.txt").open("a") as file:
        file.write(f"{subject}\n")
    git(seed, "add", "-A")
    git(seed, "commit", "-qm", subject)
    git(seed, "push", "-q", "origin", "HEAD")
    return git(seed, "rev-parse", "HEAD")


def point(seed: Path, path: str, commit_id: str) -> None:
    """Put the seed's folder `path` at the commit, for the seed's next commit to record."""
    git(seed / path, "fetch", "-q", "origin")
    git(seed / path, "checkout", "-q", commit_id)


def a_commit_in(folder: Path, subject_line: str) -> str:
    """A commit made in the folder as it stands, with a file of its own. Nothing is pushed. Returns the commit."""
    (folder / f"{subject_line.replace(' ', '-')}.txt").write_text(f"{subject_line}\n")
    git(folder, "add", "-A")
    git(folder, "commit", "-qm", subject_line)
    return head(folder)


def a_run_stood_in_for(bao_base: Path, stand_ins: Path, body: str = "") -> None:
    """Puts a stand-in for bao-base's `run` in the folder `bao_base`, which holds none in this world, without committing
    it. It records each call with the other commands in `stand_ins` (`environment_commands.called`), then runs the
    Python `body`."""
    environment_command(stand_ins, "run", body)
    (bao_base / "run").symlink_to(stand_ins / "bin" / "run")


def state(project: Path) -> tuple[str, str]:
    """Where every folder is, and what git reports as changed: enough to see that a command changed nothing."""
    return git(project, "submodule", "status", "--recursive"), git(project, "status", "--porcelain")


def recorded(project: Path, path: str) -> str:
    """The commit that is staged for the folder `path`: what the project's next commit records for it."""
    return git(project, "ls-files", "--stage", "--", path).split()[1]


def head(folder: Path) -> str:
    """The commit a folder is at."""
    return git(folder, "rev-parse", "HEAD")


def subject(folder: Path) -> str:
    """The subject of the commit a folder is at, which says which commit of the scratch world it is."""
    return git(folder, "log", "-1", "--format=%s")


def branch(folder: Path) -> str | None:
    """The branch a folder is on, or None when it is on none."""
    found = subprocess.run(
        ["git", "symbolic-ref", "--quiet", "--short", "HEAD"], cwd=folder, capture_output=True, text=True
    )
    return found.stdout.strip() if found.returncode == 0 else None


def setting(folder: Path, key: str) -> str | None:
    """The value git uses for a setting in `folder`, or None when nothing sets it."""
    found = subprocess.run(["git", "config", "--get", key], cwd=folder, capture_output=True, text=True)
    return found.stdout.strip() if found.returncode == 0 else None


def own_setting(folder: Path, key: str) -> str | None:
    """The value the folder's own config holds for a setting, or None when it holds none."""
    found = subprocess.run(["git", "config", "--local", "--get", key], cwd=folder, capture_output=True, text=True)
    return found.stdout.strip() if found.returncode == 0 else None


def commits(count: int) -> str:
    """A count of commits, as a run says it: `1 commit`, `2 commits`."""
    return f"{count} commit{'' if count == 1 else 's'}"


def went(where: str, start: str, end: str, on: str | None, back: int = 0, forward: int = 0) -> str:
    """The line a run prints for a folder it moves: which way and by how many commits, from where to where, and the
    branch the folder ends on, or none."""
    ways = [f"back {commits(back)}"] if back else []
    ways += [f"forward {commits(forward)}"] if forward else []
    return f"{where}: {' and '.join(ways)}, {start[:10]} to {end[:10]}, on {on or 'no branch'}"


def at(where: str, commit_id: str, on: str | None) -> str:
    """The line a run prints for a folder that is at the commit it would move to: it is not moved."""
    return f"{where}: at {commit_id[:10]}, on {on or 'no branch'}"


def left_on(where: str, on: str, commit_id: str, record: str) -> str:
    """The line `update` with no name prints for a folder on a branch that the recorded commit is not ahead of."""
    return f"{where}: left on its branch {on} at {commit_id[:10]}: the recorded {record[:10]} is not ahead of it."


def refused(where: str, start: str, end: str, lost: list[str], forced: str) -> str:
    """What a run says when a move would leave commits on no branch, no tag and no remote, newest first: the folder is
    not moved, and the git command that moves it anyway comes with a warning that it loses them."""
    return (
        f"{where}: not moved. Moving it from {start[:10]} to {end[:10]} leaves {commits(len(lost))} on no branch, "
        f"no tag and no remote: {', '.join(commit_id[:10] for commit_id in lost)}.\n"
        f"Warning: this command moves it and loses them, for git's reflog alone to find: {forced}. "
        "Then type the command again."
    )


def settings_written_from(way: str) -> list[str]:
    """The lines a run prints when it writes the settings of a repository it reaches from the folder typed in as
    `git -C <way>`."""
    return [line.replace("$ git ", f"$ git -C {way} ", 1) for line in WRITING_THE_SETTINGS]


def a_clone_of(world: World, remote: str, name: str) -> Path:
    """A clone of `remote` outside the tree: the person's other clone on this computer. Returns its folder."""
    clone = world.root / name
    git(world.root, "clone", "-q", str(world.remote(remote)), str(clone))
    return clone


def a_clone_with_the_script(world: World, remote: str, name: str) -> Path:
    """A clone of `remote` outside the tree, with its lib/bao-base checked out, so the script runs there by its path:
    the person's other clone of a repository of their own. Returns its folder."""
    clone = a_clone_of(world, remote, name)
    git(clone, "submodule", "update", "-q", "--init", "--", "lib/bao-base")
    return clone


def made_elsewhere(world: World, remote: str, folder: Path, subject_line: str, dated: str | None = None) -> str:
    """A commit made on the folder's commit in a clone of `remote` outside the tree, then fetched into `folder` and
    checked out there: how `push` leaves a folder that follows no branch. No remote has it. `dated` sets the commit's
    time. Returns the commit."""
    clone = world.root / f"work-{remote}-{subject_line.replace(' ', '-')}"
    git(world.root, "clone", "-q", str(world.remote(remote)), str(clone))
    git(clone, "checkout", "-q", "--detach", head(folder))
    (clone / f"{subject_line.replace(' ', '-')}.txt").write_text(f"{subject_line}\n")
    git(clone, "add", "-A")
    when = {} if dated is None else {"GIT_AUTHOR_DATE": dated, "GIT_COMMITTER_DATE": dated}
    subprocess.run(
        ["git", "commit", "-qm", subject_line], cwd=clone, check=True, capture_output=True, env={**os.environ, **when}
    )
    made = head(clone)
    git(folder, "fetch", "-q", str(clone), made)
    git(folder, "checkout", "-q", "--detach", made)
    return made


PLACES = ("top", "in-a-dependency")


class World(NamedTuple):
    """One test's remotes, seeds and clone. `top` is the clone's top folder: the project itself, or the outer
    clone that holds it. `git_folder` is the folder git keeps the project's repository in, named from the
    project's top folder: `.git` in a clone's top folder, and a path into the outer clone's `.git` in a
    dependency's folder."""

    root: Path
    project: Path
    top: Path
    git_folder: str

    def kept(self, name: str) -> Path:
        """The folder git keeps the repository of the project's dependency `name` in."""
        return self.project / self.git_folder / "modules" / name

    def remote(self, name: str) -> Path:
        return self.root / "remotes" / f"{name}.git"

    def seed(self, name: str) -> Path:
        return self.root / "seeds" / name


def build_world(root: Path, place: str) -> World:
    remotes, seeds = root / "remotes", root / "seeds"
    remotes.mkdir()
    seeds.mkdir()
    for name in ("shared", "deep", "base", "dep", "tool", "kit", "proj"):
        git(root, "init", "-q", "--bare", str(remotes / f"{name}.git"))
        git(root, "clone", "-q", str(remotes / f"{name}.git"), str(seeds / name))
    commit(seeds / "shared", "shared s1")
    commit(seeds / "deep", "deep d1")

    base = seeds / "base"
    (base / "bin").mkdir()
    shutil.copy(SCRIPT, base / "bin" / "git-dep")
    (base / PACKAGE).mkdir(parents=True)
    for name in PACKAGE_FILES:
        shutil.copy(BAO_BASE / PACKAGE / name, base / PACKAGE / name)
    # The Python the script runs on: where the one that starts it is another, it hands itself to bao-base's uv.
    shutil.copy(BAO_BASE / ".python-version", base / ".python-version")
    # As bao-base's own .gitignore has it: Python writes the module's bytecode beside it when the script runs.
    (base / ".gitignore").write_text("__pycache__/\n")
    (base / "doc").mkdir()
    (base / "doc" / "dependencies.md").write_text(EARLIER_COOKBOOK)
    commit(base, "base b1")

    dep = seeds / "dep"
    git(dep, "submodule", "--quiet", "add", str(remotes / "shared.git"), "lib/shared")
    git(dep, "submodule", "--quiet", "add", str(remotes / "base.git"), "lib/bao-base")
    commit(dep, "dep c1")

    shutil.copy(COOKBOOK, base / "doc" / "dependencies.md")
    commit(base, "base b2")

    tool = seeds / "tool"
    git(tool, "submodule", "--quiet", "add", str(remotes / "deep.git"), "lib/deep")
    commit(tool, "tool t1")
    git(tool, "tag", "v1")
    kit = seeds / "kit"
    git(kit, "submodule", "--quiet", "add", str(remotes / "deep.git"), "lib/deep")
    git(kit, "submodule", "--quiet", "add", str(remotes / "base.git"), "lib/bao-base")
    commit(kit, "kit k1")
    git(kit, "tag", "v1")

    newer_deep = commit(seeds / "deep", "deep d2")
    point(tool, "lib/deep", newer_deep)
    git(tool, "submodule", "--quiet", "add", str(remotes / "shared.git"), "lib/shared")
    commit(tool, "tool t2")
    git(tool, "tag", "v2")
    git(tool, "push", "-q", "origin", "--tags")
    point(kit, "lib/deep", newer_deep)
    commit(kit, "kit k2")
    git(kit, "push", "-q", "origin", "--tags")

    proj = seeds / "proj"
    git(proj, "submodule", "--quiet", "add", str(remotes / "base.git"), "lib/bao-base")
    git(proj, "submodule", "--quiet", "add", "-b", "main", str(remotes / "dep.git"), "lib/dep")
    git(proj, "submodule", "--quiet", "add", str(remotes / "shared.git"), "lib/shared")
    git(proj, "submodule", "--quiet", "add", str(remotes / "tool.git"), "lib/tool")
    git(proj / "lib" / "tool", "checkout", "-q", "v1")
    (proj / "src").mkdir()
    (proj / "src" / "p.txt").write_text("p\n")
    commit(proj, "proj p1")

    if place == "top":
        project = root / "project"
        git(root, "clone", "-q", "--recurse-submodules", str(remotes / "proj.git"), str(project))
        world = World(root, project, project, ".git")
    else:
        git(root, "init", "-q", "--bare", str(remotes / "outer.git"))
        git(root, "clone", "-q", str(remotes / "outer.git"), str(seeds / "outer"))
        git(seeds / "outer", "submodule", "--quiet", "add", str(remotes / "proj.git"), "lib/proj")
        commit(seeds / "outer", "outer o1")
        top = root / "outer"
        git(root, "clone", "-q", "--recurse-submodules", str(remotes / "outer.git"), str(top))
        project = top / "lib" / "proj"
        git(project, "switch", "-q", "main")
        world = World(root, project, top, os.path.relpath(top / ".git" / "modules" / "lib" / "proj", project))
    # A test that finds a folder git keeps gone is only as good as the folder named, so the name is checked.
    assert (world.kept("lib/tool") / "HEAD").is_file(), f"git keeps no repository at {world.kept('lib/tool')}"
    return world
