// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {Vm} from "forge-std/Vm.sol";
import {LibString} from "@solady/utils/LibString.sol";
import {SaltString} from "@bao/SaltString.sol";
import {JsonSerializer} from "@bao-script/deployment/JsonSerializer.sol";
import {JsonParser} from "@bao-script/deployment/JsonParser.sol";
import {JsonFileLib} from "@bao-script/deployment/JsonFileLib.sol";
import {DeploymentTypes} from "@bao-script/deployment/DeploymentTypes.sol";
import {ArtifactCodeLib} from "@bao-script/deployment/ArtifactCodeLib.sol";

/// @notice Persistent deployment state management backed by JSON files.
/// @dev Library form to avoid on-chain deployment/broadcast in scripts.
library DeploymentState {
    using LibString for string;

    Vm private constant vm = Vm(address(uint160(uint256(keccak256("hevm cheat code")))));

    error DuplicateProxy(string id);
    error DuplicateProxyAddress(address proxy);
    error ProxyKeyRequiredForImplementation();
    error ImplementationAddressRequired();
    error ProxyKeyRequired();
    error ProxyAddressRequired();
    /// @notice There is no state file at `path`, for a run that changes what an earlier run deployed.
    error StateFileNotFound(string path);
    /// @notice The state file at `path` records another run's salt prefix or network.
    error StateFileIsAnotherRuns(
        string path,
        string fileSaltPrefix,
        string fileNetwork,
        string runSaltPrefix,
        string runNetwork
    );
    /// @notice The state file at `path` records proxy `id` at `proxy`, an address with no code on this chain.
    error StateFileProxyHasNoCode(string path, string id, address proxy);

    /// @notice Resolve the deployment state directory.
    /// @dev Reads DEPLOY_STATE_DIR env var. Used by `Deployer._batchDirectory` for the batch subdirectory.
    function resolveDirectory() internal view returns (string memory) {
        return vm.envString("DEPLOY_STATE_DIR");
    }

    /// @notice A fresh in-memory deployment state (no records, no directory prefix) for a deploy run that
    ///         starts from nothing — a non-persisting test run, or a first deploy on a clean network.
    ///         The caller stamps `state.baoFactory` (typically `baoFactory()`) after construction — the same
    ///         normalisation a loaded state receives.
    function fresh(
        string memory saltPrefix,
        string memory network
    ) internal pure returns (DeploymentTypes.State memory state) {
        state.network = network;
        state.saltPrefix = saltPrefix;
    }

    /// @notice The state a persisting deploy run starts from: the file at `path` where there is one, otherwise a
    ///         fresh state for the run - a first deploy under its salt prefix, which the file it then saves must
    ///         record. A file is read only if it records this run's salt prefix and network, and only if every proxy
    ///         it records has code on this chain. One recording another run's would have this run's contracts written
    ///         under the wrong namespace. One recording a proxy the chain does not hold is another chain's - a local
    ///         node's file, read on a node started afresh - and would have this run deploy to the addresses it records
    ///         and be refused as a duplicate of itself.
    function load(
        string memory path,
        string memory saltPrefix,
        string memory network
    ) internal view returns (DeploymentTypes.State memory state) {
        if (!vm.exists(path)) {
            return fresh(saltPrefix, network);
        }
        state = JsonParser.parseStateJson(vm.readFile(path));
        if (!state.saltPrefix.eq(saltPrefix) || !state.network.eq(network)) {
            revert StateFileIsAnotherRuns(path, state.saltPrefix, state.network, saltPrefix, network);
        }
        for (uint256 i = 0; i < state.proxies.length; ++i) {
            if (state.proxies[i].proxy.code.length == 0) {
                revert StateFileProxyHasNoCode(path, state.proxies[i].id, state.proxies[i].proxy);
            }
        }
    }

    /// @notice The state a run that changes what an earlier run deployed starts from, an upgrade's: the file at `path`,
    ///         read as `load` reads it. The earlier run saved one, so a run that finds none is refused: started from a
    ///         fresh state, it would save a file holding none of the contracts it changes.
    function loadExisting(
        string memory path,
        string memory saltPrefix,
        string memory network
    ) internal view returns (DeploymentTypes.State memory) {
        if (!vm.exists(path)) {
            revert StateFileNotFound(path);
        }
        return load(path, saltPrefix, network);
    }

    /// @notice Save state to disk atomically (write to temp file, then rename), creating the folder `path` names, once
    ///         `describe` has filled in what the build says of the implementations this run recorded.
    /// @dev Uses ffi to call `mv` for atomic rename since Foundry lacks a rename cheatcode.
    function save(DeploymentTypes.State memory state, string memory path) internal {
        describe(state);
        // a path naming no folder is a file in the working folder, which exists
        uint256 folderEnd = path.lastIndexOf("/");
        if (folderEnd != LibString.NOT_FOUND) {
            vm.createDir(path.slice(0, folderEnd), true);
        }

        string memory json = JsonSerializer.renderState(state);
        string memory tempPath = string.concat(path, ".tmp");

        // Write to temp file: pretty-printed, ending with a newline
        JsonFileLib.write(json, tempPath);

        // Atomic rename: mv temp -> final
        string[] memory mvCmd = new string[](3);
        mvCmd[0] = "mv";
        mvCmd[1] = tempPath;
        mvCmd[2] = path;
        vm.ffi(mvCmd);
    }

    /// @notice What the build says of each implementation the state holds with no source yet, the ones this run
    ///         recorded: its source and contract, and the libraries it links, from the code at its address and the
    ///         build's artifact of that code. Each library it links that the state does not hold is recorded, described
    ///         the same way, with the implementation's commit and time. Reverts where a code is not its artifact's.
    function describe(DeploymentTypes.State memory state) internal view {
        for (uint256 i = 0; i < state.implementations.length; ++i) {
            DeploymentTypes.ImplementationRecord memory rec = state.implementations[i];
            if (bytes(rec.contractSource).length == 0) {
                (rec.contractSource, rec.contractType, rec.libraries) = _described(rec.implementation);
                rec.librariesRecorded = true;
                for (uint256 l = 0; l < rec.libraries.length; ++l) {
                    _recordLibrary(state, rec.libraries[l], rec.commit, rec.deploymentTime);
                }
            }
        }
    }

    /// @notice The source file and contract of the code at `account`, as the compiler names them, and the libraries it
    ///         links, in ascending order.
    function _described(
        address account
    ) private view returns (string memory source, string memory name, address[] memory libraries) {
        (, string memory json) = ArtifactCodeLib.artifactOf(account);
        (source, name) = ArtifactCodeLib.compilationTarget(json);
        ArtifactCodeLib.Link[] memory links = ArtifactCodeLib.links(json);
        bytes memory code = account.code;
        libraries = new address[](links.length);
        for (uint256 l = 0; l < links.length; ++l) {
            libraries[l] = ArtifactCodeLib.linked(account, code, links[l]);
        }
        libraries = JsonSerializer.sortedAddresses(libraries);
    }

    /// @notice Record the library at `account`, and each it links in turn, unless the state holds it already.
    function _recordLibrary(
        DeploymentTypes.State memory state,
        address account,
        string memory commit,
        uint64 time
    ) private view {
        uint256 length = state.libraries.length;
        for (uint256 i = 0; i < length; ++i) {
            if (state.libraries[i].libraryAddress == account) {
                return;
            }
        }
        DeploymentTypes.LibraryRecord memory rec;
        (rec.contractSource, rec.contractType, rec.libraries) = _described(account);
        rec.libraryAddress = account;
        rec.librariesRecorded = true;
        rec.commit = commit;
        rec.deploymentTime = time;
        DeploymentTypes.LibraryRecord[] memory updated = new DeploymentTypes.LibraryRecord[](length + 1);
        for (uint256 i = 0; i < length; ++i) {
            updated[i] = state.libraries[i];
        }
        updated[length] = rec;
        state.libraries = updated;
        for (uint256 l = 0; l < rec.libraries.length; ++l) {
            _recordLibrary(state, rec.libraries[l], commit, time);
        }
    }

    /// @notice Record an implementation, once. An implementation the state records already keeps its record, with its
    ///         first commit and time, for the proxies recorded running it: the fields, separated by `::`, that their keys
    ///         share, with `*` in each field where they differ (`*::fxUSD::minter`). Keys with different numbers of
    ///         fields share no field, and the record is for `*`.
    /// @dev Multiple implementations can exist for the same proxy key (e.g., v1, v2 after upgrade). A proxy's record
    ///      lists the ones it has run.
    function recordImplementation(
        DeploymentTypes.State memory state,
        DeploymentTypes.ImplementationRecord memory rec
    ) internal pure {
        if (bytes(rec.proxy).length == 0) revert ProxyKeyRequiredForImplementation();
        if (rec.implementation == address(0)) revert ImplementationAddressRequired();

        uint256 length = state.implementations.length;
        for (uint256 i = 0; i < length; ++i) {
            DeploymentTypes.ImplementationRecord memory held = state.implementations[i];
            if (held.implementation == rec.implementation) {
                string[] memory heldFields = held.proxy.split(SaltString.SEPARATOR);
                string[] memory recFields = rec.proxy.split(SaltString.SEPARATOR);
                if (heldFields.length != recFields.length) {
                    held.proxy = "*";
                    return;
                }
                string memory proxies = LibString.eq(heldFields[0], recFields[0]) ? heldFields[0] : "*";
                for (uint256 f = 1; f < heldFields.length; ++f) {
                    proxies = string.concat(
                        proxies,
                        SaltString.SEPARATOR,
                        LibString.eq(heldFields[f], recFields[f]) ? heldFields[f] : "*"
                    );
                }
                held.proxy = proxies;
                return;
            }
        }

        DeploymentTypes.ImplementationRecord[] memory updated = new DeploymentTypes.ImplementationRecord[](length + 1);
        for (uint256 i = 0; i < length; ++i) {
            updated[i] = state.implementations[i];
        }
        updated[length] = rec;
        state.implementations = updated;
    }

    /// @notice Record a proxy. Reverts if the ID or address already exists in state.
    function recordProxy(DeploymentTypes.State memory state, DeploymentTypes.ProxyRecord memory rec) internal pure {
        if (bytes(rec.id).length == 0) revert ProxyKeyRequired();
        if (rec.proxy == address(0)) revert ProxyAddressRequired();

        uint256 length = state.proxies.length;
        for (uint256 i = 0; i < length; ++i) {
            if (LibString.eq(state.proxies[i].id, rec.id)) revert DuplicateProxy(rec.id);
            if (state.proxies[i].proxy == rec.proxy) revert DuplicateProxyAddress(rec.proxy);
        }

        DeploymentTypes.ProxyRecord[] memory updated = new DeploymentTypes.ProxyRecord[](length + 1);
        for (uint256 i = 0; i < length; ++i) {
            updated[i] = state.proxies[i];
        }
        updated[length] = rec;
        state.proxies = updated;
    }

    /// @notice Check if a proxy with given ID exists in state.
    function hasProxy(DeploymentTypes.State memory state, string memory id) internal pure returns (bool) {
        for (uint256 i = 0; i < state.proxies.length; ++i) {
            if (LibString.eq(state.proxies[i].id, id)) return true;
        }
        return false;
    }

    /// @notice Check if an implementation for given proxy key exists in state.
    function hasImplementation(
        DeploymentTypes.State memory state,
        string memory proxyKey
    ) internal pure returns (bool) {
        for (uint256 i = 0; i < state.implementations.length; ++i) {
            if (LibString.eq(state.implementations[i].proxy, proxyKey)) return true;
        }
        return false;
    }
}
