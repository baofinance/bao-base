// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {Vm} from "forge-std/Vm.sol";
import {UUPSUpgradeable} from "@openzeppelin/contracts-upgradeable/proxy/utils/UUPSUpgradeable.sol";

import {ArtifactCodeLib} from "@bao-script/deployment/ArtifactCodeLib.sol";

/// @title DeployedCodeLib
/// @notice Which upgrades a Safe batch makes and which implementations it installs, and whether the code at an address
/// is a type's code in the build, with each library it links.
/// @dev The comparison of a code with its artifact is `ArtifactCodeLib.difference`'s. Each library the code links is
/// compared the same way, and so is each library a library links: the code at the address the code holds for it, with
/// the library's artifact, `<build>/<File>.sol/<Library>.json`, `File` the file the library is in. Each place that
/// holds a library's address holds the same address.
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
            (address implementation, ) = abi.decode(ArtifactCodeLib.slice(data, 4, data.length), (address, bytes));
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
            build = string(ArtifactCodeLib.slice(text, 0, cut));
            string memory nearestArtifact = string(ArtifactCodeLib.slice(text, cut + 1, text.length));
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
        string memory difference = ArtifactCodeLib.difference(account, bytes.concat(code), json, name);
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
        ArtifactCodeLib.Link[] memory links = ArtifactCodeLib.links(json);
        for (uint256 i = 0; i < links.length; ++i) {
            string memory linksAt = string.concat(
                "the code at ",
                vm.toString(account),
                " links ",
                links[i].name,
                " at "
            );
            ArtifactCodeLib.Range[] memory places = links[i].places;
            address linked = address(bytes20(ArtifactCodeLib.slice(code, places[0].start, places[0].start + 20)));
            for (uint256 p = 1; p < places.length; ++p) {
                address other = address(
                    bytes20(ArtifactCodeLib.slice(code, places[p].start, places[p].start + 20))
                );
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

    function _transaction(uint256 index) private pure returns (string memory) {
        return string.concat(".transactions[", vm.toString(index), "]");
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
