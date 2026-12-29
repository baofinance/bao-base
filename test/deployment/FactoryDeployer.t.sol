// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {VmSafe} from "forge-std/Vm.sol";

import {BaoTest} from "@bao-test/BaoTest.sol";
import {MockOneOffInitializer} from "@bao-test/mocks/MockOneOffInitializer.sol";
import {FactoryDeployer, WellKnownAddress, IBaoOwnable} from "@bao-script/deployment/FactoryDeployer.sol";
import {DeploymentTypes} from "@bao-script/deployment/DeploymentTypes.sol";
import {SaltString} from "@bao/SaltString.sol";
import {IBaoFactory} from "@bao-factory/IBaoFactory.sol";
import {UUPSUpgradeable} from "@openzeppelin/contracts-upgradeable/proxy/utils/UUPSUpgradeable.sol";
import {Initializable} from "@openzeppelin/contracts-upgradeable/proxy/utils/Initializable.sol";
import {HarborOwnable} from "@bao/HarborOwnable.sol";

/// @notice Mock upgradeable contract using HarborOwnable: its initializer is given both owners.
contract MockHarborOwnable is Initializable, UUPSUpgradeable, HarborOwnable {
    uint256 public value;

    /// @custom:oz-upgrades-unsafe-allow constructor
    constructor() {
        _disableInitializers();
    }

    function initialize(address deployerOwner_, address pendingOwner_, uint256 value_) external initializer {
        _initializeOwner(deployerOwner_, pendingOwner_);
        value = value_;
    }

    function _authorizeUpgrade(address) internal override onlyOwner {}
}

/// @notice A contract that is not a proxy, with no immutables, so its deployed code is its runtime code.
contract MockPlainContract {
    function answer() external pure returns (uint256) {
        return 42;
    }
}

/// @notice An implementation whose constructor takes an argument, which its code holds as an immutable: each argument
///         is another creation code.
contract MockImplementationWithArgument {
    uint256 public immutable VALUE;

    constructor(uint256 value) {
        VALUE = value;
    }
}

/// @notice Concrete implementation of FactoryDeployer for testing.
contract TestableFactoryDeployer is FactoryDeployer {
    address private _treasuryAddr;
    address private _ownerAddr;

    constructor(address treasury_, address owner_) {
        _treasuryAddr = treasury_;
        _ownerAddr = owner_;
    }

    function treasury() public view override returns (address) {
        return _treasuryAddr;
    }

    function owner() public view override returns (address) {
        return _ownerAddr;
    }

    function setOwner(address owner_) external {
        _ownerAddr = owner_;
    }

    // ========== Expose internal functions for testing ==========

    function shouldPersistState() external view returns (bool) {
        return _shouldPersistState();
    }

    function shouldReport() external view returns (bool) {
        return _shouldReport();
    }

    function setSaltPrefix(string memory prefix) external {
        _setSaltPrefix(prefix);
    }

    function saltString1(string memory a) external view returns (string memory) {
        return _saltString(a);
    }

    function saltString2(string memory a, string memory b) external view returns (string memory) {
        return _saltString(SaltString.key(a, b));
    }

    function saltString3(string memory a, string memory b, string memory c) external view returns (string memory) {
        return _saltString(SaltString.key(a, b, c));
    }

    function predictAddress1(string memory a) external returns (address) {
        return _predictAddress(a);
    }

    function predictAddress2(string memory a, string memory b) external returns (address) {
        return _predictAddress(SaltString.key(a, b));
    }

    function predictAddress3(string memory a, string memory b, string memory c) external returns (address) {
        return _predictAddress(SaltString.key(a, b, c));
    }

    function registerForOwnershipTransfer(address deployed, string memory salt) external {
        _registerForOwnershipTransfer(deployed, salt);
    }

    function transferAllOwnerships() external {
        _transferAllOwnerships();
    }

    function pendingOwnershipCount() external view returns (uint256) {
        return _pendingOwnershipCount();
    }

    function addressLabel(address addr) external view returns (string memory) {
        return _addressLabel(addr);
    }

    function getImplementation(address proxy) external view returns (address) {
        return _getImplementation(proxy);
    }

    function recordImplementation(
        DeploymentTypes.State memory stateData,
        string memory proxyId,
        address implementation
    ) external view {
        _recordImplementation(stateData, proxyId, implementation);
    }

    /// @dev The commit run-script would name, so the records show it.
    function _sourceCommit() internal pure override returns (string memory) {
        return "0123456789abcdef0123456789abcdef01234567";
    }

    function deployProxyAndRecord(
        DeploymentTypes.State memory stateData,
        string memory proxyId,
        address implementation,
        bytes memory initData
    ) external returns (address proxy) {
        return _deployProxyAndRecord(stateData, proxyId, implementation, initData);
    }

    /// @dev Returns the state the deploy recorded in: an external call's caller holds a copy of the state it passed.
    function deployContractAndRecord(
        DeploymentTypes.State memory stateData,
        string memory key,
        string memory proxyId,
        bytes memory initCode
    ) external returns (address deployed, DeploymentTypes.State memory recorded) {
        deployed = _deployContractAndRecord(stateData, key, proxyId, initCode);
        recorded = stateData;
    }

    /// @dev Records an implementation the factory did not create, then deploys a contract through the factory, as one
    ///      run, and returns the state both were recorded in.
    function recordAndDeployContract(
        DeploymentTypes.State memory stateData,
        address implementation,
        string memory key,
        bytes memory initCode
    ) external returns (DeploymentTypes.State memory) {
        _recordImplementation(stateData, "ETH::minter", implementation);
        _deployContractAndRecord(stateData, key, "ETH::beacon", initCode);
        return stateData;
    }

    /// @dev Records the implementation and deploys its proxy, as a deploy does, and returns the state they were recorded
    ///      in: an external call's caller holds a copy of the state it passed.
    function recordAndDeployProxy(
        DeploymentTypes.State memory stateData,
        string memory proxyId,
        address implementation,
        bytes memory initData
    ) external returns (DeploymentTypes.State memory) {
        _recordImplementation(stateData, proxyId, implementation);
        _deployProxyAndRecord(stateData, proxyId, implementation, initData);
        return stateData;
    }

    function saveState(DeploymentTypes.State memory stateData) external {
        _saveState(stateData);
    }

    function sourceCommit() external pure returns (string memory) {
        return _sourceCommit();
    }

    function implementationAddress(bytes memory creationCode) external view returns (address) {
        return _implementationAddress(creationCode);
    }

    function requireCreatedAt(address predicted, address created) external pure {
        _requireCreatedAt(predicted, created);
    }

    /// @dev A `deploy*Implementation` as a deploy writes one: the implementation `value` makes, at its creation code's
    ///      address, created there unless code is there already, and recorded for `proxyId`. Returns the state it was
    ///      recorded in: an external call's caller holds a copy of the state it passed.
    function deployMockImplementation(
        DeploymentTypes.State memory stateData,
        string memory proxyId,
        uint256 value
    ) external returns (address impl, DeploymentTypes.State memory) {
        impl = _implementationAddress(
            abi.encodePacked(type(MockImplementationWithArgument).creationCode, abi.encode(value))
        );
        if (impl.code.length == 0) {
            _requireCreatedAt(impl, address(new MockImplementationWithArgument{salt: IMPLEMENTATION_SALT}(value)));
        }
        _recordImplementation(stateData, proxyId, impl);
        return (impl, stateData);
    }
}

contract FactoryDeployerTest is BaoTest {
    /// @dev The factory's `deploy` that sends no ether. `IBaoFactory` declares two functions of that name, so the
    ///      interface gives no selector for one of them.
    bytes4 private constant DEPLOY_SELECTOR = bytes4(keccak256("deploy(bytes,bytes32)"));

    TestableFactoryDeployer internal deployer;
    address internal testTreasury;
    address internal testOwner;

    function setUp() public {
        testTreasury = makeAddr("treasury");
        testOwner = makeAddr("owner");
        deployer = new TestableFactoryDeployer(testTreasury, testOwner);
    }

    // ========== Basic Configuration Tests ==========

    function test_initialSaltPrefixIsEmpty() public view {
        assertEq(deployer.saltPrefix(), "", "saltPrefix starts empty");
    }

    function test_setSaltPrefix() public {
        deployer.setSaltPrefix("test_v1");
        assertEq(deployer.saltPrefix(), "test_v1", "saltPrefix set correctly");
    }

    function test_setSaltPrefix_revertsOnSecondSet() public {
        // The salt prefix is write-once: an established CREATE3 namespace cannot be silently overwritten.
        deployer.setSaltPrefix("first");
        vm.expectRevert(abi.encodeWithSelector(FactoryDeployer.SaltPrefixAlreadySet.selector, "first", "second"));
        deployer.setSaltPrefix("second");
    }

    function test_setSaltPrefix_revertsOnEmpty() public {
        // The empty string is the "unset" marker, so it cannot be set as a prefix.
        vm.expectRevert(FactoryDeployer.EmptySaltPrefix.selector);
        deployer.setSaltPrefix("");
    }

    function test_saltString_revertsWhenPrefixUnset() public {
        // Salting/predicting before the namespace is established fails loudly, not with a wrong-namespace address.
        vm.expectRevert(FactoryDeployer.SaltPrefixNotSet.selector);
        deployer.saltString1("minter");
    }

    function test_treasury() public view {
        assertEq(deployer.treasury(), testTreasury, "treasury returns configured address");
    }

    function test_owner() public view {
        assertEq(deployer.owner(), testOwner, "owner returns configured address");
    }

    function test_baoFactoryDefaultAddress() public view {
        assertEq(
            deployer.baoFactory(),
            0xD696E56b3A054734d4C6DCBD32E11a278b0EC458,
            "baoFactory returns default address"
        );
    }

    function test_getWellKnownAddressesContainsExpectedEntries() public view {
        WellKnownAddress[] memory addrs = deployer.getWellKnownAddresses();

        assertEq(addrs.length, 3, "should have 3 well-known addresses");
        assertEq(addrs[0].addr, testTreasury, "first entry is treasury");
        assertEq(addrs[0].label, "treasury", "treasury label correct");
        assertEq(addrs[1].addr, testOwner, "second entry is owner");
        assertEq(addrs[1].label, "owner", "owner label correct");
        assertEq(addrs[2].addr, 0xD696E56b3A054734d4C6DCBD32E11a278b0EC458, "third entry is baoFactory");
        assertEq(addrs[2].label, "baoFactory", "baoFactory label correct");
    }

    // ========== Salt String Construction Tests ==========

    function test_saltString1() public {
        deployer.setSaltPrefix("harbor_v1");
        assertEq(deployer.saltString1("pegged"), "harbor_v1::pegged");
    }

    function test_saltString2() public {
        deployer.setSaltPrefix("harbor_v1");
        assertEq(deployer.saltString2("ETH", "minter"), "harbor_v1::ETH::minter");
    }

    function test_saltString3() public {
        deployer.setSaltPrefix("harbor_v1");
        assertEq(deployer.saltString3("ETH", "fxUSD", "minter"), "harbor_v1::ETH::fxUSD::minter");
    }

    // (Key-building join is SaltString's — tested in SaltString.t.sol; the saltString*/predictAddress*
    //  tests above exercise FactoryDeployer's prefix+predict composition over SaltString.key.)

    // ========== Address Label Tests ==========

    function test_addressLabel_knownAddress() public view {
        assertEq(deployer.addressLabel(testTreasury), "treasury");
        assertEq(deployer.addressLabel(testOwner), "owner");
        assertEq(deployer.addressLabel(deployer.baoFactory()), "baoFactory");
    }

    function test_addressLabel_unknownAddress() public {
        address unknown = makeAddr("unknown");
        // Should return hex string for unknown addresses
        string memory label = deployer.addressLabel(unknown);
        assertGt(bytes(label).length, 0, "should return non-empty string");
        // Hex addresses start with 0x
        assertEq(bytes(label)[0], bytes1("0"), "should start with 0");
        assertEq(bytes(label)[1], bytes1("x"), "should have x as second char");
    }

    // ========== Address Prediction Tests (requires BaoFactory) ==========

    function test_predictAddress_withFactory() public {
        address factory = _ensureBaoFactory();
        deployer.setSaltPrefix("test_v1");

        // Test all three overloads produce addresses matching the expected CREATE3 salt
        address predicted1 = deployer.predictAddress1("minter");
        address expected1 = IBaoFactory(factory).predictAddress(keccak256(abi.encodePacked("test_v1::minter")));
        assertEq(predicted1, expected1, "predictAddress1 matches expected salt");

        address predicted2 = deployer.predictAddress2("ETH", "minter");
        address expected2 = IBaoFactory(factory).predictAddress(keccak256(abi.encodePacked("test_v1::ETH::minter")));
        assertEq(predicted2, expected2, "predictAddress2 matches expected salt");

        address predicted3 = deployer.predictAddress3("ETH", "fxUSD", "minter");
        address expected3 = IBaoFactory(factory).predictAddress(
            keccak256(abi.encodePacked("test_v1::ETH::fxUSD::minter"))
        );
        assertEq(predicted3, expected3, "predictAddress3 matches expected salt");
    }

    // ========== Helper to set up factory with deployer as operator ==========

    function _setupFactoryWithDeployerAsOperator() internal returns (address factory) {
        return _setupFactoryWithDeployerAsOperatorFor(365 days);
    }

    /// @dev The deployer contract sends the factory's deploy calls itself, so it is the deployer owner; the factory's
    ///      owner grants it an operator allowance of `window`.
    function _setupFactoryWithDeployerAsOperatorFor(uint256 window) internal returns (address factory) {
        factory = _ensureBaoFactory();
        vm.startPrank(IBaoFactory(factory).owner());
        IBaoFactory(factory).setOperator(address(deployer), window);
        vm.stopPrank();
    }

    /// @dev A state and a HarborOwnable implementation for one proxy, "minter", under `prefix`, with the init data
    ///      that makes `firstOwner` its owner until the hand-over and `testOwner` its pending owner.
    function _oneProxyToDeploy(
        string memory prefix,
        address firstOwner
    ) private returns (DeploymentTypes.State memory state, address impl, bytes memory initData) {
        deployer.setSaltPrefix(prefix);
        impl = address(new MockHarborOwnable());
        state.network = "test";
        state.saltPrefix = prefix;
        state.baoFactory = deployer.baoFactory();
        deployer.recordImplementation(state, "minter", impl);
        initData = abi.encodeCall(MockHarborOwnable.initialize, (firstOwner, testOwner, 123));
    }

    // ========== The factory must accept the deployer owner, checked before anything is deployed ==========

    /// @dev A deployer owner the factory lists no allowance for is refused by name before the first proxy, in place of
    ///      the factory's bare `Unauthorized()` at it.
    function test_deployProxy_refusesADeployerOwnerWithNoAllowance() public {
        address factory = _ensureBaoFactory();
        (DeploymentTypes.State memory state, address impl, bytes memory initData) = _oneProxyToDeploy(
            "no_allowance",
            address(deployer)
        );

        vm.expectRevert(
            abi.encodeWithSelector(FactoryDeployer.DeployerOwnerIsNotAnOperator.selector, address(deployer), factory)
        );
        deployer.deployProxyAndRecord(state, "minter", impl, initData);
    }

    /// @dev An allowance that ends within the margin is refused, naming when it ends and the margin.
    function test_deployProxy_refusesAnAllowanceEndingWithinTheMargin() public {
        uint256 margin = deployer.OPERATOR_ALLOWANCE_MARGIN();
        address factory = _setupFactoryWithDeployerAsOperatorFor(margin / 2);
        (DeploymentTypes.State memory state, address impl, bytes memory initData) = _oneProxyToDeploy(
            "short_allowance",
            address(deployer)
        );
        uint256 expiry = block.timestamp + margin / 2;

        vm.expectRevert(
            abi.encodeWithSelector(
                FactoryDeployer.DeployerOwnerAllowanceTooShort.selector,
                address(deployer),
                factory,
                expiry,
                margin
            )
        );
        deployer.deployProxyAndRecord(state, "minter", impl, initData);
    }

    /// @dev The margin is what must be LEFT: an allowance ending exactly a margin away is refused, one second longer
    ///      is accepted and the proxy is the deployer's until the hand-over.
    function test_deployProxy_allowanceMustOutlastTheMargin() public {
        uint256 margin = deployer.OPERATOR_ALLOWANCE_MARGIN();
        address factory = _setupFactoryWithDeployerAsOperatorFor(margin);
        (DeploymentTypes.State memory state, address impl, bytes memory initData) = _oneProxyToDeploy(
            "at_the_margin",
            address(deployer)
        );
        uint256 expiry = block.timestamp + margin;

        vm.expectRevert(
            abi.encodeWithSelector(
                FactoryDeployer.DeployerOwnerAllowanceTooShort.selector,
                address(deployer),
                factory,
                expiry,
                margin
            )
        );
        deployer.deployProxyAndRecord(state, "minter", impl, initData);

        vm.startPrank(IBaoFactory(factory).owner());
        IBaoFactory(factory).setOperator(address(deployer), margin + 1);
        vm.stopPrank();
        address proxy = deployer.deployProxyAndRecord(state, "minter", impl, initData);
        assertEq(MockHarborOwnable(proxy).owner(), address(deployer), "deployed, the deployer's until the hand-over");
    }

    /// @dev The factory's owner needs no allowance: a run whose deployer owner is the owner is not refused, however
    ///      short an allowance it holds. The factory's owner is a constant no test contract can be, so for this test
    ///      the factory names the deployer as its owner; the deployer's allowance is one the margin refuses, so only
    ///      the owner's exemption lets the deploy through.
    function test_deployProxy_acceptsTheFactoryOwnerWithoutAnAllowance() public {
        address factory = _setupFactoryWithDeployerAsOperatorFor(1 hours);
        vm.mockCall(factory, abi.encodeCall(IBaoFactory.owner, ()), abi.encode(address(deployer)));
        (DeploymentTypes.State memory state, address impl, bytes memory initData) = _oneProxyToDeploy(
            "owner_deploys",
            address(deployer)
        );

        address proxy = deployer.deployProxyAndRecord(state, "minter", impl, initData);
        assertEq(MockHarborOwnable(proxy).owner(), address(deployer), "deployed, the deployer's until the hand-over");
    }

    // ========== A proxy's salt string ==========

    /// @dev A proxy deployed with no earlier prediction of its address is labelled with its salt string, and the
    ///      CREATE3 proxy the factory creates it through with the salt string and what it is.
    function test_deployProxyAndRecord_labelsTheProxyAndItsCreate3Proxy() public {
        address factory = _setupFactoryWithDeployerAsOperator();
        (DeploymentTypes.State memory state, address impl, bytes memory initData) = _oneProxyToDeploy(
            "label_test",
            address(deployer)
        );

        vm.startStateDiffRecording();
        address proxy = deployer.deployProxyAndRecord(state, "minter", impl, initData);
        VmSafe.AccountAccess[] memory accesses = vm.stopAndReturnStateDiff();

        // What the deploy created is read from its execution, and not worked out from the salt.
        (uint256 createdByTheFactory, address create3Proxy) = _createdBy(accesses, factory);
        assertEq(createdByTheFactory, 1, "the factory creates one account");
        (uint256 createdByThatAccount, address created) = _createdBy(accesses, create3Proxy);
        assertEq(createdByThatAccount, 1, "that account creates one");
        assertEq(created, proxy, "the proxy");

        assertEq(vm.getLabel(create3Proxy), "label_test::minter (CREATE3 proxy)", "the CREATE3 proxy's label");
        assertEq(vm.getLabel(proxy), "label_test::minter", "the proxy's label");
    }

    /// @dev With no salt prefix set, a proxy's deploy reverts `SaltPrefixNotSet`: every salt string has its prefix.
    function test_deployProxyAndRecord_withNoSaltPrefix_reverts() public {
        _setupFactoryWithDeployerAsOperator();
        address impl = address(new MockHarborOwnable());
        DeploymentTypes.State memory state;
        bytes memory initData = abi.encodeCall(MockHarborOwnable.initialize, (address(deployer), testOwner, 123));

        vm.expectRevert(FactoryDeployer.SaltPrefixNotSet.selector);
        deployer.deployProxyAndRecord(state, "minter", impl, initData);
    }

    /// @dev A second deploy of a proxy at a key is refused by name, with the salt and the address that holds code.
    function test_deployProxyAndRecord_refusesAnAddressThatHoldsCode() public {
        address factory = _setupFactoryWithDeployerAsOperator();
        (DeploymentTypes.State memory state, address impl, bytes memory initData) = _oneProxyToDeploy(
            "holds_code",
            address(deployer)
        );
        address predicted = IBaoFactory(factory).predictAddress(keccak256(abi.encodePacked("holds_code::minter")));
        deployer.deployProxyAndRecord(state, "minter", impl, initData);

        vm.expectRevert(
            abi.encodeWithSelector(FactoryDeployer.AddressHoldsCode.selector, "holds_code::minter", predicted)
        );
        deployer.deployProxyAndRecord(state, "minter", impl, initData);
    }

    /// @dev A proxy the factory puts at another address than it gives for the salt is refused by name, with the salt
    ///      and both addresses. No version of the factory does this, so its answer to `deploy` is forced.
    function test_deployProxyAndRecord_refusesAnAddressOtherThanTheSalts() public {
        address factory = _setupFactoryWithDeployerAsOperator();
        (DeploymentTypes.State memory state, address impl, bytes memory initData) = _oneProxyToDeploy(
            "elsewhere",
            address(deployer)
        );
        address predicted = IBaoFactory(factory).predictAddress(keccak256(abi.encodePacked("elsewhere::minter")));
        address elsewhere = makeAddr("elsewhere");
        vm.mockCall(factory, abi.encodeWithSelector(DEPLOY_SELECTOR), abi.encode(elsewhere));

        vm.expectRevert(
            abi.encodeWithSelector(
                FactoryDeployer.DeployedAtAnotherAddress.selector,
                "elsewhere::minter",
                predicted,
                elsewhere
            )
        );
        deployer.deployProxyAndRecord(state, "minter", impl, initData);
    }

    // ========== Ownership Transfer Tests ==========

    function test_pendingOwnershipCount_initiallyZero() public view {
        assertEq(deployer.pendingOwnershipCount(), 0);
    }

    function test_registerForOwnershipTransfer_incrementsCount() public {
        address contract1 = makeAddr("contract1");
        address contract2 = makeAddr("contract2");

        deployer.registerForOwnershipTransfer(contract1, "salt1");
        assertEq(deployer.pendingOwnershipCount(), 1);

        deployer.registerForOwnershipTransfer(contract2, "salt2");
        assertEq(deployer.pendingOwnershipCount(), 2);
    }

    function test_registerForOwnershipTransfer_idempotent() public {
        address contract1 = makeAddr("contract1");

        deployer.registerForOwnershipTransfer(contract1, "salt1");
        deployer.registerForOwnershipTransfer(contract1, "salt1");
        assertEq(deployer.pendingOwnershipCount(), 1, "duplicate registration ignored");
    }

    function test_transferAllOwnerships_clearsSet() public {
        _setupFactoryWithDeployerAsOperator();
        deployer.setSaltPrefix("transfer_test");

        // Deploy a real proxy that has ownership
        // Initialize with the deployer contract as the first owner and testOwner as the PENDING owner
        MockHarborOwnable impl = new MockHarborOwnable();
        DeploymentTypes.State memory state;
        state.network = "test";
        state.saltPrefix = "transfer_test";
        state.baoFactory = deployer.baoFactory();

        deployer.recordImplementation(state, "owned", address(impl));
        address proxy = deployer.deployProxyAndRecord(
            state,
            "owned",
            address(impl),
            abi.encodeCall(MockHarborOwnable.initialize, (address(deployer), testOwner, 42))
        );

        assertEq(deployer.pendingOwnershipCount(), 1, "one pending transfer");

        // The proxy was initialized with testOwner as pending owner
        // Current owner is address(deployer) - the TestableFactoryDeployer
        // Transfer ownership confirms the pending owner
        deployer.transferAllOwnerships();

        assertEq(deployer.pendingOwnershipCount(), 0, "set cleared after transfer");
        assertEq(IBaoOwnable(proxy).owner(), testOwner, "ownership transferred");
    }

    function test_transferAllOwnerships_skipsAlreadyOwned() public {
        _setupFactoryWithDeployerAsOperator();
        deployer.setSaltPrefix("already_owned");

        // Set owner to deployer itself so proxy is already owned by target
        deployer.setOwner(address(deployer));

        MockHarborOwnable impl = new MockHarborOwnable();
        DeploymentTypes.State memory state;
        state.network = "test";
        state.saltPrefix = "already_owned";
        state.baoFactory = deployer.baoFactory();

        deployer.recordImplementation(state, "owned", address(impl));
        address proxy = deployer.deployProxyAndRecord(
            state,
            "owned",
            address(impl),
            abi.encodeCall(MockHarborOwnable.initialize, (address(deployer), address(deployer), 42))
        );

        // Owner is already address(deployer), which is also deployer.owner()
        assertEq(IBaoOwnable(proxy).owner(), address(deployer));

        // This should not revert, just skip
        deployer.transferAllOwnerships();
        assertEq(deployer.pendingOwnershipCount(), 0);
    }

    // ========== Proxy Deployment Tests ==========

    function test_deployProxyAndRecord() public {
        _setupFactoryWithDeployerAsOperator();
        deployer.setSaltPrefix("deploy_test");

        MockHarborOwnable impl = new MockHarborOwnable();

        DeploymentTypes.State memory state;
        state.network = "test";
        state.saltPrefix = "deploy_test";
        state.baoFactory = deployer.baoFactory();

        deployer.recordImplementation(state, "minter", address(impl));
        address proxy = deployer.deployProxyAndRecord(
            state,
            "minter",
            address(impl),
            abi.encodeCall(MockHarborOwnable.initialize, (address(deployer), testOwner, 123))
        );

        // Verify proxy was deployed
        assertGt(proxy.code.length, 0, "proxy has code");

        // Verify initialization
        assertEq(MockHarborOwnable(proxy).value(), 123, "value initialized");

        // Verify registered for ownership transfer
        assertEq(deployer.pendingOwnershipCount(), 1);

        // Verify implementation is stored correctly in proxy
        address storedImpl = deployer.getImplementation(proxy);
        assertEq(storedImpl, address(impl), "implementation matches");
    }

    function test_getImplementation() public {
        _setupFactoryWithDeployerAsOperator();
        deployer.setSaltPrefix("impl_test");

        MockHarborOwnable impl = new MockHarborOwnable();

        DeploymentTypes.State memory state;
        state.network = "test";
        state.saltPrefix = "impl_test";
        state.baoFactory = deployer.baoFactory();

        deployer.recordImplementation(state, "check_impl", address(impl));
        address proxy = deployer.deployProxyAndRecord(
            state,
            "check_impl",
            address(impl),
            abi.encodeCall(MockHarborOwnable.initialize, (address(deployer), testOwner, 1))
        );

        address storedImpl = deployer.getImplementation(proxy);
        assertEq(storedImpl, address(impl), "implementation address matches");
    }

    // ========== HarborOwnable Deploy Tests ==========

    function _deployHarborOwnableState() internal view returns (DeploymentTypes.State memory state) {
        state.network = "test";
        state.saltPrefix = "harbor_ownable_test";
        state.baoFactory = deployer.baoFactory();
    }

    function test_harborOwnable_deployThenTransfer() public {
        _setupFactoryWithDeployerAsOperator();
        deployer.setSaltPrefix("harbor_ownable_test");

        MockHarborOwnable impl = new MockHarborOwnable();
        DeploymentTypes.State memory state = _deployHarborOwnableState();

        deployer.recordImplementation(state, "direct", address(impl));
        address proxy = deployer.deployProxyAndRecord(
            state,
            "direct",
            address(impl),
            abi.encodeCall(MockHarborOwnable.initialize, (address(deployer), testOwner, 77))
        );

        assertEq(MockHarborOwnable(proxy).value(), 77, "value initialized");
        // deployer is temp owner (explicit deployerOwner param)
        assertEq(IBaoOwnable(proxy).owner(), address(deployer), "deployer is temp owner");

        // Transfer to final owner
        deployer.transferAllOwnerships();
        assertEq(IBaoOwnable(proxy).owner(), testOwner, "ownership transferred");
    }

    /// @dev A run records the commit it deploys from on each implementation and proxy it records, and a proxy's
    ///      first implementation is the one its deploy installed, from the deploy's time.
    function test_record_carriesTheRunsCommitAndTheDeploysImplementation() public {
        _setupFactoryWithDeployerAsOperator();
        deployer.setSaltPrefix("commit_test");
        address impl = address(new MockHarborOwnable());
        DeploymentTypes.State memory state = _deployHarborOwnableState();

        state = deployer.recordAndDeployProxy(
            state,
            "direct",
            impl,
            abi.encodeCall(MockHarborOwnable.initialize, (address(deployer), testOwner, 77))
        );

        string memory commit = "0123456789abcdef0123456789abcdef01234567";
        assertEq(state.implementations[0].commit, commit, "the implementation's commit");
        assertEq(state.proxies[0].commit, commit, "the proxy's commit");
        assertEq(state.proxies[0].implementationHistory.length, 1, "one implementation so far");
        assertEq(state.proxies[0].implementationHistory[0].implementation, impl, "the deploy's");
        assertEq(state.proxies[0].implementationHistory[0].since, block.timestamp, "from the deploy's time");
    }

    /// @dev A proxy whose initialization upgrades it runs two implementations in its deploy. Its record lists both,
    ///      in that order, each from the deploy's time, so the last is the one the proxy runs.
    function test_record_ofAProxyItsInitializationUpgrades_listsBothImplementations() public {
        _setupFactoryWithDeployerAsOperator();
        deployer.setSaltPrefix("one_off_test");
        address impl = address(new MockHarborOwnable());
        address oneOff = address(new MockOneOffInitializer(impl));

        DeploymentTypes.State memory state = deployer.recordAndDeployProxy(
            _deployHarborOwnableState(),
            "direct",
            oneOff,
            abi.encodeCall(MockOneOffInitializer.initialize, (address(deployer), testOwner))
        );

        DeploymentTypes.ProxyRecord memory proxy = state.proxies[0];
        assertEq(deployer.getImplementation(proxy.proxy), impl, "the proxy runs the implementation upgraded to");
        assertEq(IBaoOwnable(proxy.proxy).owner(), address(deployer), "the initialization wrote the proxy's owner");
        assertEq(proxy.implementationHistory.length, 2, "two implementations");
        assertEq(proxy.implementationHistory[0].implementation, oneOff, "first, the one it was created on");
        assertEq(proxy.implementationHistory[0].since, block.timestamp, "from the deploy's time");
        assertEq(proxy.implementationHistory[1].implementation, impl, "last, the one it runs");
        assertEq(proxy.implementationHistory[1].since, block.timestamp, "from the deploy's time too");
    }

    function test_harborOwnable_deploysAtThePredictedAddress() public {
        // The proxy's address is the one the salt prefix and the proxy's id predict
        _setupFactoryWithDeployerAsOperator();

        MockHarborOwnable impl = new MockHarborOwnable();
        bytes memory initData = abi.encodeCall(MockHarborOwnable.initialize, (address(deployer), testOwner, 99));

        // Predict address
        deployer.setSaltPrefix("same_addr_test");
        address predicted = deployer.predictAddress1("contract");

        DeploymentTypes.State memory state;
        state.network = "test";
        state.saltPrefix = "same_addr_test";
        state.baoFactory = deployer.baoFactory();

        deployer.recordImplementation(state, "contract", address(impl));
        address proxy = deployer.deployProxyAndRecord(state, "contract", address(impl), initData);

        assertEq(proxy, predicted, "the deploy matches the predicted address");
    }

    // ========== Deployment of a contract that is not a proxy ==========

    /// @dev The contract is at the factory's address for the salt prefix and the key, and its code there is the code
    ///      of the contract given.
    function test_deployContractAndRecord_isAtThePredictedAddress() public {
        address factory = _setupFactoryWithDeployerAsOperator();
        deployer.setSaltPrefix("contract_test");
        address expected = IBaoFactory(factory).predictAddress(keccak256(abi.encodePacked("contract_test::plain")));

        DeploymentTypes.State memory state;
        (address deployed, ) = deployer.deployContractAndRecord(
            state,
            "plain",
            "*",
            type(MockPlainContract).creationCode
        );

        assertEq(deployed, expected, "at the factory's address for the salt");
        assertEq(expected.code, type(MockPlainContract).runtimeCode, "the code there is the contract given");
    }

    /// @dev The factory creates one account for a contract, its CREATE3 proxy, and that proxy creates the contract.
    ///      The proxy is labelled with the contract's salt string and what it is, and the contract with the salt
    ///      string alone.
    function test_deployContractAndRecord_labelsTheContractAndItsCreate3Proxy() public {
        address factory = _setupFactoryWithDeployerAsOperator();
        deployer.setSaltPrefix("label_test");
        DeploymentTypes.State memory state;

        vm.startStateDiffRecording();
        (address deployed, ) = deployer.deployContractAndRecord(
            state,
            "plain",
            "*",
            type(MockPlainContract).creationCode
        );
        VmSafe.AccountAccess[] memory accesses = vm.stopAndReturnStateDiff();

        // What the deploy created is read from its execution, and not worked out from the salt.
        (uint256 createdByTheFactory, address create3Proxy) = _createdBy(accesses, factory);
        assertEq(createdByTheFactory, 1, "the factory creates one account");
        (uint256 createdByThatAccount, address created) = _createdBy(accesses, create3Proxy);
        assertEq(createdByThatAccount, 1, "that account creates one");
        assertEq(created, deployed, "the contract");

        assertEq(vm.getLabel(create3Proxy), "label_test::plain (CREATE3 proxy)", "the CREATE3 proxy's label");
        assertEq(vm.getLabel(deployed), "label_test::plain", "the contract's label");
    }

    /// @dev The accounts `creator` created in `accesses`: how many, and the last of them.
    function _createdBy(
        VmSafe.AccountAccess[] memory accesses,
        address creator
    ) private pure returns (uint256 count, address created) {
        for (uint256 i = 0; i < accesses.length; ++i) {
            if (accesses[i].kind == VmSafe.AccountAccessKind.Create && accesses[i].accessor == creator) {
                created = accesses[i].account;
                ++count;
            }
        }
    }

    /// @dev The factory's contract is recorded with the salt string it was created under, the one that gives its
    ///      address, for the proxy named and with the run's commit and time. An implementation the run created without
    ///      the factory is recorded with none.
    function test_deployContractAndRecord_recordsTheSaltOfTheFactorysContractAlone() public {
        address factory = _setupFactoryWithDeployerAsOperator();
        deployer.setSaltPrefix("salt_test");
        address own = address(new MockPlainContract());
        DeploymentTypes.State memory state;

        state = deployer.recordAndDeployContract(state, own, "plain", type(MockPlainContract).creationCode);

        assertEq(state.implementations.length, 2, "both are recorded");
        assertEq(state.implementations[0].implementation, own, "first, the one the run created itself");
        assertEq(state.implementations[0].salt, "", "with no salt");
        DeploymentTypes.ImplementationRecord memory rec = state.implementations[1];
        assertEq(rec.salt, "salt_test::plain", "the factory's contract, with its salt");
        assertEq(
            rec.implementation,
            IBaoFactory(factory).predictAddress(keccak256(abi.encodePacked("salt_test::plain"))),
            "at the address the salt gives"
        );
        assertEq(rec.proxy, "ETH::beacon", "for the proxy named, not for its key");
        assertEq(rec.commit, deployer.sourceCommit(), "with the run's commit");
        assertEq(rec.deploymentTime, block.timestamp, "and its time");
    }

    /// @dev A deployer owner the factory lists no allowance for is refused by name, as for a proxy.
    function test_deployContractAndRecord_refusesADeployerOwnerWithNoAllowance() public {
        address factory = _ensureBaoFactory();
        deployer.setSaltPrefix("no_allowance");
        bytes memory initCode = type(MockPlainContract).creationCode;
        DeploymentTypes.State memory state;

        vm.expectRevert(
            abi.encodeWithSelector(FactoryDeployer.DeployerOwnerIsNotAnOperator.selector, address(deployer), factory)
        );
        deployer.deployContractAndRecord(state, "plain", "*", initCode);
    }

    /// @dev A second deploy at a key is refused by name, with the salt and the address that holds code.
    function test_deployContractAndRecord_refusesAnAddressThatHoldsCode() public {
        address factory = _setupFactoryWithDeployerAsOperator();
        deployer.setSaltPrefix("holds_code");
        bytes memory initCode = type(MockPlainContract).creationCode;
        address predicted = IBaoFactory(factory).predictAddress(keccak256(abi.encodePacked("holds_code::plain")));
        DeploymentTypes.State memory state;
        deployer.deployContractAndRecord(state, "plain", "*", initCode);

        vm.expectRevert(
            abi.encodeWithSelector(FactoryDeployer.AddressHoldsCode.selector, "holds_code::plain", predicted)
        );
        deployer.deployContractAndRecord(state, "plain", "*", initCode);
    }

    /// @dev A contract the factory puts at another address than it gives for the salt is refused by name, with the
    ///      salt and both addresses. No version of the factory does this, so its answer to `deploy` is forced.
    function test_deployContractAndRecord_refusesAnAddressOtherThanTheSalts() public {
        address factory = _setupFactoryWithDeployerAsOperator();
        deployer.setSaltPrefix("elsewhere");
        bytes memory initCode = type(MockPlainContract).creationCode;
        address predicted = IBaoFactory(factory).predictAddress(keccak256(abi.encodePacked("elsewhere::plain")));
        address elsewhere = makeAddr("elsewhere");
        DeploymentTypes.State memory state;
        vm.mockCall(factory, abi.encodeWithSelector(DEPLOY_SELECTOR), abi.encode(elsewhere));

        vm.expectRevert(
            abi.encodeWithSelector(
                FactoryDeployer.DeployedAtAnotherAddress.selector,
                "elsewhere::plain",
                predicted,
                elsewhere
            )
        );
        deployer.deployContractAndRecord(state, "plain", "*", initCode);
    }

    // ========== State Persistence Tests ==========

    function test_shouldPersistState_defaultFalseInTestContext() public view {
        // State files are a script-run artifact — under forge test the default declines persistence.
        assertFalse(deployer.shouldPersistState());
    }

    function test_shouldReport_defaultFalseInTestContext() public view {
        // The deploy's running commentary is a script-run artifact too: useful to an operator watching a
        // deploy, noise in a test that is only using the deploy to arrange a fixture.
        assertFalse(deployer.shouldReport());
    }

    function test_saveState_respectsShouldPersistState() public {
        // _shouldPersistState is false in test context, so saveState is a no-op (writes no files)
        DeploymentTypes.State memory state;
        state.network = "test";
        state.saltPrefix = "persist_test";
        state.baoFactory = deployer.baoFactory();

        // This should not revert even though we haven't set up file permissions
        deployer.saveState(state);
    }

    // ========== An implementation at its creation code's address ==========

    /// @dev The creation code of the mock implementation `value` makes: its contract's creation code and its argument.
    function _mockCreationCode(uint256 value) internal pure returns (bytes memory) {
        return abi.encodePacked(type(MockImplementationWithArgument).creationCode, abi.encode(value));
    }

    // A deploy creates an implementation where CREATE2 puts its creation code under a salt of zero, from the deployer a
    // test gives, the run contract itself; the code there is the one its argument makes; the deploy records it for its
    // proxy.
    function test_implementation_isCreatedAtTheAddressOfItsCreationCode() public {
        DeploymentTypes.State memory empty;
        (address impl, DeploymentTypes.State memory state) = deployer.deployMockImplementation(empty, "ETH::minter", 7);

        assertEq(
            impl,
            vm.computeCreate2Address(bytes32(0), keccak256(_mockCreationCode(7)), address(deployer)),
            "at its creation code's address"
        );
        assertEq(deployer.implementationAddress(_mockCreationCode(7)), impl, "as the deploy predicts it");
        assertEq(MockImplementationWithArgument(impl).VALUE(), 7, "the code its argument makes");
        assertEq(state.implementations.length, 1, "recorded");
        assertEq(state.implementations[0].proxy, "ETH::minter", "for its proxy");
        assertEq(state.implementations[0].implementation, impl, "at its address");
    }

    // A second deploy of the same creation code, its state recording the first, finds the implementation at its address
    // and creates nothing: the deployer's nonce, which each creation it makes advances, is unchanged. The record stays
    // one.
    function test_implementation_reusesCodeAlreadyAtItsAddress() public {
        DeploymentTypes.State memory empty;
        (address first, DeploymentTypes.State memory recorded) = deployer.deployMockImplementation(
            empty,
            "ETH::minter",
            7
        );
        uint64 nonce = vm.getNonce(address(deployer));

        (address second, DeploymentTypes.State memory state) = deployer.deployMockImplementation(
            recorded,
            "ETH::minter",
            7
        );

        assertEq(second, first, "the same implementation");
        assertEq(vm.getNonce(address(deployer)), nonce, "nothing created");
        assertEq(state.implementations.length, 1, "one record");
    }

    // Another constructor argument is another creation code: another implementation, at another address.
    function test_implementation_newCodeGetsANewAddress() public {
        DeploymentTypes.State memory empty;
        (address seven, DeploymentTypes.State memory recorded) = deployer.deployMockImplementation(
            empty,
            "ETH::minter",
            7
        );

        (address eight, DeploymentTypes.State memory state) = deployer.deployMockImplementation(
            recorded,
            "BTC::minter",
            8
        );

        assertNotEq(eight, seven, "another address");
        assertEq(MockImplementationWithArgument(eight).VALUE(), 8, "the code its argument makes");
        assertEq(state.implementations.length, 2, "two records");
    }

    // One implementation two proxies run, deployed for each, is created once and recorded once, for the fields their
    // keys share, `*` where they differ.
    function test_implementation_twoProxiesRecordItOnceForTheFieldsTheirKeysShare() public {
        DeploymentTypes.State memory empty;
        (address forEth, DeploymentTypes.State memory recorded) = deployer.deployMockImplementation(
            empty,
            "ETH::reservePool",
            7
        );

        (address forBtc, DeploymentTypes.State memory state) = deployer.deployMockImplementation(
            recorded,
            "BTC::reservePool",
            7
        );

        assertEq(forBtc, forEth, "one implementation");
        assertEq(state.implementations.length, 1, "one record");
        assertEq(state.implementations[0].proxy, "*::reservePool", "for every market's reserve pool");
    }

    // An implementation already at its address that the run's state does not record - created by another run, or by
    // anyone who sent its creation code - is not created again, and is recorded with the run's commit.
    function test_implementation_foundAtItsAddressIsRecordedWithTheRunsCommit() public {
        DeploymentTypes.State memory anotherRuns;
        (address found, ) = deployer.deployMockImplementation(anotherRuns, "ETH::minter", 7);
        uint64 nonce = vm.getNonce(address(deployer));

        DeploymentTypes.State memory empty;
        (address impl, DeploymentTypes.State memory state) = deployer.deployMockImplementation(empty, "ETH::minter", 7);

        assertEq(impl, found, "the implementation found");
        assertEq(vm.getNonce(address(deployer)), nonce, "nothing created");
        assertEq(state.implementations.length, 1, "recorded");
        assertEq(state.implementations[0].commit, deployer.sourceCommit(), "with the run's commit");
    }

    // A creation that lands elsewhere than the address the deploy predicted - as when forge creates through another
    // CREATE2 factory than the deploy names - is refused, naming both addresses.
    function test_requireCreatedAt_refusesAnImplementationCreatedElsewhere() public {
        address predicted = makeAddr("predicted");
        address created = makeAddr("created");

        vm.expectRevert(
            abi.encodeWithSelector(FactoryDeployer.ImplementationNotAtItsAddress.selector, predicted, created)
        );
        deployer.requireCreatedAt(predicted, created);
    }
}

/// @notice Deployer that forces persistence on — exercises _stateFileRead, _stateFileWrite, and
///         _saveState with actual file I/O (written under ./results per the test-output convention).
contract DefaultPersistenceDeployer is FactoryDeployer {
    function treasury() public pure override returns (address) {
        return address(0xdead);
    }

    function owner() public pure override returns (address) {
        return address(0xbeef);
    }

    function _shouldPersistState() internal pure override returns (bool) {
        return true;
    }

    function _shouldReport() internal pure override returns (bool) {
        return true;
    }

    function shouldReport() external pure returns (bool) {
        return _shouldReport();
    }

    function setSaltPrefix(string memory prefix) external {
        _setSaltPrefix(prefix);
    }

    function saveState(DeploymentTypes.State memory stateData) external {
        _saveState(stateData);
    }

    function stateFileRead() external view returns (string memory) {
        return _stateFileRead();
    }

    function stateFileWrite() external view returns (string memory) {
        return _stateFileWrite();
    }

    function sourceCommit() external view returns (string memory) {
        return _sourceCommit();
    }

    function shouldPersistState() external pure returns (bool) {
        return _shouldPersistState();
    }
}

/// @notice A DefaultPersistenceDeployer that writes its state to the path it is given, so a test can save without
///         setting DEPLOY_STATE_FILE_WRITE.
contract StateFileDeployer is DefaultPersistenceDeployer {
    string private _writePath;

    constructor(string memory writePath_) {
        _writePath = writePath_;
    }

    function _stateFileWrite() internal view override returns (string memory) {
        return _writePath;
    }
}

contract FactoryDeployerPersistenceTest is BaoTest {
    DefaultPersistenceDeployer internal deployer;

    /// @dev Written at the state file's path before saveState should replace it. The tracked copy from an earlier run
    ///      is always there, so only a replaced marker shows that this run wrote the file.
    string internal constant NOT_WRITTEN_BY_THIS_RUN =
        "the test wrote this before saveState; saveState did not replace it";

    function setUp() public {
        deployer = new DefaultPersistenceDeployer();
    }

    function test_shouldPersistState_overrideForcesPersistence() public view {
        assertTrue(deployer.shouldPersistState());
    }

    function test_shouldReport_overrideForcesReporting() public view {
        // The escape hatch for a test that is ABOUT the deploy rather than merely using it.
        assertTrue(deployer.shouldReport());
    }

    function test_stateFileRead_readsEnvVar() public {
        // by default the state file read is the one DEPLOY_STATE_FILE_READ names, which run-script sets. No test sets
        // the variable, so reading it fails, naming the variable read
        vm.expectRevert(bytes('vm.envString: environment variable "DEPLOY_STATE_FILE_READ" not found'));
        deployer.stateFileRead();
    }

    function test_stateFileWrite_readsEnvVar() public {
        // by default the state file written is the one DEPLOY_STATE_FILE_WRITE names, which run-script sets. No test
        // sets the variable, so reading it fails, naming the variable read
        vm.expectRevert(bytes('vm.envString: environment variable "DEPLOY_STATE_FILE_WRITE" not found'));
        deployer.stateFileWrite();
    }

    function test_sourceCommit_withTheVariableUnset_isEmpty() public view {
        // by default the commit recorded is the one DEPLOY_SOURCE_COMMIT names, which run-script sets, and "" names
        // none. No test sets the variable, so a deploy run outside run-script records no commit
        assertEq(deployer.sourceCommit(), "");
    }

    function test_saveState_writesToFile() public {
        // saveState writes the state to the file _stateFileWrite names
        string memory writePath = string.concat(vm.projectRoot(), "/results/test_state_write.json");
        DefaultPersistenceDeployer writer = new StateFileDeployer(writePath);
        DeploymentTypes.State memory state;
        state.network = "test";
        state.saltPrefix = "persist_test";
        state.baoFactory = address(0x123);

        // Pin timestamp and chainId so the output is stable for regression comparison.
        vm.warp(1);
        vm.chainId(31337);
        vm.writeFile(writePath, NOT_WRITTEN_BY_THIS_RUN);
        writer.saveState(state);

        assertNotEq(vm.readFile(writePath), NOT_WRITTEN_BY_THIS_RUN, "this run wrote the state file");
    }
}
