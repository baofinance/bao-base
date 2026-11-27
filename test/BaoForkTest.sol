// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {BaoTest} from "@bao-test/BaoTest.sol";
import {ForkBlockRegistry} from "@bao-script/ForkBlockRegistry.sol";

/// @title BaoForkTest
/// @notice BaoTest with forks: forge's createFork and createSelectFork, taken only at a block or transaction the
///         repo's fork-block registry holds. A fork-taking test is `<Test> is BaoForkTest, <its repo's blocks
///         contract>`, and names its block by the constant the blocks contract declares, by `LATEST`, or by a number
///         it derives, from a capture's manifest say, which the registry must hold.
/// @dev A pinned block is what makes a test reproducible, and what forge caches: each block is a cache of its own,
///      fetched from the provider on every machine's first run, and a burst of requests from every suite that forks
///      at it. The registry keeps the blocks few and deliberate.
///      The endpoint is named by its foundry.toml alias: the fork then takes that entry's retries, which win over a
///      runner's --fork-retries. One given the URL `vm.rpcUrl` returns takes them only when every entry at that URL
///      agrees.
abstract contract BaoForkTest is BaoTest, ForkBlockRegistry {
    /// @notice Create a fork of `endpoint` at `blockNumber`, without selecting it.
    function createFork(string memory endpoint, uint256 blockNumber) internal returns (uint256 forkId) {
        return vm.createFork(endpoint, _registeredBlock(blockNumber));
    }

    /// @notice Create a fork of `endpoint` holding the state before `transaction` ran, without selecting it.
    function createForkAtTransaction(string memory endpoint, bytes32 transaction) internal returns (uint256 forkId) {
        return vm.createFork(endpoint, _registeredTransaction(transaction));
    }

    /// @notice Create and select a fork of `endpoint` at `blockNumber`.
    function createSelectFork(string memory endpoint, uint256 blockNumber) internal returns (uint256 forkId) {
        return vm.createSelectFork(endpoint, _registeredBlock(blockNumber));
    }

    /// @notice Create and select a fork of `endpoint` holding the state before `transaction` ran.
    function createSelectForkAtTransaction(
        string memory endpoint,
        bytes32 transaction
    ) internal returns (uint256 forkId) {
        return vm.createSelectFork(endpoint, _registeredTransaction(transaction));
    }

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
