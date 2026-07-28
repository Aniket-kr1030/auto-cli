from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from openharness.cli import app
from openharness.routing.trajectory import TrajectoryLog
from openharness.routing.types import RemainingQuota, RoutingTrajectoryRecord


def _record(task_id: str) -> RoutingTrajectoryRecord:
    return RoutingTrajectoryRecord(
        task_id=task_id,
        chosen_provider="anthropic_claude",
        quotas_at_decision=(
            RemainingQuota("anthropic_claude", 0.3, 0.0),
            RemainingQuota("google_antigravity", 0.9, 0.0),
        ),
        input_tokens=10,
        output_tokens=5,
        outcome="succeeded",
        recorded_at=0.0,
        metadata={"model": "claude-haiku-4-5"},
    )


def test_routing_status_runs(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("OPENHARNESS_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("OPENHARNESS_CONFIG_DIR", str(tmp_path / "config"))

    result = CliRunner().invoke(app, ["routing", "status"])

    assert result.exit_code == 0
    assert "trajectory log" in result.output
    assert "skillopt engine" in result.output


def test_routing_evolve_errors_without_records(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("OPENHARNESS_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("OPENHARNESS_CONFIG_DIR", str(tmp_path / "config"))

    result = CliRunner().invoke(app, ["routing", "evolve"])

    assert result.exit_code == 1
    assert "No trajectory records" in result.output


def test_routing_evolve_runs_and_marks_processed(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("OPENHARNESS_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("OPENHARNESS_CONFIG_DIR", str(tmp_path / "config"))

    from openharness.routing.trajectory import default_trajectory_path

    log = TrajectoryLog(default_trajectory_path())
    for i in range(3):
        log.append(_record(f"t{i}"))

    # Stub the actual SkillOpt run so the CLI test needs no engine.
    def fake_evolution(records, **kwargs):
        from openharness.routing.skillopt_trigger import SkillOptResult

        return SkillOptResult(
            ok=True, adopted=True, detail="evolved (stub)", skill_path="/tmp/s.md", n_tasks=len(records)
        )

    monkeypatch.setattr("openharness.routing.skillopt_trigger.run_skillopt_evolution", fake_evolution)

    # Pin the backend so the default `--backend auto` does not health-probe real
    # endpoints (Antigravity/DeepSeek/LM Studio) — this test must stay offline.
    result = CliRunner().invoke(app, ["routing", "evolve", "--backend", "mock"])

    assert result.exit_code == 0
    assert "evolved (stub)" in result.output
    # The processed marker advanced so a re-run with --min-new is a no-op.
    from openharness.routing.skillopt_trigger import processed_count

    assert processed_count(log) == 3


def test_routing_evolve_auto_backend_uses_resolved_choice(monkeypatch, tmp_path: Path):
    """`--backend auto` picks a backend via the probe chain, offline (stubbed)."""
    monkeypatch.setenv("OPENHARNESS_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("OPENHARNESS_CONFIG_DIR", str(tmp_path / "config"))

    from openharness.routing.skillopt_backend import BackendSelection, EvolutionBackend
    from openharness.routing.trajectory import default_trajectory_path

    log = TrajectoryLog(default_trajectory_path())
    log.append(_record("t0"))

    chosen = EvolutionBackend(
        name="antigravity", model="gemini-3-flash", label="Antigravity (gemini-3-flash)", env={"K": "v"}
    )
    monkeypatch.setattr(
        "openharness.routing.skillopt_backend.resolve_auto_backend",
        lambda: BackendSelection(backend=chosen, notes=["DeepSeek: skipped"]),
    )

    seen: dict = {}

    def fake_evolution(records, **kwargs):
        from openharness.routing.skillopt_trigger import SkillOptResult

        seen.update(kwargs)
        return SkillOptResult(ok=True, adopted=True, detail="evolved (stub)", n_tasks=len(records))

    monkeypatch.setattr("openharness.routing.skillopt_trigger.run_skillopt_evolution", fake_evolution)

    result = CliRunner().invoke(app, ["routing", "evolve"])

    assert result.exit_code == 0, result.output
    assert "Antigravity (gemini-3-flash)" in result.output
    # The resolved backend/model/env are threaded into the evolution run.
    assert seen["backend"] == "antigravity"
    assert seen["model"] == "gemini-3-flash"
    assert seen["env"] == {"K": "v"}
