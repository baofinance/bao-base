"""The links by which a repository that uses bao-base takes bao-base's tool versions, for the tests of doctor, which
checks them, and of lock, which makes them."""

from pathlib import Path

from bao_base import BAO_BASE

# Each pin's link, with its text, read from the folder that holds the link
PIN_LINKS = {
    ".nvmrc": "lib/bao-base/.nvmrc",
    ".python-version": "lib/bao-base/.python-version",
    "uv.toml": "lib/bao-base/uv.toml",
    ".yarnrc.yml": "lib/bao-base/.yarnrc.yml",
    ".yarn/releases": "../lib/bao-base/.yarn/releases",
}


def declare_bao_base(repository: Path) -> None:
    """Gives `repository` bao-base at lib/bao-base, listed in its .gitmodules, as a repository that uses it has it. The
    folder is a link to the bao-base the tests are part of."""
    (repository / "lib").mkdir(parents=True)
    (repository / "lib" / "bao-base").symlink_to(BAO_BASE, target_is_directory=True)
    (repository / ".gitmodules").write_text(
        '[submodule "lib/bao-base"]\n\tpath = lib/bao-base\n\turl = https://github.com/baofinance/bao-base.git\n'
    )


def make_the_links(repository: Path, leave_out: str | None = None) -> None:
    """Makes each of `PIN_LINKS` in `repository` but `leave_out`."""
    for link, text in PIN_LINKS.items():
        if link != leave_out:
            (repository / link).parent.mkdir(parents=True, exist_ok=True)
            (repository / link).symlink_to(text)
