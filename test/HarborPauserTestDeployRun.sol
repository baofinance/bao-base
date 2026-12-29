// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {Script} from "forge-std/Script.sol";

import {BaoFactoryTestLib} from "@bao-test/BaoFactoryTestLib.sol";
import {DeploymentTypes} from "@bao-script/deployment/DeploymentTypes.sol";
import {HarborPauserDeploy} from "@bao-script/src/HarborPauserDeploy.sol";

/// @notice The pauser's deploy run, held by a test: `HarborPauserDeploy`'s own run, with what a test needs of it. The
///         factory made usable, the run started from outside, and the state it saved.
/// @dev A test holds one, `new HarborPauserTestDeployRun(HARBOR_PAUSER_SALT_PREFIX, "test")`, calls `ensureFactory()`
///      and then `deploy()`. The salt prefix and the network are what the run is, so they are the constructor's, and
///      no call's.
///
///      `Script` marks it, for forge, as code that tests run and nothing deploys.
contract HarborPauserTestDeployRun is Script, HarborPauserDeploy {
    /// @notice `savedState` was asked for before the run saved a state.
    error NoStateSaved();

    /// @dev Set once, in the constructor: a string cannot be immutable.
    string private _network;

    /// @dev The state the run saved, ABI-encoded: a struct that holds arrays of structs is not copied to storage. A
    ///      record of the run, which nothing in the run reads.
    bytes private _savedState;

    constructor(string memory saltPrefix_, string memory network_) {
        _setSaltPrefix(saltPrefix_);
        _network = network_;
    }

    /// @notice Deploys the singleton BaoFactory where the chain lacks it, and makes this run one of its operators: the
    ///         run is what calls `factory.deploy`.
    /// @dev `BaoFactoryTestLib.ensureBaoFactory` is `internal`, so `address(this)` there is this run. Call it after a
    ///      fork is selected: a switch of fork leaves the registration behind.
    function ensureFactory() public returns (address factory) {
        return BaoFactoryTestLib.ensureBaoFactory();
    }

    /// @notice Runs the deploy: the public face of `deployHarborPauserRun`, which is `internal`.
    function deploy() public returns (address pauser) {
        pauser = deployHarborPauserRun(_network);
    }

    /// @notice The state the run saved.
    function savedState() public view returns (DeploymentTypes.State memory) {
        if (_savedState.length == 0) {
            revert NoStateSaved();
        }
        return abi.decode(_savedState, (DeploymentTypes.State));
    }

    /// @dev Keeps the state the run saves, then saves it as the run does.
    function _saveState(DeploymentTypes.State memory stateData) internal override {
        _savedState = abi.encode(stateData);
        super._saveState(stateData);
    }
}
