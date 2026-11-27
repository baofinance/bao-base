// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {ForkBlock, ForkBlockRegistry} from "@bao-script/ForkBlockRegistry.sol";

/// @title BaoForkBlocks
/// @notice bao-base's blocks and transactions, the registry every repo's extends. A repo's blocks contract is
///         `<Repo>ForkBlocks is <its parent's>`: it declares its own constants and overrides `_forkBlocks` with
///         `_extended(super._forkBlocks(), <its own entries>)`. Name a block for what it is, and say why it is needed.
///         `cast find-block <unix time>` finds the block for a time.
abstract contract BaoForkBlocks is ForkBlockRegistry {
    /// @notice A block after the deployments the suites read, for a fork any such block does: which block does not
    ///         matter.
    uint256 internal constant AFTER_THE_DEPLOYMENTS = 24_699_497;

    /// @notice The first of two USDT transfers by one sender, the 7th and 8th transactions of block 26,248,724: a
    ///         check of a batch where it ran replays its transactions in turn from a fork made at the first.
    bytes32 internal constant USDT_TRANSFERS = 0xd3257e6cf6263636441c2af629d715f2f5c6e324bc1c5cbe420541a96d6d26dd;

    function _forkBlocks() internal pure virtual override returns (ForkBlock[] memory entries) {
        entries = new ForkBlock[](2);
        entries[0] = ForkBlock("after-the-deployments", AFTER_THE_DEPLOYMENTS, bytes32(0));
        entries[1] = ForkBlock("usdt-transfers", 0, USDT_TRANSFERS);
    }
}
