// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {MockHarborOwnable} from "@bao-test/deployment/FactoryDeployer.t.sol";
import {ERC1967ProxyLeftUninitialized} from "@bao-test/mocks/ERC1967ProxyLeftUninitialized.sol";
import {MockOneOffInitializer} from "@bao-test/mocks/MockOneOffInitializer.sol";
import {DeployRunSecurityTest, DeployRunThroughFactory} from "@bao-test/security/DeployRunSecurityTest.sol";
import {FrontRunningFactory, IFrontRunner} from "@bao-test/security/attackers/FrontRunningFactory.sol";
import {ProxyInTheMiddle} from "@bao-test/security/attackers/ProxyInTheMiddle.sol";
import {HarborOwnable} from "@bao/HarborOwnable.sol";
import {BaoCheckOwner} from "@bao/internal/BaoCheckOwner.sol";
import {IHarborOwnable} from "@bao/interfaces/IHarborOwnable.sol";
import {IBaoFactory} from "@bao-factory/IBaoFactory.sol";
import {DeploymentTypes} from "@bao-script/deployment/DeploymentTypes.sol";
import {FactoryDeployer} from "@bao-script/deployment/FactoryDeployer.sol";
import {Initializable} from "@openzeppelin/contracts-upgradeable/proxy/utils/Initializable.sol";
import {UUPSUpgradeable} from "@openzeppelin/contracts-upgradeable/proxy/utils/UUPSUpgradeable.sol";
import {ERC1967Proxy} from "@openzeppelin/contracts/proxy/ERC1967/ERC1967Proxy.sol";
import {CREATE3} from "@solady/utils/CREATE3.sol";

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
///         - A deploy run builds OpenZeppelin's `ERC1967Proxy`. Its constructor takes the initialization, and
///           cannot be built without one (`ERC1967ProxyUninitialized`). So a proxy is initialized in the
///           transaction that deploys it.
///         - The factory reports a construction that reverted as `DeploymentFailed`, with no cause. So the run
///           names the cause itself, before it calls the factory: `ProxyInitializationDataEmpty`.
///         - The run then reads what it deployed. An initializer is guarded by a storage slot that it sets:
///           OpenZeppelin's `Initializable` has one, and bao-base's ownership mixins have one. Where the
///           implementation's code holds such a slot, the proxy's storage holds a value there, or the run stops
///           with `ProxyNotInitialized`. That stops initialization data that calls something other than the
///           initializer. A run is simulated before it sends anything, so a run that stops has sent nothing.
///         A deployed proxy is checked by its ERC-1967 implementation slot, never by what an explorer shows.
///
///         THE TESTS. The first four carry out the attack on a proxy deployed with no initialization: a proxy of
///         the tests' own, which turns off the refusal of OpenZeppelin's constructor. They are the control: the
///         front-runner that fails against a deploy run succeeds there. The fifth is a deploy run with that
///         front-runner acting after its factory deployment. The next four show that a proxy with no
///         initialization cannot be deployed: the run refuses it by name, the run builds OpenZeppelin's proxy,
///         that proxy cannot be built without an initialization, and the factory deploys nothing then. The last
///         three give a run initialization data that calls no initializer, and a contract with its
///         initialization.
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
        address scratch = address(new ERC1967ProxyLeftUninitialized(implementation));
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
        proxy = address(new ERC1967ProxyLeftUninitialized(implementation));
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

    /// A proxy left uninitialized on a one-off contract, whose initializer upgrades the proxy as it writes its owner,
    /// is taken over the same way: the initializer is the first caller's, whatever it does with the proxy.
    function test_proxyLeftUninitializedOnAOneOff_isTakenOverByTheFirstCaller() public {
        address oneOff = address(new MockOneOffInitializer(address(new MockHarborOwnable())));
        _aimAt(oneOff, abi.encodeCall(MockOneOffInitializer.initialize, (frontRunner, frontRunner)));
        address proxy = address(new ERC1967ProxyLeftUninitialized(oneOff));

        strike(proxy);

        assertTrue(initializeSucceeded, "the front-runner's initialization goes through");
        assertTrue(installSucceeded, "and its upgrade, as the owner");
        assertEq(_implementationOf(proxy), address(proxyInTheMiddle), "the proxy runs the front-runner's contract");
    }

    // ───────── A deploy run, with the front-runner acting after its factory deployment ─────────

    /// A deploy run initializes the proxy in the transaction that deploys it. A front-runner that acts right
    /// after the deployment is refused the initialization and the upgrade, and the proxy runs the intended
    /// implementation.
    function test_deploy_theFrontRunnerFindsTheProxyInitialized() public {
        address followedFactory = address(new FrontRunningFactory(_ensureBaoFactory(), address(this)));
        (DeployRunThroughFactory run, DeploymentTypes.State memory state) = _deployRunThrough(
            followedFactory,
            "front_run"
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

    // ───────── A proxy with no initialization cannot be deployed ─────────

    /// A run refuses a deployment that carries no initialization data, by name, before it calls the factory.
    function test_deploy_withNoInitializationData_isRefused() public {
        (DeployRunThroughFactory run, DeploymentTypes.State memory state) = _deployRunThrough(
            _ensureBaoFactory(),
            "no_initialization"
        );
        address implementation = address(new MockHarborOwnable());

        vm.expectRevert(
            abi.encodeWithSelector(FactoryDeployer.ProxyInitializationDataEmpty.selector, "victim", implementation)
        );
        run.deployProxyAndRecord(state, "victim", implementation, "");
    }

    /// The proxy a run deploys is OpenZeppelin's `ERC1967Proxy`: it has the code of one built directly.
    function test_deploy_buildsOpenZeppelinsProxy() public {
        (DeployRunThroughFactory run, DeploymentTypes.State memory state) = _deployRunThrough(
            _ensureBaoFactory(),
            "proxy_code"
        );
        address implementation = address(new MockHarborOwnable());
        bytes memory initialization = abi.encodeCall(MockHarborOwnable.initialize, (address(run), finalOwner, 123));

        address proxy = run.deployProxyAndRecord(state, "proxy", implementation, initialization);

        address openZeppelinsProxy = address(new ERC1967Proxy(implementation, initialization));
        assertEq(proxy.code, openZeppelinsProxy.code, "the code of OpenZeppelin's proxy");
    }

    /// OpenZeppelin's proxy cannot be built with no initialization data.
    function test_openZeppelinsProxy_withNoInitializationData_cannotBeBuilt() public {
        address implementation = address(new MockHarborOwnable());

        vm.expectRevert(ERC1967Proxy.ERC1967ProxyUninitialized.selector);
        new ERC1967Proxy(implementation, "");
    }

    /// The factory, sent OpenZeppelin's proxy with no initialization data, deploys nothing. It reports the
    /// construction that reverted as `DeploymentFailed`, with no cause.
    function test_theFactory_sentOpenZeppelinsProxyWithNoInitializationData_deploysNothing() public {
        address factory = _ensureBaoFactory();
        address factoryOwner = IBaoFactory(factory).owner();
        address implementation = address(new MockHarborOwnable());
        bytes memory creationCode = abi.encodePacked(
            type(ERC1967Proxy).creationCode,
            abi.encode(implementation, bytes(""))
        );

        vm.startPrank(factoryOwner);
        vm.expectRevert(CREATE3.DeploymentFailed.selector);
        IBaoFactory(factory).deploy(creationCode, keccak256("no_initialization::victim"));
        vm.stopPrank();
    }

    // ───────── A run given initialization data that calls no initializer ─────────

    /// Initialization data that calls something other than the initializer leaves the proxy the first three tests
    /// take over. The run reads the proxy it deployed and stops, naming the `Initializable` state the proxy holds
    /// nothing in.
    function test_deploy_withDataThatCallsNoInitializer_isRefused() public {
        (DeployRunThroughFactory run, DeploymentTypes.State memory state) = _deployRunThrough(
            _ensureBaoFactory(),
            "open_initializable"
        );
        address implementation = address(new MockHarborOwnable());
        address proxy = _predictedProxy("open_initializable", "victim");
        bytes32 mark = marks.initializable();

        vm.expectRevert(
            abi.encodeWithSelector(FactoryDeployer.ProxyNotInitialized.selector, proxy, implementation, mark)
        );
        run.deployProxyAndRecord(state, "victim", implementation, abi.encodeCall(IHarborOwnable.owner, ()));
    }

    /// An initializer guarded by the ownership mixin's own once-only check, with no OpenZeppelin `Initializable`,
    /// is refused the same way: the run names the owner slot the proxy holds nothing in.
    function test_deploy_ofAnOwnerInitializedByTheMixinAlone_withDataThatCallsNoInitializer_isRefused() public {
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
        run.deployProxyAndRecord(state, "victim", implementation, abi.encodeCall(IHarborOwnable.owner, ()));
    }

    /// The same contract deployed with its initialization is accepted: its owner slot is set, and its code holds
    /// no OpenZeppelin `Initializable` to ask for.
    function test_deploy_ofAnOwnerInitializedByTheMixinAlone_isAcceptedWithItsInitialization() public {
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
}
