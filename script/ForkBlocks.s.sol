// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {BaoForkBlocks} from "@bao-script/BaoForkBlocks.sol";
import {ForkBlockListing} from "@bao-script/ForkBlockListing.sol";

/// @title BaoForkBlockListing
/// @notice bao-base's fork-block registry, printed for `run anvil`: `forge script script/ForkBlocks.s.sol`.
contract BaoForkBlockListing is ForkBlockListing, BaoForkBlocks {}
