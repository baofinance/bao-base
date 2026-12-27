// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {Test} from "forge-std/Test.sol";
import {ArtifactCodeLib} from "@bao-script/deployment/ArtifactCodeLib.sol";
import {DeploymentState} from "@bao-script/deployment/DeploymentState.sol";
import {DeploymentTypes} from "@bao-script/deployment/DeploymentTypes.sol";
import {JsonParser} from "@bao-script/deployment/JsonParser.sol";
import {LibString} from "@solady/utils/LibString.sol";
import {CoverageSkipLib} from "@bao-test/snap/fixtures/CoverageSkipLib.sol";
import {DeployedCodeFixture} from "@bao-test/snap/fixtures/DeployedCodeFixture.sol";
import {DeployedCodeLinkingFixture} from "@bao-test/snap/fixtures/DeployedCodeLinkingFixture.sol";
import {DeployedCodeNestingFixture} from "@bao-test/snap/fixtures/DeployedCodeNestingFixture.sol";

/// @notice Wrapper contract to make library calls external for expectRevert testing.
contract DeploymentStateWrapper {
    function resolveDirectory() external view returns (string memory) {
        return DeploymentState.resolveDirectory();
    }

    function recordImplementation(
        DeploymentTypes.State memory state,
        DeploymentTypes.ImplementationRecord memory rec
    ) external pure {
        DeploymentState.recordImplementation(state, rec);
    }

    function recordProxy(DeploymentTypes.State memory state, DeploymentTypes.ProxyRecord memory rec) external pure {
        DeploymentState.recordProxy(state, rec);
    }

    function load(
        string memory path,
        string memory saltPrefix,
        string memory network
    ) external view returns (DeploymentTypes.State memory) {
        return DeploymentState.load(path, saltPrefix, network);
    }

    function loadExisting(
        string memory path,
        string memory saltPrefix,
        string memory network
    ) external view returns (DeploymentTypes.State memory) {
        return DeploymentState.loadExisting(path, saltPrefix, network);
    }

    function describe(DeploymentTypes.State memory state) external view returns (DeploymentTypes.State memory) {
        DeploymentState.describe(state);
        return state;
    }

    /// @notice Records `rec1`, then `rec2`, and returns the state they were recorded in.
    function recordImplementationTwice(
        DeploymentTypes.State memory state,
        DeploymentTypes.ImplementationRecord memory rec1,
        DeploymentTypes.ImplementationRecord memory rec2
    ) external pure returns (DeploymentTypes.State memory) {
        DeploymentState.recordImplementation(state, rec1);
        DeploymentState.recordImplementation(state, rec2);
        return state;
    }

    /// @notice Records first then attempts second - for duplicate testing.
    function recordProxyTwice(
        DeploymentTypes.State memory state,
        DeploymentTypes.ProxyRecord memory rec1,
        DeploymentTypes.ProxyRecord memory rec2
    ) external pure {
        DeploymentState.recordProxy(state, rec1);
        DeploymentState.recordProxy(state, rec2);
    }
}

contract DeploymentStateTest is Test {
    DeploymentStateWrapper internal wrapper;

    function setUp() public {
        wrapper = new DeploymentStateWrapper();
    }

    function _newState() internal pure returns (DeploymentTypes.State memory state) {
        state = DeploymentState.fresh("test_v1", "mainnet");
        state.baoFactory = address(0xD696E56b3A054734d4C6DCBD32E11a278b0EC458);
    }

    /// @dev An implementation record as a schema-1 file holds one: a source and a type, no libraries recorded, no
    ///      commit.
    function _implementation(
        string memory proxy,
        string memory contractSource,
        string memory contractType,
        address implementation,
        uint64 deploymentTime
    ) internal pure returns (DeploymentTypes.ImplementationRecord memory rec) {
        rec.proxy = proxy;
        rec.contractSource = contractSource;
        rec.contractType = contractType;
        rec.implementation = implementation;
        rec.deploymentTime = deploymentTime;
    }

    /// @dev An implementation record as a deploy makes one: no source yet, which the save fills in.
    function _deployed(
        string memory proxy,
        address implementation
    ) internal pure returns (DeploymentTypes.ImplementationRecord memory rec) {
        rec.proxy = proxy;
        rec.implementation = implementation;
        rec.deploymentTime = 1;
    }

    /// @dev A proxy record whose deploy installed `implementation`.
    function _proxy(
        string memory id,
        address proxy,
        address implementation,
        string memory salt,
        uint64 deploymentTime
    ) internal pure returns (DeploymentTypes.ProxyRecord memory rec) {
        rec.id = id;
        rec.proxy = proxy;
        rec.implementationHistory = new DeploymentTypes.Installed[](1);
        rec.implementationHistory[0] = DeploymentTypes.Installed(implementation, deploymentTime);
        rec.salt = salt;
        rec.deploymentTime = deploymentTime;
    }

    // ========== FRESH STATE TESTS ==========

    /// @notice fresh() carries exactly the given identity and nothing else: no records, no directory
    ///         prefix, and baoFactory left unstamped for the caller.
    function test_fresh_emptyStateWithIdentity() public pure {
        DeploymentTypes.State memory state = DeploymentState.fresh("prefix_v1", "mainnet");
        assertEq(state.saltPrefix, "prefix_v1", "salt prefix");
        assertEq(state.network, "mainnet", "network");
        assertEq(state.directoryPrefix, "", "no directory prefix");
        assertEq(state.implementations.length, 0, "no implementation records");
        assertEq(state.proxies.length, 0, "no proxy records");
        assertEq(state.baoFactory, address(0), "baoFactory unstamped");
    }

    // ========== RECORD IMPLEMENTATION TESTS ==========

    function test_recordImplementation_addsNewRecord() public {
        DeploymentTypes.State memory state = _newState();
        DeploymentState.recordImplementation(
            state,
            _implementation("ETH::minter", "@project/Minter.sol", "Minter_v1", makeAddr("impl1"), 1)
        );

        assertEq(state.implementations.length, 1, "one implementation recorded");
        assertEq(state.implementations[0].proxy, "ETH::minter", "proxy key stored");
        assertEq(state.implementations[0].implementation, makeAddr("impl1"), "impl address stored");
    }

    // An implementation recorded a second time for the same proxy, as a run that finds it already recorded does, is
    // one record.
    function test_recordImplementation_recordsAnImplementationOnceForItsProxy() public {
        DeploymentTypes.ImplementationRecord memory rec = _implementation(
            "ETH::minter",
            "@project/Minter.sol",
            "Minter_v1",
            makeAddr("impl1"),
            1
        );

        DeploymentTypes.State memory state = wrapper.recordImplementationTwice(_newState(), rec, rec);

        assertEq(state.implementations.length, 1, "one record");
        assertEq(state.implementations[0].proxy, "ETH::minter", "for its proxy");
        assertEq(state.implementations[0].implementation, makeAddr("impl1"), "of the implementation");
    }

    function test_recordImplementation_allowsMultipleImplsForSameProxy() public {
        // Upgrade history: same proxy, different implementations
        DeploymentTypes.State memory state = _newState();
        DeploymentState.recordImplementation(
            state,
            _implementation("ETH::minter", "@project/Minter.sol", "Minter_v1", makeAddr("impl1"), 1)
        );
        DeploymentState.recordImplementation(
            state,
            _implementation("ETH::minter", "@project/Minter.sol", "Minter_v2", makeAddr("impl2"), 1)
        );

        assertEq(state.implementations.length, 2, "both implementations recorded");
        assertEq(state.implementations[0].contractType, "Minter_v1", "v1 first");
        assertEq(state.implementations[1].contractType, "Minter_v2", "v2 second");
    }

    /// @dev The one record of one implementation recorded for each of `proxies` in turn.
    function _recordedFor(string[] memory proxies) internal returns (DeploymentTypes.ImplementationRecord memory) {
        DeploymentTypes.State memory state = _newState();
        for (uint256 i = 0; i < proxies.length; ++i) {
            DeploymentState.recordImplementation(
                state,
                _implementation(proxies[i], "@project/Minter.sol", "Minter_v1", makeAddr("sharedImpl"), uint64(i + 1))
            );
        }
        assertEq(state.implementations.length, 1, "one record");
        return state.implementations[0];
    }

    // An implementation recorded for a second proxy, as a deploy records one created once and run by both, is one record,
    // for the fields of the two proxies' keys, `*` in each field where they differ. Its first record's commit and time
    // are kept.
    function test_recordImplementation_recordsAnImplementationTwoProxiesRunForTheFieldsTheirKeysShare() public {
        address sharedImpl = makeAddr("sharedImpl");
        DeploymentTypes.ImplementationRecord memory first = _implementation(
            "ETH::fxUSD::minter",
            "@project/Minter.sol",
            "Minter_v1",
            sharedImpl,
            1
        );
        first.commit = "first commit";
        DeploymentTypes.ImplementationRecord memory second = _implementation(
            "BTC::fxUSD::minter",
            "@project/Minter.sol",
            "Minter_v1",
            sharedImpl,
            2
        );
        second.commit = "second commit";

        DeploymentTypes.State memory state = wrapper.recordImplementationTwice(_newState(), first, second);

        assertEq(state.implementations.length, 1, "one record");
        assertEq(state.implementations[0].proxy, "*::fxUSD::minter", "for the fields both keys share");
        assertEq(state.implementations[0].implementation, sharedImpl, "of the implementation");
        assertEq(state.implementations[0].commit, "first commit", "the first record's commit");
        assertEq(state.implementations[0].deploymentTime, 1, "the first record's time");
    }

    // The record of an implementation a third proxy runs takes `*` in each further field where the third key differs,
    // and keeps each field every key shares.
    function test_recordImplementation_recordsAnImplementationThreeProxiesRunWithAStarInEachFieldTheyDifferIn() public {
        string[] memory proxies = new string[](3);
        proxies[0] = "ETH::fxUSD::minter";
        proxies[1] = "BTC::fxUSD::minter";
        proxies[2] = "BTC::stETH::minter";
        assertEq(_recordedFor(proxies).proxy, "*::*::minter", "a star in the first two fields");
    }

    // Keys of one field are merged as longer keys are: kept where they are equal, `*` where they differ.
    function test_recordImplementation_recordsAnImplementationProxiesWithKeysOfOneFieldRun() public {
        string[] memory proxies = new string[](2);
        proxies[0] = "configurator";
        proxies[1] = "configurator";
        assertEq(_recordedFor(proxies).proxy, "configurator", "the one key");
        proxies[1] = "pauser";
        assertEq(_recordedFor(proxies).proxy, "*", "a star in the one field");
    }

    // Keys with different numbers of fields share no field by position: an implementation proxies with such keys run is
    // recorded for `*`, as is one recorded for `*` and then for a proxy.
    function test_recordImplementation_recordsAnImplementationRunByKeysOfDifferentLengthsForAStar() public {
        string[] memory proxies = new string[](2);
        proxies[0] = "ETH::pegged";
        proxies[1] = "ETH::fxUSD::minter";
        assertEq(_recordedFor(proxies).proxy, "*", "keys of two and three fields");
        proxies[0] = "*";
        assertEq(_recordedFor(proxies).proxy, "*", "a record for every proxy");
    }

    function test_recordImplementation_revertsEmptyProxy() public {
        DeploymentTypes.State memory state = _newState();
        DeploymentTypes.ImplementationRecord memory rec = _implementation(
            "",
            "@project/Minter.sol",
            "Minter_v1",
            makeAddr("impl1"),
            1
        );

        vm.expectRevert(DeploymentState.ProxyKeyRequiredForImplementation.selector);
        wrapper.recordImplementation(state, rec);
    }

    function test_recordImplementation_revertsZeroAddress() public {
        DeploymentTypes.State memory state = _newState();
        DeploymentTypes.ImplementationRecord memory rec = _implementation(
            "ETH::minter",
            "@project/Minter.sol",
            "Minter_v1",
            address(0),
            1
        );

        vm.expectRevert(DeploymentState.ImplementationAddressRequired.selector);
        wrapper.recordImplementation(state, rec);
    }

    // ========== DESCRIBE: WHAT THE BUILD SAYS OF A RECORDED IMPLEMENTATION ==========

    /// @dev The save fills in each implementation this run recorded from its code and the build: the compiler's source
    ///      path and contract name, and the libraries it links, each recorded once as a library entry, a library's own
    ///      libraries included. Three implementations: one linking no library, one linking one, and one linking three:
    ///      the second's library, another, and a library that links a fourth.
    function test_describe_fillsTheSourceContractAndLibraries() public {
        CoverageSkipLib.skipUnderCoverage();
        DeploymentTypes.State memory state = _newState();
        address plain = address(new DeployedCodeFixture(7));
        address linking = address(new DeployedCodeLinkingFixture());
        address nesting = address(new DeployedCodeNestingFixture());
        DeploymentState.recordImplementation(state, _deployed("A::plain", plain));
        DeploymentState.recordImplementation(state, _deployed("A::linking", linking));
        DeploymentState.recordImplementation(state, _deployed("A::nesting", nesting));

        DeploymentState.describe(state);

        DeploymentTypes.ImplementationRecord memory rec = state.implementations[0];
        assertEq(rec.contractSource, "test/snap/fixtures/DeployedCodeFixture.sol", "plain: the compiler's path");
        assertEq(rec.contractType, "DeployedCodeFixture", "plain: its contract");
        assertTrue(rec.librariesRecorded, "plain: libraries recorded");
        assertEq(rec.libraries.length, 0, "plain: links none");

        rec = state.implementations[1];
        assertEq(rec.contractSource, "test/snap/fixtures/DeployedCodeLinkingFixture.sol", "linking: the path");
        assertEq(rec.contractType, "DeployedCodeLinkingFixture", "linking: its contract");
        assertEq(rec.libraries.length, 1, "linking: links one");
        DeploymentTypes.LibraryRecord memory library_ = _library(state, rec.libraries[0]);
        assertEq(library_.contractType, "DeployedCodeFixtureLib", "linking: the library it links");
        assertEq(library_.libraries.length, 0, "that library links none");

        address shared = rec.libraries[0];
        rec = state.implementations[2];
        assertEq(rec.libraries.length, 3, "nesting: links three");
        DeploymentTypes.LibraryRecord memory outer;
        bool linksTheShared;
        for (uint256 i = 0; i < 3; ++i) {
            linksTheShared = linksTheShared || rec.libraries[i] == shared;
            DeploymentTypes.LibraryRecord memory linked = _library(state, rec.libraries[i]);
            if (LibString.eq(linked.contractType, "DeployedCodeFixtureOuterLib")) {
                outer = linked;
            }
        }
        assertTrue(linksTheShared, "nesting: links the linking fixture's library too");
        assertEq(outer.libraries.length, 1, "the outer library links one");
        assertEq(_library(state, outer.libraries[0]).contractType, "DeployedCodeFixtureInnerLib", "the inner one");

        assertEq(state.libraries.length, 4, "each library recorded once");
    }

    /// @dev An entry with a source is not this run's, and is left as it is: here it is at an address with no code, which
    ///      describing would refuse.
    function test_describe_leavesAnEntryWithASource() public {
        DeploymentTypes.State memory state = _newState();
        DeploymentState.recordImplementation(
            state,
            _implementation("ETH::minter", "@project/Minter.sol", "Minter_v1", makeAddr("impl1"), 1)
        );

        DeploymentState.describe(state);

        assertEq(state.implementations[0].contractSource, "@project/Minter.sol", "its source kept");
        assertFalse(state.implementations[0].librariesRecorded, "its libraries still not recorded");
        assertEq(state.libraries.length, 0, "no library recorded");
    }

    /// @dev A code that differs from the artifact forge's lookup names for it is refused, naming the account, the
    ///      artifact and the byte that differs: the lookup names the nearest artifact, and is no identity check.
    function test_describe_refusesACodeThatIsNotItsArtifacts() public {
        CoverageSkipLib.skipUnderCoverage();
        bytes memory code = address(new DeployedCodeFixture(7)).code;
        code[0] = code[0] == bytes1(0x60) ? bytes1(0x61) : bytes1(0x60);
        address altered = makeAddr("altered");
        vm.etch(altered, code);
        string memory artifact = vm.getArtifactPathByDeployedCode(code);
        DeploymentTypes.State memory state = _newState();
        DeploymentState.recordImplementation(state, _deployed("A::altered", altered));

        vm.expectRevert(
            abi.encodeWithSelector(
                ArtifactCodeLib.CodeIsNotTheArtifacts.selector,
                altered,
                artifact,
                string.concat("differs from ", artifact, "'s in the build in 1 byte, at 0")
            )
        );
        wrapper.describe(state);
    }

    function _library(
        DeploymentTypes.State memory state,
        address account
    ) private pure returns (DeploymentTypes.LibraryRecord memory) {
        for (uint256 i = 0; i < state.libraries.length; ++i) {
            if (state.libraries[i].libraryAddress == account) {
                return state.libraries[i];
            }
        }
        revert("no library entry at the address");
    }

    // ========== RECORD PROXY TESTS ==========

    function test_recordProxy_addsMultipleRecords() public {
        // Tests the for loop that copies existing proxies when adding a new one
        DeploymentTypes.State memory state = _newState();
        DeploymentState.recordProxy(state, _proxy("ETH::minter", makeAddr("proxy1"), makeAddr("impl1"), "test_v1", 1));
        DeploymentState.recordProxy(state, _proxy("BTC::minter", makeAddr("proxy2"), makeAddr("impl2"), "test_v1", 1));

        assertEq(state.proxies.length, 2, "two proxies recorded");
        assertEq(state.proxies[0].id, "ETH::minter", "first proxy preserved");
        assertEq(state.proxies[1].id, "BTC::minter", "second proxy added");
    }

    function test_recordProxy_addsNewRecord() public {
        DeploymentTypes.State memory state = _newState();
        DeploymentState.recordProxy(state, _proxy("ETH::minter", makeAddr("proxy1"), makeAddr("impl1"), "test_v1", 1));

        assertEq(state.proxies.length, 1, "one proxy recorded");
        assertEq(state.proxies[0].id, "ETH::minter", "id stored");
        assertEq(state.proxies[0].proxy, makeAddr("proxy1"), "proxy address stored");
    }

    function test_recordProxy_revertsDuplicateId_evenIfIdentical() public {
        DeploymentTypes.State memory state = _newState();
        DeploymentTypes.ProxyRecord memory rec = _proxy(
            "ETH::minter",
            makeAddr("proxy1"),
            makeAddr("impl1"),
            "test_v1",
            1
        );

        DeploymentState.recordProxy(state, rec);
        vm.expectRevert(abi.encodeWithSelector(DeploymentState.DuplicateProxy.selector, "ETH::minter"));
        wrapper.recordProxy(state, rec);
    }

    function test_recordProxy_revertsDuplicateId() public {
        DeploymentTypes.State memory state = _newState();
        DeploymentTypes.ProxyRecord memory rec1 = _proxy(
            "ETH::minter",
            makeAddr("proxy1"),
            makeAddr("impl1"),
            "test_v1",
            1
        );
        DeploymentTypes.ProxyRecord memory rec2 = _proxy(
            "ETH::minter",
            makeAddr("proxy2"),
            makeAddr("impl2"),
            "test_v1",
            1
        );

        vm.expectRevert(abi.encodeWithSelector(DeploymentState.DuplicateProxy.selector, "ETH::minter"));
        wrapper.recordProxyTwice(state, rec1, rec2);
    }

    function test_recordProxy_revertsDuplicateAddress() public {
        DeploymentTypes.State memory state = _newState();
        address sharedProxy = makeAddr("sharedProxy");
        DeploymentTypes.ProxyRecord memory rec1 = _proxy("ETH::minter", sharedProxy, makeAddr("impl1"), "test_v1", 1);
        DeploymentTypes.ProxyRecord memory rec2 = _proxy("BTC::minter", sharedProxy, makeAddr("impl2"), "test_v1", 1);

        vm.expectRevert(abi.encodeWithSelector(DeploymentState.DuplicateProxyAddress.selector, sharedProxy));
        wrapper.recordProxyTwice(state, rec1, rec2);
    }

    function test_recordProxy_revertsEmptyId() public {
        DeploymentTypes.State memory state = _newState();
        DeploymentTypes.ProxyRecord memory rec = _proxy("", makeAddr("proxy1"), makeAddr("impl1"), "test_v1", 1);

        vm.expectRevert(DeploymentState.ProxyKeyRequired.selector);
        wrapper.recordProxy(state, rec);
    }

    function test_recordProxy_revertsZeroAddress() public {
        DeploymentTypes.State memory state = _newState();
        DeploymentTypes.ProxyRecord memory rec = _proxy("ETH::minter", address(0), makeAddr("impl1"), "test_v1", 1);

        vm.expectRevert(DeploymentState.ProxyAddressRequired.selector);
        wrapper.recordProxy(state, rec);
    }

    // ========== HAS PROXY / HAS IMPLEMENTATION TESTS ==========

    function test_hasProxy_returnsFalseWhenEmpty() public pure {
        DeploymentTypes.State memory state = _newState();
        assertFalse(DeploymentState.hasProxy(state, "ETH::minter"), "no proxies yet");
    }

    function test_hasProxy_returnsTrueWhenPresent() public {
        DeploymentTypes.State memory state = _newState();
        DeploymentState.recordProxy(state, _proxy("ETH::minter", makeAddr("proxy1"), makeAddr("impl1"), "test_v1", 1));

        assertTrue(DeploymentState.hasProxy(state, "ETH::minter"), "proxy exists");
        assertFalse(DeploymentState.hasProxy(state, "BTC::minter"), "other proxy doesn't exist");
    }

    function test_hasImplementation_returnsFalseWhenEmpty() public pure {
        DeploymentTypes.State memory state = _newState();
        assertFalse(DeploymentState.hasImplementation(state, "ETH::minter"), "no implementations yet");
    }

    function test_hasImplementation_returnsTrueWhenPresent() public {
        DeploymentTypes.State memory state = _newState();
        DeploymentState.recordImplementation(
            state,
            _implementation("ETH::minter", "@project/Minter.sol", "Minter_v1", makeAddr("impl1"), 1)
        );

        assertTrue(DeploymentState.hasImplementation(state, "ETH::minter"), "impl exists");
        assertFalse(DeploymentState.hasImplementation(state, "BTC::minter"), "other impl doesn't exist");
    }

    // ========== PATH RESOLUTION TESTS ==========

    /// @dev The state folder is the one DEPLOY_STATE_DIR names. No test sets the variable, so reading it fails, naming
    ///      the variable read.
    function test_resolveDirectory_readsEnvVar() public {
        vm.expectRevert(bytes('vm.envString: environment variable "DEPLOY_STATE_DIR" not found'));
        wrapper.resolveDirectory();
    }

    // ========== LOAD / SAVE ROUND TRIP TESTS ==========

    /// @dev A saved state loads back with every field it was saved with: an implementation's libraries in ascending
    ///      order, another's left unrecorded, the salt, the commits, and a proxy's two implementations in order. The
    ///      file is a regression file, kept: time and chain are pinned so it is stable.
    function test_loadSave_roundTrip() public {
        string memory path = string.concat(
            vm.projectRoot(),
            "/results/deployments/DeploymentStateTest::loadSave_roundTrip.state.json"
        );

        DeploymentTypes.State memory state;
        state.network = "test";
        state.saltPrefix = "roundtrip_test";
        state.baoFactory = address(0xD696E56b3A054734d4C6DCBD32E11a278b0EC458);

        DeploymentTypes.ImplementationRecord memory linking = _implementation(
            "ETH::minter",
            "src/Minter.sol",
            "Minter_v1",
            makeAddr("impl1"),
            1704067200
        );
        linking.libraries = new address[](2);
        (linking.libraries[0], linking.libraries[1]) = (address(0xB0), address(0xA0));
        linking.librariesRecorded = true;
        linking.salt = "roundtrip_test::ETH::minterImplementation";
        linking.commit = "0123456789abcdef0123456789abcdef01234567";
        DeploymentState.recordImplementation(state, linking);
        DeploymentState.recordImplementation(
            state,
            _implementation("ETH::minter", "@project/Minter.sol", "Minter_v0", makeAddr("impl0"), 1704000000)
        );

        DeploymentTypes.ProxyRecord memory proxyRec = _proxy(
            "ETH::minter",
            makeAddr("proxy1"),
            makeAddr("impl0"),
            "roundtrip_test",
            1704000000
        );
        DeploymentTypes.Installed[] memory installed = new DeploymentTypes.Installed[](2);
        installed[0] = proxyRec.implementationHistory[0];
        installed[1] = DeploymentTypes.Installed(makeAddr("impl1"), 1704067300);
        proxyRec.implementationHistory = installed;
        proxyRec.commit = "fedcba9876543210fedcba9876543210fedcba98";
        DeploymentState.recordProxy(state, proxyRec);

        vm.warp(1);
        vm.chainId(31337);
        DeploymentState.save(state, path);

        // Load, as a persisting run does: the recorded proxy has code, as a proxy the chain holds has
        vm.etch(proxyRec.proxy, hex"00");
        DeploymentTypes.State memory loaded = DeploymentState.load(path, "roundtrip_test", "test");

        assertEq(loaded.network, "test", "network preserved");
        assertEq(loaded.saltPrefix, "roundtrip_test", "saltPrefix preserved");
        assertEq(loaded.baoFactory, state.baoFactory, "baoFactory preserved");
        assertEq(loaded.implementations.length, 2, "two implementations");
        DeploymentTypes.ImplementationRecord memory back = _implementationAt(loaded, makeAddr("impl1"));
        assertEq(back.proxy, "ETH::minter", "impl proxy key preserved");
        assertTrue(back.librariesRecorded, "its libraries recorded");
        assertEq(back.libraries.length, 2, "both libraries");
        assertEq(back.libraries[0], address(0xA0), "in ascending order");
        assertEq(back.libraries[1], address(0xB0), "the second");
        assertEq(back.salt, linking.salt, "its salt");
        assertEq(back.commit, linking.commit, "its commit");
        back = _implementationAt(loaded, makeAddr("impl0"));
        assertFalse(back.librariesRecorded, "the other's libraries still not recorded");
        assertEq(back.salt, "", "no salt");
        assertEq(back.commit, "", "and no commit");
        assertEq(loaded.proxies.length, 1, "one proxy");
        assertEq(loaded.proxies[0].id, "ETH::minter", "proxy id preserved");
        assertEq(loaded.proxies[0].proxy, proxyRec.proxy, "proxy address preserved");
        assertEq(loaded.proxies[0].commit, proxyRec.commit, "proxy commit preserved");
        assertEq(loaded.proxies[0].implementationHistory.length, 2, "both implementations it ran");
        assertEq(loaded.proxies[0].implementationHistory[0].implementation, makeAddr("impl0"), "the deploy's first");
        assertEq(loaded.proxies[0].implementationHistory[0].since, 1704000000, "from the deploy");
        assertEq(loaded.proxies[0].implementationHistory[1].implementation, makeAddr("impl1"), "then the upgrade's");
        assertEq(loaded.proxies[0].implementationHistory[1].since, 1704067300, "from the upgrade");
    }

    function _implementationAt(
        DeploymentTypes.State memory state,
        address implementation
    ) private pure returns (DeploymentTypes.ImplementationRecord memory) {
        for (uint256 i = 0; i < state.implementations.length; ++i) {
            if (state.implementations[i].implementation == implementation) {
                return state.implementations[i];
            }
        }
        revert("no implementation entry at the address");
    }

    /// @dev A saved state file ends with one newline, as a text file does, after the closing brace that forge's JSON
    ///      writer leaves last. Its tracked copy from an earlier run is always there, so the test writes a marker at the
    ///      path first, and only a replaced marker shows that this save wrote the file.
    function test_save_endsTheFileWithOneNewline() public {
        string memory path = string.concat(
            vm.projectRoot(),
            "/results/deployments/DeploymentStateTest::save_endsTheFileWithOneNewline.state.json"
        );
        string memory marker = "the test wrote this before the save; the save did not replace it";
        vm.writeFile(path, marker);
        vm.warp(1);
        vm.chainId(31337);

        DeploymentState.save(DeploymentState.fresh("newline_v1", "test"), path);

        string memory written = vm.readFile(path);
        assertNotEq(written, marker, "this run saved the file");
        assertEq(LibString.slice(written, bytes(written).length - 2), "}\n", "one newline, after the closing brace");
    }

    // ========== LOAD: THE STATE A PERSISTING RUN STARTS FROM ==========

    /// @dev A first deploy under a salt prefix has no state file: the run starts from a fresh state that records its
    ///      salt prefix and network, so the file it saves is readable by the next run.
    function test_load_missingFile_isFreshForTheRun() public view {
        string memory path = string.concat(
            vm.projectRoot(),
            "/results/deployments/DeploymentStateTest::missing.state.json"
        );
        DeploymentTypes.State memory state = DeploymentState.load(path, "first_v1", "test");

        assertEq(state.saltPrefix, "first_v1", "the run's salt prefix");
        assertEq(state.network, "test", "the run's network");
        assertEq(state.implementations.length, 0, "no implementations");
        assertEq(state.proxies.length, 0, "no proxies");
    }

    /// @dev The file this run saved earlier is read, records and all. Its proxy has code, as a proxy the chain holds has.
    function test_load_readsTheRunsFile() public {
        string memory path = _stateFile("readsTheRunsFile", 1);
        vm.etch(makeAddr("proxy1"), hex"00");
        DeploymentTypes.State memory state = DeploymentState.load(path, "load_v1", "test");

        assertEq(state.saltPrefix, "load_v1", "salt prefix read");
        assertEq(state.network, "test", "network read");
        assertEq(state.proxies.length, 1, "the proxy recorded");
        assertEq(state.proxies[0].id, "ETH::minter", "its id");
        assertEq(state.proxies[0].proxy, makeAddr("proxy1"), "its address");
    }

    /// @dev A file recording another run's salt prefix or network is refused, naming both: read, it would have this
    ///      run's contracts written under the wrong namespace. It is refused before its proxies are looked for: the
    ///      proxy here has no code.
    function test_load_refusesAnotherRunsFile() public {
        string memory path = _stateFile("refusesAnotherRunsFile", 1);

        vm.expectRevert(
            abi.encodeWithSelector(
                DeploymentState.StateFileIsAnotherRuns.selector,
                path,
                "load_v1",
                "test",
                "other_v1",
                "test"
            )
        );
        wrapper.load(path, "other_v1", "test");
    }

    /// @dev A file recording a proxy at an address with no code on this chain is refused, naming the file, the proxy
    ///      and the address. The file is another chain's - a local node's, read on a node started afresh. Read, this
    ///      run would deploy to the addresses it records and be refused as a duplicate of itself.
    function test_load_refusesAFileRecordingAProxyWithNoCode() public {
        string memory path = _stateFile("refusesAFileRecordingAProxyWithNoCode", 1);

        vm.expectRevert(
            abi.encodeWithSelector(
                DeploymentState.StateFileProxyHasNoCode.selector,
                path,
                "ETH::minter",
                makeAddr("proxy1")
            )
        );
        wrapper.load(path, "load_v1", "test");
    }

    /// @dev Every recorded proxy is looked for, not only the first: a file whose first proxy has code and whose second
    ///      has none is refused naming the second.
    function test_load_refusesAFileWhoseSecondProxyHasNoCode() public {
        string memory path = _stateFile("refusesAFileWhoseSecondProxyHasNoCode", 2);
        vm.etch(makeAddr("proxy1"), hex"00");

        vm.expectRevert(
            abi.encodeWithSelector(
                DeploymentState.StateFileProxyHasNoCode.selector,
                path,
                "ETH::reservePool",
                makeAddr("proxy2")
            )
        );
        wrapper.load(path, "load_v1", "test");
    }

    /// @dev A file whose every proxy has code is read, however many it records.
    function test_load_readsAFileWhoseProxiesAllHaveCode() public {
        string memory path = _stateFile("readsAFileWhoseProxiesAllHaveCode", 2);
        vm.etch(makeAddr("proxy1"), hex"00");
        vm.etch(makeAddr("proxy2"), hex"00");
        DeploymentTypes.State memory state = DeploymentState.load(path, "load_v1", "test");

        assertEq(state.proxies.length, 2, "both proxies recorded");
        assertEq(state.proxies[0].id, "ETH::minter", "the first's id");
        assertEq(state.proxies[1].id, "ETH::reservePool", "the second's id");
    }

    /// @dev A file recording no proxies has none to look for, and is read.
    function test_load_readsAFileRecordingNoProxies() public {
        string memory path = _stateFile("readsAFileRecordingNoProxies", 0);
        DeploymentTypes.State memory state = DeploymentState.load(path, "load_v1", "test");

        assertEq(state.saltPrefix, "load_v1", "salt prefix read");
        assertEq(state.proxies.length, 0, "no proxies");
    }

    /// @dev A run that changes what an earlier run deployed has a state file: where there is none it is refused, naming
    ///      the path.
    function test_loadExisting_refusesAMissingFile() public {
        string memory path = string.concat(
            vm.projectRoot(),
            "/results/deployments/DeploymentStateTest::missing.state.json"
        );

        vm.expectRevert(abi.encodeWithSelector(DeploymentState.StateFileNotFound.selector, path));
        wrapper.loadExisting(path, "load_v1", "test");
    }

    /// @dev A file that is there is read as `load` reads it: its records returned, and another run's file refused.
    function test_loadExisting_readsAFileAsLoadDoes() public {
        string memory path = _stateFile("loadExistingReadsAFileAsLoadDoes", 1);
        vm.etch(makeAddr("proxy1"), hex"00");
        DeploymentTypes.State memory state = wrapper.loadExisting(path, "load_v1", "test");

        assertEq(state.saltPrefix, "load_v1", "salt prefix read");
        assertEq(state.proxies.length, 1, "the proxy recorded");
        assertEq(state.proxies[0].proxy, makeAddr("proxy1"), "its address");

        vm.expectRevert(
            abi.encodeWithSelector(
                DeploymentState.StateFileIsAnotherRuns.selector,
                path,
                "load_v1",
                "test",
                "other_v1",
                "test"
            )
        );
        wrapper.loadExisting(path, "other_v1", "test");
    }

    /// @dev Saves `proxies` recorded proxies - none, one or two - each with its implementation, under salt prefix
    ///      `load_v1`, network `test`, to the regression file named for the calling test - its own, as the tests
    ///      run in parallel - and returns its path. Time and chain are pinned so the file is stable.
    function _stateFile(string memory test, uint256 proxies) private returns (string memory path) {
        path = string.concat(vm.projectRoot(), "/results/deployments/DeploymentStateTest::load_", test, ".state.json");
        DeploymentTypes.State memory state = DeploymentState.fresh("load_v1", "test");
        state.baoFactory = address(0xD696E56b3A054734d4C6DCBD32E11a278b0EC458);
        string[2] memory ids = ["ETH::minter", "ETH::reservePool"];
        string[2] memory contractSources = ["@project/Minter.sol", "@project/ReservePool.sol"];
        string[2] memory contractTypes = ["Minter_v1", "ReservePool_v1"];
        for (uint256 i = 0; i < proxies; ++i) {
            address implementation = makeAddr(string.concat("impl", vm.toString(i + 1)));
            DeploymentState.recordImplementation(
                state,
                _implementation(ids[i], contractSources[i], contractTypes[i], implementation, 1)
            );
            DeploymentState.recordProxy(
                state,
                _proxy(ids[i], makeAddr(string.concat("proxy", vm.toString(i + 1))), implementation, "load_v1", 1)
            );
        }
        vm.warp(1);
        vm.chainId(31337);
        DeploymentState.save(state, path);
    }

    // ========== JSON PARSING TESTS ==========

    function test_parseStateJson_emptyString_returnsEmptyState() public view {
        DeploymentTypes.State memory state = JsonParser.parseStateJson("");
        assertEq(state.implementations.length, 0, "implementations should be empty");
        assertEq(state.proxies.length, 0, "proxies should be empty");
    }

    function test_parseStateJson_handCraftedJson() public view {
        string memory salt = "test_parseStateJson";
        string memory json = string(
            abi.encodePacked(
                '{"schemaVersion":2,"version":"v1","saltPrefix":"',
                salt,
                '","network":"mainnet","chainId":31337,"baoFactory":"0x0000000000000000000000000000000000009999","lastUpdated":"1970-01-01T00:00:01Z",',
                '"implementations":{"0x0000000000000000000000000000000000005678":{"proxy":"ETH::minter","contractSource":"src/Minter.sol","contractType":"Minter","libraries":[],"deploymentTime":"1970-01-01T00:00:01Z"}},',
                '"proxies":{"ETH::minter":{"address":"0x0000000000000000000000000000000000001234","implementationHistory":[{"label":"Minter(ETH::minter)","address":"0x0000000000000000000000000000000000005678","since":"1970-01-01T00:00:01Z"}],"salt":"',
                salt,
                '::ETH::minter","deploymentTime":"1970-01-01T00:00:01Z"}}}'
            )
        );

        DeploymentTypes.State memory parsed = JsonParser.parseStateJson(json);
        assertEq(parsed.network, "mainnet", "network");
        assertEq(parsed.saltPrefix, salt, "saltPrefix");
        assertEq(parsed.implementations.length, 1, "implementations length");
        assertTrue(parsed.implementations[0].librariesRecorded, "an empty list is recorded: it links none");
        assertEq(parsed.proxies.length, 1, "proxies length");
        assertEq(parsed.proxies[0].salt, string.concat(salt, "::ETH::minter"), "proxy salt");
        assertEq(parsed.proxies[0].implementationHistory[0].implementation, address(0x5678), "proxy implementation");
        assertEq(parsed.baoFactory, address(0x9999), "baoFactory");
    }

    /// @dev Schema 1 held one `implementation` per proxy, which hand edits set to a later implementation. Read, a
    ///      proxy's first implementation is the one recorded for it at its own deployment time, since that time; and
    ///      no entry records libraries.
    function test_parseStateJson_schema1_theProxysFirstIsTheOneRecordedAtItsDeploy() public view {
        DeploymentTypes.State memory parsed = JsonParser.parseStateJson(
            _schema1(
                '"0x0000000000000000000000000000000000005678":{"proxy":"ETH::minter","contractSource":"@p/Minter_v1.sol","contractType":"Minter_v1","deploymentTime":"2025-12-19T21:38:23Z"},'
                '"0x0000000000000000000000000000000000006789":{"proxy":"ETH::minter","contractSource":"@p/Minter_v2.sol","contractType":"Minter_v2","deploymentTime":"2026-03-24T16:44:59Z"}',
                "0x0000000000000000000000000000000000006789"
            )
        );

        assertEq(parsed.proxies[0].implementationHistory.length, 1, "one implementation from the deploy");
        assertEq(parsed.proxies[0].implementationHistory[0].implementation, address(0x5678), "the one recorded then");
        assertEq(parsed.proxies[0].implementationHistory[0].since, 1766180303, "from the proxy's deployment time");
        assertFalse(parsed.implementations[0].librariesRecorded, "libraries not recorded");
        assertFalse(parsed.implementations[1].librariesRecorded, "on either entry");
    }

    /// @dev A schema-1 proxy with no implementation recorded at its deployment time keeps its one `implementation`.
    function test_parseStateJson_schema1_aProxyWithNoEntryKeepsItsField() public view {
        DeploymentTypes.State memory parsed = JsonParser.parseStateJson(
            _schema1(
                '"0x0000000000000000000000000000000000006789":{"proxy":"ETH::minter","contractSource":"@p/Minter_v2.sol","contractType":"Minter_v2","deploymentTime":"2026-03-24T16:44:59Z"}',
                "0x0000000000000000000000000000000000004321"
            )
        );

        assertEq(parsed.proxies[0].implementationHistory.length, 1, "one implementation");
        assertEq(parsed.proxies[0].implementationHistory[0].implementation, address(0x4321), "the field's");
        assertEq(parsed.proxies[0].implementationHistory[0].since, 1766180303, "from the proxy's deployment time");
    }

    /// @dev A schema-1 file with the given implementation entries and one proxy, `ETH::minter`, deployed at
    ///      2025-12-19T21:38:23Z, whose one `implementation` is `field`.
    function _schema1(string memory implementations, string memory field) private pure returns (string memory) {
        return
            string.concat(
                '{"schemaVersion":1,"version":"v1","saltPrefix":"s_v1","network":"mainnet","chainId":1,',
                '"baoFactory":"0x0000000000000000000000000000000000009999","lastUpdated":"2026-01-01T00:00:00Z",',
                '"implementations":{',
                implementations,
                '},"proxies":{"ETH::minter":{"address":"0x0000000000000000000000000000000000001234","implementation":"',
                field,
                '","salt":"s_v1::ETH::minter","deploymentTime":"2025-12-19T21:38:23Z"}}}'
            );
    }
}
