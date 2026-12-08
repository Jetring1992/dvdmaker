"""Find titles the way people type them: '101' finds 'One Hundred and One Dalmatians',
'spiderman' finds 'Spider-Man', and the file's folder name and other titles count too."""

from __future__ import annotations

import re
from typing import Iterable, List

_UNITS = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen "
                                     "fourteen fifteen sixteen seventeen eighteen nineteen".split())}
_TENS = {w: 10 * (i + 2) for i, w in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split())}
_SCALES = {"hundred": 100, "thousand": 1000}


def _words_to_numbers(words: List[str]) -> List[str]:
    out: List[str] = []
    i = 0
    while i < len(words):
        if words[i] not in _UNITS and words[i] not in _TENS:
            out.append(words[i])
            i += 1
            continue
        total = cur = 0
        j = i
        while j < len(words):
            w = words[j]
            if w in _UNITS:
                cur += _UNITS[w]
            elif w in _TENS:
                cur += _TENS[w]
            elif w in _SCALES and j > i:
                cur = max(cur, 1) * _SCALES[w]
                if _SCALES[w] >= 1000:
                    total, cur = total + cur, 0
            elif w == "and" and j > i and j + 1 < len(words) and (words[j + 1] in _UNITS or words[j + 1] in _TENS) \
                    and words[j - 1] in _SCALES:
                pass
            else:
                break
            j += 1
        out.append(str(total + cur))
        i = j
    return out


def normalize(text: str) -> str:
    t = (text or "").lower().replace("&", " and ")
    t = re.sub(r"[’'`]", "", t)
    words = re.findall(r"[a-z0-9]+", t)
    return " ".join(_words_to_numbers(words))


def matches(query: str, texts: Iterable[str]) -> bool:
    """Every word typed starts a word of the title (or its other names), so typing as you go works.
    A year has to be typed in full: '2' shouldn't find everything from 2001."""
    q = normalize(query)
    if not q:
        return True
    year = re.compile(r"(19|20)\d\d$")
    words = " ".join(normalize(t) for t in texts if t).split()
    squashed = "".join(h for h in words if not year.match(h))

    def hit(w: str) -> bool:
        return any(h.startswith(w) and (h == w or not year.match(h)) for h in words) or (len(w) >= 4 and w in squashed)

    return all(hit(w) for w in q.split()) or (len(q) >= 4 and q.replace(" ", "") in squashed)
