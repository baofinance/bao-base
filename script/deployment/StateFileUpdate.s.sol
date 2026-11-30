// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {Script} from "forge-std/Script.sol";
import {stdJson} from "forge-std/StdJson.sol";

import {DeploymentState} from "@bao-script/deployment/DeploymentState.sol";
import {DeploymentTypes} from "@bao-script/deployment/DeploymentTypes.sol";
import {JsonParser} from "@bao-script/deployment/JsonParser.sol";

/// @title StateFileUpdate
/// @notice A state file completed with what an audit found, and saved in the newest schema by the deploy's own writer.
///         verify-audit `--write` runs it, offline, from the root of the repository that holds the file:
///         `forge script <bao-base>/script/deployment/StateFileUpdate.s.sol --sig "run(string,string)" <state>
///         <findings> --ffi`.
/// @dev The findings file is JSON. `implementations` is keyed by the address of an entry the state file holds, each
///      with its `contractSource`, `contractType` and `libraries`, which replace the entry's. `libraries` is keyed by a
///      library's address, each with its `contractSource` and `contractType`, its `libraries` where they are known, and
///      the `deploymentTime` of its creation: a library the file holds takes them, and one it does not is added.
contract StateFileUpdate is Script {
    using stdJson for string;

    /// @notice The findings name an implementation the state file does not hold.
    error FindingForNoEntry(address implementation);

    function run(string memory stateFile, string memory findingsFile) external {
        string memory json = vm.readFile(stateFile);
        DeploymentTypes.State memory state = JsonParser.parseStateJson(json);
        _apply(state, vm.readFile(findingsFile));
        // the file's own chain, and the time of this run as its `lastUpdated`
        vm.chainId(json.readUint(".chainId"));
        vm.warp(vm.unixTime() / 1000);
        DeploymentState.save(state, stateFile);
    }

    /// @notice `state` with `findings` merged in.
    function _apply(DeploymentTypes.State memory state, string memory findings) internal view {
        if (findings.keyExists(".implementations")) {
            string[] memory keys = vm.parseJsonKeys(findings, ".implementations");
            for (uint256 i = 0; i < keys.length; ++i) {
                _completeImplementation(state, findings, keys[i]);
            }
        }
        if (findings.keyExists(".libraries")) {
            string[] memory keys = vm.parseJsonKeys(findings, ".libraries");
            for (uint256 i = 0; i < keys.length; ++i) {
                _recordLibrary(state, findings, keys[i]);
            }
        }
    }

    function _completeImplementation(
        DeploymentTypes.State memory state,
        string memory findings,
        string memory key
    ) private pure {
        address account = vm.parseAddress(key);
        string memory path = string.concat(".implementations['", key, "']");
        for (uint256 i = 0; i < state.implementations.length; ++i) {
            DeploymentTypes.ImplementationRecord memory rec = state.implementations[i];
            if (rec.implementation == account) {
                rec.contractSource = findings.readString(string.concat(path, ".contractSource"));
                rec.contractType = findings.readString(string.concat(path, ".contractType"));
                rec.libraries = findings.readAddressArray(string.concat(path, ".libraries"));
                rec.librariesRecorded = true;
                return;
            }
        }
        revert FindingForNoEntry(account);
    }

    function _recordLibrary(DeploymentTypes.State memory state, string memory findings, string memory key) private view {
        address account = vm.parseAddress(key);
        string memory path = string.concat(".libraries['", key, "']");
        DeploymentTypes.LibraryRecord memory rec;
        uint256 length = state.libraries.length;
        uint256 at = length;
        for (uint256 i = 0; i < length; ++i) {
            if (state.libraries[i].libraryAddress == account) {
                (rec, at) = (state.libraries[i], i);
            }
        }
        rec.libraryAddress = account;
        rec.contractSource = findings.readString(string.concat(path, ".contractSource"));
        rec.contractType = findings.readString(string.concat(path, ".contractType"));
        rec.deploymentTime = JsonParser.parseTimestamp(findings.readString(string.concat(path, ".deploymentTime")));
        if (findings.keyExists(string.concat(path, ".libraries"))) {
            rec.libraries = findings.readAddressArray(string.concat(path, ".libraries"));
            rec.librariesRecorded = true;
        }
        if (at < length) {
            return;
        }
        DeploymentTypes.LibraryRecord[] memory longer = new DeploymentTypes.LibraryRecord[](length + 1);
        for (uint256 i = 0; i < length; ++i) {
            longer[i] = state.libraries[i];
        }
        longer[length] = rec;
        state.libraries = longer;
    }
}
