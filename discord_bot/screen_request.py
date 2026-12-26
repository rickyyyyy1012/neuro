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
         r"protectors?|time|brightness|refresh|readers?|sizes?|savers?|recorders?|recordings?|sharing|resolutions?|stands?|arms?|mounts?|cables?|settings)\b)")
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
# Only words like these may stand between: "this will not open, look at my screen" often has no comma, and is a request.
_REALLY = r"(?:(?:even|ever|just|really|always|already|also|quickly|usually|often|only|exactly|probably) )?"
_A = r"(?:a|an|another|one) (?:(?:quick|good|close|closer|long|brief|short|little|proper|second|last|nice) )?"
_SAYS_NO = re.compile(r"\b(?:do not|never|stop|cannot|can not|should not|no need to|without|did not|was not|were not) (?:\w+ ){0,3}$"
                      rf"|\b(?:will|would|could|have|has|is|are|you) not {_REALLY}$"
                      r"|\bhow (?:to|do i|do you|can i|would i) (?:\w+ )?$"  # "how do I take a screenshot"
                      rf"|\b(?:how|why|when) (?:\w+ )?(?:do|does|did|can|could|would|will|are|were) (?:i|you|we) {_REALLY}$")
# What somebody does or did, not what Neuro should do. All of these are matched against the words before the request.
_REPORTS = re.compile("|".join((
    rf"\b(?:did|were|had|have) you {_REALLY}$",
    rf"\b(?:when|whenever|while|after|before|once|until|unless|since) you {_REALLY}$",
    rf"\b(?:let|lets|makes?|made|making|watch|watched|saw) (?:us|me|him|her|them) {_REALLY}(?:go )?$",
    rf"\b(?:had|took|taking|having|got) {_A}$",  # "I had a look at my screen"
    r"(?<!\bi )\b(?:asked|told|said|asks|tells|says|knows|knew|sees) $",  # but "I said look at my screen"
    r"\b(?:asked|told|asks|tells) (?:us|me|him|her|them|everyone|people) $",
)))
_REPORTS_WHAT = re.compile("|".join((  # the same, before "what is on my screen"
    r"\b(?:tell|show|send|give|teach) you $",
    rf"\bi {_REALLY}(?:like|love|hate|know|understand|see|saw|remember|forgot|enjoy) $",
    rf"\b(?:this|that|it|here|which) is {_REALLY}$",
    r"\b(?:no idea|no clue|not sure) $",
)))
_TAKES_A = re.compile(rf"\b(?:have|take|get|give) {_A}$")  # "take a quick" before "look at my screen"
_IDIOM = re.compile(r"\byou (?:should|must|have to|got to) $")  # "you should see my screen, it is huge"
_STATES = re.compile(r" (?:is|was|looks|does|has|will) (?!it\b|this\b|that\b|there\b)")  # "what is on my screen is private"
_SUBJECTS = frozenset("i we he she they people who someone somebody anyone anybody everyone everybody nobody".split())
_OTHERS = _SUBJECTS | {"me", "us", "him", "her", "them"}
_NEURO = frozenset(("you", "neuro"))
_ADVERBS = frozenset("just always usually often only already also really quickly hardly barely still even maybe probably finally sometimes "
                     "actually then first rarely constantly regularly".split())
_MODALS = frozenset("will would shall should must might may can could".split())
_FOR_NEURO = frozenset("try free possible kind able".split())  # "feel free to look at my screen": to nobody in particular
_SHORT = {
    "what's": "what is", "whats": "what is", "i'm": "i am", "im": "i am", "u": "you", "ur": "your", "wat": "what", "da": "the",
    "rn": "right now", "ill": "i will", "imma": "i will", "ima": "i will", "lemme": "let me", "let's": "let us",
    "gonna": "going to", "wanna": "want to", "gotta": "got to", "hafta": "have to", "can't": "cannot", "cant": "cannot",
    "won't": "will not", "wont": "will not", "he's": "he is", "she's": "she is", "it's": "it is", "that's": "that is", "here's": "here is",
    **{f"{verb}n{mark}t": f"{verb} not" for mark in ("'", "")
       for verb in ("do", "does", "did", "should", "would", "could", "have", "has", "is", "are", "was", "were")},
}
_ENDINGS = (("'ll", " will"), ("'d", " would"), ("'ve", " have"), ("'re", " are"))


def _written_out(word: str) -> str:
    if (known := _SHORT.get(word)) is not None:
        return known
    for ending, full in _ENDINGS:
        if word.endswith(ending):
            return word.removesuffix(ending) + full
    return word


def _is_about_somebody_else(before: str) -> bool:
    """Whether it is not Neuro who should look: "I need to", "let me", "he can". ``before`` is the sentence up to the request."""
    words = before.split()
    while words and words[-1] in _ADVERBS:
        words.pop()
    if not words:
        return False
    last = words[-1]
    if last in _SUBJECTS:
        return True
    who = next((word for word in reversed(words) if word in _OTHERS or word in _NEURO), None)
    if last in _MODALS:  # "my friend can": also without a word for a person
        return who not in _NEURO
    if last == "to":
        if words[-3:-1] == ["help", "me"]:
            return False
        return who not in _NEURO if who is not None else not _FOR_NEURO.intersection(words[-2:-1])
    # "I wake up and look at my screen"
    return last == "and" and who in _SUBJECTS


def _is_asked(sentence: str, found: re.Match[str]) -> bool:
    before = sentence[: found.start()]
    if _SAYS_NO.search(before) or _REPORTS.search(before):
        return False
    if found[0].startswith("see ") and _IDIOM.search(before):
        return False
    if found[0].startswith("what ") and (_REPORTS_WHAT.search(before) or _STATES.match(sentence[found.end():])):
        return False
    return not _is_about_somebody_else(_TAKES_A.sub("", before))


def asks_for_screen(text: str) -> bool:
    text = text.replace("\u2019", "'").casefold()  # phones type a curly apostrophe
    for sentence in re.split(r"[.,!?\n;]+", text):
        plain = " ".join(map(_written_out, re.findall(r"[\w']+", sentence)))
        if any(_is_asked(plain, found) for found in _ASKS.finditer(plain)):
            return True
    return False
