"""Pair decisions through the API (docs/specs/dedup-series.md §8.4, §8.6).

Every gallery here is made up.  Each test runs in a throwaway database and skips
when none is reachable.
"""

from itertools import combinations, pairwise

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from test_dedup_links import Book, Library, pages
from test_series_plan import throwaway_database

from galleryvault.app.dependencies import get_session
from galleryvault.app.routers import duplicates, favorites
from galleryvault.app.state import app_state
from galleryvault.config import get_settings
from galleryvault.db.models import (
    AppConfig,
    DuplicateDecision,
    DuplicateGroup,
    DuplicateLink,
    Gallery,
)
from galleryvault.db.repositories.dedup_links import CLOUD_SIG_KEY
from galleryvault.services.tasks import TaskManager

DECISIONS = "/api/library/duplicates/decisions"
REVOKE = f"{DECISIONS}/revoke"
CROSS = "/api/library/duplicates/cross-gid"
FAVORITES = "/api/favorites/duplicates"

TITLE = "The Lantern Keeper Chronicle"


def versions(*gids: int, title: str = TITLE, favorited: bool = False) -> list[Book]:
    """Books that differ from each other in one page: every pair is a version."""
    return [
        Book(gid, (*pages("a", 19), f"own-{gid}"), title=title, favorited=favorited)
        for gid in gids
    ]


class Api(Library):
    def __init__(self, engine, factory, monkeypatch) -> None:
        super().__init__(engine, factory)
        self.monkeypatch = monkeypatch
        app = FastAPI()
        app.include_router(duplicates.router)
        app.include_router(favorites.router)

        async def session():
            async with factory() as request_session:
                yield request_session

        app.dependency_overrides[get_session] = session
        monkeypatch.setattr(app_state, "session_factory", factory)
        monkeypatch.setattr(app_state, "engine", engine)
        self.http = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
        self.use("title")

    def use(self, engine: str, *, worker: bool = True) -> None:
        self.monkeypatch.setattr(
            app_state,
            "settings",
            get_settings().model_copy(
                update={"dedup_engine": engine, "dedup_worker_enabled": worker}
            ),
        )

    async def post(self, url: str, body=None, *, status: int = 200) -> dict:
        response = await self.http.post(url, json=body)
        assert response.status_code == status, response.text
        return response.json()

    async def get(self, url: str, **params):
        response = await self.http.get(url, params=params)
        assert response.status_code == 200, response.text
        return response.json()

    async def cross(self, status: str = "open", scope_url: str = CROSS, **params) -> list[list[int]]:
        """Member gids of every listed group, keeper first then by gid."""
        body = await self.get(scope_url, status=status, **params)
        return [sorted(item["gid"] for item in group["items"]) for group in body["groups"]]

    async def decisions(self) -> dict[tuple[int, int], tuple[str, str]]:
        async with self.factory() as session:
            rows = await session.scalars(select(DuplicateDecision))
            return {(r.gid_a, r.gid_b): (r.verdict, r.source) for r in rows}

    async def old_group(
        self, members, *, key="made|up", kind="cross_gid", status="dismissed"
    ) -> int:
        async with self.factory() as session, session.begin():
            row = DuplicateGroup(
                kind=kind,
                group_key=key,
                status=status,
                member_gids=sorted(members),
                payload={"items": [{"gid": gid} for gid in members]},
                present=True,
            )
            session.add(row)
            await session.flush()
            return row.id

    async def old_rows(self, kind: str = "cross_gid") -> list[tuple[list[int], str]]:
        async with self.factory() as session:
            rows = await session.scalars(
                select(DuplicateGroup).where(DuplicateGroup.kind == kind).order_by(DuplicateGroup.id)
            )
            return [(list(row.member_gids), row.status) for row in rows]

    async def linked_crowd(self, count: int) -> list[int]:
        """A version group of ``count`` galleries, written as relations directly."""
        gids = list(range(1000, 1000 + count))
        async with self.factory() as session, session.begin():
            session.add_all(
                Gallery(
                    gid=gid,
                    title=f"Invented Crowd {gid}",
                    storage_type="cbz",
                    storage_path="",
                    path_hash=f"crowd-{gid}",
                    storage_signature="sig",
                    expunged=False,
                    trashed=False,
                )
                for gid in gids
            )
            session.add_all(
                DuplicateLink(
                    gid_a=a,
                    gid_b=b,
                    tier="version",
                    kind="near",
                    shared=19,
                    looks_matched=0,
                    a_in_b=0.95,
                    b_in_a=0.95,
                )
                for a, b in pairwise(gids)
            )
        return gids


@pytest.fixture
async def api(monkeypatch):
    async with throwaway_database() as (engine, factory):
        # The default task manager records runs through the app's own database.
        monkeypatch.setattr(app_state, "task_manager", TaskManager(session_factory=factory))
        library = Api(engine, factory, monkeypatch)
        async with library.http:
            yield library


async def ready(api, *books) -> None:
    await api.fill(books=books, clouds=())
    await api.settle()
    api.use("content")


# -- by gids -------------------------------------------------------------------


async def test_the_same_decision_again_writes_nothing(api) -> None:
    body = {"verdict": "distinct", "gids": [12, 10, 11]}
    await ready(api, *versions(10, 11, 12))

    assert await api.post(DECISIONS, body) == {"verdict": "distinct", "pairs": 3, "written": 3}
    assert await api.post(DECISIONS, body) == {"verdict": "distinct", "pairs": 3, "written": 0}
    assert await api.cross() == []
    assert await api.cross("dismissed") == [[10, 11, 12]]


async def test_the_opposite_decision_overwrites_and_becomes_the_users(api) -> None:
    await ready(api, *versions(10, 11))
    await api.old_group([10, 11])

    result = await api.post(DECISIONS, {"verdict": "same", "gids": [10, 11]})

    assert result == {"verdict": "same", "pairs": 1, "written": 1}
    assert await api.decisions() == {(10, 11): ("same", "user")}
    # the old group follows the decisions
    assert await api.old_rows() == [([10, 11], "open")]


async def test_decisions_work_under_the_title_engine_too(api) -> None:
    await api.fill(books=versions(10, 11), clouds=())

    await api.post(DECISIONS, {"verdict": "distinct", "gids": [10, 11]})

    assert await api.decisions() == {(10, 11): ("distinct", "user")}


async def test_same_raises_a_review_pair_and_keeps_its_evidence(api) -> None:
    await ready(api, Book(10, title=TITLE), Book(11, title=f"{TITLE} [Digital]"))
    (before,) = (await api.get(CROSS, tier="review"))["groups"]

    await api.post(DECISIONS, {"verdict": "same", "gids": [10, 11]})

    assert (await api.get(CROSS, tier="review"))["groups"] == []
    (after,) = (await api.get(CROSS, tier="version"))["groups"]
    assert (before["kind"], after["kind"]) == ("title", "manual")
    (old_link,), (new_link,) = before["links"], after["links"]
    assert new_link == {**old_link, "tier": "version", "kind": "manual", "decision": "same"}


async def test_same_leaves_a_version_relation_as_it_was(api) -> None:
    await ready(api, *versions(10, 11))
    (before,) = (await api.get(CROSS))["groups"]

    await api.post(DECISIONS, {"verdict": "same", "gids": [10, 11]})

    (after,) = (await api.get(CROSS))["groups"]
    (old_link,), (new_link,) = before["links"], after["links"]
    assert new_link == {**old_link, "decision": "same"}


async def test_revoking_by_gids_brings_the_pair_back(api) -> None:
    await ready(api, *versions(10, 11))
    await api.post(DECISIONS, {"verdict": "distinct", "gids": [10, 11]})

    assert await api.post(REVOKE, {"gids": [11, 10]}) == {"pairs": 1, "removed": 1}
    assert await api.post(REVOKE, {"gids": [11, 10]}) == {"pairs": 1, "removed": 0}
    # gids nobody knows are not checked when taking decisions back
    assert await api.post(REVOKE, {"gids": [7, 8]}) == {"pairs": 1, "removed": 0}
    assert await api.cross() == [[10, 11]]


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"verdict": "distinct"},
        {"gids": [10, 11]},
        {"verdict": "other", "gids": [10, 11]},
        {"verdict": "distinct", "gids": [10]},
        {"verdict": "distinct", "gids": [10, 10]},
        {"verdict": "distinct", "gids": [10, 0]},
        {"verdict": "distinct", "gids": [10, "11"]},
        {"verdict": "distinct", "gids": list(range(1, 102))},
        {"verdict": "distinct", "gids": [10, 11], "group_key": "version:10"},
        {"verdict": "distinct", "group_key": "version:10", "scope": "library"},
        {"verdict": "distinct", "group_key": "version:10", "scope": "x", "member_count": 2},
        {"verdict": "same", "group_key": "version:10", "scope": "library", "member_count": 2},
    ],
)
async def test_a_malformed_request_is_refused(api, body) -> None:
    await ready(api, *versions(10, 11))

    result = await api.post(DECISIONS, body, status=422)

    assert result["detail"]["code"] == "invalid_request"
    assert await api.decisions() == {}


async def test_a_gid_that_is_neither_local_nor_favourite_is_refused(api) -> None:
    await ready(api, *versions(10, 11))

    result = await api.post(DECISIONS, {"verdict": "distinct", "gids": [10, 77, 88]}, status=422)

    assert result["detail"]["code"] == "unknown_gid"
    assert result["detail"]["gids"] == [77, 88]
    assert await api.decisions() == {}


# -- by group key --------------------------------------------------------------


async def test_a_group_of_more_than_a_hundred_is_ignored_and_restored_whole(api) -> None:
    gids = await api.linked_crowd(102)
    api.use("content")
    pairs = len(list(combinations(gids, 2)))
    group = {"group_key": f"version:{gids[0]}", "scope": "library"}

    changed = await api.post(
        DECISIONS, {"verdict": "distinct", **group, "member_count": 101}, status=409
    )
    assert changed["detail"]["code"] == "group_changed"
    assert await api.decisions() == {}

    result = await api.post(DECISIONS, {"verdict": "distinct", **group, "member_count": 102})
    assert result == {"verdict": "distinct", "pairs": pairs, "written": pairs}
    # every pair of members, linked or not
    assert len(await api.decisions()) == pairs
    assert await api.cross() == []

    # it is now one dismissed group made of the pairs that have a relation
    assert await api.cross("dismissed") == [gids]
    changed = await api.post(REVOKE, {**group, "member_count": 101}, status=409)
    assert changed["detail"]["code"] == "group_changed"
    assert len(await api.decisions()) == pairs
    assert await api.post(REVOKE, {**group, "member_count": 102}) == {
        "pairs": pairs,
        "removed": pairs,
    }
    assert await api.decisions() == {}
    assert await api.cross() == [gids]


async def test_a_group_key_nobody_has_is_not_found(api) -> None:
    await ready(api, *versions(10, 11))
    body = {"group_key": "version:999", "scope": "library", "member_count": 2}

    for url, payload in ((DECISIONS, {"verdict": "distinct", **body}), (REVOKE, body)):
        result = await api.post(url, payload, status=404)
        assert result["detail"]["code"] == "group_not_found"


async def test_a_group_key_needs_the_content_engine(api) -> None:
    await ready(api, *versions(10, 11))
    api.use("title")
    body = {"group_key": "version:10", "scope": "library", "member_count": 2}

    for url, payload in ((DECISIONS, {"verdict": "distinct", **body}), (REVOKE, body)):
        result = await api.post(url, payload, status=409)
        assert result["detail"]["code"] == "engine_mismatch"
    assert await api.decisions() == {}


# -- favourites (§8.6) ---------------------------------------------------------


async def test_favourite_ignore_and_restore_under_the_content_engine(api) -> None:
    await ready(api, *versions(10, 11, 12, favorited=True))
    ignore = f"{FAVORITES}/ignore"

    # without gids the group is expanded by its key
    assert await api.post(ignore, {"key": "version:10"}) == {"ok": True, "key": "version:10"}
    assert len(await api.decisions()) == 3
    (entry,) = await api.get(f"{FAVORITES}/ignored")
    assert (entry["key"], entry["title"], entry["gids"]) == ("version:10", TITLE, [10, 11, 12])
    assert [item["gid"] for item in entry["items"]] == [10, 11, 12]
    assert (await api.get(f"{FAVORITES}/status"))["groups"] == []

    response = await api.http.delete(ignore, params={"key": "version:10"})
    assert response.json() == {"ok": True, "key": "version:10"}
    assert await api.decisions() == {}

    # with gids exactly those pairs are written
    await api.post(ignore, {"key": "version:10", "gids": [10, 11]})
    assert await api.decisions() == {(10, 11): ("distinct", "user")}
    assert (await api.post(f"{FAVORITES}/unignore?key=version:10"))["ok"] is True
    assert await api.decisions() == {}


async def test_an_unknown_favourite_key_is_not_found(api) -> None:
    await ready(api, *versions(10, 11, favorited=True))

    missing = await api.post(f"{FAVORITES}/ignore", {"key": "version:99"}, status=404)
    also = await api.post(f"{FAVORITES}/unignore?key=version:10", status=404)

    assert missing["detail"]["code"] == also["detail"]["code"] == "group_not_found"


async def test_title_engine_favourite_ignore_writes_the_pairs(api) -> None:
    await api.old_group([10, 11, 12], kind="favorites", key="k|title", status="open")

    await api.post(f"{FAVORITES}/ignore", {"key": "k|title"})

    assert await api.decisions() == {pair: ("distinct", "user") for pair in [(10, 11), (10, 12), (11, 12)]}
    assert await api.old_rows("favorites") == [([10, 11, 12], "dismissed")]

    response = await api.http.delete(f"{FAVORITES}/ignore", params={"key": "k|title"})
    assert response.status_code == 200
    assert await api.decisions() == {}
    assert await api.old_rows("favorites") == [([10, 11, 12], "open")]


async def test_a_favourite_scan_only_asks_the_worker_for_another_round(api) -> None:
    await ready(api, *versions(10, 11, favorited=True))
    idle = await api.get(f"{FAVORITES}/status")
    assert idle["running"] is False

    for _ in range(2):
        assert await api.post(f"{FAVORITES}/scan", status=202) == {"started": True}

    async with api.factory() as session:
        assert await session.get(AppConfig, CLOUD_SIG_KEY) is None
    assert (await api.get(f"{FAVORITES}/status"))["running"] is True

    api.use("content", worker=False)
    refused = await api.post(f"{FAVORITES}/scan", status=409)
    assert refused["detail"]["code"] == "worker_disabled"


async def test_favourite_status_total_stays_the_scan_progress(api) -> None:
    await ready(
        api,
        *versions(10, 11, favorited=True),
        Book(20, pages("b", 9), favorited=True),
        Book(21, pages("b", 9), favorited=True),
    )

    body = await api.get(f"{FAVORITES}/status", page=1, page_size=1)

    assert (body["total"], body["done"]) == (0, 0)
    assert (body["total_groups"], body["group_count"], body["item_count"]) == (2, 1, 2)
    assert (body["page"], body["page_size"], body["engine"]) == (1, 1, "content")
    assert body["counts"] == {"deletable": 1, "version": 1, "review": 0}
    assert (body["stale"], body["ignored"]) == (False, [])
