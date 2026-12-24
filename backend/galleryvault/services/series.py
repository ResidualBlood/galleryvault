from __future__ import annotations

import logging
import re
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from itertools import combinations
from typing import TYPE_CHECKING, Any

from gallery_dedup import is_noise_bracket

from ..db.repositories.series import SeriesRepository
from .duplicates import normalize_title

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from ..db.models import Gallery

logger = logging.getLogger(__name__)

SCORE_THRESHOLD = 50
SCORE_SERIES_BOTH = 40
SCORE_SERIES_SINGLE = 8
SCORE_ARTIST_SAME = 30
SCORE_ARTIST_ONE_EMPTY = 20
SCORE_GROUP_INTERSECT = 20
SCORE_PARODY_INTERSECT = 15
SCORE_CORE_EXACT = 35
SCORE_CORE_PREFIX = 20
CORE_MIN_EFFECTIVE_LEN = 6

PARODY_STOP_WORDS = frozenset({"original", "オリジナル", "western", "misc"})

_LEADING_EVENT_RE = re.compile(r"^\s*[\(（][^\)）]+[\)）]\s*")
_NOISE_WORD_RE = re.compile(
    r"动态压缩版|动态版|无修|無修正|AI\s*Generated|DL\s*版", re.IGNORECASE
)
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


def _blank_bracket_segments(text: str, is_noise: Callable[[str], object]) -> str:
    def repl(match: re.Match[str]) -> str:
        segment = match.group()
        return " " if match.group(1) and is_noise(segment[1:-1]) else segment

    return _BRACKET_SEGMENT_OR_TAIL_RE.sub(repl, text)


def _core_effective_length(core: str) -> int:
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


def extract_artist_and_stripped_title(raw: str) -> tuple[str, str]:
    cleaned = (raw or "").strip()

    while True:
        m = _LEADING_EVENT_RE.match(cleaned)
        if not m:
            break
        rem = cleaned[m.end() :].strip()
        if not rem:
            break
        cleaned = rem

    cleaned = _blank_bracket_segments(cleaned, is_noise_bracket).strip()

    artist = ""
    while True:
        m = _ARTIST_LEAD_RE.match(cleaned)
        if not m:
            break
        inner = (m.group(1) or m.group(2) or "").strip()
        cleaned = cleaned[m.end() :].strip()
        if re.fullmatch(r"[cC]\d+", inner) or is_noise_bracket(inner):
            continue
        sub = re.search(r"\(([^)]+)\)", inner[: inner.rfind(")") + 1])
        cand = sub.group(1).strip() if sub else inner
        if cand:
            artist = cand.lower()
            break

    if not artist:
        m_dash = re.match(r"([^-–—]+)[-–—](.+)", cleaned, re.DOTALL)
        if m_dash:
            left = m_dash.group(1).strip()
            right = m_dash.group(2).strip()
            left_is_short = " " not in left and "\u3000" not in left
            right_is_long = (
                _core_effective_length(normalize_title(right))
                >= CORE_MIN_EFFECTIVE_LEN
            )
            if (
                left
                and right
                and "\n" not in right
                and (left_is_short or len(left) <= _DASH_ARTIST_MAX_LEN)
                and right_is_long
            ):
                artist = left.lower()
                cleaned = right

    cleaned = _blank_bracket_segments(cleaned, _NOISE_WORD_RE.search).strip()

    cleaned = _VOL_SUFFIX_RE.sub("", cleaned).strip()

    cleaned = _SUBTITLE_SUFFIX_RE.sub("", cleaned).strip()

    cleaned = _VOL_SUFFIX_RE.sub("", cleaned).strip()

    return artist, cleaned


def compute_series_key(title: str | None, title_jpn: str | None) -> str:
    raw = title or title_jpn or ""
    _, stripped = extract_artist_and_stripped_title(raw)
    return normalize_title(stripped)


def compute_match_key(title: str | None, title_jpn: str | None) -> str | None:
    raw = title or title_jpn or ""
    if not raw.strip():
        return None
    artist, stripped = extract_artist_and_stripped_title(raw)
    core = normalize_title(stripped)
    if _core_effective_length(core) < CORE_MIN_EFFECTIVE_LEN:
        return None
    return f"s::{artist}::{core}"


def gallery_authors(
    title: str | None,
    title_jpn: str | None,
    tags: Iterable[tuple[str, str]] | None,
) -> set[str]:
    parsed_artist, _ = extract_artist_and_stripped_title(title or title_jpn or "")
    names = {parsed_artist} if parsed_artist else set()
    for ns, name in tags or []:
        if str(ns).strip().lower() == "artist" and str(name).strip():
            names.add(str(name).strip().lower())
    return names


class GalleryFeatures:
    def __init__(
        self,
        gallery: Gallery | None = None,
        tags: list[tuple[str, str]] | None = None,
        *,
        gid: int | None = None,
        title: str | None = None,
        title_jpn: str | None = None,
        category: str | None = None,
        is_local: bool = True,
    ) -> None:
        self.gallery = gallery
        self.is_local = is_local
        if gallery is not None:
            self.id = getattr(gallery, "id", None)
            self.local_id = self.id
            self.gid = getattr(gallery, "gid", None)
            self.title = getattr(gallery, "title", None) or ""
            self.title_jpn = getattr(gallery, "title_jpn", None)
            self.category = getattr(gallery, "category", None)
            self.key = f"l_{self.id}"
        else:
            self.id = f"c_{gid}"
            self.local_id = None
            self.gid = gid
            self.title = title or ""
            self.title_jpn = title_jpn
            self.category = category
            self.key = f"c_{gid}"

        raw = self.title or self.title_jpn or ""
        parsed_artist, stripped = extract_artist_and_stripped_title(raw)
        self.parsed_artist = parsed_artist
        self.core = normalize_title(stripped)
        self.core_len = _core_effective_length(self.core)

        self.artists = gallery_authors(self.title, self.title_jpn, tags)

        self.groups: set[str] = set()
        self.parodies: set[str] = set()
        self.has_series_tag: bool = False

        for ns, name in tags or []:
            ns_clean = str(ns).strip().lower()
            name_clean = str(name).strip().lower()
            if not name_clean:
                continue
            if ns_clean == "group":
                self.groups.add(name_clean)
            elif ns_clean == "parody":
                if name_clean not in PARODY_STOP_WORDS:
                    self.parodies.add(name_clean)
            elif ns_clean == "other" and name_clean == "multi-work series":
                self.has_series_tag = True


def calculate_series_score(
    f1: GalleryFeatures, f2: GalleryFeatures
) -> tuple[int, bool]:
    score = 0

    if f1.has_series_tag and f2.has_series_tag:
        score += SCORE_SERIES_BOTH
    elif f1.has_series_tag or f2.has_series_tag:
        score += SCORE_SERIES_SINGLE

    has_same_artist = False
    if f1.artists and f2.artists:
        if f1.artists & f2.artists:
            score += SCORE_ARTIST_SAME
            has_same_artist = True
        else:
            pass
    else:
        score += SCORE_ARTIST_ONE_EMPTY

    has_same_group = bool(f1.groups and f2.groups and (f1.groups & f2.groups))
    if has_same_group:
        score += SCORE_GROUP_INTERSECT

    if f1.parodies and f2.parodies and (f1.parodies & f2.parodies):
        score += SCORE_PARODY_INTERSECT

    is_exact = False
    is_prefix = False

    if f1.core and f2.core:
        if f1.core == f2.core:
            if f1.core_len >= CORE_MIN_EFFECTIVE_LEN:
                is_exact = True
                score += SCORE_CORE_EXACT
        else:
            if (has_same_artist or has_same_group) and (
                (
                    len(f1.core) < len(f2.core)
                    and f2.core.startswith(f1.core)
                    and f1.core_len >= CORE_MIN_EFFECTIVE_LEN
                )
                or (
                    len(f2.core) < len(f1.core)
                    and f1.core.startswith(f2.core)
                    and f2.core_len >= CORE_MIN_EFFECTIVE_LEN
                )
            ):
                is_prefix = True
                score += SCORE_CORE_PREFIX

    can_edge = (is_exact or is_prefix) and score >= SCORE_THRESHOLD
    return score, can_edge


def compute_cluster_match_key(features: list[GalleryFeatures]) -> str:
    valid_cores = [
        f.core for f in features if f.core and f.core_len >= CORE_MIN_EFFECTIVE_LEN
    ]
    if not valid_cores:
        valid_cores = [f.core for f in features if f.core]
    shortest_core = min(valid_cores, key=lambda c: (len(c), c)) if valid_cores else ""

    artist_counts: Counter[str] = Counter()
    for f in features:
        for a in f.artists:
            if a:
                artist_counts[a] += 1

    if artist_counts:
        mode_artist = min(artist_counts.items(), key=lambda x: (-x[1], x[0]))[0]
    else:
        mode_artist = ""

    return f"s::{mode_artist}::{shortest_core}"


class UnionFind:
    def __init__(self, elements: Iterable[int]) -> None:
        self.parent = {x: x for x in elements}
        self.rank = {x: 0 for x in elements}

    def find(self, x: int) -> int:
        root = x
        while self.parent[root] != root:
            root = self.parent[root]
        curr = x
        while curr != root:
            nxt = self.parent[curr]
            self.parent[curr] = root
            curr = nxt
        return root

    def union(self, x: int, y: int) -> None:
        rx = self.find(x)
        ry = self.find(y)
        if rx == ry:
            return
        if self.rank[rx] < self.rank[ry]:
            self.parent[rx] = ry
        elif self.rank[rx] > self.rank[ry]:
            self.parent[ry] = rx
        else:
            self.parent[ry] = rx
            self.rank[rx] += 1


def authors_conflict(a: GalleryFeatures, b: GalleryFeatures) -> bool:
    if not a.artists or not b.artists or a.artists & b.artists:
        return False
    return not a.groups & b.groups


def _order(feature: GalleryFeatures) -> tuple[int, int]:
    if feature.local_id is not None:
        return (0, feature.local_id)
    return (1, feature.gid or 0)


def cluster_series(
    features: Iterable[GalleryFeatures],
    version_pairs: Iterable[tuple[int, int]] = (),
) -> tuple[list[list[GalleryFeatures]], int]:
    feats = sorted(features, key=_order)
    by_key = {f.key: f for f in feats}

    blocks: dict[tuple[str, str], list[str]] = defaultdict(list)
    for feat in feats:
        for artist in feat.artists:
            blocks[("artist", artist)].append(feat.key)
        for grp in feat.groups:
            blocks[("group", grp)].append(feat.key)
        if feat.core and feat.core_len >= CORE_MIN_EFFECTIVE_LEN:
            blocks[("core", feat.core)].append(feat.key)

    candidate_pairs: set[tuple[str, str]] = set()
    for keys in blocks.values():
        candidate_pairs.update(combinations(keys, 2))

    uf = UnionFind(by_key)
    blocked = _join(uf, by_key, candidate_pairs)
    _attach_versions(feats, uf, version_pairs)

    clusters: dict[str, list[GalleryFeatures]] = defaultdict(list)
    for feat in feats:
        clusters[uf.find(feat.key)].append(feat)
    grouped = [members for members in clusters.values() if len(members) >= 2]
    grouped.sort(key=lambda members: _order(members[0]))
    return grouped, blocked


def _join(
    uf: UnionFind,
    by_key: Mapping[str, GalleryFeatures],
    candidate_pairs: Iterable[tuple[str, str]],
) -> int:
    authored: dict[str, dict[tuple, GalleryFeatures]] = {
        key: {(frozenset(f.artists), frozenset(f.groups)): f} if f.artists else {}
        for key, f in by_key.items()
    }
    edges = []
    for u, v in candidate_pairs:
        a, b = by_key[u], by_key[v]
        score, can_edge = calculate_series_score(a, b)
        if can_edge:
            authorless = (not a.artists) + (not b.artists)
            edges.append((authorless, -score, _order(a), _order(b), u, v))

    refused = 0
    for *_, u, v in sorted(edges):
        ru, rv = uf.find(u), uf.find(v)
        if ru == rv:
            continue
        if any(
            authors_conflict(a, b)
            for a in authored[ru].values()
            for b in authored[rv].values()
        ):
            refused += 1
            continue
        uf.union(ru, rv)
        authored[uf.find(ru)] = authored[ru] | authored[rv]
    return refused


def _attach_versions(
    feats: list[GalleryFeatures],
    uf: UnionFind,
    version_pairs: Iterable[tuple[int, int]],
) -> None:
    by_gid: dict[int, list[str]] = defaultdict(list)
    for feat in feats:
        if feat.gid is not None:
            by_gid[feat.gid].append(feat.key)
    partners: dict[str, set[str]] = defaultdict(set)
    for gid_a, gid_b in version_pairs:
        for a in by_gid.get(gid_a, ()):
            for b in by_gid.get(gid_b, ()):
                partners[a].add(b)
                partners[b].add(a)
    if not partners:
        return

    sizes = Counter(uf.find(feat.key) for feat in feats)
    order = {feat.key: _order(feat) for feat in feats}
    anchored = {feat.key for feat in feats if sizes[uf.find(feat.key)] >= 2}
    while True:
        joins = [
            (key, min(found, key=order.__getitem__))
            for key in sorted(partners.keys() - anchored, key=order.__getitem__)
            if (found := partners[key] & anchored)
        ]
        if not joins:
            return
        for key, partner in joins:
            uf.union(key, partner)
            anchored.add(key)


@dataclass
class StoredSeries:
    id: int
    match_key: str
    name: str
    name_manual: bool
    members: dict[int, str] = field(default_factory=dict)
    cloud: set[int] = field(default_factory=set)
    manual_cloud: set[int] = field(default_factory=set)
    has_manual: bool = field(init=False)

    def __post_init__(self) -> None:
        self.has_manual = bool(self.manual_cloud) or "manual" in self.members.values()


@dataclass
class SeriesDecisions:
    removed: set[tuple[int, int]] = field(default_factory=set)
    tombstones: list[tuple[str, frozenset[int]]] = field(default_factory=list)


@dataclass
class SeriesWrite:
    series_id: int | None
    match_key: str
    name: str | None
    local: list[int] = field(default_factory=list)
    cloud: list[int] = field(default_factory=list)


@dataclass
class SeriesPlan:
    writes: list[SeriesWrite] = field(default_factory=list)
    drop: list[int] = field(default_factory=list)
    kept_manual: int = 0
    skipped_tombstoned: int = 0


_KEY_SUFFIX_RE = re.compile(r"^(s::(?:[^:\n]|:(?!:))*::.*)::\d+$")


def blocked_by_tombstone(
    key: str, gids: set[int], tombstones: list[tuple[str, frozenset[int]]]
) -> bool:
    base = _KEY_SUFFIX_RE.sub(r"\1", key)
    return any(
        (shared := len(gids & gone))
        and (_KEY_SUFFIX_RE.sub(r"\1", old_key) == base or 2 * shared > len(gids))
        for old_key, gone in tombstones
    )


def plan_series(
    clusters: list[list[GalleryFeatures]],
    stored: list[StoredSeries],
    decisions: SeriesDecisions,
    local_by_gid: Mapping[int, int] | None = None,
) -> SeriesPlan:
    stored = sorted(stored, key=lambda s: s.id)
    local_by_gid = local_by_gid or {}
    pinned = {g for s in stored for g, source in s.members.items() if source == "manual"}
    pinned_cloud = {gid for s in stored for gid in s.manual_cloud}
    auto = {s.id: s.members.keys() - pinned for s in stored}
    removed: dict[int, set[int]] = defaultdict(set)
    for series_id, gid in decisions.removed:
        removed[series_id].add(gid)

    gids = [{f.gid for f in members if f.gid is not None} for members in clusters]
    local = [
        {
            f.local_id: f.gid
            for f in members
            if f.local_id is not None and f.local_id not in pinned
        }
        for members in clusters
    ]
    cloud = [
        {f.gid for f in members if f.local_id is None and f.gid is not None}
        - pinned_cloud
        for members in clusters
    ]
    keys = [compute_cluster_match_key(members) for members in clusters]

    target: dict[int, int] = {}
    taken: set[int] = set()

    def claim(i: int, series_id: int) -> None:
        if i not in target and series_id not in taken:
            target[i] = series_id
            taken.add(series_id)

    auto_home = {g: series_id for series_id, ids in auto.items() for g in ids}
    cloud_home: dict[int, list[int]] = defaultdict(list)
    for s in stored:
        for gid in s.cloud:
            cloud_home[gid].append(s.id)
    overlaps = []
    for i in range(len(clusters)):
        shared = Counter(auto_home[g] for g in local[i] if g in auto_home)
        shared.update(sid for gid in gids[i] for sid in cloud_home.get(gid, ()))
        overlaps.extend((-count, series_id, i) for series_id, count in shared.items())
    for _, series_id, i in sorted(overlaps):
        claim(i, series_id)

    touched = {
        s.id
        for s in stored
        if s.name_manual or removed[s.id] or s.has_manual
    }
    plan = SeriesPlan(kept_manual=len(pinned) + len(pinned_cloud))
    skipped: set[int] = set()
    namesakes: dict[str, list[int]] = defaultdict(list)
    for s in stored:
        if not (s.id in touched and (auto[s.id] or s.cloud)):
            namesakes[s.match_key].append(s.id)
    for i in range(len(clusters)):
        if i in target:
            continue
        if blocked_by_tombstone(keys[i], gids[i], decisions.tombstones):
            skipped.add(i)
            continue
        for series_id in namesakes.get(keys[i], ()):
            claim(i, series_id)
    plan.skipped_tombstoned = len(skipped)
    cluster_of = {series_id: i for i, series_id in target.items()}

    pending: list[tuple[int, SeriesWrite]] = []
    used_keys: set[str] = set()
    dispersed: list[StoredSeries] = []
    for s in stored:
        i = cluster_of.get(s.id)
        if i is not None:
            members = sorted(g for g, gid in local[i].items() if gid not in removed[s.id])
            members_cloud = sorted(cloud[i] - removed[s.id])
            if members or members_cloud:
                name = None if s.name_manual else determine_group_name(clusters[i])
                write = SeriesWrite(s.id, keys[i], name, members, members_cloud)
                pending.append((i, write))
                continue
        if s.id in touched:
            dispersed.append(s)
            used_keys.add(s.match_key)
        else:
            plan.drop.append(s.id)

    for i, members in enumerate(clusters):
        if i in target or i in skipped or len(local[i]) + len(cloud[i]) < 2:
            continue
        write = SeriesWrite(
            None, keys[i], determine_group_name(members), sorted(local[i]), sorted(cloud[i])
        )
        pending.append((i, write))

    for _, write in sorted(pending, key=lambda item: item[0]):
        base_key, suffix = write.match_key, 2
        while write.match_key in used_keys:
            write.match_key = f"{base_key}::{suffix}"
            suffix += 1
        used_keys.add(write.match_key)
        plan.writes.append(write)

    placed_local = {g for w in plan.writes for g in w.local}
    placed_cloud = {gid for w in plan.writes for gid in w.cloud}
    for s in dispersed:
        members = set(auto[s.id])
        members_cloud = set()
        for gid in s.cloud - placed_cloud - pinned_cloud - removed[s.id]:
            if gid in local_by_gid:
                members.add(local_by_gid[gid])
            else:
                members_cloud.add(gid)
        plan.writes.append(
            SeriesWrite(
                s.id,
                s.match_key,
                None,
                sorted(members - placed_local - pinned),
                sorted(members_cloud),
            )
        )
    return plan


def determine_group_name(galleries: list[Any]) -> str:
    candidates: list[str] = []
    for g in galleries:
        for t in (getattr(g, "title", None), getattr(g, "title_jpn", None)):
            if t and str(t).strip():
                candidates.append(str(t).strip())
    if not candidates:
        return "Series"
    shortest = min(candidates, key=len)
    cleaned = re.sub(r"(?<!\s)\s*(?<!\d)\d+\s*$", "", shortest).strip()
    return cleaned or shortest


series_rebuild_state: dict[str, bool] = {"running": False}


async def rebuild_series_groups_guarded(
    session_factory: async_sessionmaker | None = None,
) -> dict[str, int] | None:
    if series_rebuild_state["running"]:
        return None
    series_rebuild_state["running"] = True
    try:
        return await rebuild_series_groups(session_factory)
    finally:
        series_rebuild_state["running"] = False


def _content_engine_serves() -> bool:
    from ..app.dependencies import get_current_settings

    return get_current_settings().active_dedup_engine == "content"


async def rebuild_series_groups(
    session_factory: async_sessionmaker | None = None,
) -> dict[str, int]:
    if session_factory is None:
        from ..app.state import app_state

        session_factory = (
            getattr(app_state, "background_session_factory", None)
            or app_state.session_factory
        )
    if not session_factory:
        raise RuntimeError("series rebuild requires a database session factory")

    try:
        async with session_factory() as session:
            repo = SeriesRepository(session)
            features = await _load_features(repo)
            version_pairs = await repo.get_version_pairs() if _content_engine_serves() else []
            by_hand = _hand_added(await _load_auto_series(repo), features)
        features = [f for f in features if f.local_id not in by_hand]
        clusters, blocked = cluster_series(features, version_pairs)

        async with session_factory() as session:
            repo = SeriesRepository(session)
            await repo.lock_for_rebuild()
            await repo.convert_downloaded_cloud_members()
            stored = await _load_auto_series(repo)
            decisions = SeriesDecisions(
                removed=await repo.get_removals(),
                tombstones=[
                    (t.match_key, frozenset(t.member_gids))
                    for t in await repo.list_tombstones()
                ],
            )
            clusters, local_by_gid = await _drop_outdated(
                repo, features, clusters, stored
            )
            plan = plan_series(clusters, stored, decisions, local_by_gid)
            created, merged = await _apply_plan(repo, plan, [s.id for s in stored])
            await session.commit()

        stats = {
            "created": created,
            "merged": merged,
            "kept_manual": plan.kept_manual,
            "skipped_tombstoned": plan.skipped_tombstoned,
            "blocked_by_author": blocked,
        }
        logger.info(
            "series rebuild complete",
            extra={"groups_created": created, "galleries_merged": merged},
        )
        return stats
    except Exception as exc:
        logger.exception(
            "series rebuild failed",
            extra={"error": type(exc).__name__, "detail": str(exc)},
        )
        raise


def _hand_added(
    stored: list[StoredSeries], features: list[GalleryFeatures]
) -> set[int]:
    ids = {g for s in stored for g, source in s.members.items() if source == "manual"}
    gids = {gid for s in stored for gid in s.manual_cloud}
    return ids | {f.local_id for f in features if f.gid in gids and f.local_id}


async def _drop_outdated(
    repo: SeriesRepository,
    features: list[GalleryFeatures],
    clusters: list[list[GalleryFeatures]],
    stored: list[StoredSeries],
) -> tuple[list[list[GalleryFeatures]], dict[int, int]]:
    listed = {gid for s in stored for gid in s.cloud}
    found = {
        f.gid: f.local_id
        for f in features
        if f.local_id is not None and f.gid in listed
    }
    clustered = {f.local_id for c in clusters for f in c if f.local_id is not None}
    held = await repo.lock_galleries(
        sorted(clustered | set(found.values()) | {g for s in stored for g in s.members})
    )
    placeable = await repo.get_placeable_gallery_ids(
        sorted(held & (clustered | set(found.values())))
    )
    held_cloud = await repo.get_held_cloud_gids()
    local_by_gid = {gid: local for gid, local in found.items() if local in placeable}
    cloud_only = {f.gid for f in features if f.local_id is None}
    for series in stored:
        series.members = {g: src for g, src in series.members.items() if g in held}
        series.cloud &= cloud_only | local_by_gid.keys()
    kept = [
        [
            f
            for f in members
            if (f.local_id in placeable if f.local_id is not None else f.gid not in held_cloud)
        ]
        for members in clusters
    ]
    return [members for members in kept if len(members) >= 2], local_by_gid


async def _load_auto_series(repo: SeriesRepository) -> list[StoredSeries]:
    rows = await repo.get_auto_series()
    series_ids = [s.id for s in rows]
    members = await repo.get_auto_series_members(series_ids)
    cloud = await repo.get_auto_series_cloud(series_ids)
    return [
        StoredSeries(
            id=s.id,
            match_key=s.match_key,
            name=s.name,
            name_manual=s.name_manual,
            members=members.get(s.id, {}),
            cloud={g for g, src in cloud.get(s.id, {}).items() if src != "manual"},
            manual_cloud={g for g, src in cloud.get(s.id, {}).items() if src == "manual"},
        )
        for s in rows
    ]


async def _load_features(repo: SeriesRepository) -> list[GalleryFeatures]:
    candidates = await repo.get_rebuild_candidate_galleries()
    tag_map = await repo.get_tags_for_galleries([g.id for g in candidates])
    features = [GalleryFeatures(g, tag_map.get(g.id, [])) for g in candidates]

    for c in await repo.get_rebuild_candidate_cloud_items():
        meta_tags: list[tuple[str, str]] = []
        for t in c.get("tags") or []:
            if isinstance(t, (list, tuple)) and len(t) == 2:
                meta_tags.append((str(t[0]), str(t[1])))
            elif isinstance(t, dict) and "namespace" in t and "name" in t:
                meta_tags.append((str(t["namespace"]), str(t["name"])))
        features.append(
            GalleryFeatures(
                None,
                tags=meta_tags,
                gid=c["gid"],
                title=c["title"],
                category=c["category"],
                is_local=False,
            )
        )
    return features


async def _apply_plan(
    repo: SeriesRepository, plan: SeriesPlan, auto_series_ids: list[int]
) -> tuple[int, int]:
    await repo.clear_auto_series_items(auto_series_ids)
    await repo.delete_series_many(plan.drop)
    await repo.update_series(
        [
            {"id": w.series_id, "match_key": w.match_key}
            | ({} if w.name is None else {"name": w.name})
            for w in plan.writes
            if w.series_id is not None
        ]
    )
    new = [w for w in plan.writes if w.series_id is None]
    new_ids = await repo.create_series_many(
        [{"name": w.name, "match_key": w.match_key} for w in new]
    )
    for write in new:
        write.series_id = new_ids[write.match_key]
    items = [
        {"series_id": w.series_id, "gallery_id": gallery_id, "source": "auto"}
        for w in plan.writes
        for gallery_id in w.local
    ]
    cloud = [{"series_id": w.series_id, "gid": gid} for w in plan.writes for gid in w.cloud]
    await repo.insert_items(items)
    await repo.insert_cloud_items(cloud)
    return len(new), len(items) + len(cloud)
