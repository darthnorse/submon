from submon.kinds import Form, HearingImpaired
from submon.language import Reason as LanguageReason
from submon.profiles.model import Facts, Outcome, Policy, Reason, Rule, Status, Sub, base_of

_FORMS = {
    HearingImpaired.ACCEPT: (Form.FULL, Form.SDH),
    HearingImpaired.REQUIRE: (Form.SDH,),
    HearingImpaired.REJECT: (Form.FULL,),
}
_ORDER = list(Reason)
_MAY_BE_PRESENT = (Reason.FORMAT_UNKNOWN, Reason.LANGUAGE_UNKNOWN)


def evaluate(facts: Facts, policy: Policy) -> tuple[Outcome, ...]:
    """One outcome for each rule, in the order of the rules."""
    return tuple(_evaluate(facts, rule, policy) for rule in policy.rules)


def _evaluate(facts: Facts, rule: Rule, policy: Policy) -> Outcome:
    if rule.unless_audio:
        if not facts.read:
            return Outcome(Status.UNKNOWN, Reason.NOT_READ, None)
        if any(language and base_of(language) == rule.language for language in facts.audio):
            return Outcome(Status.NOT_NEEDED, Reason.AUDIO, None)
        if None in facts.audio:
            return Outcome(Status.UNKNOWN, Reason.AUDIO_UNKNOWN, None)

    checked = [(sub, _check(sub, rule, policy)) for sub in facts.subs if facts.read or sub.external]
    present = [sub for sub, reason in checked if reason is Reason.PRESENT]
    for choice in rule.choices:
        if sources := {sub.external for sub in present if sub.language == choice}:
            if len(sources) == 2:
                return Outcome(Status.BOTH, Reason.PRESENT, choice)
            return Outcome(Status.EXTERNAL if True in sources else Status.EMBEDDED, Reason.PRESENT, choice)

    if not facts.read:
        return Outcome(Status.UNKNOWN, Reason.NOT_READ, None)
    closest = min((reason for _, reason in checked), key=_ORDER.index, default=Reason.NONE)
    return Outcome(Status.UNKNOWN if closest in _MAY_BE_PRESENT else Status.MISSING, closest, None)


def _check(sub: Sub, rule: Rule, policy: Policy) -> Reason:
    """`PRESENT` when the subtitle satisfies the rule, else what keeps it from doing so."""
    refused = _refusal(sub, policy)
    if sub.language is None:
        too_short = sub.reason == LanguageReason.TOO_SHORT
        return Reason.NONE if refused or too_short else Reason.LANGUAGE_UNKNOWN
    if base_of(sub.language) != rule.language:
        return Reason.NONE
    if refused:
        return refused
    if sub.language not in rule.choices:
        return Reason.REGION_UNKNOWN if sub.language == rule.language else Reason.OTHER_VARIANT
    if sub.is_text is None and not (policy.count_text and policy.count_picture):
        return Reason.FORMAT_UNKNOWN
    return Reason.PRESENT


def _refusal(sub: Sub, policy: Policy) -> Reason | None:
    """Why the policy does not count this subtitle, whatever its language."""
    if sub.form == Form.FORCED:
        return Reason.FORCED_ONLY
    if sub.form not in _FORMS[policy.hearing_impaired]:
        wants_it = policy.hearing_impaired == HearingImpaired.REQUIRE
        return Reason.NOT_HEARING_IMPAIRED if wants_it else Reason.HEARING_IMPAIRED_ONLY
    if sub.is_text is False and not policy.count_picture:
        return Reason.PICTURE_ONLY
    if sub.is_text is True and not policy.count_text:
        return Reason.TEXT_ONLY
    return None
