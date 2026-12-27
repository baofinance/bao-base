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
/// @dev The findings file is JSON. `implementations` is keyed by an implementation's address, each with its
///      `contractSource` and `contractType`, its `libraries` where they are known, and its `salt` where BaoFactory is
///      known to have created it: an entry the state file holds takes them. One it does not hold is added, and its
///      finding also gives the `proxy` it is for (`*` for several) and the `deploymentTime` of its creation.
///      `libraries` is keyed by a library's address, each with its `contractSource` and `contractType`, its `libraries`
///      where they are known, and the `deploymentTime` of its creation: a library the file holds takes them, and one it
///      does not is added. `proxies` is keyed by the id of a proxy the state file holds, each the list of the
///      implementations it has run, `{"address":...,"since":...}` each, oldest first, which replaces the proxy's
///      history.
contract StateFileUpdate is Script {
    using stdJson for string;

    /// @notice The findings name an implementation the state file does not hold, without the creation time an added
    ///         entry needs.
    error FindingForNoEntry(address implementation);
    /// @notice The findings name a proxy the state file does not hold.
    error FindingForNoProxy(string id);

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
                _recordImplementation(state, findings, keys[i]);
            }
        }
        if (findings.keyExists(".libraries")) {
            string[] memory keys = vm.parseJsonKeys(findings, ".libraries");
            for (uint256 i = 0; i < keys.length; ++i) {
                _recordLibrary(state, findings, keys[i]);
            }
        }
        if (findings.keyExists(".proxies")) {
            string[] memory keys = vm.parseJsonKeys(findings, ".proxies");
            for (uint256 i = 0; i < keys.length; ++i) {
                _recordImplementationsRun(state, findings, keys[i]);
            }
        }
    }

    function _recordImplementationsRun(
        DeploymentTypes.State memory state,
        string memory findings,
        string memory id
    ) private view {
        string memory path = string.concat(".proxies['", id, "']");
        uint256 count;
        while (findings.keyExists(string.concat(path, "[", vm.toString(count), "]"))) {
            ++count;
        }
        DeploymentTypes.Installed[] memory installed = new DeploymentTypes.Installed[](count);
        for (uint256 i = 0; i < count; ++i) {
            string memory item = string.concat(path, "[", vm.toString(i), "]");
            installed[i] = DeploymentTypes.Installed({
                implementation: findings.readAddress(string.concat(item, ".address")),
                since: JsonParser.parseTimestamp(findings.readString(string.concat(item, ".since")))
            });
        }
        for (uint256 i = 0; i < state.proxies.length; ++i) {
            if (keccak256(bytes(state.proxies[i].id)) == keccak256(bytes(id))) {
                state.proxies[i].implementationHistory = installed;
                return;
            }
        }
        revert FindingForNoProxy(id);
    }

    function _recordImplementation(
        DeploymentTypes.State memory state,
        string memory findings,
        string memory key
    ) private view {
        address account = vm.parseAddress(key);
        string memory path = string.concat(".implementations['", key, "']");
        DeploymentTypes.ImplementationRecord memory rec;
        bool held;
        for (uint256 i = 0; i < state.implementations.length; ++i) {
            if (state.implementations[i].implementation == account) {
                (rec, held) = (state.implementations[i], true);
            }
        }
        if (!held) {
            if (!findings.keyExists(string.concat(path, ".deploymentTime"))) {
                revert FindingForNoEntry(account);
            }
            rec.implementation = account;
            rec.proxy = findings.readString(string.concat(path, ".proxy"));
            rec.deploymentTime = JsonParser.parseTimestamp(findings.readString(string.concat(path, ".deploymentTime")));
        }
        rec.contractSource = findings.readString(string.concat(path, ".contractSource"));
        rec.contractType = findings.readString(string.concat(path, ".contractType"));
        if (findings.keyExists(string.concat(path, ".libraries"))) {
            rec.libraries = findings.readAddressArray(string.concat(path, ".libraries"));
            rec.librariesRecorded = true;
        }
        if (findings.keyExists(string.concat(path, ".salt"))) {
            rec.salt = findings.readString(string.concat(path, ".salt"));
        }
        if (!held) {
            DeploymentState.recordImplementation(state, rec);
        }
    }

    function _recordLibrary(
        DeploymentTypes.State memory state,
        string memory findings,
        string memory key
    ) private view {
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
