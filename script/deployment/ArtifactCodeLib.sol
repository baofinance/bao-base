// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {Vm} from "forge-std/Vm.sol";

/// @title ArtifactCodeLib
/// @notice What the build's artifact of a code says about it: the source file and contract it was compiled from, the
/// external libraries it links and where it holds their addresses, and whether a code is the artifact's.
/// @dev A code and its artifact's code are compared exactly, but for three kinds of bytes, set to zero on both sides
/// first, where the artifact places them: the immutables, which a constructor writes into the code; the addresses of
/// the external libraries linked into it; and the compiler's metadata, which ends the code and changes with any edit to
/// the sources it was compiled from, a comment's included. A library's code begins by pushing its own address, which
/// its artifact holds as 20 zero bytes and its creation writes (Solidity's call protection for libraries): there, the
/// code holds the address it is at.
library ArtifactCodeLib {
    Vm private constant vm = Vm(address(uint160(uint256(keccak256("hevm cheat code")))));

    /// @notice The code at `account` differs from the code of the artifact forge's lookup names for it.
    error CodeIsNotTheArtifacts(address account, string artifact, string difference);
    /// @notice The code at `account` holds two addresses for one library it links.
    error LinkPlacesDiffer(address account, string library_, address first, address other);

    /// A range of bytes in a code, as an artifact gives it: its fields in the order a JSON object's are decoded in.
    struct Range {
        uint256 length;
        uint256 start;
    }

    /// A library a code links, as the code's artifact gives it: the file the library is in, its name, and each place
    /// the code holds its address.
    struct Link {
        string file;
        string name;
        Range[] places;
    }

    /// The path of the build's artifact of the code at `account`, read, and checked to be that code's: forge's lookup
    /// by deployed code names the nearest artifact, and is no identity check. Reverts when the code differs from it.
    function artifactOf(address account) internal view returns (string memory path, string memory json) {
        bytes memory code = account.code;
        path = vm.getArtifactPathByDeployedCode(code);
        json = vm.readFile(path);
        string memory found = difference(account, bytes.concat(code), json, path);
        if (bytes(found).length != 0) {
            revert CodeIsNotTheArtifacts(account, path, found);
        }
    }

    /// The source file and contract an artifact was compiled from, as the compiler names them: the file's path from the
    /// project's root, as in `src/minter/Minter_v4.sol`.
    function compilationTarget(
        string memory json
    ) internal pure returns (string memory source, string memory contractName) {
        source = vm.parseJsonKeys(json, ".metadata.settings.compilationTarget")[0];
        contractName = vm.parseJsonString(
            json,
            string.concat(".metadata.settings.compilationTarget['", source, "']")
        );
    }

    /// The address `code`, the code at `account`, holds for `link`, the same at each of its places.
    function linked(address account, bytes memory code, Link memory link) internal pure returns (address first) {
        first = address(bytes20(slice(code, link.places[0].start, link.places[0].start + 20)));
        for (uint256 p = 1; p < link.places.length; ++p) {
            address other = address(bytes20(slice(code, link.places[p].start, link.places[p].start + 20)));
            if (other != first) {
                revert LinkPlacesDiffer(account, link.name, first, other);
            }
        }
    }

    /// How `code`, the code at `account`, differs from the code of the artifact `json`, of the type `name`, or "" when
    /// it does not: the two lengths, or the bytes that differ once both are set to zero where the artifact places the
    /// immutables, the libraries' addresses and the metadata, with a library's own address where its code pushes it.
    /// It sets bytes of `code` to zero.
    function difference(
        address account,
        bytes memory code,
        string memory json,
        string memory name
    ) internal view returns (string memory) {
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
                    name,
                    "'s in the build ",
                    vm.toString(built.length)
                );
        }
        // a library's code begins with `PUSH20` (0x73) and its own address, 20 zero bytes in its artifact
        if (built.length > 20 && built[0] == 0x73 && bytes20(slice(built, 1, 21)) == bytes20(0)) {
            bytes20 own = bytes20(account);
            for (uint256 i = 0; i < 20; ++i) {
                built[1 + i] = own[i];
            }
        }
        // forge writes no `immutableReferences` for a contract with no immutables, and `linkReferences` always
        if (vm.keyExistsJson(json, ".deployedBytecode.immutableReferences")) {
            string[] memory immutables = vm.parseJsonKeys(json, ".deployedBytecode.immutableReferences");
            for (uint256 i = 0; i < immutables.length; ++i) {
                string memory key = string.concat(".deployedBytecode.immutableReferences['", immutables[i], "']");
                _zero(code, built, abi.decode(vm.parseJson(json, key), (Range[])));
            }
        }
        Link[] memory found = links(json);
        for (uint256 i = 0; i < found.length; ++i) {
            _zero(code, built, found[i].places);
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
                name,
                "'s in the build in ",
                vm.toString(differing),
                differing == 1 ? " byte, at " : " bytes, the first at ",
                vm.toString(first)
            );
    }

    /// Each library the code of the artifact `json` links, in the order of the artifact's files and of each file's
    /// libraries. The file is the last part of the link's path: forge names the folder of a library's artifact after
    /// it, as a contract's.
    function links(string memory json) internal pure returns (Link[] memory found) {
        found = new Link[](0);
        string[] memory sources = vm.parseJsonKeys(json, ".deployedBytecode.linkReferences");
        for (uint256 s = 0; s < sources.length; ++s) {
            string memory source = string.concat(".deployedBytecode.linkReferences['", sources[s], "']");
            string[] memory parts = vm.split(sources[s], "/");
            string[] memory libraries = vm.parseJsonKeys(json, source);
            Link[] memory longer = new Link[](found.length + libraries.length);
            for (uint256 i = 0; i < found.length; ++i) {
                longer[i] = found[i];
            }
            for (uint256 l = 0; l < libraries.length; ++l) {
                string memory key = string.concat(source, "['", libraries[l], "']");
                longer[found.length + l] = Link(
                    parts[parts.length - 1],
                    libraries[l],
                    abi.decode(vm.parseJson(json, key), (Range[]))
                );
            }
            found = longer;
        }
    }

    function slice(bytes memory text, uint256 start, uint256 end) internal pure returns (bytes memory part) {
        part = new bytes(end - start);
        for (uint256 i = 0; i < part.length; ++i) {
            part[i] = text[start + i];
        }
    }

    /// `code` and `built` set to zero at `ranges`.
    function _zero(bytes memory code, bytes memory built, Range[] memory ranges) private pure {
        for (uint256 r = 0; r < ranges.length; ++r) {
            for (uint256 i = ranges[r].start; i < ranges[r].start + ranges[r].length; ++i) {
                (code[i], built[i]) = (0, 0);
            }
        }
    }
}
