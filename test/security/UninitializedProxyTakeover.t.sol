// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {MockHarborOwnable, MockUpgradeableOwnable} from "@bao-test/deployment/FactoryDeployer.t.sol";
import {DeployRunSecurityTest, DeployRunThroughFactory} from "@bao-test/security/DeployRunSecurityTest.sol";
import {FrontRunningFactory, IFrontRunner} from "@bao-test/security/attackers/FrontRunningFactory.sol";
import {ProxyInTheMiddle} from "@bao-test/security/attackers/ProxyInTheMiddle.sol";
import {BaoERC1967Proxy} from "@bao/BaoERC1967Proxy.sol";
import {HarborOwnable} from "@bao/HarborOwnable.sol";
import {HarborPauser_v1} from "@bao/HarborPauser_v1.sol";
import {BaoCheckOwner} from "@bao/internal/BaoCheckOwner.sol";
import {IHarborOwnable} from "@bao/interfaces/IHarborOwnable.sol";
import {DeploymentTypes} from "@bao-script/deployment/DeploymentTypes.sol";
import {FactoryDeployer} from "@bao-script/deployment/FactoryDeployer.sol";
import {UUPSProxyDeployStub} from "@bao-script/deployment/UUPSProxyDeployStub.sol";
import {Initializable} from "@openzeppelin/contracts-upgradeable/proxy/utils/Initializable.sol";
import {UUPSUpgradeable} from "@openzeppelin/contracts-upgradeable/proxy/utils/UUPSUpgradeable.sol";

/// @notice The storage slots that guard an initialization, read from the contracts that define them.
contract InitializationMarksAtTheirSource is Initializable, BaoCheckOwner {
    function initializable() external pure returns (bytes32) {
        return _initializableStorageSlot();
    }

    function ownerInitialized() external pure returns (bytes32) {
        return _INITIALIZED_SLOT;
    }
}

/// @notice An upgradeable contract whose initializer is guarded by the ownership mixin's own once-only check alone:
///         it has no OpenZeppelin `Initializable`.
contract OwnerInitializedByTheMixinAlone is UUPSUpgradeable, HarborOwnable {
    function initialize(address deployerOwner_, address pendingOwner_) external {
        _initializeOwner(deployerOwner_, pendingOwner_);
    }

    function _authorizeUpgrade(address) internal override onlyOwner {}
}

/// @title A proxy taken over before its deployer initializes it
/// @notice THE ISSUE. An upgradeable proxy that is deployed in one transaction and initialized in a later one can be
///         initialized by anyone in between. The first caller becomes its owner. In the attacks found on 2025-07-08,
///         which Dedaub published on 2025-07-15 under the name CPIMP ("Clandestine Proxy In the Middle of Proxy"),
///         the first caller then upgraded the proxy to a contract of its own, which passes every call on to the
///         intended implementation. The deployer's initialization still went through, and the protocol ran as
///         intended until the attacker used its contract. Block explorers showed the intended implementation.
///         https://dedaub.com/blog/the-cpimp-attack-an-insanely-far-reaching-vulnerability-successfully-mitigated/
///
///         THE DEFENSE. No transaction leaves a proxy on an implementation whose initializer anyone can call.
///         - `_deployProxyAndRecord` passes the initialization to the proxy's constructor, so the proxy is
///           initialized in the transaction that deploys it.
///         - `_deployProxyViaStubAndRecord` takes two transactions. Between them the proxy runs
///           `UUPSProxyDeployStub`, which has no initializer and upgrades for its owner alone. The second
///           transaction installs the implementation and initializes it in one call.
///         - Both paths then read what they deployed. An initializer is guarded by a storage slot that it sets:
///           OpenZeppelin's `Initializable` has one, and bao-base's ownership mixins have one. Where the
///           implementation's code holds such a slot, the proxy's storage holds a value there, or the run stops
///           with `ProxyNotInitialized`. A run is simulated before it sends anything, so a run that stops has
///           sent nothing.
///         - Empty initialization data is accepted for a contract whose code holds neither slot, such as one on
///           `HarborFixedOwnable`.
///         A deployed proxy is checked by its ERC-1967 implementation slot, never by what an explorer shows.
///
///         THE TESTS. The first three carry out the attack on a proxy deployed with no initialization. They are the
///         control: the front-runner that fails against bao-base's deploy paths succeeds there. The next two run
///         bao-base's deploy paths with that front-runner acting after every factory deployment. The last five
///         give a run a deployment that would leave a proxy uninitialized, and two that leave nothing open.
contract UninitializedProxyTakeoverTest is DeployRunSecurityTest, IFrontRunner {
    address private frontRunner = makeAddr("frontRunner");
    ProxyInTheMiddle private proxyInTheMiddle;
    InitializationMarksAtTheirSource private marks;

    /// @dev The initializer call that makes the front-runner the owner, and the slots that call writes.
    bytes private takeOwnership;
    bytes32[] private initializationMarks;

    /// @dev How often the front-runner struck, and what its last strike met.
    uint256 private strikes;
    bool private initializeSucceeded;
    bytes private initializeAnswer;
    bool private installSucceeded;
    bytes private installAnswer;

    function setUp() public {
        proxyInTheMiddle = new ProxyInTheMiddle(frontRunner);
        marks = new InitializationMarksAtTheirSource();
    }

    /// @dev The front-runner's transaction: the initialization that makes it the owner, then the upgrade that puts
    ///      `proxyInTheMiddle` between the proxy and its implementation. It reads the implementation from the
    ///      proxy's storage, as any account can.
    function strike(address deployed) public {
        bytes memory install = abi.encodeCall(
            UUPSUpgradeable.upgradeToAndCall,
            (
                address(proxyInTheMiddle),
                abi.encodeCall(ProxyInTheMiddle.install, (_implementationOf(deployed), initializationMarks))
            )
        );
        vm.startPrank(frontRunner);
        (initializeSucceeded, initializeAnswer) = deployed.call(takeOwnership);
        (installSucceeded, installAnswer) = deployed.call(install);
        vm.stopPrank();
        ++strikes;
    }

    /// @dev Prepares the front-runner against `implementation`. `takeOwnership_` is the initializer call that makes
    ///      it the owner. The slots that call writes are found by a dry run on a proxy of the front-runner's own.
    function _aimAt(address implementation, bytes memory takeOwnership_) private {
        takeOwnership = takeOwnership_;
        address scratch = address(new BaoERC1967Proxy(implementation, ""));
        vm.record();
        vm.startPrank(frontRunner);
        (bool succeeded, ) = scratch.call(takeOwnership_);
        vm.stopPrank();
        (, bytes32[] memory written) = vm.accesses(scratch);
        vm.stopRecord();
        assertTrue(succeeded, "the dry run of the initializer");
        initializationMarks = written;
    }

    // ───────── The attack, on a proxy that is deployed before it is initialized ─────────

    /// @dev A proxy deployed with no initialization, by a deployer that initializes it in a later transaction. The
    ///      front-runner's transaction lands between the two.
    function _deployThenStrikeThenInitialize() private returns (address proxy, address implementation) {
        implementation = address(new MockHarborOwnable());
        _aimAt(implementation, abi.encodeCall(MockHarborOwnable.initialize, (frontRunner, frontRunner, 0)));
        proxy = address(new BaoERC1967Proxy(implementation, ""));
        strike(proxy);
        MockHarborOwnable(proxy).initialize(address(this), finalOwner, 123);
    }

    /// The first caller of an uninitialized proxy's initializer puts its own contract between the proxy and the
    /// implementation. The deployer's later initialization still goes through, and the proxy reads as intended.
    function test_proxyInitializedInALaterTransaction_isTakenOverByTheFirstCaller() public {
        (address proxy, address implementation) = _deployThenStrikeThenInitialize();

        assertEq(_implementationOf(proxy), address(proxyInTheMiddle), "the proxy runs the front-runner's contract");
        assertEq(ProxyInTheMiddle(proxy).legitimate(), implementation, "which passes calls on as intended");
        assertEq(MockHarborOwnable(proxy).value(), 123, "the deployer's initialization went through");
        assertEq(MockHarborOwnable(proxy).owner(), address(this), "and the proxy reads as the deployer's");
    }

    /// The owner's upgrade does not remove the front-runner's contract: it stays in the proxy's implementation
    /// slot, and passes calls on to the new implementation.
    function test_takenOverProxy_theOwnersUpgradeLeavesTheFrontRunnersContractInPlace() public {
        (address proxy, ) = _deployThenStrikeThenInitialize();
        address upgraded = address(new MockHarborOwnable());

        UUPSUpgradeable(proxy).upgradeToAndCall(upgraded, "");

        assertEq(_implementationOf(proxy), address(proxyInTheMiddle), "still the front-runner's contract");
        assertEq(ProxyInTheMiddle(proxy).legitimate(), upgraded, "passing calls on to the new implementation");
    }

    /// The front-runner writes the storage of the proxy it took over.
    function test_takenOverProxy_theFrontRunnerWritesItsStorage() public {
        (address proxy, ) = _deployThenStrikeThenInitialize();

        // `value` is the mock's one declared variable, so it is at slot 0
        vm.startPrank(frontRunner);
        ProxyInTheMiddle(proxy).writeStorage(bytes32(0), bytes32(uint256(666)));
        vm.stopPrank();

        assertEq(MockHarborOwnable(proxy).value(), 666, "the value the front-runner wrote");
    }

    // ───────── bao-base's deploy paths, with the front-runner acting after every factory deployment ─────────

    /// @dev A deploy run whose factory deployments the front-runner follows.
    function _deployRunTheFrontRunnerFollows(
        string memory saltPrefix
    ) private returns (DeployRunThroughFactory run, DeploymentTypes.State memory state) {
        address followedFactory = address(new FrontRunningFactory(_ensureBaoFactory(), address(this)));
        return _deployRunThrough(followedFactory, saltPrefix);
    }

    /// The direct path initializes the proxy in the transaction that deploys it. A front-runner that acts right
    /// after the deployment is refused the initialization and the upgrade, and the proxy runs the intended
    /// implementation.
    function test_directDeploy_theFrontRunnerFindsTheProxyInitialized() public {
        (DeployRunThroughFactory run, DeploymentTypes.State memory state) = _deployRunTheFrontRunnerFollows(
            "front_run_direct"
        );
        address implementation = address(new MockHarborOwnable());
        _aimAt(implementation, abi.encodeCall(MockHarborOwnable.initialize, (frontRunner, frontRunner, 0)));

        address proxy = run.deployProxyAndRecord(
            state,
            "victim",
            implementation,
            abi.encodeCall(MockHarborOwnable.initialize, (address(run), finalOwner, 123))
        );

        assertEq(strikes, 1, "the front-runner acted once, after the proxy's deployment");
        assertFalse(initializeSucceeded, "its initialization is refused");
        assertEq(
            initializeAnswer,
            abi.encodeWithSelector(Initializable.InvalidInitialization.selector),
            "as a second initialization"
        );
        assertFalse(installSucceeded, "its upgrade is refused");
        assertEq(installAnswer, abi.encodeWithSelector(IHarborOwnable.Unauthorized.selector), "as not the owner's");
        assertEq(_implementationOf(proxy), implementation, "the proxy runs the intended implementation");
    }

    /// The path through the stub leaves the proxy, between its two transactions, on a stub that has no initializer
    /// and upgrades for its owner alone. A front-runner that acts between them is refused both, and the proxy
    /// runs the intended implementation.
    function test_deployViaStub_theFrontRunnerFindsAStubOnlyItsOwnerUpgrades() public {
        (DeployRunThroughFactory run, DeploymentTypes.State memory state) = _deployRunTheFrontRunnerFollows(
            "front_run_stub"
        );
        address implementation = address(new MockUpgradeableOwnable());
        _aimAt(implementation, abi.encodeCall(MockUpgradeableOwnable.initialize, (frontRunner, 0)));

        address proxy = run.deployProxyViaStubAndRecord(
            state,
            "victim",
            implementation,
            abi.encodeCall(MockUpgradeableOwnable.initialize, (finalOwner, 123))
        );

        assertEq(strikes, 1, "the front-runner acted once, between the run's two transactions");
        assertFalse(initializeSucceeded, "its initialization is refused");
        assertEq(initializeAnswer.length, 0, "the stub has no initializer to answer it");
        assertFalse(installSucceeded, "its upgrade is refused");
        assertEq(installAnswer, abi.encodeWithSelector(UUPSProxyDeployStub.NotOwner.selector), "as not the stub's owner's");
        assertEq(_implementationOf(proxy), implementation, "the proxy runs the intended implementation");
    }

    // ───────── A run given a deployment that would leave a proxy uninitialized ─────────

    /// The direct path refuses to deploy, with no initialization data, an implementation that has an initializer.
    /// The proxy would be the one the first three tests take over.
    function test_directDeploy_ofAnImplementationWithAnInitializerAndNoInitData_isRefused() public {
        (DeployRunThroughFactory run, DeploymentTypes.State memory state) = _deployRunThrough(
            _ensureBaoFactory(),
            "open_direct"
        );
        address implementation = address(new MockHarborOwnable());
        address proxy = _predictedProxy("open_direct", "victim");
        bytes32 mark = marks.initializable();

        vm.expectRevert(
            abi.encodeWithSelector(FactoryDeployer.ProxyNotInitialized.selector, proxy, implementation, mark)
        );
        run.deployProxyAndRecord(state, "victim", implementation, "");
    }

    /// The path through the stub refuses the same: an upgrade to the implementation with no initialization call
    /// would leave the proxy to its first caller.
    function test_deployViaStub_ofAnImplementationWithAnInitializerAndNoInitData_isRefused() public {
        (DeployRunThroughFactory run, DeploymentTypes.State memory state) = _deployRunThrough(
            _ensureBaoFactory(),
            "open_stub"
        );
        address implementation = address(new MockUpgradeableOwnable());
        address proxy = _predictedProxy("open_stub", "victim");
        bytes32 mark = marks.initializable();

        vm.expectRevert(
            abi.encodeWithSelector(FactoryDeployer.ProxyNotInitialized.selector, proxy, implementation, mark)
        );
        run.deployProxyViaStubAndRecord(state, "victim", implementation, "");
    }

    /// An initializer guarded by the ownership mixin's own once-only check, with no OpenZeppelin `Initializable`,
    /// is refused too: the run names the owner slot the proxy holds nothing in.
    function test_directDeploy_ofAnOwnerInitializedByTheMixinAloneAndNoInitData_isRefused() public {
        (DeployRunThroughFactory run, DeploymentTypes.State memory state) = _deployRunThrough(
            _ensureBaoFactory(),
            "open_owner"
        );
        address implementation = address(new OwnerInitializedByTheMixinAlone());
        address proxy = _predictedProxy("open_owner", "victim");
        bytes32 mark = marks.ownerInitialized();

        vm.expectRevert(
            abi.encodeWithSelector(FactoryDeployer.ProxyNotInitialized.selector, proxy, implementation, mark)
        );
        run.deployProxyAndRecord(state, "victim", implementation, "");
    }

    /// The same contract deployed with its initialization is accepted: its owner slot is set, and its code holds
    /// no OpenZeppelin `Initializable` to ask for.
    function test_directDeploy_ofAnOwnerInitializedByTheMixinAlone_isAcceptedWithItsInitialization() public {
        (DeployRunThroughFactory run, DeploymentTypes.State memory state) = _deployRunThrough(
            _ensureBaoFactory(),
            "initialized_owner"
        );
        address implementation = address(new OwnerInitializedByTheMixinAlone());

        address proxy = run.deployProxyAndRecord(
            state,
            "ownable",
            implementation,
            abi.encodeCall(OwnerInitializedByTheMixinAlone.initialize, (address(run), finalOwner))
        );

        assertEq(IHarborOwnable(proxy).owner(), address(run), "the run owns the proxy it deployed");
    }

    /// A contract with nothing to initialize is deployed with no initialization data: its code holds neither slot.
    function test_directDeploy_ofAContractWithNothingToInitialize_isAccepted() public {
        (DeployRunThroughFactory run, DeploymentTypes.State memory state) = _deployRunThrough(
            _ensureBaoFactory(),
            "nothing_to_initialize"
        );
        address implementation = address(new HarborPauser_v1());

        address proxy = run.deployProxyAndRecord(state, "pauser", implementation, "");

        assertEq(_implementationOf(proxy), implementation, "the proxy runs the pauser");
    }
}
