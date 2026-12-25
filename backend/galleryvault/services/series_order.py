from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

_BRACKET_RE = re.compile(
    r"([\(\[\{（【［])([^\(\[\{（【［\)\]\}）】］]*)([\)\]\}）】］])"
)
_BRACKET_PAIRS: dict[str, str] = {
    "(": ")",
    "[": "]",
    "{": "}",
    "（": "）",
    "【": "】",
    "［": "］",
}

_DATE_YMD_RE = re.compile(
    r"(?<!\d)(199\d|20\d\d)\s*(?:[-/.]|年)\s*(0?[1-9]|1[0-2])\s*(?:[-/.]|月)\s*(0?[1-9]|[12]\d|3[01])(?:\s*日)?(?!\d)"
)
_DATE_COMPACT_RE = re.compile(
    r"(?<!\d)(199\d|20\d\d)(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(?!\d)"
)
_DATE_YM_RE = re.compile(
    r"(?<!\d)(199\d|20\d\d)\s*(?:[-/.]|年)\s*(0?[1-9]|1[0-2])(?:\s*月)?(?![\dA-Za-z])"
)

_EXPLICIT_NO_UPPER_RE = re.compile(
    r"(?<![A-Za-z0-9])No\.?\s*(\d+(?:\.\d+)?)(?![A-Za-z0-9]|-[A-Za-z])"
)
_EXPLICIT_VOL_STRICT_RE = re.compile(
    r"(?:"
    r"(?<![A-Za-z0-9])(?:vol(?:ume)?\.?|ch(?:apter)?\.?|ep(?:isode)?\.?|part\.?|pt\.?|no\.)\s*(\d+(?:\.\d+)?)(?![A-Za-z0-9]|-[A-Za-z])"
    r"|(?<![A-Za-z0-9])#\s*(\d+(?:\.\d+)?)(?![A-Za-z0-9]|-[A-Za-z])"
    r"|第\s*(\d+(?:\.\d+)?)\s*[巻卷话話章回部期集編编]"
    r"|(?<!\d)(\d+(?:\.\d+)?)\s*(?:[巻卷话話章部期集]|日目)"
    r")",
    re.IGNORECASE,
)
_EXPLICIT_V_TAIL_RE = re.compile(
    r"(?<![A-Za-z0-9])v(\d+(?:\.\d+)?)\s*$",
    re.IGNORECASE,
)
_CJK_CHAPTER_RE = re.compile(
    r"第\s*([一二三四五六七八九十百零〇]+)\s*[巻卷话話章回部期集編编]"
)

_ARC_FULL_MAP: dict[str, float] = {
    "上": 1.0,
    "上巻": 1.0,
    "上卷": 1.0,
    "前編": 1.0,
    "前编": 1.0,
    "前篇": 1.0,
    "zenpen": 1.0,
    "中": 2.0,
    "中巻": 2.0,
    "中卷": 2.0,
    "中編": 2.0,
    "中编": 2.0,
    "中篇": 2.0,
    "chuuhen": 2.0,
    "chuhen": 2.0,
    "下": 3.0,
    "下巻": 3.0,
    "下卷": 3.0,
    "後編": 3.0,
    "后编": 3.0,
    "後篇": 3.0,
    "后篇": 3.0,
    "kouhen": 3.0,
    "kohen": 3.0,
    "完結編": 99.0,
    "完结编": 99.0,
    "完結篇": 99.0,
    "完结篇": 99.0,
}

_ARC_ORDER_TO_OFFSET: dict[float, float] = {
    1.0: 0.1,
    2.0: 0.2,
    3.0: 0.3,
    99.0: 0.9,
}

_ARC_TAIL_PATTERNS: tuple[tuple[re.Pattern[str], float], ...] = (
    (re.compile(r"前[編编篇]\s*$"), 1.0),
    (re.compile(r"中[編编篇]\s*$"), 2.0),
    (re.compile(r"[後后][編编篇]\s*$"), 3.0),
    (re.compile(r"完[結结][編编篇]\s*$"), 99.0),
    (re.compile(r"(?<![A-Za-z0-9])zenpen\s*$", re.IGNORECASE), 1.0),
    (re.compile(r"(?<![A-Za-z0-9])chuu?hen\s*$", re.IGNORECASE), 2.0),
    (re.compile(r"(?<![A-Za-z0-9])kou?hen\s*$", re.IGNORECASE), 3.0),
    (re.compile(r"(?:^|[\s\-–—・:：])上[巻卷]\s*$"), 1.0),
    (re.compile(r"(?:^|[\s\-–—・:：])中[巻卷]\s*$"), 2.0),
    (re.compile(r"(?:^|[\s\-–—・:：])下[巻卷]\s*$"), 3.0),
    (re.compile(r"[\s\-–—・:：]上\s*$"), 1.0),
    (re.compile(r"[\s\-–—・:：]中\s*$"), 2.0),
    (re.compile(r"[\s\-–—・:：]下\s*$"), 3.0),
)

_CIRCLED_MAP: dict[str, float] = {
    ch: float(idx)
    for idx, ch in enumerate("①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳", start=1)
}
_CIRCLED_TAIL_RE = re.compile(r"([①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳])\s*$")

_UNICODE_ROMAN_MAP: dict[str, float] = {
    "Ⅰ": 1.0,
    "Ⅱ": 2.0,
    "Ⅲ": 3.0,
    "Ⅳ": 4.0,
    "Ⅴ": 5.0,
    "Ⅵ": 6.0,
    "Ⅶ": 7.0,
    "Ⅷ": 8.0,
    "Ⅸ": 9.0,
    "Ⅹ": 10.0,
    "Ⅺ": 11.0,
    "Ⅻ": 12.0,
    "ⅰ": 1.0,
    "ⅱ": 2.0,
    "ⅲ": 3.0,
    "ⅳ": 4.0,
    "ⅴ": 5.0,
    "ⅵ": 6.0,
    "ⅶ": 7.0,
    "ⅷ": 8.0,
    "ⅸ": 9.0,
    "ⅹ": 10.0,
    "ⅺ": 11.0,
    "ⅻ": 12.0,
}
_ASCII_ROMAN_MAP: dict[str, float] = {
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
    "XI": 11.0,
    "XII": 12.0,
    "XIII": 13.0,
    "XIV": 14.0,
    "XV": 15.0,
    "XVI": 16.0,
    "XVII": 17.0,
    "XVIII": 18.0,
    "XIX": 19.0,
    "XX": 20.0,
}
_UNICODE_ROMAN_TAIL_RE = re.compile(r"([ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩⅪⅫⅰⅱⅲⅳⅴⅵⅶⅷⅸⅹⅺⅻ])\s*$")
_ASCII_ROMAN_TAIL_RE = re.compile(
    r"(?:^|[\s\-–—・:：]|[^\x00-\x7f])(XX|XIX|XVIII|XVII|XVI|XV|XIV|XIII|XII|XI|X|IX|VIII|VII|VI|V|IV|III|II|I)\s*$"
)
_ENGLISH_I_PRECEDING_RE = re.compile(
    r"(?:\b(?:and|or|am|but|that|what|when|where|how|why|if|as|for|to|of|with|than|like)\s+)$",
    re.IGNORECASE,
)

_TRAILING_PLUS_NUM_RE = re.compile(r"(?<!\d)(\d+)\s*[+＋]\s*(\d+)\s*$")
_TRAILING_SEPARATED_NUM_RE = re.compile(
    r"(?:^|[\s\-–—・~～:：._])(\d+(?:\.\d+)?)\s*$"
)
_TRAILING_ATTACHED_NUM_RE = re.compile(r"(?<!\d)(\d+(?:\.\d+)?)\s*$")
_TRAILING_DECOR_RE = re.compile(r"[\s~～〜!！?？。・\-–—:：]+$")
_PURE_NUM_RE = re.compile(r"^(\d+(?:\.\d+)?)$")
_NORM_STRIP_RE = re.compile(r"[\s\-–—・~～〜:：._!！?？、。,，'\"`´’‘/\\|]+")
_PART_MARKER_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:part\.?|pt\.?)\s*\d+",
    re.IGNORECASE,
)
_OMNIBUS_RE = re.compile(r"soushuuhen|総集編|总集篇|总集编|合集", re.IGNORECASE)
_PREFIX_VOL_RE = re.compile(
    r"^([\s\-–—・~～〜:：._]*)(\d+(?:\.\d+)?)"
    r"(?:\s*(前[編编篇]|中[編编篇]|[後后][編编篇]|zenpen|chuu?hen|kou?hen))?"
    r"(?:$|[\s\-–—・~～〜:：._!！?？])",
    re.IGNORECASE,
)
_BODY_MID_NUM_RE = re.compile(
    r"([\s\-–—・~～〜:：._])(\d+(?:\.\d+)?)(?:$|[\s\-–—・~～〜:：._])"
)
_SUB_ARC_OFFSET: dict[str, float] = {
    "前編": 0.1,
    "前编": 0.1,
    "前篇": 0.1,
    "zenpen": 0.1,
    "中編": 0.2,
    "中编": 0.2,
    "中篇": 0.2,
    "chuuhen": 0.2,
    "chuhen": 0.2,
    "後編": 0.3,
    "后编": 0.3,
    "後篇": 0.3,
    "后篇": 0.3,
    "kouhen": 0.3,
    "kohen": 0.3,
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
_YEAR_MAX = 2099.0
_MAX_TRAILING_VOLUME = 999.0


@dataclass(frozen=True)
class _ParsedTitle:
    kind: str
    volume: float | None
    date_key: tuple[int, int, int] | None
    base_key: str
    full_key: str
    body: str
    is_omnibus: bool
    base_text: str = ""
    arc_offset: float = 0.0
    is_part: bool = False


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


def _normalize_key(text: str) -> str:
    nfkc = unicodedata.normalize("NFKC", text or "").lower()
    return _NORM_STRIP_RE.sub("", nfkc)


def _is_year(value: float) -> bool:
    return value.is_integer() and _YEAR_MIN <= value <= _YEAR_MAX


def _extract_date_and_clean(text: str) -> tuple[tuple[int, int, int] | None, str]:
    best: tuple[int, int, int] | None = None
    cleaned = text

    for pattern, has_day in (
        (_DATE_YMD_RE, True),
        (_DATE_COMPACT_RE, True),
        (_DATE_YM_RE, False),
    ):
        matches = list(pattern.finditer(cleaned))
        if not matches:
            continue
        last = matches[-1]
        year = int(last.group(1))
        month = int(last.group(2))
        day = int(last.group(3)) if has_day else 0
        if best is None:
            best = (year, month, day)
        cleaned = pattern.sub(" ", cleaned)

    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return best, cleaned


def _parse_full_bracket_token(
    inner: str, *, allow_bare_number: bool
) -> tuple[str, float, bool] | None:
    content = inner.strip()
    if not content:
        return None
    arc_val = _ARC_FULL_MAP.get(content)
    if arc_val is None:
        arc_val = _ARC_FULL_MAP.get(content.lower())
    if arc_val is not None:
        return ("arc", arc_val, False)
    if content in _CIRCLED_MAP:
        return ("volume", _CIRCLED_MAP[content], False)
    if content in _UNICODE_ROMAN_MAP:
        return ("volume", _UNICODE_ROMAN_MAP[content], False)
    if content in _ASCII_ROMAN_MAP:
        return ("volume", _ASCII_ROMAN_MAP[content], False)

    m_strict = _EXPLICIT_VOL_STRICT_RE.fullmatch(content)
    if m_strict:
        for group in m_strict.groups():
            if group is not None:
                return ("volume", float(group), bool(_PART_MARKER_RE.fullmatch(content)))

    m_no = _EXPLICIT_NO_UPPER_RE.fullmatch(content)
    if m_no:
        return ("volume", float(m_no.group(1)), False)

    m_cjk = _CJK_CHAPTER_RE.fullmatch(content)
    if m_cjk:
        parsed = _parse_cjk_number(m_cjk.group(1))
        if parsed is not None:
            return ("volume", parsed, False)

    if allow_bare_number:
        m_num = _PURE_NUM_RE.fullmatch(content)
        if m_num:
            val = float(m_num.group(1))
            if not _is_year(val) and 0 < val <= 99:
                return ("volume", val, False)

    return None


def _split_brackets(raw: str) -> tuple[str, list[tuple[int, str]]]:
    extracted: list[tuple[int, str]] = []
    text = raw
    for _ in range(6):
        found = False

        def repl(match: re.Match[str]) -> str:
            nonlocal found
            open_b, inner, close_b = match.group(1), match.group(2), match.group(3)
            if _BRACKET_PAIRS.get(open_b) != close_b:
                return match.group(0)
            found = True
            extracted.append((match.start(), inner))
            return " "

        next_text = _BRACKET_RE.sub(repl, text)
        if not found or next_text == text:
            break
        text = next_text
    cleaned = re.sub(r"\s+", " ", text).strip()
    return cleaned, extracted


def _match_explicit_in_body(body: str) -> tuple[float, int, int, bool] | None:
    hits: list[tuple[int, int, float, bool]] = []
    for pattern in (_EXPLICIT_VOL_STRICT_RE, _EXPLICIT_NO_UPPER_RE, _EXPLICIT_V_TAIL_RE):
        for match in pattern.finditer(body):
            for group in match.groups():
                if group is not None:
                    is_part = bool(_PART_MARKER_RE.match(match.group(0)))
                    hits.append((match.start(), match.end(), float(group), is_part))
                    break
    for match in _CJK_CHAPTER_RE.finditer(body):
        parsed = _parse_cjk_number(match.group(1))
        if parsed is not None:
            hits.append((match.start(), match.end(), parsed, False))
    if not hits:
        return None
    hits.sort(key=lambda item: (item[0], item[1]))
    start, end, val, is_part = hits[-1]
    return val, start, end, is_part


def _strip_tail_arc(text: str) -> tuple[float, str] | None:
    cleaned = _TRAILING_DECOR_RE.sub("", text).strip()
    if not cleaned:
        return None
    for pattern, order in _ARC_TAIL_PATTERNS:
        m_arc = pattern.search(cleaned)
        if m_arc:
            base_str = _TRAILING_DECOR_RE.sub("", cleaned[: m_arc.start()]).strip()
            return order, base_str
    return None


def _extract_trailing_volume(text: str) -> tuple[float, str] | None:
    trimmed = _TRAILING_DECOR_RE.sub("", text).strip()
    if not trimmed:
        return None

    m_circled = _CIRCLED_TAIL_RE.search(trimmed)
    if m_circled:
        return _CIRCLED_MAP[m_circled.group(1)], trimmed[: m_circled.start()].strip()

    m_uroman = _UNICODE_ROMAN_TAIL_RE.search(trimmed)
    if m_uroman:
        return _UNICODE_ROMAN_MAP[m_uroman.group(1)], trimmed[: m_uroman.start()].strip()

    m_aroman = _ASCII_ROMAN_TAIL_RE.search(trimmed)
    if m_aroman:
        roman_tok = m_aroman.group(1)
        prefix = trimmed[: m_aroman.start(1)]
        if roman_tok != "I" or not _ENGLISH_I_PRECEDING_RE.search(prefix):
            return _ASCII_ROMAN_MAP[roman_tok], prefix.strip()

    m_plus = _TRAILING_PLUS_NUM_RE.search(trimmed)
    if m_plus:
        main_val = float(m_plus.group(1))
        extra_val = float(m_plus.group(2))
        if not _is_year(main_val) and main_val <= _MAX_TRAILING_VOLUME:
            return main_val + min(extra_val, 99.0) * 0.01, trimmed[: m_plus.start()].strip()

    m_sep_num = _TRAILING_SEPARATED_NUM_RE.search(trimmed)
    if m_sep_num:
        val = float(m_sep_num.group(1))
        if not _is_year(val) and val <= _MAX_TRAILING_VOLUME:
            return val, trimmed[: m_sep_num.start()].strip()

    m_att_num = _TRAILING_ATTACHED_NUM_RE.search(trimmed)
    if m_att_num and m_att_num.start(1) > 0:
        val = float(m_att_num.group(1))
        if not _is_year(val) and val <= _MAX_TRAILING_VOLUME:
            return val, trimmed[: m_att_num.start(1)].strip()

    return None


def _parse_single_title(raw: str) -> _ParsedTitle:
    text = raw.strip() if isinstance(raw, str) else ""
    if not text:
        return _ParsedTitle("none", None, None, "", "", "", False)

    stripped, bracket_items = _split_brackets(text)
    if "|" in stripped:
        stripped = stripped.split("|", 1)[0].strip()
    full_key = _normalize_key(stripped)
    is_omnibus = bool(_OMNIBUS_RE.search(stripped))

    bracket_vol: float | None = None
    bracket_is_part = False
    bracket_arc: float | None = None
    bracket_date: tuple[int, int, int] | None = None
    for pos, inner in bracket_items:
        token = _parse_full_bracket_token(inner, allow_bare_number=pos > 0)
        if token is not None:
            t_kind, t_val, t_part = token
            if t_kind == "volume":
                bracket_vol = t_val
                bracket_is_part = t_part
            else:
                bracket_arc = t_val
        else:
            d_key, rem = _extract_date_and_clean(inner)
            if d_key is not None and not rem:
                bracket_date = d_key

    date_key, body_no_date = _extract_date_and_clean(stripped)
    effective_date = date_key or bracket_date

    explicit = _match_explicit_in_body(body_no_date)
    if explicit is not None:
        vol, start, end, is_part = explicit
        base_str = (body_no_date[:start] + " " + body_no_date[end:]).strip()
        tail_arc = _strip_tail_arc(base_str)
        if tail_arc is not None:
            arc_order, base_str = tail_arc
            vol += _ARC_ORDER_TO_OFFSET.get(arc_order, 0.0)
        elif bracket_arc is not None:
            vol += _ARC_ORDER_TO_OFFSET.get(bracket_arc, 0.0)
        return _ParsedTitle(
            "volume",
            vol,
            effective_date,
            _normalize_key(base_str),
            full_key,
            body_no_date,
            is_omnibus,
            base_text=base_str,
            is_part=is_part,
        )

    if bracket_vol is not None:
        vol = bracket_vol
        if bracket_arc is not None:
            vol += _ARC_ORDER_TO_OFFSET.get(bracket_arc, 0.0)
        return _ParsedTitle(
            "volume",
            vol,
            effective_date,
            full_key,
            full_key,
            body_no_date,
            is_omnibus,
            base_text=body_no_date,
            is_part=bracket_is_part,
        )

    if date_key is not None:
        return _ParsedTitle(
            "date", None, date_key, _normalize_key(body_no_date), full_key, body_no_date, is_omnibus
        )

    trimmed = _TRAILING_DECOR_RE.sub("", body_no_date).strip()
    if trimmed:
        tail_arc = _strip_tail_arc(trimmed)
        if tail_arc is not None:
            arc_order, before_arc = tail_arc
            arc_offset = _ARC_ORDER_TO_OFFSET.get(arc_order, 0.0)
            trailing_before = _extract_trailing_volume(before_arc)
            if trailing_before is not None:
                vol, base_str = trailing_before
                return _ParsedTitle(
                    "volume",
                    vol + arc_offset,
                    effective_date,
                    _normalize_key(base_str),
                    full_key,
                    trimmed,
                    is_omnibus,
                    base_text=base_str,
                    arc_offset=arc_offset,
                )
            return _ParsedTitle(
                "arc",
                arc_order,
                effective_date,
                _normalize_key(before_arc),
                full_key,
                trimmed,
                is_omnibus,
                base_text=before_arc,
                arc_offset=arc_offset,
            )

        trailing = _extract_trailing_volume(trimmed)
        if trailing is not None:
            vol, base_str = trailing
            arc_offset = 0.0
            if bracket_arc is not None:
                arc_offset = _ARC_ORDER_TO_OFFSET.get(bracket_arc, 0.0)
                vol += arc_offset
            return _ParsedTitle(
                "volume",
                vol,
                effective_date,
                _normalize_key(base_str),
                full_key,
                trimmed,
                is_omnibus,
                base_text=base_str,
                arc_offset=arc_offset,
            )

    if bracket_arc is not None:
        arc_offset = _ARC_ORDER_TO_OFFSET.get(bracket_arc, 0.0)
        return _ParsedTitle(
            "arc",
            bracket_arc,
            effective_date,
            full_key,
            full_key,
            trimmed,
            is_omnibus,
            base_text=trimmed,
            arc_offset=arc_offset,
        )

    if bracket_date is not None:
        return _ParsedTitle(
            "date", None, bracket_date, _normalize_key(body_no_date), full_key, trimmed, is_omnibus
        )

    return _ParsedTitle("none", None, None, full_key, full_key, trimmed, is_omnibus)


def _parse_member_titles(
    title: str | None, title_jpn: str | None = None
) -> _ParsedTitle:
    first_parsed: _ParsedTitle | None = None
    for raw in (title, title_jpn):
        if not isinstance(raw, str) or not raw.strip():
            continue
        parsed = _parse_single_title(raw)
        if first_parsed is None:
            first_parsed = parsed
        if parsed.kind != "none":
            return parsed
    return first_parsed or _ParsedTitle("none", None, None, "", "", "", False)


def extract_volume_number(
    title: str | None, title_jpn: str | None = None
) -> float | None:
    parsed = _parse_member_titles(title, title_jpn)
    return parsed.volume if parsed.kind in ("volume", "arc") else None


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


def _extract_after_prefix(
    body: str, prefix: str, *, require_separator: bool = False
) -> tuple[float, bool] | None:
    if not body or not prefix:
        return None
    norm_body = unicodedata.normalize("NFKC", body).lower()
    norm_prefix = unicodedata.normalize("NFKC", prefix).lower()
    if not norm_body.startswith(norm_prefix):
        return None
    rem = norm_body[len(norm_prefix) :]
    match = _PREFIX_VOL_RE.match(rem)
    if not match:
        return None
    sep = match.group(1) or ""
    if require_separator and not sep:
        return None
    val = float(match.group(2))
    if _is_year(val) or val > _MAX_TRAILING_VOLUME:
        return None
    arc = (match.group(3) or "").lower()
    sub_offset = _SUB_ARC_OFFSET.get(arc, 0.0)
    return val + sub_offset, bool(arc)


def _key_for_parsed(
    parsed: _ParsedTitle,
    *,
    implicit_vol_one: bool,
    prefix_vol: float | None,
    has_non_omnibus_vol: bool,
    use_date_part: bool,
    is_omnibus: bool,
    posted_at: Any,
    is_local: int,
    tie_id: int,
) -> tuple[int, float, float, int, float, int, int]:
    missing_posted, posted_ts = _posted_timestamp(posted_at)
    if is_omnibus and not has_non_omnibus_vol:
        return (4, parsed.volume or 0.0, 0.0, missing_posted, posted_ts, is_local, tie_id)
    omnibus_bucket = 1 if (is_omnibus and has_non_omnibus_vol) else 0
    if parsed.kind == "volume" and parsed.volume is not None:
        if use_date_part and parsed.is_part and parsed.date_key is not None:
            y, m, d = parsed.date_key
            return (
                2,
                float(y * 10000 + m * 100 + d),
                parsed.volume,
                missing_posted,
                posted_ts,
                is_local,
                tie_id,
            )
        return (omnibus_bucket, parsed.volume, 1.0, missing_posted, posted_ts, is_local, tie_id)
    if prefix_vol is not None:
        return (omnibus_bucket, prefix_vol, 1.5, missing_posted, posted_ts, is_local, tie_id)
    if parsed.kind == "arc" and parsed.volume is not None:
        return (omnibus_bucket, parsed.volume, 1.0, missing_posted, posted_ts, is_local, tie_id)
    if implicit_vol_one:
        return (0, 1.0, 0.0, missing_posted, posted_ts, is_local, tie_id)
    if parsed.kind == "date" and parsed.date_key is not None:
        y, m, d = parsed.date_key
        return (2, float(y * 10000 + m * 100 + d), 0.0, missing_posted, posted_ts, is_local, tie_id)
    return (3, 0.0, 0.0, missing_posted, posted_ts, is_local, tie_id)


def series_member_sort_key(member: Any) -> tuple[int, float, float, int, float, int, int]:
    title, title_jpn, posted_at, is_local, tie_id = _member_fields(member)
    parsed = _parse_member_titles(title, title_jpn)
    is_omnibus = parsed.is_omnibus or any(
        isinstance(raw, str) and bool(_OMNIBUS_RE.search(raw))
        for raw in (title, title_jpn)
    )
    return _key_for_parsed(
        parsed,
        implicit_vol_one=False,
        prefix_vol=None,
        has_non_omnibus_vol=False,
        use_date_part=True,
        is_omnibus=is_omnibus,
        posted_at=posted_at,
        is_local=is_local,
        tie_id=tie_id,
    )


def sort_series_members(members: list[Any]) -> list[Any]:
    records: list[tuple[Any, _ParsedTitle, Any, int, int, set[str], list[str], bool]] = []
    numbered_bases: set[str] = set()
    arc_bases: set[str] = set()
    candidate_prefixes: dict[str, bool] = {}
    mid_prefix_members: dict[str, set[int]] = {}

    for idx, member in enumerate(members):
        title, title_jpn, posted_at, is_local, tie_id = _member_fields(member)
        parsed = _parse_member_titles(title, title_jpn)
        full_keys: set[str] = set()
        bodies: list[str] = []
        is_omnibus = parsed.is_omnibus
        for raw in (title, title_jpn):
            if isinstance(raw, str) and raw.strip():
                p = _parse_single_title(raw)
                if p.is_omnibus:
                    is_omnibus = True
                if p.full_key:
                    full_keys.add(p.full_key)
                if p.body:
                    bodies.append(p.body)
                    if p.kind == "none" and len(p.body) >= 4:
                        candidate_prefixes.setdefault(p.body, False)
                    for match in _BODY_MID_NUM_RE.finditer(p.body):
                        num_val = float(match.group(2))
                        if _is_year(num_val) or num_val > _MAX_TRAILING_VOLUME:
                            continue
                        pre = p.body[: match.start()].strip()
                        if pre:
                            mid_prefix_members.setdefault(pre, set()).add(idx)
                if p.kind == "volume" and p.base_key:
                    numbered_bases.add(p.base_key)
                    if p.base_text:
                        req_sep = len(p.base_text) < 4 and p.base_text.isascii()
                        candidate_prefixes[p.base_text] = req_sep
                elif p.kind == "arc" and p.base_key:
                    arc_bases.add(p.base_key)
        if parsed.kind == "volume" and parsed.base_key:
            numbered_bases.add(parsed.base_key)
        elif parsed.kind == "arc" and parsed.base_key:
            arc_bases.add(parsed.base_key)
        records.append(
            (member, parsed, posted_at, is_local, tie_id, full_keys, bodies, is_omnibus)
        )

    for pre, member_ids in mid_prefix_members.items():
        if len(member_ids) >= 2 and pre not in candidate_prefixes:
            req_sep = len(pre) < 4 and pre.isascii()
            candidate_prefixes[pre] = req_sep

    volume_bases = set(numbered_bases)
    prefix_vols: list[float | None] = [None] * len(records)
    if candidate_prefixes:
        ordered_prefixes = sorted(
            candidate_prefixes.items(), key=lambda pair: len(pair[0]), reverse=True
        )
        for idx, (_, parsed, _, _, _, full_keys, bodies, _) in enumerate(records):
            if parsed.kind not in ("none", "arc"):
                continue
            if parsed.kind == "none" and (full_keys & volume_bases):
                continue
            for body in bodies:
                for prefix, req_sep in ordered_prefixes:
                    found = _extract_after_prefix(body, prefix, require_separator=req_sep)
                    if found is not None:
                        vol, has_inline_arc = found
                        if parsed.kind == "arc" and not has_inline_arc:
                            vol += parsed.arc_offset
                        prefix_vols[idx] = vol
                        numbered_bases.add(_normalize_key(prefix))
                        break
                if prefix_vols[idx] is not None:
                    break

    has_undated_part = any(
        parsed.kind == "volume" and parsed.is_part and parsed.date_key is None
        for _, parsed, _, _, _, _, _, _ in records
    )
    use_date_part = not has_undated_part

    has_non_omnibus_vol = any(
        (not is_omnibus)
        and (
            parsed.kind in ("volume", "arc")
            or prefix_vols[idx] is not None
        )
        for idx, (_, parsed, _, _, _, _, _, is_omnibus) in enumerate(records)
    )

    keyed = []
    for idx, (
        member,
        parsed,
        posted_at,
        is_local,
        tie_id,
        full_keys,
        _,
        is_omnibus,
    ) in enumerate(records):
        p_vol = prefix_vols[idx]
        implicit_one = (
            parsed.kind == "none"
            and p_vol is None
            and (
                bool(full_keys & numbered_bases)
                or any(
                    len(fk) >= 4 and any(ab.startswith(fk) for ab in arc_bases)
                    for fk in full_keys
                )
            )
        )
        key = _key_for_parsed(
            parsed,
            implicit_vol_one=implicit_one,
            prefix_vol=p_vol,
            has_non_omnibus_vol=has_non_omnibus_vol,
            use_date_part=use_date_part,
            is_omnibus=is_omnibus,
            posted_at=posted_at,
            is_local=is_local,
            tie_id=tie_id,
        )
        keyed.append((key, member))

    keyed.sort(key=lambda pair: pair[0])
    return [member for _, member in keyed]
