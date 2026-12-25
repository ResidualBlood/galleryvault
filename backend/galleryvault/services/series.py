from __future__ import annotations

import logging
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from functools import cached_property
from itertools import combinations
from typing import TYPE_CHECKING, Any

from ..db.repositories.series import SeriesRepository
from .duplicates import normalize_title
from .series_titles import (
    CORE_MIN_EFFECTIVE_LEN,
    effective_length,
    extract_artist_and_stripped_title,
    gallery_authors,
    parse_title,
    series_authors,
    split_title,
    volumes_match,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from ..db.models import Gallery

logger = logging.getLogger(__name__)

_SQUARE_TAG_RE = re.compile(r"\[[^\[\]]*\]|【[^【】]*】")
_SQUARE_BRACKETS = str.maketrans("", "", "[]【】")

SCORE_THRESHOLD = 50
SCORE_SERIES_BOTH = 40
SCORE_SERIES_SINGLE = 8
SCORE_ARTIST_SAME = 30
SCORE_ARTIST_ONE_EMPTY = 20
SCORE_GROUP_INTERSECT = 20
SCORE_PARODY_INTERSECT = 15
SCORE_CORE_EXACT = 35
SCORE_CORE_PREFIX = 20

_YEAR_RE = re.compile(r"(?<!\d)20[1-3]\d(?!\d)")

PARODY_STOP_WORDS = frozenset({"original", "オリジナル", "western", "misc"})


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
    if effective_length(core) < CORE_MIN_EFFECTIVE_LEN:
        return None
    return f"s::{artist}::{core}"


class GalleryFeatures:
    @cached_property
    def legacy_artists(self) -> set[str]:
        return gallery_authors(self.title, self.title_jpn, self.tags)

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
        _, stripped = extract_artist_and_stripped_title(raw)
        self.info = parse_title(self.title, self.title_jpn, self.category)
        self.parsed_artist = self.info.artist.lower()
        self.core = normalize_title(stripped)
        self.core_len = effective_length(self.core)

        self.tags = list(tags or [])
        self.artists = series_authors(self.title, self.title_jpn, self.tags)
        if self.parsed_artist:
            self.artists.add(self.parsed_artist)

        names = {normalize_title(name) for name in self.artists}
        self.name_only = bool(self.info.bodies) and self.info.bodies <= names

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


def _splits_number(short: str, long: str) -> bool:
    return short[-1].isdigit() and long[len(short)].isdigit()


def _is_core_prefix(short: GalleryFeatures, long: GalleryFeatures) -> bool:
    return (
        len(short.core) < len(long.core)
        and short.core_len >= CORE_MIN_EFFECTIVE_LEN
        and long.core.startswith(short.core)
        and not _splits_number(short.core, long.core)
    )


def calculate_series_score(
    f1: GalleryFeatures, f2: GalleryFeatures
) -> tuple[int, bool]:
    if f1.info.magazine or f2.info.magazine:
        return 0, False
    if f1.info.date or f2.info.date:
        same_month = f1.info.date == f2.info.date and bool(f1.artists & f2.artists)
        return (SCORE_ARTIST_SAME + SCORE_CORE_EXACT, True) if same_month else (0, False)
    named = [f for f in (f1, f2) if f.name_only]
    if named and not f1.legacy_artists & f2.legacy_artists and (
        len(named) == 2
        or _YEAR_RE.search(named[0].title)
        or not volumes_match(f1.info, f2.info)
    ):
        return 0, False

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
                _is_core_prefix(f1, f2) or _is_core_prefix(f2, f1)
            ):
                is_prefix = True
                score += SCORE_CORE_PREFIX

    is_volume = (has_same_artist or has_same_group) and volumes_match(f1.info, f2.info)
    if is_volume and not is_exact:
        score += SCORE_CORE_EXACT

    can_edge = (is_exact or is_prefix or is_volume) and score >= SCORE_THRESHOLD
    return score, can_edge


def _mode(counts: Counter[str]) -> str:
    return min(counts.items(), key=lambda x: (-x[1], x[0]))[0] if counts else ""


def series_author(members: Iterable[Mapping[str, Any]]) -> str | None:
    names: Counter[str] = Counter()
    for member in members:
        for raw in (member.get("title"), member.get("title_jpn")):
            if raw and (name := split_title(str(raw))[0]):
                names[name] += 1
                break
    return _mode(names) or None


def _cluster_key(cores: list[str], artists: Iterable[set[str]]) -> str:
    valid = [c for c in cores if c and effective_length(c) >= CORE_MIN_EFFECTIVE_LEN]
    valid = valid or [c for c in cores if c]
    shortest = min(valid, key=lambda c: (len(c), c)) if valid else ""
    counts = Counter(a for names in artists for a in names if a)
    return f"s::{_mode(counts)}::{shortest}"


def _cluster_date(features: list[GalleryFeatures]) -> str:
    dates = Counter(f.info.date for f in features if f.info.date)
    date = _mode(dates)
    return date if date and 2 * dates[date] > len(features) else ""


def compute_cluster_match_key(features: list[GalleryFeatures]) -> str:
    if date := _cluster_date(features):
        counts = Counter(a for f in features for a in f.artists if a)
        return f"s::{_mode(counts)}::date-{date}"
    return _cluster_key([f.core for f in features], (f.artists for f in features))


def legacy_match_key(features: list[GalleryFeatures]) -> str:
    cores = [
        normalize_title(
            extract_artist_and_stripped_title(f.title or f.title_jpn or "", legacy=True)[1]
        )
        for f in features
    ]
    return _cluster_key(
        cores,
        (gallery_authors(f.title, f.title_jpn, f.tags) for f in features),
    )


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
        if feat.gid is not None and not feat.info.magazine:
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


def _base_key(key: str) -> str:
    return _KEY_SUFFIX_RE.sub(r"\1", key)


def blocked_by_tombstone(
    keys: str | Iterable[str], gids: set[int], tombstones: list[tuple[str, frozenset[int]]]
) -> bool:
    bases = {_base_key(key) for key in ([keys] if isinstance(keys, str) else keys)}
    return any(
        (shared := len(gids & gone))
        and (_base_key(old_key) in bases or 2 * shared > len(gids))
        for old_key, gone in tombstones
    )


def _home_counts(
    members: list[GalleryFeatures],
    home: Mapping[int, int],
    cloud_home: Mapping[int, list[int]],
) -> Counter[int]:
    shared = Counter(home[f.local_id] for f in members if f.local_id in home)
    shared.update(sid for f in members for sid in cloud_home.get(f.gid, ()))
    return shared


def _anchored(
    shared: Counter[int], sizes: Mapping[int, int], touched: set[int]
) -> set[int]:
    return {
        sid
        for sid, count in shared.items()
        if sid in touched and count >= 2 and 2 * count > sizes[sid]
    }


def _keep_apart(
    members: list[GalleryFeatures],
    apart: set[int],
    target: int,
    home: Mapping[int, int],
    cloud_home: Mapping[int, list[int]],
) -> list[list[GalleryFeatures]]:
    pieces: dict[int, list[GalleryFeatures]] = defaultdict(list)
    for feature in members:
        owners = [home[feature.local_id]] if feature.local_id in home else []
        owners += cloud_home.get(feature.gid, [])
        pieces[next((sid for sid in owners if sid in apart), target)].append(feature)
    return [pieces[sid] for sid in [target, *sorted(apart)]]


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
    touched = {s.id for s in stored if s.name_manual or removed[s.id] or s.has_manual}
    named = {s.id for s in stored if s.name_manual}
    auto_home = {g: series_id for series_id, ids in auto.items() for g in ids}
    cloud_home: dict[int, list[int]] = defaultdict(list)
    for s in stored:
        for gid in s.cloud:
            cloud_home[gid].append(s.id)
    sizes = {s.id: len(auto[s.id]) + len(s.cloud) for s in stored}

    def preference(series_id: int, count: int, anchored: set[int]) -> tuple:
        held = series_id in anchored
        return (not (held and series_id in named), not held, -count, series_id)

    split: list[list[GalleryFeatures]] = []
    for members in clusters:
        shared = _home_counts(members, auto_home, cloud_home)
        anchored = _anchored(shared, sizes, touched)
        if not anchored or len(shared) < 2:
            split.append(members)
            continue
        best = min(shared, key=lambda sid: preference(sid, shared[sid], anchored))
        split.extend(
            _keep_apart(members, anchored - {best}, best, auto_home, cloud_home)
        )
    clusters = split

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
    old_keys = [legacy_match_key(members) for members in clusters]

    target: dict[int, int] = {}
    taken: set[int] = set()

    def claim(i: int, series_id: int) -> None:
        if i not in target and series_id not in taken:
            target[i] = series_id
            taken.add(series_id)

    overlaps = []
    for i, members in enumerate(clusters):
        shared = _home_counts(members, auto_home, cloud_home)
        anchored = _anchored(shared, sizes, touched)
        overlaps.extend(
            (preference(series_id, count, anchored), i)
            for series_id, count in shared.items()
        )
    for (*_, series_id), i in sorted(overlaps):
        claim(i, series_id)

    plan = SeriesPlan(kept_manual=len(pinned) + len(pinned_cloud))
    placed_somewhere = {g for members in local for g in members}
    skipped: set[int] = set()
    namesakes: dict[str, list[int]] = defaultdict(list)
    for s in stored:
        if not (s.id in touched and (auto[s.id] or s.cloud)):
            namesakes[s.match_key].append(s.id)
    for i in range(len(clusters)):
        if i in target:
            continue
        if blocked_by_tombstone((keys[i], old_keys[i]), gids[i], decisions.tombstones):
            skipped.add(i)
            continue
        for series_id in namesakes.get(keys[i], []) + namesakes.get(old_keys[i], []):
            claim(i, series_id)
    for s in stored:
        if s.id in taken or auto[s.id] & placed_somewhere or not removed[s.id]:
            continue
        for i, members in enumerate(clusters):
            gone = [f for f in members if f.gid in removed[s.id]]
            if (
                i not in skipped
                and gone
                and s.match_key in (compute_cluster_match_key(gone), legacy_match_key(gone))
            ):
                claim(i, s.id)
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
    infos = [
        getattr(g, "info", None)
        or parse_title(g.title, g.title_jpn, getattr(g, "category", None))
        for g in galleries
    ]
    dates = Counter(i.date for i in infos if i.date)
    date = _mode(dates)
    if date and 2 * dates[date] > len(infos):
        artists = Counter(i.artist for i in infos if i.date == date and i.artist)
        if not artists:
            artists = Counter(a for g in galleries for a in getattr(g, "artists", ()))
        year, _, month = date.rpartition("-")
        label = f"{year}.{month}" if year else f"{int(month)}月"
        return f"{_mode(artists)} {label}".strip()

    coverage: dict[str, int] = {}

    def covered(key: str) -> int:
        if key not in coverage:
            coverage[key] = sum(any(k.startswith(key) for k in i.keys) for i in infos)
        return coverage[key]

    candidates = [
        (2 * covered(key) >= len(infos), japanese, covered(key), -len(text), text)
        for info in infos
        for key, (text, japanese) in info.readable.items()
    ]
    if candidates:
        _, _, count, _, name = max(candidates)
        if count < len(infos):
            name = name.rstrip("0123456789").rstrip(" #") or name
        return _without_stray_brackets(name)
    titles = [t for g in galleries for t in (g.title, g.title_jpn) if t]
    untagged = [" ".join(_SQUARE_TAG_RE.sub(" ", t).split()) for t in titles]
    worded = [t for t in untagged if any(ch.isalpha() for ch in t)]
    return min(worded or titles, key=len) if titles else "Series"


def _without_stray_brackets(name: str) -> str:
    if all(name.count(opening) == name.count(closing) for opening, closing in ("[]", "【】")):
        return name
    return " ".join(name.translate(_SQUARE_BRACKETS).split())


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
