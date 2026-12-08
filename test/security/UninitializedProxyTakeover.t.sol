// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {BaoTest} from "@bao-test/BaoTest.sol";
import {
    MockHarborOwnable,
    MockUpgradeableOwnable,
    TestableFactoryDeployer
} from "@bao-test/deployment/FactoryDeployer.t.sol";
import {FrontRunningFactory, IFrontRunner} from "@bao-test/security/attackers/FrontRunningFactory.sol";
import {ProxyInTheMiddle} from "@bao-test/security/attackers/ProxyInTheMiddle.sol";
import {BaoERC1967Proxy} from "@bao/BaoERC1967Proxy.sol";
import {IHarborOwnable} from "@bao/interfaces/IHarborOwnable.sol";
import {DeploymentTypes} from "@bao-script/deployment/DeploymentTypes.sol";
import {UUPSProxyDeployStub} from "@bao-script/deployment/UUPSProxyDeployStub.sol";
import {IBaoFactory} from "@bao-factory/IBaoFactory.sol";
import {ERC1967Utils} from "@openzeppelin/contracts/proxy/ERC1967/ERC1967Utils.sol";
import {Initializable} from "@openzeppelin/contracts-upgradeable/proxy/utils/Initializable.sol";
import {UUPSUpgradeable} from "@openzeppelin/contracts-upgradeable/proxy/utils/UUPSUpgradeable.sol";

/// @notice A deploy run that a front-runner follows: its factory is the `FrontRunningFactory` it is given.
contract FrontRunFactoryDeployer is TestableFactoryDeployer {
    address private immutable _FOLLOWED_FACTORY;

    constructor(
        address treasury_,
        address owner_,
        address followedFactory
    ) TestableFactoryDeployer(treasury_, owner_) {
        _FOLLOWED_FACTORY = followedFactory;
    }

    function baoFactory() public view override returns (address) {
        return _FOLLOWED_FACTORY;
    }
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
///           initialized in the transaction that deploys it. Empty initialization data is for a contract with
///           nothing to initialize, such as one on `HarborFixedOwnable`.
///         - `_deployProxyViaStubAndRecord` takes two transactions. Between them the proxy runs
///           `UUPSProxyDeployStub`, which has no initializer and upgrades for its owner alone. The second
///           transaction installs the implementation and initializes it in one call.
///         A deployed proxy is checked by its ERC-1967 implementation slot, never by what an explorer shows.
///
///         THE TESTS. The first three carry out the attack on a proxy deployed with no initialization. They are the
///         control: the front-runner that fails against bao-base's deploy paths succeeds there. The last two run
///         bao-base's deploy paths with that front-runner acting after every factory deployment.
contract UninitializedProxyTakeoverTest is BaoTest, IFrontRunner {
    address private frontRunner = makeAddr("frontRunner");
    address private finalOwner = makeAddr("finalOwner");
    ProxyInTheMiddle private proxyInTheMiddle;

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

    /// @dev What the proxy's ERC-1967 implementation slot holds.
    function _implementationOf(address proxy) private view returns (address) {
        return address(uint160(uint256(vm.load(proxy, ERC1967Utils.IMPLEMENTATION_SLOT))));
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

    /// @dev A deploy run whose factory deployments the front-runner follows. The real factory lists the run as an
    ///      operator, which the run checks, and the `FrontRunningFactory`, which sends the deployments.
    function _deployRunTheFrontRunnerFollows(
        string memory saltPrefix
    ) private returns (FrontRunFactoryDeployer run, DeploymentTypes.State memory state) {
        address factory = _ensureBaoFactory();
        address followedFactory = address(new FrontRunningFactory(factory, address(this)));
        run = new FrontRunFactoryDeployer(makeAddr("treasury"), finalOwner, followedFactory);
        vm.startPrank(IBaoFactory(factory).owner());
        IBaoFactory(factory).setOperator(address(run), 365 days);
        IBaoFactory(factory).setOperator(followedFactory, 365 days);
        vm.stopPrank();
        run.setSaltPrefix(saltPrefix);
        state.network = "test";
        state.saltPrefix = saltPrefix;
        state.baoFactory = followedFactory;
    }

    /// The direct path initializes the proxy in the transaction that deploys it. A front-runner that acts right
    /// after the deployment is refused the initialization and the upgrade, and the proxy runs the intended
    /// implementation.
    function test_directDeploy_theFrontRunnerFindsTheProxyInitialized() public {
        (FrontRunFactoryDeployer run, DeploymentTypes.State memory state) = _deployRunTheFrontRunnerFollows(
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
        (FrontRunFactoryDeployer run, DeploymentTypes.State memory state) = _deployRunTheFrontRunnerFollows(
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
}
