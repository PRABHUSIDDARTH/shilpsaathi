"""Check listing claims against recorded evidence.

A matching transcript quote can pass even if it does not support the claim.
"""

import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from shilpsaathi.gate.content import ARTISAN_STATED, ListingContent

_SENTENCE_BREAK = re.compile(r"(?<!\d)\.|\.(?!\d)|[!?।\r\n]")
_TERMINAL = re.compile(r"[.!?।\s]+$")
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")


@dataclass(frozen=True)
class Evidence:
    transcript: str
    confirmed_attributes: tuple[str, ...] = ()


@dataclass(frozen=True)
class Report:
    passed: bool
    findings: tuple[str, ...]


def _normalize(text: str) -> str:
    folded = unicodedata.normalize("NFC", text).casefold()
    return " ".join(unicodedata.normalize("NFC", folded).split())


_INITIAL = re.compile(r"(?<!\w)(\w)\.")


def _term_form(text: str) -> str:
    """Fold the spellings that hide a blocked term: width, invisible characters, dashes, G.I."""
    text = unicodedata.normalize("NFKC", text).casefold()
    text = "".join(
        " " if unicodedata.category(char) == "Pd" else char
        for char in text
        if unicodedata.category(char) != "Cf"
    )
    return _normalize(_INITIAL.sub(r"\1", text))


def _word_character(char: str) -> bool:
    return char.isalnum() or char == "_" or unicodedata.category(char).startswith("M")


# Endings an English blocked word may take: heritages, royally, organically, dyed, marked.
_SUFFIXES = ("", "s", "es", "d", "ed", "ing", "ly", "ally", "ity")


def _term(line: str) -> tuple[str, tuple[tuple[str, bool], ...]]:
    """A blocked term: its name and its words. A word ending in * takes any ending (Tamil)."""
    words = [(word.rstrip("*"), word.endswith("*")) for word in _term_form(line).split()]
    return " ".join(stem for stem, _ in words), tuple(words)


_BLOCKED_TERMS = tuple(
    _term(line)
    for line in Path(__file__).with_name("blocked_terms.txt").read_text(encoding="utf-8").splitlines()
    if line.strip()
)


def _phrases(text: str) -> list[list[str]]:
    """The words of each stretch between punctuation, so a term never spans two sentences."""
    marked = "".join(
        char if _word_character(char) or char.isspace() else "|" for char in text
    )
    return [piece.split() for piece in marked.split("|")]


def _word_matches(word: str, stem: str, any_ending: bool) -> bool:
    if any_ending:
        # Tamil sandhi changes a final pulli or u: அசல் -> அசலான, குறியீடு -> குறியீட்டுடன்.
        return word.startswith(stem[:-1] if stem.endswith(("\u0bcd", "\u0bc1")) else stem)
    if stem.isascii() and len(stem) > 2:  # short words such as GI only match whole
        return any(word == stem + ending for ending in _SUFFIXES)
    return word == stem


def _contains_term(words: list[str], term: tuple[tuple[str, bool], ...]) -> bool:
    return any(
        all(_word_matches(word, stem, star) for word, (stem, star) in zip(words[i:], term))
        for i in range(len(words) - len(term) + 1)
    )


def _contains_words(text: str, phrase: str) -> bool:
    start = text.find(phrase)
    while start != -1:
        end = start + len(phrase)
        if (
            (start == 0 or not _word_character(text[start - 1]))
            and (end == len(text) or not _word_character(text[end]))
        ):
            return True
        start = text.find(phrase, start + 1)
    return False


def _sentence_text(text: str) -> str:
    return _TERMINAL.sub("", _normalize(text))


def _missing_numbers(text: str, evidence: str) -> list[str]:
    present = set(_NUMBER.findall(evidence))
    return sorted(set(_NUMBER.findall(text)) - present)


def sentence_count(text: str) -> int:
    """How many sentences the guard sees in the text."""
    return sum(1 for part in _SENTENCE_BREAK.split(text) if _sentence_text(part))


def check_listing(content: ListingContent, evidence: Evidence) -> Report:
    transcript = _normalize(evidence.transcript)
    attributes = {_normalize(attribute) for attribute in evidence.confirmed_attributes}
    findings = []
    claims = set()
    fields = [("title", content.title), ("story", content.story)]

    for index, claim in enumerate(content.claims, start=1):
        field = f"claim {index}"
        fields.append((field, claim.text))
        claims.add(_sentence_text(claim.text))
        quote = _normalize(claim.evidence)
        if claim.source == ARTISAN_STATED:
            if len(quote) < 3:
                findings.append(f"{field} evidence is shorter than 3 characters")
            elif not _contains_words(transcript, quote):
                findings.append(f"{field} evidence is not a quote from the transcript")
        elif not quote or quote not in attributes:
            findings.append(f"{field} evidence must equal a confirmed attribute")
        for number in _missing_numbers(claim.text, quote):
            findings.append(f"{field} number {number} is missing from its evidence")

    sentences = [text for part in _SENTENCE_BREAK.split(content.story) if (text := _sentence_text(part))]
    for index, sentence in enumerate(sentences, start=1):
        if sentence not in claims:
            findings.append(f"story sentence {index} does not match a claim")

    for field, text in fields:
        phrases = _phrases(_term_form(text))
        for name, term in _BLOCKED_TERMS:
            if any(_contains_term(words, term) for words in phrases):
                findings.append(f"{field} contains blocked term: {name}")
    for number in _missing_numbers(content.title, transcript):
        findings.append(f"title number {number} is missing from the transcript")

    return Report(not findings, tuple(findings))
