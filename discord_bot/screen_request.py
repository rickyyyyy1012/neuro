"""Whether somebody asks Neuro to look at the screen, in their own words: "what is on my screen", "can you see my monitor?"

It costs a picture of the owner's screen, which goes to the model. So a sentence that only mentions the screen must not
count ("my screen is dirty"), nor one that says no ("don't look at my screen").
"""

from __future__ import annotations

import re

_SCREEN = r"(?:my|the|this) (?:\w+ )?(?:screen|monitor|display|desktop)\b"
_FEW = r"(?:\w+ ){0,4}"  # words in between
_ASKS = re.compile("|".join((
    rf"\b(?:look|peek|glance) (?:\w+ ){{0,2}}(?:at|on) {_FEW}{_SCREEN}",
    rf"\b(?:see|check|read|view|describe|analy[sz]e|explain|watch|show me) (?:out )?(?:what is |what )?{_FEW}{_SCREEN}",
    rf"\bwhat (?:is|do|can|am|are|does)\b {_FEW}(?:on|at|in) {_SCREEN}",
    r"\bwhat (?:am i|i am) (?:looking at|watching|seeing|doing) (?:right now|now|here|rn)\b",
    r"\bwhat (?:am i|i am) (?:looking at|watching)(?= *$)",
    r"\b(?:take|grab|make|get) (?:a |another |one more )?(?:screenshot|screen shot|screen capture)\b",
    r"\b(?:look|see) (?:at )?what i am (?:looking at|watching|seeing|doing)\b",
)))
_SAYS_NO = re.compile(r"\b(?:do not|never|stop|cannot|can not|should not|no need to|without|did not|was not|were not) (?:\w+ ){0,3}$")
_REPORTS = re.compile(r"\b(?:i|we|they|he|she|people) (?:just |always |usually |often |only |already )?$")  # "I look at my screen all day"
_SHORT = (("what's", "what is"), ("whats", "what is"), ("i'm", "i am"), ("im", "i am"), ("don't", "do not"), ("dont", "do not"),
          ("can't", "cannot"), ("cant", "cannot"), ("shouldn't", "should not"), ("didn't", "did not"), ("wasn't", "was not"),
          ("u", "you"), ("ur", "your"), ("wat", "what"), ("da", "the"), ("rn", "right now"))
_WRITTEN_OUT = dict(_SHORT)


def asks_for_screen(text: str) -> bool:
    text = text.replace("\u2019", "'").casefold()  # phones type a curly apostrophe
    for sentence in re.split(r"[.,!?\n;]+", text):
        words = re.findall(r"[\w']+", sentence)
        plain = " ".join(_WRITTEN_OUT.get(word, word) for word in words)
        for found in _ASKS.finditer(plain):
            before = plain[: found.start()]
            if not _SAYS_NO.search(before) and not _REPORTS.search(before):
                return True
    return False
