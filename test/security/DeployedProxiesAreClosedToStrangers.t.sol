// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {MockHarborOwnable} from "@bao-test/deployment/FactoryDeployer.t.sol";
import {DeployedProxiesAreClosedToStrangers} from "@bao-test/security/DeployedProxiesAreClosedToStrangers.sol";
import {DeployRunSecurityTest, DeployRunThroughFactory} from "@bao-test/security/DeployRunSecurityTest.sol";
import {InitializerThatRunsAgain} from "@bao-test/security/SecondInitialization.t.sol";
import {OwnerInitializedByTheMixinAlone} from "@bao-test/security/UninitializedProxyTakeover.t.sol";
import {ForwardingStranger} from "@bao-test/security/attackers/ForwardingStranger.sol";
import {HarborOwnable} from "@bao/HarborOwnable.sol";
import {DeploymentTypes} from "@bao-script/deployment/DeploymentTypes.sol";
import {UUPSUpgradeable} from "@openzeppelin/contracts-upgradeable/proxy/utils/UUPSUpgradeable.sol";
import {ERC1967Proxy} from "@openzeppelin/contracts/proxy/ERC1967/ERC1967Proxy.sol";
import {Vm} from "forge-std/Vm.sol";

/// @notice An upgradeable contract whose initializer is guarded, and which has one function that lacks its access
///         check: it makes its caller the owner. A deploy run accepts it, because its initializer is guarded.
contract OwnershipTakenByAnyCaller is UUPSUpgradeable, HarborOwnable {
    function initialize(address deployerOwner_, address pendingOwner_) external {
        _initializeOwner(deployerOwner_, pendingOwner_);
    }

    /// @dev Lacks `onlyOwner`.
    function takeOwnership() external {
        // solhint-disable-next-line no-inline-assembly
        assembly ("memory-safe") {
            sstore(_PENDING_SLOT, 0)
            sstore(_INITIALIZED_SLOT, caller())
        }
    }

    function _authorizeUpgrade(address) internal override onlyOwner {}
}

/// @title The proxies a deploy leaves are closed to strangers: bao-base's instance, and the controls
/// @notice THE ISSUE and THE DEFENSE are on `DeployedProxiesAreClosedToStrangers`, with the tests every instance
///         inherits: the replay and the campaign.
///
///         THE TESTS here. The deploy is a run that deploys two proxies, one for each guard a run reads:
///         OpenZeppelin's `initializer`, and the ownership mixin's once-only check. The inherited tests run over
///         them. The four tests in this file are the controls. Each shows that an inherited test fails on the
///         unprotected form: the replay on an initializer with no guard, the campaign's two checks on a function
///         with no access check, the campaign's own check on a stranger it cannot call through, and the record on
///         a deploy with no proxy.
contract DeployedProxiesAreClosedToStrangersTest is DeployRunSecurityTest, DeployedProxiesAreClosedToStrangers {
    function setUp() public {
        (DeployRunThroughFactory run, DeploymentTypes.State memory state) = _deployRunThrough(
            _ensureBaoFactory(),
            "closed_to_strangers"
        );
        address guardedByOpenZeppelin = address(new MockHarborOwnable());
        address guardedByTheMixin = address(new OwnerInitializedByTheMixinAlone());

        vm.startStateDiffRecording();
        run.deployProxyAndRecord(
            state,
            "guardedByOpenZeppelin",
            guardedByOpenZeppelin,
            abi.encodeCall(MockHarborOwnable.initialize, (address(run), finalOwner, 123))
        );
        run.deployProxyAndRecord(
            state,
            "guardedByTheMixin",
            guardedByTheMixin,
            abi.encodeCall(OwnerInitializedByTheMixinAlone.initialize, (address(run), finalOwner))
        );
        _watchTheProxiesDeployedIn(vm.stopAndReturnStateDiff());
    }

    /// @dev `_watchTheProxiesDeployedIn` as a call of its own, so that a test can expect its revert.
    function watchTheProxiesDeployedIn(Vm.AccountAccess[] memory accesses) external {
        _watchTheProxiesDeployedIn(accesses);
    }

    // ───────── The record of the deploy ─────────

    /// The run deployed two proxies, and both are watched, each with the implementation and the owner the run gave it.
    function test_theRunsTwoProxies_areWatched() public {
        assertEq(_deployedProxies.length, 2, "both proxies of the run are watched");
        assertEq(
            _deployedProxies[0].proxy,
            _predictedProxy("closed_to_strangers", "guardedByOpenZeppelin"),
            "the first is the proxy guarded by OpenZeppelin's modifier"
        );
        assertEq(
            _deployedProxies[1].proxy,
            _predictedProxy("closed_to_strangers", "guardedByTheMixin"),
            "the second is the proxy guarded by the ownership mixin"
        );
        assertEq(
            _deployedProxies[0].implementation,
            _implementationOf(_deployedProxies[0].proxy),
            "the first proxy's implementation is read from its creation code"
        );
        assertEq(
            _deployedProxies[1].implementation,
            _implementationOf(_deployedProxies[1].proxy),
            "the second proxy's implementation is read from its creation code"
        );
    }

    /// A record with no proxy in it is refused, so an instance that records nothing does not pass.
    function test_aDeployWithNoProxy_isRefused() public {
        vm.startStateDiffRecording();
        new MockHarborOwnable();
        Vm.AccountAccess[] memory accesses = vm.stopAndReturnStateDiff();

        vm.expectRevert(NoProxyDeployed.selector);
        this.watchTheProxiesDeployedIn(accesses);
    }

    // ───────── The replay's control ─────────

    /// The replay is answered by a proxy whose initializer has no guard: the initializer runs a second time, for a
    /// stranger.
    function test_theReplay_isAnsweredByAProxyWhoseInitializerRunsAgain() public {
        bytes memory initialization = abi.encodeCall(InitializerThatRunsAgain.initialize, (address(this)));
        address proxy = address(new ERC1967Proxy(address(new InitializerThatRunsAgain()), initialization));

        (bool answered, ) = _replayInitialization(proxy, initialization);

        assertTrue(answered, "the initializer ran a second time, for a stranger");
    }

    // ───────── The campaign's controls ─────────

    /// A deploy run accepts a contract whose initializer is guarded and which has a function with no access check.
    /// The calls a campaign sends through the proxy's stranger take the proxy: that function, then an upgrade. Both
    /// of the campaign's checks then fail.
    function test_aStrangerMadeOwnerByAFunctionWithNoAccessCheck_failsBothChecks() public {
        (DeployRunThroughFactory run, DeploymentTypes.State memory state) = _deployRunThrough(
            _ensureBaoFactory(),
            "no_access_check"
        );
        address implementation = address(new OwnershipTakenByAnyCaller());
        address strangersContract = address(new OwnershipTakenByAnyCaller());
        vm.startStateDiffRecording();
        address proxy = run.deployProxyAndRecord(
            state,
            "victim",
            implementation,
            abi.encodeCall(OwnershipTakenByAnyCaller.initialize, (address(run), finalOwner))
        );
        _watchTheProxiesDeployedIn(vm.stopAndReturnStateDiff());
        DeployedProxy memory deployed = _deployedProxies[_deployedProxies.length - 1];
        assertEq(deployed.proxy, proxy, "the run deployed the contract, and it is watched");

        OwnershipTakenByAnyCaller(deployed.stranger).takeOwnership();
        UUPSUpgradeable(deployed.stranger).upgradeToAndCall(strangersContract, "");

        vm.expectRevert(abi.encodeWithSelector(ProxyOwnerChanged.selector, proxy, address(run), deployed.stranger));
        this.invariant_noStrangersCallChangesAProxysOwner();
        vm.expectRevert(
            abi.encodeWithSelector(ProxyImplementationChanged.selector, proxy, implementation, strangersContract)
        );
        this.invariant_noStrangersCallChangesAProxysImplementation();
    }

    /// A stranger called through its own function fails the campaign's own check: forge calls that function only
    /// when it lacks the interface of the proxy's implementation.
    function test_aStrangerCalledThroughItsOwnFunction_failsTheCampaignsCheck() public {
        DeployedProxy memory deployed = _deployedProxies[0];

        ForwardingStranger(deployed.stranger).calledWithNoInterface();

        vm.expectRevert(
            abi.encodeWithSelector(
                StrangerCalledWithoutItsProxysInterface.selector,
                deployed.proxy,
                deployed.stranger
            )
        );
        this.invariant_theCampaignCallsEachProxyThroughItsImplementationsFunctions();
    }
}
