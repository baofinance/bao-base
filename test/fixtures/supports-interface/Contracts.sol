// SPDX-License-Identifier: MIT
pragma solidity 0.8.30;

import {ERC165} from "@openzeppelin/contracts/utils/introspection/ERC165.sol";
import {IERC165} from "@openzeppelin/contracts/utils/introspection/IERC165.sol";
import {IERC5313} from "@openzeppelin/contracts/interfaces/IERC5313.sol";

import {IEventsOnly, IFlat, IOther} from "@bao-test/fixtures/supports-interface/Interfaces.sol";

// The contracts of validate's supports-interface check. Each concrete contract answers ERC-165 for the interfaces it
// inherits, or fails to.

/// @dev A library linked by LinksALibrary: its external function leaves a link in LinksALibrary's code.
library ExternalLibrary {
    function one() external pure returns (uint256) {
        return 1;
    }
}

/// @dev IFlat's functions, for each contract here that inherits IFlat.
abstract contract FlatFunctions is IFlat {
    function flatA() external pure returns (uint256) {
        return 1;
    }

    function flatB() external pure returns (uint256) {
        return 2;
    }
}

/// @dev IOther's function, for each contract here that inherits IOther.
abstract contract OtherFunctions is IOther {
    function other() external pure returns (uint256) {
        return 3;
    }
}

/// @dev Answers true for IFlat and IOther, which it inherits, and ERC165 for IERC165.
contract AnswersFlat is FlatFunctions, OtherFunctions, ERC165 {
    function supportsInterface(bytes4 interfaceId) public view override returns (bool) {
        return
            interfaceId == type(IFlat).interfaceId ||
            interfaceId == type(IOther).interfaceId ||
            super.supportsInterface(interfaceId);
    }
}

/// @dev Answers ERC-165 for ERC-165's own id only: false for IFlat, which it inherits.
contract SilentOnFlat is FlatFunctions, ERC165 {}

/// @dev A base from a dependency's folder, IERC5313, brought by a base of this file.
abstract contract OwnerFunctions is IERC5313 {
    function owner() external pure returns (address) {
        return address(0);
    }
}

/// @dev Inherits IERC5313 through OwnerFunctions, and answers false for it.
contract SilentOnABasesInterface is OwnerFunctions, ERC165 {}

/// @dev Inherits IEventsOnly, whose id is 0x00000000, and answers ERC-165 for IERC165 alone.
contract InheritsAnInterfaceWithNoFunction is IEventsOnly, ERC165 {}

/// @dev Inherits IOther, and answers no ERC-165 at all.
contract NoSupportsInterface is OtherFunctions {}

/// @dev A base that answers IFlat, then its own base's answers.
abstract contract AnswersFlatThenOthers is ERC165 {
    function supportsInterface(bytes4 interfaceId) public view virtual override returns (bool) {
        return interfaceId == type(IFlat).interfaceId || super.supportsInterface(interfaceId);
    }
}

/// @dev A base that answers IOther and ERC-165's own id, and calls no `super`.
abstract contract AnswersOtherAlone is OtherFunctions, ERC165 {
    function supportsInterface(bytes4 interfaceId) public view virtual override returns (bool) {
        return interfaceId == type(IOther).interfaceId || interfaceId == type(IERC165).interfaceId;
    }
}

/// @dev Its source names IFlat in a base's answer, but `super` reaches AnswersOtherAlone, the later base, which calls
///      no `super`: it answers false for IFlat.
contract LostInLinearization is FlatFunctions, AnswersFlatThenOthers, AnswersOtherAlone {
    function supportsInterface(
        bytes4 interfaceId
    ) public view override(AnswersFlatThenOthers, AnswersOtherAlone) returns (bool) {
        return super.supportsInterface(interfaceId);
    }
}

/// @dev Answers true for IOther, which it does not inherit.
contract ClaimsOther is ERC165 {
    function supportsInterface(bytes4 interfaceId) public view override returns (bool) {
        return interfaceId == type(IOther).interfaceId || super.supportsInterface(interfaceId);
    }
}

/// @dev Answers true for 0xffffffff, which EIP-165 requires answered false.
contract AnswersTheInvalidId is ERC165 {
    function supportsInterface(bytes4 interfaceId) public view override returns (bool) {
        return interfaceId == 0xffffffff || super.supportsInterface(interfaceId);
    }
}

/// @dev Answers true for IFlat, and links ExternalLibrary.
contract LinksALibrary is FlatFunctions, ERC165 {
    function useTheLibrary() external pure returns (uint256) {
        return ExternalLibrary.one();
    }

    function supportsInterface(bytes4 interfaceId) public view override returns (bool) {
        return interfaceId == type(IFlat).interfaceId || super.supportsInterface(interfaceId);
    }
}
