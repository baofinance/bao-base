"""The checks of a deploy and of a batch compile in a repository that builds with `via_ir`.

bao-base builds without `via_ir`, so its own build does not show whether they do. harbor-price-aggregators builds with
it. The compiler then merges each function used once into the function that calls it, and stops where one variable is
too deep in the stack to reach. `NodeCheck`'s entry points are each compiled here alone, as the one call of a
contract, where the most is merged.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

BAO_BASE = Path(__file__).resolve().parents[2]

CHECK = """// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {{BaoForkBlocks}} from "@bao-script/BaoForkBlocks.sol";
import {{DeploymentCheckLib}} from "@bao-script/snap/DeploymentCheckLib.sol";
import {{NodeCheck}} from "@bao-script/snap/NodeCheck.sol";

contract OneCheck is BaoForkBlocks, NodeCheck {{
    function test_check() public {{
        DeploymentCheckLib.PointCheck memory check;
        {call};
    }}
}}
"""


@pytest.mark.parametrize(
    "call",
    [
        "checkTheDeploy(check, 1, 1)",
        "checkTheDeployWroteNoListedProxy(check, 1)",
        "checkTheBatch(check, 1, 1)",
        "checkTheBatchAgainstTheNodeBefore(check, 1)",
    ],
)
def test_a_check_compiles_with_via_ir(call, tmp_path):
    # a project of its own, with bao-base's sources and settings, and `via_ir` on
    for folder in ("script", "src"):
        shutil.copytree(BAO_BASE / folder, tmp_path / folder)
    shutil.copy(BAO_BASE / "foundry.toml", tmp_path)
    (tmp_path / "lib").symlink_to(BAO_BASE / "lib")
    (tmp_path / "test").mkdir()
    (tmp_path / "test" / "OneCheck.t.sol").write_text(CHECK.format(call=call))
    built = subprocess.run(
        ["forge", "build", "test/OneCheck.t.sol"],
        cwd=tmp_path,
        env=dict(os.environ, FOUNDRY_VIA_IR="true"),
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert built.returncode == 0, built.stdout + built.stderr
