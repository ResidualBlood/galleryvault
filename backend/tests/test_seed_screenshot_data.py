from __future__ import annotations

import asyncio
import importlib.util
import os
import sys
import uuid
from collections.abc import Generator
from pathlib import Path
from types import ModuleType

import pytest
from alembic.config import Config
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from alembic import command
from galleryvault.config import get_settings, load_settings
from galleryvault.db.models import (
    DownloadTask,
    FavoriteItem,
    Gallery,
    LocalList,
    Series,
)

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_ROOT.parent


def _resolve_script_path() -> Path:
    env_path = os.environ.get("GV_SEED_SCRIPT")
    if env_path:
        return Path(env_path)
    for candidate in (
        REPO_ROOT / "scripts" / "seed_screenshot_data.py",
        BACKEND_ROOT / "scripts" / "seed_screenshot_data.py",
    ):
        if candidate.is_file():
            return candidate
    return REPO_ROOT / "scripts" / "seed_screenshot_data.py"


SCRIPT_PATH = _resolve_script_path()


def _load_seed_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("seed_screenshot_data_under_test", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _replace_db_name(url: str, db_name: str) -> str:
    base, sep, query = url.partition("?")
    prefix, _slash, _old = base.rpartition("/")
    rebuilt = f"{prefix}/{db_name}"
    return f"{rebuilt}{sep}{query}" if sep else rebuilt


def _alembic_config(db_url: str) -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    return cfg


async def _create_temp_db(admin_url: str, db_name: str) -> None:
    admin_engine = create_async_engine(admin_url, isolation_level="AUTOCOMMIT")
    try:
        async with admin_engine.connect() as conn:
            await conn.execute(text(f'CREATE DATABASE "{db_name}"'))
    finally:
        await admin_engine.dispose()


async def _drop_temp_db(admin_url: str, db_name: str) -> None:
    admin_engine = create_async_engine(admin_url, isolation_level="AUTOCOMMIT")
    try:
        async with admin_engine.connect() as conn:
            await conn.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname = :name AND pid <> pg_backend_pid()"
                ),
                {"name": db_name},
            )
            await conn.execute(text(f'DROP DATABASE IF EXISTS "{db_name}"'))
    finally:
        await admin_engine.dispose()


@pytest.fixture
def temp_pg_db(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> Generator[tuple[str, str], None, None]:
    base_url = get_settings().database_url
    admin_url = _replace_db_name(base_url, "postgres")
    db_name = f"gv_seed_test_{uuid.uuid4().hex[:10]}"
    test_url = _replace_db_name(base_url, db_name)

    try:
        asyncio.run(_create_temp_db(admin_url, db_name))
    except OSError as exc:
        pytest.skip(f"Database connection unavailable: {exc}")

    try:
        monkeypatch.setenv("DATABASE_URL", test_url)
        monkeypatch.setenv("THUMBNAIL_CACHE_DIR", str(tmp_path / "thumbs"))
        load_settings.cache_clear()
        command.upgrade(_alembic_config(test_url), "head")
        yield db_name, test_url
    finally:
        load_settings.cache_clear()
        asyncio.run(_drop_temp_db(admin_url, db_name))


def _run_main(
    module: ModuleType,
    argv: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> int:
    monkeypatch.setattr(sys, "argv", [str(SCRIPT_PATH), *argv])
    try:
        module.main()
        return 0
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 1


def test_requires_explicit_directories_and_confirm_flag(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    module = _load_seed_module()
    monkeypatch.setenv("GV_SEED_LIBRARY", str(tmp_path / "guard_lib"))
    monkeypatch.setenv("GV_SEED_DOWNLOADS", str(tmp_path / "guard_dl"))
    monkeypatch.setenv("GV_SEED_ARCHIVE", str(tmp_path / "guard_arc"))

    code_no_args = _run_main(module, ["--files-only"], monkeypatch)
    assert code_no_args != 0
    assert not (tmp_path / "guard_lib").exists()

    lib = tmp_path / "lib"
    dl = tmp_path / "dl"
    arc = tmp_path / "arc"
    code_no_confirm = _run_main(
        module,
        ["--library", str(lib), "--downloads", str(dl), "--archive", str(arc), "--files-only"],
        monkeypatch,
    )
    assert code_no_confirm != 0
    captured = capsys.readouterr()
    combined = captured.out + captured.err
    assert str(lib) in combined
    assert not lib.exists()


def test_rejects_foreign_files_without_modifying_files_or_db(
    temp_pg_db: tuple[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    db_name, test_url = temp_pg_db
    module = _load_seed_module()
    lib = tmp_path / "lib"
    dl = tmp_path / "dl"
    arc = tmp_path / "arc"
    lib.mkdir()
    dl.mkdir()
    arc.mkdir()
    foreign_cbz = lib / "REAL-USER-FILE.cbz"
    foreign_cbz.write_bytes(b"real-user-data")
    foreign_cold = arc / "real-cold"
    foreign_cold.mkdir()
    (foreign_cold / "keep.cbz").write_bytes(b"cold-data")

    code = _run_main(
        module,
        [
            "--library",
            str(lib),
            "--downloads",
            str(dl),
            "--archive",
            str(arc),
            "--confirm-seed-overwrite",
        ],
        monkeypatch,
    )
    assert code != 0
    out_err = capsys.readouterr()
    combined = out_err.out + out_err.err
    assert db_name in combined
    assert str(lib) in combined
    if ":" in test_url and "@" in test_url:
        secret_part = test_url.split("://", 1)[1].split("@", 1)[0].split(":", 1)[-1]
        if secret_part:
            assert secret_part not in combined

    assert foreign_cbz.read_bytes() == b"real-user-data"
    assert (foreign_cold / "keep.cbz").read_bytes() == b"cold-data"

    async def _gallery_count() -> int:
        engine = create_async_engine(test_url)
        try:
            async with async_sessionmaker(engine)() as session:
                return int(await session.scalar(select(func.count()).select_from(Gallery)) or 0)
        finally:
            await engine.dispose()

    assert asyncio.run(_gallery_count()) == 0


@pytest.mark.parametrize("extra_args", [[], ["--no-clean"]])
def test_rejects_foreign_db_data_without_modifying_files_or_db(
    temp_pg_db: tuple[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    extra_args: list[str],
) -> None:
    db_name, test_url = temp_pg_db
    module = _load_seed_module()
    lib = tmp_path / "lib"
    dl = tmp_path / "dl"
    arc = tmp_path / "arc"
    lib.mkdir()
    dl.mkdir()
    arc.mkdir()

    async def _insert_user_rows() -> None:
        engine = create_async_engine(test_url)
        try:
            factory = async_sessionmaker(engine)
            async with factory() as session, session.begin():
                session.add(LocalList(name="REAL"))
                session.add(
                    FavoriteItem(
                        favcat=0,
                        gid=123456,
                        token="real000001",
                        title="Real User Fav",
                        url="https://e-hentai.org/g/123456/real000001/",
                    )
                )
                session.add(Series(name="Real Series", match_key="real:series", name_manual=True))
                session.add(
                    DownloadTask(
                        gid=123457,
                        token="real000002",
                        title="Real Download",
                        status="pending",
                        mode="gallery",
                    )
                )
        finally:
            await engine.dispose()

    asyncio.run(_insert_user_rows())

    code = _run_main(
        module,
        [
            "--library",
            str(lib),
            "--downloads",
            str(dl),
            "--archive",
            str(arc),
            "--confirm-seed-overwrite",
            *extra_args,
        ],
        monkeypatch,
    )
    assert code != 0
    out_err = capsys.readouterr()
    combined = out_err.out + out_err.err
    assert db_name in combined
    assert str(lib) in combined
    assert list(lib.iterdir()) == []
    assert list(dl.iterdir()) == []
    assert list(arc.iterdir()) == []

    async def _verify_intact() -> None:
        engine = create_async_engine(test_url)
        try:
            async with async_sessionmaker(engine)() as session:
                lists = (await session.scalars(select(LocalList.name))).all()
                assert lists == ["REAL"]
                fav_gids = (await session.scalars(select(FavoriteItem.gid))).all()
                assert fav_gids == [123456]
                series_names = (await session.scalars(select(Series.name))).all()
                assert series_names == ["Real Series"]
                dl_gids = (await session.scalars(select(DownloadTask.gid))).all()
                assert dl_gids == [123457]
        finally:
            await engine.dispose()

    asyncio.run(_verify_intact())


def test_empty_env_and_double_run_succeed(
    temp_pg_db: tuple[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _db_name, test_url = temp_pg_db
    module = _load_seed_module()
    lib = tmp_path / "lib"
    dl = tmp_path / "dl"
    arc = tmp_path / "arc"

    argv = [
        "--library",
        str(lib),
        "--downloads",
        str(dl),
        "--archive",
        str(arc),
        "--confirm-seed-overwrite",
    ]
    assert _run_main(module, argv, monkeypatch) == 0
    assert _run_main(module, argv, monkeypatch) == 0

    async def _gallery_count() -> int:
        engine = create_async_engine(test_url)
        try:
            async with async_sessionmaker(engine)() as session:
                return int(await session.scalar(select(func.count()).select_from(Gallery)) or 0)
        finally:
            await engine.dispose()

    assert asyncio.run(_gallery_count()) == len(module.GALLERIES)
    assert any(lib.iterdir())
    assert any(dl.iterdir())
    assert any(arc.iterdir())
    assert os.environ["DATABASE_URL"] == test_url
