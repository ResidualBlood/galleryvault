from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

_BRACKET_RE = re.compile(r"[\(\[\{（【［][^\)\]\}）】］]*[\)\]\}）】］]")
_EXPLICIT_VOL_RE = re.compile(
    r"(?:"
    r"(?:vol(?:ume)?\.?|ch(?:apter)?\.?|ep(?:isode)?\.?|part|pt\.?|no\.?|#)\s*(\d+(?:\.\d+)?)"
    r"|第\s*(\d+(?:\.\d+)?)\s*[巻卷话話章回部期集編编]"
    r"|(\d+(?:\.\d+)?)\s*[巻卷话話章回部期集]"
    r"|\bv(\d+(?:\.\d+)?)\b"
    r")",
    re.IGNORECASE,
)
_CJK_CHAPTER_RE = re.compile(r"第\s*([一二三四五六七八九十百零〇]+)\s*[巻卷话話章回部期集編编]")
_ARC_PATTERNS: tuple[tuple[re.Pattern[str], float], ...] = (
    (re.compile(r"前[編编]\s*$"), 1.0),
    (re.compile(r"中[編编]\s*$"), 2.0),
    (re.compile(r"[後后][編编]\s*$"), 3.0),
    (re.compile(r"完[結结][編编]\s*$"), 99.0),
    (re.compile(r"(?:^|[\s\-–—・:：])上[巻卷]?\s*$"), 1.0),
    (re.compile(r"(?:^|[\s\-–—・:：])中[巻卷]?\s*$"), 2.0),
    (re.compile(r"(?:^|[\s\-–—・:：])下[巻卷]?\s*$"), 3.0),
)
_TRAILING_NUM_RE = re.compile(r"(?:^|[\s\-–—・~～:：._])(\d+(?:\.\d+)?)\s*[~～]?\s*$")
_TRAILING_ROMAN_RE = re.compile(r"(?:^|[\s\-–—・:：])(I|II|III|IV|V|VI|VII|VIII|IX|X)\s*$")
_ROMAN_MAP: dict[str, float] = {
    "I": 1.0,
    "II": 2.0,
    "III": 3.0,
    "IV": 4.0,
    "V": 5.0,
    "VI": 6.0,
    "VII": 7.0,
    "VIII": 8.0,
    "IX": 9.0,
    "X": 10.0,
}
_CJK_DIGITS: dict[str, int] = {
    "零": 0,
    "〇": 0,
    "一": 1,
    "二": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}
_YEAR_MIN = 1900.0
_MAX_TRAILING_VOLUME = 999.0


def _parse_cjk_number(text: str) -> float | None:
    if not text:
        return None
    if text in _CJK_DIGITS:
        return float(_CJK_DIGITS[text])
    total = 0
    current = 0
    for ch in text:
        if ch in _CJK_DIGITS:
            current = _CJK_DIGITS[ch]
        elif ch == "十":
            total += (current or 1) * 10
            current = 0
        elif ch == "百":
            total += (current or 1) * 100
            current = 0
        else:
            return None
    value = total + current
    return float(value) if value > 0 else None


def _strip_brackets(raw: str) -> str:
    prev = raw
    for _ in range(4):
        cleaned = _BRACKET_RE.sub(" ", prev)
        if cleaned == prev:
            break
        prev = cleaned
    return re.sub(r"\s+", " ", prev).strip()


def _extract_from_text(raw: str) -> float | None:
    text = (raw or "").strip()
    if not text:
        return None

    stripped = _strip_brackets(text)
    candidates = [stripped] if stripped else []
    if text != stripped:
        candidates.append(text)

    for candidate in candidates:
        matches = list(_EXPLICIT_VOL_RE.finditer(candidate))
        if matches:
            last = matches[-1]
            for group in last.groups():
                if group is not None:
                    return float(group)

        cjk_match = _CJK_CHAPTER_RE.search(candidate)
        if cjk_match:
            parsed = _parse_cjk_number(cjk_match.group(1))
            if parsed is not None:
                return parsed

    if stripped:
        for pattern, order in _ARC_PATTERNS:
            if pattern.search(stripped):
                return order

        num_match = _TRAILING_NUM_RE.search(stripped)
        if num_match:
            value = float(num_match.group(1))
            if value < _YEAR_MIN and value <= _MAX_TRAILING_VOLUME:
                return value

        roman_match = _TRAILING_ROMAN_RE.search(stripped)
        if roman_match:
            return _ROMAN_MAP[roman_match.group(1)]

    return None


def extract_volume_number(
    title: str | None, title_jpn: str | None = None
) -> float | None:
    for raw in (title, title_jpn):
        if not raw:
            continue
        found = _extract_from_text(raw)
        if found is not None:
            return found
    return None


def _posted_timestamp(value: Any) -> tuple[int, float]:
    if isinstance(value, datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
        return (0, dt.timestamp())
    if isinstance(value, str) and value.strip():
        try:
            dt = datetime.fromisoformat(value)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            return (0, dt.timestamp())
        except ValueError:
            return (1, 0.0)
    return (1, 0.0)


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


def series_member_sort_key(member: Any) -> tuple[int, float, int, float, int, int]:
    title, title_jpn, posted_at, is_local, tie_id = _member_fields(member)
    volume = extract_volume_number(title, title_jpn)
    missing_posted, posted_ts = _posted_timestamp(posted_at)
    if volume is not None:
        return (0, volume, missing_posted, posted_ts, is_local, tie_id)
    return (1, 0.0, missing_posted, posted_ts, is_local, tie_id)


def sort_series_members(members: list[Any]) -> list[Any]:
    return sorted(members, key=series_member_sort_key)
