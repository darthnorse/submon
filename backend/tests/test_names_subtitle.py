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
        ("zh-CHT", "zh-Hant"),
        ("zh-CHS", "zh-Hans"),
        ("mo", "ro"),
        ("mol", "ro"),
        ("ea", "es-419"),
        ("zht", "zh-Hant"),
        ("se", "se"),
        ("br", "br"),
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
        ("es", "América Latina", "es-419"),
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
        ("HI", False, False, "sdh"),
        ("Hi there", False, False, "full"),
        ("No signs", False, False, "full"),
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
    assert (result.match, result.videos, result.language) == ("exact", ("Film.mkv",), language)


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
    ("name", "videos", "match", "matched", "language"),
    [
        ("The English Patient.srt", ["The English Patient.mkv"], "exact", ["The English Patient.mkv"], None),
        ("Alien 3.en.srt", ["Alien.mkv", "Alien 3.mkv"], "exact", ["Alien 3.mkv"], "en"),
        ("alien.EN.SRT", ["Alien.mkv", "Alien 3.mkv"], "exact", ["Alien.mkv"], "en"),
        ("Cafe\u0301.fr.srt", ["Café.mkv"], "exact", ["Café.mkv"], "fr"),
        ("Film.en.srt", ["Film.mkv", "Film.mp4", "Heat.mkv"], "exact", ["Film.mkv", "Film.mp4"], "en"),
        ("Other.srt", ["Film.mkv", "Film.mp4"], "possible", ["Film.mkv", "Film.mp4"], None),
        ("Die.Hard.DVDRip.srt", ["Die Hard (1988).mkv"], "possible", ["Die Hard (1988).mkv"], None),
        ("Die.Hard.DVDRip.srt", ["Die Hard (1988).mkv", "Heat.mkv"], "none", [], None),
        ("Alienation.en.srt", ["Alien.mkv", "Heat.mkv"], "none", [], "en"),
        ("Film.en.srt", [], "none", [], "en"),
        (".srt", ["Film.mkv"], "possible", ["Film.mkv"], None),
    ],
)
def test_matching(name: str, videos: list[str], match: str, matched: list[str], language: str | None) -> None:
    result = parse_subtitle(name, videos)
    assert (result.match, result.videos, result.language) == (match, tuple(matched), language)


@pytest.mark.parametrize(
    ("name", "language", "form"),
    [
        ("Die.Hard.DVDRip.en.srt", "en", "full"),
        ("Die.Hard.en.forced.srt", "en", "forced"),
        ("English.srt", "en", "full"),
        ("2_English.srt", "en", "full"),
        ("Die.Hard.pt-BR.srt", "pt-BR", "full"),
        ("Die.Hard.pob.srt", "pt-BR", "full"),
        ("The.English.srt", None, "full"),
        ("Die.Hard.Swedish.srt", None, "full"),
        ("Die.Hard.Swedish.SDH.srt", "sv", "sdh"),
        ("Oh.No.srt", None, "full"),
        ("Die.Hard.x264.YTS.LT.srt", None, "full"),
    ],
)
def test_end_of_an_unmatched_name(name: str, language: str | None, form: str) -> None:
    result = parse_subtitle(name, ["Heat.mkv"])
    assert (result.match, result.language, result.form) == ("possible", language, form)


@pytest.mark.parametrize(
    "tail",
    [
        ".en-es",
        ".es-en",
        ".en-fr",
        ".fr-en",
        ".en-it",
        ".it-en",
        ".en-de",
        ".de-en",
        ".en_sv",
        ".sv_en",
        ".es-pt",
        ".pt-es",
        ".en-se",
        ".se.en",
        ".es.ar",
        ".fr.ca",
        ".es.la",
        " - My Way",
        " - No Way Out",
        " - Oh No",
        " - It Happened",
        " - Is Anybody There",
        " - He Said",
        " - El Camino",
        " - La Haine",
        " - German Lessons",
        " - To Catch a Thief",
        " - Am Ende",
        " - So Long",
        " - Or Else",
        " - Be Cool",
        " - As You Were",
        " - Polish Wedding",
        " - Es War Einmal",
        " - San Francisco",
        ".x264.YTS.LT",
        ".YTS.AM",
        ".rarbg.to",
        ".pt.1",
        ".Vol.2",
        ".BR-Rip",
        ".Part.No.3",
        ".WEB.x264.SE",
        ".FRENCH.1080p.BluRay.x264-GRP",
        ".KOREAN.1080p.BluRay.x264-GRP",
        ".JAPANESE.1080p.BluRay.x264-GRP",
        ".DANISH.720p.HDTV",
        ".720p.HDTV.x264-DIMENSION.HI",
        ".WEB.HI",
        ".x264-en",
    ],
)
def test_words_and_country_codes_are_not_languages(tail: str) -> None:
    result = parse_subtitle(f"Show - S01E01{tail}.srt", ["Show - S01E01.mkv"])
    assert (result.match, result.language, result.form) == ("exact", None, "full")
    assert result.unread


@pytest.mark.parametrize(
    ("tail", "language", "form"),
    [
        (".KOREAN.1080p.WEBRip.x264.en", "en", "full"),
        (".GERMAN.2160p.UHD.sv", "sv", "full"),
        (" - My Way.en", "en", "full"),
        (" - French Kiss.en", "en", "full"),
        (" - Oh No.es", "es", "full"),
        (".en.addic7ed.com", "en", "full"),
        (".HDTV.LOL.English.HI.C.orig.Addic7ed.com", "en", "sdh"),
        (".es-419.addic7ed.com", "es-419", "full"),
        (".YIFY-English", "en", "full"),
        (" - Signs.en", "en", "full"),
        (" - Songs of Love.en", "en", "full"),
        (".en.signs", "en", "forced"),
        (".zh.hant", "zh-Hant", "full"),
        (".zh.hans", "zh-Hans", "full"),
        (".es.419", "es-419", "full"),
        (".pt.br", "pt-BR", "full"),
        (".zh.tw", "zh-Hant", "full"),
        (".es-AR", "es-419", "full"),
        (".es-ar", "es-419", "full"),
        (".es-LA", "es-419", "full"),
        (".fr-CA", "fr-CA", "full"),
        (".pt-PT", "pt-PT", "full"),
        (".de-DE", "de", "full"),
        (".ca-ES", "ca", "full"),
        (".nl-BE", "nl", "full"),
        (".ea", "es-419", "full"),
        (".zht", "zh-Hant", "full"),
        (".sme", "se", "full"),
    ],
)
def test_language_among_other_words(tail: str, language: str, form: str) -> None:
    result = parse_subtitle(f"Show - S01E01{tail}.srt", ["Show - S01E01.mkv"])
    assert (result.language, result.form) == (language, form)


@pytest.mark.parametrize("code", ["se", "br", "kr", "tw", "ee", "si", "be", "ch", "la", "my"])
def test_lone_country_code_is_unknown(code: str) -> None:
    result = read(f".{code}")
    assert (result.language, result.unread) == (None, (code,))
    assert suggest_name("Film.mkv", code, "full", ".srt") != f"Film.{code}.srt"


def test_undecodable_names_do_not_raise() -> None:
    result = parse_subtitle("Film\udcff.en.\udcfe.srt", ["Film\udcff.mkv"])
    assert (result.match, result.language, result.unread) == ("exact", "en", ("\udcfe",))
    json.dumps([result.videos, result.unread])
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
            assert parse_subtitle(name, [video]) == SubtitleName("exact", (video,), tag, form, ()), name
