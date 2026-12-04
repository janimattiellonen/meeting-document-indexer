"""Uploading minutes: what a new file is (detection) and where it goes (naming). See docs/PLAN.md §12.

Detection reads the first page only, without the LLM, so the preview is ready right after the upload. On
the documents indexed so far it needs a correction in about 1 file in 20, which the preview is for.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from typing import Literal

from meeting_indexer.extract import normalize_path
from meeting_indexer.llm import MeetingType
from meeting_indexer.normalize import (
    EXTRAORDINARY_BOARD_MEETING,
    ORGANIZING_MEETING,
    classify_meeting,
    first_date_in_text,
    header_text,
    meeting_type_in,
    plausible,
)

# The meetings that can be uploaded, each with its own title and path. Both board kinds are stored as
# meeting type "board", so the board pages count them. "other" has no naming convention.
UploadKind = Literal["board", "board_extraordinary", "spring_general", "autumn_general", "extraordinary"]

# What keeps a file from being saved. The web app words them in Finnish.
Problem = Literal[
    "kind_missing",
    "date_missing",
    "date_implausible",
    "number_missing",
    "number_invalid",
    "number_year",
    "organizing_number",
]

# "4/2026", also typed as "04/2026", "4-2026" or "4_2026". Not "3-2/2014": new numbers have no sub-numbers.
NUMBER = re.compile(r"^\s*(\d{1,2})\s*[/_-]\s*(\d{4})\s*$")
# How many pages are looked at for where the minutes start. A signing service's cover page takes one.
OPENING_PAGES = 3


@dataclass(frozen=True)
class Proposal:
    """The fields checked in the preview. The number and organizing apply to regular board meetings only."""

    kind: UploadKind | None
    meeting_date: date | None
    number: str | None = None  # "4/2026": the meeting and the board's term
    organizing: bool = False  # the board's first meeting, the järjestäytymiskokous


@dataclass(frozen=True)
class Filing:
    """What a document is called and where it goes, from a proposal without problems."""

    title: str
    rel_path: str  # relative to DOCS_ROOT and NFC, like every stored path
    meeting_type: MeetingType
    meeting_number: str | None
    term_year: int


def parse_number(text: str) -> tuple[int, int] | None:
    """(4, 2026) from "4/2026"; None for anything else, including "0/2026" and "3-2/2014"."""
    match = NUMBER.match(text)
    if not match:
        return None
    number, year = int(match.group(1)), int(match.group(2))
    return (number, year) if number > 0 else None


def minutes_start(pages: list[str]) -> str:
    """The first page whose header names a meeting, which is where the minutes start; page 1 if none does.

    E-signed minutes start with the signing service's cover page: the signers, how and when they signed, and
    the document's title well below its header. Every minutes indexed so far names its meeting in page 1's
    header, so a later page is only read when page 1 doesn't.
    """
    for page in pages:
        if meeting_type_in(header_text(page)):
            return page
    return pages[0] if pages else ""


def detect(first_page: str, today: date) -> Proposal:
    """The kind, date and number the first page states. Anything not found is left for the preview."""
    day = first_date_in_text(first_page, today)
    # No title and an "other" fallback: only what the header says counts.
    kind = classify_meeting("", first_page, day, "other")
    header = header_text(first_page)

    if kind.meeting_type == "board":
        if EXTRAORDINARY_BOARD_MEETING.search(header):
            return Proposal("board_extraordinary", day)
        parsed = parse_number(kind.number) if kind.number else None
        number = f"{parsed[0]}/{parsed[1]}" if parsed else None
        # Recent organizing meetings don't call themselves that, but meeting 1 held in the autumn before its
        # term starts is the new board's first meeting, which is the organizing meeting.
        first_before_term = day is not None and day.month >= 9 and parsed == (1, day.year + 1)
        organizing = first_before_term or ORGANIZING_MEETING.search(header) is not None
        return Proposal("board", day, number, organizing)
    if kind.meeting_type in ("spring_general", "autumn_general", "extraordinary"):
        return Proposal(kind.meeting_type, day)
    return Proposal(None, day)


def suggest_number(proposal: Proposal, taken: Iterable[str]) -> str | None:
    """The number to propose for a regular board meeting without one; None when there is nothing to propose.

    An organizing meeting is meeting 1 of its term, which is the next year's when it's held from September
    on. Any other meeting is in the term of its date's year and gets one more than the highest taken number
    there ("4/2026"). A number already filled in is never replaced.
    """
    day = proposal.meeting_date
    if proposal.kind != "board" or day is None or (proposal.number and proposal.number.strip()):
        return None
    if proposal.organizing:
        return f"1/{day.year + 1 if day.month >= 9 else day.year}"
    numbers = [number for number, year in filter(None, map(parse_number, taken)) if year == day.year]
    return f"{max(numbers, default=0) + 1}/{day.year}"


def problems(proposal: Proposal, today: date) -> list[Problem]:
    """What keeps the proposal from being saved; empty when it can be filed."""
    found: list[Problem] = []
    day = proposal.meeting_date
    if proposal.kind is None:
        found.append("kind_missing")
    if day is None:
        found.append("date_missing")
    elif not plausible(day, today):  # a mistyped year would decide the folder
        found.append("date_implausible")
    if proposal.kind == "board":
        parsed = parse_number(proposal.number) if proposal.number else None
        if not proposal.number or not proposal.number.strip():
            found.append("number_missing")
        elif parsed is None:
            found.append("number_invalid")
        # "1/2027" can be held in December 2026, but a term further off is a typo.
        elif day and parsed[1] not in (day.year, day.year + 1):
            found.append("number_year")
        # The new board's first meeting is by definition its organizing meeting, so no other number is.
        elif proposal.organizing and parsed[0] != 1:
            found.append("organizing_number")
    return found


def filing(proposal: Proposal, today: date) -> Filing:
    """The title and path of a proposal. Raises ValueError if it has problems.

    The path is built from the fields alone, never from the uploaded file's name.
    """
    if found := problems(proposal, today):
        raise ValueError(f"the proposal can't be filed: {', '.join(found)}")
    kind, day = proposal.kind, proposal.meeting_date
    assert kind is not None and day is not None  # problems() would have said
    year, dated = day.year, f"{day.day}.{day.month}.{day.year}"

    match kind:
        case "board":
            parsed = parse_number(proposal.number or "")
            assert parsed is not None
            number, term = parsed
            if proposal.organizing:
                path = (
                    f"{term}/{number}-{term} (järjestäytymiskokous)/"
                    f"{number}_{term} Järjestäytymiskokous pöytäkirja.pdf"
                )
            else:
                path = f"{term}/{number}-{term}/{number}_{term} Pöytäkirja.pdf"
            return _filed(f"Hallituksen kokous {number}/{term}", path, "board", f"{number}/{term}", term)
        case "board_extraordinary":
            title = "Ylimääräinen hallituksen kokous"
            return _filed(title, f"{year}/{title} {dated}/Pöytäkirja.pdf", "board", None, year)
        case "spring_general":
            path = f"{year}/Kevätkokous {year}/Kevätkokouksen {year} pöytäkirja.pdf"
            return _filed(f"Yhdistyksen kevätkokous {year}", path, "spring_general", None, year)
        case "autumn_general":
            path = f"{year}/Syyskokous {year}/Syyskokouksen {year} pöytäkirja.pdf"
            return _filed(f"Yhdistyksen syyskokous {year}", path, "autumn_general", None, year)
        case "extraordinary":
            title = "Ylimääräinen yhdistyksen kokous"
            return _filed(title, f"{year}/{title} {dated}/Pöytäkirja.pdf", "extraordinary", None, year)


def _filed(title: str, path: str, meeting_type: MeetingType, number: str | None, term_year: int) -> Filing:
    return Filing(title, normalize_path(path), meeting_type, number, term_year)
