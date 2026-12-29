// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {IERC1822Proxiable} from "@openzeppelin/contracts/interfaces/draft-IERC1822.sol";
import {IERC5313} from "@openzeppelin/contracts/interfaces/IERC5313.sol";
import {IERC165} from "@openzeppelin/contracts/utils/introspection/IERC165.sol";
import {UUPSUpgradeable} from "@openzeppelin/contracts-upgradeable/proxy/utils/UUPSUpgradeable.sol";
import {LibClone} from "@solady/utils/LibClone.sol";

import {BaoTest} from "@bao-test/BaoTest.sol";
import {HarborPauserTestDeployRun} from "@bao-test/HarborPauserTestDeployRun.sol";
import {IHarborFixedOwnable} from "@bao/interfaces/IHarborFixedOwnable.sol";
import {IHarborPauser_v1} from "@bao/interfaces/IHarborPauser_v1.sol";
import {HARBOR_PAUSER_SALT_PREFIX} from "@bao-script/src/Pausers.sol";

/// @notice A UUPS contract with a value its owner sets: what a proxy runs before it is paused and after it is
///         restored.
contract MockFunctionalContract is UUPSUpgradeable {
    error Unauthorized();

    uint256 private _value;
    address private immutable _OWNER;

    event ValueSet(uint256 oldValue, uint256 newValue);

    constructor(address owner_) {
        _OWNER = owner_;
    }

    function initialize(uint256 initialValue) external {
        _value = initialValue;
    }

    function owner() public view returns (address) {
        return _OWNER;
    }

    modifier onlyOwner() {
        if (msg.sender != _OWNER) {
            revert Unauthorized();
        }
        _;
    }

    function value() external view returns (uint256) {
        return _value;
    }

    function setValue(uint256 newValue) external onlyOwner {
        uint256 oldValue = _value;
        _value = newValue;
        emit ValueSet(oldValue, newValue);
    }

    function doSomething() external pure returns (string memory) {
        return "functional";
    }

    function _authorizeUpgrade(address) internal override onlyOwner {}
}

/// @notice `HarborPauser_v1`, put on the chain by its deploy run: what it answers itself, and a proxy paused by an
///         upgrade to it and restored by an upgrade back to the contract it ran.
contract HarborPauserTest is BaoTest {
    /// @dev The pauser, where its deploy run put it.
    address internal pauser;
    address internal factory;

    /// @dev A functional contract the Harbor multisig owns, and a proxy on it holding the value 42.
    address internal functional;
    address internal proxy;

    address internal user;

    function setUp() public {
        HarborPauserTestDeployRun run = new HarborPauserTestDeployRun(HARBOR_PAUSER_SALT_PREFIX, "test");
        factory = run.ensureFactory();
        pauser = run.deploy();

        functional = address(new MockFunctionalContract(HARBOR_MULTISIG));
        proxy = LibClone.deployERC1967(functional);
        MockFunctionalContract(proxy).initialize(42);

        user = makeAddr("user");
    }

    /// @dev The deployed pauser holds code, is owned by the Harbor multisig, and answers ERC-165 true for `IERC165`
    ///      and `IHarborFixedOwnable`.
    function test_deployHarborPauserViaBaoFactory() public view {
        assertGt(pauser.code.length, 0, "Pauser should be deployed");
        assertEq(IERC5313(pauser).owner(), HARBOR_MULTISIG, "Owner should be the Harbor multisig");
        assertTrue(IERC165(pauser).supportsInterface(type(IERC165).interfaceId), "Should support IERC165");
        assertTrue(
            IERC165(pauser).supportsInterface(type(IHarborFixedOwnable).interfaceId),
            "Should support IHarborFixedOwnable"
        );
    }

    /// @dev The pauser's owner is the Harbor multisig, written into its code, and not the factory that created it.
    function test_pauserOwnerIsHardcodedNotFactory() public view {
        assertEq(IERC5313(pauser).owner(), HARBOR_MULTISIG);
        assertNotEq(IERC5313(pauser).owner(), factory);
    }

    /// @dev A call of a function the pauser does not have reverts `Paused`.
    function test_pauserRevertsAllCalls() public {
        vm.expectRevert(
            abi.encodeWithSelector(
                IHarborPauser_v1.Paused.selector,
                "Contract is paused and all functions are disabled"
            )
        );
        MockFunctionalContract(pauser).value();
    }

    /// @dev A proxy the pauser pauses answers ERC-165 true for the pauser's interface, so a caller that asks a
    ///      contract for the interface it reads tells a paused one from the others.
    function test_supportsInterface_answersIHarborPauser_v1() public {
        vm.startPrank(HARBOR_MULTISIG);
        UUPSUpgradeable(proxy).upgradeToAndCall(pauser, "");
        vm.stopPrank();

        assertTrue(IERC165(proxy).supportsInterface(type(IHarborPauser_v1).interfaceId));
    }

    /// @dev A proxy the pauser pauses answers ERC-165 true for each interface the pauser inherits, and false for an id
    ///      that is none of theirs. The pauser's fallback, which refuses every call of a function the pauser lacks,
    ///      does not take the question.
    function test_supportsInterface_trueForItsInterfaces_falseForAnother() public {
        vm.startPrank(HARBOR_MULTISIG);
        UUPSUpgradeable(proxy).upgradeToAndCall(pauser, "");
        vm.stopPrank();

        assertTrue(IERC165(proxy).supportsInterface(type(IHarborPauser_v1).interfaceId), "IHarborPauser_v1");
        // `IHarborFixedOwnable` declares `owner()` alone, as `IERC5313` does: the two have one id.
        assertTrue(IERC165(proxy).supportsInterface(type(IHarborFixedOwnable).interfaceId), "IHarborFixedOwnable");
        assertTrue(IERC165(proxy).supportsInterface(type(IERC5313).interfaceId), "IERC5313");
        assertTrue(IERC165(proxy).supportsInterface(type(IERC1822Proxiable).interfaceId), "IERC1822Proxiable");
        assertTrue(IERC165(proxy).supportsInterface(type(IERC165).interfaceId), "IERC165");
        assertFalse(IERC165(proxy).supportsInterface(0xdeadbeef), "an id that is no interface of the pauser");
    }

    /// @dev A proxy the pauser pauses answers `paused()` true.
    function test_paused_isTrue() public {
        vm.startPrank(HARBOR_MULTISIG);
        UUPSUpgradeable(proxy).upgradeToAndCall(pauser, "");
        vm.stopPrank();

        assertTrue(IHarborPauser_v1(proxy).paused());
    }

    /// @dev An upgrade of a proxy to the pauser refuses each of the proxy's own calls with `Paused`, and still answers
    ///      its owner. An upgrade back restores the calls, with the value the proxy held before the pause.
    function test_pauseAndUnpauseViaProxyUpgrade() public {
        assertEq(MockFunctionalContract(functional).owner(), HARBOR_MULTISIG);
        assertEq(MockFunctionalContract(proxy).value(), 42, "Initial value should be set");
        assertEq(MockFunctionalContract(proxy).doSomething(), "functional", "Should be functional");

        vm.startPrank(HARBOR_MULTISIG);
        MockFunctionalContract(proxy).setValue(100);
        vm.stopPrank();
        assertEq(MockFunctionalContract(proxy).value(), 100, "Value should be updated");

        // The pause: the multisig upgrades the proxy to the pauser.
        vm.startPrank(HARBOR_MULTISIG);
        UUPSUpgradeable(proxy).upgradeToAndCall(pauser, "");
        vm.stopPrank();

        vm.expectRevert(
            abi.encodeWithSelector(
                IHarborPauser_v1.Paused.selector,
                "Contract is paused and all functions are disabled"
            )
        );
        MockFunctionalContract(proxy).value();

        vm.expectRevert(
            abi.encodeWithSelector(
                IHarborPauser_v1.Paused.selector,
                "Contract is paused and all functions are disabled"
            )
        );
        MockFunctionalContract(proxy).doSomething();

        vm.startPrank(HARBOR_MULTISIG);
        vm.expectRevert(
            abi.encodeWithSelector(
                IHarborPauser_v1.Paused.selector,
                "Contract is paused and all functions are disabled"
            )
        );
        MockFunctionalContract(proxy).setValue(200);
        vm.stopPrank();

        // The pauser has `owner()`, so the paused proxy answers it.
        assertEq(IERC5313(proxy).owner(), HARBOR_MULTISIG, "Owner should still be accessible");

        // The restore: the multisig upgrades the proxy back to the functional contract.
        vm.startPrank(HARBOR_MULTISIG);
        UUPSUpgradeable(proxy).upgradeToAndCall(functional, "");
        vm.stopPrank();

        // The proxy's storage holds its value across both upgrades.
        assertEq(MockFunctionalContract(proxy).value(), 100, "Value should be preserved from before pause");
        assertEq(MockFunctionalContract(proxy).doSomething(), "functional", "Should be functional again");

        vm.startPrank(HARBOR_MULTISIG);
        MockFunctionalContract(proxy).setValue(300);
        vm.stopPrank();
        assertEq(MockFunctionalContract(proxy).value(), 300, "Value should be updated after unpause");
    }

    /// @dev A paused proxy refuses another account's upgrade with `Unauthorized`, and takes the Harbor multisig's.
    function test_onlyOwnerCanUnpause() public {
        vm.startPrank(HARBOR_MULTISIG);
        UUPSUpgradeable(proxy).upgradeToAndCall(pauser, "");
        vm.stopPrank();

        vm.startPrank(user);
        vm.expectRevert(IHarborFixedOwnable.Unauthorized.selector);
        UUPSUpgradeable(proxy).upgradeToAndCall(functional, "");
        vm.stopPrank();

        vm.startPrank(HARBOR_MULTISIG);
        UUPSUpgradeable(proxy).upgradeToAndCall(functional, "");
        vm.stopPrank();

        assertEq(MockFunctionalContract(proxy).doSomething(), "functional");
    }
}
