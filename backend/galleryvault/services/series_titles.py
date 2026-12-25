from __future__ import annotations

import html
import re
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from functools import lru_cache

from gallery_dedup import is_noise_bracket

from .duplicates import normalize_title

CORE_MIN_EFFECTIVE_LEN = 6
STEM_MIN_EFFECTIVE_LEN = 2
_SPLIT_MIN_EFFECTIVE_LEN = 4
_END_MARKER_WINDOW = 120

_DOUJIN_CATEGORIES = frozenset({"manga", "doujinshi"})
_PLATFORMS = frozenset(
    {
        "pixiv",
        "fanbox",
        "pixivfanbox",
        "fantia",
        "patreon",
        "unifans",
        "twitter",
        "x",
    }
)
_VARIOUS = frozenset({"various", "various artists", "よろず", "いろいろ"})

_LEADING_EVENT_RE = re.compile(r"^\s*[\(（][^\)）]+[\)）]\s*")
_NOISE_WORD_RE = re.compile(r"动态压缩版|动态版|无修|無修正|AI\s*Generated|DL\s*版", re.IGNORECASE)
_VOL_SUFFIX_RE = re.compile(
    r"(?<!\s)(?:\s*(?:vol\.?|volume|v|ch\.?|chapter|ep\.?|第)\s*\d+(?:\s*[巻卷话話期])?"
    r"|\s*(?<!\d)\d+[巻卷话話期]?)\s*$",
    re.IGNORECASE,
)
_SUBTITLE_SUFFIX_RE = re.compile(
    r"(?<!\s)\s*(?:催眠[編编]|前[編编]|[後后][編编]|中[編编]|完[結结][編编]|上[巻卷]|下[巻卷])\s*$"
)
_BRACKET_SEGMENT_OR_TAIL_RE = re.compile(r"[\(\[\{（【［][^\)\]\}）】］]*([\)\]\}）】］])?")
_ARTIST_LEAD_RE = re.compile(r"^\s*(?:\[([^\]]+)\]|【([^】]+)】)\s*")
_DASH_ARTIST_MAX_LEN = 24

_GID_PREFIX_RE = re.compile(r"^\s*\d{5,}-(?=\s*\S)")
_PLATFORM_MARK_RE = re.compile(
    r"^\s*(?:[●◆]\s*(?:pixiv|fanbox|fantia|patreon)\s*[●◆]|(?:pixiv|fanbox|fantia|patreon)\s*\|)\s*",
    re.IGNORECASE,
)
_TRAILING_NUMBER_RE = re.compile(r"(?<![^ _.\-])\d+$")
_PLATFORM_SPLIT_RE = re.compile(r"[\s|&+_/・,]+")
_PLATFORM_NAME_RE = re.compile(r"^[\s\-_]*([^\[\]()【】<>|]{1,32}?)\s*(?=[\[(【<|]|\d{4}|$)")
_ID_SEGMENT_RE = re.compile(r"\([^()]{0,12}(?:\d{4,}|@)[^()]{0,40}\)|<[^<>]{0,40}>")

_YEAR = r"20[1-3]\d"
_MONTH = r"(?:1[0-2]|0?[1-9])"
_DAY = r"(?:3[01]|[12]\d|0?[1-9])"
_DATE_RE = re.compile(
    rf"(?<![\d.])(?P<y1>{_YEAR}) ?[.\-/年_] ?(?P<m1>{_MONTH})(?: ?[.\-/月_] ?{_DAY}日?|月)?(?!\d)"
    rf"|(?<![\d.])(?P<y2>{_YEAR}) (?P<m2>{_MONTH})-{_DAY}(?!\d)"
    rf"|(?<!\d)(?P<y3>{_YEAR})(?P<m3>1[0-2]|0[1-9])(?:3[01]|[12]\d|0[1-9])?(?!\d)"
    rf"|(?<![\d.])(?P<m4>{_MONTH})月(?![号號])"
)
_MONTH_DAY_RE = re.compile(
    rf"^[\s\-_\[(【]*(?P<m>{_MONTH})[\-./]{_DAY}(?![\d.巻卷話话]| ?[\-~〜] ?\d)"
)
_RANGE_BEFORE_RE = re.compile(r"[\d\[(【] ?[\-~〜] ?$")
_RANGE_AFTER_RE = re.compile(
    r"^ ?(?:[~〜] ?\d|- ?(?:20\d\d|\d{1,2}(?![\dA-Za-z]))|[\-~〜] ?[\])】])"
)
_OPEN_PERIOD_RE = re.compile(r"まで|\buntil\b|\bto (?=\w{0,9} ?20\d\d)", re.IGNORECASE)
_COMIC_PAREN_RE = re.compile(r"\((?=[^()]{0,60}(?:comic|コミック|月[号號]))[^()]*\)", re.IGNORECASE)

_MAGAZINE_RE = re.compile(
    r"^(?:comic(?! ?market)|コミック(?!マーケット|ケット)|web ?comic|月刊|週刊|ヤングコミック)"
    r"[^\d]{0,40}\d|\d ?月[号號]",
    re.IGNORECASE,
)
_SQUARE_SEGMENT_RE = re.compile(r"\[[^\[\]]*\]|【[^【】]*】|\{[^{}]*\}")
_PAREN_SEGMENT_RE = re.compile(r"\([^()]*\)")
_NUMBERED_PAREN = (
    r"\( ?(?:(?:(?i:set|part|vol)\.? ?)?\d{1,2}|[上中下]|[上下]半|[前後后中][編编篇]"
    r"|(?i:jou|chuu|ge)(?:[ \-]?kan)?|(?i:zen|kou|chuu)[ \-]?(?:pen|hen)) ?\)"
)
_WORDY_PAREN_RE = re.compile(rf"(?!{_NUMBERED_PAREN})\([^()]*\)")
_TAIL_PAREN_RE = re.compile(rf"(?!{_NUMBERED_PAREN})\([^()]*\)$")
_PAGE_COUNT_RE = re.compile(
    r"(?<![\dA-Za-z])(?:\d{2,5} ?|\d)(?:p|pics?|pages?)(?![A-Za-z\-])|\d{1,5} ?[枚張]|\( ?\d+ ?\+ ?\d+ ?\)",
    re.IGNORECASE,
)

_PART_BRACKET_RE = re.compile(r"(?<=\S)\s*\[(\d{1,2})\](?=\s*(?:\[[^\[\]]*\]\s*)*$)")
_GLUED_END_RE = re.compile(r"(?<=[A-Za-z]{3})(?:1|[1-9]\d{1,2})$")
_SEQUEL_PREFIX_RE = re.compile(r"^(?:motto(?![a-z])|もっと)[!！ ]*", re.IGNORECASE)
_PLUS_SEQUEL_RE = re.compile(r"(?<![\d +])\++$")
_TILDE_SUBTITLE_RE = re.compile(r"(?:~[^~]{1,80}~|〜[^〜]{1,80}〜| -[^ \-][^\-]{0,80}-)$")

_NUMBER = r"(?:1\d\d|\d{1,2})(?!\d)(?:\.\d)?"
_RANGE = rf"{_NUMBER}(?: ?[\-~〜+&] ?{_NUMBER}){{0,8}}"
_KANJI_NUMBER = r"[一二三四五六七八九十]{1,3}"
_COUNTER = (
    r"(?![人歳才年日度枚周分秒時つ匹発股本歩次種月号號倍万億円位階]"
    r"|[\- ]?(?:nin|nen|sai|kagetsu|shuukan|shimai|cm|kg|days?|years?|girls|sisters)(?![A-Za-z]))"
)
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
    r"|(?:[前後后中][編编篇]|完[結结][編编篇]?|[総總总]集[編编篇]|番外[編编篇]?|[上中下][巻卷]|催眠[編编])"
    r"|(?<=[ \-~:・])[上中下](?![^ \-~:])"
    r"|(?<![A-Za-z])(?i:zen ?pen|kou ?hen|chuu ?hen|jou ?kan|ge ?kan|sou ?shuu ?hen"
    r"|bangai(?: ?hen)?)(?![A-Za-z])"
    r"|(?<![A-Za-z])(?:VIII|III|VII|XII|II|IV|VI|IX|XI)(?![A-Za-z])"
)
_BARE_NUMBER = rf"(?<![\d.A-Za-z])(?:{_RANGE})(?![\d.A-Za-z%]){_COUNTER}"
_GLUED_EX_NUMBER = r"(?<= EX)\d{1,2}(?![\dA-Za-z])"
_MARKER_RE = re.compile(rf"{_MARKER}|(?P<number>{_BARE_NUMBER}|{_GLUED_EX_NUMBER})")
_END_ONLY_MARKER = (
    r"(?<= )(?:Jou|Chuu|Ge)"
    r"|[壱弐参肆伍陸漆捌玖拾]{1,3}"
    r"|(?<= )[一二三四五六七八九十]{1,3}"
    r"|(?<=[A-Za-z]{2})(?:1-)?[2-9]"
    r"|(?<= [A-Z])[2-9]"
)
_END_MARKER_RE = re.compile(
    rf"(?:{_MARKER}|{_BARE_NUMBER}|{_GLUED_EX_NUMBER}|{_END_ONLY_MARKER})$"
)
_SUBTITLE_THEN_NUMBER_RE = re.compile(r"(?:~[^~]{1,40}~|〜[^〜]{1,40}〜) ?\d{1,2}$")
_ARC_SUBTITLE_RE = re.compile(r"[\-~〜][^\-~〜]{0,40}(?:(?<![A-Za-z])(?i:hen)|[編编篇])[\-~〜]?$")
_SUBTITLE_SPLIT_RE = re.compile(r" ?[~〜:]| [\-–—] | -(?=[^\-]*-$)")
_END_FILLER_RE = re.compile(r"(?<![A-Za-z])(?:complete|final|end)$|(?<= )完$", re.IGNORECASE)
_SUBTITLE_AFTER_RE = re.compile(r" ?[\-–—―~〜:「『+!?。.♥♡☆★]")
_WRAPPED_SUBTITLE_RE = re.compile(
    r"(?:-[^\-]{1,40}-|~[^~]{1,40}~|〜[^〜]{1,40}〜|「[^「」]{1,40}」)$"
)
_EDGE_PUNCTUATION = ' -–—―_~〜:・|+/,.。、!?♥♡☆★#「『&"“”'


@dataclass(frozen=True)
class TitleInfo:
    artist: str
    magazine: bool
    date: str
    strong: frozenset[str]
    weak: frozenset[tuple[str, str]]
    bare: frozenset[str]
    readable: dict[str, tuple[str, bool]]
    bodies: frozenset[str]
    subtitled: frozenset[str]

    @property
    def keys(self) -> frozenset[str]:
        return self.strong | self.bare | {key for key, _ in self.weak}


def volumes_match(a: TitleInfo, b: TitleInfo) -> bool:
    if a.strong & b.keys or b.strong & a.keys:
        return True
    if a.subtitled & (b.subtitled | b.bodies) or b.subtitled & a.bodies:
        return True
    if _weak_reaches_bare(a, b) or _weak_reaches_bare(b, a):
        return True
    return any(
        key == other and number != different
        for key, number in a.weak
        for other, different in b.weak
    )


def _weak_reaches_bare(numbered: TitleInfo, bare: TitleInfo) -> bool:
    return any(
        key in bare.bare and 2 <= float(re.match(r"\d+", number).group()) < 20
        for key, number in numbered.weak
    )


def effective_length(core: str) -> int:
    return sum(
        2
        if (
            "\u3040" <= ch <= "\u30ff"
            or "\u3400" <= ch <= "\u9fff"
            or "\u1100" <= ch <= "\u11ff"
            or "\u3130" <= ch <= "\u318f"
            or "\uac00" <= ch <= "\ud7a3"
        )
        else 1
        for ch in core
    )

_is_noise = lru_cache(maxsize=4096)(is_noise_bracket)


def _blank_bracket_segments(text: str, is_noise: Callable[[str], object]) -> str:
    def repl(match: re.Match[str]) -> str:
        segment = match.group()
        return " " if match.group(1) and is_noise(segment[1:-1]) else segment

    return _BRACKET_SEGMENT_OR_TAIL_RE.sub(repl, text)


def _is_platform(name: str) -> bool:
    parts = [p for p in _PLATFORM_SPLIT_RE.split(name.lower().strip(" ●◆")) if p]
    return bool(parts) and all(p in _PLATFORMS for p in parts)


def _person(inner: str, *, legacy: bool) -> str:
    sub = re.search(r"\(([^)]+)\)", inner[: inner.rfind(")") + 1])
    if not sub:
        return inner
    person = sub.group(1).strip()
    if not legacy and person.lower() in _VARIOUS:
        return inner[: inner.find("(")].strip()
    return person


@lru_cache(maxsize=64)
def _split_artist(raw: str, *, legacy: bool) -> tuple[str, str]:
    cleaned = (raw or "").strip()
    if not legacy:
        cleaned = unicodedata.normalize("NFKC", html.unescape(cleaned))
        cleaned = _GID_PREFIX_RE.sub("", cleaned).strip()

    while True:
        m = _LEADING_EVENT_RE.match(cleaned)
        if not m:
            break
        rem = cleaned[m.end() :].strip()
        if not rem:
            break
        cleaned = rem

    cleaned = _blank_bracket_segments(cleaned, _is_noise).strip()

    mark = None if legacy else _PLATFORM_MARK_RE.match(cleaned)
    platform = bool(mark)

    artist = ""
    while True:
        m = _ARTIST_LEAD_RE.match(cleaned)
        if not m:
            break
        inner = (m.group(1) or m.group(2) or "").strip()
        cleaned = cleaned[m.end() :].strip()
        if re.fullmatch(r"[cC]\d+", inner) or _is_noise(inner):
            continue
        if not legacy and _is_platform(inner):
            platform = True
            continue
        cand = _person(inner, legacy=legacy)
        if cand:
            artist = cand
            break

    if not artist:
        artist, cleaned = _dash_artist(cleaned, legacy=legacy)

    if not artist and not legacy:
        artist = _leading_name(cleaned[mark.end() :] if mark else cleaned, platform=platform)

    return artist, cleaned


def _dash_artist(cleaned: str, *, legacy: bool) -> tuple[str, str]:
    m = re.match(r"([^-–—]+)[-–—](.+)", cleaned, re.DOTALL)
    if not m:
        return "", cleaned
    left = m.group(1).strip()
    right = m.group(2).strip()
    left_is_short = " " not in left and "\u3000" not in left
    right_is_long = effective_length(normalize_title(right)) >= CORE_MIN_EFFECTIVE_LEN
    if not (
        left
        and right
        and "\n" not in right
        and (left_is_short or len(left) <= _DASH_ARTIST_MAX_LEN)
        and right_is_long
    ):
        return "", cleaned
    if not legacy and (
        _TRAILING_NUMBER_RE.search(left) or _is_platform(left) or left.count("(") != left.count(")")
    ):
        return "", cleaned
    return left, right


def _leading_name(text: str, *, platform: bool) -> str:
    flat = " ".join(text.split())
    start = _dated_at(flat)
    if start is None:
        if not platform or not (m := _PLATFORM_NAME_RE.match(flat)):
            return ""
        name = re.sub(r" +\d+$", "", m.group(1).strip(" -_"))
        return "" if name.isdigit() or _is_platform(name) else name
    name = flat[:start].strip(" -_[(【")
    if platform and (m := _PLATFORM_NAME_RE.match(name)):
        name = m.group(1).strip(" -_")
    if not 2 <= len(name) <= 32 or any(ch in name for ch in "[]()【】") or name[-1].isdigit():
        return ""
    return "" if _is_platform(name) else name


def _dated_at(text: str) -> int | None:
    if _OPEN_PERIOD_RE.search(text):
        return None
    found = _single_date(text)
    if found:
        return found[1]
    m = re.match(rf"^([^\d\[\]()【】]{{2,32}}?)[ _\-]+(?={_MONTH}[\-./]{_DAY})", text)
    if m and _MONTH_DAY_RE.match(text[m.end() :]) and text[m.end() :].lstrip("0123456789-./"):
        return m.end()
    return None


def _single_date(text: str) -> tuple[str, int] | None:
    dates: dict[str, int] = {}
    for m in _DATE_RE.finditer(text):
        if _RANGE_BEFORE_RE.search(text, max(0, m.start() - 4), m.start()) or (
            _RANGE_AFTER_RE.match(text[m.end() : m.end() + 8])
        ):
            return None
        year = m["y1"] or m["y2"] or m["y3"]
        month = int(m["m1"] or m["m2"] or m["m3"] or m["m4"])
        date = f"{year}-{month:02d}" if year else f"{month:02d}"
        dates.setdefault(date, m.start())
    return next(iter(dates.items())) if len(dates) == 1 else None


def find_date(text: str) -> str:
    flat = " ".join(_COMIC_PAREN_RE.sub(" ", text).split())
    if _OPEN_PERIOD_RE.search(flat):
        return ""
    found = _single_date(flat)
    if found:
        return found[0]
    m = _MONTH_DAY_RE.match(flat)
    return f"{int(m['m']):02d}" if m else ""


@lru_cache(maxsize=64)
def extract_artist_and_stripped_title(raw: str, *, legacy: bool = False) -> tuple[str, str]:
    artist, cleaned = _split_artist(raw, legacy=legacy)

    cleaned = _blank_bracket_segments(cleaned, _NOISE_WORD_RE.search).strip()

    cleaned = _VOL_SUFFIX_RE.sub("", cleaned).strip()

    cleaned = _SUBTITLE_SUFFIX_RE.sub("", cleaned).strip()

    cleaned = _VOL_SUFFIX_RE.sub("", cleaned).strip()

    return artist.lower(), cleaned


def _authors(
    title: str | None,
    title_jpn: str | None,
    tags: Iterable[tuple[str, str]] | None,
    *,
    legacy: bool,
) -> set[str]:
    parsed_artist, _ = extract_artist_and_stripped_title(title or title_jpn or "", legacy=legacy)
    names = {parsed_artist} if parsed_artist else set()
    for ns, name in tags or []:
        if str(ns).strip().lower() == "artist" and str(name).strip():
            names.add(str(name).strip().lower())
    return names


def gallery_authors(
    title: str | None, title_jpn: str | None, tags: Iterable[tuple[str, str]] | None
) -> set[str]:
    return _authors(title, title_jpn, tags, legacy=True)


def series_authors(
    title: str | None, title_jpn: str | None, tags: Iterable[tuple[str, str]] | None
) -> set[str]:
    return _authors(title, title_jpn, tags, legacy=False)


def _body(text: str) -> str:
    for _ in range(2):
        text = _SQUARE_SEGMENT_RE.sub(" ", text)
    text = _blank_bracket_segments(
        text, lambda inner: _is_noise(inner) or _is_platform(inner)
    )
    text = _PAGE_COUNT_RE.sub(" ", text)
    text = " ".join(_ID_SEGMENT_RE.sub(" ", text).replace("×", "x").split())
    return next((part.strip() for part in text.split("|") if part.strip(_EDGE_PUNCTUATION)), "")


def _without_tail_parens(text: str) -> str:
    while True:
        text = text.rstrip(_EDGE_PUNCTUATION)
        opening = text.rfind("(")
        if opening < 0 or not _TAIL_PAREN_RE.match(text, opening):
            return text
        text = text[:opening]


def _strip_end_markers(text: str) -> tuple[str, bool]:
    stripped = False
    while True:
        text = text.rstrip(_EDGE_PUNCTUATION)
        window = max(0, len(text) - _END_MARKER_WINDOW)
        if filler := _END_FILLER_RE.search(text, window):
            text = text[: filler.start()]
            continue
        m = _END_MARKER_RE.search(text, window)
        if not m:
            return text, stripped
        text = text[: m.start()]
        stripped = True


def _spellings(head: str) -> list[tuple[str, str]]:
    head = head.strip()
    heads = [head]
    if m := _WRAPPED_SUBTITLE_RE.search(head):
        heads.append(head[: m.start()])
    found = []
    for text in (h.strip(_EDGE_PUNCTUATION) for h in heads):
        key = normalize_title(text)
        if effective_length(key) >= STEM_MIN_EFFECTIVE_LEN and not key.isdigit():
            found.append((key, text))
    return found


def _volume_heads(text: str) -> tuple[list[str], list[tuple[str, str]]]:
    strong = []
    head, stripped = _strip_end_markers(text)
    if stripped:
        strong.append(head)
    if arc := _ARC_SUBTITLE_RE.search(text):
        strong.append(text[: arc.start()])
    if numbered_subtitle := _SUBTITLE_THEN_NUMBER_RE.search(text):
        strong.append(text[: numbered_subtitle.start()])
    weak = []
    for m in _MARKER_RE.finditer(text):
        after = text[m.end() :]
        if not after.strip(_EDGE_PUNCTUATION):
            continue
        if _SUBTITLE_AFTER_RE.match(after) or (not m["number"] and after.startswith(" ")):
            strong.append(_strip_end_markers(text[: m.start()])[0])
            break
        if m["number"] and after.startswith(" ") and not weak:
            weak.append((_strip_end_markers(text[: m.start()])[0], m["number"]))
    return strong, weak


def parse_title(title: str | None, title_jpn: str | None, category: str | None) -> TitleInfo:
    doujin = (category or "").strip().lower() in _DOUJIN_CATEGORIES
    artist = date = ""
    magazine = False
    strong: set[str] = set()
    weak: set[tuple[str, str]] = set()
    bare: set[str] = set()
    bodies: set[str] = set()
    subtitled: set[str] = set()
    readable: dict[str, tuple[str, bool]] = {}

    def keep(head: str, japanese: bool) -> list[str]:
        keys = []
        for key, text in _spellings(head):
            if key not in readable or (japanese and not readable[key][1]):
                readable[key] = (text, japanese)
            keys.append(key)
        return keys

    for raw, japanese in ((title, False), (title_jpn, True)):
        if not (raw or "").strip():
            continue
        name, rest = _split_artist(str(raw), legacy=False)
        artist = artist or name
        body = _body(_PART_BRACKET_RE.sub(r" (\1)", _PLATFORM_MARK_RE.sub("", rest)))
        magazine = magazine or bool(_MAGAZINE_RE.search(_PAREN_SEGMENT_RE.sub(" ", body)))
        if not doujin:
            date = date or find_date(rest.removeprefix(name))
        if doujin:
            body = " ".join(_WORDY_PAREN_RE.sub(" ", body).split())
        if key := normalize_title(body):
            bodies.add(key)
        if doujin and (wrapped := _TILDE_SUBTITLE_RE.search(body)):
            head = normalize_title(body[: wrapped.start()])
            if effective_length(head) >= CORE_MIN_EFFECTIVE_LEN:
                subtitled.add(head)
        numbered = _without_tail_parens(body)
        tail = body[len(numbered) :].strip(_EDGE_PUNCTUATION)
        strong_heads, weak_heads = _volume_heads(numbered)
        for head in strong_heads:
            keys = keep(head, japanese)
            strong.update(keys)
            if keys and tail:
                strong.add(normalize_title(f"{head} {tail}"))
        for head, number in weak_heads:
            weak.update((key, number) for key in keep(head, japanese))
        if plus := _PLUS_SEQUEL_RE.search(body):
            strong.update(keep(body[: plus.start()], japanese))
        if sequel := _SEQUEL_PREFIX_RE.match(body):
            strong.update(keep(body[sequel.end() :], japanese))
        if doujin and (glued := _GLUED_END_RE.search(numbered)):
            weak.update((key, glued[0]) for key in keep(numbered[: glued.start()], japanese))
        if not strong_heads:
            bare.update(keep(body, japanese))
            if split := _SUBTITLE_SPLIT_RE.search(body):
                head = body[: split.start()]
                if effective_length(normalize_title(head)) >= _SPLIT_MIN_EFFECTIVE_LEN:
                    bare.update(keep(head, japanese))

    return TitleInfo(
        artist=artist,
        magazine=magazine,
        date=date,
        strong=frozenset(strong),
        weak=frozenset(weak),
        bare=frozenset(bare),
        readable=readable,
        bodies=frozenset(bodies),
        subtitled=frozenset(subtitled),
    )
