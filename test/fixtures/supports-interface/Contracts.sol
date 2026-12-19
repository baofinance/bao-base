// SPDX-License-Identifier: MIT
pragma solidity 0.8.30;

import {ERC165} from "@openzeppelin/contracts/utils/introspection/ERC165.sol";
import {IERC165} from "@openzeppelin/contracts/utils/introspection/IERC165.sol";

import {IFlat, INotAsked} from "@bao-test/fixtures/supports-interface/Interfaces.sol";

// The contracts of validate's supports-interface check. Callers.sol asks for IFlat by its id, and ERC165Checker, which
// Callers.sol imports, asks for IERC165; no caller asks for INotAsked.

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

/// @dev Answers true for IFlat, which it inherits.
contract AnswersFlat is FlatFunctions, ERC165 {
    function supportsInterface(bytes4 interfaceId) public view override returns (bool) {
        return interfaceId == type(IFlat).interfaceId || super.supportsInterface(interfaceId);
    }
}

/// @dev Answers ERC-165 for ERC-165's own id only: false for IFlat, which it inherits.
contract SilentOnFlat is FlatFunctions, ERC165 {}

/// @dev Inherits IFlat, and answers no ERC-165 at all.
contract NoSupportsInterface is FlatFunctions {}

/// @dev A base that answers IFlat, then its own base's answers.
abstract contract AnswersFlatThenOthers is ERC165 {
    function supportsInterface(bytes4 interfaceId) public view virtual override returns (bool) {
        return interfaceId == type(IFlat).interfaceId || super.supportsInterface(interfaceId);
    }
}

/// @dev A base that answers INotAsked and ERC-165's own id, and calls no `super`.
abstract contract AnswersNotAskedAlone is ERC165 {
    function supportsInterface(bytes4 interfaceId) public view virtual override returns (bool) {
        return interfaceId == type(INotAsked).interfaceId || interfaceId == type(IERC165).interfaceId;
    }
}

/// @dev Its source names IFlat in a base's answer, but `super` reaches AnswersNotAskedAlone, the later base, which
///      calls no `super`: it answers false for IFlat.
contract LostInLinearization is FlatFunctions, AnswersFlatThenOthers, AnswersNotAskedAlone {
    function supportsInterface(
        bytes4 interfaceId
    ) public view override(AnswersFlatThenOthers, AnswersNotAskedAlone) returns (bool) {
        return super.supportsInterface(interfaceId);
    }
}

/// @dev Answers true for IFlat, which it does not inherit.
contract ClaimsFlat is ERC165 {
    function supportsInterface(bytes4 interfaceId) public view override returns (bool) {
        return interfaceId == type(IFlat).interfaceId || super.supportsInterface(interfaceId);
    }
}

/// @dev Inherits INotAsked and answers false for it: no caller asks for it.
contract InheritsNotAskedSilent is INotAsked, ERC165 {
    function notAsked() external pure returns (uint256) {
        return 1;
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
