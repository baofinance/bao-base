// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {MockHarborOwnable} from "@bao-test/deployment/FactoryDeployer.t.sol";
import {MockImplementationOZOwnable} from "@bao-test/mocks/MockImplementationOZOwnable.sol";
import {MockOneOffInitializer} from "@bao-test/mocks/MockOneOffInitializer.sol";
import {
    DeployedProxiesAreClosedToStrangers,
    ProxiesRefuseStrangers
} from "@bao-test/security/DeployedProxiesAreClosedToStrangers.sol";
import {DeployRunSecurityTest, DeployRunThroughFactory} from "@bao-test/security/DeployRunSecurityTest.sol";
import {InitializerThatRunsAgain} from "@bao-test/security/SecondInitialization.t.sol";
import {OwnerInitializedByTheMixinAlone} from "@bao-test/security/UninitializedProxyTakeover.t.sol";
import {ForwardingStranger} from "@bao-test/security/attackers/ForwardingStranger.sol";
import {HarborOwnable} from "@bao/HarborOwnable.sol";
import {IHarborOwnable} from "@bao/interfaces/IHarborOwnable.sol";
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

/// @notice An upgradeable contract whose initializer is guarded, and which anyone can upgrade. A deploy run accepts
///         it, because its initializer is guarded.
contract UpgradedByAnyCaller is UUPSUpgradeable, HarborOwnable {
    function initialize(address deployerOwner_, address pendingOwner_) external {
        _initializeOwner(deployerOwner_, pendingOwner_);
    }

    /// @dev Lacks `onlyOwner`.
    function _authorizeUpgrade(address) internal override {}
}

/// @notice An upgradeable contract that has no initializer. Its proxy is created on a one-off contract, whose
///         initializer writes the proxy's owner and upgrades the proxy to this one.
contract StartedByAOneOff is UUPSUpgradeable, HarborOwnable {
    function _authorizeUpgrade(address) internal override onlyOwner {}
}

/// @title The proxies a deploy leaves are closed to strangers: bao-base's instance, and the controls
/// @notice THE ISSUE and THE DEFENSE are on `ProxiesRefuseStrangers`, with the tests every instance inherits: the
///         replay, the upgrade and the campaign.
///
///         THE TESTS here. The deploy is a run that deploys three proxies: one for each guard a run reads,
///         OpenZeppelin's `initializer` and the ownership mixin's once-only check, and one that its initialization
///         upgrades to an implementation with no initializer. The inherited tests run over them. The first test shows
///         that the three proxies are watched. The others are the controls. Each shows that an inherited test fails on
///         the unprotected form: the replay on an initializer with no guard, and on an initializer where there should
///         be none, the upgrade on an implementation that anyone can upgrade, the campaign's two checks on a function
///         with no access check, the campaign's own check on a stranger it cannot call through, and the record on a
///         deploy with no proxy.
contract DeployedProxiesAreClosedToStrangersTest is DeployRunSecurityTest, DeployedProxiesAreClosedToStrangers {
    address private guardedByOpenZeppelin;
    address private guardedByTheMixin;
    address private withNoInitializer;

    function setUp() public {
        (DeployRunThroughFactory run, DeploymentTypes.State memory state) = _deployRunThrough(
            _ensureBaoFactory(),
            "closed_to_strangers"
        );
        guardedByOpenZeppelin = address(new MockHarborOwnable());
        guardedByTheMixin = address(new OwnerInitializedByTheMixinAlone());
        withNoInitializer = address(new StartedByAOneOff());
        address oneOff = address(new MockOneOffInitializer(withNoInitializer));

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
        run.deployProxyAndRecord(
            state,
            "withNoInitializer",
            oneOff,
            abi.encodeCall(MockOneOffInitializer.initialize, (address(run), finalOwner))
        );
        _watchTheProxiesDeployedIn(vm.stopAndReturnStateDiff());
    }

    /// @dev `_watchTheProxiesDeployedIn` as a call of its own, so that a test can expect its revert.
    function watchTheProxiesDeployedIn(Vm.AccountAccess[] memory accesses) external {
        _watchTheProxiesDeployedIn(accesses);
    }

    // ───────── The record of the deploy ─────────

    /// The run deployed three proxies, and each is watched, with the implementation it runs.
    function test_theRunsThreeProxies_areWatched() public {
        assertEq(_deployedProxies.length, 3, "the run's three proxies are watched");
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
            _deployedProxies[2].proxy,
            _predictedProxy("closed_to_strangers", "withNoInitializer"),
            "the third is the proxy its initialization upgraded"
        );
        assertEq(
            _campaignTargets[_deployedProxies[0].proxy].implementation,
            guardedByOpenZeppelin,
            "the first proxy's implementation"
        );
        assertEq(
            _campaignTargets[_deployedProxies[1].proxy].implementation,
            guardedByTheMixin,
            "the second proxy's implementation"
        );
        assertEq(
            _campaignTargets[_deployedProxies[2].proxy].implementation,
            withNoInitializer,
            "the third proxy's implementation: the one it runs, not the one-off it was created on"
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

        (bool answered, ) = _callAsAStranger(proxy, initialization);

        assertTrue(answered, "the initializer ran a second time, for a stranger");
    }

    // ───────── The upgrade's control ─────────

    /// A deploy run accepts a contract whose initializer is guarded and which anyone can upgrade. The stranger's
    /// upgrade goes through, and the proxy runs the stranger's contract.
    function test_aStrangersUpgrade_goesThroughOnAProxyThatAnyoneCanUpgrade() public {
        (DeployRunThroughFactory run, DeploymentTypes.State memory state) = _deployRunThrough(
            _ensureBaoFactory(),
            "upgraded_by_any_caller"
        );
        address proxy = run.deployProxyAndRecord(
            state,
            "victim",
            address(new UpgradedByAnyCaller()),
            abi.encodeCall(UpgradedByAnyCaller.initialize, (address(run), finalOwner))
        );
        (address strangersContract, bytes memory upgrade) = _upgradeToTheStrangersContract();

        (bool answered, ) = _callAsAStranger(proxy, upgrade);

        assertTrue(answered, "the stranger's upgrade went through");
        assertEq(_implementationOf(proxy), strangersContract, "the proxy runs the stranger's contract");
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
        assertEq(
            _deployedProxies[_deployedProxies.length - 1].proxy,
            proxy,
            "the run deployed the contract, and it is watched"
        );
        address payable stranger = _campaignTargets[proxy].stranger;

        OwnershipTakenByAnyCaller(stranger).takeOwnership();
        UUPSUpgradeable(stranger).upgradeToAndCall(strangersContract, "");

        vm.expectRevert(abi.encodeWithSelector(ProxyOwnerChanged.selector, proxy, address(run), stranger));
        this.invariant_noStrangersCallChangesAProxysOwner();
        vm.expectRevert(
            abi.encodeWithSelector(ProxyImplementationChanged.selector, proxy, implementation, strangersContract)
        );
        this.invariant_noStrangersCallChangesAProxysImplementation();
    }

    /// A stranger called through its own function fails the campaign's own check: forge calls that function only
    /// when it lacks the interface of the proxy's implementation.
    function test_aStrangerCalledThroughItsOwnFunction_failsTheCampaignsCheck() public {
        address proxy = _deployedProxies[0].proxy;
        address payable stranger = _campaignTargets[proxy].stranger;

        ForwardingStranger(stranger).calledWithNoInterface();

        vm.expectRevert(abi.encodeWithSelector(StrangerCalledWithoutItsProxysInterface.selector, proxy, stranger));
        this.invariant_theCampaignCallsEachProxyThroughItsImplementationsFunctions();
    }
}

/// @title Proxies watched at their addresses are closed to strangers: bao-base's instance, and the controls
/// @notice THE ISSUE and THE DEFENSE are on `ProxiesRefuseStrangers`, with the replay and the upgrade, which this
///         instance inherits.
///
///         THE TESTS here. No record of a deploy holds the three proxies. The first runs the implementation it was
///         deployed on. The second was upgraded since its deployment. The third runs an implementation that has no
///         initializer. The inherited tests run over them. The tests in this file are controls: an upgrade that opens
///         a proxy, a proxy watched as one with no initializer whose implementation has one, and an instance that
///         watches no proxy.
contract ProxiesWatchedAtTheirAddressesTest is ProxiesRefuseStrangers {
    address private owner = makeAddr("owner");

    function setUp() public {
        bytes memory deployment = abi.encodeCall(MockHarborOwnable.initialize, (address(this), owner, 123));
        address implementation = address(new MockHarborOwnable());
        address asDeployed = address(new ERC1967Proxy(implementation, deployment));
        address upgraded = address(new ERC1967Proxy(implementation, deployment));
        UUPSUpgradeable(upgraded).upgradeToAndCall(address(new OwnerInitializedByTheMixinAlone()), "");
        address withNoInitializer = address(
            new ERC1967Proxy(
                address(new MockOneOffInitializer(address(new StartedByAOneOff()))),
                abi.encodeCall(MockOneOffInitializer.initialize, (address(this), owner))
            )
        );

        _watchTheProxy(asDeployed, deployment);
        _watchTheProxy(upgraded, abi.encodeCall(OwnerInitializedByTheMixinAlone.initialize, (address(this), owner)));
        _watchTheProxy(withNoInitializer, "");
    }

    /// A proxy watched as one whose implementation has no initializer fails the replay where the implementation has
    /// one, so an instance that leaves an initializer out does not pass. The error names it.
    function test_aProxyWatchedWithNoInitializer_whoseImplementationHasOne_failsTheReplay() public {
        address implementation = address(new MockHarborOwnable());
        address proxy = address(
            new ERC1967Proxy(implementation, abi.encodeCall(MockHarborOwnable.initialize, (address(this), owner, 123)))
        );
        _watchTheProxy(proxy, "");

        vm.expectRevert(
            abi.encodeWithSelector(
                InitializerFound.selector,
                proxy,
                implementation,
                "initialize(address,address,uint256)"
            )
        );
        this.test_everyDeployedProxy_refusesItsInitializationFromAStranger();
    }

    /// An upgrade opens a proxy that was closed. OpenZeppelin's guard alone holds the first implementation's
    /// initializer, and the ownership mixin's alone holds the second's. The proxy refuses the stranger before the
    /// upgrade. After it, the mixin's slot is empty, and the stranger's initialization makes the stranger the owner.
    function test_anUpgradeToAnotherGuard_opensTheProxyToAStrangersInitialization() public {
        address takeover = makeAddr("the owner the stranger's initialization names");
        address proxy = address(
            new ERC1967Proxy(
                address(new MockImplementationOZOwnable()),
                abi.encodeCall(MockImplementationOZOwnable.initialize, (address(this), 123))
            )
        );
        (bool answeredBefore, ) = _callAsAStranger(
            proxy,
            abi.encodeCall(MockImplementationOZOwnable.initialize, (takeover, 123))
        );
        assertFalse(answeredBefore, "the proxy refuses the stranger before the upgrade");

        UUPSUpgradeable(proxy).upgradeToAndCall(address(new OwnerInitializedByTheMixinAlone()), "");
        (bool answered, ) = _callAsAStranger(
            proxy,
            abi.encodeCall(OwnerInitializedByTheMixinAlone.initialize, (takeover, takeover))
        );

        assertTrue(answered, "the initializer ran after the upgrade, for a stranger");
        assertEq(IHarborOwnable(proxy).owner(), takeover, "the owner is the one the stranger named");
    }

    /// An instance that watches no proxy fails both tests, so it does not pass with nothing tested.
    function test_withNoProxyWatched_bothTestsFail() public {
        delete _deployedProxies;

        vm.expectRevert(NoProxyWatched.selector);
        this.test_everyDeployedProxy_refusesItsInitializationFromAStranger();
        vm.expectRevert(NoProxyWatched.selector);
        this.test_everyDeployedProxy_refusesAStrangersUpgrade();
    }
}
