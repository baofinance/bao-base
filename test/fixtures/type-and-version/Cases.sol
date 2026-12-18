// SPDX-License-Identifier: MIT
pragma solidity 0.8.30;

import {Initializable} from "@openzeppelin/contracts-upgradeable/proxy/utils/Initializable.sol";

import {INamed, IReturnsItsAgreement, RETURNS_ITS_AGREEMENT_TYPE_AND_VERSION} from "./Agreed.sol";

// The cases of validate's type-and-version check. Each contract here inherits OpenZeppelin's Initializable, so it is
// behind a proxy, and each answers typeAndVersion() in a way of its own.

/// @dev The answer of BesideAContract, agreed at file level in its interface's file, which declares contracts.
string constant BESIDE_A_CONTRACT_TYPE_AND_VERSION = "BesideAContract";

/// @dev The interface of BesideAContract, in a file that declares contracts.
interface IBesideAContract {}

/// @dev Answers with its own name, as the compiler gives it, which its interface's file agrees, as the check requires.
contract Named is Initializable, INamed {
    function typeAndVersion() external pure returns (string memory) {
        return type(Named).name;
    }
}

/// @dev Answers nothing.
contract Missing is Initializable {}

/// @dev Answers only a call from its own code.
contract Internal is Initializable {
    function typeAndVersion() internal pure returns (string memory) {
        return type(Internal).name;
    }
}

/// @dev A base that answers with its own name.
abstract contract NamedBase is Initializable {
    function typeAndVersion() external pure virtual returns (string memory) {
        return type(NamedBase).name;
    }
}

/// @dev Answers with its base's name.
contract InheritsTheBases is NamedBase {}

/// @dev A copy of Named that kept Named's answer.
contract Copied is Initializable, INamed {
    function typeAndVersion() external pure returns (string memory) {
        return type(Named).name;
    }
}

/// @dev Answers with its name as a literal.
contract Literal is Initializable {
    function typeAndVersion() external pure returns (string memory) {
        return "Literal";
    }
}

/// @dev Answers with the constant its interface's file agrees, which the contract returns without producing it.
contract ReturnsItsAgreement is Initializable, IReturnsItsAgreement {
    function typeAndVersion() external pure returns (string memory) {
        return RETURNS_ITS_AGREEMENT_TYPE_AND_VERSION;
    }
}

/// @dev Answers with its own name, in two statements.
contract TwoStatements is Initializable {
    function typeAndVersion() external pure returns (string memory name) {
        name = type(TwoStatements).name;
        return name;
    }
}

/// @dev Answers an empty name.
contract EmptyBody is Initializable {
    function typeAndVersion() external pure returns (string memory name) {}
}

/// @dev Answers with its own name, and inherits no interface to agree it.
contract Unagreed is Initializable {
    function typeAndVersion() external pure returns (string memory) {
        return type(Unagreed).name;
    }
}

/// @dev A copy of Named, renamed, that kept Named's interface, whose file agrees Named's answer.
contract Renamed is Initializable, INamed {
    function typeAndVersion() external pure returns (string memory) {
        return type(Renamed).name;
    }
}

/// @dev Answers with its own name, which a file agrees beside interfaces it does not inherit.
contract AgreedElsewhere is Initializable {
    function typeAndVersion() external pure returns (string memory) {
        return type(AgreedElsewhere).name;
    }
}

/// @dev Answers with its own name, agreed in its interface's file, which declares contracts.
contract BesideAContract is Initializable, IBesideAContract {
    function typeAndVersion() external pure returns (string memory) {
        return type(BesideAContract).name;
    }
}
