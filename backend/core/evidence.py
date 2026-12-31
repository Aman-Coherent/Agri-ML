"""
Proof checking: a product, service or role is only kept when THIS code finds
it in the text that was actually read - never because the AI says so.

SourceIndex splits the source text into small units (one sentence, heading or
list item each) and answers two questions:
  - find_product(name, quote): where is this product named? Returns a Proof
    (the sentence + the page it is on), or None when it can't be found.
  - find_quote(quote): are these exact words in the source?

Plain string work only: no AI call, no tokens, the same answer every time.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache

MAX_PROOF_CHARS = 240
# A name may be spread over a heading and the item under it ("Seeds" /
# "Hybrid maize"), but only this close together.
_WINDOW_UNITS = 4
_WINDOW_CHARS = 400
# AIs shorten what they quote ("specialised in selling farm machines" for "... in
# selling and repairing farm machines"). Such a quote counts when all its words,
# at least this many, are in ONE sentence. The stored proof is that sentence.
_SHORTENED_MIN_WORDS = 4

# Words that don't identify a product. "Soil testing service" is proven by
# "soil testing"; "Irrigation systems" still needs both of its words.
_FILLER = {
    "a", "an", "and", "the", "of", "for", "in", "on", "to", "with", "from", "by", "or", "at", "as",
    "our", "your", "all", "other", "various", "general", "etc", "eg", "ie",
    "service", "product", "solution", "supply", "supplier", "range", "sale",
}
# Not "in", "a", "is", "we": those are German, Dutch or Italian words too.
_ENGLISH_MARKERS = {"the", "and", "of", "for", "to", "our", "with", "are", "your", "you", "from", "this", "that"}
_SENTENCE_RE = re.compile(r"(?<=[.!?;])\s+(?=[^\s])")
_MARKDOWN_RE = re.compile(r"^\s*(?:[>#*+\-|•·–—]+\s*|\d{1,2}[.)]\s+)+|\*\*|__|`")
_LINK_RE = re.compile(r"(?<!\()https?://[^\s<>\"'()\[\]{}|*]+", re.I)
# Scripts written without spaces between words (Chinese, Japanese, Korean, Thai).
_NO_SPACES_RE = re.compile(r"[\u0e00-\u0e7f\u1100-\u11ff\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")
# "We do not sell machinery" must not prove "Machinery".
_NOT_SOLD_RE = re.compile(
    r"\b(?:do not|don.t|does not|doesn.t|no longer|never|cannot|can.t)\s+(?:\w+\s+)?"
    r"(?:sell|supply|offer|stock|provide|make|manufacture|produce|handle|accept|deal)",
    re.I,
)


def _fold(text: str) -> str:
    """Lower case, accents and typographic variants removed."""
    text = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in text if not unicodedata.combining(c))


@lru_cache(maxsize=50_000)
def _stem(word: str) -> str:
    """Just enough to treat singular/plural and UK/US spelling as equal."""
    for uk, us in (("isation", "ization"), ("iser", "izer"), ("ising", "izing"), ("ised", "ized"), ("ise", "ize")):
        if word.endswith(uk) or word.endswith(uk + "s"):
            word = word.replace(uk, us)
            break
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 4 and word.endswith(("ches", "shes", "sses", "xes", "zes")):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


def words(text: str) -> list[str]:
    return re.findall(r"[^\W_]+", _fold(text))


def stems(text: str) -> list[str]:
    return [_stem(w) for w in words(text)]


def key_stems(name: str) -> set[str]:
    """The words of a product name that have to be found. A name made only of
    filler ("General supplies") keeps them all, so it can't match anything."""
    found = set(stems(name))
    return (found - _FILLER) or found


def says_nothing(name: str) -> bool:
    """"Services" or "Our products": on the page, but not a product."""
    return set(stems(name)) <= _FILLER


@dataclass(frozen=True)
class Proof:
    text: str  # the sentence / heading / list item
    url: str | None  # page it was found on
    translated: bool = False  # original is in another language; the AI translated the name
    name: str | None = None  # set when the source's own wording should replace the AI's
    foreign: bool = False  # the name was found word for word on a page that isn't English


@dataclass(frozen=True)
class _Unit:
    text: str
    page: int
    stems: frozenset[str]
    joined: str  # " word word word " for whole-phrase search
    squashed: str  # no spaces, so "agro chemicals" finds "agrochemicals"


class SourceIndex:
    """`pages`: [(page url or None, text), ...]"""

    def __init__(self, pages: list[tuple[str | None, str]]):
        self.urls = [url for url, _ in pages]
        self.units: list[_Unit] = []
        self._english: list[bool] = []
        self._foreign: list[bool] = []  # clearly not English (not just a bare product list)
        for i, (_, text) in enumerate(pages):
            for line in text.splitlines():
                line = " ".join(_MARKDOWN_RE.sub("", line).replace("|", " | ").split())
                for part in _SENTENCE_RE.split(line):
                    ws = words(part)
                    if ws and not _NOT_SOLD_RE.search(part):
                        st = [_stem(w) for w in ws]
                        self.units.append(
                            _Unit(part.strip(), i, frozenset(st), f" {' '.join(st)} ", "".join(st))
                        )
            tokens = words(text)
            hits = sum(1 for w in tokens if w in _ENGLISH_MARKERS)
            self._english.append(bool(tokens) and hits / len(tokens) >= 0.05)
            self._foreign.append(len(tokens) >= 30 and hits / len(tokens) < 0.02 or bool(_NO_SPACES_RE.search(text)))

    def __bool__(self) -> bool:
        return bool(self.units)

    @property
    def text(self) -> str:
        return "\n".join(u.text for u in self.units)

    @property
    def has_foreign_page(self) -> bool:
        return any(self._foreign)

    def _proof(self, units: list[_Unit], focus: str = "", **extra) -> Proof:
        text = " / ".join(u.text for u in units)
        if len(text) > MAX_PROOF_CHARS:
            at = _fold(text).find(_fold(focus)) if focus else -1
            start = max(0, at - 60) if at >= 0 else 0
            text = ("..." if start else "") + text[start : start + MAX_PROOF_CHARS - 6].strip() + "..."
        url = self.urls[units[0].page]
        # A web-search report gives the page next to each item.
        if link := _LINK_RE.search(text):
            url = link.group(0).rstrip(".,;") if len(units) == 1 else url
            text = " ".join(_LINK_RE.sub("", text).split())
        text = re.sub(r"(?:\s*[|–—-]\s*)+(?:\.\.\.)?$", "", text).strip() or text
        return Proof(text=text, url=url, **extra)

    def _phrase(self, text: str) -> _Unit | None:
        st = stems(text)
        if not st:
            return None
        joined, squashed = f" {' '.join(st)} ", "".join(st)
        for u in self.units:
            if joined in u.joined:
                return u
        # Spacing differences only ("agro chemicals" / "agrochemicals"); long
        # enough that it can't match by accident inside another word.
        if len(squashed) >= (2 if _NO_SPACES_RE.search(squashed) else 8):
            for u in self.units:
                if squashed in u.squashed:
                    return u
        return None

    def _all_words_together(self, needed: set[str]) -> list[_Unit] | None:
        for u in self.units:
            if needed <= u.stems:
                return [u]
        if len(needed) < 2:
            return None
        for i, first in enumerate(self.units):
            if not needed & first.stems:
                continue
            window, have, size = [first], set(first.stems), len(first.text)
            for u in self.units[i + 1 : i + _WINDOW_UNITS]:
                size += len(u.text)
                if u.page != first.page or size > _WINDOW_CHARS:
                    break
                window.append(u)
                have |= u.stems
                if needed <= have:
                    return [w for w in window if needed & w.stems]
        return None

    def _sentence_with_words_of(self, quote: str) -> _Unit | None:
        needed = set(stems(quote))
        if len(needed) < _SHORTENED_MIN_WORDS:
            return None
        return next((u for u in self.units if len(u.text) <= _WINDOW_CHARS and needed <= u.stems), None)

    def find_quote(self, quote: str) -> Proof | None:
        if len(_fold(quote).strip()) < 3:
            return None
        unit = self._phrase(quote) or self._sentence_with_words_of(quote)
        return self._proof([unit], quote) if unit else None

    def find_product(self, name: str, quote: str = "") -> Proof | None:
        """In order: the name word for word; all its identifying words close
        together; the AI's quote - which only counts when it really is in the
        source, and then either the page is in another language (the name is a
        translation) or the quote itself is used as the product's name."""
        if unit := self._phrase(name):
            return self._proof([unit], name, foreign=self._foreign[unit.page])
        needed = key_stems(name)
        if needed and (units := self._all_words_together(needed)):
            return self._proof(units, name, foreign=self._foreign[units[0].page])

        quote = quote.strip(" \"'.,;:")
        if len(_fold(quote)) < 2:
            return None
        unit = self._phrase(quote)
        if unit is None:
            unit = self._sentence_with_words_of(quote)
            return self._proof([unit], quote, translated=True) if unit and not self._english[unit.page] else None
        if not self._english[unit.page]:
            return self._proof([unit], quote, translated=True)
        if len(quote.split()) <= 7 and len(quote) <= 80 and key_stems(quote) & needed:
            return self._proof([unit], quote, name=quote[:1].upper() + quote[1:])
        return None
