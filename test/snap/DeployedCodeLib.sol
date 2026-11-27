// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {Vm} from "forge-std/Vm.sol";
import {UUPSUpgradeable} from "@openzeppelin/contracts-upgradeable/proxy/utils/UUPSUpgradeable.sol";

/// @title DeployedCodeLib
/// @notice Which implementations a Safe batch installs, and whether the code at an address is a type's code in the
/// build.
/// @dev The code at the address and the type's code in the build are compared exactly, but for three kinds of bytes,
/// set to zero on both sides first, where the type's artifact places them: the immutables, which a constructor writes
/// into the code; the addresses of the external libraries linked into it; and the compiler's metadata, which ends the
/// code and changes with any edit to the sources it was compiled from, a comment's included. The code of a contract it
/// creates is part of it, that contract's metadata included.
/// The type's artifact is `<build>/<Type>.sol/<Type>.json`, as forge writes the artifact of a contract in a file named
/// after it; the build's folder is the folder of the artifact forge's lookup by deployed code names. The lookup finds
/// only the folder. It is no identity check: on forge 1.10.0 it named a contract's artifact for a copy of its code with
/// one byte changed, and two types of the same code would leave it a choice.
library DeployedCodeLib {
    Vm private constant vm = Vm(address(uint160(uint256(keccak256("hevm cheat code")))));

    /// The message of forge's `CheatcodeError(string)` revert when no artifact of the build is near the code.
    string private constant NO_ARTIFACT = "vm.getArtifactPathByDeployedCode: no matching artifact found";

    /// A range of bytes in a code, as an artifact gives it: its fields in the order a JSON object's are decoded in.
    struct Range {
        uint256 length;
        uint256 start;
    }

    /// Each implementation the calls of a batch install by `upgradeToAndCall`, its first argument, once each, in the
    /// order of the calls. `batch` is a batch file's content: the Safe Transaction Builder's JSON.
    function installed(string memory batch) internal view returns (address[] memory implementations) {
        implementations = new address[](0);
        for (uint256 i = 0; vm.keyExistsJson(batch, _transaction(i)); ++i) {
            bytes memory data = vm.parseJsonBytes(batch, string.concat(_transaction(i), ".data"));
            if (bytes4(data) != UUPSUpgradeable.upgradeToAndCall.selector) {
                continue;
            }
            bytes memory arguments = new bytes(data.length - 4);
            for (uint256 b = 0; b < arguments.length; ++b) {
                arguments[b] = data[b + 4];
            }
            (address implementation, ) = abi.decode(arguments, (address, bytes));
            if (!_includes(implementations, implementation)) {
                address[] memory longer = new address[](implementations.length + 1);
                for (uint256 j = 0; j < implementations.length; ++j) {
                    longer[j] = implementations[j];
                }
                longer[implementations.length] = implementation;
                implementations = longer;
            }
        }
    }

    /// What differs between the code at `account` and `contractType`'s code in the build, or "" when nothing does:
    /// that the account has no code, that no artifact of the build is near its code, that the build has no artifact
    /// of the type, the two lengths, or the bytes that differ, with the artifact nearest the code when it is another.
    function failure(address account, string memory contractType) internal view returns (string memory) {
        bytes memory code = account.code;
        string memory at = vm.toString(account);
        if (code.length == 0) {
            return string.concat(at, " has no code");
        }
        string memory nearest;
        try vm.getArtifactPathByDeployedCode(code) returns (string memory found) {
            nearest = found;
        } catch (bytes memory reason) {
            if (keccak256(reason) != keccak256(abi.encodeWithSignature("CheatcodeError(string)", NO_ARTIFACT))) {
                assembly ("memory-safe") {
                    revert(add(reason, 0x20), mload(reason))
                }
            }
            return string.concat("no artifact of the build is near the code at ", at);
        }
        // the lookup's path is `<build>/<File>.sol/<Contract>.json`: the build's folder is all before its last two parts
        bytes memory text = bytes(nearest);
        uint256 cut = text.length;
        uint256 slashes;
        while (slashes < 2) {
            --cut;
            if (text[cut] == "/") {
                ++slashes;
            }
        }
        string memory build = string(_slice(text, 0, cut));
        string memory nearestArtifact = string(_slice(text, cut + 1, text.length));
        string memory artifact = string.concat(contractType, ".sol/", contractType, ".json");
        string memory path = string.concat(build, "/", artifact);
        if (!vm.exists(path)) {
            return string.concat("the build has no artifact ", artifact);
        }
        string memory difference = _difference(code, vm.readFile(path), contractType);
        if (bytes(difference).length == 0) {
            return "";
        }
        string memory note = keccak256(bytes(nearestArtifact)) == keccak256(bytes(artifact))
            ? ""
            : string.concat("; the artifact nearest it is ", nearestArtifact);
        return string.concat("the code at ", at, " ", difference, note);
    }

    /// How `code` differs from the code of the artifact `json`, of the type `contractType`, or "" when it does not:
    /// the two lengths, or the bytes that differ once both are set to zero where the artifact places the immutables,
    /// the libraries' addresses and the metadata. Split from `failure`, which is otherwise too deep for the stack.
    function _difference(
        bytes memory code,
        string memory json,
        string memory contractType
    ) private view returns (string memory) {
        // a library's address is a placeholder in the artifact, `__$` and 34 hex digits and `$__`: 20 bytes, set to
        // zero below with the libraries' addresses
        string memory object = vm.parseJsonString(json, ".deployedBytecode.object");
        bytes memory built = vm.parseBytes(vm.replace(vm.replace(object, "__$", "000"), "$__", "000"));
        if (built.length != code.length) {
            return
                string.concat(
                    "is ",
                    vm.toString(code.length),
                    " bytes, and ",
                    contractType,
                    "'s in the build ",
                    vm.toString(built.length)
                );
        }
        // forge writes no `immutableReferences` for a contract with no immutables, and `linkReferences` always
        if (vm.keyExistsJson(json, ".deployedBytecode.immutableReferences")) {
            string[] memory immutables = vm.parseJsonKeys(json, ".deployedBytecode.immutableReferences");
            for (uint256 i = 0; i < immutables.length; ++i) {
                string memory key = string.concat(".deployedBytecode.immutableReferences['", immutables[i], "']");
                _zero(code, built, abi.decode(vm.parseJson(json, key), (Range[])));
            }
        }
        string[] memory sources = vm.parseJsonKeys(json, ".deployedBytecode.linkReferences");
        for (uint256 s = 0; s < sources.length; ++s) {
            string memory source = string.concat(".deployedBytecode.linkReferences['", sources[s], "']");
            string[] memory libraries = vm.parseJsonKeys(json, source);
            for (uint256 l = 0; l < libraries.length; ++l) {
                string memory key = string.concat(source, "['", libraries[l], "']");
                _zero(code, built, abi.decode(vm.parseJson(json, key), (Range[])));
            }
        }
        // the metadata is the CBOR map that ends the code, followed by the map's length in two bytes; a map's first
        // byte is of major type 5, 0xa0 to 0xbf
        uint256 mapLength = (uint256(uint8(built[built.length - 2])) << 8) | uint8(built[built.length - 1]);
        if (mapLength + 2 < built.length && (uint8(built[built.length - 2 - mapLength]) >> 5) == 5) {
            Range[] memory metadata = new Range[](1);
            metadata[0] = Range(mapLength + 2, built.length - 2 - mapLength);
            _zero(code, built, metadata);
        }
        if (keccak256(code) == keccak256(built)) {
            return "";
        }
        uint256 differing;
        uint256 first;
        for (uint256 i = 0; i < code.length; ++i) {
            if (code[i] != built[i]) {
                if (differing == 0) {
                    first = i;
                }
                ++differing;
            }
        }
        return
            string.concat(
                "differs from ",
                contractType,
                "'s in the build in ",
                vm.toString(differing),
                differing == 1 ? " byte, at " : " bytes, the first at ",
                vm.toString(first)
            );
    }

    function _slice(bytes memory text, uint256 start, uint256 end) private pure returns (bytes memory part) {
        part = new bytes(end - start);
        for (uint256 i = 0; i < part.length; ++i) {
            part[i] = text[start + i];
        }
    }

    function _transaction(uint256 index) private pure returns (string memory) {
        return string.concat(".transactions[", vm.toString(index), "]");
    }

    /// `code` and `built` set to zero at `ranges`.
    function _zero(bytes memory code, bytes memory built, Range[] memory ranges) private pure {
        for (uint256 r = 0; r < ranges.length; ++r) {
            for (uint256 i = ranges[r].start; i < ranges[r].start + ranges[r].length; ++i) {
                (code[i], built[i]) = (0, 0);
            }
        }
    }

    function _includes(address[] memory accounts, address account) private pure returns (bool) {
        for (uint256 i = 0; i < accounts.length; ++i) {
            if (accounts[i] == account) {
                return true;
            }
        }
        return false;
    }
}
