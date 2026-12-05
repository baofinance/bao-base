// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {Script} from "forge-std/Script.sol";
import {console} from "forge-std/console.sol";
import {LibString} from "@solady/utils/LibString.sol";
import {DynamicBufferLib} from "@solady/utils/DynamicBufferLib.sol";

import {ForkBlock, ForkBlockRegistry} from "@bao-script/ForkBlockRegistry.sol";

/// @title ForkBlockListing
/// @notice A repo's fork-block registry printed as one line of JSON, for the tools that do not read Solidity:
///         `{"blocks":{"<name>":<number>,...},"transactions":{"<name>":"0x<hash>",...}}`. `run anvil` resolves a
///         block or transaction name from it. Each repo's `script/ForkBlocks.s.sol` holds one contract,
///         `<Repo>ForkBlockListing is ForkBlockListing, <its blocks contract>`, run as
///         `forge script script/ForkBlocks.s.sol`.
abstract contract ForkBlockListing is Script, ForkBlockRegistry {
    using DynamicBufferLib for DynamicBufferLib.DynamicBuffer;

    /// @notice Print the registry, checked, as one line of JSON.
    function run() external pure {
        ForkBlock[] memory entries = _checkedForkBlocks();
        DynamicBufferLib.DynamicBuffer memory blocks;
        DynamicBufferLib.DynamicBuffer memory transactions;
        for (uint256 i = 0; i < entries.length; ++i) {
            string memory name = string.concat('"', LibString.escapeJSON(entries[i].name), '":');
            if (entries[i].number != 0) {
                string memory entry = string.concat(name, LibString.toString(entries[i].number));
                blocks.p(bytes(blocks.length() == 0 ? "" : ","), bytes(entry));
            } else {
                string memory hash = LibString.toHexString(uint256(entries[i].transaction), 32);
                string memory entry = string.concat(name, '"', hash, '"');
                transactions.p(bytes(transactions.length() == 0 ? "" : ","), bytes(entry));
            }
        }
        console.log(string.concat('{"blocks":{', blocks.s(), '},"transactions":{', transactions.s(), "}}"));
    }
}
