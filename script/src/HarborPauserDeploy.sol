// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {Vm} from "forge-std/Vm.sol";
import {LibString} from "@solady/utils/LibString.sol";

import {HarborPauser_v1, HARBOR_MULTISIG} from "@bao/HarborPauser_v1.sol";
import {Deployer} from "@bao-script/deployment/Deployer.sol";
import {DeploymentState} from "@bao-script/deployment/DeploymentState.sol";
import {DeploymentTypes} from "@bao-script/deployment/DeploymentTypes.sol";

/// @dev The salt prefix `HarborPauser_v1` is deployed under. With the contract's name as the key it gives the
///      pauser's address, `harbor_v1::HarborPauser_v1`'s, the same on each chain the factory is on.
string constant HARBOR_PAUSER_SALT_PREFIX = "harbor_v1";

/// @title HarborPauserDeploy
/// @notice Deploys `HarborPauser_v1` through the factory, at the address its salt gives, and records it as an
///         implementation for every proxy (`*`): a proxy is paused by an upgrade to it.
/// @dev The run reads its network from `NETWORK`, which run-script sets, and saves that network's state file of the
///      pauser's salt prefix.
abstract contract HarborPauserDeploy is Deployer {
    Vm private constant vm = Vm(address(uint160(uint256(keccak256("hevm cheat code")))));

    /// @notice The run's salt prefix is `saltPrefix`, and `HarborPauser_v1` is deployed under `pausersSaltPrefix`
    ///         alone.
    error NotThePausersSaltPrefix(string saltPrefix, string pausersSaltPrefix);

    /// @notice Deploys the pauser at the address of `HARBOR_PAUSER_SALT_PREFIX` and the contract's name, and records
    ///         it in `state` for every proxy.
    function deployHarborPauser(DeploymentTypes.State memory state) internal returns (address pauser) {
        if (!LibString.eq(saltPrefix(), HARBOR_PAUSER_SALT_PREFIX)) {
            revert NotThePausersSaltPrefix(saltPrefix(), HARBOR_PAUSER_SALT_PREFIX);
        }
        pauser = _deployContract(type(HarborPauser_v1).name, type(HarborPauser_v1).creationCode);
        _reportDetail(type(HarborPauser_v1).name, pauser);
        _recordImplementation(state, "*", pauser);
    }

    /// @notice The run: the network's state, the pauser deployed into it, and the state saved. The deploy is broadcast
    ///         from the run's sender, the account the factory must accept (`deployerOwner`).
    function build() internal override {
        string memory network = vm.envString("NETWORK");
        _reportRun(type(HarborPauser_v1).name, saltPrefix(), network);
        DeploymentTypes.State memory state = _shouldPersistState()
            ? DeploymentState.load(_stateFileRead(), saltPrefix(), network)
            : DeploymentState.fresh(saltPrefix(), network);
        state.baoFactory = baoFactory();
        vm.startBroadcast();
        deployHarborPauser(state);
        vm.stopBroadcast();
        _saveState(state);
        _reportRunComplete(type(HarborPauser_v1).name);
    }

    /// @notice The pauser's owner, the Harbor multisig, written into its code.
    function owner() public pure override returns (address) {
        return HARBOR_MULTISIG;
    }

    /// @notice Harbor's treasury, the Harbor multisig.
    function treasury() public pure override returns (address) {
        return HARBOR_MULTISIG;
    }
}
