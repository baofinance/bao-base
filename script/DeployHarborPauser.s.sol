// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {Script} from "forge-std/Script.sol";

import {HarborPauserDeploy} from "@bao-script/src/HarborPauserDeploy.sol";

/// @notice Deploys `HarborPauser_v1` through the factory, at the address of `harbor_v1::HarborPauser_v1`, on the
///         network run-script is given (`HarborPauserDeploy`). The same address on each chain the factory is on.
///         Run: `./run run-script script/DeployHarborPauser.s.sol --salt harbor_v1 --network <network>
///         --broadcast`, with `--account <keystore account>` on a network and `--local` on a local node.
contract DeployHarborPauser is Script, HarborPauserDeploy {
    /// @dev The run is broadcast from the script's sender, for the network run-script names in `NETWORK`.
    function build() internal override {
        vm.startBroadcast();
        deployHarborPauserRun(vm.envString("NETWORK"));
        vm.stopBroadcast();
    }
}
