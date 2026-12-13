"""solidity_source: what the checks that read Solidity source share.

`without_comments` gives a file's code with its comments removed, for a check that looks for a statement or a
modifier and must not find one in a comment.
"""

from __future__ import annotations

import re

# A string literal, kept, or a comment, removed. One pattern for both, so a `//` in a string is not a comment.
_STRING_OR_COMMENT = re.compile(r'"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'|/\*.*?\*/|//[^\n]*', re.DOTALL)


def without_comments(source: str) -> str:
    """`source` with each comment replaced by the newlines it held, so a line number still addresses the file."""

    def blank(match: re.Match) -> str:
        text = match.group(0)
        if text[0] in "\"'":
            return text
        return "\n" * text.count("\n")

    return _STRING_OR_COMMENT.sub(blank, source)
