from collections.abc import Hashable

from submon.kinds import Form, HearingImpaired, OnServer
from submon.language import DetectionReason
from submon.names.tags import base_of
from submon.profiles.model import CoverageReason, Facts, Outcome, Policy, Rule, Status, Sub

_FORMS = {
    HearingImpaired.ACCEPT: (Form.FULL, Form.SDH),
    HearingImpaired.REQUIRE: (Form.SDH,),
    HearingImpaired.REJECT: (Form.FULL,),
}
_ORDER = list(CoverageReason)
_MAY_BE_PRESENT = (
    CoverageReason.SERVER_WAITING,
    CoverageReason.FORMAT_UNKNOWN,
    CoverageReason.LANGUAGE_UNKNOWN,
)
_ON_SERVER = {
    OnServer.WAITING: CoverageReason.SERVER_WAITING,
    OnServer.WRONG_TIMING: CoverageReason.SERVER_WRONG_TIMING,
    OnServer.UNCONFIRMED: CoverageReason.SERVER_UNCONFIRMED,
    OnServer.WRONG_LANGUAGE: CoverageReason.SERVER_WRONG_LANGUAGE,
    OnServer.UNREADABLE: CoverageReason.SERVER_UNREADABLE,
}


def evaluate(facts: Facts, policy: Policy) -> tuple[Outcome, ...]:
    """One outcome for each rule, in the order of the rules."""
    return tuple(_evaluate(facts, rule, policy) for rule in policy.rules)


def what_matters(facts: Facts, rule: Rule) -> Hashable:
    """Equal for facts of which the rule makes the same under any one policy. Most differ only in subtitles
    of other languages."""
    subs = [sub for sub in facts.subs if sub.language is None or base_of(sub.language) == rule.language]
    return facts.read, facts.audio if rule.unless_audio else None, *subs


def _evaluate(facts: Facts, rule: Rule, policy: Policy) -> Outcome:
    if rule.unless_audio:
        spoken = [language for language in facts.audio if language and base_of(language) == rule.language]
        if spoken:
            return Outcome(Status.NOT_NEEDED, CoverageReason.AUDIO, None, tuple(spoken))
        if not facts.read:
            return Outcome(Status.UNKNOWN, CoverageReason.NOT_READ, None)
        if None in facts.audio:
            return Outcome(Status.UNKNOWN, CoverageReason.AUDIO_UNKNOWN, None)

    checked = [(sub, _check(sub, rule, policy)) for sub in facts.subs]
    present = [sub for sub, reason in checked if reason is CoverageReason.PRESENT]
    for choice in rule.choices:
        if by := tuple(sub for sub in present if sub.language == choice):
            sources = {sub.external for sub in by}
            one = Status.EXTERNAL if True in sources else Status.EMBEDDED
            return Outcome(Status.BOTH if len(sources) == 2 else one, CoverageReason.PRESENT, choice, by)

    if not facts.read:
        return Outcome(Status.UNKNOWN, CoverageReason.NOT_READ, None)
    closest = min((reason for _, reason in checked), key=_ORDER.index, default=CoverageReason.NONE)
    status = Status.UNKNOWN if closest in _MAY_BE_PRESENT else Status.MISSING
    waiting = tuple(sub for sub, reason in checked if reason is CoverageReason.SERVER_WAITING)
    return Outcome(status, closest, None, waits_for=waiting)


def _check(sub: Sub, rule: Rule, policy: Policy) -> CoverageReason:
    """`PRESENT` when the subtitle satisfies the rule, else what keeps it from doing so."""
    refused = _refusal(sub, policy)
    if sub.language is None and sub.on_server:
        waits = sub.on_server == OnServer.WAITING and not refused
        return CoverageReason.SERVER_WAITING if waits else CoverageReason.NONE
    if sub.language is None:
        too_short = sub.reason == DetectionReason.TOO_SHORT
        return CoverageReason.NONE if refused or too_short else CoverageReason.LANGUAGE_UNKNOWN
    if base_of(sub.language) != rule.language:
        return CoverageReason.NONE
    if refused:
        return refused
    if sub.language not in rule.choices:
        return (
            CoverageReason.REGION_UNKNOWN if sub.language == rule.language else CoverageReason.OTHER_VARIANT
        )
    if sub.is_text is None and not (policy.count_text and policy.count_picture):
        return CoverageReason.FORMAT_UNKNOWN
    if sub.on_server and sub.on_server != OnServer.RIGHT:
        return _ON_SERVER[OnServer(sub.on_server)]
    return CoverageReason.PRESENT


def _refusal(sub: Sub, policy: Policy) -> CoverageReason | None:
    """Why the policy does not count this subtitle, whatever its language."""
    if sub.form == Form.FORCED:
        return CoverageReason.FORCED_ONLY
    if sub.form not in _FORMS[policy.hearing_impaired]:
        wants_it = policy.hearing_impaired == HearingImpaired.REQUIRE
        return CoverageReason.NOT_HEARING_IMPAIRED if wants_it else CoverageReason.HEARING_IMPAIRED_ONLY
    if sub.is_text is False and not policy.count_picture:
        return CoverageReason.PICTURE_ONLY
    if sub.is_text is True and not policy.count_text:
        return CoverageReason.TEXT_ONLY
    return None
