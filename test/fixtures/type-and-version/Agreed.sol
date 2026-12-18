// SPDX-License-Identifier: MIT
pragma solidity 0.8.30;

// The interfaces of validate's type-and-version fixtures, each with the answer to typeAndVersion() agreed for the
// contract that inherits it: a constant at file level, in a file that declares no contract, as a contract's interface
// file declares the answer its callers compare.

string constant NAMED_TYPE_AND_VERSION = "Named";

interface INamed {}

string constant PASSES_TYPE_AND_VERSION = "Passes";

interface IPasses {}

string constant RETURNS_ITS_AGREEMENT_TYPE_AND_VERSION = "ReturnsItsAgreement";

interface IReturnsItsAgreement {}

/// @dev Agreed in this file for AgreedElsewhere, which inherits no interface of it.
string constant AGREED_ELSEWHERE_TYPE_AND_VERSION = "AgreedElsewhere";
