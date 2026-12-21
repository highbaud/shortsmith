"""Curated person and brand mention finding in transcript words."""

from __future__ import annotations

from shortsmith.rendering.mentions import (
    KNOWN_BRANDS,
    find_person_mentions,
    mention_time,
)


def _words(*texts: str) -> list[dict]:
    return [{"text": t, "start": float(i), "end": i + 0.5} for i, t in enumerate(texts)]


def test_mention_time_returns_start_of_first_match():
    assert mention_time(_words("the", "ripple", "ripple"), "ripple") == 1.0


def test_mention_time_matches_multiword_phrase_at_first_word_start():
    assert mention_time(_words("say", "western", "union", "now"), "western union") == 1.0


def test_mention_time_near_miss_returns_none():
    assert mention_time(_words("western", "onion"), "western union") is None
    assert mention_time(_words("rippled", "ripples"), "ripple") is None


def test_mention_time_phrase_longer_than_words_returns_none():
    assert mention_time(_words("western"), "western union") is None
    assert mention_time([], "ripple") is None


def test_mention_time_ignores_case_punctuation_and_possessives():
    assert mention_time(_words("so", "Gensler's,"), "gensler") == 1.0
    assert mention_time(_words("so", "(Gensler)."), "gensler") == 1.0
    assert mention_time(_words("so", "Gensler\u2019s"), "gensler") == 1.0


def test_mention_time_keeps_apostrophe_inside_names():
    assert mention_time(_words("Kevin", "O'Leary"), "o'leary") == 1.0


def test_mention_time_accepts_whisperx_word_key():
    assert mention_time([{"word": "Ripple", "start": 4.0, "end": 5.0}], "ripple") == 4.0


def test_not_after_rejects_match_following_a_blocked_token():
    words = _words("Barron", "Trump", "then", "Trump")
    assert mention_time(words, "trump", not_after=frozenset({"barron"})) == 3.0
    assert mention_time(words[:2], "trump", not_after=frozenset({"barron"})) is None


def test_cased_only_requires_capital_or_first_name_before():
    assert (
        mention_time(_words("a", "sailor"), "sailor", cased_only=True, first_name="michael") is None
    )
    assert (
        mention_time(_words("a", "Sailor"), "sailor", cased_only=True, first_name="michael") == 1.0
    )
    assert (
        mention_time(_words("michael", "sailor"), "sailor", cased_only=True, first_name="michael")
        == 1.0
    )


def test_find_person_mentions_full_name_returns_name_role_and_time():
    assert find_person_mentions(_words("hi", "Brad", "Garlinghouse", "said")) == [
        ("Brad Garlinghouse", "CEO, Ripple", 1.0),
    ]


def test_find_person_mentions_alias_counts():
    assert find_person_mentions(_words("then", "Saylor", "spoke")) == [
        ("Michael Saylor", "Chairman, MicroStrategy", 1.0),
    ]


def test_find_person_mentions_uses_earliest_of_alias_and_full_name():
    assert find_person_mentions(_words("buffett", "and", "Warren", "Buffett"))[0][2] == 0.0


def test_find_person_mentions_orders_by_first_mention_time():
    result = find_person_mentions(_words("Elon", "Musk", "met", "Jeff", "Bezos"))
    assert [(n, t) for n, _, t in result] == [("Elon Musk", 0.0), ("Jeff Bezos", 3.0)]


def test_find_person_mentions_trump_alias_skips_family_members():
    assert find_person_mentions(_words("Barron", "Trump", "spoke")) == []
    assert find_person_mentions(_words("President", "Trump")) == [
        ("Donald Trump", "President of the United States", 1.0),
    ]


def test_find_person_mentions_asr_variant_needs_capital_or_first_name():
    assert find_person_mentions(_words("the", "sailor", "said")) == []
    assert find_person_mentions(_words("the", "Sailor", "said")) == [
        ("Michael Saylor", "Chairman, MicroStrategy", 1.0),
    ]
    assert find_person_mentions(_words("michael", "sailor")) == [
        ("Michael Saylor", "Chairman, MicroStrategy", 1.0),
    ]


def test_find_person_mentions_empty_and_unrelated_transcripts():
    assert find_person_mentions([]) == []
    assert find_person_mentions(_words("nothing", "to", "see")) == []


def test_known_brands_map_tickers_to_display_names():
    assert KNOWN_BRANDS["xrp"] == "Ripple"
    assert KNOWN_BRANDS["usdc"] == "Circle"
    assert "swift" not in KNOWN_BRANDS
