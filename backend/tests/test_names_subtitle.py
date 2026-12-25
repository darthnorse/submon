import json

import pytest
from lingua import Language

from submon.names.subtitle import SubtitleName, parse_subtitle, suggest_name
from submon.names.tags import (
    VARIANTS,
    display_name,
    form_of,
    known_languages,
    normalize,
    region_from_title,
)

FORMS = ("full", "sdh", "forced")


def read(tail: str) -> SubtitleName:
    return parse_subtitle(f"Film{tail}.srt", ["Film.mkv"])


@pytest.mark.parametrize(
    ("tag", "expected"),
    [
        ("en", "en"),
        ("eng", "en"),
        ("spa", "es"),
        ("ger", "de"),
        ("deu", "de"),
        ("fre", "fr"),
        ("no", "nb"),
        ("nor", "nb"),
        ("nob", "nb"),
        ("nn", "nn"),
        ("nno", "nn"),
        ("es-MX", "es-419"),
        ("es-US", "es-419"),
        ("es-AR", "es-419"),
        ("es_419", "es-419"),
        ("es-es", "es-ES"),
        ("pt-BR", "pt-BR"),
        ("pob", "pt-BR"),
        ("pt-AO", "pt"),
        ("fr-CA", "fr-CA"),
        ("fr-BE", "fr"),
        ("en-US", "en"),
        ("de-AT", "de"),
        ("zh-TW", "zh-Hant"),
        ("zh-HK", "zh-Hant"),
        ("zh-MO", "zh-Hant"),
        ("zh-CN", "zh-Hans"),
        ("zh-SG", "zh-Hans"),
        ("zh-Hans-HK", "zh-Hans"),
        ("chi", "zh"),
        ("sr-Latn", "sr"),
        ("sr-Cyrl", "sr"),
        ("fil", "tl"),
        ("yue", "yue"),
        ("haw", "haw"),
        ("und", None),
        ("mul", None),
        ("zxx", None),
        ("", None),
        ("xx", None),
        ("English", None),
        ("\udcff", None),
    ],
)
def test_normalize(tag: str, expected: str | None) -> None:
    assert normalize(tag) == expected


def test_detector_codes_survive_normalize() -> None:
    codes = {language.iso_code_639_1.name.lower() for language in Language.all()} - {"no"}
    assert {code: normalize(code) for code in codes} == {code: code for code in codes}
    assert codes <= set(known_languages())


@pytest.mark.parametrize(
    ("language", "title", "expected"),
    [
        ("es", "Latin American", "es-419"),
        ("es", "Español (Latinoamérica)", "es-419"),
        ("es", "Spanish [es-MX]", "es-419"),
        ("es", "Castellano", "es-ES"),
        ("es", "European Spanish", "es-ES"),
        ("es", "Spain and Latin America", "es"),
        ("es", "Commentary", "es"),
        ("es", None, "es"),
        ("pt", "Português (Brasil)", "pt-BR"),
        ("fr", "Français canadien", "fr-CA"),
        ("zh", "Chinese (Traditional)", "zh-Hant"),
        ("zh", "简体中文", "zh-Hans"),
        ("en", "Brazilian", "en"),
        ("es-ES", "Latin American", "es-ES"),
    ],
)
def test_region_from_title(language: str, title: str | None, expected: str) -> None:
    assert region_from_title(language, title) == expected


@pytest.mark.parametrize(
    ("title", "forced", "hearing_impaired", "expected"),
    [
        (None, False, False, "full"),
        (None, True, False, "forced"),
        (None, False, True, "sdh"),
        (None, True, True, "forced"),
        ("Signs & Songs", False, False, "forced"),
        ("Forced", False, True, "forced"),
        ("Dialogue + Signs", False, False, "full"),
        ("English SDH", False, False, "sdh"),
        ("English (CC)", False, False, "sdh"),
        ("English [HI]", False, False, "sdh"),
        ("Hearing Impaired", False, False, "sdh"),
        ("English (Non-SDH)", False, False, "full"),
        ("Hi", False, False, "full"),
        ("Director's commentary", False, False, "full"),
    ],
)
def test_form_of(title: str | None, forced: bool, hearing_impaired: bool, expected: str) -> None:
    assert form_of(title, forced=forced, hearing_impaired=hearing_impaired) == expected


@pytest.mark.parametrize(
    ("tag", "expected"),
    [
        ("es", "Spanish, region unknown"),
        ("es-419", "Latin American Spanish"),
        ("pt-BR", "Brazilian Portuguese"),
        ("zh-Hant", "Traditional Chinese"),
        ("sv", "Swedish"),
        ("el", "Greek"),
        ("km", "Khmer"),
        ("ms", "Malay"),
        ("yue", "Cantonese"),
        ("qqq", "qqq"),
    ],
)
def test_display_name(tag: str, expected: str) -> None:
    assert display_name(tag) == expected


@pytest.mark.parametrize(
    ("tail", "language"),
    [
        (".en", "en"),
        (".eng", "en"),
        (".English", "en"),
        (".sv", "sv"),
        (".swe", "sv"),
        (".Svenska", "sv"),
        (".es", "es"),
        (".Español", "es"),
        (".ESPANOL", "es"),
        (".es-419", "es-419"),
        (".es_419", "es-419"),
        (".es-ES", "es-ES"),
        (".es-LA", "es-419"),
        (".pt-BR", "pt-BR"),
        (".pt_BR", "pt-BR"),
        (" [pt-BR]", "pt-BR"),
        ("_en", "en"),
        ("-en", "en"),
        (" (English)", "en"),
        (".pob", "pt-BR"),
        (".nob", "nb"),
        (".Norwegian", "nb"),
        (".Norsk Bokmål", "nb"),
        (".zh-TW", "zh-Hant"),
        (".zh-Hans", "zh-Hans"),
        (".chs", "zh-Hans"),
        (".简体中文", "zh-Hans"),
        (".fr-CA", "fr-CA"),
        (".French (Canadian)", "fr-CA"),
        (".Brazilian Portuguese", "pt-BR"),
        (".Latin American Spanish", "es-419"),
        (".Spanish.Latin", "es-419"),
        (".spa.latino", "es-419"),
        (".Latin", "la"),
        (".ja", "ja"),
        (".日本語", "ja"),
        (".ar", "ar"),
        (".العربية", "ar"),
        (".Ελληνικά", "el"),
        (".sr-Latn", "sr"),
        (".en.eng", "en"),
        (".es.es-419", "es-419"),
        (".haw", "haw"),
        (".1080p.WEB-DL.x264-GRP.en", "en"),
        (".en.default", "en"),
        (".sub.en", "en"),
    ],
)
def test_language_in_a_name(tail: str, language: str) -> None:
    result = read(tail)
    assert (result.match, result.video, result.language) == ("exact", "Film.mkv", language)


@pytest.mark.parametrize(
    ("tail", "unread"),
    [
        ("", ()),
        (".xx", ("xx",)),
        (".1080p.WEB", ("1080p", "WEB")),
        (".x264-SE", ("x264", "SE")),
        (".The.Man", ("The", "Man")),
        (".DV.HDR", ("DV", "HDR")),
        (".SE.1080p", ("SE", "1080p")),
        (".Canadian", ("Canadian",)),
        (".sub.dub.default", ()),
        (".en.es", ("en", "es")),
        (".English.Svenska", ("English", "Svenska")),
        (".pt.br", ("pt", "br")),
    ],
)
def test_name_without_a_language(tail: str, unread: tuple[str, ...]) -> None:
    result = read(tail)
    assert (result.language, result.unread) == (None, unread)


@pytest.mark.parametrize(
    ("tail", "language", "form"),
    [
        (".en.sdh", "en", "sdh"),
        (".en.cc", "en", "sdh"),
        (".en.hi", "en", "sdh"),
        (".en-hi", "en", "sdh"),
        (".en-cc", "en", "sdh"),
        (".English.Hearing Impaired", "en", "sdh"),
        (".hi", "hi", "full"),
        (".hi.forced", "hi", "forced"),
        (".hi.hi", "hi", "sdh"),
        (".en.forced", "en", "forced"),
        (".spa.forced", "es", "forced"),
        (".en.forced.hi", "en", "forced"),
        (".forced", None, "forced"),
        (".cc", None, "sdh"),
        (".non.forced", "non", "forced"),
        (".en.non-sdh", "en", "full"),
    ],
)
def test_form_in_a_name(tail: str, language: str | None, form: str) -> None:
    result = read(tail)
    assert (result.language, result.form) == (language, form)


@pytest.mark.parametrize(
    ("name", "videos", "match", "video", "language"),
    [
        ("The English Patient.srt", ["The English Patient.mkv"], "exact", "The English Patient.mkv", None),
        ("Alien 3.en.srt", ["Alien.mkv", "Alien 3.mkv"], "exact", "Alien 3.mkv", "en"),
        ("alien.EN.SRT", ["Alien.mkv", "Alien 3.mkv"], "exact", "Alien.mkv", "en"),
        ("Cafe\u0301.fr.srt", ["Café.mkv"], "exact", "Café.mkv", "fr"),
        ("Die.Hard.DVDRip.srt", ["Die Hard (1988).mkv"], "possible", "Die Hard (1988).mkv", None),
        ("Die.Hard.DVDRip.srt", ["Die Hard (1988).mkv", "Heat.mkv"], "none", None, None),
        ("Alienation.en.srt", ["Alien.mkv", "Heat.mkv"], "none", None, None),
        ("Film.en.srt", [], "none", None, None),
        (".srt", ["Film.mkv"], "possible", "Film.mkv", None),
    ],
)
def test_matching(name: str, videos: list[str], match: str, video: str | None, language: str | None) -> None:
    result = parse_subtitle(name, videos)
    assert (result.match, result.video, result.language) == (match, video, language)


def test_undecodable_names_do_not_raise() -> None:
    result = parse_subtitle("Film\udcff.en.\udcfe.srt", ["Film\udcff.mkv"])
    assert (result.match, result.language, result.unread) == ("exact", "en", ("\udcfe",))
    json.dumps([result.video, result.unread])
    assert form_of("\udcff", forced=False, hearing_impaired=False) == "full"
    assert region_from_title("es", "\udcff Latino") == "es-419"


def test_suggest_name() -> None:
    assert suggest_name("Die Hard (1988)", "es", "forced", ".srt") == "Die Hard (1988).es.forced.srt"
    assert suggest_name("Die Hard (1988).mkv", "en", "full", ".ass") == "Die Hard (1988).en.ass"
    assert suggest_name("Mr. Smith", "en", "sdh", ".srt") == "Mr. Smith.en.sdh.srt"


@pytest.mark.parametrize("form", FORMS)
def test_suggested_names_read_back(form: str) -> None:
    tags = known_languages() + [tag for variants in VARIANTS.values() for tag in variants]
    for video in ("Film (2001).mkv", "The English Patient.mkv"):
        for tag in tags:
            name = suggest_name(video, tag, form, ".srt")
            assert parse_subtitle(name, [video]) == SubtitleName("exact", video, tag, form, ()), name
