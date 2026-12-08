// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {BaoTest} from "@bao-test/BaoTest.sol";
import {TestableFactoryDeployer} from "@bao-test/deployment/FactoryDeployer.t.sol";
import {DeploymentTypes} from "@bao-script/deployment/DeploymentTypes.sol";
import {IBaoFactory} from "@bao-factory/IBaoFactory.sol";
import {ERC1967Utils} from "@openzeppelin/contracts/proxy/ERC1967/ERC1967Utils.sol";

/// @notice A deploy run that sends its factory deployments to the contract it is given.
contract DeployRunThroughFactory is TestableFactoryDeployer {
    address private immutable _FACTORY_THE_RUN_CALLS;

    constructor(
        address treasury_,
        address owner_,
        address factoryTheRunCalls
    ) TestableFactoryDeployer(treasury_, owner_) {
        _FACTORY_THE_RUN_CALLS = factoryTheRunCalls;
    }

    function baoFactory() public view override returns (address) {
        return _FACTORY_THE_RUN_CALLS;
    }
}

/// @notice The base of a security test that attacks a deploy run: bao-base's `FactoryDeployer`, deploying through
///         the real factory.
abstract contract DeployRunSecurityTest is BaoTest {
    address internal finalOwner = makeAddr("finalOwner");

    /// @dev A deploy run whose factory deployments go to `factoryTheRunCalls`: the real factory, or a contract
    ///      that stands in front of it and passes them on. The real factory lists the run as an operator, which
    ///      the run checks. It lists a contract in front of it too, because that contract sends the deployments.
    function _deployRunThrough(
        address factoryTheRunCalls,
        string memory saltPrefix
    ) internal returns (DeployRunThroughFactory run, DeploymentTypes.State memory state) {
        address factory = _ensureBaoFactory();
        run = new DeployRunThroughFactory(makeAddr("treasury"), finalOwner, factoryTheRunCalls);
        vm.startPrank(IBaoFactory(factory).owner());
        IBaoFactory(factory).setOperator(address(run), 365 days);
        if (factoryTheRunCalls != factory) {
            IBaoFactory(factory).setOperator(factoryTheRunCalls, 365 days);
        }
        vm.stopPrank();
        run.setSaltPrefix(saltPrefix);
        state.network = "test";
        state.saltPrefix = saltPrefix;
        state.baoFactory = factoryTheRunCalls;
    }

    /// @dev The address the factory gives the proxy that a run with `saltPrefix` deploys as `proxyId`.
    function _predictedProxy(string memory saltPrefix, string memory proxyId) internal returns (address) {
        return IBaoFactory(_ensureBaoFactory()).predictAddress(keccak256(abi.encodePacked(saltPrefix, "::", proxyId)));
    }

    /// @dev What the proxy's ERC-1967 implementation slot holds.
    function _implementationOf(address proxy) internal view returns (address) {
        return address(uint160(uint256(vm.load(proxy, ERC1967Utils.IMPLEMENTATION_SLOT))));
    }
}
