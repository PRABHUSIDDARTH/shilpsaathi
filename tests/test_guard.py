import subprocess
import sys
from pathlib import Path

import pytest

from shilpsaathi.gate.content import ARTISAN_STATED, IMAGE_OBSERVED, Claim, ListingContent
from shilpsaathi.guard import Evidence, check_listing
from shilpsaathi.guard.eval import evaluate

ROOT = Path(__file__).resolve().parents[1]


def listing(*claims, title="Ginger basket", story=None):
    if story is None:
        story = " ".join(claim.text for claim in claims)
    return ListingContent("Synthetic maker", title, story, 100, 100, claims)


def test_normalization_story_boundaries_and_confirmed_attribute():
    content = listing(
        Claim("The café tray is 10.5 cm.", ARTISAN_STATED, "CAFE\u0301 tray   is 10.5 cm"),
        Claim("It is red!", IMAGE_OBSERVED, "  RED "),
        Claim("I wove it?", ARTISAN_STATED, "I wove it"),
        Claim("It has a rim।", IMAGE_OBSERVED, "rim"),
        story="THE CAFE\u0301 TRAY IS 10.5 CM! It is red\nI wove it? It has a rim।",
        title="10.5 cm ginger tray",
    )
    evidence = Evidence("I wove it. The Café tray\nis 10.5 cm.", ("red", "rim"))
    report = check_listing(content, evidence)
    assert report.passed and report.findings == ()


@pytest.mark.parametrize(("source", "quote", "transcript", "attributes"), [
    (ARTISAN_STATED, "", "It is red.", ()),
    (ARTISAN_STATED, "  ", "It is red.", ()),
    (ARTISAN_STATED, "It", "It is red.", ()),
    (ARTISAN_STATED, "red", "It is colored.", ("red",)),
    (ARTISAN_STATED, "கலம்", "கலமா", ()),
    (IMAGE_OBSERVED, "red", "It is red.", ("dark red",)),
    (IMAGE_OBSERVED, "", "", ("",)),
])
def test_invalid_claim_evidence_is_reported(source, quote, transcript, attributes):
    report = check_listing(listing(Claim("It is red.", source, quote)), Evidence(transcript, attributes))
    assert not report.passed
    assert any("evidence" in finding for finding in report.findings)


def test_every_story_sentence_needs_a_claim():
    claim = Claim("I weave at home.", ARTISAN_STATED, "weave at home")
    content = listing(claim, story="I weave at home. I also teach!")
    report = check_listing(content, Evidence("I weave at home. I also teach!"))
    assert not report.passed
    assert any("story" in finding for finding in report.findings)


@pytest.mark.parametrize(("term", "field"), [
    ("GI", "title"), ("SILK   MARK", "story"), ("natural dye", "claim"),
    ("புவிசார் குறியீடு", "claim"), ("பழமையான", "title"),
])
def test_blocked_terms_are_rejected_even_when_sourced(term, field):
    text = f"I make {term} baskets."
    claim = Claim(text if field != "title" else "I make baskets.", ARTISAN_STATED, "I make")
    fields = {"title": text} if field == "title" else {"story": text} if field == "story" else {}
    report = check_listing(listing(claim, **fields), Evidence(f"I make baskets. {text}"))
    assert not report.passed
    assert any("blocked term" in finding for finding in report.findings)


@pytest.mark.parametrize("term", [
    "ＧＩ", "G.I.", "g.i", "certi​fied", "certi­fied", "world class", "world–class",
    "eco friendly", "BEST",
])
def test_blocked_terms_cannot_hide_behind_spelling(term):
    text = f"I make {term} baskets."
    report = check_listing(listing(Claim(text, ARTISAN_STATED, "I make")), Evidence("I make baskets"))
    assert any("blocked term" in finding for finding in report.findings)


@pytest.mark.parametrize("term", [
    "natural dyes", "organically", "certification", "certificated", "authenticity",
    "heritages", "bestselling", "royally", "handloom-marked", "dyed naturally",
    "naturally dyed", "Silk-Marked", "பாரம்பரியமான", "பாரம்பரியம்", "பழமையானது",
    "இயற்கைச் சாயங்கள்", "சான்றளிக்கப்பட்டது", "புவிசார் குறியீட்டுடன்", "அசலான",
])
def test_inflected_blocked_terms_are_rejected(term):
    text = f"I make {term} baskets."
    report = check_listing(listing(Claim(text, ARTISAN_STATED, "I make")), Evidence("I make baskets"))
    assert any("blocked term" in finding for finding in report.findings), term


@pytest.mark.parametrize("word", [
    "ginger", "gift", "girl", "giant", "bestow", "Gita", "dyer", "naturalist",
    "அரசு",  # government, not "royal"
    "hand-dyed natural cotton",
])
def test_innocent_words_are_not_blocked(word):
    text = f"I make {word} baskets."
    claim = Claim(text, ARTISAN_STATED, f"I make {word} baskets")
    report = check_listing(listing(claim, title="Basket"), Evidence(text))
    assert report.passed, report.findings


def test_a_term_does_not_join_words_from_two_sentences():
    claims = (Claim("The cotton is natural.", ARTISAN_STATED, "cotton is natural"),
              Claim("Dyed by hand.", ARTISAN_STATED, "Dyed by hand"))
    report = check_listing(listing(*claims, title="Saree"),
                           Evidence("The cotton is natural. Dyed by hand."))
    assert report.passed, report.findings


def test_a_blocked_finding_names_the_listed_term():
    claim = Claim("It is royally made.", ARTISAN_STATED, "royally made")
    report = check_listing(listing(claim), Evidence("It is royally made."))
    assert report.findings == ("story contains blocked term: royal",
                               "claim 1 contains blocked term: royal")


@pytest.mark.parametrize(("quote", "message"), [
    ("It", "claim 1 evidence is shorter than 3 characters"),
    ("blue basket", "claim 1 evidence is not a quote from the transcript"),
])
def test_the_evidence_finding_says_what_is_wrong(quote, message):
    report = check_listing(listing(Claim("It is red.", ARTISAN_STATED, quote)),
                           Evidence("It is red."))
    assert report.findings == (message,)


def test_blocked_term_folding_keeps_whole_words():
    claim = Claim("I use ginger dye.", ARTISAN_STATED, "ginger dye")
    assert check_listing(listing(claim), Evidence("I use ginger dye")).passed


def test_numbers_must_appear_in_the_respective_evidence():
    content = listing(
        Claim("The bowl is 12 cm.", ARTISAN_STATED, "112 cm"),
        Claim("The rim is 2 cm.", IMAGE_OBSERVED, "2.5 cm"),
        title="3 cm bowl",
    )
    report = check_listing(content, Evidence("A 30 cm bowl and a 112 cm bowl.", ("2.5 cm",)))
    assert not report.passed
    assert sum("number" in finding for finding in report.findings) == 3


def test_planted_errors_and_clean_controls():
    assert evaluate() == (13, 13, 0, 5)
    result = subprocess.run(
        [sys.executable, "-m", "shilpsaathi.guard.eval"],
        cwd=ROOT, check=True, capture_output=True, text=True,
    )
    assert "100%" in result.stdout and "0%" in result.stdout
