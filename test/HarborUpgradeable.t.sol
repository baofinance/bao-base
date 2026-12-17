// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {BaoTest} from "@bao-test/BaoTest.sol";
import {ERC1967ProxyLeftUninitialized} from "@bao-test/mocks/ERC1967ProxyLeftUninitialized.sol";
import {IERC165} from "@openzeppelin/contracts/utils/introspection/IERC165.sol";
import {IERC5313} from "@openzeppelin/contracts/interfaces/IERC5313.sol";
import {ERC1967Utils} from "@openzeppelin/contracts/proxy/ERC1967/ERC1967Utils.sol";

import {HarborPauser_v1} from "@bao/HarborPauser_v1.sol";
import {IHarborFixedOwnable} from "@bao/interfaces/IHarborFixedOwnable.sol";
import {IHarborPauser_v1} from "@bao/interfaces/IHarborPauser_v1.sol";

// ═══════════════════════════════════════════════════════════════
// A HarborFixedOwnable contract behind a proxy.
// Uses HarborPauser_v1 as the concrete test subject. Its owner is
// fixed in its code, so a proxy on it has nothing to initialize.
// ═══════════════════════════════════════════════════════════════

contract HarborFixedOwnableProxyTest is BaoTest {
    /// The owner a proxy on the pauser reports is the multisig fixed in the pauser's code.
    function test_behindAProxy_ownerIsMultisig() public {
        address proxy = address(new ERC1967ProxyLeftUninitialized(address(new HarborPauser_v1())));

        assertEq(HarborPauser_v1(proxy).owner(), HARBOR_MULTISIG, "owner is multisig");
    }

    /// A call of any function the pauser does not have reverts as paused.
    function test_behindAProxy_pauserRevertsAllCalls() public {
        address proxy = address(new ERC1967ProxyLeftUninitialized(address(new HarborPauser_v1())));

        vm.expectRevert(
            abi.encodeWithSelector(
                IHarborPauser_v1.Paused.selector,
                "Contract is paused and all functions are disabled"
            )
        );
        (bool ok, ) = proxy.call(abi.encodeWithSignature("someFunction()"));
        // expectRevert consumes the revert, so ok would be true from expectRevert perspective
        ok; // silence unused warning
    }

    /// The multisig upgrades a proxy on the pauser.
    function test_behindAProxy_upgradeByMultisig() public {
        address impl2 = address(new HarborPauser_v1());
        address proxy = address(new ERC1967ProxyLeftUninitialized(address(new HarborPauser_v1())));

        vm.startPrank(HARBOR_MULTISIG);
        HarborPauser_v1(proxy).upgradeToAndCall(impl2, "");
        vm.stopPrank();

        address installed = address(uint160(uint256(vm.load(proxy, ERC1967Utils.IMPLEMENTATION_SLOT))));
        assertEq(installed, impl2, "impl upgraded");
    }

    /// Anyone else is refused the upgrade.
    function test_behindAProxy_upgradeReverts_notOwner() public {
        address impl2 = address(new HarborPauser_v1());
        address proxy = address(new ERC1967ProxyLeftUninitialized(address(new HarborPauser_v1())));
        address attacker = makeAddr("attacker");

        vm.startPrank(attacker);
        vm.expectRevert(IHarborFixedOwnable.Unauthorized.selector);
        HarborPauser_v1(proxy).upgradeToAndCall(impl2, "");
        vm.stopPrank();
    }

    /// The pauser answers its owner and its interfaces through the proxy: its fallback does not take them.
    function test_supportsInterface() public {
        address proxy = address(new ERC1967ProxyLeftUninitialized(address(new HarborPauser_v1())));

        // owner() works through pauser (not caught by fallback)
        assertEq(HarborPauser_v1(proxy).owner(), HARBOR_MULTISIG);

        // supportsInterface works through pauser
        assertTrue(IERC165(proxy).supportsInterface(type(IERC5313).interfaceId));
        assertTrue(IERC165(proxy).supportsInterface(type(IERC165).interfaceId));
        assertTrue(IERC165(proxy).supportsInterface(type(IHarborFixedOwnable).interfaceId));
        assertFalse(IERC165(proxy).supportsInterface(0xdeadbeef));
    }
}
