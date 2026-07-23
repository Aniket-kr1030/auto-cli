from __future__ import annotations

import json
import subprocess
from pathlib import Path

from openharness.routing.skillopt_trigger import (
    TASKS_FORMAT,
    find_skillopt_engine,
    mark_processed,
    processed_count,
    run_skillopt_evolution,
    should_trigger,
    trajectory_to_tasks_payload,
)
from openharness.routing.trajectory import TrajectoryLog
from openharness.routing.types import RemainingQuota, RoutingTrajectoryRecord


def _record(
    task_id: str = "t1",
    *,
    chosen: str = "anthropic_claude",
    claude: float = 0.5,
    antigravity: float = 0.9,
    antigravity_stale: bool = False,
    outcome: str = "succeeded",
) -> RoutingTrajectoryRecord:
    return RoutingTrajectoryRecord(
        task_id=task_id,
        chosen_provider=chosen,
        quotas_at_decision=(
            RemainingQuota("anthropic_claude", claude, 0.0),
            RemainingQuota("google_antigravity", antigravity, 0.0, stale=antigravity_stale),
        ),
        input_tokens=10,
        output_tokens=5,
        outcome=outcome,  # type: ignore[arg-type]
        recorded_at=0.0,
        metadata={"model": "claude-haiku-4-5"},
    )


# --- tasks payload conversion ----------------------------------------------


def test_payload_shape_and_reference_is_most_headroom():
    payload = trajectory_to_tasks_payload([_record()], target_skill_path="/tmp/x/SKILL.md")

    assert payload["format"] == TASKS_FORMAT
    assert payload["target_skill_path"] == "/tmp/x/SKILL.md"
    assert payload["reviewed"] is True
    (task,) = payload["tasks"]
    # antigravity (0.9) beats claude (0.5), so it is the reference answer.
    assert task["reference"] == "google_antigravity"
    assert task["reference_kind"] == "rule"
    assert task["outcome"] == "success"


def test_payload_maps_outcomes_to_skillopt_vocab():
    records = [
        _record("a", outcome="succeeded"),
        _record("b", outcome="errored", antigravity=0.8),
        _record("c", outcome="rate_limited", antigravity=0.7),
    ]
    outcomes = [t["outcome"] for t in trajectory_to_tasks_payload(records, target_skill_path="s")["tasks"]]
    assert outcomes == ["success", "fail", "fail"]


def test_payload_skips_records_with_no_fresh_reading():
    # Both readings stale -> no reference answer derivable -> skipped.
    rec = _record()
    rec = RoutingTrajectoryRecord(
        task_id=rec.task_id,
        chosen_provider=rec.chosen_provider,
        quotas_at_decision=(
            RemainingQuota("anthropic_claude", 0.5, 0.0, stale=True),
            RemainingQuota("google_antigravity", 0.9, 0.0, stale=True),
        ),
        input_tokens=1,
        output_tokens=1,
        outcome="succeeded",
        recorded_at=0.0,
    )
    assert trajectory_to_tasks_payload([rec], target_skill_path="s")["tasks"] == []


def test_payload_dedupes_identical_situations():
    records = [_record("t1"), _record("t2"), _record("t3")]  # same quotas/outcome
    tasks = trajectory_to_tasks_payload(records, target_skill_path="s")["tasks"]
    assert len(tasks) == 1


def test_payload_ignores_stale_reading_when_choosing_reference():
    # antigravity has the higher number but is stale, so claude is the reference.
    rec = _record(antigravity=0.99, antigravity_stale=True, claude=0.4)
    (task,) = trajectory_to_tasks_payload([rec], target_skill_path="s")["tasks"]
    assert task["reference"] == "anthropic_claude"


# --- engine location -------------------------------------------------------


def test_find_engine_prefers_path(monkeypatch):
    monkeypatch.setattr("openharness.routing.skillopt_trigger.shutil.which", lambda name: "/usr/bin/skillopt-sleep")
    engine = find_skillopt_engine()
    assert engine == (["/usr/bin/skillopt-sleep"], None)


def test_find_engine_uses_repo_env(monkeypatch, tmp_path: Path):
    (tmp_path / "skillopt_sleep").mkdir()
    monkeypatch.setattr("openharness.routing.skillopt_trigger.shutil.which", lambda name: None)
    monkeypatch.setenv("SKILLOPT_SLEEP_REPO", str(tmp_path))
    monkeypatch.setenv("SKILLOPT_SLEEP_PYTHON", "/opt/py")
    argv, cwd = find_skillopt_engine()
    assert argv == ["/opt/py", "-m", "skillopt_sleep"]
    assert cwd == tmp_path


def test_find_engine_none_when_unavailable(monkeypatch):
    monkeypatch.setattr("openharness.routing.skillopt_trigger.shutil.which", lambda name: None)
    monkeypatch.delenv("SKILLOPT_SLEEP_REPO", raising=False)
    assert find_skillopt_engine() is None


# --- evolution run (stubbed subprocess) ------------------------------------


def _engine_on_path(monkeypatch):
    monkeypatch.setattr(
        "openharness.routing.skillopt_trigger.find_skillopt_engine",
        lambda: (["skillopt-sleep"], None),
    )


def test_run_evolution_unavailable_engine(monkeypatch):
    monkeypatch.setattr("openharness.routing.skillopt_trigger.find_skillopt_engine", lambda: None)
    result = run_skillopt_evolution([_record()])
    assert result.ok is False
    assert "not found" in result.detail


def test_run_evolution_no_usable_records(monkeypatch):
    _engine_on_path(monkeypatch)
    result = run_skillopt_evolution([], runner=_fail_if_called)
    assert result.ok is False
    assert "no usable" in result.detail


def test_run_evolution_success_and_adopt(monkeypatch, tmp_path: Path):
    _engine_on_path(monkeypatch)
    target = tmp_path / "cli-routing" / "SKILL.md"
    captured = {}

    def fake_runner(cmd, **kwargs):
        captured["cmd"] = cmd
        # The tasks-file lives in a temp dir only for the duration of this call,
        # so read it now rather than after run_skillopt_evolution returns.
        tasks_file = cmd[cmd.index("--tasks-file") + 1]
        captured["payload"] = json.loads(Path(tasks_file).read_text(encoding="utf-8"))
        # skillopt would write the adopted skill; simulate that side effect.
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("# cli-routing (evolved)\n", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout='{"adopted": true}', stderr="")

    result = run_skillopt_evolution(
        [_record()], target_skill_path=target, runner=fake_runner
    )

    assert result.ok is True
    assert result.adopted is True
    assert result.skill_path == str(target)
    assert "--auto-adopt" in captured["cmd"]
    assert "--backend" in captured["cmd"] and "mock" in captured["cmd"]
    # The tasks-file we handed skillopt is a valid v1 payload.
    assert captured["payload"]["format"] == TASKS_FORMAT
    assert captured["payload"]["target_skill_path"] == str(target)


def test_run_evolution_seeds_target_when_missing(monkeypatch, tmp_path: Path):
    _engine_on_path(monkeypatch)
    target = tmp_path / "cli-routing" / "SKILL.md"
    seen_seed = {}

    def fake_runner(cmd, **kwargs):
        # By the time skillopt runs, the seed must already exist for it to optimize.
        seen_seed["exists"] = target.exists()
        seen_seed["text"] = target.read_text(encoding="utf-8") if target.exists() else ""
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    run_skillopt_evolution([_record()], target_skill_path=target, runner=fake_runner)

    assert seen_seed["exists"] is True
    assert "cli-routing" in seen_seed["text"]


def test_run_evolution_not_adopted_when_skill_unchanged(monkeypatch, tmp_path: Path):
    # skillopt-sleep can exit 0 while declining to adopt (mock backend, or no
    # improvement) — the seeded file is untouched. `adopted` must be False then,
    # not just because the file exists from seeding.
    _engine_on_path(monkeypatch)
    target = tmp_path / "cli-routing" / "SKILL.md"

    def fake_runner(cmd, **kwargs):
        # Reads/optimizes but writes nothing back.
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    result = run_skillopt_evolution([_record()], target_skill_path=target, runner=fake_runner)

    assert result.ok is True
    assert result.adopted is False
    assert result.skill_path is None
    assert "unchanged" in result.detail


def test_run_evolution_survives_unseedable_target(monkeypatch, tmp_path: Path):
    # A read-only target location must degrade to a failed result, not raise.
    _engine_on_path(monkeypatch)
    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="utf-8")  # a file where a dir is needed
    target = blocker / "cli-routing" / "SKILL.md"

    result = run_skillopt_evolution([_record()], target_skill_path=target, runner=_fail_if_called)

    assert result.ok is False
    assert "seed" in result.detail


def test_run_evolution_no_adopt_stages_only(monkeypatch, tmp_path: Path):
    # With --no-adopt, a changed skill is not counted as adopted; it is staged.
    _engine_on_path(monkeypatch)
    target = tmp_path / "cli-routing" / "SKILL.md"

    def fake_runner(cmd, **kwargs):
        assert "--auto-adopt" not in cmd
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("# changed\n", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    result = run_skillopt_evolution(
        [_record()], target_skill_path=target, auto_adopt=False, runner=fake_runner
    )

    assert result.ok is True
    assert result.adopted is False
    assert result.skill_path is None
    assert "staged for review" in result.detail


def test_run_evolution_reports_nonzero_exit(monkeypatch, tmp_path: Path):
    _engine_on_path(monkeypatch)

    def fake_runner(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 3, stdout="", stderr="boom detail")

    result = run_skillopt_evolution(
        [_record()], target_skill_path=tmp_path / "s.md", runner=fake_runner
    )
    assert result.ok is False
    assert "exited 3" in result.detail
    assert "boom detail" in result.detail


def test_run_evolution_handles_timeout(monkeypatch, tmp_path: Path):
    _engine_on_path(monkeypatch)

    def fake_runner(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, timeout=1)

    result = run_skillopt_evolution(
        [_record()], target_skill_path=tmp_path / "s.md", runner=fake_runner, timeout=1
    )
    assert result.ok is False
    assert "timed out" in result.detail


def _fail_if_called(*args, **kwargs):
    raise AssertionError("runner should not be called")


# --- opportunistic trigger condition ---------------------------------------


def test_should_trigger_threshold(tmp_path: Path):
    log = TrajectoryLog(tmp_path / "traj.jsonl")
    for i in range(3):
        log.append(_record(f"t{i}"))

    assert should_trigger(log, min_new_records=5) is False
    assert should_trigger(log, min_new_records=3) is True


def test_marker_tracks_processed_records(tmp_path: Path):
    log = TrajectoryLog(tmp_path / "traj.jsonl")
    for i in range(4):
        log.append(_record(f"t{i}"))

    assert processed_count(log) == 0
    mark_processed(log, 4)
    assert processed_count(log) == 4
    # No new records since the marker -> don't trigger.
    assert should_trigger(log, min_new_records=1) is False

    log.append(_record("t5"))
    log.append(_record("t6"))
    assert should_trigger(log, min_new_records=2) is True
