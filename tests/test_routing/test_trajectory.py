from __future__ import annotations

from pathlib import Path

from openharness.routing.trajectory import RoutingTrajectoryRecorder, TrajectoryLog
from openharness.routing.types import RemainingQuota, RoutingTrajectoryRecord


def _record(task_id: str = "t1", outcome: str = "succeeded") -> RoutingTrajectoryRecord:
    return RoutingTrajectoryRecord(
        task_id=task_id,
        chosen_provider="anthropic_claude",
        quotas_at_decision=(
            RemainingQuota("anthropic_claude", 0.57, 100.0),
            RemainingQuota("google_antigravity", 1.0, 100.0, detail="live"),
        ),
        input_tokens=120,
        output_tokens=45,
        outcome=outcome,  # type: ignore[arg-type]
        recorded_at=123.0,
        metadata={"model": "claude-haiku-4-5"},
    )


def test_append_and_read_roundtrip(tmp_path: Path):
    log = TrajectoryLog(tmp_path / "trajectories.jsonl")
    log.append(_record("a"))
    log.append(_record("b", outcome="rate_limited"))

    records = list(log.read())

    assert [r.task_id for r in records] == ["a", "b"]
    assert records[1].outcome == "rate_limited"
    # Nested quota tuple survives the JSON round trip.
    assert records[0].quotas_at_decision[1].provider == "google_antigravity"
    assert records[0].quotas_at_decision[1].detail == "live"
    assert records[0].metadata == {"model": "claude-haiku-4-5"}


def test_read_skips_corrupt_lines(tmp_path: Path):
    path = tmp_path / "trajectories.jsonl"
    log = TrajectoryLog(path)
    log.append(_record("good1"))
    # A partial/hand-mangled line must not abort consumption of valid rows.
    with path.open("a", encoding="utf-8") as stream:
        stream.write("{not valid json\n")
        stream.write('{"task_id": "missing-fields"}\n')
    log.append(_record("good2"))

    records = list(log.read())

    assert [r.task_id for r in records] == ["good1", "good2"]


def test_read_missing_file_is_empty(tmp_path: Path):
    assert list(TrajectoryLog(tmp_path / "nope.jsonl").read()) == []


def test_recorder_writes_full_record_from_turn_signals(tmp_path: Path):
    log = TrajectoryLog(tmp_path / "trajectories.jsonl")
    recorder = RoutingTrajectoryRecorder(
        chosen_provider="google_antigravity",
        quotas=(RemainingQuota("google_antigravity", 1.0, 100.0),),
        log=log,
    )

    recorder.record_turn(
        task_id="turn-1",
        input_tokens=10,
        output_tokens=3,
        outcome="succeeded",
        metadata={"model": "gemini-3.1-pro-high"},
    )

    (record,) = list(log.read())
    assert record.chosen_provider == "google_antigravity"
    assert record.quotas_at_decision[0].provider == "google_antigravity"
    assert record.input_tokens == 10
    assert record.output_tokens == 3
    assert record.metadata == {"model": "gemini-3.1-pro-high"}


def test_recorder_never_raises_on_write_failure(tmp_path: Path):
    # Point the log at a path that cannot be created (a file used as a directory).
    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="utf-8")
    recorder = RoutingTrajectoryRecorder(
        chosen_provider="anthropic_claude",
        log=TrajectoryLog(blocker / "trajectories.jsonl"),
    )

    # Must swallow the error — telemetry can't break a turn.
    recorder.record_turn(
        task_id="t", input_tokens=1, output_tokens=1, outcome="succeeded"
    )
