from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path

logger = logging.getLogger(__name__)

_MD_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_WHITESPACE = re.compile(r"\s+")
MAX_DISPLAY_LENGTH = 60


def clean_display(text: str) -> str:
    text = _MD_IMAGE.sub("", text)
    text = _WHITESPACE.sub(" ", text).strip()
    return text[:MAX_DISPLAY_LENGTH]

NAMESPACE_LABELS_ZH: dict[str, str] = {
    "artist": "作者",
    "character": "角色",
    "parody": "原作",
    "group": "社团",
    "language": "语言",
    "reclass": "重新分类",
    "female": "女性",
    "male": "男性",
    "mixed": "混合",
    "other": "其他",
    "cosplay": "角色扮演",
    "yuri": "百合",
    "yaoi": "耽美",
    "misc": "其他",
    "location": "地点",
    "rows": "内容索引",
}

NAMESPACE_ALIASES: dict[str, str] = {
    "cosplayer": "cosplay",
    "other": "misc",
}

_BUNDLED_PATH = Path(__file__).resolve().parent.parent / "data" / "tag_translations.json"
_USER_PATH = Path(__file__).resolve().parent.parent / "tag_translations.json"

_TRANSLATIONS: dict[str, dict[str, str]] = {}

_ZH_EXACT: dict[str, tuple[str, str, str]] = {}

_ZH_SEARCH_ENTRIES: list[tuple[int, str, str, str, str]] = []

_ZH_ORDER = [
    "parody",
    "character",
    "group",
    "artist",
    "female",
    "male",
    "language",
    "misc",
    "other",
]


def _rebuild_zh_exact_index() -> None:
    global _ZH_EXACT, _ZH_SEARCH_ENTRIES
    exact: dict[str, tuple[str, str, str]] = {}
    entries: list[tuple[int, str, str, str, str]] = []
    for ns in sorted(
        _TRANSLATIONS, key=lambda ns: _ZH_ORDER.index(ns) if ns in _ZH_ORDER else len(_ZH_ORDER)
    ):
        rank = _ZH_ORDER.index(ns) if ns in _ZH_ORDER else len(_ZH_ORDER)
        for name, zh in _TRANSLATIONS[ns].items():
            display = clean_display(str(zh)) if zh else ""
            if display:
                key = display.casefold()
                if key not in exact:
                    exact[key] = ns, name, display
                entries.append((rank, ns, name, display, key))
    entries.sort(key=lambda item: item[0])
    _ZH_EXACT = exact
    _ZH_SEARCH_ENTRIES = entries


def load_translations(path: str | Path | None = None, *, reset: bool = False) -> int:
    if reset:
        _TRANSLATIONS.clear()
    candidates: list[Path] = []
    if _BUNDLED_PATH.exists():
        candidates.append(_BUNDLED_PATH)
    if _USER_PATH.exists():
        candidates.append(_USER_PATH)
    env_path = os.environ.get("TAG_TRANSLATIONS_FILE")
    if env_path:
        p = Path(env_path)
        if p.exists():
            candidates.append(p)
        else:
            logger.warning("TAG_TRANSLATIONS_FILE not found", extra={"path": env_path})
    if path is not None:
        candidate = Path(path)
        if candidate.exists():
            candidates.append(candidate)
    for candidate in candidates:
        try:
            data = json.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("failed to read tag translations", extra={"error": str(exc)})
            continue
        merge_translation_data(data)
    _rebuild_zh_exact_index()
    return translation_entry_count()


def merge_translation_data(data: object) -> int:
    entries = data.get("data") if isinstance(data, dict) and "data" in data else data
    if isinstance(entries, list):
        for group in entries:
            ns = group.get("namespace")
            if not ns:
                continue
            inner = group.get("data") or group.get("tags")
            if isinstance(inner, dict):
                for name, zh in inner.items():
                    if not name:
                        continue
                    display = str(zh.get("name")) if isinstance(zh, dict) else str(zh)
                    if display:
                        _TRANSLATIONS.setdefault(ns, {})[str(name)] = display
                        alias = NAMESPACE_ALIASES.get(ns)
                        if alias:
                            _TRANSLATIONS.setdefault(alias, {})[str(name)] = display
            elif isinstance(inner, list):
                for item in inner:
                    key = item.get("key") or item.get("name")
                    name = item.get("name")
                    if key and name:
                        _TRANSLATIONS.setdefault(ns, {})[str(key)] = str(name)
                        alias = NAMESPACE_ALIASES.get(ns)
                        if alias:
                            _TRANSLATIONS.setdefault(alias, {})[str(key)] = str(name)
    elif isinstance(entries, dict):
        for ns, tags in entries.items():
            if isinstance(tags, dict):
                pairs = {str(k): str(v) for k, v in tags.items()}
                _TRANSLATIONS.setdefault(ns, {}).update(pairs)
                alias = NAMESPACE_ALIASES.get(ns)
                if alias:
                    _TRANSLATIONS.setdefault(alias, {}).update(pairs)
    _rebuild_zh_exact_index()
    return translation_entry_count()


def translation_entry_count() -> int:
    return sum(len(v) for v in _TRANSLATIONS.values())


def search_zh(query: str, limit: int = 20) -> list[tuple[str, str, str]]:
    needle = query.casefold().strip()
    if not needle:
        return []
    results: list[tuple[str, str, str]] = []
    for _rank, ns, name, display, cf in _ZH_SEARCH_ENTRIES:
        if needle in cf:
            results.append((ns, name, display))
            if len(results) >= limit:
                break
    return results


def search_zh_exact(query: str) -> tuple[str, str, str] | None:
    needle = query.casefold().strip()
    if not needle:
        return None
    return _ZH_EXACT.get(needle)


def translate_namespace(namespace: str | None) -> str:
    if not namespace:
        return ""
    return NAMESPACE_LABELS_ZH.get(namespace, namespace)


def translate_tag(namespace: str | None, name: str) -> str:
    if not name:
        return name
    table = _TRANSLATIONS.get(namespace or "")
    if table:
        hit = table.get(name) or table.get(name.lower())
        if hit:
            return clean_display(hit)
    alias = NAMESPACE_ALIASES.get(namespace or "")
    if alias:
        table = _TRANSLATIONS.get(alias)
        if table:
            hit = table.get(name) or table.get(name.lower())
            if hit:
                return clean_display(hit)
    if " | " in name:
        kept = []
        for part in [p.strip() for p in name.split(" | ")]:
            translated = translate_tag(namespace, part)
            if translated != part:
                kept.append(translated)
        if kept:
            return " | ".join(kept)
    return name


def translated_tag(namespace: str | None, name: str) -> tuple[str, str]:
    if not _TRANSLATIONS:
        load_translations()
    label = translate_namespace(namespace)
    display = translate_tag(namespace, name)
    return label, display
