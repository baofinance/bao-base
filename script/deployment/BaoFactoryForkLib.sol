// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {Vm} from "forge-std/Vm.sol";
import {IBaoFactory} from "@bao-factory/IBaoFactory.sol";

/// @title BaoFactoryForkLib
/// @notice The BaoFactory made usable, on a fork, by an account that is not its owner: the account is registered as an
///         operator, as the factory's owner registers one. A test registers itself (`BaoFactoryTestLib`); a check
///         registers the deploy run it holds, which calls `factory.deploy` itself.
/// @dev It acts as the factory's owner through the cheatcodes, so it runs under forge, on a fork or a local chain.
///      Selecting another fork resets the registration: register after selecting the fork.
library BaoFactoryForkLib {
    Vm private constant vm = Vm(address(uint160(uint256(keccak256("hevm cheat code")))));

    /// @notice Register `operator` with `factory`, as `factory`'s owner, unless it is a current operator.
    function registerOperator(address factory, address operator) internal {
        if (!IBaoFactory(factory).isCurrentOperator(operator)) {
            address owner = IBaoFactory(factory).owner();
            vm.startPrank(owner);
            IBaoFactory(factory).setOperator(operator, 365 days);
            vm.stopPrank();
        }
    }
}
