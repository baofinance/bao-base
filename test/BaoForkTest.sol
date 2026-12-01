// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {BaoTest} from "@bao-test/BaoTest.sol";
import {ForkBlockRegistry} from "@bao-script/ForkBlockRegistry.sol";

/// @title BaoForkTest
/// @notice BaoTest with forks, taken through the fork-block registry's createFork and createSelectFork only at a block
///         or transaction the repo's registry holds. A fork-taking test is `<Test> is BaoForkTest, <its repo's blocks
///         contract>`.
/// @dev A pinned block is what makes a test reproducible, and what forge caches: each block is a cache of its own,
///      fetched from the provider on every machine's first run, and a burst of requests from every suite that forks
///      at it. The registry keeps the blocks few and deliberate.
abstract contract BaoForkTest is BaoTest, ForkBlockRegistry {
    /// @notice Select a fork of mainnet at `blockNumber` and leave the BaoFactory usable on it.
    /// @dev These two steps compose in one order only, so they are paired here rather than left to each suite to
    ///      sequence. `vm.createSelectFork` replaces account state, so a factory ensured beforehand does not carry
    ///      into the fork and neither does the operator registration that came with it: whatever deploys next then
    ///      reverts `Unauthorized()` at its first `factory.deploy`. Ensuring afterwards also meets the factory
    ///      already deployed on mainnet rather than a local rebuild of it, which is the one these tests exist to
    ///      deploy through.
    ///
    ///      `createSelectFork` stays as it is: suites that fork only for real token contracts are not made to stand
    ///      up a factory they never call.
    /// @return factory The functional BaoFactory instance, with the caller registered as an operator
    function forkMainnetWithBaoFactory(uint256 blockNumber) internal returns (address factory) {
        createSelectFork("mainnet", blockNumber);
        return _ensureBaoFactory();
    }
}
