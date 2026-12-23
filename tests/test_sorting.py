from pathlib import Path

import pytest

from inbound_desk.sorting import sort_message

LABELLED = [tuple(part.strip() for part in line.split("|", 1))
            for line in Path(__file__).with_name("messages.txt").read_text(encoding="utf-8").splitlines()
            if line and not line.startswith("#")]


def test_labelled_messages():
    wrong = [(expected, sort_message(message)["category"], message) for expected, message in LABELLED
             if sort_message(message)["category"] != expected]
    print(f"{len(LABELLED) - len(wrong)} of {len(LABELLED)} correct", *wrong, sep="\n")
    assert len(wrong) <= len(LABELLED) * .1
    # A miss may wait for me, but it must not land in the wrong category.
    assert [miss for miss in wrong if miss[1] != "Manual Review"] == []


@pytest.mark.parametrize(("message", "category", "reason"), [
    ("We are not hiring.", "Manual Review", "no_match"),
    ("We\u2019re hiring!", "Job offer", "matched_phrases"),
    ("FREELANCE WORK?", "Paid project", "matched_phrases"),
    ("Full-time or freelance, up to you", "Manual Review", "mixed_signals"),
    ("We offer SEO for your site", "Manual Review", "possible_pitch"),
    ("We offer a good salary for this role", "Job offer", "matched_phrases"),
    ("We're hiring and would love to connect", "Job offer", "matched_phrases"),
])
def test_rules(message, category, reason):
    result = sort_message(message)
    assert (result["category"], result["reason_code"]) == (category, reason)
    assert all(signal in message for signal in result["signals"])


def test_rules_never_disqualify():
    assert "Disqualified" not in {sort_message(message)["category"] for _, message in LABELLED}
