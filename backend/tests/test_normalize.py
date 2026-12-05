from datetime import date, time

import pytest

from meeting_indexer.normalize import (
    Warnings,
    chunk_pages,
    classify_meeting,
    clean_name,
    clean_role,
    clean_title,
    meeting_date,
    minutes_page,
    minutes_start,
    parse_time,
    split_item_number,
    topic_pages,
)

TODAY = date(2026, 9, 23)

# The cover page a signing service puts before e-signed minutes, laid out as the real one: the title comes
# after the signers, outside the header, and the signing times aren't Finnish dates.
SIGNING_COVER = (
    "Signers:\nName\nThis document package contains:\n- Front page (this page)\n- The original document(s)\n"
    "- The electronic signatures. These are not visible in the \n"
    "document, but are electronically integrated.\nthe signed document follows on the next page >\n"
    "This file is sealed with a digital signature.\n"
    "The seal is a guarantee for the authenticity \nof the document.\nMethod\nDate\n"
    "FTN (Mobiilivarmenne) \nFTN (Nordea)\nEsimerkki Puheenjohtaja \nEsimerkki Sihteeri\n"
    "Syyskokouksen 2025 pöytäkirja ja liitteet\n2025-11-20 18:04:11 \n2025-11-21 07:15:52\n"
)
AUTUMN_MEETING = "ESIMERKKISEURA RY Pöytäkirja Yhdistyksen syyskokous Aika: 14.11.2025 klo 13:00"


def test_valid_model_date_is_used() -> None:
    warnings = Warnings()
    assert meeting_date("2019-04-02", "Aika: 1.1.2018", warnings, TODAY) == date(2019, 4, 2)
    assert warnings.items == []


@pytest.mark.parametrize("value", [None, "", "2.4.2019", "2019-13-01", "1919-04-02", "2031-01-01"])
def test_invalid_or_implausible_model_date_falls_back_to_the_text(value: str | None) -> None:
    warnings = Warnings()
    first_page = "Hallituksen kokous 2/2019\nAika: 2.4.2019 klo 18.00"
    assert meeting_date(value, first_page, warnings, TODAY) == date(2019, 4, 2)
    assert len(warnings.items) == 1


def test_fallback_skips_impossible_dates_in_the_text() -> None:
    assert meeting_date(None, "31.2.2019 ja 5.3.2019", Warnings(), TODAY) == date(2019, 3, 5)


def test_no_date_anywhere_gives_none_and_says_so() -> None:
    warnings = Warnings()
    assert meeting_date(None, "ei päivämäärää", warnings, TODAY) is None
    assert warnings.items == ["date None from the model is missing or invalid; no date found in the text"]


@pytest.mark.parametrize(
    ("value", "expected"),
    [("18:05", time(18, 5)), ("18.05", time(18, 5)), ("klo 18", time(18, 0)), ("7:30", time(7, 30))],
)
def test_parse_time(value: str, expected: time) -> None:
    assert parse_time(value) == expected


@pytest.mark.parametrize("value", [None, "", "25:00", "18:75", "illalla"])
def test_parse_time_rejects_nonsense(value: str | None) -> None:
    assert parse_time(value) is None


PAGES = [
    "Hallituksen kokous\n1. Kokouksen avaus\nAvattiin.\n2. Esityslistan hyväksyminen\nHyväksyttiin.",
    "3. Seuran   verkkosivut\nKeskusteltiin.\n4. Muut asiat\nEi muita asioita.",
]


def test_topic_pages_found_by_exact_title_ignoring_case_and_spacing() -> None:
    warnings = Warnings()
    titles = ["Kokouksen avaus", "ESITYSLISTAN HYVÄKSYMINEN", "Seuran verkkosivut", "Muut asiat"]
    assert topic_pages(titles, PAGES, warnings) == [1, 1, 2, 2]
    assert warnings.items == []


def test_topic_pages_tolerates_small_differences_from_the_model() -> None:
    assert topic_pages(["Seuran verkkosivu"], PAGES, Warnings()) == [2]


def test_topic_not_in_text_gets_no_page_and_a_warning() -> None:
    warnings = Warnings()
    assert topic_pages(["Jäsenmaksun korotus"], PAGES, warnings) == [None]
    assert "Jäsenmaksun korotus" in warnings.items[0]


def test_topic_pages_do_not_go_backwards() -> None:
    # "Muut asiat" is also mentioned on page 1, but as the topic after one on page 2 it must be on page 2.
    pages = ["1. Avaus\nMuut asiat käsitellään lopuksi.", "2. Talous\n3. Muut asiat"]
    assert topic_pages(["Avaus", "Talous", "Muut asiat"], pages, Warnings()) == [1, 2, 2]


def test_chunks_keep_page_numbers_and_size_limit() -> None:
    pages = ["\n".join(f"rivi {i}" for i in range(100)), "toinen sivu"]
    chunks = chunk_pages(pages, max_chars=200)
    assert {page for page, _ in chunks} == {1, 2}
    assert all(len(text) <= 200 for _, text in chunks)
    assert "\n".join(text for page, text in chunks if page == 1).split("\n") == pages[0].split("\n")
    assert chunks[-1] == (2, "toinen sivu")


def test_chunks_skip_empty_pages() -> None:
    assert chunk_pages(["", "  \n ", "teksti"]) == [(3, "teksti")]


def test_clean_name_and_role() -> None:
    assert clean_name("  Maija   Meikäläinen\n") == "Maija Meikäläinen"
    assert clean_role(" Puheenjohtaja ") == "puheenjohtaja"
    assert clean_role("  ") is None
    assert clean_role(None) is None


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("5. Sihteerin kone", ("5", "Sihteerin kone")),
        ("12a) Muut asiat", ("12a", "Muut asiat")),
        ("Sihteerin kone", (None, "Sihteerin kone")),
        ("20 vuotta täynnä", (None, "20 vuotta täynnä")),
        ("2026 budjetti", (None, "2026 budjetti")),
    ],
)
def test_split_item_number(title: str, expected: tuple[str | None, str]) -> None:
    assert split_item_number(title) == expected


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("ESIMERKKISEURA RY Hallituksen kokous 4/2026", "Hallituksen kokous 4/2026"),
        ("Esimerkkiseura ry  Syyskokous 2019", "Syyskokous 2019"),
        ("Esimerkkiseura ry:n hallituksen kokous", "Esimerkkiseura ry:n hallituksen kokous"),
        ("Hallituksen kokous 4/2026", "Hallituksen kokous 4/2026"),
    ],
)
def test_clean_title_removes_the_letterhead(title: str, expected: str) -> None:
    assert clean_title(title) == expected


# classify_meeting: the header decides, not the model.


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("ESIMERKKISEURA PÖYTÄKIRJA 2/2031 KOKOUS 2/2031 - HALLITUKSEN KOKOUS Aika", "board"),
        ("Esimerkkiseura ry Pöytäkirja 1/2031 Hallituksen järjestäytymiskokous Aika", "board"),
        ("ESIMERKKISEURA RY PÖYTÄKIRJA 4-2/2031 Hallituksen ylimääräinen kokous", "board"),
        ("ESIMERKKISEURA RY PÖYTÄKIRJA 3/2031 Yhdistyksen kevätkokous Aika", "spring_general"),
        ("Syyskokouksen pöytäkirja 2.11.2031 Paikka: Seuratalo", "autumn_general"),
        ("Ylimääräinen yhdistyksen kokous Aika 5.6.2031", "extraordinary"),
        ("KOKOUS 5/2031 - YHDISTYKSEN KOKOUS Aika 20.4.2031", "other"),
        # The chair of the board opening a general meeting is not a board meeting.
        (
            "Yhdistyksen syyskokous 2031 1. Kokouksen avaus Hallituksen puheenjohtaja avasi kokouksen",
            "autumn_general",
        ),
    ],
)
def test_meeting_type_comes_from_the_header(header: str, expected: str) -> None:
    kind = classify_meeting("Pöytäkirja", header, date(2019, 3, 1), "other")
    assert kind.meeting_type == expected


def test_title_and_model_type_are_fallbacks() -> None:
    assert (
        classify_meeting("Kevätkokous 2019", "Aika 1.3.2019", None, "other").meeting_type == "spring_general"
    )
    assert classify_meeting("Pöytäkirja", "Aika 1.3.2019", None, "board").meeting_type == "board"


def test_meeting_number_is_read_from_the_header() -> None:
    kind = classify_meeting("Pöytäkirja", "PÖYTÄKIRJA 4/2031 15.11.2031 Hallituksen kokous", None, "board")
    assert kind.number == "4/2031"
    assert classify_meeting("x", "Hallituksen kokous 12.7.2031", None, "board").number is None


def test_board_term_year_comes_from_the_meeting_number() -> None:
    # The new board's first meeting can be held before its year starts.
    kind = classify_meeting(
        "Hallituksen kokous 1/2032", "Hallituksen kokous 1/2032", date(2031, 12, 8), "board"
    )
    assert kind.term_year == 2032


def test_organizing_meeting_in_the_autumn_belongs_to_the_next_board() -> None:
    header = "Hallituksen järjestäytymiskokous 11/2031 Aika 20.12.2031"
    assert classify_meeting("x", header, date(2031, 12, 20), "board").term_year == 2032
    header = "Hallituksen järjestäytymiskokous 1/2031 Aika 10.1.2031"
    assert classify_meeting("x", header, date(2031, 1, 10), "board").term_year == 2031


def test_other_meetings_belong_to_the_year_of_their_date() -> None:
    kind = classify_meeting("x", "PÖYTÄKIRJA 4/2031 Syyskokous 2031", date(2032, 1, 25), "autumn_general")
    assert kind.term_year == 2032
    assert classify_meeting("x", "Hallituksen kokous", date(2031, 7, 11), "board").term_year == 2031


def test_names_lose_stray_list_punctuation() -> None:
    assert clean_name(" Antti  Esimerkki, ") == "Antti Esimerkki"


def test_the_minutes_start_after_a_signing_cover_page() -> None:
    pages = [SIGNING_COVER, AUTUMN_MEETING, "2. Kokouksen avaus"]
    assert (minutes_start(pages), minutes_page(pages)) == (1, AUTUMN_MEETING)


def test_the_minutes_start_on_page_one_when_it_names_a_meeting_or_no_opening_page_does() -> None:
    assert minutes_start([AUTUMN_MEETING, "Hallituksen kokous 4/2025"]) == 0
    # A scan, or minutes whose header names no meeting: the fields are filled in by hand, as before.
    assert minutes_start(["", ""]) == 0
    assert minutes_start([SIGNING_COVER, "2. Kokouksen avaus"]) == 0
    # A meeting named past the opening pages is in the minutes' text, not where they start.
    assert minutes_start(["1. Avaus", "2. Talous", "3. Muut asiat", "Hallituksen kokous 5/2025"]) == 0
    assert (minutes_start([]), minutes_page([])) == (0, "")
