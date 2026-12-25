from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ...logging import log_extra

logger = logging.getLogger(__name__)

DEDUP_PACE_SECONDS = 10.0
DEDUP_PACE_CALM_REVIEWS = 3
DEDUP_PACE_HOLD_REVIEWS = 30
DEDUP_PACE_GAIN = 1.1
DEDUP_DISK_READERS = 3
DEDUP_DISK_SLOW_READ_MS = 50.0
DEDUP_DISK_OTHERS_BYTES = 4 << 20
DEDUP_DISK_OTHERS_SHARE = 0.25
DEDUP_DISK_SEEK_BYTES = 512 << 10
DEDUP_LOOK_SLOW_READ_MS = 10.0
DEDUP_CPU_PRESSURE = 25.0
_BLOCKS = Path("/sys/block")
_CPU_PRESSURE = Path("/proc/pressure/cpu")


@dataclass(frozen=True)
class Reading:
    rate: float
    strain: str | None = None
    others: bool = False


Meter = Callable[[float, float], Reading | None]


class Limit:
    def __init__(
        self,
        stage: str,
        name: str,
        *,
        most: int,
        cautious: int,
        meter: Meter,
        gain: float = DEDUP_PACE_GAIN,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.stage, self.name, self.most, self.cautious = stage, name, most, cautious
        self.allowed, self.resting = cautious, False
        self.meter, self._gain, self._clock, self._sleep = meter, gain, clock, sleep
        self._turn = threading.Condition()
        self._held = 0
        self._units = 0.0
        self._calm = self._hold = 0
        self._rate_before_one_more: float | None = None
        self._since = self._idle_since = clock()
        meter(0.0, 0.0)

    @contextmanager
    def slot(self) -> Iterator[Callable[[float], None]]:
        with self._turn:
            while self._held >= self.allowed:
                self._turn.wait()
            if not self._held and self._clock() - self._idle_since >= DEDUP_PACE_SECONDS:
                self._units, self._since = 0.0, self._clock()
                self.meter(0.0, 0.0)
            self._held += 1
        started = self._clock()
        try:
            yield self._count
        finally:
            if self.resting:
                self._sleep(self._clock() - started)
            with self._turn:
                self._held -= 1
                self._idle_since = self._clock()
                self._review()
                self._turn.notify_all()

    def _count(self, units: float) -> None:
        with self._turn:
            self._units += units

    def _review(self) -> None:
        seconds = self._clock() - self._since
        if seconds < DEDUP_PACE_SECONDS:
            return
        reading = self.meter(self._units, seconds)
        self._units, self._since = 0.0, self._clock()
        allowed, resting, reason = self._decide(reading)
        if (allowed, resting) != (self.allowed, self.resting):
            logger.info(
                "Dedup concurrency changed",
                extra=log_extra(
                    stage=self.stage,
                    disk=self.name,
                    allowed=allowed,
                    was=self.allowed,
                    resting=resting,
                    reason=reason,
                ),
            )
            self.allowed, self.resting = allowed, resting

    def _decide(self, reading: Reading | None) -> tuple[int, bool, str]:
        before, self._rate_before_one_more = self._rate_before_one_more, None
        if reading is None or reading.others or reading.strain:
            self._calm = 0
            if reading is None:
                return self.cautious, False, "no metrics"
            if reading.others:
                return 1, True, "used by others"
            return max(1, self.allowed - 1), False, reading.strain or ""
        if before is not None and reading.rate < before * self._gain:
            self._calm, self._hold = 0, DEDUP_PACE_HOLD_REVIEWS
            return self.allowed - 1, False, "one more was not faster"
        self._calm += 1
        self._hold = max(0, self._hold - 1)
        if self._calm >= DEDUP_PACE_CALM_REVIEWS and not self._hold and self.allowed < self.most:
            self._calm, self._rate_before_one_more = 0, reading.rate
            return self.allowed + 1, False, "calm"
        return self.allowed, False, "calm"


class Lane:
    def __init__(self, limit: Limit) -> None:
        self.limit = limit
        self._pool = ThreadPoolExecutor(
            max_workers=limit.most, thread_name_prefix=f"dedup-{limit.stage}"
        )

    def submit(self, work: Callable[..., Any], *args: Any, units: Callable[[Any], float]) -> Future:
        def run() -> Any:
            with self.limit.slot() as count:
                result = work(*args)
                count(units(result))
                return result

        return self._pool.submit(run)


def gather(futures: list[Future]) -> list[Any]:
    try:
        return [future.result() for future in futures]
    finally:
        for future in futures:
            future.cancel()


@dataclass(frozen=True)
class _Counters:
    reads: int
    read_ms: int
    read_bytes: int
    written_bytes: int


def _counters(stat: Path) -> _Counters | None:
    try:
        fields = [int(field) for field in stat.read_text().split()]
        return _Counters(fields[0], fields[3], fields[2] * 512, fields[6] * 512)
    except (OSError, ValueError, IndexError):
        return None


class DiskMeter:
    def __init__(self, stat: Path | None, *, slow_ms: float, shared: bool = False) -> None:
        self.stat, self._slow_ms, self._shared = stat, slow_ms, shared
        self._last: _Counters | None = None

    def __call__(self, units: float, seconds: float) -> Reading | None:
        now = None if self.stat is None else _counters(self.stat)
        last, self._last = self._last, now
        if now is None or last is None or seconds <= 0:
            return None
        ours = units / seconds
        reads = now.reads - last.reads
        wait = (now.read_ms - last.read_ms) / reads if reads else 0.0
        read = (now.read_bytes - last.read_bytes) / seconds
        written = (now.written_bytes - last.written_bytes) / seconds
        strain = "slow reads" if wait >= self._slow_ms else None
        if self._shared:
            return Reading(ours, strain)
        others = written >= DEDUP_DISK_OTHERS_BYTES or read - ours >= max(
            DEDUP_DISK_OTHERS_BYTES, ours * DEDUP_DISK_OTHERS_SHARE
        )
        return Reading(read + reads * DEDUP_DISK_SEEK_BYTES / seconds, strain, others)


class LookMeter:
    def __init__(self, disk: DiskMeter, pressure: Path = _CPU_PRESSURE) -> None:
        self._disk, self._pressure = disk, pressure

    def __call__(self, units: float, seconds: float) -> Reading | None:
        disk = self._disk(units, seconds)
        try:
            pressure = float(self._pressure.read_text().split("avg10=")[1].split()[0])
        except (OSError, ValueError, IndexError):
            pressure = None
        if seconds <= 0 or (disk is None and pressure is None):
            return None
        if pressure is not None and pressure >= DEDUP_CPU_PRESSURE:
            return Reading(units / seconds, "cpu pressure")
        return Reading(units / seconds, None if disk is None else disk.strain)


def device_stat(path: Path) -> Path | None:
    try:
        device = path.stat().st_dev
    except OSError:
        return None
    stat = Path(f"/sys/dev/block/{os.major(device)}:{os.minor(device)}/stat")
    return stat if stat.exists() else None


def disk_of(file: Path) -> str:
    try:
        return os.getxattr(file, "user.mergerfs.basepath").decode(errors="replace")
    except OSError:
        stat = device_stat(file)
        return "" if stat is None else stat.parent.name


def spinning_disk_read_by(read: Callable[[], int], blocks: Path = _BLOCKS) -> Path | None:
    def read_bytes() -> dict[Path, int]:
        found = {}
        for stat in blocks.glob("*/stat"):
            try:
                spinning = (stat.parent / "queue/rotational").read_text().strip() == "1"
            except OSError:
                continue
            if spinning and (counters := _counters(stat)) is not None:
                found[stat] = counters.read_bytes
        return found

    before = read_bytes()
    size = read()
    after = read_bytes()
    grew = [
        stat
        for stat, count in after.items()
        if stat in before and 0 < size <= count - before[stat] <= size * 1.25 + (256 << 10)
    ]
    return grew[0] if len(grew) == 1 else None
