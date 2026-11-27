// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {BaoForkTest} from "@bao-test/BaoForkTest.sol";
import {BaoForkBlocks} from "@bao-script/BaoForkBlocks.sol";

/// @notice A fork of mainnet taken through BaoForkTest is at the block it names.
contract TestFork is BaoForkTest, BaoForkBlocks {
    function testMainnet() public {
        createSelectFork("mainnet", AFTER_THE_DEPLOYMENTS);
        assertEq(block.number, AFTER_THE_DEPLOYMENTS);
    }
}
