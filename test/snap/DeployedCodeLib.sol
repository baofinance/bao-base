// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {Vm} from "forge-std/Vm.sol";
import {UUPSUpgradeable} from "@openzeppelin/contracts-upgradeable/proxy/utils/UUPSUpgradeable.sol";

/// @title DeployedCodeLib
/// @notice Which upgrades a Safe batch makes and which implementations it installs, and whether the code at an address
/// is a type's code in the build, with each library it links.
/// @dev The code at the address and the type's code in the build are compared exactly, but for three kinds of bytes,
/// set to zero on both sides first, where the type's artifact places them: the immutables, which a constructor writes
/// into the code; the addresses of the external libraries linked into it; and the compiler's metadata, which ends the
/// code and changes with any edit to the sources it was compiled from, a comment's included. The code of a contract it
/// creates is part of it, that contract's metadata included.
/// Each library the code links is compared the same way, and so is each library a library links: the code at the
/// address the code holds for it, with the library's artifact, `<build>/<File>.sol/<Library>.json`, `File` the file
/// the library is in. Each place that holds a library's address holds the same address. A library's code begins by
/// pushing its own address, which its artifact holds as 20 zero bytes and its creation writes (Solidity's call
/// protection for libraries): there, the code holds the address it is at.
/// Every code is read by the reader the caller gives, the account's and each library's. A check of a node gives one that
/// asks the node (`DeploymentSnapLib.codeOnChainAt`): before any test runs, forge places its own copy of each library of
/// the build at the address its deterministic deployer gives the library, and a fork holds that copy there, whatever
/// the node holds.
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

    /// A library a code links, as the code's artifact gives it: the file the library is in, its name, and each place
    /// the code holds its address.
    struct Link {
        string file;
        string name;
        Range[] places;
    }

    /// What each comparison of a code with the build reads by: the build's folder, and the reader of the code at an
    /// address.
    struct Comparison {
        string build;
        function(address) returns (bytes memory) codeOf;
    }

    /// An upgrade a call of a batch makes: the proxy it calls, and the implementation `upgradeToAndCall` installs in it,
    /// its first argument.
    struct Upgrade {
        address proxy;
        address implementation;
    }

    /// Each upgrade the calls of a batch make by `upgradeToAndCall`, in the order of the calls. `batch` is a batch
    /// file's content: the Safe Transaction Builder's JSON.
    function upgrades(string memory batch) internal view returns (Upgrade[] memory found) {
        found = new Upgrade[](0);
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
            Upgrade[] memory longer = new Upgrade[](found.length + 1);
            for (uint256 j = 0; j < found.length; ++j) {
                longer[j] = found[j];
            }
            longer[found.length] = Upgrade(
                vm.parseJsonAddress(batch, string.concat(_transaction(i), ".to")),
                implementation
            );
            found = longer;
        }
    }

    /// Each implementation the calls of a batch install by `upgradeToAndCall`, once each, in the order of the calls.
    /// `batch` is a batch file's content: the Safe Transaction Builder's JSON.
    function installed(string memory batch) internal view returns (address[] memory implementations) {
        Upgrade[] memory made = upgrades(batch);
        implementations = new address[](0);
        for (uint256 i = 0; i < made.length; ++i) {
            if (!_includes(implementations, made[i].implementation)) {
                address[] memory longer = new address[](implementations.length + 1);
                for (uint256 j = 0; j < implementations.length; ++j) {
                    longer[j] = implementations[j];
                }
                longer[implementations.length] = made[i].implementation;
                implementations = longer;
            }
        }
    }

    /// What differs between the code at `account` and `contractType`'s code in the build, or "" when nothing does:
    /// that the account has no code, that no artifact of the build is near its code, that the build has no artifact
    /// of the type, the two lengths, or the bytes that differ, with the artifact nearest the code when it is another;
    /// or the first library it links that is not the build's, and what differs in it. Each code is read by `codeOf`.
    function failure(
        address account,
        string memory contractType,
        function(address) returns (bytes memory) codeOf
    ) internal returns (string memory) {
        bytes memory code = codeOf(account);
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
        string memory artifact = string.concat(contractType, ".sol/", contractType, ".json");
        string memory build;
        string memory note;
        // each block of what follows keeps its locals to itself, which the stack holds no more of
        {
            // the lookup's path is `<build>/<File>.sol/<Contract>.json`: the build's folder is all before its last two
            // parts
            bytes memory text = bytes(nearest);
            uint256 cut = text.length;
            uint256 slashes;
            while (slashes < 2) {
                --cut;
                if (text[cut] == "/") {
                    ++slashes;
                }
            }
            build = string(_slice(text, 0, cut));
            string memory nearestArtifact = string(_slice(text, cut + 1, text.length));
            note = keccak256(bytes(nearestArtifact)) == keccak256(bytes(artifact))
                ? ""
                : string.concat("; the artifact nearest it is ", nearestArtifact);
        }
        return _failure(Comparison(build, codeOf), account, code, artifact, contractType, note);
    }

    /// What differs between `code`, the code at `account`, and `name`'s, the artifact `artifact` of the comparison's
    /// build, or "" when nothing does: that the build has no such artifact; the two lengths or the bytes that differ,
    /// followed by `note`; or the first library the code links that is not the build's, and what differs in it.
    function _failure(
        Comparison memory comparison,
        address account,
        bytes memory code,
        string memory artifact,
        string memory name,
        string memory note
    ) private returns (string memory) {
        string memory json;
        {
            string memory path = string.concat(comparison.build, "/", artifact);
            if (!vm.exists(path)) {
                return string.concat("the build has no artifact ", artifact);
            }
            json = vm.readFile(path);
        }
        // the comparison sets bytes to zero, in a copy
        string memory difference = _difference(account, bytes.concat(code), json, name);
        if (bytes(difference).length != 0) {
            return string.concat("the code at ", vm.toString(account), " ", difference, note);
        }
        return _linksFailure(comparison, account, code, json);
    }

    /// The first library `code`, the code at `account` of the artifact `json`, links whose code is not the library's in
    /// the build, and what differs in it, or "" when each is: two places holding different addresses, or what differs
    /// between the code the comparison reads at the address and the library's. Split from `_failure`, which is otherwise
    /// too deep for the stack.
    function _linksFailure(
        Comparison memory comparison,
        address account,
        bytes memory code,
        string memory json
    ) private returns (string memory) {
        Link[] memory links = _links(json);
        for (uint256 i = 0; i < links.length; ++i) {
            string memory linksAt = string.concat(
                "the code at ",
                vm.toString(account),
                " links ",
                links[i].name,
                " at "
            );
            Range[] memory places = links[i].places;
            address linked = address(bytes20(_slice(code, places[0].start, places[0].start + 20)));
            for (uint256 p = 1; p < places.length; ++p) {
                address other = address(bytes20(_slice(code, places[p].start, places[p].start + 20)));
                if (other != linked) {
                    return
                        string.concat(
                            linksAt,
                            string.concat(vm.toString(linked), ", at byte ", vm.toString(places[0].start)),
                            string.concat(", and at ", vm.toString(other), ", at byte ", vm.toString(places[p].start))
                        );
                }
            }
            string memory found = _failure(
                comparison,
                linked,
                comparison.codeOf(linked),
                string.concat(links[i].file, "/", links[i].name, ".json"),
                links[i].name,
                ""
            );
            if (bytes(found).length != 0) {
                return string.concat(linksAt, vm.toString(linked), ": ", found);
            }
        }
        return "";
    }

    /// How `code`, the code at `account`, differs from the code of the artifact `json`, of the type `name`, or "" when
    /// it does not: the two lengths, or the bytes that differ once both are set to zero where the artifact places the
    /// immutables, the libraries' addresses and the metadata, with a library's own address where its code pushes it.
    /// It sets bytes of `code` to zero. Split from `_failure`, which is otherwise too deep for the stack.
    function _difference(
        address account,
        bytes memory code,
        string memory json,
        string memory name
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
                    name,
                    "'s in the build ",
                    vm.toString(built.length)
                );
        }
        // a library's code begins with `PUSH20` (0x73) and its own address, 20 zero bytes in its artifact
        if (built.length > 20 && built[0] == 0x73 && bytes20(_slice(built, 1, 21)) == bytes20(0)) {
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
        Link[] memory links = _links(json);
        for (uint256 i = 0; i < links.length; ++i) {
            _zero(code, built, links[i].places);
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
    function _links(string memory json) private pure returns (Link[] memory links) {
        links = new Link[](0);
        string[] memory sources = vm.parseJsonKeys(json, ".deployedBytecode.linkReferences");
        for (uint256 s = 0; s < sources.length; ++s) {
            string memory source = string.concat(".deployedBytecode.linkReferences['", sources[s], "']");
            string[] memory parts = vm.split(sources[s], "/");
            string[] memory libraries = vm.parseJsonKeys(json, source);
            Link[] memory longer = new Link[](links.length + libraries.length);
            for (uint256 i = 0; i < links.length; ++i) {
                longer[i] = links[i];
            }
            for (uint256 l = 0; l < libraries.length; ++l) {
                string memory key = string.concat(source, "['", libraries[l], "']");
                longer[links.length + l] = Link(
                    parts[parts.length - 1],
                    libraries[l],
                    abi.decode(vm.parseJson(json, key), (Range[]))
                );
            }
            links = longer;
        }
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
