// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {LibString} from "@solady/utils/LibString.sol";
import {DateTimeLib} from "@solady/utils/DateTimeLib.sol";
import {DynamicBufferLib} from "@solady/utils/DynamicBufferLib.sol";
import {DeploymentTypes} from "@bao-script/deployment/DeploymentTypes.sol";
import {SaltString} from "@bao/SaltString.sol";

/// @notice JSON serialization for deployment state. Each list is appended to a buffer, so the memory a state takes grows
///         in proportion to its entries.
library JsonSerializer {
    using LibString for string;
    using DynamicBufferLib for DynamicBufferLib.DynamicBuffer;

    uint256 internal constant SCHEMA_VERSION = 2;

    /// @notice The proxy `proxy` runs `implementation`, and no implementation entry records it.
    error UnrecordedImplementation(string proxy, address implementation);

    /// @notice An entry, as its label is worked out: its contract, the proxy it is for (`*` for a shared implementation
    ///         and for a library), its address and its deploy time.
    struct Labelled {
        string contractType;
        string proxy;
        address account;
        uint64 deploymentTime;
    }

    function renderState(DeploymentTypes.State memory state) internal view returns (string memory) {
        DeploymentTypes.ImplementationRecord[] memory implementations = sortedImplementations(state.implementations);
        DeploymentTypes.LibraryRecord[] memory libraries = sortedLibraries(state.libraries);
        (string[] memory implementationLabels, string[] memory libraryLabels) = labels(implementations, libraries);
        string memory sections = string.concat(
            ',"implementations":{',
            renderImplementationsMap(implementations, implementationLabels),
            '},"libraries":{',
            renderLibrariesMap(libraries, libraryLabels),
            '},"proxies":{',
            renderProxiesMap(sortedProxies(state.proxies), implementations, implementationLabels, state.saltPrefix),
            "}}"
        );

        return
            string.concat(
                '{"schemaVersion":',
                LibString.toString(SCHEMA_VERSION),
                ',"version":"v1","saltPrefix":',
                _quote(state.saltPrefix),
                ',"network":',
                _quote(state.network),
                ',"chainId":',
                LibString.toString(block.chainid),
                ',"baoFactory":',
                _quote(LibString.toHexStringChecksummed(state.baoFactory)),
                ',"lastUpdated":',
                _quote(formatTimestamp(block.timestamp)),
                sections
            );
    }

    /// @notice Each entry's label, in the order given: its contract, and what tells it from the other entries of that
    ///         contract. An implementation for one proxy is told apart by the proxy's key,
    ///         `Minter_v1(ETH::fxUSD::minter)`; a shared implementation (`*`) and a library by the month they were
    ///         deployed, `Config_v1(2025-12)`. Where that does not tell two apart, the month follows the key; the day
    ///         replaces the month where another entry has the same month and another day; and the shortest prefix of
    ///         the address, 4 hex digits or more, follows where another has the same day:
    ///         `StabilityPool_v3_Upgrader(2026-11,0x508c)`. No two entries in a file have the same label.
    function labels(
        DeploymentTypes.ImplementationRecord[] memory implementations,
        DeploymentTypes.LibraryRecord[] memory libraries
    ) internal pure returns (string[] memory implementationLabels, string[] memory libraryLabels) {
        Labelled[] memory entries = new Labelled[](implementations.length + libraries.length);
        for (uint256 i = 0; i < implementations.length; ++i) {
            DeploymentTypes.ImplementationRecord memory rec = implementations[i];
            entries[i] = Labelled(rec.contractType, rec.proxy, rec.implementation, rec.deploymentTime);
        }
        for (uint256 i = 0; i < libraries.length; ++i) {
            DeploymentTypes.LibraryRecord memory rec = libraries[i];
            entries[implementations.length + i] = Labelled(
                rec.contractType,
                "*",
                rec.libraryAddress,
                rec.deploymentTime
            );
        }
        implementationLabels = new string[](implementations.length);
        libraryLabels = new string[](libraries.length);
        for (uint256 i = 0; i < entries.length; ++i) {
            Labelled memory entry = entries[i];
            bool shared = LibString.eq(entry.proxy, "*");
            // whether another entry of the contract, for the same proxy, exists; has the same month and another day;
            // has the same day
            (bool another, bool sameMonthOtherDay, bool sameDay) = (false, false, false);
            for (uint256 j = 0; j < entries.length; ++j) {
                if (
                    j != i &&
                    LibString.eq(entries[j].contractType, entry.contractType) &&
                    LibString.eq(entries[j].proxy, entry.proxy)
                ) {
                    another = true;
                    sameMonthOtherDay =
                        sameMonthOtherDay ||
                        (_month(entries[j].deploymentTime) == _month(entry.deploymentTime) &&
                            entries[j].deploymentTime / 1 days != entry.deploymentTime / 1 days);
                    sameDay = sameDay || entries[j].deploymentTime / 1 days == entry.deploymentTime / 1 days;
                }
            }
            string memory told = shared ? "" : entry.proxy;
            if (shared || another) {
                string memory date = LibString.slice(
                    formatTimestamp(entry.deploymentTime),
                    0,
                    sameMonthOtherDay ? 10 : 7
                );
                told = shared ? date : string.concat(told, ",", date);
            }
            if (sameDay) {
                // the fewest hex digits, from 4, that no other entry of the contract for the proxy on the day shares
                uint256 digits = 4;
                for (uint256 j = 0; j < entries.length; ++j) {
                    if (
                        j != i &&
                        LibString.eq(entries[j].contractType, entry.contractType) &&
                        LibString.eq(entries[j].proxy, entry.proxy) &&
                        entries[j].deploymentTime / 1 days == entry.deploymentTime / 1 days
                    ) {
                        while (
                            digits < 40 &&
                            uint160(entries[j].account) >> (160 - 4 * digits) ==
                                uint160(entry.account) >> (160 - 4 * digits)
                        ) {
                            ++digits;
                        }
                    }
                }
                told = string.concat(told, ",", LibString.slice(LibString.toHexString(entry.account), 0, 2 + digits));
            }
            string memory label = string.concat(entry.contractType, "(", told, ")");
            if (i < implementations.length) {
                implementationLabels[i] = label;
            } else {
                libraryLabels[i - implementations.length] = label;
            }
        }
    }

    /// @notice The month of `timestamp`, counted from year 0.
    function _month(uint64 timestamp) private pure returns (uint256) {
        (uint256 year, uint256 month, ) = DateTimeLib.timestampToDate(timestamp);
        return year * 12 + month;
    }

    /// @notice The `implementations` section's entries, keyed by the checksummed address, in the order given, each
    ///         with its label from `implementationLabels`, in the same order.
    function renderImplementationsMap(
        DeploymentTypes.ImplementationRecord[] memory records,
        string[] memory implementationLabels
    ) internal pure returns (string memory) {
        DynamicBufferLib.DynamicBuffer memory body;
        for (uint256 i = 0; i < records.length; ++i) {
            DeploymentTypes.ImplementationRecord memory rec = records[i];
            string memory entry = string.concat(
                '"',
                LibString.toHexStringChecksummed(rec.implementation),
                '":{"label":',
                _quote(implementationLabels[i]),
                ',"proxy":',
                _quote(rec.proxy),
                ',"contractSource":',
                _quote(rec.contractSource),
                ',"contractType":',
                _quote(rec.contractType),
                _librariesField(rec.librariesRecorded, rec.libraries),
                _optionalField("salt", rec.salt),
                _optionalField("commit", rec.commit),
                ',"deploymentTime":',
                _quote(formatTimestamp(uint256(rec.deploymentTime))),
                "}"
            );
            body.p(bytes(i == 0 ? "" : ","), bytes(entry));
        }
        return body.s();
    }

    /// @notice The `libraries` section's entries, keyed by the checksummed address, in the order given, each with its
    ///         label from `libraryLabels`, in the same order.
    function renderLibrariesMap(
        DeploymentTypes.LibraryRecord[] memory records,
        string[] memory libraryLabels
    ) internal pure returns (string memory) {
        DynamicBufferLib.DynamicBuffer memory body;
        for (uint256 i = 0; i < records.length; ++i) {
            DeploymentTypes.LibraryRecord memory rec = records[i];
            string memory entry = string.concat(
                '"',
                LibString.toHexStringChecksummed(rec.libraryAddress),
                '":{"label":',
                _quote(libraryLabels[i]),
                ',"contractSource":',
                _quote(rec.contractSource),
                ',"contractType":',
                _quote(rec.contractType),
                _librariesField(rec.librariesRecorded, rec.libraries),
                _optionalField("commit", rec.commit),
                ',"deploymentTime":',
                _quote(formatTimestamp(uint256(rec.deploymentTime))),
                "}"
            );
            body.p(bytes(i == 0 ? "" : ","), bytes(entry));
        }
        return body.s();
    }

    /// @notice `,"libraries":[...]`, the addresses checksummed and in ascending order, where the libraries are recorded,
    ///         and nothing where they are not: an absent list and an empty one say different things.
    function _librariesField(bool recorded, address[] memory libraries) private pure returns (string memory field) {
        if (!recorded) {
            return "";
        }
        address[] memory sorted = sortedAddresses(libraries);
        DynamicBufferLib.DynamicBuffer memory list;
        for (uint256 i = 0; i < sorted.length; ++i) {
            list.p(bytes(i == 0 ? "" : ","), bytes(_quote(LibString.toHexStringChecksummed(sorted[i]))));
        }
        field = string.concat(',"libraries":[', list.s(), "]");
    }

    /// @notice `,"<name>":"<value>"` where the record has the value, and nothing where it has none.
    function _optionalField(string memory name, string memory value) private pure returns (string memory) {
        return bytes(value).length == 0 ? "" : string.concat(",", _quote(name), ":", _quote(value));
    }

    /// @notice `accounts` in ascending order, each once.
    function sortedAddresses(address[] memory accounts) internal pure returns (address[] memory sorted) {
        address[] memory ordered = new address[](accounts.length);
        uint256 count;
        for (uint256 i = 0; i < accounts.length; ++i) {
            uint256 at = count;
            bool present;
            for (uint256 j = 0; j < count; ++j) {
                if (ordered[j] == accounts[i]) {
                    present = true;
                    break;
                }
                if (ordered[j] > accounts[i] && at == count) {
                    at = j;
                }
            }
            if (!present) {
                for (uint256 j = count; j > at; --j) {
                    ordered[j] = ordered[j - 1];
                }
                ordered[at] = accounts[i];
                ++count;
            }
        }
        sorted = new address[](count);
        for (uint256 i = 0; i < count; ++i) {
            sorted[i] = ordered[i];
        }
    }

    /// @notice The `proxies` section. Each proxy's `implementationHistory` lists what it has run, in the order given:
    ///         `{"label":...,"address":...,"since":...}` each, the label its entry's in `implementations`, from
    ///         `implementationLabels`, in the same order; a proxy running an implementation with no entry is refused.
    function renderProxiesMap(
        DeploymentTypes.ProxyRecord[] memory records,
        DeploymentTypes.ImplementationRecord[] memory implementations,
        string[] memory implementationLabels,
        string memory saltPrefix
    ) internal pure returns (string memory) {
        DynamicBufferLib.DynamicBuffer memory body;
        for (uint256 i = 0; i < records.length; ++i) {
            DeploymentTypes.ProxyRecord memory rec = records[i];
            DynamicBufferLib.DynamicBuffer memory history;
            for (uint256 h = 0; h < rec.implementationHistory.length; ++h) {
                DeploymentTypes.Installed memory installed = rec.implementationHistory[h];
                uint256 at = implementations.length;
                for (uint256 e = 0; e < implementations.length; ++e) {
                    if (implementations[e].implementation == installed.implementation) {
                        at = e;
                    }
                }
                if (at == implementations.length) {
                    revert UnrecordedImplementation(rec.id, installed.implementation);
                }
                string memory item = string.concat(
                    '{"label":',
                    _quote(implementationLabels[at]),
                    ',"address":',
                    _quote(LibString.toHexStringChecksummed(installed.implementation)),
                    ',"since":',
                    _quote(formatTimestamp(uint256(installed.since))),
                    "}"
                );
                history.p(bytes(h == 0 ? "" : ","), bytes(item));
            }
            string memory entry = string.concat(
                '"',
                rec.id,
                '":{"address":',
                _quote(LibString.toHexStringChecksummed(rec.proxy)),
                ',"implementationHistory":[',
                history.s(),
                '],"salt":',
                _quote(SaltString.key(saltPrefix, rec.id)),
                _optionalField("commit", rec.commit),
                ',"deploymentTime":',
                _quote(formatTimestamp(uint256(rec.deploymentTime))),
                "}"
            );
            body.p(bytes(i == 0 ? "" : ","), bytes(entry));
        }
        return body.s();
    }

    /// @notice Count the number of fields in a salt (separated by ::).
    function _countFields(string memory salt) private pure returns (uint256) {
        bytes memory data = bytes(salt);
        uint256 count = 1;
        for (uint256 i = 0; i + 1 < data.length; ++i) {
            if (data[i] == ":" && data[i + 1] == ":") {
                ++count;
                ++i;
            }
        }
        return count;
    }

    /// @notice Compare two salt strings for field-aware sorting.
    /// @dev Compares field-by-field. Within fields, lexicographic. Fewer remaining fields wins as tiebreaker.
    /// @return -1 if a < b, 0 if equal, 1 if a > b
    function _compareSalt(
        string memory a,
        uint256 fieldsA,
        string memory b,
        uint256 fieldsB
    ) private pure returns (int256) {
        bytes memory bytesA = bytes(a);
        bytes memory bytesB = bytes(b);
        uint256 lenA = bytesA.length;
        uint256 lenB = bytesB.length;

        uint256 i;
        uint256 j;
        uint256 fieldA = 1;
        uint256 fieldB = 1;

        while (i < lenA && j < lenB) {
            bool delimA = i + 1 < lenA && bytesA[i] == ":" && bytesA[i + 1] == ":";
            bool delimB = j + 1 < lenB && bytesB[j] == ":" && bytesB[j + 1] == ":";

            if (delimA && delimB) {
                // Both at field boundary - compare remaining field counts
                if (fieldsA - fieldA < fieldsB - fieldB) return -1;
                if (fieldsA - fieldA > fieldsB - fieldB) return 1;
                // Same remaining, continue to next field
                i += 2;
                j += 2;
                ++fieldA;
                ++fieldB;
            } else if (delimA) {
                return -1; // A's field ended first (shorter field)
            } else if (delimB) {
                return 1; // B's field ended first (shorter field)
            } else {
                if (bytesA[i] < bytesB[j]) return -1;
                if (bytesA[i] > bytesB[j]) return 1;
                ++i;
                ++j;
            }
        }

        // One or both exhausted within same field - longer string wins
        // Note: Different field counts already handled at delimiter boundaries (lines 137-138)
        if (i < lenA) return 1;
        if (j < lenB) return -1;
        return 0;
    }

    function sortedImplementations(
        DeploymentTypes.ImplementationRecord[] memory records
    ) internal pure returns (DeploymentTypes.ImplementationRecord[] memory) {
        uint256 len = records.length;
        DeploymentTypes.ImplementationRecord[] memory sorted = new DeploymentTypes.ImplementationRecord[](len);
        uint256[] memory fieldCounts = new uint256[](len);

        for (uint256 i = 0; i < len; ++i) {
            sorted[i] = records[i];
            fieldCounts[i] = _countFields(records[i].proxy);
        }

        // Selection sort with cached field counts
        for (uint256 i = 0; i < len; ++i) {
            uint256 minIndex = i;
            for (uint256 j = i + 1; j < len; ++j) {
                int256 cmp = _compareSalt(
                    sorted[j].proxy,
                    fieldCounts[j],
                    sorted[minIndex].proxy,
                    fieldCounts[minIndex]
                );
                if (cmp < 0 || (cmp == 0 && sorted[j].deploymentTime < sorted[minIndex].deploymentTime)) {
                    minIndex = j;
                }
            }
            if (minIndex != i) {
                DeploymentTypes.ImplementationRecord memory tmpRec = sorted[i];
                sorted[i] = sorted[minIndex];
                sorted[minIndex] = tmpRec;
                uint256 tmpCount = fieldCounts[i];
                fieldCounts[i] = fieldCounts[minIndex];
                fieldCounts[minIndex] = tmpCount;
            }
        }
        return sorted;
    }

    /// @notice `records` sorted by type, then by time, then by address: each library's deployments together, oldest
    ///         first. Bytes compare as `LibString.cmp` compares them, so the order is the same in any language.
    function sortedLibraries(
        DeploymentTypes.LibraryRecord[] memory records
    ) internal pure returns (DeploymentTypes.LibraryRecord[] memory sorted) {
        uint256 len = records.length;
        sorted = new DeploymentTypes.LibraryRecord[](len);
        for (uint256 i = 0; i < len; ++i) {
            sorted[i] = records[i];
        }
        // Selection sort
        for (uint256 i = 0; i < len; ++i) {
            uint256 first = i;
            for (uint256 j = i + 1; j < len; ++j) {
                int256 byType = LibString.cmp(sorted[j].contractType, sorted[first].contractType);
                bool earlier = byType != 0
                    ? byType < 0
                    : sorted[j].deploymentTime != sorted[first].deploymentTime
                        ? sorted[j].deploymentTime < sorted[first].deploymentTime
                        : sorted[j].libraryAddress < sorted[first].libraryAddress;
                if (earlier) {
                    first = j;
                }
            }
            (sorted[i], sorted[first]) = (sorted[first], sorted[i]);
        }
    }

    function sortedProxies(
        DeploymentTypes.ProxyRecord[] memory records
    ) internal pure returns (DeploymentTypes.ProxyRecord[] memory) {
        uint256 len = records.length;
        DeploymentTypes.ProxyRecord[] memory sorted = new DeploymentTypes.ProxyRecord[](len);
        uint256[] memory fieldCounts = new uint256[](len);

        for (uint256 i = 0; i < len; ++i) {
            sorted[i] = records[i];
            fieldCounts[i] = _countFields(records[i].id);
        }

        // Selection sort with cached field counts
        for (uint256 i = 0; i < len; ++i) {
            uint256 minIndex = i;
            for (uint256 j = i + 1; j < len; ++j) {
                if (_compareSalt(sorted[j].id, fieldCounts[j], sorted[minIndex].id, fieldCounts[minIndex]) < 0) {
                    minIndex = j;
                }
            }
            if (minIndex != i) {
                DeploymentTypes.ProxyRecord memory tmpRec = sorted[i];
                sorted[i] = sorted[minIndex];
                sorted[minIndex] = tmpRec;
                uint256 tmpCount = fieldCounts[i];
                fieldCounts[i] = fieldCounts[minIndex];
                fieldCounts[minIndex] = tmpCount;
            }
        }
        return sorted;
    }

    function _quote(string memory value) private pure returns (string memory) {
        bytes memory data = bytes(value);
        uint256 length = data.length;
        uint256 escapes;
        for (uint256 i = 0; i < length; ++i) {
            if (data[i] == bytes1('"') || data[i] == bytes1("\\")) {
                ++escapes;
            }
        }
        bytes memory buffer = new bytes(length + escapes + 2);
        uint256 index;
        buffer[index++] = bytes1('"');
        for (uint256 i = 0; i < length; ++i) {
            bytes1 char = data[i];
            if (char == bytes1('"') || char == bytes1("\\")) {
                buffer[index++] = bytes1("\\");
            }
            buffer[index++] = char;
        }
        buffer[index] = bytes1('"');
        return string(buffer);
    }

    /// @notice A unix timestamp as ISO 8601 in UTC, `YYYY-MM-DDTHH:MM:SSZ`: the form the state file's times take.
    function formatTimestamp(uint256 timestamp) internal pure returns (string memory) {
        (uint256 year, uint256 month, uint256 day, uint256 hour, uint256 minute, uint256 second) = DateTimeLib
            .timestampToDateTime(timestamp);
        return
            string.concat(
                _pad(year, 4),
                "-",
                _pad(month, 2),
                "-",
                _pad(day, 2),
                "T",
                _pad(hour, 2),
                ":",
                _pad(minute, 2),
                ":",
                _pad(second, 2),
                "Z"
            );
    }

    function _pad(uint256 value, uint256 width) private pure returns (string memory) {
        string memory base = LibString.toString(value);
        bytes memory baseBytes = bytes(base);
        if (baseBytes.length >= width) {
            return base;
        }
        bytes memory buffer = new bytes(width);
        uint256 padLen = width - baseBytes.length;
        for (uint256 i = 0; i < padLen; ++i) {
            buffer[i] = "0";
        }
        for (uint256 i = 0; i < baseBytes.length; ++i) {
            buffer[padLen + i] = baseBytes[i];
        }
        return string(buffer);
    }
}
