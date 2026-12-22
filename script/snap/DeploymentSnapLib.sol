// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {Vm} from "forge-std/Vm.sol";
import {DynamicBufferLib} from "@solady/utils/DynamicBufferLib.sol";
import {ERC1967Utils} from "@openzeppelin/contracts/proxy/ERC1967/ERC1967Utils.sol";

/// @title DeploymentSnapLib
/// @notice The readings of a deployment's contracts at the block the active fork is on: for a person to read, and for
/// a check to compare. bin/snap writes the listing it reads, and says what the listing's lines are.
/// @dev Each proxy of the listing whose key starts with the prefix is read. Its implementation is the one its ERC-1967
/// slot holds, named by the listing's `implementation` lines, which come from the state files. A proxy's readings, each
/// a contract key, a label, a value, and whether the value is a view's answer:
/// - `account balance`, `account nonce` and `account code hash`: the proxy's own;
/// - `ERC-1967 implementation`: the address its slot holds, and that implementation's type;
/// - each view of the type, labelled by its signature. A view that takes an address is read at each known address:
///   the proxies read, then each extra one not among them, then each address a view with no argument returns.
/// - each storage value of the type at a fixed slot, labelled by its field, and each value of a mapping keyed by an
///   address, at each known address.
/// - each slot a check gives as written that no field or entry names: by the values of an array's element it holds,
///   or as its word, labelled by the view that reads it alone (`slot of <view>`) or by itself (`slot <slot>`).
/// A type the build lacks (a pauser no longer in the source) has no view and no layout in the listing: its proxy is
/// read for its account facts and its implementation only.
/// A value is decoded by its kind: an address checksummed, a bool, a number in decimal, fixed bytes in hex, a string
/// quoted with its quotes and control characters escaped, several outputs in brackets. A raw value is its bytes in hex,
/// and so is an answer too short for its outputs, marked. A view that reverts is read as `reverted` and its revert
/// data: that is the contract's answer at the block.
/// The read is three steps: the targets, the addresses their views return, the readings. A check calls them in turn at
/// each point it compares. `read` makes all three at the fork's block.
library DeploymentSnapLib {
    using DynamicBufferLib for DynamicBufferLib.DynamicBuffer;

    Vm private constant vm = Vm(address(uint160(uint256(keccak256("hevm cheat code")))));

    /// The gas each view is called with: a block's worth.
    uint256 internal constant VIEW_GAS = 30_000_000;

    string private constant NOT_ITS_OUTPUTS = " (not its declared outputs)";

    /// The elements a dynamic array is taken to hold at most: a slot within that many elements past the hash of the
    /// array's slot is read as an element. Another hashed slot falls there with a chance of 2^-192 for each slot an
    /// element takes: solc's layout takes no two hashed slots to meet on the same ground.
    uint256 private constant ELEMENTS_BOUND = 1 << 64;

    struct Reading {
        string contractKey;
        string label;
        string value;
        /// a view's answer, which reads the block's time and other contracts as well as the proxy's storage
        bool isView;
    }

    struct Proxy {
        string key;
        address proxy;
    }

    struct Implementation {
        address implementation;
        string contractType;
    }

    struct View {
        string contractType;
        string signature;
        bytes4 selector;
        bool takesAddress;
        /// the kinds, comma-separated; `raw` or `-`
        string outputs;
    }

    /// A value at a fixed slot.
    struct Field {
        string contractType;
        string label;
        uint256 slot;
        uint256 offset;
        uint256 size;
        string kind;
    }

    /// A value through one or more mappings: the first mapping's slot, each key's kind, and for each mapping the slot
    /// counted from its entry, of the next mapping or, for the last, of the value. The label has a `{}` for each key.
    struct Entry {
        string contractType;
        string label;
        uint256 mappingSlot;
        string[] keyKinds;
        uint256[] slots;
        uint256 offset;
        uint256 size;
        string kind;
    }

    /// A value in an element of a dynamic array: the array's slot, the bytes an element takes, and the value's slot
    /// counted from the element's first slot. The label has a `{}` for the index.
    struct Element {
        string contractType;
        string label;
        uint256 arraySlot;
        uint256 elementBytes;
        uint256 slot;
        uint256 offset;
        uint256 size;
        string kind;
    }

    struct Listing {
        Proxy[] proxies;
        Implementation[] implementations;
        string[] absent;
        View[] views;
        Field[] fields;
        Entry[] entries;
        Element[] elements;
    }

    /// The readings made so far, in an array grown as they are added.
    struct Readings {
        Reading[] items;
        uint256 length;
    }

    /// A storage slot of an account.
    struct Slot {
        address account;
        bytes32 slot;
    }

    /// A proxy being read: the implementation its slot holds, and that implementation's type.
    struct Target {
        Proxy proxy;
        address implementation;
        string contractType;
    }

    error NoProxyUnderThePrefix(string prefix);
    error ImplementationInNoStateFile(string contractKey, address implementation);
    error ListingLineNotRead(string line);
    error FieldNotListed(string contractType, string label);

    // ── the listing ───────────────────────────────────────────────────────────────────────────────

    /// The listing's lines, by kind. A line of another kind, or with fields missing, stops it.
    function parse(string memory listing) internal pure returns (Listing memory parsed) {
        string[] memory lines = vm.split(listing, "\n");
        parsed.proxies = new Proxy[](lines.length);
        parsed.implementations = new Implementation[](lines.length);
        parsed.absent = new string[](lines.length);
        parsed.views = new View[](lines.length);
        parsed.fields = new Field[](lines.length);
        parsed.entries = new Entry[](lines.length);
        parsed.elements = new Element[](lines.length);
        uint256[7] memory counts;
        for (uint256 i = 0; i < lines.length; ++i) {
            if (bytes(lines[i]).length == 0) {
                continue;
            }
            string[] memory parts = vm.split(lines[i], "\t");
            bytes32 kind = keccak256(bytes(parts[0]));
            if (kind == keccak256("proxy") && parts.length == 3) {
                parsed.proxies[counts[0]++] = Proxy(parts[1], vm.parseAddress(parts[2]));
            } else if (kind == keccak256("implementation") && parts.length == 3) {
                parsed.implementations[counts[1]++] = Implementation(vm.parseAddress(parts[1]), parts[2]);
            } else if (kind == keccak256("absent") && parts.length == 2) {
                parsed.absent[counts[2]++] = parts[1];
            } else if (kind == keccak256("view") && parts.length == 6) {
                bytes4 selector = bytes4(vm.parseBytes(parts[3]));
                parsed.views[counts[3]++] = View(parts[1], parts[2], selector, same(parts[4], "address"), parts[5]);
            } else if (kind == keccak256("storage") && parts.length == 7) {
                parsed.fields[counts[4]++] = _field(parts);
            } else if (kind == keccak256("entry") && parts.length == 9) {
                parsed.entries[counts[5]++] = _entry(parts);
            } else if (kind == keccak256("element") && parts.length == 9) {
                parsed.elements[counts[6]++] = _element(parts);
            } else {
                revert ListingLineNotRead(lines[i]);
            }
        }
        _shorten(parsed, counts);
    }

    /// Each of the listing's arrays cut to the lines it has. Split from `parse`, which is otherwise too deep for the
    /// stack.
    function _shorten(Listing memory parsed, uint256[7] memory counts) private pure {
        Proxy[] memory proxies = parsed.proxies;
        Implementation[] memory implementations = parsed.implementations;
        string[] memory absent = parsed.absent;
        View[] memory views = parsed.views;
        Field[] memory fields = parsed.fields;
        Entry[] memory entries = parsed.entries;
        Element[] memory elements = parsed.elements;
        assembly ("memory-safe") {
            mstore(proxies, mload(counts))
            mstore(implementations, mload(add(counts, 0x20)))
            mstore(absent, mload(add(counts, 0x40)))
            mstore(views, mload(add(counts, 0x60)))
            mstore(fields, mload(add(counts, 0x80)))
            mstore(entries, mload(add(counts, 0xa0)))
            mstore(elements, mload(add(counts, 0xc0)))
        }
    }

    function _field(string[] memory parts) private pure returns (Field memory field) {
        field.contractType = parts[1];
        field.label = parts[2];
        field.slot = uint256(vm.parseBytes32(parts[3]));
        field.offset = vm.parseUint(parts[4]);
        field.size = vm.parseUint(parts[5]);
        field.kind = parts[6];
    }

    function _entry(string[] memory parts) private pure returns (Entry memory entry) {
        entry.contractType = parts[1];
        entry.label = parts[2];
        entry.mappingSlot = uint256(vm.parseBytes32(parts[3]));
        entry.keyKinds = vm.split(parts[4], ",");
        string[] memory slots = vm.split(parts[5], ",");
        entry.slots = new uint256[](slots.length);
        for (uint256 i = 0; i < slots.length; ++i) {
            entry.slots[i] = vm.parseUint(slots[i]);
        }
        entry.offset = vm.parseUint(parts[6]);
        entry.size = vm.parseUint(parts[7]);
        entry.kind = parts[8];
    }

    function _element(string[] memory parts) private pure returns (Element memory element) {
        element.contractType = parts[1];
        element.label = parts[2];
        element.arraySlot = uint256(vm.parseBytes32(parts[3]));
        element.elementBytes = vm.parseUint(parts[4]);
        element.slot = vm.parseUint(parts[5]);
        element.offset = vm.parseUint(parts[6]);
        element.size = vm.parseUint(parts[7]);
        element.kind = parts[8];
    }

    // ── the read ──────────────────────────────────────────────────────────────────────────────────

    /// The readings of every proxy under `prefix`.
    function read(
        string memory listing,
        string memory prefix,
        address[] memory extraKnown
    ) internal returns (Reading[] memory) {
        return read(listing, prefix, extraKnown, new Slot[](0));
    }

    /// The readings of every proxy under `prefix`, storage included, and each slot of `written` on one of them that no
    /// layout names.
    function read(
        string memory listing,
        string memory prefix,
        address[] memory extraKnown,
        Slot[] memory written
    ) internal returns (Reading[] memory) {
        Listing memory parsed = parse(listing);
        Target[] memory found = targets(parsed, prefix);
        address[] memory known = union(proxiesOf(found), extraKnown);
        known = union(known, returnedAddresses(parsed, found));
        string[][] memory layouts = new string[][](found.length);
        for (uint256 i = 0; i < found.length; ++i) {
            layouts[i] = new string[](1);
            layouts[i][0] = found[i].contractType;
        }
        return readings(parsed, found, known, layouts, written);
    }

    /// Every proxy under `prefix`, in the listing's order, with the implementation its slot holds.
    function targets(Listing memory parsed, string memory prefix) internal view returns (Target[] memory found) {
        found = _targets(parsed, prefix, false);
        if (found.length == 0) {
            revert NoProxyUnderThePrefix(prefix);
        }
    }

    /// Every proxy under `prefix` that holds code at the point read, in the listing's order, with the implementation its
    /// slot holds: at a point before a deploy created a proxy, the proxy is not there to read. None is an answer.
    function targetsPresent(Listing memory parsed, string memory prefix) internal view returns (Target[] memory found) {
        return _targets(parsed, prefix, true);
    }

    /// Every proxy under `prefix`, in the listing's order, with the implementation its slot holds; one that holds no
    /// code at the point read is left out where `presentOnly`.
    function _targets(
        Listing memory parsed,
        string memory prefix,
        bool presentOnly
    ) private view returns (Target[] memory found) {
        found = new Target[](parsed.proxies.length);
        uint256 count;
        for (uint256 i = 0; i < parsed.proxies.length; ++i) {
            Proxy memory proxy = parsed.proxies[i];
            if (!startsWith(proxy.key, prefix)) {
                continue;
            }
            if (presentOnly && proxy.proxy.code.length == 0) {
                continue;
            }
            address implementation = address(uint160(uint256(vm.load(proxy.proxy, ERC1967Utils.IMPLEMENTATION_SLOT))));
            found[count++] = Target(proxy, implementation, _typeOf(parsed, proxy.key, implementation));
        }
        assembly ("memory-safe") {
            mstore(found, count)
        }
    }

    /// Every distinct address other than zero that a view with no argument of the targets returns, at an output
    /// declared an address.
    function returnedAddresses(
        Listing memory parsed,
        Target[] memory found
    ) internal view returns (address[] memory addresses) {
        addresses = new address[](parsed.views.length * 4);
        uint256 count;
        for (uint256 i = 0; i < found.length; ++i) {
            for (uint256 j = 0; j < parsed.views.length; ++j) {
                View memory view_ = parsed.views[j];
                if (view_.takesAddress || !same(view_.contractType, found[i].contractType)) {
                    continue;
                }
                (addresses, count) = _addReturned(found[i].proxy.proxy, view_, addresses, count);
            }
        }
        assembly ("memory-safe") {
            mstore(addresses, count)
        }
    }

    /// The addresses one view returns, added to the first `count` of `addresses` when not among them; the array grown
    /// when full.
    function _addReturned(
        address target,
        View memory view_,
        address[] memory addresses,
        uint256 count
    ) private view returns (address[] memory, uint256) {
        if (same(view_.outputs, "raw") || same(view_.outputs, "-")) {
            return (addresses, count);
        }
        string[] memory kinds = vm.split(view_.outputs, ",");
        (bool answered, bytes memory answer) = target.staticcall{gas: VIEW_GAS}(abi.encodePacked(view_.selector));
        if (!answered || answer.length < 32 * kinds.length) {
            return (addresses, count);
        }
        for (uint256 k = 0; k < kinds.length; ++k) {
            uint256 word = _wordAt(answer, 32 * k);
            address returned = address(uint160(word));
            bool isAddress = same(kinds[k], "address") && word >> 160 == 0 && returned != address(0);
            if (isAddress && !_holds(addresses, count, returned)) {
                if (count == addresses.length) {
                    addresses = _grown(addresses);
                }
                addresses[count++] = returned;
            }
        }
        return (addresses, count);
    }

    /// The readings of the targets: their account facts and implementations, their views at the known addresses, and
    /// their storage by the layout of each type `layouts` names for them, at the same index. A check reads a proxy whose
    /// type changes between two points by both types' layouts at both. A label the layouts define alike is read once;
    /// one they define differently is read by each, its type after it in brackets. Each slot of `written` on a target
    /// that none of its layouts names at a known address, nor is its implementation slot, is read as `_writtenReadings`
    /// reads it.
    function readings(
        Listing memory parsed,
        Target[] memory found,
        address[] memory known,
        string[][] memory layouts,
        Slot[] memory written
    ) internal returns (Reading[] memory) {
        Readings memory read_ = Readings(new Reading[](64), 0);
        for (uint256 i = 0; i < found.length; ++i) {
            _accountReadings(found[i], read_);
        }
        for (uint256 i = 0; i < found.length; ++i) {
            for (uint256 j = 0; j < parsed.views.length; ++j) {
                if (same(parsed.views[j].contractType, found[i].contractType)) {
                    _readView(found[i].proxy, parsed.views[j], known, read_);
                }
            }
        }
        for (uint256 i = 0; i < found.length; ++i) {
            _storageReadings(parsed, found[i].proxy, layouts[i], known, read_);
            _writtenReadings(parsed, found[i], layouts[i], known, written, read_);
        }
        Reading[] memory items = read_.items;
        uint256 length = read_.length;
        assembly ("memory-safe") {
            mstore(items, length)
        }
        return items;
    }

    function _accountReadings(Target memory target, Readings memory read_) private view {
        Proxy memory proxy = target.proxy;
        _add(read_, proxy.key, "account balance", vm.toString(proxy.proxy.balance), false);
        _add(read_, proxy.key, "account nonce", vm.toString(vm.getNonce(proxy.proxy)), false);
        _add(read_, proxy.key, "account code hash", vm.toString(proxy.proxy.codehash), false);
        _add(read_, proxy.key, "ERC-1967 implementation", named(target.implementation, target.contractType), false);
    }

    /// The value of the field `label` of `contractType`'s layout at `proxy`, on the active fork, written as a reading
    /// writes it. A field the listing does not define for the type is refused, naming both.
    function fieldValue(
        Listing memory parsed,
        address proxy,
        string memory contractType,
        string memory label
    ) internal view returns (string memory) {
        for (uint256 i = 0; i < parsed.fields.length; ++i) {
            if (same(parsed.fields[i].contractType, contractType) && same(parsed.fields[i].label, label)) {
                return _fieldReading(proxy, parsed.fields[i]);
            }
        }
        revert FieldNotListed(contractType, label);
    }

    /// The value of `field` at `proxy`: its bytes in its slot's word, by its kind.
    function _fieldReading(address proxy, Field memory field) private view returns (string memory) {
        return valueAt(vm.load(proxy, bytes32(field.slot)), field.offset, field.size, field.kind);
    }

    /// The storage readings of `proxy` by the layout of each of `types`: each value at a fixed slot, and each value of a
    /// mapping keyed by an address, at each known address.
    function _storageReadings(
        Listing memory parsed,
        Proxy memory proxy,
        string[] memory types,
        address[] memory known,
        Readings memory read_
    ) private view {
        (uint256[][] memory fieldsOf, uint256[][] memory entriesOf) = _ofEachType(parsed, types);
        for (uint256 t = 0; t < types.length; ++t) {
            for (uint256 j = 0; j < fieldsOf[t].length; ++j) {
                Field memory field = parsed.fields[fieldsOf[t][j]];
                (bool readBefore, bool definedOtherwise) = _fieldElsewhere(parsed.fields, fieldsOf, field, t);
                if (readBefore && !definedOtherwise) {
                    continue;
                }
                string memory label = definedOtherwise ? string.concat(field.label, " (", types[t], ")") : field.label;
                string memory value = _fieldReading(proxy.proxy, field);
                _add(read_, proxy.key, label, value, false);
            }
            for (uint256 j = 0; j < entriesOf[t].length; ++j) {
                Entry memory entry = parsed.entries[entriesOf[t][j]];
                (bool readBefore, bool definedOtherwise) = _entryElsewhere(parsed.entries, entriesOf, entry, t);
                if (readBefore && !definedOtherwise) {
                    continue;
                }
                _readEntry(proxy, entry, definedOtherwise ? string.concat(" (", types[t], ")") : "", known, read_);
            }
        }
    }

    /// Each slot of `written` on the target that is not its implementation slot and that no field or entry of `types`'
    /// layouts names at a known address. One that holds values of an element of a dynamic array the layouts list is
    /// read as those values (`_readElement`). Any other is read as its word, labelled `slot of <view>` by the reading's
    /// label of the view of the target's type that reads it alone (`_soleReaders`), or else `slot <slot>`.
    function _writtenReadings(
        Listing memory parsed,
        Target memory target,
        string[] memory types,
        address[] memory known,
        Slot[] memory written,
        Readings memory read_
    ) private {
        Proxy memory proxy = target.proxy;
        bytes32[] memory unlabelled = new bytes32[](written.length);
        uint256 count;
        for (uint256 w = 0; w < written.length; ++w) {
            bytes32 slot = written[w].slot;
            if (written[w].account != proxy.proxy || slot == ERC1967Utils.IMPLEMENTATION_SLOT) {
                continue;
            }
            if (_named(parsed, types, known, uint256(slot))) {
                continue;
            }
            if (_elementReadings(parsed, proxy, types, uint256(slot), read_)) {
                continue;
            }
            unlabelled[count++] = slot;
        }
        if (count == 0) {
            return;
        }
        assembly ("memory-safe") {
            mstore(unlabelled, count)
        }
        string[] memory readers = _soleReaders(parsed, target, known, unlabelled);
        for (uint256 u = 0; u < count; ++u) {
            string memory label = bytes(readers[u]).length == 0
                ? string.concat("slot ", vm.toString(unlabelled[u]))
                : string.concat("slot of ", readers[u]);
            _add(read_, proxy.key, label, vm.toString(vm.load(proxy.proxy, unlabelled[u])), false);
        }
    }

    /// The readings of the values that elements of the dynamic arrays of `types`' layouts have in `slot`, each by
    /// `_readElement`; whether there is one. A label the layouts define alike is read once; one they define
    /// differently is read by each, its type after it in brackets.
    function _elementReadings(
        Listing memory parsed,
        Proxy memory proxy,
        string[] memory types,
        uint256 slot,
        Readings memory read_
    ) private view returns (bool readAny) {
        uint256[][] memory elementsOf = _elementsOfEachType(parsed, types);
        for (uint256 t = 0; t < types.length; ++t) {
            for (uint256 j = 0; j < elementsOf[t].length; ++j) {
                Element memory element = parsed.elements[elementsOf[t][j]];
                (bool readBefore, bool definedOtherwise) = _elementElsewhere(parsed.elements, elementsOf, element, t);
                if (readBefore && !definedOtherwise) {
                    continue;
                }
                string memory marker = definedOtherwise ? string.concat(" (", types[t], ")") : "";
                readAny = _readElement(proxy, element, slot, marker, read_) || readAny;
            }
        }
    }

    /// The readings of the values `element`'s line gives in `slot` (`_elementsAt`), labelled by the line's label with
    /// the element's index for its `{}`, then `marker`; whether there is one. The `k`th element in the slot has its
    /// value `k` elements' bytes past the line's offset: only an element under 32 bytes shares a slot.
    function _readElement(
        Proxy memory proxy,
        Element memory element,
        uint256 slot,
        string memory marker,
        Readings memory read_
    ) private view returns (bool) {
        (uint256 firstIndex, uint256 count) = _elementsAt(element, slot);
        bytes32 word = vm.load(proxy.proxy, bytes32(slot));
        for (uint256 k = 0; k < count; ++k) {
            string memory label = vm.replace(element.label, "{}", vm.toString(firstIndex + k));
            string memory value = valueAt(word, element.offset + k * element.elementBytes, element.size, element.kind);
            _add(read_, proxy.key, string.concat(label, marker), value, false);
        }
        return count != 0;
    }

    /// The index of the first element of `element`'s array whose value of the line is in `slot`, and how many are:
    /// none when the slot is not in one of the array's first `ELEMENTS_BOUND` elements. An element of 32 bytes or more
    /// starts a slot and takes whole slots, and the line's value is in the slot the line counts from the element's
    /// first. Smaller elements pack, as many to a slot as fit. Split from `_readElement`, which is otherwise too deep
    /// for the stack.
    function _elementsAt(
        Element memory element,
        uint256 slot
    ) private pure returns (uint256 firstIndex, uint256 count) {
        uint256 first = uint256(keccak256(abi.encode(element.arraySlot)));
        if (slot < first) {
            return (0, 0);
        }
        uint256 distance = slot - first;
        if (element.elementBytes >= 32) {
            uint256 slotsEach = (element.elementBytes + 31) / 32;
            if (distance / slotsEach >= ELEMENTS_BOUND || distance % slotsEach != element.slot) {
                return (0, 0);
            }
            return (distance / slotsEach, 1);
        }
        uint256 perSlot = 32 / element.elementBytes;
        if (distance >= ELEMENTS_BOUND / perSlot) {
            return (0, 0);
        }
        return (distance * perSlot, perSlot);
    }

    /// For each of `slots`, the reading's label of the first view of the target's type, in the listing's order, that
    /// answers having read the slot and no other of the proxy's but its implementation slot, however many times: with
    /// no argument, or at each known address in turn. "" for a slot no view reads alone.
    function _soleReaders(
        Listing memory parsed,
        Target memory target,
        address[] memory known,
        bytes32[] memory slots
    ) private returns (string[] memory readers) {
        readers = new string[](slots.length);
        for (uint256 j = 0; j < parsed.views.length; ++j) {
            View memory view_ = parsed.views[j];
            if (!same(view_.contractType, target.contractType)) {
                continue;
            }
            uint256 calls = view_.takesAddress ? known.length : 1;
            for (uint256 i = 0; i < calls; ++i) {
                bytes memory data = view_.takesAddress
                    ? abi.encodeWithSelector(view_.selector, known[i])
                    : abi.encodePacked(view_.selector);
                (bool alone, bytes32 slot) = _readAlone(target.proxy.proxy, data);
                for (uint256 u = 0; u < slots.length; ++u) {
                    if (alone && slots[u] == slot && bytes(readers[u]).length == 0) {
                        readers[u] = view_.takesAddress
                            ? string.concat(_nameOf(view_.signature), "(", vm.toString(known[i]), ")")
                            : view_.signature;
                    }
                }
            }
        }
    }

    /// Whether the view call `data` to `proxy` answers having read one slot of the proxy, its implementation slot
    /// aside, however many times; and that slot. Split from `_soleReaders`, which is otherwise too deep for the stack.
    function _readAlone(address proxy, bytes memory data) private returns (bool alone, bytes32 slot) {
        vm.startStateDiffRecording();
        (bool answered, ) = proxy.staticcall{gas: VIEW_GAS}(data);
        Vm.AccountAccess[] memory accesses = vm.stopAndReturnStateDiff();
        bool found;
        alone = answered;
        for (uint256 a = 0; a < accesses.length; ++a) {
            Vm.StorageAccess[] memory storageAccesses = accesses[a].storageAccesses;
            for (uint256 s = 0; s < storageAccesses.length; ++s) {
                Vm.StorageAccess memory access = storageAccesses[s];
                if (access.account != proxy || access.slot == ERC1967Utils.IMPLEMENTATION_SLOT) {
                    continue;
                }
                alone = alone && (!found || access.slot == slot);
                slot = access.slot;
                found = true;
            }
        }
        alone = alone && found;
    }

    /// Whether a field of `types`' layouts, or an entry of them at one of `known`, is at `slot`.
    function _named(
        Listing memory parsed,
        string[] memory types,
        address[] memory known,
        uint256 slot
    ) private pure returns (bool) {
        (uint256[][] memory fieldsOf, uint256[][] memory entriesOf) = _ofEachType(parsed, types);
        for (uint256 t = 0; t < fieldsOf.length; ++t) {
            for (uint256 j = 0; j < fieldsOf[t].length; ++j) {
                if (parsed.fields[fieldsOf[t][j]].slot == slot) {
                    return true;
                }
            }
        }
        for (uint256 t = 0; t < entriesOf.length; ++t) {
            for (uint256 j = 0; j < entriesOf[t].length; ++j) {
                Entry memory entry = parsed.entries[entriesOf[t][j]];
                for (uint256 k = 0; k < known.length; ++k) {
                    if (uint256(keccak256(abi.encode(known[k], entry.mappingSlot))) + entry.slots[0] == slot) {
                        return true;
                    }
                }
            }
        }
        return false;
    }

    /// For each of `types`, the indices of its fields among the listing's, and of its entries keyed by one address.
    function _ofEachType(
        Listing memory parsed,
        string[] memory types
    ) private pure returns (uint256[][] memory fieldsOf, uint256[][] memory entriesOf) {
        fieldsOf = new uint256[][](types.length);
        entriesOf = new uint256[][](types.length);
        for (uint256 t = 0; t < types.length; ++t) {
            uint256[] memory fields = new uint256[](parsed.fields.length);
            uint256 count;
            for (uint256 j = 0; j < parsed.fields.length; ++j) {
                if (same(parsed.fields[j].contractType, types[t])) {
                    fields[count++] = j;
                }
            }
            assembly ("memory-safe") {
                mstore(fields, count)
            }
            fieldsOf[t] = fields;
            uint256[] memory entries = new uint256[](parsed.entries.length);
            count = 0;
            for (uint256 j = 0; j < parsed.entries.length; ++j) {
                Entry memory entry = parsed.entries[j];
                bool byAddress = entry.keyKinds.length == 1 && same(entry.keyKinds[0], "address");
                if (byAddress && same(entry.contractType, types[t])) {
                    entries[count++] = j;
                }
            }
            assembly ("memory-safe") {
                mstore(entries, count)
            }
            entriesOf[t] = entries;
        }
    }

    /// Whether a type before the `t`th defines `field`'s label as `field` does, so it was read already, and whether
    /// another of the types defines it otherwise.
    function _fieldElsewhere(
        Field[] memory fields,
        uint256[][] memory fieldsOf,
        Field memory field,
        uint256 t
    ) private pure returns (bool readBefore, bool definedOtherwise) {
        for (uint256 u = 0; u < fieldsOf.length; ++u) {
            if (u == t) {
                continue;
            }
            for (uint256 j = 0; j < fieldsOf[u].length; ++j) {
                Field memory other = fields[fieldsOf[u][j]];
                if (!same(other.label, field.label)) {
                    continue;
                }
                bool alike = other.slot == field.slot &&
                    other.offset == field.offset &&
                    other.size == field.size &&
                    same(other.kind, field.kind);
                readBefore = readBefore || (alike && u < t);
                definedOtherwise = definedOtherwise || !alike;
            }
        }
    }

    /// Whether a type before the `t`th defines `entry`'s label as `entry` does, so it was read already, and whether
    /// another of the types defines it otherwise.
    function _entryElsewhere(
        Entry[] memory entries,
        uint256[][] memory entriesOf,
        Entry memory entry,
        uint256 t
    ) private pure returns (bool readBefore, bool definedOtherwise) {
        for (uint256 u = 0; u < entriesOf.length; ++u) {
            if (u == t) {
                continue;
            }
            for (uint256 j = 0; j < entriesOf[u].length; ++j) {
                Entry memory other = entries[entriesOf[u][j]];
                if (!same(other.label, entry.label)) {
                    continue;
                }
                bool alike = other.mappingSlot == entry.mappingSlot &&
                    other.slots[0] == entry.slots[0] &&
                    other.offset == entry.offset &&
                    other.size == entry.size &&
                    same(other.kind, entry.kind);
                readBefore = readBefore || (alike && u < t);
                definedOtherwise = definedOtherwise || !alike;
            }
        }
    }

    /// For each of `types`, the indices of the listing's element lines of its layout.
    function _elementsOfEachType(
        Listing memory parsed,
        string[] memory types
    ) private pure returns (uint256[][] memory elementsOf) {
        elementsOf = new uint256[][](types.length);
        for (uint256 t = 0; t < types.length; ++t) {
            uint256[] memory elements = new uint256[](parsed.elements.length);
            uint256 count;
            for (uint256 j = 0; j < parsed.elements.length; ++j) {
                if (same(parsed.elements[j].contractType, types[t])) {
                    elements[count++] = j;
                }
            }
            assembly ("memory-safe") {
                mstore(elements, count)
            }
            elementsOf[t] = elements;
        }
    }

    /// Whether a type before the `t`th defines `element`'s label as `element` does, so it was read already, and whether
    /// another of the types defines it otherwise.
    function _elementElsewhere(
        Element[] memory elements,
        uint256[][] memory elementsOf,
        Element memory element,
        uint256 t
    ) private pure returns (bool readBefore, bool definedOtherwise) {
        for (uint256 u = 0; u < elementsOf.length; ++u) {
            if (u == t) {
                continue;
            }
            for (uint256 j = 0; j < elementsOf[u].length; ++j) {
                Element memory other = elements[elementsOf[u][j]];
                if (!same(other.label, element.label)) {
                    continue;
                }
                bool alike = other.arraySlot == element.arraySlot &&
                    other.elementBytes == element.elementBytes &&
                    other.slot == element.slot &&
                    other.offset == element.offset &&
                    other.size == element.size &&
                    same(other.kind, element.kind);
                readBefore = readBefore || (alike && u < t);
                definedOtherwise = definedOtherwise || !alike;
            }
        }
    }

    /// The readings of one view: once, or at each known address for one that takes an address.
    function _readView(
        Proxy memory proxy,
        View memory view_,
        address[] memory known,
        Readings memory read_
    ) private view {
        if (!view_.takesAddress) {
            _add(
                read_,
                proxy.key,
                view_.signature,
                _call(proxy.proxy, view_.outputs, abi.encodePacked(view_.selector)),
                true
            );
            return;
        }
        string memory name = _nameOf(view_.signature);
        for (uint256 i = 0; i < known.length; ++i) {
            string memory label = string.concat(name, "(", vm.toString(known[i]), ")");
            bytes memory data = abi.encodeWithSelector(view_.selector, known[i]);
            _add(read_, proxy.key, label, _call(proxy.proxy, view_.outputs, data), true);
        }
    }

    /// The readings of a value of a mapping keyed by an address, at each known address, each label followed by
    /// `marker`.
    function _readEntry(
        Proxy memory proxy,
        Entry memory entry,
        string memory marker,
        address[] memory known,
        Readings memory read_
    ) private view {
        for (uint256 i = 0; i < known.length; ++i) {
            uint256 slot = uint256(keccak256(abi.encode(known[i], entry.mappingSlot))) + entry.slots[0];
            string memory label = string.concat(vm.replace(entry.label, "{}", vm.toString(known[i])), marker);
            bytes32 word = vm.load(proxy.proxy, bytes32(slot));
            _add(read_, proxy.key, label, valueAt(word, entry.offset, entry.size, entry.kind), false);
        }
    }

    /// The chain's code at `account` at a block, asked of the active fork's node. Before any test runs, forge places its
    /// own copy of each library of the build at the address its deterministic deployer gives the library, and a fork
    /// holds that copy there, whatever the node holds.
    function codeOnChainAt(address account, uint256 blockNumber) internal returns (bytes memory) {
        return vm.rpc("eth_getCode", string.concat('["', vm.toString(account), '","', _quantity(blockNumber), '"]'));
    }

    /// A reading as one line of a snap file: `<contract key>\t<label>\t<value>`.
    function line(Reading memory reading) internal pure returns (string memory) {
        return string.concat(reading.contractKey, "\t", reading.label, "\t", reading.value);
    }

    // ── values ────────────────────────────────────────────────────────────────────────────────────

    /// A view's answer, or `reverted` and its revert data.
    function _call(address target, string memory outputs, bytes memory data) private view returns (string memory) {
        (bool answered, bytes memory answer) = target.staticcall{gas: VIEW_GAS}(data);
        if (!answered) {
            return string.concat("reverted ", vm.toString(answer));
        }
        if (same(outputs, "raw")) {
            return vm.toString(answer);
        }
        if (same(outputs, "-")) {
            return answer.length == 0 ? "()" : string.concat(vm.toString(answer), NOT_ITS_OUTPUTS);
        }
        string[] memory kinds = vm.split(outputs, ",");
        if (answer.length < 32 * kinds.length) {
            return string.concat(vm.toString(answer), NOT_ITS_OUTPUTS);
        }
        DynamicBufferLib.DynamicBuffer memory joined;
        for (uint256 i = 0; i < kinds.length; ++i) {
            uint256 word = _wordAt(answer, 32 * i);
            string memory part;
            if (same(kinds[i], "string") || same(kinds[i], "bytes")) {
                (bool whole, bytes memory value) = _dynamicAt(answer, word);
                if (!whole) {
                    return string.concat(vm.toString(answer), NOT_ITS_OUTPUTS);
                }
                part = same(kinds[i], "string") ? _quoted(string(value)) : vm.toString(value);
            } else if (startsWith(kinds[i], "bytes")) {
                // fixed bytes are the word's first bytes
                uint256 size = _digitsAfter(kinds[i], 5);
                part = formatted(kinds[i], word >> ((32 - size) * 8), size);
            } else {
                part = formatted(kinds[i], word, 32);
            }
            joined.p(bytes(i == 0 ? "" : ", "), bytes(part));
        }
        return kinds.length == 1 ? joined.s() : string.concat("(", joined.s(), ")");
    }

    /// A storage value: its bytes at its offset in the slot's word, a signed one sign-extended.
    function valueAt(
        bytes32 word,
        uint256 offset,
        uint256 size,
        string memory kind
    ) internal pure returns (string memory) {
        return formatted(kind, bytesAt(word, offset, size, same(kind, "int")), size);
    }

    /// The `size` bytes at `offset` in a slot's word, sign-extended when `signed`.
    function bytesAt(bytes32 word, uint256 offset, uint256 size, bool signed) internal pure returns (uint256 value) {
        value = uint256(word) >> (offset * 8);
        if (size < 32) {
            uint256 mask = (1 << (size * 8)) - 1;
            value &= mask;
            if (signed && (value >> (size * 8 - 1)) == 1) {
                value |= ~mask;
            }
        }
    }

    /// A value of `size` bytes, read as `kind`.
    function formatted(string memory kind, uint256 value, uint256 size) internal pure returns (string memory) {
        if (same(kind, "address")) {
            return vm.toString(address(uint160(value)));
        }
        if (same(kind, "bool") && value <= 1) {
            return vm.toString(value == 1);
        }
        if (same(kind, "uint")) {
            return vm.toString(value);
        }
        if (same(kind, "int")) {
            return vm.toString(int256(value));
        }
        // fixed bytes, a raw value, and a bool that is neither 0 nor 1
        return hexOf(value, size);
    }

    /// The bytes a head word points to in an ABI answer, or false when they run past its end.
    function _dynamicAt(bytes memory answer, uint256 offset) private pure returns (bool whole, bytes memory value) {
        if (offset > answer.length || answer.length - offset < 32) {
            return (false, value);
        }
        uint256 length = _wordAt(answer, offset);
        if (length > answer.length - offset - 32) {
            return (false, value);
        }
        value = new bytes(length);
        for (uint256 i = 0; i < length; ++i) {
            value[i] = answer[offset + 32 + i];
        }
        return (true, value);
    }

    function _wordAt(bytes memory data, uint256 offset) private pure returns (uint256 word) {
        assembly ("memory-safe") {
            word := mload(add(add(data, 0x20), offset))
        }
    }

    /// The low `size` bytes of `value`, in hex.
    function hexOf(uint256 value, uint256 size) internal pure returns (string memory) {
        bytes memory raw = new bytes(size);
        for (uint256 i = 0; i < size; ++i) {
            raw[size - 1 - i] = bytes1(uint8(value >> (8 * i)));
        }
        return vm.toString(raw);
    }

    /// A string in double quotes, a quote, a backslash and each control character escaped.
    function _quoted(string memory text) private pure returns (string memory) {
        bytes memory raw = bytes(text);
        bytes memory escaped = new bytes(raw.length * 4 + 2);
        bytes16 digits = "0123456789abcdef";
        uint256 length;
        escaped[length++] = '"';
        for (uint256 i = 0; i < raw.length; ++i) {
            bytes1 character = raw[i];
            if (character == '"' || character == "\\") {
                escaped[length++] = "\\";
                escaped[length++] = character;
            } else if (character == "\n") {
                escaped[length++] = "\\";
                escaped[length++] = "n";
            } else if (character == "\t") {
                escaped[length++] = "\\";
                escaped[length++] = "t";
            } else if (character == "\r") {
                escaped[length++] = "\\";
                escaped[length++] = "r";
            } else if (uint8(character) < 0x20 || uint8(character) == 0x7f) {
                escaped[length++] = "\\";
                escaped[length++] = "x";
                escaped[length++] = digits[uint8(character) >> 4];
                escaped[length++] = digits[uint8(character) & 0x0f];
            } else {
                escaped[length++] = character;
            }
        }
        escaped[length++] = '"';
        assembly ("memory-safe") {
            mstore(escaped, length)
        }
        return string(escaped);
    }

    // ── small helpers ─────────────────────────────────────────────────────────────────────────────

    /// The type the listing names an implementation by, if it names one.
    function typeOf(
        Listing memory parsed,
        address implementation
    ) internal pure returns (bool found, string memory contractType) {
        for (uint256 i = 0; i < parsed.implementations.length; ++i) {
            if (parsed.implementations[i].implementation == implementation) {
                return (true, parsed.implementations[i].contractType);
            }
        }
    }

    /// The type the listing names an implementation by; a type no state file names stops the read.
    function _typeOf(
        Listing memory parsed,
        string memory contractKey,
        address implementation
    ) private pure returns (string memory contractType) {
        bool found;
        (found, contractType) = typeOf(parsed, implementation);
        if (!found) {
            revert ImplementationInNoStateFile(contractKey, implementation);
        }
    }

    /// An implementation by its address and type.
    function named(address implementation, string memory contractType) internal pure returns (string memory) {
        return string.concat(vm.toString(implementation), " (", contractType, ")");
    }

    /// The proxies of the targets.
    function proxiesOf(Target[] memory found) internal pure returns (address[] memory proxies) {
        proxies = new address[](found.length);
        for (uint256 i = 0; i < found.length; ++i) {
            proxies[i] = found[i].proxy.proxy;
        }
    }

    /// Whether `addresses` holds `wanted`.
    function includes(address[] memory addresses, address wanted) internal pure returns (bool) {
        for (uint256 i = 0; i < addresses.length; ++i) {
            if (addresses[i] == wanted) {
                return true;
            }
        }
        return false;
    }

    /// The addresses of `first`, then each of `second` not among them, each once.
    function union(address[] memory first, address[] memory second) internal pure returns (address[] memory joined) {
        joined = new address[](first.length + second.length);
        uint256 count;
        for (uint256 i = 0; i < first.length; ++i) {
            if (!_holds(joined, count, first[i])) {
                joined[count++] = first[i];
            }
        }
        for (uint256 i = 0; i < second.length; ++i) {
            if (!_holds(joined, count, second[i])) {
                joined[count++] = second[i];
            }
        }
        assembly ("memory-safe") {
            mstore(joined, count)
        }
    }

    function _add(
        Readings memory read_,
        string memory key,
        string memory label,
        string memory value,
        bool isView
    ) private pure {
        if (read_.length == read_.items.length) {
            Reading[] memory larger = new Reading[](read_.items.length * 2);
            for (uint256 i = 0; i < read_.length; ++i) {
                larger[i] = read_.items[i];
            }
            read_.items = larger;
        }
        read_.items[read_.length++] = Reading(key, label, value, isView);
    }

    function _grown(address[] memory addresses) private pure returns (address[] memory larger) {
        larger = new address[](addresses.length * 2 + 1);
        for (uint256 i = 0; i < addresses.length; ++i) {
            larger[i] = addresses[i];
        }
    }

    /// A signature's name: what comes before its bracket.
    function _nameOf(string memory signature) private pure returns (string memory) {
        bytes memory raw = bytes(signature);
        uint256 length;
        while (length < raw.length && raw[length] != "(") {
            ++length;
        }
        bytes memory name = new bytes(length);
        for (uint256 i = 0; i < length; ++i) {
            name[i] = raw[i];
        }
        return string(name);
    }

    /// The number written in `text` from `start` on.
    function _digitsAfter(string memory text, uint256 start) private pure returns (uint256 number) {
        bytes memory raw = bytes(text);
        for (uint256 i = start; i < raw.length; ++i) {
            number = number * 10 + (uint8(raw[i]) - 48);
        }
    }

    /// A block number as a JSON-RPC quantity: hex, with no leading zeros.
    function _quantity(uint256 number) private pure returns (string memory) {
        if (number == 0) {
            return "0x0";
        }
        bytes16 digits = "0123456789abcdef";
        bytes memory reversed = new bytes(64);
        uint256 length;
        while (number != 0) {
            reversed[length++] = digits[number & 0x0f];
            number >>= 4;
        }
        bytes memory quantity = new bytes(length + 2);
        quantity[0] = "0";
        quantity[1] = "x";
        for (uint256 i = 0; i < length; ++i) {
            quantity[2 + i] = reversed[length - 1 - i];
        }
        return string(quantity);
    }

    function _holds(address[] memory addresses, uint256 count, address wanted) private pure returns (bool) {
        for (uint256 i = 0; i < count; ++i) {
            if (addresses[i] == wanted) {
                return true;
            }
        }
        return false;
    }

    function startsWith(string memory text, string memory start) internal pure returns (bool) {
        bytes memory raw = bytes(text);
        bytes memory head = bytes(start);
        if (head.length > raw.length) {
            return false;
        }
        for (uint256 i = 0; i < head.length; ++i) {
            if (raw[i] != head[i]) {
                return false;
            }
        }
        return true;
    }

    function same(string memory a, string memory b) internal pure returns (bool) {
        return keccak256(bytes(a)) == keccak256(bytes(b));
    }
}
