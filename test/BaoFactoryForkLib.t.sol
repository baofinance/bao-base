// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {BaoTest} from "@bao-test/BaoTest.sol";
import {IBaoFactory} from "@bao-factory/IBaoFactory.sol";
import {BaoFactoryForkLib} from "@bao-script/deployment/BaoFactoryForkLib.sol";

/// @notice BaoFactoryForkLib registers an account with the BaoFactory as the factory's owner would, so that the account
///         can deploy through it: a test registers itself, and a check registers the deploy run it holds.
contract BaoFactoryForkLibTest is BaoTest {
    address private factory;
    address private account;

    function setUp() public {
        factory = _ensureBaoFactory();
        account = makeAddr("account");
    }

    // An account that is not an operator becomes one.
    function test_registerOperator_registersAnAccount() public {
        assertFalse(IBaoFactory(factory).isCurrentOperator(account), "not an operator before");

        BaoFactoryForkLib.registerOperator(factory, account);

        assertTrue(IBaoFactory(factory).isCurrentOperator(account), "an operator after");
    }

    // A current operator is left as it is: the owner is not asked to register it again.
    function test_registerOperator_leavesACurrentOperatorAsItIs() public {
        BaoFactoryForkLib.registerOperator(factory, account);
        vm.expectCall(factory, abi.encodeWithSelector(IBaoFactory.setOperator.selector), 0);

        BaoFactoryForkLib.registerOperator(factory, account);

        assertTrue(IBaoFactory(factory).isCurrentOperator(account), "still an operator");
    }
}
