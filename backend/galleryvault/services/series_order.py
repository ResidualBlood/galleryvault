from __future__ import annotations

import html
import math
import re
import unicodedata
from collections import Counter, deque
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import lru_cache
from typing import Any

from .duplicates import normalize_title
from .series_markers import (
    EDGE_PUNCTUATION,
    END_FILLER_RE,
    MONTH_DAY_RE,
    OMNIBUS_RE,
    ORDER_DATE_RE,
    ORDER_MARKER_RE,
    SUBTITLE_AFTER_RE,
    SUBTITLE_SPLIT_RE,
    arc_rank,
    is_english_pronoun,
    number_value,
)
from .series_titles import drop_wordy_parens, split_title

_ARC_OFFSETS = {1: 0.1, 2: 0.2, 3: 0.3, 99: 0.9}
_BRACKET_RE = re.compile(r"[\[【]([^\[\]【】]*)[\]】]")
_VOLUME_DIGITS_RE = re.compile(r"(?<!\d)\d{1,3}(?!\d)")
_PART_WORD_RE = re.compile(r"(?i:part|pt)(?![A-Za-z])")
_PARENTHESIZED_NUMBER_RE = re.compile(r"\( ?\d+ ?\)")
_SPAN_TOKEN_RE = re.compile(r"\d ?[\-~〜/] ?\d")
_MAX_BRACKET_NUMBER = 99
_SEQUEL_STEP = 0.005
_AFTER_FIRST = 1.5
_MAX_MARKERS = 8
_END_FILLER_WINDOW = 16
_TRIMMED = EDGE_PUNCTUATION.replace("+", "")

_Date = tuple[int, int, int]


@dataclass(frozen=True)
class _Number:
    stem: str
    value: float
    word: str


@dataclass(frozen=True)
class _Reading:
    numbers: tuple[_Number, ...]
    loose: tuple[_Number, ...]
    arc: int | None
    arc_stem: str
    date: _Date | None
    titled_date: bool
    whole: str
    head: str
    unended: str
    omnibus: bool


@dataclass(frozen=True)
class _Member:
    numbers: tuple[_Number, ...]
    loose: tuple[_Number, ...]
    number_stems: frozenset[str]
    arc: int | None
    arc_stems: frozenset[str]
    date: _Date | None
    titled_date: bool
    wholes: frozenset[str]
    heads: frozenset[str]
    unended: frozenset[str]
    omnibus: bool

    @property
    def stems(self) -> frozenset[str]:
        numbered = (n.stem for n in (*self.numbers, *self.loose))
        return frozenset({*numbered, *self.wholes, *self.heads} - {""})

    @property
    def offset(self) -> float:
        return _ARC_OFFSETS[self.arc] if self.arc is not None else 0.0


@dataclass(frozen=True)
class _Volume:
    value: float
    rank: float = 1.0
    number: _Number | None = None
    then: tuple[float, ...] = ()


def _stem(text: str) -> str:
    return normalize_title(_VOLUME_DIGITS_RE.sub("", text)).replace("・", "")


def _date_of(match: re.Match[str]) -> _Date:
    parts = match.groupdict()

    def first(prefix: str) -> int:
        return next(
            (int(v) for k, v in parts.items() if v and k[0] == prefix and k[1:].isdigit()), 0
        )

    return first("y"), first("m"), first("d")


def _unwrap_brackets(text: str) -> tuple[str, _Date | None]:
    dates: list[_Date] = []

    def unwrap(match: re.Match[str]) -> str:
        inner = match[1].strip()
        if match.start() == 0:
            return match[0]
        if found := ORDER_DATE_RE.fullmatch(inner):
            dates.append(_date_of(found))
            return " "
        if inner.isdigit():
            return f" ({inner}) " if 0 < int(inner) <= _MAX_BRACKET_NUMBER else match[0]
        return f" {inner} " if ORDER_MARKER_RE.fullmatch(inner) else match[0]

    return _BRACKET_RE.sub(unwrap, text), dates[0] if dates else None


def _take_date(body: str) -> tuple[str, _Date | None]:
    if found := ORDER_DATE_RE.search(body):
        return ORDER_DATE_RE.sub(" ", body), _date_of(found)
    if found := MONTH_DAY_RE.match(body):
        return body[found.end() :], (0, int(found["m"]), int(found["d"]))
    return body, None


def _trim(text: str) -> tuple[str, str]:
    unended = ""
    while True:
        text = text.strip().rstrip(_TRIMMED)
        filler = END_FILLER_RE.search(text, max(0, len(text) - _END_FILLER_WINDOW))
        if not filler:
            return text, unended
        unended = unended or text
        text = text[: filler.start()]


def _qualifier_follows(text: str, position: int) -> bool:
    while text[position : position + 1] == " ":
        position += 1
    following = ORDER_MARKER_RE.match(text, position)
    if not following:
        return False
    return arc_rank(following[0]) is not None or bool(_PART_WORD_RE.match(following[0]))


@lru_cache(maxsize=32768)
def _read(raw: str) -> _Reading:
    normalized = unicodedata.normalize("NFKC", html.unescape(raw)).strip()
    unwrapped, bracket_date = _unwrap_brackets(normalized)
    body = drop_wordy_parens(split_title(unwrapped)[2])
    body, body_date = _take_date(body)
    spaced = " ".join(body.split())
    text, unended = _trim(spaced)

    numbers: list[_Number] = []
    loose: list[_Number] = []
    arc: int | None = None
    arc_stem = ""
    for match in deque(ORDER_MARKER_RE.finditer(text), maxlen=_MAX_MARKERS):
        token = match[0]
        before = text[: match.start()]
        if is_english_pronoun(token, before):
            continue
        if (rank := arc_rank(token)) is not None:
            arc, arc_stem = rank, _stem(before)
            continue
        value = number_value(token)
        if value is None:
            continue
        number = _Number(_stem(before), value, token)
        after = text[match.end() :]
        if after.startswith("+"):
            number = _Number(number.stem, value + _SEQUEL_STEP, token)
        qualified = _qualifier_follows(text, match.end())
        if token[-1].isdigit() and after[:1].isalpha() and not qualified:
            continue
        if (
            not match["number"]
            or not after.strip(EDGE_PUNCTUATION)
            or SUBTITLE_AFTER_RE.match(after)
            or qualified
        ):
            numbers.append(number)
        elif after.startswith(" "):
            loose.append(number)

    split = SUBTITLE_SPLIT_RE.search(spaced)
    return _Reading(
        numbers=tuple(numbers),
        loose=tuple(loose),
        arc=arc,
        arc_stem=arc_stem,
        date=body_date or bracket_date,
        titled_date=body_date is not None,
        whole=_stem(text),
        head=_stem(spaced[: split.start()]) if split else "",
        unended=_stem(unended),
        omnibus=bool(OMNIBUS_RE.search(spaced)),
    )


def _read_member(title: str | None, title_jpn: str | None) -> _Member:
    readings = [_read(raw) for raw in (title, title_jpn) if isinstance(raw, str) and raw.strip()]
    return _Member(
        numbers=next((r.numbers for r in readings if r.numbers), ()),
        loose=tuple(n for r in readings for n in r.loose),
        number_stems=frozenset(n.stem for r in readings for n in r.numbers),
        arc=next((r.arc for r in readings if r.arc is not None), None),
        arc_stems=frozenset(r.arc_stem for r in readings if r.arc_stem),
        date=next((r.date for r in readings if r.date), None),
        titled_date=any(r.titled_date for r in readings),
        wholes=frozenset(r.whole for r in readings),
        heads=frozenset(r.head for r in readings if r.head),
        unended=frozenset(r.unended for r in readings if r.unended),
        omnibus=any(r.omnibus for r in readings),
    )


def extract_volume_number(title: str | None, title_jpn: str | None = None) -> float | None:
    member = _read_member(title, title_jpn)
    if member.numbers:
        return member.numbers[-1].value + member.offset
    return float(member.arc) if member.arc is not None else None


def _is_named(member: _Member, lead: set[str], arc_stems: set[str]) -> bool:
    return bool((member.wholes | member.unended) & lead) or any(
        len(whole) >= 4 and any(stem.startswith(whole) for stem in arc_stems)
        for whole in member.wholes
    )


def _finales(members: list[_Member], shared: Counter[str]) -> set[int]:
    numbered = {stem for member in members for stem in member.number_stems}
    return {
        i
        for i, member in enumerate(members)
        if member.unended
        and not member.unended & numbered
        and any(shared[stem] >= 2 for stem in member.wholes | member.heads)
    }


def _fill_first(
    members: list[_Member],
    volumes: list[_Volume | None],
    lead: set[str],
    arc_stems: set[str],
    finales: set[int],
) -> None:
    firsts = [
        v
        for m, v in zip(members, volumes, strict=True)
        if v is not None and v.value < _AFTER_FIRST and not m.omnibus
    ]
    explicit = any(
        v.number is not None and not _SPAN_TOKEN_RE.search(v.number.word) for v in firsts
    )
    free = [
        i
        for i, (m, v) in enumerate(zip(members, volumes, strict=True))
        if v is None and m.arc is None and not m.titled_date and i not in finales
    ]
    named = [i for i in free if _is_named(members[i], lead, arc_stems)]
    if not named:
        if firsts:
            return
        headed = [i for i in free if members[i].heads & lead and not members[i].loose]
        shared_wholes = members[headed[0]].wholes - {""} if headed else frozenset()
        named = [i for i in free if members[i].wholes & shared_wholes and not members[i].loose]
    for i in named:
        volumes[i] = _Volume(1.0, 1.2 if explicit else 0.0)


def _numbered(
    member: _Member, number: _Number, numbers: tuple[_Number, ...]
) -> _Volume:
    later = numbers[numbers.index(number) + 1 :] if number in numbers else ()
    return _Volume(
        number.value + member.offset, number=number, then=tuple(n.value for n in later)
    )


def _volumes(members: list[_Member]) -> list[_Volume | None]:
    shared = Counter(stem for member in members for stem in member.stems)
    volumes: list[_Volume | None] = [None] * len(members)
    lead: set[str] = set()
    arc_stems: set[str] = set()
    for i, member in enumerate(members):
        if member.numbers:
            number = next((n for n in member.numbers if shared[n.stem] >= 2), member.numbers[-1])
            volumes[i] = _numbered(member, number, member.numbers)
            lead |= member.number_stems
        elif member.arc is not None:
            arc_stems.update(member.arc_stems)
    lead |= arc_stems
    finales = _finales(members, shared)
    for i in finales:
        lead |= members[i].wholes | members[i].heads

    _fill_first(members, volumes, lead, arc_stems, finales)
    for i, member in enumerate(members):
        if volumes[i] is None and member.date is None:
            number = next((n for n in member.loose if shared[n.stem] >= 2), None)
            if number:
                volumes[i] = _numbered(member, number, member.loose)
                lead.add(number.stem)
    _fill_first(members, volumes, lead, arc_stems, finales)
    for i, member in enumerate(members):
        if volumes[i] is None and member.arc is not None:
            volumes[i] = _Volume(float(member.arc))
        elif volumes[i] is None and i in finales:
            volumes[i] = _Volume(math.inf)
    return volumes


def _is_apart(wholes: frozenset[str], stems: set[str]) -> bool:
    return bool(stems) and not any(stem.startswith(whole) for stem in stems for whole in wholes)


def _extends(wholes: frozenset[str], others: set[str]) -> bool:
    return any(whole != other and whole.startswith(other) for other in others for whole in wholes)


def _sorts_by_date(member: _Member, volume: _Volume | None, parts_are_dated: bool) -> bool:
    if member.date is None:
        return False
    if volume is None:
        return True
    if volume.number is None:
        return member.titled_date
    word = volume.number.word
    if _PARENTHESIZED_NUMBER_RE.fullmatch(word):
        return True
    return parts_are_dated and bool(_PART_WORD_RE.match(word))


def _posted_timestamp(value: Any) -> tuple[int, float]:
    if isinstance(value, str) and value.strip():
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return (1, 0.0)
    if not isinstance(value, datetime):
        return (1, 0.0)
    aware = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return (0, aware.timestamp())


def _member_fields(member: Any) -> tuple[str | None, str | None, Any, int, int]:
    if isinstance(member, dict):
        is_local = 0 if member.get("is_local") else 1
        tie_id = int(member.get("gallery_id") or member.get("gid") or 0)
        return (
            member.get("title"),
            member.get("title_jpn"),
            member.get("posted_at"),
            is_local,
            tie_id,
        )
    is_local = 0 if getattr(member, "is_local", True) else 1
    tie_id = int(getattr(member, "id", None) or getattr(member, "gid", None) or 0)
    return (
        getattr(member, "title", None),
        getattr(member, "title_jpn", None),
        getattr(member, "posted_at", None),
        is_local,
        tie_id,
    )


def _age(member: Any) -> tuple[int, float, int, int]:
    _, _, posted_at, is_local, tie_id = _member_fields(member)
    return (*_posted_timestamp(posted_at), is_local, tie_id)


def sort_series_members(members: list[Any]) -> list[Any]:
    members = sorted(members, key=_age)
    fields = [_member_fields(member) for member in members]
    read = [_read_member(title, title_jpn) for title, title_jpn, *_ in fields]
    volumes = _volumes(read)

    parts_are_dated = not any(
        v is not None
        and v.number is not None
        and m.date is None
        and _PART_WORD_RE.match(v.number.word)
        for m, v in zip(read, volumes, strict=True)
    )
    dated_only = sum(
        v is None and m.date is not None for m, v in zip(read, volumes, strict=True)
    )
    mostly_dated = dated_only > sum(v is not None for v in volumes)
    by_date = [
        _sorts_by_date(m, v, parts_are_dated) or (mostly_dated and m.date is not None)
        for m, v in zip(read, volumes, strict=True)
    ]
    numbered_stems: dict[_Date, set[str]] = {}
    wholes_by_date: dict[_Date, set[str]] = {}
    wholes_by_value: dict[float, set[str]] = {}
    for member, volume, dated in zip(read, volumes, by_date, strict=True):
        if dated:
            if volume is None:
                wholes_by_date.setdefault(member.date, set()).update(member.wholes)
            elif volume.number is not None:
                numbered_stems.setdefault(member.date, set()).add(volume.number.stem)
        elif volume is not None:
            wholes_by_value.setdefault(volume.value, set()).update(member.wholes)
    has_numbered_work = any(
        v is not None and not m.omnibus for m, v in zip(read, volumes, strict=True)
    )

    def key(index: int) -> tuple[Any, ...]:
        member, volume = read[index], volumes[index]
        tail = _age(members[index])
        value = volume.value if volume else 0.0
        if member.omnibus and not has_numbered_work:
            return (4, value, 0.0, 0.0, volume.then if volume else (), *tail)
        if by_date[index]:
            year, month, day = member.date
            stems = numbered_stems.get(member.date, set())
            extra = volume is None and (
                _is_apart(member.wholes, stems)
                or _extends(member.wholes, wholes_by_date[member.date])
            )
            return (2, year * 10000 + month * 100 + day, float(extra), value, (), *tail)
        if volume is None:
            return (3, 0.0, 0.0, 0.0, (), *tail)
        extra = _extends(member.wholes, wholes_by_value[volume.value])
        return (int(member.omnibus), value, volume.rank, float(extra), volume.then, *tail)

    return [members[index] for index in sorted(range(len(members)), key=key)]
