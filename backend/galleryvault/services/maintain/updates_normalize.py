"""Title normalization for re-upload matching (gallery updates)."""

from __future__ import annotations

import re
from itertools import pairwise

from gallery_dedup import is_noise_bracket

__all__ = ["normalize_update_title", "split_title_parts"]

#: Release notes the rule package does not count as noise. They match whole words
#: only, so that "Colorful Days" or a circle named "山田組" stays in the title.
_RELEASE_WORDS = frozenset({
    "中文", "中国语", "中国語", "中文翻譯", "中文版", "official chinese",
    "英语", "英語", "日语", "日本語", "offical chinese",
    "uncensored", "uncenseored", "decensored", "ai decensored", "ai無修正", "ai无修正",
    "digital", "デジタル", "デジタル版", "スキャナー",
    "color", "colored", "colorized", "full color", "full color ban",
    "full color seijin ban", "空中貓個人製作", "空中貓製作室",
    "修正版", "加筆修正版", "未修正", "アニメ", "アニメーション", "実写", "総集編", "全話",
    "ongoing", "進行中", "连载中", "連載中", "完結", "完结",
})
#: Translators sign with these inside names of their own, which CJK text cannot
#: split into words; finding one anywhere in a bracket is enough.
_CREDIT_MARKERS = (
    "汉化", "漢化", "翻訳", "翻译", "翻譯", "机翻", "機翻", "渣翻", "嵌字", "重嵌",
    "字幕组", "字幕組", "漫画组", "漫畫組", "洨五組",
)
#: In square brackets only, as for page counts: in parentheses these can name the
#: bonus booklet itself, a work of its own.
_BONUS_MARKERS = ("特典", "リーフレット", "小冊子", "おまけ付")
#: Page and chapter counts, in square brackets only: in parentheses a page count
#: tells one image pack from another. Two digits at least: "[3p]" is a content tag.
_COUNT_RE = re.compile(r"\d{2,} ?(?:p|pics|pcs)|第?\d+(?:[-~]\d+)?[話话]")
_LIST_SEPARATOR_RE = re.compile(r"[,、/&+|]")
_BRACKET_RE = re.compile(r"(?:(?<!\s)\s+)?(?:\[([^\[\]]*)\]|\(([^()]*)\))\s*")
_PLUS_SEGMENT_RE = re.compile(r"\+[^\[\]()]*")
_BONUS_ADDITION_RE = re.compile(r"リーフレット|特典|おまけ|小冊子|設定資料")
_CHAPTER_CHAIN_RE = re.compile(
    r"(?:第\s*|(?<!\s)\s+)?\d+(?:[-~～/、,]\s*(?:第\s*)?\d+)*(\s*(?:話|话|巻|卷|章|回|篇))?"
)


_FULL_WIDTH_BRACKETS = str.maketrans("【［〖〔（】］〗〕）", "[[[[(]]]])")
_PAIRED_RE = re.compile(r"\[[^\[\]]*\]|\([^()]*\)|\{[^{}]*\}")


def split_title_parts(title: str) -> list[str]:
    masked, found = title.translate(_FULL_WIDTH_BRACKETS), 1
    while found:
        masked, found = _PAIRED_RE.subn(lambda m: "_" * len(m.group()), masked)
    cuts = [-1, *(i for i, char in enumerate(masked) if char == "|"), len(title)]
    parts = (title[a + 1 : b].strip() for a, b in pairwise(cuts))
    return [part for part in parts if part]


def _is_release_note(text: str, square: bool) -> bool:
    """Whether a whole bracket only describes the release, not the work or maker."""
    if is_noise_bracket(text) or any(marker in text for marker in _CREDIT_MARKERS):
        return True
    if square and any(marker in text for marker in _BONUS_MARKERS):
        return True
    parts = [" ".join(part.split()) for part in _LIST_SEPARATOR_RE.split(text)]
    parts = [part for part in parts if part]
    return bool(parts) and all(
        part in _RELEASE_WORDS
        or (square and _COUNT_RE.fullmatch(part))
        or is_noise_bracket(part)
        for part in parts
    )


def _drop_release_note(match: re.Match[str]) -> str:
    square = match.group(1) is not None
    inner = match.group(1) if square else match.group(2)
    # One space: two would read as the subtitle separator further down.
    return " " if _is_release_note(inner, square) else match.group()


def _drop_bonus_addition(match: re.Match[str]) -> str:
    return "" if _BONUS_ADDITION_RE.search(match.group()) else match.group()


def _drop_chapter_chain(match: re.Match[str]) -> str:
    return "" if match.group(1) else match.group()


def normalize_update_title(title: str) -> str:
    """Normalize a gallery title for re-upload matching, supporting multi-chapter series and bilingual variants."""
    text = title.strip().lower()
    text = re.sub(r"^\d+[\s\-]+", "", text)

    # Normalize full-width brackets to standard brackets
    text = re.sub(r"[【［〖〔]", "[", text)
    text = re.sub(r"[】］〗〕]", "]", text)
    text = re.sub(r"[（]", "(", text)
    text = re.sub(r"[）]", ")", text)

    # If bilingual title separated by | or ／, take primary part
    if "|" in text:
        parts = split_title_parts(text)
        if parts:
            text = parts[0]

    # Strip release notes: languages, translation groups, formats
    text = _BRACKET_RE.sub(_drop_release_note, text).strip()

    # Strip bonus / leaflet additions
    text = _PLUS_SEGMENT_RE.sub(_drop_bonus_addition, text)

    # Strip date ranges and timestamps before general number regexes
    text = re.sub(r"\(\s*[\d./\-]{1,32}\s*[-~～至到]\s*[\d./\-]{1,32}\s*\)", "", text)
    text = re.sub(r"\[\s*[\d./\-]{1,32}\s*[-~～至到]\s*[\d./\-]{1,32}\s*\]", "", text)
    text = re.sub(r"\b\d{2,4}[./\-]\d{1,2}(?:[./\-]\d{1,2})?\s*[-~～至到]\s*\d{2,4}[./\-]\d{1,2}(?:[./\-]\d{1,2})?\b", "", text)
    text = re.sub(r"\b20\d{2}[./\-]\d{1,2}(?:[./\-]\d{1,2})?\b", "", text)
    text = re.sub(r"\b20\d{6}\b", "", text)

    # Strip chapter / volume / episode markers:
    # "第1-12話+2体目-第1-4話", "第22-38話", "第1-8話", "第8話", "第3話", "最後話"
    text = _CHAPTER_CHAIN_RE.sub(_drop_chapter_chain, text)
    text = re.sub(r"(?:最後話|最终话|最終話|前編|後編|前篇|後篇|番外編|番外篇|総集編|総集篇|全話)", "", text, flags=re.IGNORECASE)

    # Numbers with symbols / chapter ranges: "①〜⑨", "(01-06)", "1-4", "1-5", "t1-t21", "m1-m50", "#1-4"
    text = re.sub(r"[①-⑳㈠-㈩]\s*[-~～至到]\s*[①-⑳㈠-㈩]", "", text)
    text = re.sub(r"[①-⑳㈠-㈩]", "", text)
    text = re.sub(r"(?:[#t]|vol\.?|part\.?|set\.?|pt\.?)\s*\d+(?:\s*[-~～/]\s*(?:[#t]|vol\.?|part\.?|set\.?|pt\.?)?\s*\d+)?", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\(\s*\d+\s*[-~～/]\s*\d+\s*\)", "", text)
    text = re.sub(r"\[\s*\d+\s*[-~～/]\s*\d+\s*\]", "", text)
    text = re.sub(r"\b\d+\s*[-~～]\s*\d+\b", "", text)

    # Subtitle separation with multi-spaces
    sub_parts = re.split(r"\s{2,}", text)
    if len(sub_parts) > 1 and len(sub_parts[0]) > 4:
        text = sub_parts[0]

    text = re.sub(r"[\s\[\](){}“”\"'`,.。、:：;；!！?？\-—_/\\|·・〜～+♥♡⭐]+", "", text)
    return text
