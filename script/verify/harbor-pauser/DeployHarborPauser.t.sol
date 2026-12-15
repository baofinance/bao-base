// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {BaoFactoryBytecode} from "@bao-factory/BaoFactoryBytecode.sol";
import {IBaoFactory} from "@bao-factory/IBaoFactory.sol";

import {HarborPauser_v1} from "@bao/HarborPauser_v1.sol";
import {BaoForkBlocks} from "@bao-script/BaoForkBlocks.sol";
import {SaltString} from "@bao-script/deployment/SaltString.sol";
import {DeployedCodeLib} from "@bao-script/snap/DeployedCodeLib.sol";
import {DeploymentSnapLib} from "@bao-script/snap/DeploymentSnapLib.sol";
import {NodeCheck} from "@bao-script/snap/NodeCheck.sol";
import {HARBOR_PAUSER_SALT_PREFIX} from "@bao-script/src/HarborPauserDeploy.sol";

/// @title DeployHarborPauser_Deploy
/// @notice The check of `DeployHarborPauser`'s deploy, read on the node where the deploy left it: the code at the
///         address of the pauser's salt is the build's `HarborPauser_v1`, and the node's state file records it there.
/// @dev The deploy creates no proxy and saves no batch, so the check compares no state with a reference and writes no
///      readings to approve.
contract DeployHarborPauser_Deploy is BaoForkBlocks, NodeCheck {
    /// @dev The factory's address for the pauser's salt, asked of the node selected.
    function _pauser() private view returns (address) {
        bytes32 salt = keccak256(
            abi.encodePacked(SaltString.key(HARBOR_PAUSER_SALT_PREFIX, type(HarborPauser_v1).name))
        );
        return IBaoFactory(BaoFactoryBytecode.PREDICTED_PROXY).predictAddress(salt);
    }

    /// @dev The code at the pauser's address is the build's `HarborPauser_v1`, with each library it links.
    function test_thePausersCodeIsTheBuilds() public {
        selectTheDeployBlock();
        address pauser = _pauser();
        assertEq(
            DeployedCodeLib.failure(pauser, type(HarborPauser_v1).name, _codeOnTheNode),
            "",
            "the code at the pauser's address is the build's"
        );
    }

    /// @dev The state file the check's listing is written from records the pauser's address as `HarborPauser_v1`.
    function test_theStateFileRecordsThePauser() public {
        selectTheDeployBlock();
        (bool listed, string memory contractType) = DeploymentSnapLib.typeOf(
            DeploymentSnapLib.parse(_listing()),
            _pauser()
        );
        assertTrue(listed, "the state file records the pauser's address");
        assertEq(contractType, type(HarborPauser_v1).name, "as HarborPauser_v1");
    }
}
