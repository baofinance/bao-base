// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {MockOneOffInitializer} from "@bao-test/mocks/MockOneOffInitializer.sol";
import {DeployRunSecurityTest, DeployRunThroughFactory} from "@bao-test/security/DeployRunSecurityTest.sol";
import {HarborOwnable} from "@bao/HarborOwnable.sol";
import {IHarborOwnable} from "@bao/interfaces/IHarborOwnable.sol";
import {DeploymentTypes} from "@bao-script/deployment/DeploymentTypes.sol";
import {FactoryDeployer} from "@bao-script/deployment/FactoryDeployer.sol";
import {Initializable} from "@openzeppelin/contracts-upgradeable/proxy/utils/Initializable.sol";
import {UUPSUpgradeable} from "@openzeppelin/contracts-upgradeable/proxy/utils/UUPSUpgradeable.sol";

/// @notice An upgradeable contract whose constructor leaves its initializer open on the implementation contract
///         itself.
contract ImplementationWithItsInitializerLeftOpen is Initializable, UUPSUpgradeable, HarborOwnable {
    function initialize(address deployerOwner_, address pendingOwner_) external initializer {
        _initializeOwner(deployerOwner_, pendingOwner_);
    }

    function _authorizeUpgrade(address) internal override onlyOwner {}
}

/// @title An implementation contract initialized directly
/// @notice THE ISSUE. The implementation behind a proxy is a contract of its own, with its own storage. If its
///         constructor does not close its initializer, anyone can call the initializer on the implementation itself
///         and become its owner. In OpenZeppelin Contracts 4.1.0 to 4.3.1 that owner could then call the upgrade
///         function on the implementation. Its delegatecall ran code of the caller's choice as the implementation,
///         which could break every proxy on it (CVE-2021-41264, OpenZeppelin's post-mortem of September 2021).
///         https://forum.openzeppelin.com/t/uupsupgradeable-vulnerability-post-mortem/15680
///
///         THE DEFENSE. Two layers.
///         - OpenZeppelin's `UUPSUpgradeable` refuses an upgrade that is not called through a proxy (`onlyProxy`,
///           since 4.3.2). A stranger who owns an implementation cannot upgrade it. OpenZeppelin still recommends
///           that no implementation is left open, as a second layer.
///         - An implementation's constructor calls `_disableInitializers()`. A deploy run reads the result for each
///           proxy it deploys, on the implementation the proxy is created on, and on the one its initialization
///           upgrades it to, if any: where the implementation's code has an OpenZeppelin initializer, the
///           implementation's own state reads the disabled version, or the run stops with
///           `ImplementationInitializersNotDisabled`.
///
///         THE TESTS. The first two are the control, on an implementation that leaves its initializer open: a
///         stranger becomes its owner, and is refused an upgrade called on it directly. The last three give a deploy
///         run that implementation: untouched, reached by the proxy's initialization, and after a stranger
///         initialized it.
contract ImplementationInitializedDirectlyTest is DeployRunSecurityTest {
    address private stranger = makeAddr("stranger");

    // ───────── The implementation that leaves its initializer open ─────────

    /// The first caller of an open initializer on the implementation itself becomes the implementation's owner.
    function test_implementationWithItsInitializerLeftOpen_isInitializedByItsFirstCaller() public {
        address implementation = address(new ImplementationWithItsInitializerLeftOpen());

        vm.startPrank(stranger);
        ImplementationWithItsInitializerLeftOpen(implementation).initialize(stranger, stranger);
        vm.stopPrank();

        assertEq(IHarborOwnable(implementation).owner(), stranger, "the stranger owns the implementation");
    }

    /// The stranger who owns the implementation is refused an upgrade called on it directly: an upgrade runs only
    /// through a proxy.
    function test_implementationAStrangerOwns_refusesAnUpgradeCalledOnItDirectly() public {
        address implementation = address(new ImplementationWithItsInitializerLeftOpen());
        address another = address(new ImplementationWithItsInitializerLeftOpen());
        vm.startPrank(stranger);
        ImplementationWithItsInitializerLeftOpen(implementation).initialize(stranger, stranger);

        vm.expectRevert(abi.encodeWithSelector(UUPSUpgradeable.UUPSUnauthorizedCallContext.selector));
        UUPSUpgradeable(implementation).upgradeToAndCall(another, "");
        vm.stopPrank();
    }

    // ───────── A deploy run given that implementation ─────────

    /// A run refuses to put a proxy on an implementation that left its initializer open: it names the
    /// implementation, and the version its state reads, which is 0 for one never initialized.
    function test_deploy_ofAnImplementationWithItsInitializerLeftOpen_isRefused() public {
        (DeployRunThroughFactory run, DeploymentTypes.State memory state) = _deployRunThrough(
            _ensureBaoFactory(),
            "open_implementation"
        );
        address implementation = address(new ImplementationWithItsInitializerLeftOpen());
        bytes memory initData = abi.encodeCall(
            ImplementationWithItsInitializerLeftOpen.initialize,
            (address(run), finalOwner)
        );

        vm.expectRevert(
            abi.encodeWithSelector(FactoryDeployer.ImplementationInitializersNotDisabled.selector, implementation, 0)
        );
        run.deployProxyAndRecord(state, "victim", implementation, initData);
    }

    /// A run refuses a proxy whose initialization upgrades it to an implementation that left its initializer open. The
    /// implementation the proxy is created on has its own closed.
    function test_deploy_upgradedByItsInitializationToAnImplementationLeftOpen_isRefused() public {
        (DeployRunThroughFactory run, DeploymentTypes.State memory state) = _deployRunThrough(
            _ensureBaoFactory(),
            "open_behind_a_one_off"
        );
        address implementation = address(new ImplementationWithItsInitializerLeftOpen());
        address oneOff = address(new MockOneOffInitializer(implementation));
        bytes memory initData = abi.encodeCall(MockOneOffInitializer.initialize, (address(run), finalOwner));

        vm.expectRevert(
            abi.encodeWithSelector(FactoryDeployer.ImplementationInitializersNotDisabled.selector, implementation, 0)
        );
        run.deployProxyAndRecord(state, "victim", oneOff, initData);
    }

    /// A run refuses an implementation that a stranger has initialized: its state reads version 1, not the
    /// disabled one.
    function test_deploy_ofAnImplementationAStrangerInitialized_isRefused() public {
        (DeployRunThroughFactory run, DeploymentTypes.State memory state) = _deployRunThrough(
            _ensureBaoFactory(),
            "taken_implementation"
        );
        address implementation = address(new ImplementationWithItsInitializerLeftOpen());
        vm.startPrank(stranger);
        ImplementationWithItsInitializerLeftOpen(implementation).initialize(stranger, stranger);
        vm.stopPrank();
        bytes memory initData = abi.encodeCall(
            ImplementationWithItsInitializerLeftOpen.initialize,
            (address(run), finalOwner)
        );

        vm.expectRevert(
            abi.encodeWithSelector(FactoryDeployer.ImplementationInitializersNotDisabled.selector, implementation, 1)
        );
        run.deployProxyAndRecord(state, "victim", implementation, initData);
    }
}
