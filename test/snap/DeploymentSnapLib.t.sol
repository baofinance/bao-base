// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {Test} from "forge-std/Test.sol";
import {ERC1967Utils} from "@openzeppelin/contracts/proxy/ERC1967/ERC1967Utils.sol";
import {HarborPauserTestDeployRun} from "@bao-test/HarborPauserTestDeployRun.sol";
import {ERC1967ProxyLeftUninitialized} from "@bao-test/mocks/ERC1967ProxyLeftUninitialized.sol";
import {DeploymentSnapLib} from "@bao-script/snap/DeploymentSnapLib.sol";
import {HARBOR_PAUSER_SALT_PREFIX} from "@bao-script/src/Pausers.sol";

// The seed of a holder's role slot in Solady's OwnableRoles: the slot is the hash of the holder's 20 bytes then the
// seed's 12.
uint256 constant ROLE_SLOT_SEED = 0x8b78c6d8;

/// The implementation the snapped proxies run: a view of each kind a reading decodes.
contract SnapTarget {
    error Refused(uint256 code);

    function count() external pure returns (uint256) {
        return 42;
    }

    function token() external pure returns (address) {
        return address(0xA11CE);
    }

    function open() external pure returns (bool) {
        return true;
    }

    function name() external pure returns (string memory) {
        return 'Gold "anchor"\n';
    }

    function tag() external pure returns (bytes4) {
        return 0x12345678;
    }

    function drift() external pure returns (int24) {
        return -7;
    }

    function pair() external pure returns (uint112, address) {
        return (5, address(0xB0B));
    }

    function both() external pure returns (string memory, bytes memory) {
        return ("a\tb", hex"beef");
    }

    function list() external pure returns (uint256[] memory values) {
        values = new uint256[](2);
        values[0] = 1;
        values[1] = 2;
    }

    /// Answers 4 bytes where it declares a uint256.
    function short() external pure returns (uint256 value) {
        value = 0x11223344;
        assembly {
            mstore(0, value)
            return(28, 4)
        }
    }

    function nothing() external pure {}

    /// The proxy's slot 5: what it answers depends on whose storage it runs in.
    function stored() external view returns (uint256 value) {
        assembly {
            value := sload(5)
        }
    }

    function balanceOf(address account) external pure returns (uint256) {
        return uint256(uint160(account)) % 1000;
    }

    /// The count of the contract whose address is in the proxy's slot 6: a view that calls another contract.
    function peerCount() external view returns (uint256) {
        address peer;
        assembly {
            peer := sload(6)
        }
        return SnapTarget(peer).count();
    }

    function fails() external pure returns (uint256) {
        revert Refused(9);
    }

    /// The holder's roles, kept in a slot computed in assembly, as Solady's OwnableRoles keeps them.
    function rolesOf(address holder) external view returns (uint256 roles) {
        assembly {
            mstore(0x0c, ROLE_SLOT_SEED)
            mstore(0x00, holder)
            roles := sload(keccak256(0x0c, 0x20))
        }
    }

    /// The proxy's slots 3 and 4 added: a view that reads two slots.
    function total() external view returns (uint256 sum) {
        assembly {
            sum := add(sload(3), sload(4))
        }
    }
}

/// Calls the library externally, so a test can expect its reverts.
contract SnapHarness {
    function read(
        string memory listing,
        string memory prefix,
        address[] memory extraKnown
    ) external returns (DeploymentSnapLib.Reading[] memory) {
        return DeploymentSnapLib.read(listing, prefix, extraKnown);
    }

    function readWritten(
        string memory listing,
        string memory prefix,
        address[] memory extraKnown,
        DeploymentSnapLib.Slot[] memory written
    ) external returns (DeploymentSnapLib.Reading[] memory) {
        return DeploymentSnapLib.read(listing, prefix, extraKnown, written);
    }

    function fieldValue(
        string memory listing,
        address proxy,
        string memory contractType,
        string memory label
    ) external view returns (string memory) {
        return DeploymentSnapLib.fieldValue(DeploymentSnapLib.parse(listing), proxy, contractType, label);
    }
}

contract DeploymentSnapLibTest is Test {
    uint256 private constant FORK_BLOCK = 5_000;

    address private harness;
    address private target;
    address private pauser;
    address private pool;
    address private paused;
    address private silver;
    address private alice = makeAddr("alice");
    address private bob = makeAddr("bob");

    function setUp() public {
        vm.roll(FORK_BLOCK);
        harness = address(new SnapHarness());
        target = address(new SnapTarget());
        HarborPauserTestDeployRun run = new HarborPauserTestDeployRun(HARBOR_PAUSER_SALT_PREFIX, "test");
        run.ensureFactory();
        pauser = run.deploy();
        pool = address(new ERC1967ProxyLeftUninitialized(target));
        paused = address(new ERC1967ProxyLeftUninitialized(target));
        silver = address(new ERC1967ProxyLeftUninitialized(target));
        vm.store(paused, ERC1967Utils.IMPLEMENTATION_SLOT, bytes32(uint256(uint160(pauser))));
    }

    // ── the listing a test reads, as bin/snap writes one ──────────────────────────────────────────

    function _proxies() private view returns (string memory) {
        string memory proxies = string.concat(
            string.concat("proxy\tGOLD::pool\t", vm.toString(pool), "\n"),
            string.concat("proxy\tGOLD::paused\t", vm.toString(paused), "\n"),
            string.concat("proxy\tSILVER::pool\t", vm.toString(silver), "\n")
        );
        return
            string.concat(
                proxies,
                string.concat("implementation\t", vm.toString(target), "\tSnapTarget\n"),
                string.concat("implementation\t", vm.toString(pauser), "\tHarborPauser_v1\n")
            );
    }

    function _view(
        string memory signature,
        bytes4 selector,
        string memory argument,
        string memory outputs
    ) private pure returns (string memory) {
        string memory head = string.concat(
            "view\tSnapTarget\t",
            signature,
            "\t",
            vm.toString(abi.encodePacked(selector))
        );
        return string.concat(head, "\t", argument, "\t", outputs, "\n");
    }

    function _views() private pure returns (string memory) {
        return string.concat(_viewsReturningNoAddress(), _viewsReturningAddresses());
    }

    /// The views with no argument that return an address: token() one, pair() one among its outputs.
    function _viewsReturningAddresses() private pure returns (string memory views) {
        views = _view("token()", SnapTarget.token.selector, "none", "address");
        views = string.concat(views, _view("pair()", SnapTarget.pair.selector, "none", "uint,address"));
    }

    function _viewsReturningNoAddress() private pure returns (string memory views) {
        views = _view("count()", SnapTarget.count.selector, "none", "uint");
        views = string.concat(views, _view("open()", SnapTarget.open.selector, "none", "bool"));
        views = string.concat(views, _view("name()", SnapTarget.name.selector, "none", "string"));
        views = string.concat(views, _view("tag()", SnapTarget.tag.selector, "none", "bytes4"));
        views = string.concat(views, _view("drift()", SnapTarget.drift.selector, "none", "int"));
        views = string.concat(views, _view("both()", SnapTarget.both.selector, "none", "string,bytes"));
        views = string.concat(views, _view("list()", SnapTarget.list.selector, "none", "raw"));
        views = string.concat(views, _view("short()", SnapTarget.short.selector, "none", "uint"));
        views = string.concat(views, _view("nothing()", SnapTarget.nothing.selector, "none", "-"));
        views = string.concat(views, _view("stored()", SnapTarget.stored.selector, "none", "uint"));
        views = string.concat(views, _view("balanceOf(address)", SnapTarget.balanceOf.selector, "address", "uint"));
        views = string.concat(views, _view("fails()", SnapTarget.fails.selector, "none", "uint"));
        views = string.concat(views, _view("peerCount()", SnapTarget.peerCount.selector, "none", "uint"));
        views = string.concat(views, _view("rolesOf(address)", SnapTarget.rolesOf.selector, "address", "uint"));
        views = string.concat(views, _view("total()", SnapTarget.total.selector, "none", "uint"));
    }

    function _place(uint256 offset, uint256 size, string memory kind) private pure returns (string memory) {
        return string.concat(vm.toString(offset), "\t", vm.toString(size), "\t", kind, "\n");
    }

    function _field(
        string memory label,
        uint256 slot,
        uint256 offset,
        uint256 size,
        string memory kind
    ) private pure returns (string memory) {
        string memory head = string.concat("storage\tSnapTarget\t", label, "\t", vm.toString(bytes32(slot)));
        return string.concat(head, "\t", _place(offset, size, kind));
    }

    function _entry(
        string memory label,
        uint256 mappingSlot,
        string memory keyKinds,
        string memory slots,
        uint256 size,
        string memory kind
    ) private pure returns (string memory) {
        string memory head = string.concat("entry\tSnapTarget\t", label, "\t", vm.toString(bytes32(mappingSlot)));
        return string.concat(head, "\t", keyKinds, "\t", slots, "\t", _place(0, size, kind));
    }

    function _element(
        string memory label,
        uint256 arraySlot,
        uint256 elementBytes,
        uint256 slot,
        uint256 offset,
        uint256 size,
        string memory kind
    ) private pure returns (string memory) {
        string memory head = string.concat("element\tSnapTarget\t", label, "\t", vm.toString(bytes32(arraySlot)));
        return
            string.concat(
                head,
                "\t",
                vm.toString(elementBytes),
                "\t",
                vm.toString(slot),
                "\t",
                _place(offset, size, kind)
            );
    }

    uint256 private constant BALANCES_SLOT = 7;
    uint256 private constant DEPOSITS_SLOT = 8;
    uint256 private constant HISTORY_SLOT = 9;
    uint256 private constant MARKS_SLOT = 10;
    /// A dynamic array of a struct of two slots: an address, then a uint64.
    uint256 private constant POSITIONS_SLOT = 11;
    /// A dynamic array of uint128, two to a slot.
    uint256 private constant AMOUNTS_SLOT = 12;

    function _fields() private pure returns (string memory fields) {
        fields = _field("count", 0, 0, 8, "uint");
        fields = string.concat(fields, _field("open", 0, 8, 1, "bool"));
        fields = string.concat(fields, _field("token", 0, 9, 20, "address"));
        fields = string.concat(fields, _field("drift", 1, 0, 16, "int"));
        fields = string.concat(fields, _field("tag", 1, 16, 4, "bytes4"));
        fields = string.concat(fields, _field("blob", 2, 0, 32, "raw"));
        fields = string.concat(fields, _entry("balances[{}]", BALANCES_SLOT, "address", "0", 32, "uint"));
        fields = string.concat(fields, _entry("deposits[{}].amount", DEPOSITS_SLOT, "address", "0", 32, "uint"));
        fields = string.concat(fields, _entry("deposits[{}].since", DEPOSITS_SLOT, "address", "1", 8, "uint"));
        fields = string.concat(fields, _entry("history[{}]", HISTORY_SLOT, "uint", "0", 32, "uint"));
        fields = string.concat(fields, _entry("marks[{}][{}]", MARKS_SLOT, "address,uint", "0,0", 32, "uint"));
        fields = string.concat(fields, _element("positions[{}].owner", POSITIONS_SLOT, 64, 0, 0, 20, "address"));
        fields = string.concat(fields, _element("positions[{}].since", POSITIONS_SLOT, 64, 1, 0, 8, "uint"));
        fields = string.concat(fields, _element("amounts[{}]", AMOUNTS_SLOT, 16, 0, 0, 16, "uint"));
    }

    function _listing() private view returns (string memory) {
        return string.concat(_proxies(), _views(), _fields());
    }

    function _read(
        string memory prefix,
        address[] memory extraKnown
    ) private returns (DeploymentSnapLib.Reading[] memory) {
        return SnapHarness(harness).read(_listing(), prefix, extraKnown);
    }

    function _none() private pure returns (address[] memory) {
        return new address[](0);
    }

    // ── finding a reading ─────────────────────────────────────────────────────────────────────────

    /// The one reading of `contractKey` labelled `label`.
    function _reading(
        DeploymentSnapLib.Reading[] memory readings,
        string memory contractKey,
        string memory label
    ) private pure returns (DeploymentSnapLib.Reading memory reading) {
        uint256 found;
        for (uint256 i = 0; i < readings.length; ++i) {
            if (_same(readings[i].contractKey, contractKey) && _same(readings[i].label, label)) {
                reading = readings[i];
                ++found;
            }
        }
        require(found == 1, string.concat(contractKey, " ", label, ": ", vm.toString(found), " readings"));
    }

    /// The value of the one reading of `contractKey` labelled `label`.
    function _value(
        DeploymentSnapLib.Reading[] memory readings,
        string memory contractKey,
        string memory label
    ) private pure returns (string memory) {
        return _reading(readings, contractKey, label).value;
    }

    function _labelsStartingWith(
        DeploymentSnapLib.Reading[] memory readings,
        string memory contractKey,
        string memory start
    ) private pure returns (uint256 found) {
        for (uint256 i = 0; i < readings.length; ++i) {
            bytes memory label = bytes(readings[i].label);
            if (!_same(readings[i].contractKey, contractKey) || label.length < bytes(start).length) {
                continue;
            }
            bytes memory head = new bytes(bytes(start).length);
            for (uint256 j = 0; j < head.length; ++j) {
                head[j] = label[j];
            }
            if (_same(string(head), start)) {
                ++found;
            }
        }
    }

    function _same(string memory a, string memory b) private pure returns (bool) {
        return keccak256(bytes(a)) == keccak256(bytes(b));
    }

    // ── the proxies read ──────────────────────────────────────────────────────────────────────────

    function test_readsEveryProxyUnderThePrefixAndNoOther() public {
        // The prefix picks the proxies by their key: both GOLD proxies are read, and SILVER's is not.
        DeploymentSnapLib.Reading[] memory readings = _read("GOLD::", _none());

        assertGt(_labelsStartingWith(readings, "GOLD::pool", ""), 0);
        assertGt(_labelsStartingWith(readings, "GOLD::paused", ""), 0);
        assertEq(_labelsStartingWith(readings, "SILVER::pool", ""), 0);
        for (uint256 i = 0; i < readings.length; ++i) {
            assertTrue(_same(readings[i].contractKey, "GOLD::pool") || _same(readings[i].contractKey, "GOLD::paused"));
        }
    }

    function test_aPrefixNoProxyHasStopsTheRead() public {
        // A prefix no key starts with reads nothing: a snap of nothing is refused, not written empty.
        string memory listing = _listing();
        address[] memory extraKnown = _none();
        vm.expectRevert(abi.encodeWithSelector(DeploymentSnapLib.NoProxyUnderThePrefix.selector, "BRONZE::"));
        SnapHarness(harness).read(listing, "BRONZE::", extraKnown);
    }

    function test_readsTheAccountFactsAndTheImplementation() public {
        // Each proxy's ETH balance, nonce and code hash, and the implementation its ERC-1967 slot holds, by type.
        vm.deal(pool, 7 ether);
        vm.setNonce(pool, 3);

        DeploymentSnapLib.Reading[] memory readings = _read("GOLD::", _none());

        assertEq(_value(readings, "GOLD::pool", "account balance"), "7000000000000000000");
        assertEq(_value(readings, "GOLD::pool", "account nonce"), "3");
        assertEq(_value(readings, "GOLD::pool", "account code hash"), vm.toString(pool.codehash));
        assertEq(
            _value(readings, "GOLD::pool", "ERC-1967 implementation"),
            string.concat(vm.toString(target), " (SnapTarget)")
        );
    }

    function test_eachReadingSaysWhetherItIsAViewsAnswer() public {
        // A view's answer is marked, with no argument and at a known address. An account fact, the implementation, a
        // value at a fixed slot and a mapping's entry are not.
        DeploymentSnapLib.Reading[] memory readings = _read("GOLD::", _none());
        string memory atThePool = vm.toString(pool);

        assertTrue(_reading(readings, "GOLD::pool", "count()").isView, "a view");
        assertTrue(
            _reading(readings, "GOLD::pool", string.concat("balanceOf(", atThePool, ")")).isView,
            "at an address"
        );
        assertFalse(_reading(readings, "GOLD::pool", "account balance").isView, "an account fact");
        assertFalse(_reading(readings, "GOLD::pool", "ERC-1967 implementation").isView, "the implementation");
        assertFalse(_reading(readings, "GOLD::pool", "count").isView, "a value at a fixed slot");
        assertFalse(_reading(readings, "GOLD::pool", string.concat("balances[", atThePool, "]")).isView, "an entry");
    }

    // ── views ─────────────────────────────────────────────────────────────────────────────────────

    function test_readsEachViewDecodedByItsKind() public {
        // Each output decoded by its kind; strings quoted, their quotes and control characters escaped; several
        // outputs in brackets.
        DeploymentSnapLib.Reading[] memory readings = _read("GOLD::", _none());

        assertEq(_value(readings, "GOLD::pool", "count()"), "42");
        assertEq(_value(readings, "GOLD::pool", "token()"), vm.toString(address(0xA11CE)));
        assertEq(_value(readings, "GOLD::pool", "open()"), "true");
        assertEq(_value(readings, "GOLD::pool", "name()"), '"Gold \\"anchor\\"\\n"');
        assertEq(_value(readings, "GOLD::pool", "tag()"), "0x12345678");
        assertEq(_value(readings, "GOLD::pool", "drift()"), "-7");
        assertEq(_value(readings, "GOLD::pool", "pair()"), string.concat("(5, ", vm.toString(address(0xB0B)), ")"));
        assertEq(_value(readings, "GOLD::pool", "both()"), '("a\\tb", 0xbeef)');
        assertEq(_value(readings, "GOLD::pool", "nothing()"), "()");
    }

    function test_aRevertIsTheAnswer() public {
        // A view that reverts is read as its revert data: it is the contract's answer at that block.
        DeploymentSnapLib.Reading[] memory readings = _read("GOLD::", _none());

        assertEq(
            _value(readings, "GOLD::pool", "fails()"),
            string.concat("reverted ", vm.toString(abi.encodeWithSelector(SnapTarget.Refused.selector, 9)))
        );
    }

    function test_rawOutputsAndShortAnswersAreHex() public {
        // An output that is not elementary is read as the answer's bytes; so is an answer shorter than its outputs,
        // marked as such.
        uint256[] memory values = new uint256[](2);
        values[0] = 1;
        values[1] = 2;

        DeploymentSnapLib.Reading[] memory readings = _read("GOLD::", _none());

        assertEq(_value(readings, "GOLD::pool", "list()"), vm.toString(abi.encode(values)));
        assertEq(_value(readings, "GOLD::pool", "short()"), "0x11223344 (not its declared outputs)");
    }

    function test_readsEachAddressViewAtEveryKnownAddress() public {
        // The known addresses are the proxies under the prefix, then each extra one not among them: none, one, two,
        // and one that is a proxy, read once; then the two addresses the views with no argument return.
        address[] memory one = new address[](1);
        one[0] = alice;
        address[] memory two = new address[](2);
        two[0] = alice;
        two[1] = bob;
        address[] memory aProxy = new address[](2);
        aProxy[0] = alice;
        aProxy[1] = pool;

        assertEq(_labelsStartingWith(_read("GOLD::", _none()), "GOLD::pool", "balanceOf("), 4);
        assertEq(_labelsStartingWith(_read("GOLD::", one), "GOLD::pool", "balanceOf("), 5);
        assertEq(_labelsStartingWith(_read("GOLD::", aProxy), "GOLD::pool", "balanceOf("), 5);

        DeploymentSnapLib.Reading[] memory readings = _read("GOLD::", two);
        assertEq(_labelsStartingWith(readings, "GOLD::pool", "balanceOf("), 6);
        address[6] memory known = [pool, paused, alice, bob, address(0xA11CE), address(0xB0B)];
        for (uint256 i = 0; i < known.length; ++i) {
            string memory label = string.concat("balanceOf(", vm.toString(known[i]), ")");
            assertEq(_value(readings, "GOLD::pool", label), vm.toString(uint256(uint160(known[i])) % 1000));
        }
    }

    function test_readsAddressViewsAtEachAddressANoArgumentViewReturns() public {
        // The views with no argument add each address they return to the known ones: none, the one token() returns,
        // and with pair() a second among its outputs; an address already known is read once.
        string memory balanceOf = _view("balanceOf(address)", SnapTarget.balanceOf.selector, "address", "uint");
        string memory token = _view("token()", SnapTarget.token.selector, "none", "address");
        string memory both = string.concat(balanceOf, _viewsReturningAddresses());
        string[3] memory views = [balanceOf, string.concat(balanceOf, token), both];
        uint256[3] memory known = [uint256(2), 3, 4];
        for (uint256 i = 0; i < views.length; ++i) {
            string memory listing = string.concat(_proxies(), views[i]);
            DeploymentSnapLib.Reading[] memory readings = SnapHarness(harness).read(listing, "GOLD::", _none());
            assertEq(_labelsStartingWith(readings, "GOLD::pool", "balanceOf("), known[i]);
        }
        address[] memory already = new address[](1);
        already[0] = address(0xA11CE);
        DeploymentSnapLib.Reading[] memory once = SnapHarness(harness).read(
            string.concat(_proxies(), both),
            "GOLD::",
            already
        );
        assertEq(_labelsStartingWith(once, "GOLD::pool", "balanceOf("), 4);
        string memory atBob = string.concat("balanceOf(", vm.toString(address(0xB0B)), ")");
        assertEq(_value(once, "GOLD::pool", atBob), vm.toString(uint256(0xB0B) % 1000));
    }

    // ── storage ───────────────────────────────────────────────────────────────────────────────────

    function test_readsStorageFieldsAtTheirOffsets() public {
        // Values packed into a slot are read at their offsets and sizes: a signed one sign-extended, fixed bytes as
        // their bytes, a raw one as the slot's word.
        uint256 first = 0x0102 | (1 << 64) | (uint256(uint160(address(0xA11CE))) << 72);
        uint256 second = uint256(uint128(int128(-5))) | (uint256(0xdeadbeef) << 128);
        bytes32 blob = keccak256("blob");
        vm.store(pool, bytes32(uint256(0)), bytes32(first));
        vm.store(pool, bytes32(uint256(1)), bytes32(second));
        vm.store(pool, bytes32(uint256(2)), blob);

        DeploymentSnapLib.Reading[] memory readings = _read("GOLD::", _none());

        assertEq(_value(readings, "GOLD::pool", "count"), "258");
        assertEq(_value(readings, "GOLD::pool", "open"), "true");
        assertEq(_value(readings, "GOLD::pool", "token"), vm.toString(address(0xA11CE)));
        assertEq(_value(readings, "GOLD::pool", "drift"), "-5");
        assertEq(_value(readings, "GOLD::pool", "tag"), "0xdeadbeef");
        assertEq(_value(readings, "GOLD::pool", "blob"), vm.toString(blob));
    }

    function test_readsMappingEntriesAtEveryKnownAddress() public {
        // An address-keyed mapping is read at each known address, its entry's slot the hash of the key and the
        // mapping's slot, a struct value by member counted from it.
        address[] memory one = new address[](1);
        one[0] = alice;
        uint256 aliceBalance = uint256(keccak256(abi.encode(alice, BALANCES_SLOT)));
        uint256 aliceDeposit = uint256(keccak256(abi.encode(alice, DEPOSITS_SLOT)));
        vm.store(pool, bytes32(aliceBalance), bytes32(uint256(11)));
        vm.store(pool, bytes32(aliceDeposit), bytes32(uint256(12)));
        vm.store(pool, bytes32(aliceDeposit + 1), bytes32(uint256(13)));

        DeploymentSnapLib.Reading[] memory readings = _read("GOLD::", one);

        string memory key = vm.toString(alice);
        assertEq(_value(readings, "GOLD::pool", string.concat("balances[", key, "]")), "11");
        assertEq(_value(readings, "GOLD::pool", string.concat("deposits[", key, "].amount")), "12");
        assertEq(_value(readings, "GOLD::pool", string.concat("deposits[", key, "].since")), "13");
        assertEq(_value(readings, "GOLD::pool", string.concat("balances[", vm.toString(pool), "]")), "0");
        // at the two proxies, alice, and the two addresses the views return
        assertEq(_labelsStartingWith(readings, "GOLD::pool", "balances["), 5);
    }

    function test_aWrittenSlotNoLayoutNamesIsReadByItsSlot() public {
        // A slot the execution wrote that no field or entry of the layout names is read as its word, labelled by it.
        bytes32 unnamed = bytes32(uint256(99));
        bytes32 word = bytes32(uint256(0xbeef));
        vm.store(pool, unnamed, word);
        DeploymentSnapLib.Slot[] memory written = new DeploymentSnapLib.Slot[](1);
        written[0] = DeploymentSnapLib.Slot(pool, unnamed);

        DeploymentSnapLib.Reading[] memory readings = SnapHarness(harness).readWritten(
            _listing(),
            "GOLD::",
            _none(),
            written
        );

        assertEq(_value(readings, "GOLD::pool", string.concat("slot ", vm.toString(unnamed))), vm.toString(word));
    }

    function test_aWrittenSlotAViewReadsAloneIsLabelledByTheView() public {
        // A written slot no layout names, that a view reads with no other slot of the proxy but its implementation
        // slot, is labelled by that view and read as its word: at a known address (a holder's role slot, in Solady's
        // form) and with no argument.
        bytes32 aliceRoles = keccak256(abi.encodePacked(alice, uint96(ROLE_SLOT_SEED)));
        bytes32 storedSlot = bytes32(uint256(5));
        vm.store(pool, aliceRoles, bytes32(uint256(3)));
        vm.store(pool, storedSlot, bytes32(uint256(4)));
        address[] memory one = new address[](1);
        one[0] = alice;
        DeploymentSnapLib.Slot[] memory written = new DeploymentSnapLib.Slot[](2);
        written[0] = DeploymentSnapLib.Slot(pool, aliceRoles);
        written[1] = DeploymentSnapLib.Slot(pool, storedSlot);

        DeploymentSnapLib.Reading[] memory readings = SnapHarness(harness).readWritten(
            _listing(),
            "GOLD::",
            one,
            written
        );

        string memory aliceLabel = string.concat("slot of rolesOf(", vm.toString(alice), ")");
        assertEq(_value(readings, "GOLD::pool", aliceLabel), vm.toString(bytes32(uint256(3))));
        assertEq(_value(readings, "GOLD::pool", "slot of stored()"), vm.toString(bytes32(uint256(4))));
        assertEq(_labelsStartingWith(readings, "GOLD::pool", "slot 0x"), 0);
    }

    function test_aWrittenSlotAViewReadsWithAnotherKeepsItsSlotLabel() public {
        // A written slot that a view reads only with another slot of the proxy is not labelled by it: total() reads
        // slots 3 and 4, so each keeps its own label.
        bytes32 three = bytes32(uint256(3));
        bytes32 four = bytes32(uint256(4));
        vm.store(pool, three, bytes32(uint256(0xbeef)));
        DeploymentSnapLib.Slot[] memory written = new DeploymentSnapLib.Slot[](2);
        written[0] = DeploymentSnapLib.Slot(pool, three);
        written[1] = DeploymentSnapLib.Slot(pool, four);

        DeploymentSnapLib.Reading[] memory readings = SnapHarness(harness).readWritten(
            _listing(),
            "GOLD::",
            _none(),
            written
        );

        assertEq(
            _value(readings, "GOLD::pool", string.concat("slot ", vm.toString(three))),
            vm.toString(bytes32(uint256(0xbeef)))
        );
        assertEq(_value(readings, "GOLD::pool", string.concat("slot ", vm.toString(four))), vm.toString(bytes32(0)));
        assertEq(_labelsStartingWith(readings, "GOLD::pool", "slot of "), 0);
    }

    function test_aWrittenElementIsReadByItsLabel() public {
        // A written slot of a dynamic array's element is read by the element's label, its index in place of `{}`, by
        // its kind: element 1's second slot holds positions[1].since. The array's length is 0, shorter than the index:
        // the element is read all the same.
        uint256 elements = uint256(keccak256(abi.encode(POSITIONS_SLOT)));
        bytes32 secondSlotOfElementOne = bytes32(elements + 1 * 2 + 1);
        vm.store(pool, secondSlotOfElementOne, bytes32(uint256(77)));
        DeploymentSnapLib.Slot[] memory written = new DeploymentSnapLib.Slot[](1);
        written[0] = DeploymentSnapLib.Slot(pool, secondSlotOfElementOne);

        DeploymentSnapLib.Reading[] memory readings = SnapHarness(harness).readWritten(
            _listing(),
            "GOLD::",
            _none(),
            written
        );

        assertEq(_value(readings, "GOLD::pool", "positions[1].since"), "77");
        assertEq(_labelsStartingWith(readings, "GOLD::pool", "positions["), 1, "only the values in the slot written");
        assertEq(_labelsStartingWith(readings, "GOLD::pool", "slot "), 0);
    }

    function test_aWrittenElementSlotIsReadByEachValueInIt() public {
        // A written slot that holds two elements of an array of uint128, packed two to a slot, gives a reading for
        // each: the elements' second slot holds amounts[2] in its low bytes and amounts[3] in its high bytes.
        bytes32 secondSlot = bytes32(uint256(keccak256(abi.encode(AMOUNTS_SLOT))) + 1);
        vm.store(pool, secondSlot, bytes32((uint256(9) << 128) | 8));
        DeploymentSnapLib.Slot[] memory written = new DeploymentSnapLib.Slot[](1);
        written[0] = DeploymentSnapLib.Slot(pool, secondSlot);

        DeploymentSnapLib.Reading[] memory readings = SnapHarness(harness).readWritten(
            _listing(),
            "GOLD::",
            _none(),
            written
        );

        assertEq(_value(readings, "GOLD::pool", "amounts[2]"), "8");
        assertEq(_value(readings, "GOLD::pool", "amounts[3]"), "9");
        assertEq(_labelsStartingWith(readings, "GOLD::pool", "amounts["), 2);
        assertEq(_labelsStartingWith(readings, "GOLD::pool", "slot "), 0);
    }

    function test_aWrittenSlotALayoutNamesIsNotReadAgain() public {
        // A written slot that a field names, that an entry names at a known address, or that is the implementation
        // slot, is read by its name only.
        address[] memory one = new address[](1);
        one[0] = alice;
        DeploymentSnapLib.Slot[] memory written = new DeploymentSnapLib.Slot[](3);
        written[0] = DeploymentSnapLib.Slot(pool, bytes32(uint256(0)));
        written[1] = DeploymentSnapLib.Slot(pool, keccak256(abi.encode(alice, BALANCES_SLOT)));
        written[2] = DeploymentSnapLib.Slot(pool, ERC1967Utils.IMPLEMENTATION_SLOT);

        DeploymentSnapLib.Reading[] memory readings = SnapHarness(harness).readWritten(
            _listing(),
            "GOLD::",
            one,
            written
        );

        assertEq(_labelsStartingWith(readings, "GOLD::pool", "slot "), 0);
    }

    function test_fieldValue_isTheFieldsReading() public {
        // One field of a type's layout, read at a proxy on the active fork, is written as a reading writes it: at its
        // offset and size, by its kind, whichever of the type's fields it is.
        uint256 first = 0x0102 | (1 << 64) | (uint256(uint160(address(0xA11CE))) << 72);
        vm.store(pool, bytes32(uint256(0)), bytes32(first));
        vm.store(pool, bytes32(uint256(1)), bytes32(uint256(uint128(int128(-5)))));
        string memory listing = _listing();

        assertEq(SnapHarness(harness).fieldValue(listing, pool, "SnapTarget", "count"), "258");
        assertEq(SnapHarness(harness).fieldValue(listing, pool, "SnapTarget", "token"), vm.toString(address(0xA11CE)));
        assertEq(SnapHarness(harness).fieldValue(listing, pool, "SnapTarget", "drift"), "-5");
    }

    function test_fieldValue_refusesAFieldTheListingLacks() public {
        // A field the listing does not define for the type is refused, naming the type and the label: a label no field
        // has, a label another type's field has, and any label of a listing with no fields.
        string memory listing = _listing();
        string memory noFields = _proxies();

        vm.expectRevert(abi.encodeWithSelector(DeploymentSnapLib.FieldNotListed.selector, "SnapTarget", "missing"));
        SnapHarness(harness).fieldValue(listing, pool, "SnapTarget", "missing");
        vm.expectRevert(abi.encodeWithSelector(DeploymentSnapLib.FieldNotListed.selector, "OtherType", "count"));
        SnapHarness(harness).fieldValue(listing, pool, "OtherType", "count");
        vm.expectRevert(abi.encodeWithSelector(DeploymentSnapLib.FieldNotListed.selector, "SnapTarget", "count"));
        SnapHarness(harness).fieldValue(noFields, pool, "SnapTarget", "count");
    }

    function test_readsEntriesOfAnAddressKeyedMappingOnly() public {
        // A mapping keyed by anything but an address, and a mapping through two keys, have no known keys to read at.
        DeploymentSnapLib.Reading[] memory readings = _read("GOLD::", _none());

        assertGt(_labelsStartingWith(readings, "GOLD::pool", "balances["), 0);
        assertEq(_labelsStartingWith(readings, "GOLD::pool", "history["), 0);
        assertEq(_labelsStartingWith(readings, "GOLD::pool", "marks["), 0);
    }

    // ── what stops a read ─────────────────────────────────────────────────────────────────────────

    function test_anImplementationNoStateFileNamesStopsTheRead() public {
        address stray = address(new SnapTarget());
        vm.store(pool, ERC1967Utils.IMPLEMENTATION_SLOT, bytes32(uint256(uint160(stray))));
        string memory listing = _listing();
        address[] memory extraKnown = _none();

        vm.expectRevert(
            abi.encodeWithSelector(DeploymentSnapLib.ImplementationInNoStateFile.selector, "GOLD::pool", stray)
        );
        SnapHarness(harness).read(listing, "GOLD::", extraKnown);
    }

    function test_aTypeTheBuildLacksIsReadForItsAccountFactsAndImplementationOnly() public {
        // A type the build lacks (a pauser no longer in the source) has no view and no layout in the listing: its
        // proxy is read for its account facts and the implementation its slot holds, and nothing more.
        string memory listing = string.concat(_proxies(), "absent\tSnapTarget\n");

        DeploymentSnapLib.Reading[] memory readings = SnapHarness(harness).read(listing, "GOLD::pool", _none());

        assertEq(readings.length, 4, "the account facts and the implementation");
        assertEq(
            _value(readings, "GOLD::pool", "ERC-1967 implementation"),
            string.concat(vm.toString(target), " (SnapTarget)")
        );
    }

    function test_aListingLineNotUnderstoodStopsTheRead() public {
        // A line of a kind the listing does not have, or with fields missing or extra: a storage line in the form
        // before entries had their own.
        string memory older = string.concat("storage\tSnapTarget\tcount\t-\t", vm.toString(bytes32(0)), "\t0\t8\tuint");
        string[3] memory lines = ["slot\tSnapTarget\tcount", "view\tSnapTarget\tcount()", older];
        for (uint256 i = 0; i < lines.length; ++i) {
            string memory listing = string.concat(_proxies(), lines[i], "\n");
            address[] memory extraKnown = _none();

            vm.expectRevert(abi.encodeWithSelector(DeploymentSnapLib.ListingLineNotRead.selector, lines[i]));
            SnapHarness(harness).read(listing, "GOLD::", extraKnown);
        }
    }

    function test_aReadingIsWrittenAsOneTabSeparatedLine() public pure {
        assertEq(
            DeploymentSnapLib.line(DeploymentSnapLib.Reading("GOLD::pool", "count()", "42", true)),
            "GOLD::pool\tcount()\t42"
        );
    }
}
