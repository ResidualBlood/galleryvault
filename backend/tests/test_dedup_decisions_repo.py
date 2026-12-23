"""Pair decisions, the import of old dismissals and the status of old groups.

docs/specs/dedup-series.md §6.1 and §7.3.  Made-up gids; each test runs in a
throwaway database and skips when none is reachable.
"""

from itertools import combinations

import pytest
from sqlalchemy import select
from test_series_plan import throwaway_database

from galleryvault.db.models import DuplicateDecision, DuplicateGroup
from galleryvault.db.repositories import dedup_decisions as repo


@pytest.fixture
async def factory():
    async with throwaway_database() as (_engine, factory):
        yield factory


async def group(factory, key, members, *, kind="cross_gid", status="dismissed") -> int:
    async with factory() as session, session.begin():
        row = DuplicateGroup(
            kind=kind,
            group_key=key,
            status=status,
            member_gids=list(members),
            title="Made Up Group",
            payload={"items": []},
        )
        session.add(row)
        await session.flush()
        return row.id


async def run(factory, call, *args, **kwargs):
    async with factory() as session, session.begin():
        return await call(session, *args, **kwargs)


async def decisions(factory) -> dict[tuple[int, int], tuple[str, str]]:
    async with factory() as session:
        rows = await session.scalars(select(DuplicateDecision))
        return {(r.gid_a, r.gid_b): (r.verdict, r.source) for r in rows}


async def status_of(factory, group_id) -> str:
    async with factory() as session:
        return (await session.get(DuplicateGroup, group_id)).status


# -- writing and revoking ----------------------------------------------------


async def test_the_same_decision_again_writes_nothing(factory) -> None:
    pairs = [(2, 1), (1, 2), (1, 3)]

    assert await run(factory, repo.write_decisions, pairs, "distinct") == 2
    assert await run(factory, repo.write_decisions, pairs, "distinct") == 0

    assert await decisions(factory) == {
        (1, 2): ("distinct", "user"),
        (1, 3): ("distinct", "user"),
    }
    assert await run(factory, repo.load_decisions) == {(1, 2): "distinct", (1, 3): "distinct"}


async def test_the_opposite_decision_overwrites_and_becomes_the_users(factory) -> None:
    await run(factory, repo.write_decisions, [(1, 2)], "distinct", source="migrated")

    assert await run(factory, repo.write_decisions, [(1, 2)], "distinct") == 0
    assert await decisions(factory) == {(1, 2): ("distinct", "migrated")}
    assert await run(factory, repo.write_decisions, [(2, 1)], "same") == 1
    assert await decisions(factory) == {(1, 2): ("same", "user")}


async def test_revoking_removes_whatever_was_decided(factory) -> None:
    await run(factory, repo.write_decisions, [(1, 2)], "distinct")
    await run(factory, repo.write_decisions, [(1, 3)], "same")

    assert await run(factory, repo.revoke_decisions, [(2, 1), (3, 1), (4, 5)]) == 2
    assert await run(factory, repo.revoke_decisions, [(1, 2)]) == 0
    assert await decisions(factory) == {}


async def test_a_gid_cannot_be_judged_against_itself(factory) -> None:
    with pytest.raises(ValueError, match="two different gids"):
        await run(factory, repo.write_decisions, [(5, 5)], "distinct")
    assert await decisions(factory) == {}


# -- importing old dismissals ------------------------------------------------


async def test_import_fills_only_the_missing_pairs_of_dismissed_groups(factory) -> None:
    await group(factory, "a", [1, 2, 3])
    await group(factory, "b", [3, 4], kind="favorites")
    await group(factory, "c", [5, 6], status="open")
    await group(factory, "d", [7, 8], kind="same_gid")
    async with factory() as session, session.begin():
        session.add(DuplicateDecision(gid_a=1, gid_b=2, verdict="same", source="user"))
    assert await run(factory, repo.count_missing_dismissed_pairs) == 4  # (1, 2) says "same"

    assert await run(factory, repo.import_dismissed_groups) == 3
    assert await run(factory, repo.import_dismissed_groups) == 0

    stored = await decisions(factory)
    assert stored[1, 2] == ("same", "user")
    assert {p for p, v in stored.items() if v == ("distinct", "migrated")} == {
        (1, 3),
        (2, 3),
        (3, 4),
    }
    assert await run(factory, repo.count_missing_dismissed_pairs) == 1


async def test_import_handles_a_group_larger_than_one_statement(factory) -> None:
    members = range(100, 140)  # 780 pairs
    await group(factory, "big", members)

    assert await run(factory, repo.count_missing_dismissed_pairs) == 780
    assert await run(factory, repo.import_dismissed_groups) == 780
    assert set(await decisions(factory)) == set(combinations(members, 2))


async def test_an_import_that_fails_half_way_leaves_nothing_and_can_be_retried(
    factory, monkeypatch
) -> None:
    group_id = await group(factory, "big", range(100, 140))  # two statements
    real, batches = repo._rows, []

    def fail_on_the_second(*args):
        batches.append(args)
        if len(batches) == 2:
            raise RuntimeError("made up failure")
        return real(*args)

    monkeypatch.setattr(repo, "_rows", fail_on_the_second)
    with pytest.raises(RuntimeError, match="made up failure"):
        await run(factory, repo.write_decisions, [(100, 101)], "same")

    assert await decisions(factory) == {}
    assert await status_of(factory, group_id) == "dismissed"
    monkeypatch.setattr(repo, "_rows", real)
    assert await run(factory, repo.import_dismissed_groups) == 780
    assert await run(factory, repo.import_dismissed_groups) == 0


@pytest.mark.parametrize("call", ["write", "revoke"])
async def test_an_unimported_dismissal_survives_a_decision_inside_its_group(factory, call) -> None:
    # Rows dismissed by old code have no decisions until the next import; deriving
    # their status without it would reopen them for good.
    group_id = await group(factory, "old", [1, 2, 3])

    async with factory() as session, session.begin():
        if call == "write":
            assert await repo.write_decisions(session, [(1, 2)], "same") == 1
        else:
            assert await repo.revoke_decisions(session, [(1, 2)]) == 1
        await repo.rederive_group_status(session, [1, 2])

    stored = await decisions(factory)
    assert stored[1, 3] == stored[2, 3] == ("distinct", "migrated")
    assert await status_of(factory, group_id) == "open"


# -- the status of old groups ------------------------------------------------


async def test_status_follows_the_decisions_on_every_pair(factory) -> None:
    group_id = await group(factory, "a", [1, 2, 3], status="open")
    other = await group(factory, "b", [3, 4], status="open", kind="favorites")

    await run(factory, repo.write_decisions, [(1, 2), (1, 3)], "distinct")
    assert await run(factory, repo.rederive_group_status, [1, 2, 3]) == 0
    await run(factory, repo.write_decisions, [(2, 3)], "distinct")
    assert await run(factory, repo.rederive_group_status, [2, 3]) == 1
    assert await run(factory, repo.rederive_group_status, [2, 3]) == 0
    assert await status_of(factory, group_id) == "dismissed"
    assert await status_of(factory, other) == "open"

    await run(factory, repo.revoke_decisions, [(2, 3)])
    assert await run(factory, repo.rederive_group_status, [2, 3]) == 1
    assert await status_of(factory, group_id) == "open"


async def test_only_the_status_column_of_an_old_group_is_rewritten(factory) -> None:
    group_id = await group(factory, "a", [1, 2], status="open")
    await run(factory, repo.write_decisions, [(1, 2)], "distinct")

    await run(factory, repo.rederive_group_status, [1, 2])

    async with factory() as session:
        row = await session.get(DuplicateGroup, group_id)
    assert (row.status, row.member_gids, row.payload, row.title, row.present) == (
        "dismissed",
        [1, 2],
        {"items": []},
        "Made Up Group",
        True,
    )
    assert row.dismissed_at is None


async def test_a_group_of_one_is_never_dismissed_by_derivation(factory) -> None:
    group_id = await group(factory, "solo", [9], status="open")

    assert await run(factory, repo.rederive_group_status, [9, 10]) == 0
    assert await status_of(factory, group_id) == "open"
