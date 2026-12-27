import itertools
import json

import babelfish
import pytest
from lingua import Language

from submon.kinds import Form
from submon.names import tags
from submon.names.subtitle import SubtitleName, example_name, name_code, parse_subtitle, suggest_name
from submon.names.tags import (
    VARIANTS,
    display_name,
    form_of,
    known_languages,
    normalize,
    read_words,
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


@pytest.mark.parametrize(
    ("tag", "expected"),
    [
        ("arb", "ar"),
        ("arb-EG", "ar"),
        ("ARB", "ar"),
        ("azj", "az"),
        ("ekk", "et"),
        ("pes", "fa"),
        ("pes-IR", "fa"),
        ("gug", "gn"),
        ("lvs", "lv"),
        ("plt", "mg"),
        ("khk", "mn"),
        ("zsm", "ms"),
        ("npi", "ne"),
        ("ory", "or"),
        ("als", "sq"),
        ("swh", "sw"),
        ("uzn", "uz"),
        ("ydd", "yi"),
        ("nob", "nb"),
        ("nno", "nn"),
        ("srp", "sr"),
        ("hrv", "hr"),
        ("bos", "bs"),
        ("ind", "id"),
        ("cmn", "zh"),
        ("yue", "yue"),
        ("prs", "prs"),
        ("ckb", "ckb"),
        ("arz", "arz"),
    ],
)
def test_normalize_reads_the_standard_form_as_its_language(tag: str, expected: str) -> None:
    assert normalize(tag) == expected


@pytest.mark.parametrize("tail", [".als", ".als-DE", ".pes", ".arb-EG"])
def test_codes_of_standard_forms_are_read_only_from_tags(tail: str) -> None:
    assert read(tail).language is None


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
        ".be.hi",
        ".1080p.WEB-DL.DDP5.1.HI",
        ".1080p.AAC2.0.HI",
        ".pt.1.hi",
        ".WEB.DD5.1.NO",
        ".TrueHD.7.1.LT",
        ".1080p.DDP5.1.DV",
        ".DTS-HD.MA.5.1.TS",
        " - Episode 3 No",
        " - Part 2 Is",
        " - 1984 Is",
        ".1984.LT",
        ".en.DDP5.1.HI",
        " - Ron and Tammy",
        " - Neither Here Nor There",
        " - Dan in Real Life",
        " - Por Siempre",
        " - Fra Diavolo",
        " - Ces Gens-la",
        " - Heb Je Even",
        " - En Man Som Heter Ove",
        " - Let It",
        " - Oh My No",
        " - Vitamin Sea Is Ha",
        " - Sin City",
        " - Est Ouest",
        " - Ben Hur",
        " - Big Fan",
        ".GER.1080p.BluRay",
        ".ITA.1080p.BluRay.x264-GRP",
        ".SWE.1080p.WEB",
        ".PL.1080p.WEB-DL.x264-GRP",
        ".NL.720p.HDTV",
        ".POR.2160p.UHD",
        ".fin.REPACK",
        ".1080p.HDR.DV",
        ".HDCAM.TS",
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
        (".en-SE", "en", "full"),
        (".AAC2.0.HI.en", "en", "full"),
        (" - A Foreign Affair.en", "en", "full"),
        (" - Forced Entry.en", "en", "full"),
        (" - Deaf Valley.en", "en", "full"),
        (".en.forced.x264", None, "full"),
        (".en.forced", "en", "forced"),
        (".forced.en", "en", "forced"),
        (".foreign.en", "en", "forced"),
        (".en.sdh.forced", "en", "forced"),
        (".1080p.WEB.forced.en", "en", "forced"),
        (".nn-NO", "nn", "full"),
        (".nno-NO", "nn", "full"),
        (".nn_NO", "nn", "full"),
        (".no-NO", "nb", "full"),
        (".nb-NO", "nb", "full"),
        (".WEB.nn-NO", "nn", "full"),
        (".WEB.no-NO", "nb", "full"),
        (".en.foreign", "en", "forced"),
        (".en.utf8", "en", "full"),
        (".en.utf-8", "en", "full"),
        (".en.synced", "en", "full"),
        (".en.non-hi", "en", "full"),
        (".Panjabi", "pa", "full"),
        (".Punjabi", "pa", "full"),
        (".nl-BE", "nl", "full"),
        (".ea", "es-419", "full"),
        (".zht", "zh-Hant", "full"),
        (".sme", "se", "full"),
        (".es.addic7ed.com", "es", "full"),
        (".WEB.de", "de", "full"),
        (" - Some Title [it]", "it", "full"),
        (".fin.0", "fi", "full"),
        (".pol.1", "pl", "full"),
        (".da.0", "da", "full"),
        (".de.2", "de", "full"),
        (".hin.1", "hi", "full"),
        (".en.forced.1", "en", "forced"),
        (".no.1", "nb", "full"),
        (".pt.0", "pt", "full"),
        (".por.1", "pt", "full"),
        (".pt-BR.1", "pt-BR", "full"),
        (".[hi].en", "en", "sdh"),
        (".[fo].en", "en", "forced"),
        (".WEB.[HI].en", "en", "sdh"),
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


LOCALES = set(
    "es-AR es-SV es-LA fr-CA fr-BE nl-BE en-CA ca-ES eu-ES sv-FI el-CY tr-CY sq-MK es-PA en-BE de-BE".split()  # noqa: SIM905
)


def test_hyphenated_codes_are_one_language_only_as_a_locale() -> None:
    codes = sorted(language.iso_code_639_1.name.lower() for language in Language.all())
    wrong = []
    for first in codes:
        # "hi" after a language says hearing impaired.
        for second in (code for code in codes if code != "hi"):
            pair = f"{first}-{second.upper()}"
            expected = first if first == second else normalize(pair) if pair in LOCALES else None
            found = read(f".{first}-{second}").language
            # "es-ES" and its like name a variant.
            if first == second and found in VARIANTS.get(first, {}):
                found = first
            if found != expected:
                wrong.append((first, second, found))
    assert wrong == []


MATRIX = """
    en es es-ES es-419 pt pt-PT pt-BR fr fr-FR fr-CA zh zh-Hans zh-Hant de it nl sv da nb nn fi is pl cs sk
    hu ro bg el he ar fa tr ru uk hr sr sl et lv lt ja ko hi id ms th vi ta te bn ur ca eu gl sw af sq mk
""".split()  # noqa: SIM905
MARKERS = {"": "full", "forced": "forced", "sdh": "sdh", "hi": "sdh", "cc": "sdh", "default": "full"}


def written(tag: str) -> set[str]:
    base, _, variant = tag.partition("-")
    suffix = f"-{variant}" if variant else ""
    language = babelfish.Language.fromalpha2(base)
    name = display_name(tag).removesuffix(", region unknown")
    return {tag, f"{language.alpha3}{suffix}", f"{language.alpha3b}{suffix}", name}


@pytest.mark.parametrize("tag", MATRIX)
def test_every_way_of_writing_a_language(tag: str) -> None:
    wrong = []
    cases = itertools.product(written(tag), MARKERS.items(), (str.lower, str.upper), ("", "0", "1"))
    for language, (marker, form), case, number in cases:
        # "pt.1" numbers a part.
        if language == "pt" and not marker and number == "1":
            continue
        tail = case(".".join(part for part in ("", language, marker, number) if part or not language))
        result = read(f".{tail.lstrip('.')}")
        if (result.language, result.form) != (tag, form):
            wrong.append((tail, result.language, result.form))
    assert wrong == []


def test_non_hi_alone_has_no_language() -> None:
    result = read(".non-hi")
    assert (result.language, result.form, result.unread) == (None, "full", ())


def test_undecodable_names_do_not_raise() -> None:
    result = parse_subtitle("Film\udcff.\udcfe.en.srt", ["Film\udcff.mkv"])
    assert (result.match, result.language, result.unread) == ("exact", "en", ("\udcfe",))
    json.dumps([result.videos, result.unread])
    assert form_of("\udcff", forced=False, hearing_impaired=False) == "full"
    assert region_from_title("es", "\udcff Latino") == "es-419"


def test_suggest_name() -> None:
    assert suggest_name("Die Hard (1988)", "es", "forced", ".srt") == "Die Hard (1988).es.forced.srt"
    assert suggest_name("Die Hard (1988).mkv", "en", "full", ".ass") == "Die Hard (1988).en.ass"
    assert suggest_name("Mr. Smith", "en", "sdh", ".srt") == "Mr. Smith.en.sdh.srt"
    assert suggest_name("Film.mkv", "my", "full", ".srt") == "Film.bur.srt"
    assert suggest_name("Film.mkv", "es-ES", "sdh", ".srt") == "Film.es-ES.es.sdh.srt"
    assert suggest_name("Film.mkv", "fr-FR", "forced", ".srt") == "Film.fr-FR.fr.forced.srt"
    assert suggest_name("Film.mkv", "hi", "sdh", ".srt") == "Film.hin.sdh.srt"


@pytest.mark.parametrize(
    ("language", "code"),
    [
        ("en", "en"),
        ("be", "bel"),
        ("br", "bre"),
        ("am", "amh"),
        ("es", "es"),
        ("es-419", "es-419"),
        ("pt-PT", "pt-PT"),
        ("hi", "hin"),
        ("ga", "gle"),
        ("es-ES", "es-ES.es"),
        ("fr-FR", "fr-FR.fr"),
    ],
)
def test_the_code_in_a_name_is_read_right_by_media_servers(language: str, code: str) -> None:
    assert name_code(language) == code


@pytest.mark.parametrize("form", FORMS)
def test_suggested_names_read_back(form: str) -> None:
    tags = known_languages() + [tag for variants in VARIANTS.values() for tag in variants]
    for video in ("Film (2001).mkv", "The English Patient.mkv"):
        for tag in tags:
            name = suggest_name(video, tag, form, ".srt")
            assert parse_subtitle(name, [video]) == SubtitleName("exact", (video,), tag, form, ()), name


@pytest.mark.parametrize(
    ("name", "language", "form", "example"),
    [
        ("Film.sordos.srt", "es", "sdh", "Film.es.sdh.srt"),
        ("Film.forcés.srt", "fr", "forced", "Film.fr.forced.srt"),
        ("Film.force\u0301s.srt", "fr", "forced", "Film.fr.forced.srt"),
        ("Film.srt", "es-419", "full", "Film.es-419.srt"),
        ("Film.forced.srt", "sr", "forced", "Film.sr.forced.srt"),
        ("Film.srt", "zh-Hant", "full", "Film.zh-Hant.srt"),
        ("Film.CC.srt", "be", "sdh", "Film.bel.sdh.srt"),
        ("Film (2001).forced.sup", "zh", "forced", "Film (2001).zh.forced.sup"),
        ("Film (2001) [HI].srt", "en", "sdh", "Film (2001).en.sdh.srt"),
        ("Film - Hearing Impaired.SRT", "en", "sdh", "Film.en.sdh.SRT"),
        ("Film.forced.subs.srt", "sv", "forced", "Film.forced.subs.sv.forced.srt"),
        ("The Deaf.forced.srt", "sv", "forced", "The Deaf.sv.forced.srt"),
        ("Forced.srt", "sv", "forced", "Forced.sv.forced.srt"),
        (".forced.srt", "sv", "forced", ".forced.sv.forced.srt"),
        ("Film (2001)forced.srt", "sv", "forced", "Film (2001).sv.forced.srt"),
        ("Movie.2021.TS.srt", "sv", "full", "Movie.2021.TS.sv.srt"),
        ("Movie.2021.TS.forced.srt", "sv", "forced", "Movie.2021.TS.sv.forced.srt"),
        # Neither says anything of the form, so it stays a part of the name.
        ("The Deaf.srt", "sv", "full", "The Deaf.sv.srt"),
    ],
)
def test_example_name(name: str, language: str, form: Form, example: str) -> None:
    assert example_name(name, language, form) == example


@pytest.mark.parametrize("form", FORMS)
def test_example_names_read_back(form: Form) -> None:
    markers = {"full": ("",), "sdh": (".sordos", ".cc", " [HI]"), "forced": (".forcés", ".foreign.forced")}
    for tag in known_languages() + [tag for variants in VARIANTS.values() for tag in variants]:
        for marker in markers[form]:
            name = example_name(f"Film (2001){marker}.srt", tag, form)
            assert parse_subtitle(name, ["Film (2001).mkv"]) == SubtitleName(
                "exact", ("Film (2001).mkv",), tag, form, ()
            ), name


@pytest.mark.parametrize("video", ["Movie.2021.TS.mkv", "Movie.mkv", "Movie.ts"])
def test_an_example_belongs_to_its_video(video: str) -> None:
    for name in (video.rpartition(".")[0], video):
        example = example_name(f"{name}.srt", "sv", Form.FULL, video)
        read = parse_subtitle(example, [video])
        assert (read.match, read.videos, read.language) == ("exact", (video,), "sv"), example


@pytest.mark.parametrize("hostile", ["pt-" * 3000 + "ús", "es-419-" * 1500 + "ús"])
def test_reading_a_long_title_takes_no_more_than_its_length(
    hostile: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    looks = 0
    real = tags._is_subtag

    def count(*args: str) -> bool:
        nonlocal looks
        looks += 1
        return real(*args)

    monkeypatch.setattr(tags, "_is_subtag", count)
    words = read_words(hostile)
    assert sum(len(word.text) for word in words) > 1500
    assert looks < 20 * len(hostile)
