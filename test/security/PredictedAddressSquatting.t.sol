// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {MockHarborOwnable} from "@bao-test/deployment/FactoryDeployer.t.sol";
import {DeployRunSecurityTest, DeployRunThroughFactory} from "@bao-test/security/DeployRunSecurityTest.sol";
import {SquattersContract} from "@bao-test/security/attackers/SquattersContract.sol";
import {IBaoFactory} from "@bao-factory/IBaoFactory.sol";
import {DeploymentTypes} from "@bao-script/deployment/DeploymentTypes.sol";
import {FactoryDeployer} from "@bao-script/deployment/FactoryDeployer.sol";
import {CREATE3} from "@solady/utils/CREATE3.sol";

/// @notice A CREATE3 factory with no access check: it deploys for any caller, at the address the salt gives. It has
///         the two deployment functions of bao's factory, `deploy` and `predictAddress`.
contract FactoryOpenToAnyCaller {
    function deploy(bytes calldata initCode, bytes32 salt) external returns (address deployed) {
        deployed = CREATE3.deployDeterministic(initCode, salt);
    }

    function predictAddress(bytes32 salt) external view returns (address predicted) {
        predicted = CREATE3.predictDeterministicAddress(salt);
    }
}

/// @title A predicted address taken before its deployment
/// @notice THE ISSUE. Contracts are wired to each other by predicted address: a contract is built with the address
///         its partner will have, before the partner is deployed (bao-base's `.claude/rules/solidity.md`, "Wire
///         related contracts by predicted address"). The address follows from the factory and the salt alone,
///         not from the code and not from who asks. So whoever makes the factory deploy first at a salt puts its
///         own contract at the address every partner trusts. The salts are no secret: they are the salt prefix
///         and the proxy's name.
///
///         THE DEFENSE. Three parts.
///         - bao's factory deploys only for its owner and for an operator the owner has listed, until that
///           operator's allowance ends (`BaoFactory_v1._onlyOwnerOrOperator`). A removed operator is refused at
///           once.
///         - A salt deploys once. A second deployment at it fails, whoever asks, so nothing replaces a contract at
///           a wired address.
///         - A current operator is trusted: it can take any salt, another run's included. That is the bound. A
///           deploy run does not adopt a contract it did not deploy: it refuses, by name, a salt whose address holds
///           code (`FactoryDeployer.AddressHoldsCode`), and the run stops.
///
///         THE TESTS. The first is the control, on a factory with no access check: a stranger takes a predicted
///         address, and the intended deployment there fails. The next three send bao's factory the same call:
///         from a stranger, from an operator at the end of its allowance, and from a removed operator. The last
///         two are a current operator's: a deployment at a salt the run used, and one at a salt the run uses next.
contract PredictedAddressSquattingTest is DeployRunSecurityTest {
    string private constant SALT_PREFIX = "squatting";
    string private constant PROXY_ID = "victim";
    uint256 private constant OPERATOR_ALLOWANCE = 1 days;

    /// @dev The gas given to a deployment at a taken salt. Such a deployment burns the gas it is given, and a test
    ///      has no limit of its own, where a transaction has one.
    uint256 private constant TRANSACTION_GAS = 10_000_000;

    address private stranger = makeAddr("stranger");
    address private operator = makeAddr("operator");

    /// @dev The salt a run with `SALT_PREFIX` uses for `PROXY_ID`: the prefix, "::" and the proxy's name, hashed.
    bytes32 private salt = keccak256(abi.encodePacked(SALT_PREFIX, "::", PROXY_ID));

    /// @dev The creation code of the contract `squatter` leaves at an address.
    function _squattersCode(address squatter) private pure returns (bytes memory) {
        return abi.encodePacked(type(SquattersContract).creationCode, abi.encode(squatter));
    }

    /// @dev The factory's owner lists `operator` for `OPERATOR_ALLOWANCE`.
    function _listTheOperator(address factory) private {
        address factoryOwner = IBaoFactory(factory).owner();
        vm.startPrank(factoryOwner);
        IBaoFactory(factory).setOperator(operator, OPERATOR_ALLOWANCE);
        vm.stopPrank();
    }

    // ───────── The factory with no access check ─────────

    /// On a factory that deploys for any caller, a stranger puts its contract at a predicted address, and the
    /// deployment that was meant to be there fails.
    function test_aFactoryOpenToAnyCaller_letsAStrangerTakeAPredictedAddress() public {
        address openFactory = address(new FactoryOpenToAnyCaller());
        address predicted = IBaoFactory(openFactory).predictAddress(salt);
        bytes memory squattersCode = _squattersCode(stranger);

        vm.startPrank(stranger);
        address taken = IBaoFactory(openFactory).deploy(squattersCode, salt);
        vm.stopPrank();

        assertEq(taken, predicted, "the stranger's deployment is at the predicted address");
        assertEq(SquattersContract(predicted).SQUATTER(), stranger, "which runs the stranger's contract");

        bytes memory intendedCode = type(MockHarborOwnable).creationCode;
        vm.expectRevert(CREATE3.DeploymentFailed.selector);
        IBaoFactory(openFactory).deploy{gas: TRANSACTION_GAS}(intendedCode, salt);
    }

    // ───────── bao's factory, sent the same call ─────────

    /// bao's factory refuses a stranger, and the predicted address stays empty.
    function test_aStranger_cannotDeployAtAPredictedAddress() public {
        address factory = _ensureBaoFactory();
        address predicted = IBaoFactory(factory).predictAddress(salt);
        bytes memory squattersCode = _squattersCode(stranger);

        vm.startPrank(stranger);
        vm.expectRevert(IBaoFactory.Unauthorized.selector);
        IBaoFactory(factory).deploy(squattersCode, salt);
        vm.stopPrank();

        assertEq(predicted.code.length, 0, "the predicted address holds no code");
    }

    /// bao's factory refuses an operator from the second its allowance ends.
    function test_anOperatorAtItsExpiry_cannotDeployAtAPredictedAddress() public {
        address factory = _ensureBaoFactory();
        address predicted = IBaoFactory(factory).predictAddress(salt);
        bytes memory squattersCode = _squattersCode(operator);
        _listTheOperator(factory);
        vm.warp(block.timestamp + OPERATOR_ALLOWANCE);

        vm.startPrank(operator);
        vm.expectRevert(IBaoFactory.Unauthorized.selector);
        IBaoFactory(factory).deploy(squattersCode, salt);
        vm.stopPrank();

        assertEq(predicted.code.length, 0, "the predicted address holds no code");
    }

    /// bao's factory refuses an operator its owner removed, though the allowance it was given has not ended.
    function test_aRemovedOperator_cannotDeployAtAPredictedAddress() public {
        address factory = _ensureBaoFactory();
        address predicted = IBaoFactory(factory).predictAddress(salt);
        bytes memory squattersCode = _squattersCode(operator);
        _listTheOperator(factory);
        address factoryOwner = IBaoFactory(factory).owner();
        vm.startPrank(factoryOwner);
        IBaoFactory(factory).setOperator(operator, 0);
        vm.stopPrank();

        vm.startPrank(operator);
        vm.expectRevert(IBaoFactory.Unauthorized.selector);
        IBaoFactory(factory).deploy(squattersCode, salt);
        vm.stopPrank();

        assertEq(predicted.code.length, 0, "the predicted address holds no code");
    }

    // ───────── A current operator ─────────

    /// A salt deploys once: a current operator's deployment at the salt a run used fails, and the run's proxy is as
    /// the run left it.
    function test_anAddressTheRunDeployed_cannotBeDeployedAgain() public {
        address factory = _ensureBaoFactory();
        (DeployRunThroughFactory run, DeploymentTypes.State memory state) = _deployRunThrough(factory, SALT_PREFIX);
        address implementation = address(new MockHarborOwnable());
        address proxy = run.deployProxyAndRecord(
            state,
            PROXY_ID,
            implementation,
            abi.encodeCall(MockHarborOwnable.initialize, (address(run), finalOwner, 123))
        );
        assertEq(proxy, IBaoFactory(factory).predictAddress(salt), "the run deployed at the salt's address");
        bytes memory proxyCode = proxy.code;
        bytes memory squattersCode = _squattersCode(operator);
        _listTheOperator(factory);

        vm.startPrank(operator);
        vm.expectRevert(CREATE3.DeploymentFailed.selector);
        IBaoFactory(factory).deploy{gas: TRANSACTION_GAS}(squattersCode, salt);
        vm.stopPrank();

        assertEq(proxy.code, proxyCode, "the address still runs the run's proxy");
        assertEq(_implementationOf(proxy), implementation, "on the implementation the run gave it");
    }

    /// The bound: a current operator takes the salt a run uses next. The run refuses the address, which holds code,
    /// so it stops and adopts nothing it did not deploy.
    function test_aCurrentOperatorTakingAPredictedAddress_stopsTheRun() public {
        address factory = _ensureBaoFactory();
        (DeployRunThroughFactory run, DeploymentTypes.State memory state) = _deployRunThrough(factory, SALT_PREFIX);
        address predicted = IBaoFactory(factory).predictAddress(salt);
        bytes memory squattersCode = _squattersCode(operator);
        _listTheOperator(factory);

        vm.startPrank(operator);
        address taken = IBaoFactory(factory).deploy(squattersCode, salt);
        vm.stopPrank();
        assertEq(taken, predicted, "a current operator's deployment is at the predicted address");

        address implementation = address(new MockHarborOwnable());
        bytes memory initialization = abi.encodeCall(MockHarborOwnable.initialize, (address(run), finalOwner, 123));
        vm.expectRevert(
            abi.encodeWithSelector(
                FactoryDeployer.AddressHoldsCode.selector,
                string.concat(SALT_PREFIX, "::", PROXY_ID),
                predicted
            )
        );
        run.deployProxyAndRecord(state, PROXY_ID, implementation, initialization);

        assertEq(SquattersContract(predicted).SQUATTER(), operator, "the address runs the operator's contract");
    }
}
