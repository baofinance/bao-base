// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {IERC5313} from "@openzeppelin/contracts/interfaces/IERC5313.sol";
import {IERC165} from "@openzeppelin/contracts/utils/introspection/IERC165.sol";
import {IBaoFactory} from "@bao-factory/IBaoFactory.sol";

import {BaoTest} from "@bao-test/BaoTest.sol";
import {DeploymentState} from "@bao-script/deployment/DeploymentState.sol";
import {DeploymentTypes} from "@bao-script/deployment/DeploymentTypes.sol";
import {HarborPauserDeploy} from "@bao-script/src/HarborPauserDeploy.sol";
import {harborPauser, HarborPauserNotDeployed, NotAHarborPauser} from "@bao-script/src/Pausers.sol";

/// @notice Answers ERC-165 true for `IERC165` alone: a contract that is no pauser.
contract AnswersERC165Alone is IERC165 {
    function supportsInterface(bytes4 interfaceId) external pure returns (bool) {
        return interfaceId == type(IERC165).interfaceId;
    }
}

/// @notice The pauser's builder, with its deploy exposed.
contract TestableHarborPauserDeploy is HarborPauserDeploy {
    function setSaltPrefix(string memory prefix) external {
        _setSaltPrefix(prefix);
    }

    /// @dev Returns the state the deploy recorded in: an external call's caller holds a copy of the state it passed.
    function deploy(
        DeploymentTypes.State memory state
    ) external returns (address pauser, DeploymentTypes.State memory recorded) {
        pauser = deployHarborPauser(state);
        recorded = state;
    }
}

/// @notice The pauser's deploy: where it puts the pauser, what it records, and the salt prefix it takes. And the
///         finder's answer on the same chain: before the deploy, after it, and with another contract at the address.
contract HarborPauserDeployTest is BaoTest {
    TestableHarborPauserDeploy internal deployer;
    address internal factory;

    /// @dev The finder, called from outside: `vm.expectRevert` takes the revert of an external call.
    function harborPauserFromOutside() external view returns (address) {
        return harborPauser();
    }

    function setUp() public {
        factory = _ensureBaoFactory();
        deployer = new TestableHarborPauserDeploy();
        vm.startPrank(IBaoFactory(factory).owner());
        IBaoFactory(factory).setOperator(address(deployer), 365 days);
        vm.stopPrank();
    }

    /// @dev The pauser is at the factory's address for the salt `harbor_v1::HarborPauser_v1`, and the code there is a
    ///      pauser the Harbor multisig owns.
    function test_deployHarborPauser_isAtTheAddressOfItsSalt() public {
        deployer.setSaltPrefix("harbor_v1");
        address expected = IBaoFactory(factory).predictAddress(
            keccak256(abi.encodePacked("harbor_v1::HarborPauser_v1"))
        );

        (address pauser, ) = deployer.deploy(DeploymentState.fresh("harbor_v1", "test"));

        assertEq(pauser, expected, "at the factory's address for the pauser's salt");
        assertEq(IERC5313(expected).owner(), HARBOR_MULTISIG, "the code there is a pauser the multisig owns");
    }

    /// @dev The finder's address for the pauser is the one the deploy puts it at.
    function test_harborPauser_isWhereTheDeployPutsIt() public {
        deployer.setSaltPrefix("harbor_v1");

        (address pauser, ) = deployer.deploy(DeploymentState.fresh("harbor_v1", "test"));

        assertEq(harborPauser(), pauser, "the finder's address for HarborPauser_v1");
    }

    /// @dev On a chain that holds the factory and no pauser, the finder refuses, with the address of the pauser's salt.
    function test_harborPauser_noPauserOnTheChain_reverts() public {
        address expected = IBaoFactory(factory).predictAddress(
            keccak256(abi.encodePacked("harbor_v1::HarborPauser_v1"))
        );

        vm.expectRevert(abi.encodeWithSelector(HarborPauserNotDeployed.selector, expected));
        this.harborPauserFromOutside();
    }

    /// @dev Where the address of the pauser's salt holds a contract that answers ERC-165 false for the pauser's
    ///      interface, the finder refuses, with that address.
    function test_harborPauser_anotherContractAtTheAddress_reverts() public {
        address expected = IBaoFactory(factory).predictAddress(
            keccak256(abi.encodePacked("harbor_v1::HarborPauser_v1"))
        );
        vm.etch(expected, address(new AnswersERC165Alone()).code);

        vm.expectRevert(abi.encodeWithSelector(NotAHarborPauser.selector, expected));
        this.harborPauserFromOutside();
    }

    /// @dev The state records the pauser as an implementation for every proxy, `*`, and records no proxy.
    function test_deployHarborPauser_recordsItForEveryProxy() public {
        deployer.setSaltPrefix("harbor_v1");

        (address pauser, DeploymentTypes.State memory state) = deployer.deploy(
            DeploymentState.fresh("harbor_v1", "test")
        );

        assertEq(state.implementations.length, 1, "one implementation recorded");
        assertEq(state.implementations[0].implementation, pauser, "the pauser");
        assertEq(state.implementations[0].proxy, "*", "for every proxy");
        assertEq(state.proxies.length, 0, "no proxy recorded");
    }

    /// @dev The state records the salt string the factory created the pauser under.
    function test_deployHarborPauser_recordsItsSalt() public {
        deployer.setSaltPrefix("harbor_v1");

        (, DeploymentTypes.State memory state) = deployer.deploy(DeploymentState.fresh("harbor_v1", "test"));

        assertEq(state.implementations[0].salt, "harbor_v1::HarborPauser_v1", "the pauser's salt");
    }

    /// @dev A run under another salt prefix is refused by name, with both prefixes: the pauser's address is the one
    ///      salt's alone.
    function test_deployHarborPauser_underAnotherSaltPrefix_reverts() public {
        deployer.setSaltPrefix("bao_v1");
        DeploymentTypes.State memory state = DeploymentState.fresh("bao_v1", "test");

        vm.expectRevert(
            abi.encodeWithSelector(HarborPauserDeploy.NotThePausersSaltPrefix.selector, "bao_v1", "harbor_v1")
        );
        deployer.deploy(state);
    }
}
