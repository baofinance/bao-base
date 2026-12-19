"""Unit tests of constructor_writes's check, with `forge` and `cast` stubs on PATH in place of a build."""

from __future__ import annotations

import sys

from bao_base import constructor_writes as mod
from bao_base.checks import Location, Problem

# A stand-in for `forge inspect`: it prints the code its last argument asks for.
_FORGE = """#!{python}
import sys
print({codes!r}[sys.argv[-1]])
"""

_SOURCE = "pragma solidity 0.8.30;\ncontract C {}\n"

# A build-info of `src/C.sol`, declaring `C`, with no constructor, at its second line.
_BUILD_INFO = {
    "input": {"sources": {"src/C.sol": {"content": _SOURCE}}},
    "output": {
        "sources": {
            "src/C.sol": {
                "id": 0,
                "ast": {
                    "nodeType": "SourceUnit",
                    "id": 1,
                    "src": f"0:{len(_SOURCE)}:0",
                    "nodes": [
                        {
                            "nodeType": "ContractDefinition",
                            "id": 2,
                            "name": "C",
                            "src": f"{_SOURCE.index('contract')}:13:0",
                            "nodes": [],
                        }
                    ],
                },
            }
        }
    },
}


def test_a_runtime_not_inside_the_creation_code_is_a_problem(recording_stub, monkeypatch):
    # where forge's runtime code is not inside its creation code, the constructor's code cannot be told apart: the
    # check names the contract, and counts no write
    cast = recording_stub("cast")
    forge = cast.folder / "forge"
    forge.write_text(
        _FORGE.format(python=sys.executable, codes={"bytecode": "0x60806040", "deployedBytecode": "0x6000"})
    )
    forge.chmod(0o755)
    monkeypatch.setenv("PATH", cast.environ["PATH"])

    found = mod.check("out", [_BUILD_INFO], ["src/C.sol:C"], (), "src/")

    assert list(found.problems) == [
        Problem(
            Location("src/C.sol", 2),
            "the constructor of C cannot be read: forge inspect's runtime code is not inside its creation code",
        )
    ]
    assert cast.calls() == []
