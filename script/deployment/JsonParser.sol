// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {Vm} from "forge-std/Vm.sol";
import {stdJson} from "forge-std/StdJson.sol";
import {DateTimeLib} from "@solady/utils/DateTimeLib.sol";
import {LibString} from "@solady/utils/LibString.sol";
import {DeploymentTypes} from "@bao-script/deployment/DeploymentTypes.sol";

/// @notice JSON parsing for deployment state: every schema the serializer has written, read into the newest form.
/// @dev Schema 1 had no `libraries` on an entry, no `commit`, and one `implementation` per proxy, which hand edits set
///      to a later implementation for some proxies. Read from schema 1, a proxy's first implementation is the one
///      recorded for that proxy at the proxy's own deployment time, and the field's where none is.
library JsonParser {
    using stdJson for string;

    uint256 internal constant SCHEMA_VERSION = 2;

    error SchemaMismatch(uint256 expected, uint256 found);
    error InvalidTimestamp(string input);
    error MissingRequiredField(string fieldName);

    function parseStateJson(string memory json) internal view returns (DeploymentTypes.State memory) {
        Vm vm = Vm(address(uint160(uint256(keccak256("hevm cheat code")))));
        DeploymentTypes.State memory state;

        if (bytes(json).length == 0) {
            return state;
        }

        uint256 schema = json.keyExists(".schemaVersion") ? json.readUint(".schemaVersion") : 0;
        if (schema != 1 && schema != SCHEMA_VERSION) {
            revert SchemaMismatch(SCHEMA_VERSION, schema);
        }

        state.network = json.readString(".network");
        if (bytes(state.network).length == 0) {
            revert MissingRequiredField("network");
        }
        state.saltPrefix = json.readString(".saltPrefix");
        if (bytes(state.saltPrefix).length == 0) {
            revert MissingRequiredField("saltPrefix");
        }
        state.implementations = parseImplementations(json);
        state.libraries = parseLibraries(json);
        state.proxies = parseProxies(json, schema, state.implementations);
        state.baoFactory = vm.parseAddress(json.readString(".baoFactory"));
        return state;
    }

    function parseImplementations(
        string memory json
    ) internal view returns (DeploymentTypes.ImplementationRecord[] memory) {
        Vm vm = Vm(address(uint160(uint256(keccak256("hevm cheat code")))));
        if (!json.keyExists(".implementations")) {
            return new DeploymentTypes.ImplementationRecord[](0);
        }
        string[] memory keys = vm.parseJsonKeys(json, ".implementations");
        DeploymentTypes.ImplementationRecord[] memory records = new DeploymentTypes.ImplementationRecord[](keys.length);
        for (uint256 i = 0; i < keys.length; ++i) {
            string memory key = keys[i];
            string memory path = string.concat(".implementations['", key, "']");
            DeploymentTypes.ImplementationRecord memory rec;
            rec.implementation = vm.parseAddress(key);
            rec.proxy = json.readString(string.concat(path, ".proxy"));
            rec.contractSource = json.readString(string.concat(path, ".contractSource"));
            rec.contractType = json.readString(string.concat(path, ".contractType"));
            (rec.librariesRecorded, rec.libraries) = _libraries(json, path);
            rec.salt = _optional(json, path, "salt");
            rec.commit = _optional(json, path, "commit");
            rec.deploymentTime = parseTimestamp(json.readString(string.concat(path, ".deploymentTime")));
            records[i] = rec;
        }
        return records;
    }

    /// @notice The `libraries` section, keyed by address. A file written before the section existed has none.
    function parseLibraries(string memory json) internal view returns (DeploymentTypes.LibraryRecord[] memory) {
        Vm vm = Vm(address(uint160(uint256(keccak256("hevm cheat code")))));
        if (!json.keyExists(".libraries")) {
            return new DeploymentTypes.LibraryRecord[](0);
        }
        string[] memory keys = vm.parseJsonKeys(json, ".libraries");
        DeploymentTypes.LibraryRecord[] memory records = new DeploymentTypes.LibraryRecord[](keys.length);
        for (uint256 i = 0; i < keys.length; ++i) {
            string memory key = keys[i];
            string memory path = string.concat(".libraries['", key, "']");
            DeploymentTypes.LibraryRecord memory rec;
            rec.libraryAddress = vm.parseAddress(key);
            rec.contractSource = json.readString(string.concat(path, ".contractSource"));
            rec.contractType = json.readString(string.concat(path, ".contractType"));
            (rec.librariesRecorded, rec.libraries) = _libraries(json, path);
            rec.commit = _optional(json, path, "commit");
            rec.deploymentTime = parseTimestamp(json.readString(string.concat(path, ".deploymentTime")));
            records[i] = rec;
        }
        return records;
    }

    /// @notice The `proxies` section, keyed by id, of a file in `schema`. `implementations` are the file's
    ///         implementation entries, which give a schema-1 proxy its first implementation. A schema-2 proxy with no
    ///         `implementationHistory` is refused.
    function parseProxies(
        string memory json,
        uint256 schema,
        DeploymentTypes.ImplementationRecord[] memory implementations
    ) internal view returns (DeploymentTypes.ProxyRecord[] memory) {
        Vm vm = Vm(address(uint160(uint256(keccak256("hevm cheat code")))));
        if (!json.keyExists(".proxies")) {
            return new DeploymentTypes.ProxyRecord[](0);
        }
        string[] memory keys = vm.parseJsonKeys(json, ".proxies");
        DeploymentTypes.ProxyRecord[] memory records = new DeploymentTypes.ProxyRecord[](keys.length);
        for (uint256 i = 0; i < keys.length; ++i) {
            string memory key = keys[i];
            string memory path = string.concat(".proxies['", key, "']");
            DeploymentTypes.ProxyRecord memory rec;
            rec.id = key;
            rec.proxy = vm.parseAddress(json.readString(string.concat(path, ".address")));
            rec.salt = json.readString(string.concat(path, ".salt"));
            rec.commit = _optional(json, path, "commit");
            rec.deploymentTime = parseTimestamp(json.readString(string.concat(path, ".deploymentTime")));
            if (schema == 1) {
                address field = vm.parseAddress(json.readString(string.concat(path, ".implementation")));
                rec.implementationHistory = _firstOfSchema1(rec, field, implementations);
            } else {
                string memory history = string.concat(path, ".implementationHistory");
                if (!json.keyExists(history)) {
                    revert MissingRequiredField(string.concat("proxies['", key, "'].implementationHistory"));
                }
                rec.implementationHistory = _installed(json, history);
            }
            records[i] = rec;
        }
        return records;
    }

    /// @notice The list at `path`: each item's `address` and `since`, in its order. An item's `name` is written from
    ///         the implementation's entry, and not read.
    function _installed(
        string memory json,
        string memory path
    ) private view returns (DeploymentTypes.Installed[] memory installed) {
        Vm vm = Vm(address(uint160(uint256(keccak256("hevm cheat code")))));
        uint256 count;
        while (json.keyExists(string.concat(path, "[", vm.toString(count), "]"))) {
            ++count;
        }
        installed = new DeploymentTypes.Installed[](count);
        for (uint256 i = 0; i < count; ++i) {
            string memory item = string.concat(path, "[", vm.toString(i), "]");
            installed[i] = DeploymentTypes.Installed({
                implementation: vm.parseAddress(json.readString(string.concat(item, ".address"))),
                since: parseTimestamp(json.readString(string.concat(item, ".since")))
            });
        }
    }

    /// @notice A schema-1 proxy's first implementation, from the time of its deploy: the implementation entry recorded
    ///         for the proxy at the proxy's own deployment time, or `field`, the proxy's one `implementation`, where no
    ///         entry is.
    function _firstOfSchema1(
        DeploymentTypes.ProxyRecord memory proxy,
        address field,
        DeploymentTypes.ImplementationRecord[] memory implementations
    ) private pure returns (DeploymentTypes.Installed[] memory first) {
        first = new DeploymentTypes.Installed[](1);
        first[0] = DeploymentTypes.Installed({implementation: field, since: proxy.deploymentTime});
        for (uint256 i = 0; i < implementations.length; ++i) {
            if (
                implementations[i].deploymentTime == proxy.deploymentTime &&
                LibString.eq(implementations[i].proxy, proxy.id)
            ) {
                first[0].implementation = implementations[i].implementation;
            }
        }
    }

    /// @notice The entry at `path`'s libraries, and whether it records them: an entry written before they were
    ///         recorded has no `libraries`.
    function _libraries(
        string memory json,
        string memory path
    ) private view returns (bool recorded, address[] memory libraries) {
        string memory key = string.concat(path, ".libraries");
        recorded = json.keyExists(key);
        libraries = recorded ? json.readAddressArray(key) : new address[](0);
    }

    /// @notice The entry at `path`'s field `name`, or "" where it has none.
    function _optional(
        string memory json,
        string memory path,
        string memory name
    ) private view returns (string memory) {
        string memory key = string.concat(path, ".", name);
        return json.keyExists(key) ? json.readString(key) : "";
    }

    /// @notice A time of the form the state file writes, `YYYY-MM-DDTHH:MM:SSZ`, as a unix timestamp; "" is 0.
    function parseTimestamp(string memory value) internal pure returns (uint64) {
        bytes memory data = bytes(value);
        if (data.length == 0) {
            return 0;
        }
        if (
            data.length != 20 ||
            data[4] != "-" ||
            data[7] != "-" ||
            data[10] != "T" ||
            data[13] != ":" ||
            data[16] != ":" ||
            data[19] != "Z"
        ) {
            revert InvalidTimestamp(value);
        }
        uint256 year = _parseDigits(data, 0, 4);
        uint256 month = _parseDigits(data, 5, 2);
        uint256 day = _parseDigits(data, 8, 2);
        uint256 hour = _parseDigits(data, 11, 2);
        uint256 minute = _parseDigits(data, 14, 2);
        uint256 second = _parseDigits(data, 17, 2);
        return uint64(DateTimeLib.dateTimeToTimestamp(year, month, day, hour, minute, second));
    }

    function _parseDigits(bytes memory data, uint256 start, uint256 length) private pure returns (uint256 result) {
        for (uint256 i = 0; i < length; ++i) {
            uint8 c = uint8(data[start + i]);
            if (c < 48 || c > 57) revert InvalidTimestamp(string(data));
            result = result * 10 + (c - 48);
        }
    }
}
