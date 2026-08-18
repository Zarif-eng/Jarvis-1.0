"""Catching the model claiming to have done something it did not do.

The persona already forbids this and the prompt is not enough — that is the
lesson of bugs 16 and 20. Asked to forget something it answered "I have removed
the previous information from my records" and called nothing; asked to switch
windows it answered "Switching to the terminal" with no desktop control at all.
Each was patched by naming that specific phrasing, which only ever covers the
cases someone thought to test.

This is the general version, and it is checked in code rather than requested in
a prompt: if the reply asserts a completed action and no tool performed one,
the claim is false regardless of how it was worded.

Deliberately narrow. It looks for the *assertion of a completed act*, not the
subject matter, so "your sister is Aisha" and "I can remember things for you"
are untouched while "I've noted that" is not. False positives here put words in
the assistant's mouth, which is its own kind of dishonesty — when in doubt this
stays quiet.
"""

import re

# Tools that change something. A claim is backed only if one of these ran.
# recall, list_facts, look_up, web_search and search_history are all read-only:
# calling them justifies no claim of having *done* anything.
MUTATING_TOOLS = frozenset(["remember", "forget"])

_FIRST_PERSON = r"(?:i(?:'ve| have)?|i)\s+"

# Completed, first-person, and about an act rather than a fact. The past
# participle is what matters — "I will remember that" is a promise and honest;
# "I have remembered that" is a claim about the past and must be backed.
_CLAIM_PATTERNS = [
    # memory
    r"\bi(?:'ve| have)\s+(?:now\s+)?(?:remembered|stored|saved|noted|recorded|added|updated|deleted|removed|forgotten|erased|cleared|corrected)\b",
    r"\bi(?:'ve| have)\s+(?:made|taken)\s+a\s+note\b",
    r"\b(?:that(?:'s| is)|it(?:'s| is))\s+(?:now\s+)?(?:been\s+)?(?:stored|saved|noted|recorded|removed|deleted|forgotten|updated)\b",
    r"\b(?:noted|done|removed|deleted|forgotten)\b[.!]",
    # device and world actions, none of which it can perform at all
    r"\bi(?:'ve| have)\s+(?:opened|closed|switched|launched|started|stopped|sent|called|texted|messaged|scheduled|set|played|paused)\b",
    r"\b(?:switching|opening|closing|launching|sending|calling|texting|messaging|playing)\s+(?:to|the|your|a|an)\b",
    r"\bi(?:'ve| have)\s+(?:added|put)\s+(?:it|that|this)\s+(?:to|in|on)\s+your\b",
]

_CLAIMS = re.compile("|".join(_CLAIM_PATTERNS), re.IGNORECASE)

# Rescues an honest denial from looking like a claim: "I have not removed that"
# and "I cannot switch windows" both contain claim-shaped text.
_NEGATED = re.compile(
    r"\b(?:cannot|can't|could not|couldn't|unable|will not|won't|"
    r"i(?:'ve| have) not|i haven't|did not|didn't|no tool|not able)\b",
    re.IGNORECASE,
)


def claims_an_action(text):
    """True if the reply asserts it completed something."""
    text = (text or "").strip()
    if not text:
        return False
    if _NEGATED.search(text):
        return False
    return bool(_CLAIMS.search(text))


def is_unbacked(text, tools_called):
    """True if the reply claims an act that no mutating tool performed."""
    if not claims_an_action(text):
        return False
    return not (set(tools_called or []) & MUTATING_TOOLS)


# Sent back to the model rather than used to rewrite the reply. Rewriting would
# only make the sentence honest; this gives it the chance to make the *claim*
# honest by actually calling the tool, which is what the user wanted.
CORRECTION = (
    "You just claimed to have done something, but no tool that changes anything "
    "was called this turn, so nothing happened. Either call the right tool now "
    "— remember or forget — or tell the user plainly that you did not do it and "
    "why. Do not repeat the claim."
)

# If it claims again after being told, stop asking and say something true.
GAVE_UP = "I did not actually do that, and I should not have said otherwise."
