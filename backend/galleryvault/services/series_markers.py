from __future__ import annotations

import re

_MONTH = r"(?:1[0-2]|0?[1-9])"
_DAY = r"(?:3[01]|[12]\d|0?[1-9])"


def _date_pattern(year: str, *leading_branches: str) -> re.Pattern[str]:
    return re.compile(
        "|".join(
            (
                (
                    rf"(?<![\d.])(?P<y1>{year}) ?[.\-/年_] ?(?P<m1>{_MONTH})"
                    rf"(?: ?[.\-/月_] ?(?P<d1>{_DAY})日?|月)?(?!\d)"
                ),
                rf"(?<![\d.])(?P<y2>{year}) (?P<m2>{_MONTH})-(?P<d2>{_DAY})(?!\d)",
                rf"(?<!\d)(?P<y3>{year})(?P<m3>1[0-2]|0[1-9])(?P<d3>3[01]|[12]\d|0[1-9])?(?!\d)",
                *leading_branches,
                rf"(?<![\d.])(?P<m4>{_MONTH})月(?![号號])",
            )
        )
    )


DATE_RE = _date_pattern(r"20[1-3]\d")
ORDER_DATE_RE = _date_pattern(
    r"(?:199\d|20\d\d)",
    rf"(?<![\d.])(?P<m5>{_MONTH})月 ?(?P<d5>{_DAY}) ?[日号號]",
    rf"(?<![\d.#\-~])(?P<m6>0[1-9]|1[0-2])-(?P<d6>{_DAY})(?![\d.\-+~〜巻卷話话])",
)
MONTH_DAY_RE = re.compile(
    rf"^[\s\-_\[(【]*(?P<m>{_MONTH})[\-./](?P<d>{_DAY})(?![\d.巻卷話话]| ?[\-~〜] ?\d)"
)
MONTH_DAY_AHEAD = rf"(?={_MONTH}[\-./]{_DAY})"

_NUMBERED_PAREN = (
    r"\( ?(?:(?:(?i:set|part|vol)\.? ?)?\d{1,2}|[上中下]|[上下]半|[前後后中][編编篇]"
    r"|(?i:jou|chuu|ge)(?:[ \-]?kan)?|(?i:zen|kou|chuu)[ \-]?(?:pen|hen)) ?\)"
)
WORDY_PAREN_RE = re.compile(rf"(?!{_NUMBERED_PAREN})\([^()]*\)")
TAIL_PAREN_RE = re.compile(rf"(?!{_NUMBERED_PAREN})\([^()]*\)$")

_NUMBER = r"(?:1\d\d|\d{1,2})(?!\d)(?:\.\d)?"
_RANGE = rf"{_NUMBER}(?: ?[\-~〜+&] ?{_NUMBER}){{0,8}}"
_KANJI_NUMBER = r"[一二三四五六七八九十]{1,3}"
_COUNTER = (
    r"(?![人歳才年日度枚周分秒時つ匹発股本歩次種月号號倍万億円位階]"
    r"|[\- ]?(?:nin|nen|sai|kagetsu|shuukan|shimai|cm|kg|days?|years?|girls|sisters)(?![A-Za-z]))"
)
_OMNIBUS_WORD = r"[総總总]集[編编篇]"
_MARKER = (
    rf"{_NUMBERED_PAREN}"
    r"|(?:(?<![A-Za-z])(?i:vol|volume|ch|chapter|ep|episode|part|pt|act|set|phase|day)\.? ?"
    rf"|# ?)(?:{_RANGE})"
    r"|(?<![A-Za-z])(?i:no)\. ?\d{1,3}(?!\d)"
    r"|第 ?\d{1,3} ?弾"
    r"|(?<![A-Za-z\d.])\d{1,2}(?:st|nd|rd|th)(?=[:\-~]|$)"
    r"|(?<= )[1-9][a-c](?![A-Za-z\d])"
    rf"|(?:第|その|其の|其之) ?(?:{_RANGE}|{_KANJI_NUMBER}) ?[巻卷話话期章回部編编]?"
    rf"|(?<![\d.])(?:{_RANGE}) ?(?:[巻卷話话期章]|まとめ)"
    rf"|(?:[前後后中][編编篇]|完[結结][編编篇]?|{_OMNIBUS_WORD}|番外[編编篇]?|[上中下][巻卷]|催眠[編编])"
    r"|(?<=[ \-~:・])[上中下](?![^ \-~:])"
    r"|(?<![A-Za-z])(?i:zen ?pen|kou ?hen|chuu ?hen|jou ?kan|ge ?kan|sou ?shuu ?hen"
    r"|bangai(?: ?hen)?)(?![A-Za-z])"
    r"|(?<![A-Za-z])(?:VIII|III|VII|XII|II|IV|VI|IX|XI)(?![A-Za-z])"
)
_BARE_NUMBER = rf"(?<![\d.A-Za-z])(?:{_RANGE})(?![\d.A-Za-z%]){_COUNTER}"
_GLUED_EX_NUMBER = r"(?<= EX)\d{1,2}(?![\dA-Za-z])"
MARKER_RE = re.compile(rf"{_MARKER}|(?P<number>{_BARE_NUMBER}|{_GLUED_EX_NUMBER})")
_END_ONLY_MARKER = (
    r"(?<= )(?:Jou|Chuu|Ge)"
    r"|[壱弐参肆伍陸漆捌玖拾]{1,3}"
    r"|(?<= )[一二三四五六七八九十]{1,3}"
    r"|(?<=[A-Za-z]{2})(?:1-)?[2-9]"
    r"|(?<= [A-Z])[2-9]"
)
END_MARKER_RE = re.compile(
    rf"(?:{_MARKER}|{_BARE_NUMBER}|{_GLUED_EX_NUMBER}|{_END_ONLY_MARKER})$"
)

_ORDER_ONLY_MARKER = (
    r"(?<![\d.])\d{1,3} ?日目"
    r"|(?<![\d./])\d{1,2}/\d{1,2}(?![\d./])"
    r"|(?<![\d.A-Za-z])\d{1,2}(?:st|nd|rd|th)(?![A-Za-z])"
    r"|(?<![A-Za-z])(?i:sono) ?\d{1,2}(?![\dA-Za-z])"
    r"|(?<![A-Za-z])(?i:part|pt)\.? ?[A-D](?![A-Za-z])"
    r"|(?<![A-Za-z])v\d{1,3}(?:\.\d)?$"
)
_ORDER_ONLY_END_MARKER = (
    r"(?:(?<=[ \-:・])|(?<=[^\x00-\x7f]))"
    r"(?:XX|XIX|XVIII|XVII|XVI|XV|XIV|XIII|XII|XI|X|IX|VIII|VII|VI|V|IV|III|II|I)"
    r"|(?<=[^\d.\s\-~〜+&])\d{1,3}"
    r"|(?<=[ ・:\-])[一二三四五六七八九十壱弐参肆伍陸漆捌玖拾]{1,3}"
)
ORDER_MARKER_RE = re.compile(
    rf"{_ORDER_ONLY_MARKER}|{_MARKER}|(?P<number>{_BARE_NUMBER}|{_GLUED_EX_NUMBER})"
    rf"|(?:{_END_ONLY_MARKER}|{_ORDER_ONLY_END_MARKER})$"
)
OMNIBUS_RE = re.compile(rf"{_OMNIBUS_WORD}|(?<![A-Za-z])(?i:sou ?shuu ?hen)|合集")

SUBTITLE_AFTER_RE = re.compile(r" ?[\-–—―~〜:「『+!?。.♥♡☆★]")
SUBTITLE_SPLIT_RE = re.compile(r" ?[~〜:]| [\-–—] | -(?=[^\-]*-$)")
END_FILLER_RE = re.compile(r"(?<![A-Za-z])(?:complete|final|end)$|(?<= )完$", re.IGNORECASE)
EDGE_PUNCTUATION = ' -–—―_~〜:・|+/,.。、!?♥♡☆★#「『&"“”\''

_ENGLISH_I_PRECEDING_RE = re.compile(
    r"\b(?:and|or|am|but|that|what|when|where|how|why|if|as|for|to|of|with|than|like)\s+$",
    re.IGNORECASE,
)
_ARC_RANKS: tuple[tuple[int, re.Pattern[str]], ...] = (
    (99, re.compile(r"完[結结]")),
    (1, re.compile(r"上|前|(?i:zen|jou)")),
    (2, re.compile(r"中|(?i:chuu)")),
    (3, re.compile(r"下|後|后|(?i:kou|ge)")),
)
_KANJI_DIGITS = {
    **{ch: value for value, ch in enumerate("零一二三四五六七八九")},
    **{ch: value for value, ch in enumerate("壱弐参肆伍陸漆捌玖", start=1)},
    "〇": 0,
}
_KANJI_UNITS = {"十": 10, "拾": 10, "百": 100}
_KANJI_RUN_RE = re.compile(rf"[{''.join((*_KANJI_DIGITS, *_KANJI_UNITS))}]+")
_DIGITS_RE = re.compile(r"(\d+(?:\.\d+)?)(?: ?\+ ?(\d+))?")
_PART_LETTER_RE = re.compile(r"(?i:part|pt)\.? ?([A-D])")
_SUFFIX_LETTER_RE = re.compile(r"[1-9]([a-c])")
_ROMAN_RE = re.compile(r"[IVX]+")
_ROMAN_DIGITS = {"I": 1, "V": 5, "X": 10}


def arc_rank(token: str) -> int | None:
    if any(ch.isdigit() for ch in token):
        return None
    return next((rank for rank, pattern in _ARC_RANKS if pattern.search(token)), None)


def number_value(token: str) -> float | None:
    if m := _SUFFIX_LETTER_RE.fullmatch(token):
        return int(token[0]) + (ord(m[1]) - ord("a") + 1) * 0.01
    if m := _DIGITS_RE.search(token):
        extra = min(int(m[2]), 99) * 0.01 if m[2] else 0.0
        return float(m[1]) + extra
    if m := _PART_LETTER_RE.fullmatch(token):
        return float(ord(m[1].upper()) - ord("A") + 1)
    if _ROMAN_RE.fullmatch(token):
        digits = [_ROMAN_DIGITS[ch] for ch in token]
        return float(
            sum(-d if d < after else d for d, after in zip(digits, [*digits[1:], 0], strict=True))
        )
    if m := _KANJI_RUN_RE.search(token):
        total = current = 0
        for ch in m[0]:
            if ch in _KANJI_UNITS:
                total += (current or 1) * _KANJI_UNITS[ch]
                current = 0
            else:
                current = _KANJI_DIGITS[ch]
        return float(total + current) or None
    return None


def is_english_pronoun(token: str, preceding: str) -> bool:
    return token == "I" and bool(_ENGLISH_I_PRECEDING_RE.search(preceding))
