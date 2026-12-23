"""Sort a message into a category with fixed phrase rules. Free, repeatable and easy to explain.

Only the message counts. A message that matches nothing, matches both kinds of work, or reads like a
sales pitch goes to Manual Review. The rules never disqualify anyone.
"""
import re

RULES_VERSION = "rules-1"
MAX_SIGNALS = 5
JOB, PROJECT, NETWORKING, REVIEW, DISQUALIFIED = (
    "Job offer", "Paid project", "Networking", "Manual Review", "Disqualified")

PHRASES = {
    JOB: [
        r"(?:we are|we're|i'm|i am|are|is|currently|actively|now) hiring", r"hiring (?:for|a|an|manager|team|process)",
        r"job (?:offer|opening|opportunity|role|position|description|interview)",
        r"(?:open|new|remote|senior|junior|engineering|developer|engineer|permanent) (?:role|position|vacancy)s?",
        r"(?:role|position|vacancy) (?:at|with|in|on|for|as)", r"vacanc(?:y|ies)", r"full[- ]time", r"part[- ]time",
        r"(?:invite you|schedule|arrange|set up|book)[^.!?\n]{0,30} interview", r"interview (?:you )?for (?:a|an|the|our) [^.!?\n]{0,40}(?:role|position|job|team)",
        r"recruit(?:er|ing|ment)", r"talent (?:partner|acquisition|team)", r"join (?:our|the|my) (?:[a-z]+ )?(?:team|company|startup)",
        r"your (?:cv|resume|r\u00e9sum\u00e9)", r"notice period", r"salary", r"internship", r"employment",
    ],
    PROJECT: [
        r"freelanc(?:e|er|ers|ing)", r"(?:paid|client|consulting|short[- ]term|one[- ]off|contract) (?:project|work|gig|engagement|basis)",
        r"contract(?:or|ors|ing)", r"consult(?:ing|ant|ancy)", r"(?:hourly|daily|day|project) rates?", r"your rates?",
        r"(?:a|your) quote", r"how much (?:do|would|will|does) (?:you|it|this|that)", r"(?:our|my|a|the) budget", r"budget (?:is|of)",
        r"(?:statement|scope) of work", r"retainer", r"hire you (?:for|to) (?:a|an|our|this|my|build|develop|create|help)",
        r"(?:need|looking for|want) (?:a|an|some|someone|somebody|your)(?: [a-z]+)? ?(?:developer|engineer|help|to build|who can build|to automate)",
    ],
    NETWORKING: [
        r"(?:love|like|happy|great|good|nice|want|wanted|wanting) to (?:connect|chat|meet|catch up)", r"let's (?:connect|chat)",
        r"networking", r"coffee", r"(?:quick|virtual) chat", r"pick your brain", r"(?:your|some|any|career) advice", r"mentor(?:ship|ing)?",
        r"collaborat(?:e|ion|ing|or)", r"open[- ]source", r"podcast", r"meet[- ]?up", r"guest (?:speaker|post)", r"(?:speak|talk) at",
        r"(?:enjoyed|loved|liked|read) your (?:[a-z]+ )?(?:work|blog|post|article|talk|portfolio|project|write[- ]up)s?",
        r"learn(?:ed|ing)? from (?:you|your)", r"how (?:did|do) you", r"(?:your|some) feedback", r"community",
    ],
}
# Common in job adverts too, so these only count when nothing else matched.
WEAK_PROJECT = [r"(?:can|could|would) you (?:please )?(?:build|develop|create|design|automate|integrate|fix|set up)",
                r"(?:build|develop|create|design|automate|integrate|fix) (?:a|an|our|my|us|me|some)"]
# Marketing aimed at me. Employers also "offer" things, so nearby employment words cancel the match.
EMPLOYER_WORDS = r"(?:salary|pay|compensation|benefits|equity|visa|relocation|stipend|role|position|job|interview|internship|contract|project)"
PITCH = re.compile(
    rf"\b(?:we (?:sell|offer|provide)|offer you|our (?:services|agency))\b(?![^.!?\n]{{0,60}}\b{EMPLOYER_WORDS}\b)"
    r"|\b(?:unsubscribe|mailing list|seo|backlinks?|guest posts? on your|lead generation|casino|crypto investment|"
    r"first page of google|rank (?:higher|your)|(?:boost|increase|grow) your (?:traffic|sales|ranking|revenue|followers|business))\b", re.I)
# A phrase counts only when nothing earlier in the same clause negates it.
NEGATION = re.compile(r"\b(?:not|no|never|without|don't|isn't|aren't|can't|won't)\b[^.,;:!?\n]{0,30}$", re.I)


def compiled(phrases):
    return re.compile(r"\b(?:" + "|".join(phrases) + r")\b", re.I)


PATTERNS = {category: compiled(phrases) for category, phrases in PHRASES.items()}
WEAK = compiled(WEAK_PROJECT)


def sort_message(message):
    # Same length as the original, so matches can be quoted exactly as they were written.
    text = message.replace("\u2019", "'")

    def quotes(pattern):
        found = [message[match.start():match.end()] for match in pattern.finditer(text)
                 if not NEGATION.search(text[:match.start()])]
        return list(dict.fromkeys(found))

    def decision(category, reason, signals=()):
        return {"category": category, "reason_code": reason, "signals": list(signals)[:MAX_SIGNALS],
                "rules_version": RULES_VERSION}

    pitch = PITCH.search(text)
    if pitch:
        return decision(REVIEW, "possible_pitch", [message[pitch.start():pitch.end()]])
    found = {category: quotes(pattern) for category, pattern in PATTERNS.items()}
    if found[JOB] and found[PROJECT]:
        return decision(REVIEW, "mixed_signals", found[JOB][:3] + found[PROJECT][:2])
    # People add "happy to connect" to offers of work, so work outranks networking.
    for category in (JOB, PROJECT, NETWORKING):
        if found[category]:
            return decision(category, "matched_phrases", found[category])
    weak = quotes(WEAK)
    return decision(PROJECT, "matched_phrases", weak) if weak else decision(REVIEW, "no_match")
