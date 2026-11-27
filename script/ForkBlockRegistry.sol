// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {LibString} from "@solady/utils/LibString.sol";

/// @notice A block or a transaction a fork is taken at, under its name: `number` for the state after a block,
///         `transaction` for the state before a transaction, the other zero.
struct ForkBlock {
    string name;
    uint256 number;
    bytes32 transaction;
}

/// @title ForkBlockRegistry
/// @notice Every block and transaction a repo's forks are taken at, by name. Each is a cache of its own, fetched from
///         the provider on every machine's first run, and a burst of requests from every suite that forks at it, so
///         the registry keeps them few and deliberate. A repo declares its blocks and transactions as constants in its
///         blocks contract and lists them in `_forkBlocks`: bao-base's `BaoForkBlocks`, then each repo's extending its
///         parent's. A name means one block across the repos, and redeclaring a constant a contract inherits does not
///         compile.
/// @dev `_forkBlocks` has no body: a repo's blocks contract implements it, and a contract that reaches the registry
///      through more than one path takes that one implementation. So a test base another repo inherits does not
///      inherit its own repo's blocks contract: a test inheriting it and its repo's blocks would hold two
///      implementations, and fail to compile.
abstract contract ForkBlockRegistry {
    /// @notice The highest block the registry holds. A fork for recent state is taken at it, and moves forward when a
    ///         newer block is registered.
    uint256 internal constant LATEST = type(uint256).max;

    /// @dev The name `run anvil` gives the chain's head, which no entry takes.
    string private constant LATEST_NAME = "latest";

    /// @notice Every block and transaction the repo's forks are taken at: its parent's entries, then its own.
    function _forkBlocks() internal pure virtual returns (ForkBlock[] memory);

    /// @notice `blockNumber`, when the registry holds it; for `LATEST`, the highest block it holds. Any other block
    ///         is refused, naming it.
    function _registeredBlock(uint256 blockNumber) internal pure returns (uint256 registered) {
        ForkBlock[] memory entries = _checkedForkBlocks();
        uint256 highest = 0;
        for (uint256 i = 0; i < entries.length; ++i) {
            // a transaction's entry holds no block: its number is zero, and block zero matches none
            if (entries[i].number != 0 && entries[i].number == blockNumber) {
                return blockNumber;
            }
            if (entries[i].number > highest) {
                highest = entries[i].number;
            }
        }
        if (blockNumber != LATEST) {
            revert(string.concat("the fork-block registry does not hold block ", LibString.toString(blockNumber)));
        }
        if (highest == 0) {
            revert("the fork-block registry holds no block, so LATEST names none");
        }
        registered = highest;
    }

    /// @notice `transaction`, when the registry holds it. Any other transaction is refused, naming it.
    function _registeredTransaction(bytes32 transaction) internal pure returns (bytes32 registered) {
        ForkBlock[] memory entries = _checkedForkBlocks();
        for (uint256 i = 0; i < entries.length; ++i) {
            // a block's entry holds no transaction: its hash is zero, and transaction zero matches none
            if (entries[i].transaction != bytes32(0) && entries[i].transaction == transaction) {
                return transaction;
            }
        }
        revert(
            string.concat(
                "the fork-block registry does not hold transaction ",
                LibString.toHexString(uint256(transaction), 32)
            )
        );
    }

    /// @notice The registry, refused when an entry holds neither a block nor a transaction, or both, when a name
    ///         is held twice, or when an entry is named `latest`.
    function _checkedForkBlocks() internal pure returns (ForkBlock[] memory entries) {
        entries = _forkBlocks();
        for (uint256 i = 0; i < entries.length; ++i) {
            string memory name = entries[i].name;
            if ((entries[i].number == 0) == (entries[i].transaction == bytes32(0))) {
                revert(
                    string.concat(
                        "the fork-block registry's entry ",
                        name,
                        " holds neither a block nor a transaction, or both"
                    )
                );
            }
            if (LibString.eq(name, LATEST_NAME)) {
                revert("the fork-block registry names an entry latest, the name of the chain's head");
            }
            for (uint256 j = 0; j < i; ++j) {
                if (LibString.eq(name, entries[j].name)) {
                    revert(string.concat("the fork-block registry names ", name, " twice"));
                }
            }
        }
    }

    /// @notice `parent`'s entries, then `own`: a repo's registry over its parent's.
    function _extended(
        ForkBlock[] memory parent,
        ForkBlock[] memory own
    ) internal pure returns (ForkBlock[] memory entries) {
        entries = new ForkBlock[](parent.length + own.length);
        for (uint256 i = 0; i < parent.length; ++i) {
            entries[i] = parent[i];
        }
        for (uint256 i = 0; i < own.length; ++i) {
            entries[parent.length + i] = own[i];
        }
    }
}
