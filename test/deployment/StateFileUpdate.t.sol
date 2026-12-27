// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {Test} from "forge-std/Test.sol";

import {DeploymentTypes} from "@bao-script/deployment/DeploymentTypes.sol";
import {JsonParser} from "@bao-script/deployment/JsonParser.sol";
import {StateFileUpdate} from "@bao-script/deployment/StateFileUpdate.s.sol";

/// @dev The merge, reachable from a test.
contract StateFileUpdateHarness is StateFileUpdate {
    function apply_(
        DeploymentTypes.State memory state,
        string memory findings
    ) external view returns (DeploymentTypes.State memory) {
        _apply(state, findings);
        return state;
    }
}

contract StateFileUpdateTest is Test {
    StateFileUpdateHarness internal update;

    address internal constant MINTER = address(0x5678);
    address internal constant CONFIG = address(0xc0);
    address internal constant INNER = address(0xc1);
    address internal constant SIZING = address(0xc2);

    /// A schema-1 file: one implementation in the remapped path form, with no libraries recorded, and one proxy.
    string internal constant SCHEMA_1 =
        '{"schemaVersion":1,"version":"v1","saltPrefix":"s_v1","network":"mainnet","chainId":1,'
        '"baoFactory":"0xD696E56b3A054734d4C6DCBD32E11a278b0EC458","lastUpdated":"2026-01-01T00:00:00Z",'
        '"implementations":{"0x0000000000000000000000000000000000005678":{"proxy":"ETH::minter",'
        '"contractSource":"@harbor/minter/Minter_v1.sol","contractType":"Minter_v1",'
        '"deploymentTime":"2025-12-19T21:38:23Z"}},'
        '"proxies":{"ETH::minter":{"address":"0x0000000000000000000000000000000000001234",'
        '"implementation":"0x0000000000000000000000000000000000005678","salt":"s_v1::ETH::minter",'
        '"deploymentTime":"2025-12-19T21:38:23Z"}}}';

    /// What an audit found: the implementation's compiler path and its one library; that library, which links
    /// another; and a second library whose links are not known.
    string internal constant FINDINGS =
        '{"implementations":{"0x0000000000000000000000000000000000005678":{"contractSource":"src/minter/Minter_v1.sol",'
        '"contractType":"Minter_v1","libraries":["0x00000000000000000000000000000000000000c0"]}},'
        '"libraries":{"0x00000000000000000000000000000000000000c0":{"contractSource":"src/minter/library/Config_v1.sol",'
        '"contractType":"Config_v1","libraries":["0x00000000000000000000000000000000000000c1"],'
        '"deploymentTime":"2025-12-16T13:04:59Z"},'
        '"0x00000000000000000000000000000000000000c2":{"contractSource":"src/minter/library/Sizing.sol",'
        '"contractType":"Sizing","deploymentTime":"2025-12-16T13:05:11Z"}}}';

    function setUp() public {
        update = new StateFileUpdateHarness();
    }

    /// An implementation the file holds takes the source, the contract and the libraries the findings give it, and
    /// its libraries are then recorded.
    function test_apply_completesAnImplementation() public view {
        DeploymentTypes.State memory state = update.apply_(JsonParser.parseStateJson(SCHEMA_1), FINDINGS);

        DeploymentTypes.ImplementationRecord memory rec = state.implementations[0];
        assertEq(rec.contractSource, "src/minter/Minter_v1.sol", "the compiler's path");
        assertEq(rec.contractType, "Minter_v1", "the contract");
        assertTrue(rec.librariesRecorded, "libraries recorded");
        assertEq(rec.libraries.length, 1, "one library");
        assertEq(rec.libraries[0], CONFIG, "the one found");
    }

    /// A library the file does not hold is added, with its creation time; its links are recorded where the findings
    /// give them, and left unrecorded where they do not.
    function test_apply_addsTheLibraries() public view {
        DeploymentTypes.State memory state = update.apply_(JsonParser.parseStateJson(SCHEMA_1), FINDINGS);

        assertEq(state.libraries.length, 2, "both added");
        DeploymentTypes.LibraryRecord memory config = state.libraries[0];
        assertEq(config.libraryAddress, CONFIG, "the first");
        assertEq(config.contractSource, "src/minter/library/Config_v1.sol", "its source");
        assertEq(config.deploymentTime, 1765890299, "its creation, 2025-12-16T13:04:59Z");
        assertTrue(config.librariesRecorded, "its links recorded");
        assertEq(config.libraries[0], INNER, "the library it links");
        assertEq(state.libraries[1].libraryAddress, SIZING, "the second");
        assertFalse(state.libraries[1].librariesRecorded, "its links not known");
    }

    /// A library the file holds takes what the findings give it, in its place, and no second entry is added.
    function test_apply_completesALibraryTheFileHolds() public view {
        DeploymentTypes.State memory state = JsonParser.parseStateJson(SCHEMA_1);
        state.libraries = new DeploymentTypes.LibraryRecord[](1);
        state.libraries[0].libraryAddress = CONFIG;
        state.libraries[0].contractType = "Config_v1";

        state = update.apply_(state, FINDINGS);

        assertEq(state.libraries.length, 2, "the held one, and the new one");
        assertEq(state.libraries[0].libraryAddress, CONFIG, "the held one in its place");
        assertTrue(state.libraries[0].librariesRecorded, "its links now recorded");
        assertEq(state.libraries[0].libraries[0], INNER, "the library it links");
    }

    /// A proxy takes the list of implementations the findings give it, in their order, each from its time.
    function test_apply_givesAProxyTheImplementationsItRan() public view {
        string memory findings = string.concat(
            '{"proxies":{"ETH::minter":[{"address":"0x0000000000000000000000000000000000005678",',
            '"since":"2025-12-19T21:38:23Z"},{"address":"0x00000000000000000000000000000000000000d8",',
            '"since":"2026-03-21T14:43:11Z"},{"address":"0x0000000000000000000000000000000000005678",',
            '"since":"2026-03-25T12:58:11Z"}]}}'
        );

        DeploymentTypes.State memory state = update.apply_(JsonParser.parseStateJson(SCHEMA_1), findings);

        DeploymentTypes.Installed[] memory ran = state.proxies[0].implementationHistory;
        assertEq(ran.length, 3, "three");
        assertEq(ran[0].implementation, MINTER, "the deploy's");
        assertEq(ran[1].implementation, address(0xd8), "then the pauser");
        assertEq(ran[1].since, 1774104191, "from 2026-03-21T14:43:11Z");
        assertEq(ran[2].implementation, MINTER, "then the deploy's again");
    }

    /// An empty list leaves a proxy with none: the findings say what it ran.
    function test_apply_anEmptyListIsTheProxysList() public view {
        DeploymentTypes.State memory state = update.apply_(
            JsonParser.parseStateJson(SCHEMA_1),
            '{"proxies":{"ETH::minter":[]}}'
        );
        assertEq(state.proxies[0].implementationHistory.length, 0, "none");
    }

    /// An implementation the file does not hold is added, for the proxy and from the time its finding gives, its
    /// libraries unrecorded where the finding gives none; the entry the file holds is unchanged.
    function test_apply_addsAnImplementationTheFileLacks() public view {
        string memory findings = string.concat(
            '{"implementations":{"0x00000000000000000000000000000000000000d8":{"proxy":"*",',
            '"contractSource":"src/BaoPauser_v1.sol","contractType":"BaoPauser_v1",',
            '"deploymentTime":"2025-12-16T13:04:59Z"}}}'
        );

        DeploymentTypes.State memory state = update.apply_(JsonParser.parseStateJson(SCHEMA_1), findings);

        assertEq(state.implementations.length, 2, "the held one, and the added one");
        assertEq(state.implementations[0].contractSource, "@harbor/minter/Minter_v1.sol", "the held one unchanged");
        DeploymentTypes.ImplementationRecord memory added = state.implementations[1];
        assertEq(added.implementation, address(0xd8), "its address");
        assertEq(added.proxy, "*", "for several proxies");
        assertEq(added.contractSource, "src/BaoPauser_v1.sol", "its source");
        assertEq(added.contractType, "BaoPauser_v1", "its contract");
        assertEq(added.deploymentTime, 1765890299, "its creation, 2025-12-16T13:04:59Z");
        assertFalse(added.librariesRecorded, "its links not known");
    }

    /// An implementation takes the salt its finding gives, one the file holds and one it does not; one whose finding
    /// gives none has none.
    function test_apply_takesTheSaltAFindingGives() public view {
        string memory findings = string.concat(
            '{"implementations":{"0x0000000000000000000000000000000000005678":{"contractSource":"src/M.sol",',
            '"contractType":"Minter_v1","salt":"s_v1::held"},',
            '"0x00000000000000000000000000000000000000d8":{"proxy":"*","contractSource":"src/P.sol",',
            '"contractType":"HarborPauser_v1","salt":"harbor_v1::HarborPauser_v1",',
            '"deploymentTime":"2025-12-16T13:04:59Z"},',
            '"0x00000000000000000000000000000000000000d9":{"proxy":"*","contractSource":"src/Q.sol",',
            '"contractType":"BaoPauser_v1","deploymentTime":"2025-12-16T13:04:59Z"}}}'
        );

        DeploymentTypes.State memory state = update.apply_(JsonParser.parseStateJson(SCHEMA_1), findings);

        assertEq(state.implementations[0].salt, "s_v1::held", "the held one's");
        assertEq(state.implementations[1].implementation, address(0xd8), "the added one");
        assertEq(state.implementations[1].salt, "harbor_v1::HarborPauser_v1", "its salt");
        assertEq(state.implementations[2].implementation, address(0xd9), "the one with no salt given");
        assertEq(state.implementations[2].salt, "", "none");
    }

    /// Findings for a proxy the file does not hold are refused, naming its id.
    function test_apply_refusesAFindingForNoProxy() public {
        DeploymentTypes.State memory state = JsonParser.parseStateJson(SCHEMA_1);

        vm.expectRevert(abi.encodeWithSelector(StateFileUpdate.FindingForNoProxy.selector, "BTC::minter"));
        update.apply_(state, '{"proxies":{"BTC::minter":[]}}');
    }

    /// Findings for an implementation the file does not hold, with no creation time, are refused, naming its address.
    function test_apply_refusesAFindingForNoEntry() public {
        DeploymentTypes.State memory state = JsonParser.parseStateJson(SCHEMA_1);
        state.implementations[0].implementation = address(0x9999);

        vm.expectRevert(abi.encodeWithSelector(StateFileUpdate.FindingForNoEntry.selector, MINTER));
        update.apply_(state, FINDINGS);
    }

    /// The run rewrites a schema-1 file in schema 2, completed, on the file's own chain, its proxy's first
    /// implementation the one recorded at its deploy, labelled by its contract and its proxy. The files are written
    /// under ./tmp, which nothing tracks.
    function test_run_rewritesTheFileInTheNewestSchema() public {
        string memory state = string.concat(vm.projectRoot(), "/tmp/StateFileUpdateTest.state.json");
        string memory findings = string.concat(vm.projectRoot(), "/tmp/StateFileUpdateTest.findings.json");
        vm.createDir(string.concat(vm.projectRoot(), "/tmp"), true);
        vm.writeFile(state, SCHEMA_1);
        vm.writeFile(findings, FINDINGS);

        update.run(state, findings);

        string memory written = vm.readFile(state);
        assertEq(vm.parseJsonUint(written, ".schemaVersion"), 2, "the newest schema");
        assertEq(vm.parseJsonUint(written, ".chainId"), 1, "the file's own chain");
        DeploymentTypes.State memory read = JsonParser.parseStateJson(written);
        assertEq(read.implementations[0].contractSource, "src/minter/Minter_v1.sol", "completed");
        assertEq(read.libraries.length, 2, "the libraries added");
        assertEq(read.proxies[0].implementationHistory[0].implementation, MINTER, "the proxy's first implementation");
        assertEq(
            vm.parseJsonString(written, ".proxies['ETH::minter'].implementationHistory[0].label"),
            "Minter_v1(ETH::minter)",
            "labelled by its contract and its proxy"
        );
    }
}
