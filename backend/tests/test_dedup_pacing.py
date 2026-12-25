import logging
import threading
import time
from pathlib import Path

from galleryvault.services.dedup import pacing
from galleryvault.services.dedup.pacing import DiskMeter, Lane, Limit, LookMeter, Reading

MIB = 1 << 20
CALM = Reading(10.0)


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Scripted:
    def __init__(self, readings: list[Reading | None]) -> None:
        self.readings = list(readings)

    def __call__(self, units: float, seconds: float) -> Reading | None:
        return self.readings.pop(0) if seconds else None


def limit_of(readings, *, most=3, cautious=1) -> tuple[Limit, Clock, list[float]]:
    clock, slept = Clock(), []
    limit = Limit(
        "folders", "disk-a", most=most, cautious=cautious, meter=Scripted(readings),
        clock=clock, sleep=slept.append,
    )
    return limit, clock, slept


def read_for(limit: Limit, clock: Clock, seconds: float = pacing.DEDUP_PACE_SECONDS) -> int:
    with limit.slot():
        clock.now += seconds
    return limit.allowed


def test_slow_reads_take_a_reader_away_and_calm_gives_it_back() -> None:
    readings = [Reading(10.0, "slow reads"), CALM, CALM, CALM, Reading(12.0)]
    limit, clock, _ = limit_of(readings, cautious=2)

    assert [read_for(limit, clock) for _ in readings] == [1, 1, 1, 2, 2]


def test_one_more_reader_that_is_not_faster_is_taken_back_and_not_tried_again_soon() -> None:
    hold = pacing.DEDUP_PACE_HOLD_REVIEWS
    readings = [CALM, CALM, CALM, Reading(10.5), *[CALM] * hold, Reading(30.0)]
    limit, clock, _ = limit_of(readings)

    allowed = [read_for(limit, clock) for _ in readings]

    assert allowed[:4] == [1, 1, 2, 1]
    assert set(allowed[4 : 3 + hold]) == {1}
    assert allowed[-2:] == [2, 2]


def test_without_metrics_the_cautious_number_is_used_and_reading_goes_on() -> None:
    limit, clock, slept = limit_of([None, None], most=4, cautious=2)
    limit.allowed = 4

    assert [read_for(limit, clock), read_for(limit, clock)] == [2, 2]
    assert not limit.resting and not slept


def test_a_disk_used_by_others_keeps_one_reader_that_rests_as_long_as_it_reads() -> None:
    limit, clock, slept = limit_of([Reading(10.0, others=True), CALM], cautious=3)

    assert (read_for(limit, clock), limit.resting) == (1, True)
    assert (read_for(limit, clock, 12.0), limit.resting) == (1, False)
    assert slept == [12.0]


def test_a_short_use_is_not_reviewed_and_an_idle_spell_starts_the_measurement_again() -> None:
    limit, clock, _ = limit_of([Reading(10.0, "slow reads")], cautious=2)

    assert read_for(limit, clock, 4.0) == 2
    clock.now += 600.0
    assert read_for(limit, clock, 4.0) == 2
    assert read_for(limit, clock, 6.0) == 1


def test_a_change_is_logged_with_its_stage_disk_number_and_reason(caplog) -> None:
    limit, clock, _ = limit_of([Reading(10.0, "slow reads")], cautious=2)

    with caplog.at_level(logging.INFO, logger=pacing.__name__):
        read_for(limit, clock)

    (record,) = caplog.records
    assert record.context == {
        "stage": "folders",
        "disk": "disk-a",
        "allowed": 1,
        "was": 2,
        "resting": False,
        "reason": "slow reads",
    }


def test_without_a_required_gain_one_more_reader_stays() -> None:
    readings = [CALM, CALM, CALM, Reading(9.0), CALM, CALM, Reading(8.0)]
    clock = Clock()
    limit = Limit(
        "fingerprints", "thumbnails", most=4, cautious=2, meter=Scripted(readings), gain=0.0,
        clock=clock,
    )

    assert [read_for(limit, clock) for _ in readings] == [2, 2, 3, 3, 3, 4, 4]


def test_no_more_than_the_allowed_number_read_at_once() -> None:
    lane = Lane(Limit("folders", "disk-a", most=3, cautious=2, meter=Scripted([])))
    running: list[int] = []
    peak: list[int] = []
    guard = threading.Lock()

    def read(number: int) -> int:
        with guard:
            running.append(number)
            peak.append(len(running))
        time.sleep(0.01)
        with guard:
            running.remove(number)
        return number

    done = pacing.gather([lane.submit(read, number, units=float) for number in range(12)])

    assert done == list(range(12))
    assert max(peak) == 2


def stat_line(*, reads=0, read_ms=0, read_bytes=0, written_bytes=0) -> str:
    return f"{reads} 0 {read_bytes // 512} {read_ms} 0 0 {written_bytes // 512} 0 0 0 0\n"


def disk_meter(tmp_path: Path, **kwargs) -> tuple[DiskMeter, Path]:
    stat = tmp_path / "stat"
    stat.write_text(stat_line())
    meter = DiskMeter(stat, slow_ms=50.0, **kwargs)
    assert meter(0.0, 0.0) is None
    return meter, stat


def test_a_disk_meter_reports_slow_reads_from_the_device_counters(tmp_path) -> None:
    meter, stat = disk_meter(tmp_path)

    work = 5.0 * MIB + 10 * pacing.DEDUP_DISK_SEEK_BYTES
    stat.write_text(stat_line(reads=100, read_ms=400, read_bytes=50 * MIB))
    assert meter(50.0 * MIB, 10.0) == Reading(work)
    stat.write_text(stat_line(reads=200, read_ms=9400, read_bytes=100 * MIB))
    assert meter(50.0 * MIB, 10.0) == Reading(work, "slow reads")


def test_a_disk_meter_sees_others_writing_to_or_reading_from_the_disk(tmp_path) -> None:
    meter, stat = disk_meter(tmp_path)

    stat.write_text(stat_line(reads=10, read_bytes=100 * MIB))
    assert meter(20.0 * MIB, 10.0).others
    stat.write_text(stat_line(reads=20, read_bytes=200 * MIB))
    assert not meter(98.0 * MIB, 10.0).others
    stat.write_text(stat_line(reads=30, read_bytes=300 * MIB, written_bytes=80 * MIB))
    assert meter(98.0 * MIB, 10.0).others


def test_a_shared_disk_is_judged_by_its_read_delay_only(tmp_path) -> None:
    meter, stat = disk_meter(tmp_path, shared=True)

    stat.write_text(stat_line(reads=10, read_bytes=100 * MIB, written_bytes=80 * MIB))
    assert meter(100.0, 10.0) == Reading(10.0)


def test_a_disk_meter_without_readable_counters_has_no_reading(tmp_path) -> None:
    meter, stat = disk_meter(tmp_path)

    stat.write_text("not counters")
    assert meter(1.0, 10.0) is None
    stat.unlink()
    assert meter(1.0, 10.0) is None
    assert DiskMeter(None, slow_ms=50.0)(1.0, 10.0) is None


def test_the_look_meter_follows_cpu_pressure_and_the_thumbnail_disk(tmp_path) -> None:
    disk, stat = disk_meter(tmp_path, shared=True)
    pressure = tmp_path / "cpu"
    meter = LookMeter(disk, pressure)

    assert LookMeter(DiskMeter(None, slow_ms=10.0), pressure)(100.0, 10.0) is None
    assert meter(100.0, 10.0) == Reading(10.0)

    pressure.write_text("some avg10=40.00 avg60=1.00 avg300=1.00 total=1\n")
    assert meter(100.0, 10.0) == Reading(10.0, "cpu pressure")
    pressure.write_text("some avg10=3.00 avg60=1.00 avg300=1.00 total=1\n")
    assert meter(100.0, 10.0) == Reading(10.0)
    stat.write_text(stat_line(reads=100, read_ms=9000))
    assert meter(100.0, 10.0) == Reading(10.0, "slow reads")


def block_device(blocks: Path, name: str, *, spinning: bool) -> Path:
    (blocks / name / "queue").mkdir(parents=True)
    (blocks / name / "queue/rotational").write_text("1\n" if spinning else "0\n")
    stat = blocks / name / "stat"
    stat.write_text(stat_line())
    return stat


def test_the_spinning_disk_behind_a_file_is_the_only_one_whose_reads_grew(tmp_path) -> None:
    first = block_device(tmp_path, "sda", spinning=True)
    second = block_device(tmp_path, "sdb", spinning=True)
    solid = block_device(tmp_path, "nvme0n1", spinning=False)

    def read_growing(*stats: Path):
        def read() -> int:
            for stat in stats:
                stat.write_text(stat_line(read_bytes=int(stat.read_text().split()[2]) * 512 + MIB))
            return MIB - 4096

        return read

    assert pacing.spinning_disk_read_by(read_growing(second, solid), tmp_path) == second
    assert pacing.spinning_disk_read_by(read_growing(first, second), tmp_path) is None
    assert pacing.spinning_disk_read_by(read_growing(solid), tmp_path) is None
    assert pacing.spinning_disk_read_by(lambda: 0, tmp_path) is None
