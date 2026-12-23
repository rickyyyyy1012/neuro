"""Whether somebody asks Neuro to look at the screen, in their own words: "what is on my screen", "can you see my monitor?"

It costs a picture of the owner's screen, which goes to the model. So a sentence that only mentions the screen must not
count ("my screen is dirty", "check out the new monitor I bought"), nor one that says no ("don't look at my screen"). When in
doubt it does not count: asking again, or ``/screenshot``, is cheaper than a picture nobody wanted to send.
"""

from __future__ import annotations

import re

_KIND = r"(?:(?:whole|entire|full|current|main|primary|first|second|third|other|left|right|computer|pc|laptop|desktop) ){0,2}"
# "this desktop app", "my monitor stand", "the screen time": the word only belongs to another one
_NOUN = (r"(?:screen|monitor|display|desktop)\b(?! (?:apps?|applications?|programs?|software|clients?|versions?|pc|computers?|"
         r"protectors?|time|sizes?|savers?|recorders?|recordings?|sharing|resolutions?|stands?|arms?|mounts?|cables?|settings)\b)")
_MINE = rf"my {_KIND}{_NOUN}"
_THAT = rf"(?:the|this) {_KIND}{_NOUN}"
_ANY = rf"(?:{_MINE}|{_THAT})"
# "check the monitor", but not "check the monitor I bought"
_ENDS = r"(?= *$| (?:please|now|right now|real quick|quickly|again|for me|and|then|neuro)\b)"
_FEW = r"(?:\w+ ){0,4}"  # words in between
_VERB = r"(?:see|check|read|view|describe|analy[sz]e|explain|show me)"
_ASKS = re.compile("|".join((
    rf"\b(?:look|peek|glance) (?:\w+ ){{0,2}}(?:at|on) (?:{_MINE}|{_THAT}{_ENDS}|{_FEW}(?:on|in|of) {_ANY})",
    rf"\b(?:{_VERB}|watch) (?:out )?(?:what )?(?:{_MINE}|{_THAT}{_ENDS})",
    rf"\b{_VERB} (?:out )?{_FEW}(?:on|in|of) {_MINE}",
    rf"\b{_VERB} (?:out )?(?!an? ){_FEW}(?:on|in|of) {_THAT}",  # not "see a movie on the screen"
    rf"\bwhat (?:is|do|can|am|are|does)\b {_FEW}(?:on|at|in) {_ANY}",
    r"\bwhat (?:am i|i am) (?:looking at|watching|seeing) (?:right now|now|here)\b",
    r"\bwhat (?:am i|i am) doing (?:right now|now)" + _ENDS,  # not "here": that is about life more often than about the screen
    r"\bwhat (?:am i|i am) (?:looking at|watching)(?= *$)",
    r"\b(?:take|grab|make|get) (?:a |another |one more )?(?:screenshot|screen shot|screen capture)\b",
    r"\b(?:look|see) (?:at )?what i am (?:looking at|watching|seeing|doing)\b",
)))
_SAYS_NO = re.compile(r"\b(?:do not|never|stop|cannot|can not|should not|no need to|without|did not|was not|were not) (?:\w+ ){0,3}$"
                      r"|\bhow (?:to|do i|do you|can i|would i) (?:\w+ )?$")  # "how do I take a screenshot"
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
