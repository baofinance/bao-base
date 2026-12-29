// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {LibString} from "@solady/utils/LibString.sol";

import {HarborPauser_v1, HARBOR_MULTISIG} from "@bao/HarborPauser_v1.sol";
import {Deployer} from "@bao-script/deployment/Deployer.sol";
import {DeploymentState} from "@bao-script/deployment/DeploymentState.sol";
import {DeploymentTypes} from "@bao-script/deployment/DeploymentTypes.sol";
import {HARBOR_PAUSER_SALT_PREFIX} from "@bao-script/src/Pausers.sol";

/// @title HarborPauserDeploy
/// @notice Deploys `HarborPauser_v1` through the factory, at the address its salt gives, and records it as an
///         implementation for every proxy (`*`): a proxy is paused by an upgrade to it.
abstract contract HarborPauserDeploy is Deployer {
    /// @notice The run's salt prefix is `saltPrefix`, and `HarborPauser_v1` is deployed under `pausersSaltPrefix`
    ///         alone.
    error NotThePausersSaltPrefix(string saltPrefix, string pausersSaltPrefix);

    /// @notice The pauser's run: the state of `network`, the pauser deployed into it at the address of
    ///         `HARBOR_PAUSER_SALT_PREFIX` and the contract's name, recorded for every proxy, and the state saved.
    /// @dev The deploy comes from the account the factory must accept (`deployerOwner`).
    function deployHarborPauserRun(string memory network) internal returns (address pauser) {
        if (!LibString.eq(saltPrefix(), HARBOR_PAUSER_SALT_PREFIX)) {
            revert NotThePausersSaltPrefix(saltPrefix(), HARBOR_PAUSER_SALT_PREFIX);
        }
        _reportRun(type(HarborPauser_v1).name, saltPrefix(), network);
        DeploymentTypes.State memory state = _shouldPersistState()
            ? DeploymentState.load(_stateFileRead(), saltPrefix(), network)
            : DeploymentState.fresh(saltPrefix(), network);
        state.baoFactory = baoFactory();
        pauser = _deployContractAndRecord(state, type(HarborPauser_v1).name, "*", type(HarborPauser_v1).creationCode);
        _reportDetail(type(HarborPauser_v1).name, pauser);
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
