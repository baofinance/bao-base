"""The files that pin the tools' versions, and the links by which a repository that uses bao-base takes bao-base's.

Each tool reads its version from a file in the repository's top folder. bao-base holds those files, and a repository
that uses bao-base links each of its own to bao-base's, so a version moves in bao-base alone. git commits a link's text,
so the text is what every clone gets: a path from the link's folder to bao-base's, inside the repository.

`yarn lock` makes the links (`link`), and `yarn doctor` checks them. lock runs before bao-base's environment exists, so
this module and each it imports use only the standard library.
"""

import logging
import os
import shutil
import subprocess
from collections.abc import Iterable
from pathlib import Path

from bao_base import log
from bao_base.dependency_folders import declared_submodules

LOGGER = logging.getLogger(__name__)

# The links that decide which yarn runs: its settings, whose yarnPath names its release, and the releases
YARN_LINKS = (".yarnrc.yml", ".yarn/releases")

# Each file a tool reads its version from, in the repository's top folder, with what a repository lacks without it:
# Node's version in .nvmrc, Python's in .python-version, uv's in uv.toml, and yarn's in YARN_LINKS
LINKS = {
    ".nvmrc": "nothing names the Node that nvm and CI install",
    ".python-version": "uv builds this repository's environments with any Python that requires-python allows",
    "uv.toml": "uv runs here at any version",
    ".yarnrc.yml": "yarn runs here with none of bao-base's settings, at whatever version the PATH finds",
    ".yarn/releases": "yarn does not start: the yarnPath of .yarnrc.yml names a release in it",
}


def bao_base_folder(root: Path, bao_base: Path) -> str:
    """bao-base's folder as the repository at `root` names it: the path its .gitmodules declares for the folder that
    is `bao_base`, so a message names the folder every clone has. Both paths are resolved. A folder no entry declares is
    named by its path from `root`."""
    return next(
        (entry.path for entry in declared_submodules(root) if (root / entry.path).resolve() == bao_base),
        os.path.relpath(bao_base, root),
    )


def link_text(folder: str, link: str, target: str) -> str:
    """The text of `link`, a path in a repository, that leads to `target`, a path in the repository's bao-base, whose
    folder there is `folder` (`bao_base_folder`): the path from the folder that holds the link."""
    return os.path.relpath(os.path.join(folder, target), os.path.dirname(link) or ".")


def unlinked(root: Path, bao_base: Path, links: Iterable[str] = LINKS) -> dict[str, str]:
    """Each of `links` that the repository at `root` does not have as a link to the same path in `bao_base`, with the
    text the link should have. bao-base itself holds the files, and needs no link."""
    root, bao_base = root.resolve(), bao_base.resolve()
    if root == bao_base:
        return {}
    folder = bao_base_folder(root, bao_base)
    texts = {link: link_text(folder, link, link) for link in links}
    return {
        link: text for link, text in texts.items() if not (root / link).is_symlink() or os.readlink(root / link) != text
    }


def link(root: Path, bao_base: Path) -> None:
    """Makes each of `LINKS` that the repository at `root` lacks (`unlinked`), logging each command as typed in `root`.

    What is there in a link's place, a file, a folder or a link to another path, is replaced where git has committed all
    it holds. Where git has not, replacing it would lose it: the run stops, naming it, before any link is made. So does a
    run for a `bao_base` outside the repository, as no clone has the path to it."""
    missing = unlinked(root, bao_base)
    if not missing:
        return
    if bao_base_folder(root.resolve(), bao_base.resolve()).split(os.sep)[0] == os.pardir:
        raise log.Failure(
            f"{bao_base} is not in {root}, so no link there to its files holds in another clone. Type the run lock of "
            "the bao-base in that repository."
        )
    in_place = [path for path in missing if os.path.lexists(root / path)]
    if in_place:
        uncommitted = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=all", "--ignored", "--", *in_place],
            cwd=root,
            stdout=subprocess.PIPE,
            text=True,
            check=True,
        ).stdout
        if uncommitted:
            raise log.Failure(
                "yarn lock puts links to bao-base's in the place of these, and git has not committed what they hold. "
                f"Commit them or delete them, then type yarn lock again.\n{uncommitted.rstrip()}"
            )
    for path, text in missing.items():
        place = root / path
        if path in in_place:
            LOGGER.info(f"$ rm -r {path}")
            if place.is_dir() and not place.is_symlink():
                shutil.rmtree(place)
            else:
                place.unlink()
        if not place.parent.exists():
            LOGGER.info(f"$ mkdir -p {os.path.dirname(path)}")
            place.parent.mkdir(parents=True)
        LOGGER.info(f"$ ln -s {text} {path}")
        place.symlink_to(text)
