// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {IBaoFactory} from "@bao-factory/IBaoFactory.sol";

/// @notice Acts on a deployed contract in a front-runner's place: after the transaction that deployed it, and before
///         the deployer's next transaction.
interface IFrontRunner {
    function strike(address deployed) external;
}

/// @title FrontRunningFactory
/// @notice The factory as a deploy run meets it while a front-runner follows the run. Each deployment is the real
///         factory's, and the front-runner acts on the deployed contract before the run's next call.
/// @dev A deploy run sends each factory deployment as a transaction of its own. So the state a front-runner's
///      transaction finds is the state the deployment call returns in, which is where this contract lets the
///      front-runner act. The run's `baoFactory()` names this contract. The real factory lists it as an operator,
///      because it sends the deployments.
contract FrontRunningFactory is IBaoFactory {
    address private immutable _FACTORY;
    address private immutable _FRONT_RUNNER;

    constructor(address factory, address frontRunner) {
        _FACTORY = factory;
        _FRONT_RUNNER = frontRunner;
    }

    /// @inheritdoc IBaoFactory
    function owner() external view returns (address) {
        return IBaoFactory(_FACTORY).owner();
    }

    /// @inheritdoc IBaoFactory
    function setOperator(address operator_, uint256 delay) external {
        IBaoFactory(_FACTORY).setOperator(operator_, delay);
    }

    /// @inheritdoc IBaoFactory
    function operatorAt(uint256 index) external view returns (address operator, uint256 expiry) {
        return IBaoFactory(_FACTORY).operatorAt(index);
    }

    /// @inheritdoc IBaoFactory
    function isCurrentOperator(address addr) external view returns (bool) {
        return IBaoFactory(_FACTORY).isCurrentOperator(addr);
    }

    /// @inheritdoc IBaoFactory
    function deploy(bytes calldata initCode, bytes32 salt) external returns (address deployed) {
        deployed = IBaoFactory(_FACTORY).deploy(initCode, salt);
        IFrontRunner(_FRONT_RUNNER).strike(deployed);
    }

    /// @inheritdoc IBaoFactory
    function deploy(uint256 value, bytes calldata initCode, bytes32 salt) external payable returns (address deployed) {
        deployed = IBaoFactory(_FACTORY).deploy{value: msg.value}(value, initCode, salt);
        IFrontRunner(_FRONT_RUNNER).strike(deployed);
    }

    /// @inheritdoc IBaoFactory
    function predictAddress(bytes32 salt) external view returns (address predicted) {
        return IBaoFactory(_FACTORY).predictAddress(salt);
    }
}
