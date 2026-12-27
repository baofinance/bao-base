// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {Test} from "forge-std/Test.sol";
import {JsonSerializer} from "@bao-script/deployment/JsonSerializer.sol";
import {JsonParser} from "@bao-script/deployment/JsonParser.sol";
import {DeploymentState} from "@bao-script/deployment/DeploymentState.sol";
import {DeploymentTypes} from "@bao-script/deployment/DeploymentTypes.sol";

/// @dev Wrapper to test library reverts (vm.expectRevert requires external call)
contract JsonParserWrapper {
    function parseStateJson(string memory json) external view returns (DeploymentTypes.State memory) {
        return JsonParser.parseStateJson(json);
    }
}

/// @dev The proxies' rendering, reachable from a test that expects it to revert.
contract JsonSerializerWrapper {
    function renderProxiesMap(
        DeploymentTypes.ProxyRecord[] memory records,
        DeploymentTypes.ImplementationRecord[] memory implementations,
        string[] memory implementationLabels,
        string memory saltPrefix
    ) external pure returns (string memory) {
        return JsonSerializer.renderProxiesMap(records, implementations, implementationLabels, saltPrefix);
    }
}

contract JsonSerializerTest is Test {
    JsonParserWrapper wrapper;

    function setUp() public {
        wrapper = new JsonParserWrapper();
    }
    function test_renderState_emptyState() public view {
        DeploymentTypes.State memory state;
        state.network = "mainnet";
        state.saltPrefix = "test_v1";
        state.baoFactory = address(0xD696E56b3A054734d4C6DCBD32E11a278b0EC458);

        string memory json = JsonSerializer.renderState(state);

        // Should contain expected fields
        assertTrue(bytes(json).length > 0, "non-empty json");
        assertContains(json, '"schemaVersion":2');
        assertContains(json, '"saltPrefix":"test_v1"');
        assertContains(json, '"network":"mainnet"');
        assertContains(json, '"baoFactory":"0xD696E56b3A054734d4C6DCBD32E11a278b0EC458"');
    }

    function test_renderState_withImplementations() public {
        DeploymentTypes.State memory state;
        state.network = "mainnet";
        state.saltPrefix = "test_v1";
        state.baoFactory = address(0xD696E56b3A054734d4C6DCBD32E11a278b0EC458);

        state.implementations = new DeploymentTypes.ImplementationRecord[](1);
        // 2024-01-01T00:00:00Z
        state.implementations[0] = _impl(
            "ETH::minter",
            "@project/Minter.sol",
            "Minter_v1",
            makeAddr("impl1"),
            1704067200
        );

        string memory json = JsonSerializer.renderState(state);

        assertContains(json, '":{"label":"Minter_v1(ETH::minter)","proxy":"ETH::minter"');
        assertContains(json, '"contractSource":"@project/Minter.sol"');
        assertContains(json, '"contractType":"Minter_v1","deploymentTime":"2024-01-01T00:00:00Z"');
    }

    /// @dev An entry's libraries render checksummed, in ascending order, each once, where they are recorded; an empty
    ///      recorded list renders empty; and an entry whose libraries are not recorded renders no `libraries`. Its
    ///      salt and its commit render where it has one.
    function test_renderState_implementationLibrariesSaltAndCommit() public view {
        DeploymentTypes.State memory state;
        state.network = "mainnet";
        state.saltPrefix = "test_v1";
        state.implementations = new DeploymentTypes.ImplementationRecord[](3);
        state.implementations[0] = _impl("A::two", "src/A.sol", "A", address(0x10), 1704067200);
        state.implementations[0].libraries = new address[](3);
        state.implementations[0].libraries[0] = 0x8c4C0d42757Bb5c1d8EacC300C10c8ed087AC07F;
        state.implementations[0].libraries[1] = 0x410D41A753B634FfAfF33E27cEdE5ee22439F0fc;
        state.implementations[0].libraries[2] = 0x8c4C0d42757Bb5c1d8EacC300C10c8ed087AC07F;
        state.implementations[0].librariesRecorded = true;
        state.implementations[0].salt = "test_v1::A::beacon";
        state.implementations[0].commit = "0123456789abcdef0123456789abcdef01234567";
        state.implementations[1] = _impl("B::none", "src/B.sol", "B", address(0x11), 1704067200);
        state.implementations[1].librariesRecorded = true;
        state.implementations[2] = _impl("C::unknown", "@p/C.sol", "C", address(0x12), 1704067200);

        string memory json = JsonSerializer.renderState(state);

        assertContains(
            json,
            string.concat(
                '"contractType":"A","libraries":["0x410D41A753B634FfAfF33E27cEdE5ee22439F0fc",',
                '"0x8c4C0d42757Bb5c1d8EacC300C10c8ed087AC07F"],"salt":"test_v1::A::beacon",',
                '"commit":"0123456789abcdef0123456789abcdef01234567","deploymentTime"'
            )
        );
        assertContains(json, '"contractType":"B","libraries":[],"deploymentTime"');
        assertContains(json, '"contractType":"C","deploymentTime"');
    }

    function test_renderState_withProxies() public {
        DeploymentTypes.State memory state;
        state.network = "mainnet";
        state.saltPrefix = "test_v1";
        state.baoFactory = address(0xD696E56b3A054734d4C6DCBD32E11a278b0EC458);

        state.implementations = new DeploymentTypes.ImplementationRecord[](1);
        state.implementations[0] = _impl(
            "ETH::minter",
            "@project/Minter.sol",
            "Minter_v1",
            makeAddr("impl1"),
            1704067200
        );
        state.proxies = new DeploymentTypes.ProxyRecord[](1);
        state.proxies[0] = _prox("ETH::minter", makeAddr("proxy1"), makeAddr("impl1"), "test_v1", 1704067200);

        string memory json = JsonSerializer.renderState(state);

        assertContains(json, '"ETH::minter"');
        // Salt is combined: saltPrefix + "::" + id
        assertContains(json, '"salt":"test_v1::ETH::minter"');
    }

    /// @dev A proxy's history renders in the order recorded, each item labelled with the label given for its entry,
    ///      with the time the proxy ran it from; the proxy's commit renders where it names one; and a proxy with no
    ///      history renders an empty list.
    function test_renderProxiesMap_historyLabelsEachImplementation() public pure {
        DeploymentTypes.ImplementationRecord[] memory implementations = new DeploymentTypes.ImplementationRecord[](2);
        // 2024-01-01T00:00:00Z and 2023-12-31T00:00:00Z
        implementations[0] = _impl("ETH::minter", "src/Minter_v1.sol", "Minter_v1", address(0x30), 1704067200);
        implementations[1] = _impl("*", "src/BaoPauser_v1.sol", "BaoPauser_v1", address(0x31), 1703980800);
        string[] memory implementationLabels = new string[](2);
        (implementationLabels[0], implementationLabels[1]) = ("the Minter's label", "the pauser's label");
        DeploymentTypes.ProxyRecord[] memory proxies = new DeploymentTypes.ProxyRecord[](2);
        proxies[0] = _prox("ETH::minter", address(0x20), address(0x30), "test_v1", 1704067200);
        DeploymentTypes.Installed[] memory installed = new DeploymentTypes.Installed[](2);
        installed[0] = proxies[0].implementationHistory[0];
        installed[1] = DeploymentTypes.Installed(address(0x31), 1704067260);
        proxies[0].implementationHistory = installed;
        proxies[0].commit = "fedcba9876543210fedcba9876543210fedcba98";
        proxies[1] = _prox("ETH::pegged", address(0x21), address(0x30), "test_v1", 1704067200);
        proxies[1].implementationHistory = new DeploymentTypes.Installed[](0);

        string memory json = JsonSerializer.renderProxiesMap(proxies, implementations, implementationLabels, "test_v1");

        assertContains(
            json,
            string.concat(
                '"implementationHistory":[{"label":"the Minter\'s label",',
                '"address":"0x0000000000000000000000000000000000000030","since":"2024-01-01T00:00:00Z"},',
                '{"label":"the pauser\'s label",',
                '"address":"0x0000000000000000000000000000000000000031","since":"2024-01-01T00:01:00Z"}],',
                '"salt":"test_v1::ETH::minter","commit":"fedcba9876543210fedcba9876543210fedcba98","deploymentTime"'
            )
        );
        assertContains(
            json,
            '"ETH::pegged":{"address":"0x0000000000000000000000000000000000000021","implementationHistory":[],'
        );
    }

    /// @dev A proxy that ran an implementation no entry records is refused, naming the proxy and the implementation,
    ///      though the implementation before it has an entry.
    function test_renderState_unrecordedImplementationRefused() public {
        DeploymentTypes.ImplementationRecord[] memory implementations = new DeploymentTypes.ImplementationRecord[](1);
        implementations[0] = _impl("ETH::minter", "src/Minter_v1.sol", "Minter_v1", address(0x30), 1704067200);
        DeploymentTypes.ProxyRecord[] memory proxies = new DeploymentTypes.ProxyRecord[](1);
        proxies[0] = _prox("ETH::minter", address(0x20), address(0x30), "test_v1", 1704067200);
        DeploymentTypes.Installed[] memory installed = new DeploymentTypes.Installed[](2);
        installed[0] = proxies[0].implementationHistory[0];
        installed[1] = DeploymentTypes.Installed(address(0x31), 1704067260);
        proxies[0].implementationHistory = installed;
        JsonSerializerWrapper serializer = new JsonSerializerWrapper();
        string[] memory implementationLabels = new string[](1);
        implementationLabels[0] = "Minter_v1(ETH::minter)";

        vm.expectRevert(
            abi.encodeWithSelector(JsonSerializer.UnrecordedImplementation.selector, "ETH::minter", address(0x31))
        );
        serializer.renderProxiesMap(proxies, implementations, implementationLabels, "test_v1");
    }

    // ========== Labels ==========

    /// @dev An implementation for one proxy is labelled by the proxy's key alone, whatever its time, where no other
    ///      entry of its contract is for that proxy: two Minters of one contract and a Genesis.
    function test_labels_byProxyKeyAlone() public pure {
        DeploymentTypes.ImplementationRecord[] memory implementations = new DeploymentTypes.ImplementationRecord[](3);
        implementations[0] = _impl("ETH::minter", "src/Minter_v1.sol", "Minter_v1", address(0x30), 1704067200);
        implementations[1] = _impl("BTC::minter", "src/Minter_v1.sol", "Minter_v1", address(0x31), 1704067200);
        implementations[2] = _impl("ETH::genesis", "src/Genesis_v1.sol", "Genesis_v1", address(0x32), 1704067200);

        (string[] memory forImplementations, string[] memory forLibraries) = JsonSerializer.labels(
            implementations,
            new DeploymentTypes.LibraryRecord[](0)
        );

        assertEq(forImplementations.length, 3, "one each");
        assertEq(forImplementations[0], "Minter_v1(ETH::minter)", "the ETH Minter");
        assertEq(forImplementations[1], "Minter_v1(BTC::minter)", "the BTC Minter");
        assertEq(forImplementations[2], "Genesis_v1(ETH::genesis)", "the Genesis");
        assertEq(forLibraries.length, 0, "no libraries");
    }

    /// @dev Two entries of one contract for one proxy are told apart by their months after the key; another proxy's
    ///      entry of the contract keeps the key alone.
    function test_labels_sameProxyTwiceByMonth() public pure {
        DeploymentTypes.ImplementationRecord[] memory implementations = new DeploymentTypes.ImplementationRecord[](3);
        // 2025-12-19T21:38:23Z, 2026-01-03T22:13:59Z
        implementations[0] = _impl("ETH::pool", "src/Pool.sol", "Pool_v1", address(0x30), 1766180303);
        implementations[1] = _impl("ETH::pool", "src/Pool.sol", "Pool_v1", address(0x31), 1767478439);
        implementations[2] = _impl("BTC::pool", "src/Pool.sol", "Pool_v1", address(0x32), 1766180303);

        (string[] memory forImplementations, ) = JsonSerializer.labels(
            implementations,
            new DeploymentTypes.LibraryRecord[](0)
        );

        assertEq(forImplementations[0], "Pool_v1(ETH::pool,2025-12)", "the first by its month");
        assertEq(forImplementations[1], "Pool_v1(ETH::pool,2026-01)", "the second by its month");
        assertEq(forImplementations[2], "Pool_v1(BTC::pool)", "the other proxy's by its key");
    }

    /// @dev A shared implementation and a library are labelled by their month, even alone; libraries of one contract
    ///      in different months by their months.
    function test_labels_sharedAndLibrariesByMonth() public pure {
        DeploymentTypes.ImplementationRecord[] memory implementations = new DeploymentTypes.ImplementationRecord[](1);
        // 2026-03-21T13:44:18Z
        implementations[0] = _impl("*", "src/BaoPauser_v1.sol", "BaoPauser_v1", address(0x30), 1774100658);
        DeploymentTypes.LibraryRecord[] memory libraries = new DeploymentTypes.LibraryRecord[](3);
        // 2025-12-16, 2026-03-24, 2026-05-18
        libraries[0] = _library("Config_v1", address(0xc0), 1765890299);
        libraries[1] = _library("Config_v1", address(0xc1), 1774367339);
        libraries[2] = _library("Config_v1", address(0xc2), 1779064103);

        (string[] memory forImplementations, string[] memory forLibraries) = JsonSerializer.labels(
            implementations,
            libraries
        );

        assertEq(forImplementations[0], "BaoPauser_v1(2026-03)", "the shared implementation");
        assertEq(forLibraries[0], "Config_v1(2025-12)", "the first library");
        assertEq(forLibraries[1], "Config_v1(2026-03)", "the second");
        assertEq(forLibraries[2], "Config_v1(2026-05)", "the third");
    }

    /// @dev Where another entry has the same month and another day, the day replaces the month; one alone in its
    ///      month keeps the month.
    function test_labels_sameMonthByDay() public pure {
        DeploymentTypes.ImplementationRecord[] memory implementations = new DeploymentTypes.ImplementationRecord[](3);
        // 2026-11-12T11:11:35Z, 2026-11-13T00:00:00Z, 2026-10-31T20:58:35Z
        implementations[0] = _impl("*", "src/Upgrader.sol", "Upgrader", address(0x30), 1794481895);
        implementations[1] = _impl("*", "src/Upgrader.sol", "Upgrader", address(0x31), 1794528000);
        implementations[2] = _impl("*", "src/Upgrader.sol", "Upgrader", address(0x32), 1793480315);

        (string[] memory forImplementations, ) = JsonSerializer.labels(
            implementations,
            new DeploymentTypes.LibraryRecord[](0)
        );

        assertEq(forImplementations[0], "Upgrader(2026-11-12)", "by its day");
        assertEq(forImplementations[1], "Upgrader(2026-11-13)", "by its day");
        assertEq(forImplementations[2], "Upgrader(2026-10)", "alone in its month");
    }

    /// @dev Where another entry has the same day, the shortest prefix of the address follows, from 4 hex digits,
    ///      longer where 4 are shared: two upgraders on one day in a month of no other day keep the month; two on
    ///      one day beside a third on another day of the month take the day.
    function test_labels_sameDayByAddress() public pure {
        DeploymentTypes.ImplementationRecord[] memory implementations = new DeploymentTypes.ImplementationRecord[](5);
        // addresses starting 0x508c and 0xfccb; 2026-11-12T11:11:35Z and 2026-11-12T19:51:47Z
        implementations[0] = _impl("*", "src/Upgrader.sol", "Upgrader", address(uint160(0x508c) << 144), 1794481895);
        implementations[1] = _impl("*", "src/Upgrader.sol", "Upgrader", address(uint160(0xfccb) << 144), 1794513107);
        // addresses starting 0x1234a, 0x1234b and 0x1234c; 2026-10-30 twice, and 2026-10-31
        implementations[2] = _impl("*", "src/Oracle.sol", "Oracle", address(uint160(0x1234a) << 140), 1793318400);
        implementations[3] = _impl("*", "src/Oracle.sol", "Oracle", address(uint160(0x1234b) << 140), 1793318400);
        implementations[4] = _impl("*", "src/Oracle.sol", "Oracle", address(uint160(0x1234c) << 140), 1793404800);

        (string[] memory forImplementations, ) = JsonSerializer.labels(
            implementations,
            new DeploymentTypes.LibraryRecord[](0)
        );

        assertEq(forImplementations[0], "Upgrader(2026-11,0x508c)", "by the month and its address");
        assertEq(forImplementations[1], "Upgrader(2026-11,0xfccb)", "by the month and its address");
        assertEq(forImplementations[2], "Oracle(2026-10-30,0x1234a)", "by the day and five digits");
        assertEq(forImplementations[3], "Oracle(2026-10-30,0x1234b)", "by the day and five digits");
        assertEq(forImplementations[4], "Oracle(2026-10-31)", "by its day alone");
    }

    /// @dev No entries, no labels.
    function test_labels_none() public pure {
        (string[] memory forImplementations, string[] memory forLibraries) = JsonSerializer.labels(
            new DeploymentTypes.ImplementationRecord[](0),
            new DeploymentTypes.LibraryRecord[](0)
        );
        assertEq(forImplementations.length + forLibraries.length, 0, "none");
    }

    /// @dev A schema-2 proxy with no `implementationHistory`, such as one written before the list took that name, is
    ///      refused, naming where the list should be.
    function test_parseStateJson_schema2ProxyWithNoHistoryRefused() public {
        string memory json = string.concat(
            '{"schemaVersion":2,"saltPrefix":"s_v1","network":"mainnet","chainId":1,',
            '"baoFactory":"0xD696E56b3A054734d4C6DCBD32E11a278b0EC458","implementations":{},"libraries":{},',
            '"proxies":{"ETH::minter":{"address":"0x0000000000000000000000000000000000001234",',
            '"implementations":[{"address":"0x0000000000000000000000000000000000005678","since":"2025-12-19T21:38:23Z"}],',
            '"salt":"s_v1::ETH::minter","deploymentTime":"2025-12-19T21:38:23Z"}}}'
        );

        vm.expectRevert(
            abi.encodeWithSelector(
                JsonParser.MissingRequiredField.selector,
                "proxies['ETH::minter'].implementationHistory"
            )
        );
        wrapper.parseStateJson(json);
    }

    /// @dev Addresses sort ascending, each once, from none, one, or several with a repeat.
    function test_sortedAddresses_noneOneSeveral() public pure {
        assertEq(JsonSerializer.sortedAddresses(new address[](0)).length, 0, "none");
        address[] memory one = new address[](1);
        one[0] = address(0x5);
        assertEq(JsonSerializer.sortedAddresses(one)[0], address(0x5), "one");
        address[] memory several = new address[](4);
        (several[0], several[1], several[2], several[3]) = (address(0x9), address(0x2), address(0x9), address(0x4));
        address[] memory sorted = JsonSerializer.sortedAddresses(several);
        assertEq(sorted.length, 3, "the repeat once");
        assertEq(sorted[0], address(0x2), "lowest first");
        assertEq(sorted[1], address(0x4), "then the next");
        assertEq(sorted[2], address(0x9), "highest last");
    }

    // ========== JsonParser Tests ==========

    function test_parseStateJson_emptyString() public view {
        DeploymentTypes.State memory state = JsonParser.parseStateJson("");

        assertEq(state.implementations.length, 0, "no implementations");
        assertEq(state.proxies.length, 0, "no proxies");
    }

    function test_parseStateJson_basicState() public view {
        string
            memory json = '{"schemaVersion":1,"version":"v1","saltPrefix":"test_v1","network":"mainnet","chainId":1,"baoFactory":"0xD696E56b3A054734d4C6DCBD32E11a278b0EC458","lastUpdated":"2024-01-01T00:00:00Z","implementations":{},"proxies":{}}';

        DeploymentTypes.State memory state = JsonParser.parseStateJson(json);

        assertEq(state.network, "mainnet", "network parsed");
        assertEq(state.saltPrefix, "test_v1", "saltPrefix parsed");
        assertEq(state.baoFactory, 0xD696E56b3A054734d4C6DCBD32E11a278b0EC458, "baoFactory parsed");
    }

    function test_parseStateJson_revertsSchemaMismatch() public {
        string
            memory json = '{"schemaVersion":99,"saltPrefix":"test_v1","network":"mainnet","baoFactory":"0xD696E56b3A054734d4C6DCBD32E11a278b0EC458"}';

        vm.expectRevert(abi.encodeWithSelector(JsonParser.SchemaMismatch.selector, 2, 99));
        wrapper.parseStateJson(json);
    }

    function test_parseStateJson_revertsMissingSchema() public {
        string
            memory json = '{"saltPrefix":"test_v1","network":"mainnet","baoFactory":"0xD696E56b3A054734d4C6DCBD32E11a278b0EC458"}';

        vm.expectRevert(abi.encodeWithSelector(JsonParser.SchemaMismatch.selector, 2, 0));
        wrapper.parseStateJson(json);
    }

    function test_parseStateJson_revertsMissingNetwork() public {
        string
            memory json = '{"schemaVersion":1,"saltPrefix":"test_v1","network":"","baoFactory":"0xD696E56b3A054734d4C6DCBD32E11a278b0EC458"}';

        vm.expectRevert(abi.encodeWithSelector(JsonParser.MissingRequiredField.selector, "network"));
        wrapper.parseStateJson(json);
    }

    function test_parseStateJson_revertsMissingSaltPrefix() public {
        string
            memory json = '{"schemaVersion":1,"saltPrefix":"","network":"mainnet","baoFactory":"0xD696E56b3A054734d4C6DCBD32E11a278b0EC458"}';

        vm.expectRevert(abi.encodeWithSelector(JsonParser.MissingRequiredField.selector, "saltPrefix"));
        wrapper.parseStateJson(json);
    }

    // ========== Round-trip Tests ==========

    function test_serializeParseRoundTrip() public {
        // Create state with data
        DeploymentTypes.State memory original;
        original.network = "mainnet";
        original.saltPrefix = "roundtrip_test";
        original.baoFactory = address(0xD696E56b3A054734d4C6DCBD32E11a278b0EC458);

        original.implementations = new DeploymentTypes.ImplementationRecord[](1);
        original.implementations[0] = _impl(
            "ETH::minter",
            "@project/Minter.sol",
            "Minter_v1",
            makeAddr("impl1"),
            1704067200
        );

        original.proxies = new DeploymentTypes.ProxyRecord[](1);
        original.proxies[0] = _prox("ETH::minter", makeAddr("proxy1"), makeAddr("impl1"), "roundtrip_test", 1704067200);

        // Serialize
        string memory json = JsonSerializer.renderState(original);

        // Parse
        DeploymentTypes.State memory parsed = JsonParser.parseStateJson(json);

        // Verify
        assertEq(parsed.network, original.network, "network preserved");
        assertEq(parsed.saltPrefix, original.saltPrefix, "saltPrefix preserved");
        assertEq(parsed.baoFactory, original.baoFactory, "baoFactory preserved");
        assertEq(parsed.implementations.length, 1, "one implementation");
        assertEq(parsed.implementations[0].proxy, "ETH::minter", "impl proxy preserved");
        assertEq(parsed.implementations[0].contractType, "Minter_v1", "impl type preserved");
        assertEq(parsed.implementations[0].deploymentTime, 1704067200, "impl time preserved");
        assertEq(parsed.proxies.length, 1, "one proxy");
        assertEq(parsed.proxies[0].id, "ETH::minter", "proxy id preserved");
        // Salt is combined during serialization: saltPrefix::id
        assertEq(parsed.proxies[0].salt, "roundtrip_test::ETH::minter", "proxy salt preserved");
    }

    // ========== Timestamp Formatting Tests ==========

    function test_timestampFormatting_knownValue() public view {
        DeploymentTypes.State memory state;
        state.network = "test";
        state.saltPrefix = "ts";
        state.baoFactory = address(1);

        state.implementations = new DeploymentTypes.ImplementationRecord[](1);
        // 2024-01-01T00:00:00Z
        state.implementations[0] = _impl("test", "test.sol", "Test", address(2), 1704067200);

        string memory json = JsonSerializer.renderState(state);

        assertContains(json, '"deploymentTime":"2024-01-01T00:00:00Z"');
    }

    // ========== Sorting Branch Coverage ==========

    function test_renderState_multipleImplementations_sorted() public view {
        // Tests the sorting swap branch: if (minIndex != i)
        DeploymentTypes.State memory state;
        state.network = "mainnet";
        state.saltPrefix = "test_v1";
        state.baoFactory = address(1);

        // Add in reverse alphabetical order to force sorting swaps
        state.implementations = new DeploymentTypes.ImplementationRecord[](3);
        state.implementations[0] = _impl("ZZZ::last", "test.sol", "Test", address(3), 1704067200);
        state.implementations[1] = _impl("MMM::middle", "test.sol", "Test", address(2), 1704067200);
        state.implementations[2] = _impl("AAA::first", "test.sol", "Test", address(4), 1704067200);

        string memory json = JsonSerializer.renderState(state);

        // All should be present in sorted order
        assertContains(json, '"proxy":"AAA::first"');
        assertContains(json, '"proxy":"MMM::middle"');
        assertContains(json, '"proxy":"ZZZ::last"');
    }

    function test_renderState_multipleProxies_sorted() public view {
        // Tests the proxy sorting swap branch
        DeploymentTypes.State memory state;
        state.network = "mainnet";
        state.saltPrefix = "test_v1";
        state.baoFactory = address(1);

        state.implementations = new DeploymentTypes.ImplementationRecord[](3);
        state.implementations[0] = _impl("ZZZ::last", "src/Z.sol", "Z", address(10), 1704067200);
        state.implementations[1] = _impl("MMM::middle", "src/M.sol", "M", address(11), 1704067200);
        state.implementations[2] = _impl("AAA::first", "src/A.sol", "A", address(12), 1704067200);

        // Add in reverse alphabetical order
        state.proxies = new DeploymentTypes.ProxyRecord[](3);
        state.proxies[0] = _prox("ZZZ::last", address(3), address(10), "s1", 1704067200);
        state.proxies[1] = _prox("MMM::middle", address(2), address(11), "s2", 1704067200);
        state.proxies[2] = _prox("AAA::first", address(4), address(12), "s3", 1704067200);

        string memory json = JsonSerializer.renderState(state);

        // All should be present
        assertContains(json, '"AAA::first"');
        assertContains(json, '"MMM::middle"');
        assertContains(json, '"ZZZ::last"');
    }

    // ========== Quote Escaping Branch Coverage ==========

    function test_renderState_escapesQuotesInStrings() public view {
        // Tests the escape branch in _quote: if (char == '"' || char == '\\')
        DeploymentTypes.State memory state;
        state.network = 'main"net';
        state.saltPrefix = "test\\v1";
        state.baoFactory = address(1);

        string memory json = JsonSerializer.renderState(state);

        // Quotes and backslashes should be escaped
        assertContains(json, '"network":"main\\"net"');
        assertContains(json, '"saltPrefix":"test\\\\v1"');
    }

    // ========== Parser: Invalid Timestamp Branch Coverage ==========

    function test_parseStateJson_invalidTimestampFormat() public {
        // Tests _parseTimestamp with wrong format (not 20 chars or wrong separators)
        string
            memory json = '{"schemaVersion":1,"saltPrefix":"test_v1","network":"mainnet","baoFactory":"0xD696E56b3A054734d4C6DCBD32E11a278b0EC458","implementations":{"0x0000000000000000000000000000000000000001":{"proxy":"test","contractSource":"test.sol","contractType":"Test","deploymentTime":"invalid-time"}},"proxies":{}}';

        vm.expectRevert(abi.encodeWithSelector(JsonParser.InvalidTimestamp.selector, "invalid-time"));
        wrapper.parseStateJson(json);
    }

    function test_parseStateJson_invalidTimestampDigits() public {
        // Tests _parseDigits with non-numeric characters
        string
            memory json = '{"schemaVersion":1,"saltPrefix":"test_v1","network":"mainnet","baoFactory":"0xD696E56b3A054734d4C6DCBD32E11a278b0EC458","implementations":{"0x0000000000000000000000000000000000000001":{"proxy":"test","contractSource":"test.sol","contractType":"Test","deploymentTime":"20XX-01-01T00:00:00Z"}},"proxies":{}}';

        vm.expectRevert(abi.encodeWithSelector(JsonParser.InvalidTimestamp.selector, "20XX-01-01T00:00:00Z"));
        wrapper.parseStateJson(json);
    }

    function test_parseStateJson_emptyTimestamp() public view {
        // Tests _parseTimestamp with empty string -> returns 0
        string
            memory json = '{"schemaVersion":1,"saltPrefix":"test_v1","network":"mainnet","baoFactory":"0xD696E56b3A054734d4C6DCBD32E11a278b0EC458","implementations":{"0x0000000000000000000000000000000000000001":{"proxy":"test","contractSource":"test.sol","contractType":"Test","deploymentTime":""}},"proxies":{}}';

        DeploymentTypes.State memory state = JsonParser.parseStateJson(json);

        assertEq(state.implementations[0].deploymentTime, 0, "empty timestamp returns 0");
    }

    function test_parseStateJson_noImplementationsKey() public view {
        // Tests parseImplementations when .implementations key doesn't exist
        string
            memory json = '{"schemaVersion":1,"saltPrefix":"test_v1","network":"mainnet","baoFactory":"0xD696E56b3A054734d4C6DCBD32E11a278b0EC458","proxies":{}}';

        DeploymentTypes.State memory state = JsonParser.parseStateJson(json);

        assertEq(state.implementations.length, 0, "no implementations when key missing");
    }

    function test_parseStateJson_noProxiesKey() public view {
        // Tests parseProxies when .proxies key doesn't exist
        string
            memory json = '{"schemaVersion":1,"saltPrefix":"test_v1","network":"mainnet","baoFactory":"0xD696E56b3A054734d4C6DCBD32E11a278b0EC458","implementations":{}}';

        DeploymentTypes.State memory state = JsonParser.parseStateJson(json);

        assertEq(state.proxies.length, 0, "no proxies when key missing");
    }

    // ========== Libraries ==========

    /// @dev The `libraries` section of `_fourLibraries` as it renders: sorted, keyed by the checksummed address.
    /// @dev Each labelled: the two Config_v1 deployed on one day by their addresses.
    string private constant FOUR_LIBRARIES =
        '"libraries":{"0xC09238CcE03e5B90ed08360BCbbeC023b456bfDB":{"label":"Config_v1(2023-06)","contractSource":"src/minter/library/Config_v1.sol","contractType":"Config_v1","deploymentTime":"2023-06-01T00:00:00Z"},"0x8298201758B6d75ec40C5335c4F4ea3FE33A86E9":{"label":"Config_v1(2024-01,0x8298)","contractSource":"src/minter/library/Config_v1.sol","contractType":"Config_v1","deploymentTime":"2024-01-01T00:00:00Z"},"0x8c4C0d42757Bb5c1d8EacC300C10c8ed087AC07F":{"label":"Config_v1(2024-01,0x8c4c)","contractSource":"src/minter/library/Config_v1.sol","contractType":"Config_v1","deploymentTime":"2024-01-01T00:00:00Z"},"0x410D41A753B634FfAfF33E27cEdE5ee22439F0fc":{"label":"MinterAdjustments_v1(2023-01)","contractSource":"src/minter/library/MinterAdjustments_v1.sol","contractType":"MinterAdjustments_v1","deploymentTime":"2023-01-01T00:00:00Z"}}';

    /// @dev Four of harbor's libraries, out of order, at times chosen so each sort key decides one pair: the type
    ///      (MinterAdjustments_v1 after every Config_v1, though it is the earliest and its address the lowest), then the
    ///      time (0xC092… before the two of 2024, though its address is the highest), then the address (0x8298… before
    ///      0x8c4C…, the same type and time).
    function _fourLibraries() private pure returns (DeploymentTypes.LibraryRecord[] memory libraries) {
        libraries = new DeploymentTypes.LibraryRecord[](4);
        libraries[0] = _library(
            "MinterAdjustments_v1",
            0x410D41A753B634FfAfF33E27cEdE5ee22439F0fc,
            1672531200 // 2023-01-01T00:00:00Z
        );
        libraries[1] = _library(
            "Config_v1",
            0x8c4C0d42757Bb5c1d8EacC300C10c8ed087AC07F,
            1704067200 // 2024-01-01T00:00:00Z
        );
        libraries[2] = _library(
            "Config_v1",
            0xC09238CcE03e5B90ed08360BCbbeC023b456bfDB,
            1685577600 // 2023-06-01T00:00:00Z
        );
        libraries[3] = _library(
            "Config_v1",
            0x8298201758B6d75ec40C5335c4F4ea3FE33A86E9,
            1704067200 // 2024-01-01T00:00:00Z
        );
    }

    /// @dev A library of harbor's `src/minter/library/`, in the file named after it.
    function _library(
        string memory name,
        address at,
        uint64 time
    ) private pure returns (DeploymentTypes.LibraryRecord memory rec) {
        rec.contractSource = string.concat("src/minter/library/", name, ".sol");
        rec.contractType = name;
        rec.libraryAddress = at;
        rec.deploymentTime = time;
    }

    function _stateWith(
        DeploymentTypes.LibraryRecord[] memory libraries
    ) private pure returns (DeploymentTypes.State memory state) {
        state.network = "mainnet";
        state.saltPrefix = "libraries_v1";
        state.baoFactory = address(0xD696E56b3A054734d4C6DCBD32E11a278b0EC458);
        state.libraries = libraries;
    }

    /// @dev The section sits between the implementations and the proxies, its entries sorted by type, then time, then
    ///      address, whatever order the state holds them in.
    function test_renderState_libraries_sortedByTypeThenTimeThenAddress() public view {
        string memory json = JsonSerializer.renderState(_stateWith(_fourLibraries()));

        assertContains(json, string.concat(',"implementations":{},', FOUR_LIBRARIES, ',"proxies":{}}'));
    }

    /// @dev A state with no libraries renders the section empty, as it renders no implementations.
    function test_renderState_noLibraries_rendersAnEmptySection() public view {
        string memory json = JsonSerializer.renderState(_stateWith(new DeploymentTypes.LibraryRecord[](0)));

        assertContains(json, ',"implementations":{},"libraries":{},"proxies":{}}');
    }

    /// @dev Rendering's memory grows in proportion to the entries: a state of 4N alike entries allocates at most 4 times
    ///      what N take, plus the section buffers' spare capacity. Each entry renders alike whatever their number, so
    ///      all the memory but the three section buffers' grows in proportion. A buffer at least doubles its capacity
    ///      each time it fills, and keeps it under 3 times its length plus 32 bytes, so it allocates under 6 times its
    ///      length plus 64 bytes, and 96 bytes for each of its reallocations, at most 32.
    function test_renderState_memoryGrowsInProportionToTheEntries() public view {
        (uint256 fewAllocated, ) = _renderedMemory(32);
        (uint256 manyAllocated, uint256 manyLength) = _renderedMemory(128);

        assertLe(manyAllocated, 4 * fewAllocated + 6 * manyLength + 3 * (64 + 32 * 96), "memory per entry");
    }

    /// @dev The memory `renderState` allocates for `count` alike implementations, each for a proxy of its own, and the
    ///      length of what it renders.
    function _renderedMemory(uint256 count) private view returns (uint256 allocated, uint256 length) {
        DeploymentTypes.State memory state;
        state.network = "mainnet";
        state.saltPrefix = "test_v1";
        state.implementations = new DeploymentTypes.ImplementationRecord[](count);
        state.proxies = new DeploymentTypes.ProxyRecord[](count);
        for (uint256 i = 0; i < count; ++i) {
            // keys of one length while count is at most 9000
            string memory key = string.concat("market", vm.toString(1000 + i));
            address implementation = address(uint160(0x1000 + i));
            // 2024-01-01T00:00:00Z
            state.implementations[i] = _impl(key, "src/Minter.sol", "Minter_v1", implementation, 1704067200);
            state.proxies[i] = _prox(key, address(uint160(0x2000 + i)), implementation, "", 1704067200);
        }
        uint256 before = _freeMemoryPointer();
        length = bytes(JsonSerializer.renderState(state)).length;
        allocated = _freeMemoryPointer() - before;
    }

    /// @dev Where the next allocation goes: every allocation moves it up, and nothing moves it down.
    function _freeMemoryPointer() private pure returns (uint256 pointer) {
        assembly {
            pointer := mload(0x40)
        }
    }

    /// @dev One library sorts to itself.
    function test_sortedLibraries_oneLibrary() public pure {
        DeploymentTypes.LibraryRecord[] memory one = new DeploymentTypes.LibraryRecord[](1);
        one[0] = _fourLibraries()[0];

        DeploymentTypes.LibraryRecord[] memory sorted = JsonSerializer.sortedLibraries(one);

        assertEq(sorted.length, 1, "one library");
        assertEq(sorted[0].libraryAddress, one[0].libraryAddress, "the library itself");
    }

    /// @dev Every field of every library parses back as it rendered, in the rendered order.
    function test_parseStateJson_libraries_roundTrip() public view {
        DeploymentTypes.State memory parsed = JsonParser.parseStateJson(
            JsonSerializer.renderState(_stateWith(_fourLibraries()))
        );

        DeploymentTypes.LibraryRecord[] memory four = _fourLibraries();
        uint256[4] memory rendered = [uint256(2), 3, 1, 0];
        assertEq(parsed.libraries.length, 4, "four libraries");
        for (uint256 i = 0; i < 4; ++i) {
            DeploymentTypes.LibraryRecord memory expected = four[rendered[i]];
            assertEq(parsed.libraries[i].libraryAddress, expected.libraryAddress, "address");
            assertEq(parsed.libraries[i].contractSource, expected.contractSource, "source");
            assertEq(parsed.libraries[i].contractType, expected.contractType, "type");
            assertEq(parsed.libraries[i].deploymentTime, expected.deploymentTime, "time");
        }
    }

    /// @dev A file written before the section existed loads with no libraries.
    function test_parseStateJson_noLibrariesKey() public view {
        string
            memory json = '{"schemaVersion":1,"saltPrefix":"test_v1","network":"mainnet","baoFactory":"0xD696E56b3A054734d4C6DCBD32E11a278b0EC458","implementations":{},"proxies":{}}';

        DeploymentTypes.State memory state = JsonParser.parseStateJson(json);

        assertEq(state.libraries.length, 0, "no libraries when key missing");
    }

    /// @dev The four libraries saved, beside an implementation and a proxy, and read back. A regression file, kept: time
    ///      and chain are pinned. Its tracked copy is always there, so the test writes a marker at the path first, and
    ///      only a replaced marker shows that this save wrote the file.
    function test_save_libraries_savesTheSection() public {
        string memory path = string.concat(
            vm.projectRoot(),
            "/results/deployments/JsonSerializerTest::save_libraries.state.json"
        );
        string memory marker = "the test wrote this before the save; the save did not replace it";
        vm.writeFile(path, marker);
        DeploymentTypes.State memory state = _stateWith(_fourLibraries());
        state.implementations = new DeploymentTypes.ImplementationRecord[](1);
        state.implementations[0] = _impl(
            "ETH::minter",
            "@project/Minter.sol",
            "Minter_v1",
            address(0x1000000000000000000000000000000000000001),
            1704067200
        );
        state.proxies = new DeploymentTypes.ProxyRecord[](1);
        state.proxies[0] = _prox(
            "ETH::minter",
            address(0x2000000000000000000000000000000000000002),
            address(0x1000000000000000000000000000000000000001),
            "libraries_v1",
            1704067200
        );
        vm.warp(1);
        vm.chainId(31337);

        DeploymentState.save(state, path);

        string memory written = vm.readFile(path);
        assertNotEq(written, marker, "this run saved the file");
        assertEq(JsonParser.parseStateJson(written).libraries.length, 4, "the file holds the four libraries");
    }

    // ========== Helper Functions ==========

    /// @dev An implementation record with a source and a type, its libraries not recorded, no salt and no commit.
    function _impl(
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

    /// @dev A proxy record whose deploy installed `implementation`, at the deploy's time, with no commit.
    function _prox(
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

    function assertContains(string memory haystack, string memory needle) internal pure {
        bytes memory haystackBytes = bytes(haystack);
        bytes memory needleBytes = bytes(needle);

        if (needleBytes.length > haystackBytes.length) {
            revert(string.concat("String '", haystack, "' does not contain '", needle, "'"));
        }

        bool found = false;
        for (uint256 i = 0; i <= haystackBytes.length - needleBytes.length; i++) {
            bool match_ = true;
            for (uint256 j = 0; j < needleBytes.length; j++) {
                if (haystackBytes[i + j] != needleBytes[j]) {
                    match_ = false;
                    break;
                }
            }
            if (match_) {
                found = true;
                break;
            }
        }

        if (!found) {
            revert(string.concat("String does not contain expected substring: ", needle));
        }
    }

    // ========== Sorting Tests ==========

    /// @dev Helper to create a ProxyRecord with just an id (other fields don't affect sorting)
    function makeProxy(string memory id) internal pure returns (DeploymentTypes.ProxyRecord memory) {
        return _prox(id, address(0x1), address(0x2), id, 1000);
    }

    /// @dev Sort proxies and return array of ids in sorted order
    function sortIds(string[] memory ids) internal pure returns (string[] memory) {
        DeploymentTypes.ProxyRecord[] memory proxies = new DeploymentTypes.ProxyRecord[](ids.length);
        for (uint256 i = 0; i < ids.length; ++i) {
            proxies[i] = makeProxy(ids[i]);
        }
        DeploymentTypes.ProxyRecord[] memory sorted = JsonSerializer.sortedProxies(proxies);
        string[] memory result = new string[](sorted.length);
        for (uint256 i = 0; i < sorted.length; ++i) {
            result[i] = sorted[i].id;
        }
        return result;
    }

    /// @dev Assert two string arrays are equal
    function assertOrder(string[] memory actual, string[] memory expected) internal pure {
        require(actual.length == expected.length, "length mismatch");
        for (uint256 i = 0; i < actual.length; ++i) {
            require(
                keccak256(bytes(actual[i])) == keccak256(bytes(expected[i])),
                string.concat("mismatch at ", vm.toString(i), ": got ", actual[i], " expected ", expected[i])
            );
        }
    }

    function test_sorting_fewerFieldsFirst() public pure {
        string[] memory input = new string[](3);
        input[0] = "BTC::stETH::minter";
        input[1] = "BTC::pegged";
        input[2] = "BTC";

        string[] memory expected = new string[](3);
        expected[0] = "BTC";
        expected[1] = "BTC::pegged";
        expected[2] = "BTC::stETH::minter";

        assertOrder(sortIds(input), expected);

        string[] memory input2 = new string[](3);
        input2[0] = "BTC::fxUSD::minter";
        input2[1] = "BTC::pegged";
        input2[2] = "BTC";

        string[] memory expected2 = new string[](3);
        expected2[0] = "BTC";
        expected2[1] = "BTC::pegged";
        expected2[2] = "BTC::fxUSD::minter";

        assertOrder(sortIds(input2), expected2);
    }

    function test_sorting_lexicographicWithinSameFieldCount() public pure {
        string[] memory input = new string[](3);
        input[0] = "ETH::pegged";
        input[1] = "BTC::pegged";
        input[2] = "EUR::pegged";

        string[] memory expected = new string[](3);
        expected[0] = "BTC::pegged";
        expected[1] = "ETH::pegged";
        expected[2] = "EUR::pegged";

        assertOrder(sortIds(input), expected);
    }

    function test_sorting_secondFieldDiffers() public pure {
        string[] memory input = new string[](3);
        input[0] = "BTC::stETH::minter";
        input[1] = "BTC::fxUSD::minter";
        input[2] = "BTC::WBTC::minter";

        string[] memory expected = new string[](3);
        expected[0] = "BTC::WBTC::minter";
        expected[1] = "BTC::fxUSD::minter";
        expected[2] = "BTC::stETH::minter";

        assertOrder(sortIds(input), expected);
    }

    function test_sorting_shorterFieldBeforeLongerPrefix() public pure {
        string[] memory input = new string[](2);
        input[0] = "BTC9::pegged";
        input[1] = "BTC::pegged";

        string[] memory expected = new string[](2);
        expected[0] = "BTC::pegged";
        expected[1] = "BTC9::pegged";

        assertOrder(sortIds(input), expected);
    }

    function test_sorting_numericalInField() public pure {
        string[] memory input = new string[](3);
        input[0] = "A2::x";
        input[1] = "A1::x";
        input[2] = "AA::x";

        string[] memory expected = new string[](3);
        expected[0] = "A1::x";
        expected[1] = "A2::x";
        expected[2] = "AA::x";

        assertOrder(sortIds(input), expected);
    }

    function test_sorting_singleColonIsNotDelimiter() public pure {
        string[] memory input = new string[](2);
        input[0] = "A:B";
        input[1] = "A::B";

        string[] memory expected = new string[](2);
        expected[0] = "A::B";
        expected[1] = "A:B";

        assertOrder(sortIds(input), expected);
    }

    function test_sorting_realWorldSalts() public pure {
        string[] memory input = new string[](6);
        input[0] = "ETH::fxUSD::minter";
        input[1] = "BTC::stETH::minter";
        input[2] = "ETH::pegged";
        input[3] = "BTC::pegged";
        input[4] = "BTC::fxUSD::minter";
        input[5] = "EUR::pegged";

        string[] memory expected = new string[](6);
        expected[0] = "BTC::pegged";
        expected[1] = "BTC::fxUSD::minter";
        expected[2] = "BTC::stETH::minter";
        expected[3] = "ETH::pegged";
        expected[4] = "ETH::fxUSD::minter";
        expected[5] = "EUR::pegged";

        assertOrder(sortIds(input), expected);
    }

    function test_sorting_emptyArray() public pure {
        string[] memory input = new string[](0);
        string[] memory result = sortIds(input);
        require(result.length == 0, "expected empty array");
    }

    function test_sorting_singleElement() public pure {
        string[] memory input = new string[](1);
        input[0] = "BTC::pegged";

        string[] memory expected = new string[](1);
        expected[0] = "BTC::pegged";

        assertOrder(sortIds(input), expected);
    }

    function test_sorting_identicalElements() public pure {
        string[] memory input = new string[](2);
        input[0] = "BTC::pegged";
        input[1] = "BTC::pegged";

        string[] memory expected = new string[](2);
        expected[0] = "BTC::pegged";
        expected[1] = "BTC::pegged";

        assertOrder(sortIds(input), expected);
    }

    // ========== Edge Case Branch Coverage for _compareSalt ==========

    /// @dev Tests the branch where B's field ends before A's field (delimB is true, delimA is false)
    /// This triggers line 146: `else if (delimB) { return 1; }`
    /// Selection sort calls _compareSalt(sorted[j], ..., sorted[minIndex], ...) where j > minIndex
    /// So with input ["AB::x", "ABCD::x"], it compares A="ABCD::x" vs B="AB::x"
    /// At position 2: A='C' (delimA=false), B='::' (delimB=true) -> line 146
    function test_sorting_fieldBEndsFirst() public pure {
        string[] memory input = new string[](2);
        input[0] = "AB::x"; // sorted[0] = minIndex
        input[1] = "ABCD::x"; // sorted[1] = j, becomes A in comparison

        string[] memory expected = new string[](2);
        expected[0] = "AB::x";
        expected[1] = "ABCD::x";

        assertOrder(sortIds(input), expected);
    }

    /// @dev Tests branch when A exhausts first with same field counts
    /// This triggers line 157-159: remaining field count comparisons when i < lenA
    function test_sorting_exhaustedWithRemainingFieldsA() public pure {
        // Compare "A::B::C" vs "A::B" - A has more fields but same prefix
        // When B exhausts, A still has characters, but fewer remaining fields means B < A
        string[] memory input = new string[](2);
        input[0] = "X::Y::Z";
        input[1] = "X::Y";

        string[] memory expected = new string[](2);
        expected[0] = "X::Y";
        expected[1] = "X::Y::Z";

        assertOrder(sortIds(input), expected);
    }

    /// @dev Tests branch when B exhausts first with same field counts
    /// This triggers line 162-165: remaining field count comparisons when j < lenB
    function test_sorting_exhaustedWithRemainingFieldsB() public pure {
        // Compare "X::Y" vs "X::Y::Z"
        string[] memory input = new string[](2);
        input[0] = "X::Y";
        input[1] = "X::Y::Z";

        string[] memory expected = new string[](2);
        expected[0] = "X::Y";
        expected[1] = "X::Y::Z";

        assertOrder(sortIds(input), expected);
    }

    /// @dev Tests equal strings that are prefixes of each other but different lengths
    function test_sorting_prefixDifferentLengths() public pure {
        // "ABC" vs "ABCD" (no delimiters - single field each)
        string[] memory input = new string[](2);
        input[0] = "ABCD";
        input[1] = "ABC";

        string[] memory expected = new string[](2);
        expected[0] = "ABC";
        expected[1] = "ABCD";

        assertOrder(sortIds(input), expected);
    }

    /// @dev Tests the i < lenA branch in _compareSalt (line 157-160)
    /// When the longer string comes after the shorter one in the input array,
    /// the comparator is called with a=longer, b=shorter, triggering i < lenA
    function test_sorting_longerStringAfterShorter() public pure {
        // Input order: shorter first, longer second
        // Selection sort calls _compareSalt(sorted[j], sorted[minIndex]) where j > minIndex
        // So with ["ABC", "ABCD"], it compares a="ABCD" vs b="ABC", hitting i < lenA
        string[] memory input = new string[](2);
        input[0] = "ABC";
        input[1] = "ABCD";

        string[] memory expected = new string[](2);
        expected[0] = "ABC";
        expected[1] = "ABCD";

        assertOrder(sortIds(input), expected);
    }

    /// @dev Tests when remaining field counts differ after one string exhausts
    function test_sorting_exhaustedDifferentFieldCounts() public pure {
        // "A::B" vs "A::B::C::D" - A exhausts, then remaining field comparison
        string[] memory input = new string[](3);
        input[0] = "A::B::C::D";
        input[1] = "A::B";
        input[2] = "A::B::C";

        string[] memory expected = new string[](3);
        expected[0] = "A::B";
        expected[1] = "A::B::C";
        expected[2] = "A::B::C::D";

        assertOrder(sortIds(input), expected);
    }

    /// @dev Tests within-field length comparison (shorter prefix first)
    function test_sorting_shorterVsLongerSingleField() public pure {
        string[] memory input = new string[](2);
        input[0] = "ABC";
        input[1] = "AB";

        string[] memory expected = new string[](2);
        expected[0] = "AB";
        expected[1] = "ABC";

        assertOrder(sortIds(input), expected);
    }
}
