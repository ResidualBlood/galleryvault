import asyncio
import contextlib
import hashlib
import inspect
import logging
import os
import warnings
from typing import Any

os.environ.setdefault("GALLERYVAULT_ENABLE_WORKERS", "0")

warnings.filterwarnings("ignore", message=r".*Connection\._cancel.*", category=RuntimeWarning)

try:
    from passlib.handlers.pbkdf2 import pbkdf2_sha256

    if hasattr(pbkdf2_sha256, "default_rounds"):
        pbkdf2_sha256.default_rounds = 1
except ImportError:
    pass

_orig_pbkdf2_hmac = hashlib.pbkdf2_hmac
_AUTH_MODULE_SUFFIX = "galleryvault/auth.py"


def _fast_pbkdf2_hmac(hash_name, password, salt, iterations, dklen=None):
    frame = inspect.currentframe()
    caller = frame.f_back.f_code.co_filename if frame and frame.f_back else ""
    if caller.endswith(_AUTH_MODULE_SUFFIX):
        iterations = 1
    if dklen is not None:
        return _orig_pbkdf2_hmac(hash_name, password, salt, iterations, dklen)
    return _orig_pbkdf2_hmac(hash_name, password, salt, iterations)


hashlib.pbkdf2_hmac = _fast_pbkdf2_hmac

import pytest

from galleryvault import logging as gv_logging
from galleryvault.app.main import app
from galleryvault.app.state import app_state
from galleryvault.services.tasks import default_task_manager


@pytest.fixture(autouse=True)
def _fast_asyncio_sleep(monkeypatch):
    _orig_sleep = asyncio.sleep

    async def _fast_sleep(delay=0, result=None, *args, **kwargs):
        frame = inspect.currentframe().f_back
        filename = frame.f_code.co_filename if frame else ""
        if (
            "downloader.py" in filename
            or "download_worker.py" in filename
            or "/services/download/" in filename.replace("\\", "/")
            or (delay >= 1.0 and "test_" not in filename)
        ):
            await _orig_sleep(0)
            return result
        return await _orig_sleep(delay, result, *args, **kwargs)

    monkeypatch.setattr(asyncio, "sleep", _fast_sleep)


@pytest.fixture(autouse=True)
def _no_eh_cooldown():
    from galleryvault.services.eh_client import eh_cooldown

    def reset() -> None:
        eh_cooldown.clear()
        eh_cooldown.held_jobs.clear()
        eh_cooldown.exit_bans.clear()

    reset()
    yield
    reset()


@pytest.fixture(autouse=True)
def _fresh_loaded_settings():
    from galleryvault.config import load_settings

    load_settings.cache_clear()
    try:
        yield
    finally:
        load_settings.cache_clear()


@pytest.fixture(autouse=True)
def _isolate_app_state():
    orig_settings = app_state.settings
    orig_session_factory = app_state.session_factory
    orig_eh_client = app_state.eh_client
    orig_telegram = app_state.telegram
    orig_task_manager = app_state.task_manager
    orig_downloader = app_state.downloader
    orig_extra = dict(app_state.extra)

    task_managers = [default_task_manager]
    if app_state.task_manager is not None and app_state.task_manager is not default_task_manager:
        task_managers.append(app_state.task_manager)
    history_snapshots: list[tuple[Any, list[dict[str, Any]]]] = []
    for manager in task_managers:
        history = getattr(manager, "task_history", None)
        if isinstance(history, list):
            history_snapshots.append((manager, history))
            history.clear()
            manager.task_history = history

    if app_state.worker_engine is not None:
        try:
            app_state.worker_engine.sync_engine.dispose()
        except Exception:  # noqa: BLE001, S110
            pass
    app_state.worker_engine = None
    app_state.worker_session_factory = None

    yield

    app_state.reset()
    app_state.settings = orig_settings
    app_state.session_factory = orig_session_factory
    app_state.eh_client = orig_eh_client
    app_state.telegram = orig_telegram
    app_state.task_manager = orig_task_manager
    app_state.downloader = orig_downloader
    app_state.extra = orig_extra
    for manager, history in history_snapshots:
        history.clear()
        manager.task_history = history
    try:
        from galleryvault.app.main import app

        app.state.settings = orig_settings
        app.state.worker_engine = None
        app.state.worker_session_factory = None
    except (ImportError, AttributeError):
        pass


@pytest.fixture(autouse=True)
def _reset_login_throttle_state():
    from galleryvault import auth as auth_module

    def _clear() -> None:
        for name in ("_login_attempts", "_account_failures", "_account_locked_until"):
            state = getattr(auth_module, name, None)
            if isinstance(state, dict):
                state.clear()

    _clear()
    try:
        yield
    finally:
        _clear()


@pytest.fixture(autouse=True)
def _reset_remote_cover_state():
    def _clear() -> None:
        from galleryvault.services.favorites import cover_cache

        clear = getattr(cover_cache, "clear_remote_cover_negative", None)
        if clear is not None:
            clear()
        inflight = getattr(cover_cache, "_cover_inflight", None)
        if isinstance(inflight, dict):
            inflight.clear()
        cover_cache._cover_gate = None
        cover_cache._cover_gate_loop = None
        cover_cache._cover_next_slot = 0.0

    _clear()
    try:
        yield
    finally:
        _clear()


def bind_runtime(**kwargs):
    for k, v in kwargs.items():
        setattr(app_state, k, v)
    from galleryvault.app.state import sync_state

    sync_state(app)
    return app


@pytest.fixture
def runtime():
    return bind_runtime


@pytest.fixture
def restore_logging():
    names = ("", "uvicorn", "uvicorn.error", "uvicorn.access", "httpx", "httpcore")
    saved = {
        name: (
            logging.getLogger(name).handlers[:],
            logging.getLogger(name).level,
            logging.getLogger(name).propagate,
        )
        for name in names
    }
    handle_error = logging.Handler.handleError
    log_file, log_root = gv_logging._current_log_file, gv_logging._current_log_root
    gv_logging.clear_recent_logs()
    yield
    for name, (handlers, level, propagate) in saved.items():
        logger = logging.getLogger(name)
        for handler in logger.handlers:
            if handler not in handlers:
                with contextlib.suppress(OSError):
                    handler.close()
        logger.handlers[:] = handlers
        logger.setLevel(level)
        logger.propagate = propagate
    logging.Handler.handleError = handle_error
    gv_logging._current_log_file, gv_logging._current_log_root = log_file, log_root
    gv_logging.clear_recent_logs()
