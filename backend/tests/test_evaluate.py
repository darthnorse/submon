import random
import subprocess
import sys
from dataclasses import replace

import pytest

from submon.db import models
from submon.kinds import CoverageStatus, HearingImpaired
from submon.profiles.evaluate import evaluate, what_matters
from submon.profiles.model import CoverageReason, Facts, Outcome, Policy, PolicyError, Rule, Status, Sub

ENGLISH, SWEDISH = Rule("en", ("en",)), Rule("sv", ("sv",))
SPANISH = Rule("es", ("es-419", "es-ES"))
SWEDISH_UNLESS_AUDIO = replace(SWEDISH, unless_audio=True)
FAMILY = Policy((ENGLISH, SPANISH, SWEDISH))
PRESENT = {Status.EMBEDDED, Status.EXTERNAL, Status.BOTH}


def inside(language: str | None, form: str = "full", *, text: bool | None = True) -> Sub:
    return Sub(language, form, text, external=False, reason=None if language else "no_tag")


def beside(
    language: str | None, form: str = "full", *, text: bool | None = True, reason: str = "mixed"
) -> Sub:
    return Sub(language, form, text, external=True, reason=None if language else reason)


def facts(*subs: Sub, audio: tuple[str | None, ...] = ("en",), read: bool = True) -> Facts:
    return Facts(read, audio, subs)


def one(rule: Rule, *subs: Sub, **options: object) -> tuple[str, str, str | None]:
    (outcome,) = evaluate(facts(*subs), Policy((rule,), **options))  # type: ignore[arg-type]
    return outcome.status, outcome.reason, outcome.choice


CASES = [
    pytest.param(
        facts(inside("en"), beside("es-419"), beside("sv")),
        FAMILY,
        ["embedded present en", "external present es-419", "external present sv"],
        "3/3",
        id="all three",
    ),
    pytest.param(
        facts(inside("en"), inside("es"), inside("sv")),
        Policy((ENGLISH, Rule("es", ("es-419", "es-ES", "es")), SWEDISH)),
        ["embedded present en", "embedded present es", "embedded present sv"],
        "3/3",
        id="generic Spanish accepted",
    ),
    pytest.param(
        facts(inside("en"), inside("es-ES")),
        FAMILY,
        ["embedded present en", "embedded present es-ES", "missing none None"],
        "2/3",
        id="Spanish fallback",
    ),
    pytest.param(
        facts(inside("en", "forced"), inside("es-419"), inside("sv")),
        FAMILY,
        ["missing forced_only None", "embedded present es-419", "embedded present sv"],
        "2/3",
        id="English forced only",
    ),
    pytest.param(
        facts(inside("en"), inside("es-419"), audio=("en", "sv")),
        Policy((ENGLISH, SPANISH, SWEDISH_UNLESS_AUDIO)),
        ["embedded present en", "embedded present es-419", "not_needed audio None"],
        "2/2",
        id="Swedish audio",
    ),
    pytest.param(
        facts(inside("en"), inside("es-419"), inside("sv"), audio=(None,)),
        Policy((ENGLISH, SPANISH, SWEDISH_UNLESS_AUDIO)),
        ["embedded present en", "embedded present es-419", "unknown audio_unknown None"],
        "2/3",
        id="unknown audio",
    ),
    pytest.param(
        facts(inside("es-419", text=False)),
        Policy((SPANISH,)),
        ["embedded present es-419"],
        "1/1",
        id="picture accepted",
    ),
    pytest.param(
        facts(inside("es-419", text=False)),
        Policy((SPANISH,), count_picture=False),
        ["missing picture_only None"],
        "0/1",
        id="text required",
    ),
    pytest.param(
        facts(inside("en"), beside("en")),
        Policy((ENGLISH,)),
        ["both present en"],
        "1/1",
        id="both sources",
    ),
    pytest.param(
        facts(audio=(), read=False),
        FAMILY,
        ["unknown not_read None"] * 3,
        "0/3",
        id="old records left out",
    ),
]


@pytest.mark.parametrize(("found", "policy", "expected", "fraction"), CASES)
def test_cases_of_the_specification(found: Facts, policy: Policy, expected: list[str], fraction: str) -> None:
    outcomes = evaluate(found, policy)
    assert [f"{outcome.status} {outcome.reason} {outcome.choice}" for outcome in outcomes] == expected
    needed = [outcome for outcome in outcomes if outcome.status != Status.NOT_NEEDED]
    present = [outcome for outcome in needed if outcome.status in PRESENT]
    assert f"{len(present)}/{len(needed)}" == fraction


LATIN = Rule("es", ("es-419",))


@pytest.mark.parametrize(
    ("rule", "subs", "expected"),
    [
        (LATIN, [inside("es")], ("missing", "region_unknown", None)),
        (LATIN, [inside("es-ES")], ("missing", "other_variant", None)),
        (LATIN, [inside("es-ES"), inside("es")], ("missing", "region_unknown", None)),
        (Rule("es", ("es",)), [inside("es-419")], ("missing", "other_variant", None)),
        (SPANISH, [inside("es-ES")], ("embedded", "present", "es-ES")),
        (SPANISH, [inside("es-ES"), beside("es-419")], ("external", "present", "es-419")),
        (
            Rule("es", ("es-ES", "es-419")),
            [inside("es-ES"), beside("es-419")],
            ("embedded", "present", "es-ES"),
        ),
        (SPANISH, [inside("es-419"), beside("es-419"), beside("es-ES")], ("both", "present", "es-419")),
    ],
)
def test_variants(rule: Rule, subs: list[Sub], expected: tuple[str, str, str | None]) -> None:
    assert one(rule, *subs) == expected


def test_nothing_there_and_only_forced() -> None:
    assert one(ENGLISH) == ("missing", "none", None)
    assert one(ENGLISH, inside("sv")) == ("missing", "none", None)
    assert one(ENGLISH, inside("en", "forced"), beside("en", "forced")) == ("missing", "forced_only", None)


def test_unread_video_keeps_what_files_beside_it_prove() -> None:
    unknown = Outcome(Status.UNKNOWN, CoverageReason.NOT_READ, None)
    assert evaluate(facts(audio=(), read=False), FAMILY) == (unknown,) * 3
    found = facts(beside("en"), beside("sv", "forced"), audio=(), read=False)
    assert evaluate(found, FAMILY) == (
        Outcome(Status.EXTERNAL, CoverageReason.PRESENT, "en", (beside("en"),)), unknown, unknown,
    )  # fmt: skip


@pytest.mark.parametrize(
    ("subs", "expected"),
    [
        ([inside("es")], "embedded present es"),
        ([inside("es"), beside("es")], "both present es"),
        ([inside("es-419"), beside("es")], "embedded present es-419"),
        ([inside("es-ES")], "unknown not_read None"),
        ([inside("es", "forced")], "unknown not_read None"),
        ([inside(None)], "unknown not_read None"),
        ([inside("en")], "unknown not_read None"),
    ],
)
def test_tracks_seen_in_a_partly_read_video_are_proven(subs: list[Sub], expected: str) -> None:
    (outcome,) = evaluate(facts(*subs, read=False), Policy((Rule("es", ("es-419", "es")),)))
    assert f"{outcome.status} {outcome.reason} {outcome.choice}" == expected


def test_conditional_rule_of_a_partly_read_video() -> None:
    policy = Policy((SWEDISH_UNLESS_AUDIO,))
    for audio in ((), ("en",), (None,)):
        (outcome,) = evaluate(facts(beside("sv"), audio=audio, read=False), policy)
        assert outcome == Outcome(Status.UNKNOWN, CoverageReason.NOT_READ, None)
    (outcome,) = evaluate(facts(beside("sv"), audio=(None, "sv"), read=False), policy)
    assert outcome == Outcome(Status.NOT_NEEDED, CoverageReason.AUDIO, None, ("sv",))


@pytest.mark.parametrize(
    ("audio", "subs", "expected"),
    [
        (("es-419",), [], "not_needed audio"),
        (("es",), [inside("es-419")], "not_needed audio"),
        ((None, "es"), [], "not_needed audio"),
        ((None, "en"), [], "unknown audio_unknown"),
        ((None,), [inside("es-419")], "unknown audio_unknown"),
        (("en",), [], "missing none"),
        (("en",), [inside("es-419")], "embedded present"),
        ((), [], "missing none"),
    ],
)
def test_unless_audio(audio: tuple[str | None, ...], subs: list[Sub], expected: str) -> None:
    (outcome,) = evaluate(facts(*subs, audio=audio), Policy((replace(LATIN, unless_audio=True),)))
    assert f"{outcome.status} {outcome.reason}" == expected


def test_audio_does_not_matter_without_the_condition() -> None:
    (outcome,) = evaluate(facts(audio=("sv", None)), Policy((SWEDISH,)))
    assert outcome.status == Status.MISSING


@pytest.mark.parametrize(
    ("wanted", "forms", "expected"),
    [
        ("accept", ["sdh"], ("embedded", "present", "en")),
        ("accept", ["full"], ("embedded", "present", "en")),
        ("require", ["sdh"], ("embedded", "present", "en")),
        ("require", ["full"], ("missing", "not_hearing_impaired", None)),
        ("reject", ["sdh"], ("missing", "hearing_impaired_only", None)),
        ("reject", ["sdh", "full"], ("embedded", "present", "en")),
    ],
)
def test_hearing_impaired(wanted: str, forms: list[str], expected: tuple[str, str, str | None]) -> None:
    subs = [inside("en", form) for form in forms]
    assert one(ENGLISH, *subs, hearing_impaired=HearingImpaired(wanted)) == expected


def test_only_the_accepted_kind_counts() -> None:
    picture, text = inside("en", text=False), beside("en")
    assert one(ENGLISH, picture, count_picture=False) == ("missing", "picture_only", None)
    assert one(ENGLISH, text, count_text=False) == ("missing", "text_only", None)
    assert one(ENGLISH, picture, text, count_picture=False) == ("external", "present", "en")


def test_format_submon_does_not_know() -> None:
    odd = inside("en", text=None)
    assert one(ENGLISH, odd) == ("embedded", "present", "en")
    for only in ({"count_text": False}, {"count_picture": False}):
        assert one(ENGLISH, odd, **only) == ("unknown", "format_unknown", None)
        assert one(SWEDISH, odd, **only) == ("missing", "none", None)
    assert one(ENGLISH, odd, beside("en"), count_picture=False) == ("external", "present", "en")


def test_unknown_subtitle_changes_only_missing_languages() -> None:
    before = evaluate(facts(inside("en"), inside("es")), FAMILY)
    after = evaluate(facts(inside("en"), inside("es"), beside(None)), FAMILY)
    assert [outcome.status for outcome in before] == ["embedded", "missing", "missing"]
    unknown = Outcome(Status.UNKNOWN, CoverageReason.LANGUAGE_UNKNOWN, None)
    assert after == (before[0], unknown, unknown)


@pytest.mark.parametrize(
    ("sub", "options", "status"),
    [
        (beside(None, reason="too_short"), {}, "missing"),
        (beside(None, "forced"), {}, "missing"),
        (beside(None, text=False), {"count_picture": False}, "missing"),
        (beside(None, "sdh"), {"hearing_impaired": HearingImpaired.REJECT}, "missing"),
        (beside(None, "full"), {"hearing_impaired": HearingImpaired.REQUIRE}, "missing"),
        (beside(None, "sdh"), {"hearing_impaired": HearingImpaired.REQUIRE}, "unknown"),
        (beside(None, text=None), {"count_picture": False}, "unknown"),
        (inside(None), {}, "unknown"),
    ],
)
def test_unknown_subtitle_counts_only_when_it_could_satisfy(
    sub: Sub, options: dict[str, object], status: str
) -> None:
    assert one(ENGLISH, sub, **options)[0] == status


def test_the_closest_reason_wins() -> None:
    policy = Policy((LATIN,), count_picture=False, hearing_impaired=HearingImpaired.REJECT)
    closest_first = [
        (beside("es-419"), CoverageReason.PRESENT),
        (beside("es-419", text=None), CoverageReason.FORMAT_UNKNOWN),
        (beside(None), CoverageReason.LANGUAGE_UNKNOWN),
        (beside("es"), CoverageReason.REGION_UNKNOWN),
        (beside("es-ES"), CoverageReason.OTHER_VARIANT),
        (beside("es-419", text=False), CoverageReason.PICTURE_ONLY),
        (beside("es-419", "sdh"), CoverageReason.HEARING_IMPAIRED_ONLY),
        (beside("es-419", "forced"), CoverageReason.FORCED_ONLY),
        (beside("en"), CoverageReason.NONE),
    ]
    for place, (_, reason) in enumerate(closest_first):
        (outcome,) = evaluate(facts(*(sub for sub, _ in closest_first[place:])), policy)
        assert outcome.reason == reason

    other_way = Policy((LATIN,), count_text=False, hearing_impaired=HearingImpaired.REQUIRE)
    text, plain, forced = beside("es-419", "sdh"), beside("es-419"), beside("es-419", "forced")
    assert evaluate(facts(text, plain, forced), other_way)[0].reason == CoverageReason.TEXT_ONLY
    assert evaluate(facts(plain, forced), other_way)[0].reason == CoverageReason.NOT_HEARING_IMPAIRED


def test_optional_rules_are_evaluated_the_same() -> None:
    found = facts(inside("en"))
    optional = Policy(tuple(replace(rule, required=False) for rule in FAMILY.rules))
    assert evaluate(found, optional) == evaluate(found, FAMILY)


def test_facts_are_sorted_and_without_duplicates() -> None:
    subs = (beside("sv"), inside(None), inside("en", text=None), inside("en"), inside(None), inside("en"))
    first = facts(*subs, audio=("sv", None, "en", "sv", None))
    second = facts(*reversed(subs), audio=(None, "en", "sv"))
    assert first == second
    assert first.key() == second.key()
    assert len(first.subs) == 4
    assert len(first.audio) == 3


def test_key_tells_facts_apart_and_never_changes() -> None:
    different = [
        facts(),
        facts(read=False),
        facts(audio=()),
        facts(audio=(None,)),
        facts(inside("en")),
        facts(beside("en")),
        facts(inside("en", "sdh")),
        facts(inside("en", text=False)),
        facts(inside("en", text=None)),
        facts(beside(None)),
        facts(beside(None, reason="too_short")),
    ]
    assert len({found.key() for found in different}) == len(different)
    assert (
        facts(inside("en"), beside(None), audio=(None, "en")).key()
        == "bd363522cf56b2526ae417aa0e6dd85857d4f67a5b2bc345de2e35d72300f413"
    )


@pytest.mark.parametrize(
    ("make", "code"),
    [
        (lambda: Rule("es", ()), "no_choices"),
        (lambda: Rule("es", ("es-419", "pt-BR")), "other_language"),
        (lambda: Rule("es", ("es-MX",)), "unknown_language"),
        (lambda: Rule("es-419", ("es-419",)), "unknown_language"),
        (lambda: Rule("zz", ("zz",)), "unknown_language"),
        (lambda: Policy((SPANISH, ENGLISH, LATIN)), "duplicate_language"),
        (lambda: Policy((ENGLISH,), count_text=False, count_picture=False), "nothing_counted"),
    ],
)
def test_senseless_policies_are_refused(make: object, code: str) -> None:
    with pytest.raises(PolicyError) as refused:
        make()  # type: ignore[operator]
    assert refused.value.code == code


def random_sub(rng: random.Random) -> Sub:
    language = rng.choice([None, "en", "sv", "es", "es-419", "es-ES", "ja"])
    form = rng.choice(["full", "full", "sdh", "forced"])
    reason = None if language else rng.choice(["too_short", "mixed"])
    return Sub(language, form, rng.choice([True, False, None]), rng.random() < 0.5, reason)


def random_policy(rng: random.Random) -> Policy:
    rules = [
        replace(rule, unless_audio=rng.random() < 0.3)
        for rule in (ENGLISH, rng.choice([SPANISH, LATIN, Rule("es", ("es", "es-419"))]), SWEDISH)
    ]
    count_text, count_picture = rng.choice([(True, True), (True, False), (False, True)])
    return Policy(tuple(rules), count_text, count_picture, rng.choice(list(HearingImpaired)))


def test_order_never_matters_and_adding_a_subtitle_never_loses_one() -> None:
    rng = random.Random(8)
    better = {Status.MISSING: 0, Status.UNKNOWN: 1} | dict.fromkeys(PRESENT, 2)
    seen = set()
    for _ in range(2_000):
        policy = random_policy(rng)
        subs = [random_sub(rng) for _ in range(rng.randrange(6))]
        audio = [rng.choice([None, "en", "sv", "es-419", "ja"]) for _ in range(rng.randrange(4))]
        read = rng.random() < 0.8
        before = evaluate(Facts(read, tuple(audio), tuple(subs)), policy)
        more = evaluate(Facts(read, tuple(audio), (*subs, random_sub(rng))), policy)
        rng.shuffle(subs)
        rng.shuffle(audio)
        assert evaluate(Facts(read, tuple(audio), tuple(subs)), policy) == before
        for old, new in zip(before, more, strict=True):
            seen.add(old.status)
            assert (
                (old.status in PRESENT) == (old.choice is not None) == (old.reason == CoverageReason.PRESENT)
            )
            if old.status == Status.NOT_NEEDED:
                assert new == old
            else:
                assert better[new.status] >= better[old.status]
        partly = evaluate(Facts(False, tuple(audio), tuple(subs)), policy)
        fully = evaluate(Facts(True, tuple(audio), tuple(subs)), policy)
        for part, full in zip(partly, fully, strict=True):
            assert part.status != Status.MISSING
            if part.status in PRESENT | {Status.NOT_NEEDED}:
                assert full == part
    assert seen == set(Status)


def test_the_database_stores_the_same_values_and_is_not_needed() -> None:
    assert Status is CoverageStatus is models.CoverageStatus
    assert models.HearingImpaired is HearingImpaired
    code = "import sys, submon.profiles.evaluate; sys.exit('sqlalchemy' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 0


def test_what_matters_decides_the_outcome() -> None:
    rng = random.Random(4)
    shared = 0
    for _ in range(40):
        policy = random_policy(rng)
        found: dict[object, set[Outcome]] = {}
        for _ in range(300):
            audio = [rng.choice(["en", "sv", "es-419", None]) for _ in range(rng.randrange(3))]
            subs = [random_sub(rng) for _ in range(rng.randrange(4))]
            given = Facts(rng.random() < 0.8, tuple(audio), tuple(subs))
            for rule, outcome in zip(policy.rules, evaluate(given, policy), strict=True):
                found.setdefault((rule, what_matters(given, rule)), set()).add(outcome)
        assert all(len(outcomes) == 1 for outcomes in found.values())
        shared += 300 * len(policy.rules) - len(found)
    assert shared > 1000
