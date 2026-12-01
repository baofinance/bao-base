// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {Test} from "forge-std/Test.sol";
import {UUPSUpgradeable} from "@openzeppelin/contracts-upgradeable/proxy/utils/UUPSUpgradeable.sol";
import {DeployedCodeLib} from "@bao-script/snap/DeployedCodeLib.sol";
import {CoverageSkipLib} from "@bao-test/snap/fixtures/CoverageSkipLib.sol";
import {DeployedCodeFixture} from "@bao-test/snap/fixtures/DeployedCodeFixture.sol";
import {DeployedCodeTwinFixture} from "@bao-test/snap/fixtures/DeployedCodeTwinFixture.sol";
import {
    DeployedCodeFixtureLib,
    DeployedCodeLinkingFixture
} from "@bao-test/snap/fixtures/DeployedCodeLinkingFixture.sol";
import {
    DeployedCodeFixtureInnerLib,
    DeployedCodeFixtureOuterLib,
    DeployedCodeNestingFixture
} from "@bao-test/snap/fixtures/DeployedCodeNestingFixture.sol";
import {BatchFileTextLib} from "@bao-test/snap/fixtures/BatchFileTextLib.sol";

/// The fixtures are each in a file named after them, where the code check finds a type's artifact. Each code is read
/// here as this environment holds it, but by the reader of the test that names another.
contract DeployedCodeLibTest is Test {
    /// A copy of the code at `account`, with the byte at `index` changed, at an address of its own.
    function _changedCopy(address account, uint256 index, string memory name) private returns (address copy) {
        bytes memory code = account.code;
        code[index] = code[index] ^ 0x01;
        copy = makeAddr(name);
        vm.etch(copy, code);
    }

    /// The code at `account` with the byte at `index` changed, where it is.
    function _changeInPlace(address account, uint256 index) private {
        bytes memory code = account.code;
        code[index] = code[index] ^ 0x01;
        vm.etch(account, code);
    }

    /// The code at `account` as this environment holds it.
    function _codeHere(address account) private view returns (bytes memory) {
        return account.code;
    }

    /// The code at `account` as this environment holds it, but none at a library: a library's code begins with
    /// `PUSH20` (0x73).
    function _codeButNoLibraries(address account) private view returns (bytes memory code) {
        code = account.code;
        if (code.length != 0 && code[0] == 0x73) {
            code = "";
        }
    }

    // ── installed and upgrades ────────────────────────────────────────────────────────────────────

    /// A batch of no calls installs nothing.
    function test_installed_aBatchOfNoCallsInstallsNothing() public view {
        assertEq(DeployedCodeLib.installed(BatchFileTextLib.batch(new string[](0))).length, 0);
    }

    /// One `upgradeToAndCall` installs its implementation, whatever data it calls it with; a call of another function
    /// installs nothing.
    function test_installed_oneUpgrade() public view {
        address implementation = address(0x1111);
        string[] memory calls = new string[](2);
        calls[0] = BatchFileTextLib.call(
            address(0xA0),
            abi.encodeWithSignature("transferOwnership(address)", address(0xB0))
        );
        calls[1] = BatchFileTextLib.call(
            address(0xA1),
            abi.encodeCall(UUPSUpgradeable.upgradeToAndCall, (implementation, abi.encodeWithSignature("migrate()")))
        );
        address[] memory found = DeployedCodeLib.installed(BatchFileTextLib.batch(calls));
        assertEq(found.length, 1);
        assertEq(found[0], implementation);
    }

    /// A batch of no calls makes no upgrade.
    function test_upgrades_aBatchOfNoCallsMakesNone() public view {
        assertEq(DeployedCodeLib.upgrades(BatchFileTextLib.batch(new string[](0))).length, 0);
    }

    /// One `upgradeToAndCall` is an upgrade of the proxy it calls to its implementation; a call of another function is
    /// none.
    function test_upgrades_oneUpgradeNamesItsProxy() public view {
        (address proxy, address implementation) = (address(0xA1), address(0x1111));
        string[] memory calls = new string[](2);
        calls[0] = BatchFileTextLib.call(address(0xA0), abi.encodeWithSignature("pause()"));
        calls[1] = BatchFileTextLib.call(
            proxy,
            abi.encodeCall(UUPSUpgradeable.upgradeToAndCall, (implementation, abi.encodeWithSignature("migrate()")))
        );
        DeployedCodeLib.Upgrade[] memory found = DeployedCodeLib.upgrades(BatchFileTextLib.batch(calls));
        assertEq(found.length, 1);
        assertEq(found[0].proxy, proxy);
        assertEq(found[0].implementation, implementation);
    }

    /// Several upgrades are each one, in the order of the calls: an implementation installed on two proxies is two.
    function test_upgrades_severalInTheOrderOfTheCalls() public view {
        (address first, address second) = (address(0x1111), address(0x2222));
        string[] memory calls = new string[](4);
        calls[0] = BatchFileTextLib.upgrade(address(0xA0), first);
        calls[1] = BatchFileTextLib.call(address(0xA1), abi.encodeWithSignature("pause()"));
        calls[2] = BatchFileTextLib.upgrade(address(0xA2), second);
        calls[3] = BatchFileTextLib.upgrade(address(0xA3), first);
        DeployedCodeLib.Upgrade[] memory found = DeployedCodeLib.upgrades(BatchFileTextLib.batch(calls));
        assertEq(found.length, 3);
        (address[3] memory proxies, address[3] memory implementations) = (
            [address(0xA0), address(0xA2), address(0xA3)],
            [first, second, first]
        );
        for (uint256 i = 0; i < 3; ++i) {
            assertEq(found[i].proxy, proxies[i], "the proxy");
            assertEq(found[i].implementation, implementations[i], "its implementation");
        }
    }

    /// Several upgrades install each implementation once, in the order first installed.
    function test_installed_severalUpgradesEachOnce() public view {
        (address first, address second) = (address(0x1111), address(0x2222));
        string[] memory calls = new string[](4);
        calls[0] = BatchFileTextLib.upgrade(address(0xA0), first);
        calls[1] = BatchFileTextLib.call(address(0xA1), abi.encodeWithSignature("pause()"));
        calls[2] = BatchFileTextLib.upgrade(address(0xA2), second);
        calls[3] = BatchFileTextLib.upgrade(address(0xA3), first);
        address[] memory found = DeployedCodeLib.installed(BatchFileTextLib.batch(calls));
        assertEq(found.length, 2);
        assertEq(found[0], first);
        assertEq(found[1], second);
    }

    // ── failure ───────────────────────────────────────────────────────────────────────────────────

    /// The code of a type's instance is the type's code in the build.
    function test_failure_noneForTheBuildsCode() public {
        CoverageSkipLib.skipUnderCoverage();
        address fixture = address(new DeployedCodeFixture(7));
        assertEq(DeployedCodeLib.failure(fixture, "DeployedCodeFixture", _codeHere), "");
    }

    /// Two instances whose immutables differ, and so whose codes differ, are both the type's code.
    function test_failure_noneForInstancesWhoseImmutablesDiffer() public {
        CoverageSkipLib.skipUnderCoverage();
        address seven = address(new DeployedCodeFixture(7));
        address eight = address(new DeployedCodeFixture(8));
        assertNotEq(keccak256(seven.code), keccak256(eight.code));
        assertEq(DeployedCodeLib.failure(seven, "DeployedCodeFixture", _codeHere), "");
        assertEq(DeployedCodeLib.failure(eight, "DeployedCodeFixture", _codeHere), "");
    }

    /// The code of a contract linked to an external library holds the library's address, and is the type's code; the
    /// code at that address, which holds its own address, is the library's.
    function test_failure_noneForALinkedLibrary() public {
        CoverageSkipLib.skipUnderCoverage();
        address linking = address(new DeployedCodeLinkingFixture());
        assertEq(DeployedCodeLib.failure(linking, "DeployedCodeLinkingFixture", _codeHere), "");
    }

    /// A code linked to libraries of two files, one of them at two places, and to a library that links another, is
    /// the type's code, each library the library's.
    function test_failure_noneForSeveralLinkedLibraries() public {
        CoverageSkipLib.skipUnderCoverage();
        address nesting = address(new DeployedCodeNestingFixture());
        assertEq(DeployedCodeLib.failure(nesting, "DeployedCodeNestingFixture", _codeHere), "");
    }

    /// Every code is read by the reader given, each linked library's too: a reader that finds no code at the library
    /// names it as 0 bytes, though this environment holds it.
    function test_failure_readsEachCodeByTheReaderGiven() public {
        CoverageSkipLib.skipUnderCoverage();
        address linking = address(new DeployedCodeLinkingFixture());
        address library_ = address(DeployedCodeFixtureLib);
        uint256 length = library_.code.length;
        assertGt(length, 0, "this environment holds the library");
        assertEq(
            DeployedCodeLib.failure(linking, "DeployedCodeLinkingFixture", _codeButNoLibraries),
            string.concat(
                string.concat("the code at ", vm.toString(linking), " links DeployedCodeFixtureLib at "),
                string.concat(vm.toString(library_), ": the code at ", vm.toString(library_)),
                string.concat(" is 0 bytes, and DeployedCodeFixtureLib's in the build ", vm.toString(length))
            )
        );
    }

    /// A linked library whose code differs from the library's in the build is named, with the code that links it.
    function test_failure_aLinkedLibraryOfOtherCodeIsNamed() public {
        CoverageSkipLib.skipUnderCoverage();
        address linking = address(new DeployedCodeLinkingFixture());
        address library_ = address(DeployedCodeFixtureLib);
        _changeInPlace(library_, 30);
        assertEq(
            DeployedCodeLib.failure(linking, "DeployedCodeLinkingFixture", _codeHere),
            string.concat(
                string.concat("the code at ", vm.toString(linking), " links DeployedCodeFixtureLib at "),
                string.concat(vm.toString(library_), ": the code at ", vm.toString(library_)),
                " differs from DeployedCodeFixtureLib's in the build in 1 byte, at 30"
            )
        );
    }

    /// A library's code holds the address it is at, written there by its creation: a byte of it changed is a byte
    /// that differs.
    function test_failure_aLinkedLibraryHoldingAnotherAddressIsNamed() public {
        CoverageSkipLib.skipUnderCoverage();
        address linking = address(new DeployedCodeLinkingFixture());
        address library_ = address(DeployedCodeFixtureLib);
        _changeInPlace(library_, 5);
        assertEq(
            DeployedCodeLib.failure(linking, "DeployedCodeLinkingFixture", _codeHere),
            string.concat(
                string.concat("the code at ", vm.toString(linking), " links DeployedCodeFixtureLib at "),
                string.concat(vm.toString(library_), ": the code at ", vm.toString(library_)),
                " differs from DeployedCodeFixtureLib's in the build in 1 byte, at 5"
            )
        );
    }

    /// A library linked at an address with no code is named, with the length of its code in the build.
    function test_failure_aLinkedLibraryWithNoCodeIsNamed() public {
        CoverageSkipLib.skipUnderCoverage();
        address linking = address(new DeployedCodeLinkingFixture());
        address library_ = address(DeployedCodeFixtureLib);
        uint256 length = library_.code.length;
        vm.etch(library_, "");
        assertEq(
            DeployedCodeLib.failure(linking, "DeployedCodeLinkingFixture", _codeHere),
            string.concat(
                string.concat("the code at ", vm.toString(linking), " links DeployedCodeFixtureLib at "),
                string.concat(vm.toString(library_), ": the code at ", vm.toString(library_)),
                string.concat(" is 0 bytes, and DeployedCodeFixtureLib's in the build ", vm.toString(length))
            )
        );
    }

    /// A library linked by a linked library is compared too, and named with each code that links it.
    function test_failure_aLibraryLinkedByALinkedLibraryIsNamed() public {
        CoverageSkipLib.skipUnderCoverage();
        address nesting = address(new DeployedCodeNestingFixture());
        (address outer, address inner) = (address(DeployedCodeFixtureOuterLib), address(DeployedCodeFixtureInnerLib));
        _changeInPlace(inner, 30);
        assertEq(
            DeployedCodeLib.failure(nesting, "DeployedCodeNestingFixture", _codeHere),
            string.concat(
                string.concat("the code at ", vm.toString(nesting), " links DeployedCodeFixtureOuterLib at "),
                string.concat(vm.toString(outer), ": the code at ", vm.toString(outer)),
                string.concat(" links DeployedCodeFixtureInnerLib at ", vm.toString(inner), ": the code at "),
                vm.toString(inner),
                " differs from DeployedCodeFixtureInnerLib's in the build in 1 byte, at 30"
            )
        );
    }

    /// A code that holds two addresses for one library is not the type's code: both are named, each with its place.
    function test_failure_aLibraryLinkedAtTwoAddressesIsNamed() public {
        CoverageSkipLib.skipUnderCoverage();
        address nesting = address(new DeployedCodeNestingFixture());
        address library_ = address(DeployedCodeFixtureLib);
        address another = makeAddr("another library");
        string memory libraryHex = vm.replace(vm.toString(abi.encodePacked(library_)), "0x", "");
        string memory anotherHex = vm.replace(vm.toString(abi.encodePacked(another)), "0x", "");
        string[] memory parts = vm.split(vm.toString(nesting.code), libraryHex);
        assertEq(parts.length, 3, "the fixture's code holds the library's address at two places");
        // parts[0] starts with "0x"; each byte is two hex digits
        uint256 first = (bytes(parts[0]).length - 2) / 2;
        uint256 second = first + 20 + bytes(parts[1]).length / 2;
        address copy = makeAddr("two addresses");
        vm.etch(copy, vm.parseBytes(string.concat(parts[0], libraryHex, parts[1], anotherHex, parts[2])));
        assertEq(
            DeployedCodeLib.failure(copy, "DeployedCodeNestingFixture", _codeHere),
            string.concat(
                string.concat("the code at ", vm.toString(copy), " links DeployedCodeFixtureLib at "),
                string.concat(vm.toString(library_), ", at byte ", vm.toString(first), ", and at "),
                string.concat(vm.toString(another), ", at byte ", vm.toString(second))
            )
        );
    }

    /// A code whose metadata differs, as it does when only a comment of its source changed, is the type's code.
    function test_failure_noneWhenOnlyTheMetadataDiffers() public {
        CoverageSkipLib.skipUnderCoverage();
        address fixture = address(new DeployedCodeFixture(7));
        // the metadata's IPFS hash ends 11 bytes before the code's end, where the compiler's version and the map's
        // length follow it
        address copy = _changedCopy(fixture, fixture.code.length - 12, "metadata changed");
        assertEq(DeployedCodeLib.failure(copy, "DeployedCodeFixture", _codeHere), "");
    }

    /// A code with one byte changed outside the immutables, the libraries' addresses and the metadata is not the
    /// type's code, and the byte is named.
    function test_failure_oneByteOfCodeChangedIsNamed() public {
        CoverageSkipLib.skipUnderCoverage();
        address fixture = address(new DeployedCodeFixture(7));
        address copy = _changedCopy(fixture, 1, "code changed");
        assertEq(
            DeployedCodeLib.failure(copy, "DeployedCodeFixture", _codeHere),
            string.concat(
                "the code at ",
                vm.toString(copy),
                " differs from DeployedCodeFixture's in the build in 1 byte, at 1"
            )
        );
    }

    /// A code of another length is not the type's code, and both lengths are named.
    function test_failure_aLongerCodeIsNamed() public {
        CoverageSkipLib.skipUnderCoverage();
        address fixture = address(new DeployedCodeFixture(7));
        address longer = makeAddr("longer");
        vm.etch(longer, bytes.concat(fixture.code, hex"00"));
        assertEq(
            DeployedCodeLib.failure(longer, "DeployedCodeFixture", _codeHere),
            string.concat(
                "the code at ",
                vm.toString(longer),
                " is ",
                vm.toString(fixture.code.length + 1),
                " bytes, and DeployedCodeFixture's in the build ",
                vm.toString(fixture.code.length)
            )
        );
    }

    /// The code of one type is not another's: it is compared with the other type's artifact, and the artifact nearest
    /// it is named.
    function test_failure_anotherTypesCodeIsNamed() public {
        CoverageSkipLib.skipUnderCoverage();
        address fixture = address(new DeployedCodeFixture(7));
        address linking = address(new DeployedCodeLinkingFixture());
        assertEq(
            DeployedCodeLib.failure(fixture, "DeployedCodeLinkingFixture", _codeHere),
            string.concat(
                "the code at ",
                vm.toString(fixture),
                " is ",
                vm.toString(fixture.code.length),
                " bytes, and DeployedCodeLinkingFixture's in the build ",
                vm.toString(linking.code.length),
                "; the artifact nearest it is DeployedCodeFixture.sol/DeployedCodeFixture.json"
            )
        );
    }

    /// A type the build has no artifact of has no code to compare with.
    function test_failure_aTypeTheBuildLacksIsNamed() public {
        address fixture = address(new DeployedCodeFixture(7));
        assertEq(
            DeployedCodeLib.failure(fixture, "DeployedCodeNoSuchFixture", _codeHere),
            "the build has no artifact DeployedCodeNoSuchFixture.sol/DeployedCodeNoSuchFixture.json"
        );
    }

    /// Two types whose codes differ only in their metadata have the same code: an instance of each is the code of
    /// both, whichever artifact forge's lookup names.
    function test_failure_typesOfTheSameCodeAreEachOthers() public {
        CoverageSkipLib.skipUnderCoverage();
        address fixture = address(new DeployedCodeFixture(7));
        address twin = address(new DeployedCodeTwinFixture(7));
        assertNotEq(keccak256(fixture.code), keccak256(twin.code));
        assertEq(DeployedCodeLib.failure(fixture, "DeployedCodeTwinFixture", _codeHere), "");
        assertEq(DeployedCodeLib.failure(twin, "DeployedCodeFixture", _codeHere), "");
        assertEq(DeployedCodeLib.failure(twin, "DeployedCodeTwinFixture", _codeHere), "");
    }

    /// An account with no code has no type's code.
    function test_failure_noCodeIsNamed() public {
        address empty = address(0xBEEF);
        assertEq(
            DeployedCodeLib.failure(empty, "DeployedCodeFixture", _codeHere),
            string.concat(vm.toString(empty), " has no code")
        );
    }

    /// A code no artifact of the build is near is no type's code.
    function test_failure_noArtifactNearIsNamed() public {
        address stranger = makeAddr("stranger");
        vm.etch(stranger, hex"6000");
        assertEq(
            DeployedCodeLib.failure(stranger, "DeployedCodeFixture", _codeHere),
            string.concat("no artifact of the build is near the code at ", vm.toString(stranger))
        );
    }
}
