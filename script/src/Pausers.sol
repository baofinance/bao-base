// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {Vm, VmSafe} from "forge-std/Vm.sol";
import {stdJson} from "forge-std/StdJson.sol";
import {LibString} from "@solady/utils/LibString.sol";
import {BaoFactoryBytecode} from "@bao-factory/BaoFactoryBytecode.sol";
import {IBaoFactory} from "@bao-factory/IBaoFactory.sol";

import {HarborPauser_v1} from "@bao/HarborPauser_v1.sol";
import {IHarborPauser_v1} from "@bao/interfaces/IHarborPauser_v1.sol";
import {SaltString} from "@bao/SaltString.sol";

/// @dev The salt prefix `HarborPauser_v1` is deployed under. With the contract's name as the key it gives the
///      pauser's address, `harbor_v1::HarborPauser_v1`'s, the same on each chain the factory is on.
string constant HARBOR_PAUSER_SALT_PREFIX = "harbor_v1";

/// @notice A pauser implementation bao-base has deployed: its contract type - `BaoPauser_v1`, `HarborPauser_v1` - and its
///         address. A proxy upgraded to a pauser is paused: every call to it reverts `Paused` until it is upgraded again.
struct Pauser {
    string contractType;
    address implementation;
}

/// @notice No state file in `folder` records a pauser of this contract type.
error PauserNotDeployed(string folder, string contractType);

/// @notice bao-base's deployment folder for `network`, as every repository that uses bao-base holds it.
function baoBaseDeployments(string memory network) pure returns (string memory) {
    return string.concat("lib/bao-base/deployments/", network);
}

/// @notice The pausers the state files in `folder` record: every implementation an older `state.json` or a
///         `<salt prefix>.state.json` records under a contract type naming a pauser and its version, `<name>Pauser_v<n>`.
///         The state is written by bao-base's deploys, so a pauser is listed here from the deploy that made it, and
///         nothing here names an address. A file in a folder below `folder`, as a batch is, is not read.
/// @dev Read from the files directly, so an older `state.json`, which names no salt prefix and no proxy for its
///      implementations, is read as the newest schema is.
function pausers(string memory folder) view returns (Pauser[] memory list) {
    Vm vm = Vm(address(uint160(uint256(keccak256("hevm cheat code")))));
    VmSafe.DirEntry[] memory entries = vm.readDir(folder);
    // each state file's text, by its entry, and how many implementations they record together
    string[] memory states = new string[](entries.length);
    uint256 recorded;
    for (uint256 i = 0; i < entries.length; ++i) {
        string memory path = entries[i].path;
        if (!entries[i].isDir && (LibString.endsWith(path, "/state.json") || LibString.endsWith(path, ".state.json"))) {
            states[i] = vm.readFile(path);
            recorded += vm.parseJsonKeys(states[i], ".implementations").length;
        }
    }
    Pauser[] memory found = new Pauser[](recorded);
    uint256 count;
    for (uint256 i = 0; i < states.length; ++i) {
        if (bytes(states[i]).length == 0) {
            continue;
        }
        string[] memory implementations = vm.parseJsonKeys(states[i], ".implementations");
        for (uint256 j = 0; j < implementations.length; ++j) {
            string memory contractType = stdJson.readString(
                states[i],
                string.concat(".implementations['", implementations[j], "'].contractType")
            );
            if (LibString.indexOf(contractType, "Pauser_v") != LibString.NOT_FOUND) {
                found[count++] = Pauser(contractType, vm.parseAddress(implementations[j]));
            }
        }
    }
    list = new Pauser[](count);
    for (uint256 i = 0; i < count; ++i) {
        list[i] = found[i];
    }
}

/// @notice The pauser of contract type `contractType` the state files in `folder` record, by address.
function pauserNamed(string memory folder, string memory contractType) view returns (address) {
    Pauser[] memory list = pausers(folder);
    for (uint256 i = 0; i < list.length; ++i) {
        if (LibString.eq(list[i].contractType, contractType)) {
            return list[i].implementation;
        }
    }
    revert PauserNotDeployed(folder, contractType);
}

/// @notice `HarborPauser_v1`'s address: the factory's for the salt of `HARBOR_PAUSER_SALT_PREFIX` and the contract's
///         name, which the pauser's deploy uses. It is asked of the factory on the chain selected.
function harborPauser() view returns (address) {
    return
        IBaoFactory(BaoFactoryBytecode.PREDICTED_PROXY).predictAddress(
            keccak256(abi.encodePacked(SaltString.key(HARBOR_PAUSER_SALT_PREFIX, type(HarborPauser_v1).name)))
        );
}

/// @notice How `proxy` answers `call`: whether it answered, and whether it refused it with the pausers' `Paused` -
///         BaoPauser_v1, which froze the live markets, and its successor HarborPauser_v1 refuse every call with it.
function pausedAnswer(address proxy, bytes memory call) view returns (bool answered, bool paused) {
    bytes memory reason;
    (answered, reason) = proxy.staticcall(call);
    paused = !answered && reason.length >= 4 && bytes4(reason) == IHarborPauser_v1.Paused.selector;
}
