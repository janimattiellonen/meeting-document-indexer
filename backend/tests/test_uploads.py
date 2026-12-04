import unicodedata
from dataclasses import replace
from datetime import date

import pytest

from meeting_indexer.uploads import Filing, Proposal, detect, filing, minutes_start, problems, suggest_number

TODAY = date(2032, 6, 1)

# The cover page a signing service puts before e-signed minutes, laid out as the real one: the title comes
# after the signers, outside the header, and the signing times aren't Finnish dates.
SIGNING_COVER = (
    "Signers:\nName\nThis document package contains:\n- Front page (this page)\n- The original document(s)\n"
    "- The electronic signatures. These are not visible in the \n"
    "document, but are electronically integrated.\nthe signed document follows on the next page >\n"
    "This file is sealed with a digital signature.\n"
    "The seal is a guarantee for the authenticity \nof the document.\nMethod\nDate\n"
    "FTN (Mobiilivarmenne) \nFTN (Nordea)\nEsimerkki Puheenjohtaja \nEsimerkki Sihteeri\n"
    "Syyskokouksen 2031 pöytäkirja ja liitteet\n2031-11-20 18:04:11 \n2031-11-21 07:15:52\n"
)
AUTUMN_MEETING = "ESIMERKKISEURA RY Pöytäkirja Yhdistyksen syyskokous Aika: 14.11.2031 klo 13:00"


@pytest.mark.parametrize(
    ("proposal", "expected"),
    [
        (
            Proposal("board", date(2031, 5, 12), "4/2031"),
            Filing("Hallituksen kokous 4/2031", "2031/4-2031/4_2031 Pöytäkirja.pdf", "board", "4/2031", 2031),
        ),
        # The new board's first meeting can be held before its year starts: the number gives the term.
        (
            Proposal("board", date(2031, 12, 8), "1/2032", organizing=True),
            Filing(
                "Hallituksen kokous 1/2032",
                "2032/1-2032 (järjestäytymiskokous)/1_2032 Järjestäytymiskokous pöytäkirja.pdf",
                "board",
                "1/2032",
                2032,
            ),
        ),
        (
            Proposal("board_extraordinary", date(2031, 3, 15)),
            Filing(
                "Ylimääräinen hallituksen kokous",
                "2031/Ylimääräinen hallituksen kokous 15.3.2031/Pöytäkirja.pdf",
                "board",
                None,
                2031,
            ),
        ),
        (
            Proposal("spring_general", date(2031, 4, 25)),
            Filing(
                "Yhdistyksen kevätkokous 2031",
                "2031/Kevätkokous 2031/Kevätkokouksen 2031 pöytäkirja.pdf",
                "spring_general",
                None,
                2031,
            ),
        ),
        (
            Proposal("autumn_general", date(2031, 11, 7)),
            Filing(
                "Yhdistyksen syyskokous 2031",
                "2031/Syyskokous 2031/Syyskokouksen 2031 pöytäkirja.pdf",
                "autumn_general",
                None,
                2031,
            ),
        ),
        (
            Proposal("extraordinary", date(2031, 9, 20)),
            Filing(
                "Ylimääräinen yhdistyksen kokous",
                "2031/Ylimääräinen yhdistyksen kokous 20.9.2031/Pöytäkirja.pdf",
                "extraordinary",
                None,
                2031,
            ),
        ),
    ],
)
def test_every_kind_has_its_title_and_path(proposal: Proposal, expected: Filing) -> None:
    assert problems(proposal, TODAY) == []
    assert filing(proposal, TODAY) == expected


@pytest.mark.parametrize("typed", ["4/2031", "04/2031", "4-2031", "4_2031", " 4 / 2031 "])
def test_a_number_can_be_typed_in_several_ways(typed: str) -> None:
    filed = filing(Proposal("board", date(2031, 5, 12), typed), TODAY)
    assert (filed.title, filed.meeting_number) == ("Hallituksen kokous 4/2031", "4/2031")


def test_number_and_organizing_apply_to_regular_board_meetings_only() -> None:
    # Left over from when the kind was a regular board meeting, before it was changed in the preview.
    proposal = Proposal("spring_general", date(2031, 4, 25), "nonsense", organizing=True)
    assert problems(proposal, TODAY) == []
    assert filing(proposal, TODAY).meeting_number is None


def test_only_meeting_one_can_be_the_organizing_meeting() -> None:
    proposal = Proposal("board", date(2031, 5, 12), "4/2031", organizing=True)
    assert problems(proposal, TODAY) == ["organizing_number"]
    with pytest.raises(ValueError):
        filing(proposal, TODAY)
    assert problems(Proposal("board", date(2031, 5, 12), "1/2031", organizing=True), TODAY) == []


def test_paths_are_nfc_like_every_stored_path() -> None:
    path = filing(Proposal("board", date(2031, 12, 8), "1/2032", organizing=True), TODAY).rel_path
    assert unicodedata.is_normalized("NFC", path)


@pytest.mark.parametrize(
    ("proposal", "expected"),
    [
        (Proposal(None, date(2031, 5, 12)), ["kind_missing"]),
        (Proposal("spring_general", None), ["date_missing"]),
        (Proposal(None, None), ["kind_missing", "date_missing"]),
        (Proposal("board", date(2031, 5, 12)), ["number_missing"]),
        (Proposal("board", date(2031, 5, 12), "  "), ["number_missing"]),
        (Proposal("board", date(2031, 5, 12), "4"), ["number_invalid"]),
        (Proposal("board", date(2031, 5, 12), "0/2031"), ["number_invalid"]),
        # New numbers have no sub-numbers; an extra meeting is an extraordinary board meeting.
        (Proposal("board", date(2031, 5, 12), "3-2/2031"), ["number_invalid"]),
        # The term is the year of the date or the next one, never further off.
        (Proposal("board", date(2031, 5, 12), "4/2030"), ["number_year"]),
        (Proposal("board", date(2031, 5, 12), "4/2033"), ["number_year"]),
        # A mistyped year decides the folder, so implausible dates are refused.
        (Proposal("autumn_general", date(1999, 11, 7)), ["date_implausible"]),
        (Proposal("autumn_general", date(2061, 11, 7)), ["date_implausible"]),
        (Proposal("board", None, "4/2031"), ["date_missing"]),
    ],
)
def test_problems_say_what_keeps_a_file_from_being_saved(proposal: Proposal, expected: list[str]) -> None:
    assert problems(proposal, TODAY) == expected


def test_a_proposal_with_problems_cannot_be_filed() -> None:
    with pytest.raises(ValueError, match="number_missing"):
        filing(Proposal("board", date(2031, 5, 12)), TODAY)


@pytest.mark.parametrize(
    ("first_page", "expected"),
    [
        (
            "ESIMERKKISEURA RY PÖYTÄKIRJA 4/2031\nHallituksen kokous\nAika: 12.5.2031 klo 18.00",
            Proposal("board", date(2031, 5, 12), "4/2031"),
        ),
        (
            "Esimerkkiseura ry\nPöytäkirja 03/2031\nHALLITUKSEN KOKOUS\nAika 2.3.2031",
            Proposal("board", date(2031, 3, 2), "3/2031"),
        ),
        (
            "Esimerkkiseura ry Pöytäkirja 1/2032 Hallituksen järjestäytymiskokous Aika: 8.12.2031",
            Proposal("board", date(2031, 12, 8), "1/2032", organizing=True),
        ),
        # The sub-number of an extraordinary board meeting isn't a number in the series.
        (
            "ESIMERKKISEURA RY PÖYTÄKIRJA 4-2/2031 8.6.2031 Hallituksen ylimääräinen kokous",
            Proposal("board_extraordinary", date(2031, 6, 8)),
        ),
        (
            "Ylimääräinen hallituksen kokous\nAika: 8.6.2031",
            Proposal("board_extraordinary", date(2031, 6, 8)),
        ),
        (
            "Yhdistyksen kevätkokous 2031\nAika: 25.4.2031 Paikka: Seuratalo",
            Proposal("spring_general", date(2031, 4, 25)),
        ),
        ("Syyskokouksen pöytäkirja 7.11.2031", Proposal("autumn_general", date(2031, 11, 7))),
        ("Ylimääräinen yhdistyksen kokous Aika 20.9.2031", Proposal("extraordinary", date(2031, 9, 20))),
        # No naming convention for these: the kind is chosen in the preview.
        ("KOKOUS 5/2031 - YHDISTYKSEN KOKOUS Aika 20.4.2031", Proposal(None, date(2031, 4, 20))),
        # A scan has no text, so nothing is detected.
        ("", Proposal(None, None)),
    ],
)
def test_detect_reads_the_header(first_page: str, expected: Proposal) -> None:
    assert detect(first_page, TODAY) == expected


def test_the_minutes_start_after_a_signing_cover_page() -> None:
    assert minutes_start([SIGNING_COVER, AUTUMN_MEETING, "2. Kokouksen avaus"]) == AUTUMN_MEETING
    assert detect(minutes_start([SIGNING_COVER, AUTUMN_MEETING]), TODAY) == Proposal(
        "autumn_general", date(2031, 11, 14)
    )


def test_the_minutes_start_on_page_one_when_it_names_a_meeting_or_no_page_does() -> None:
    assert minutes_start([AUTUMN_MEETING, "Hallituksen kokous 4/2031"]) == AUTUMN_MEETING
    # A scan, or minutes whose header names no meeting: the fields are filled in by hand, as before.
    assert minutes_start(["", ""]) == ""
    assert minutes_start([SIGNING_COVER, "2. Kokouksen avaus"]) == SIGNING_COVER
    assert minutes_start([]) == ""


@pytest.mark.parametrize(
    ("first_page", "organizing"),
    [
        # Recent organizing meetings don't call themselves that. Meeting 1 held in the autumn before its
        # term starts is the new board's first meeting, which is the organizing meeting.
        ("Esimerkkiseura ry PÖYTÄKIRJA 1/2032 Hallituksen kokous Aika: 8.12.2031", True),
        # Meeting 1 held in its own term is an ordinary first meeting.
        ("Esimerkkiseura ry PÖYTÄKIRJA 1/2031 Hallituksen kokous Aika: 16.1.2031", False),
        # A spring date a year early is a typo in the date, not an organizing meeting.
        ("Esimerkkiseura ry PÖYTÄKIRJA 1/2032 Hallituksen kokous Aika: 8.1.2031", False),
        ("Esimerkkiseura ry PÖYTÄKIRJA 2/2032 Hallituksen kokous Aika: 20.12.2031", False),
    ],
)
def test_meeting_one_before_its_term_is_the_organizing_meeting(first_page: str, organizing: bool) -> None:
    assert detect(first_page, TODAY).organizing is organizing


def test_a_detected_board_meeting_is_ready_to_file() -> None:
    proposal = detect("Esimerkkiseura ry PÖYTÄKIRJA 4/2031 Hallituksen kokous 12.5.2031", TODAY)
    assert filing(proposal, TODAY).rel_path == "2031/4-2031/4_2031 Pöytäkirja.pdf"


# As stored: leading zeros, other terms and sub-numbers occur.
TAKEN = ["1/2031", "2/2031", "03/2031", "9/2030", "3-2/2031"]


def test_suggested_number_follows_the_highest_in_the_term_of_the_date() -> None:
    assert suggest_number(detect("Hallituksen kokous\nAika: 12.7.2031", TODAY), TAKEN) == "4/2031"
    # Without a number, an autumn meeting is in the term of its date's year, not the next one.
    assert suggest_number(Proposal("board", date(2031, 12, 8)), TAKEN) == "4/2031"
    assert suggest_number(Proposal("board", date(2032, 2, 3)), TAKEN) == "1/2032"


@pytest.mark.parametrize(
    ("proposal", "expected"),
    [
        # Held from September on, the organizing meeting is the next year's board.
        (Proposal("board", date(2031, 12, 8), organizing=True), "1/2032"),
        (Proposal("board", date(2031, 2, 3), organizing=True), "1/2031"),
        (detect("Hallituksen järjestäytymiskokous Aika: 10.12.2031", TODAY), "1/2032"),
    ],
)
def test_an_organizing_meeting_without_a_number_is_meeting_one(proposal: Proposal, expected: str) -> None:
    assert suggest_number(proposal, TAKEN) == expected
    assert problems(replace(proposal, number=expected), TODAY) == []


@pytest.mark.parametrize(
    "proposal",
    [
        # A number already there is kept, even if marking the meeting organizing makes it wrong.
        Proposal("board", date(2031, 5, 12), "4/2031", organizing=True),
        Proposal("board", date(2031, 5, 12), "4/2031"),
        Proposal("board", None),
        Proposal("board_extraordinary", date(2031, 5, 12)),
        Proposal("spring_general", date(2031, 4, 25)),
        Proposal(None, date(2031, 5, 12)),
    ],
)
def test_nothing_is_suggested_without_a_board_meeting_to_number(proposal: Proposal) -> None:
    assert suggest_number(proposal, TAKEN) is None
