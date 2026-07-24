"""Trigger SkillOpt-Sleep to evolve the routing skill from logged trajectories.

OpenHarness drives ``skillopt-sleep`` itself (the "online" evolution the plan
chose) rather than leaving it to a human. The flow:

  trajectory log  ->  skillopt_sleep.tasks.v1 tasks-file  ->  `skillopt-sleep run
  --tasks-file ... --target-skill-path ... [--auto-adopt]`  ->  adopted SKILL.md
  in OpenHarness's user skill dir, which the loader picks up (overriding the
  bundled seed).

Two facts about the real SkillOpt-Sleep interface (confirmed against the repo)
that differ from the original plan sketch:

* There is no ``best_skill.md``. SkillOpt-Sleep stages a ``proposed_SKILL.md``
  and its ``adopt`` step copies it over the *live* target skill file. With
  ``--auto-adopt`` that happens in one run.
* Its input is a ``skillopt_sleep.tasks.v1`` tasks-file (replayable tasks with a
  reference answer), not raw "scored rollouts". We map each routing trajectory
  to one such task whose reference answer is the backend that empirically had
  the most headroom at decision time.

SkillOpt is treated as an external subprocess, not a Python dependency — nothing
here imports it, and the tasks-file JSON is emitted directly.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Sequence

from openharness.routing.trajectory import TrajectoryLog
from openharness.routing.types import RoutingTrajectoryRecord

TASKS_FORMAT = "skillopt_sleep.tasks.v1"
ROUTING_SKILL_NAME = "cli-routing"
_DEFAULT_TIMEOUT_SECONDS = 1800.0
_OUTCOME_MAP = {"succeeded": "success", "errored": "fail", "rate_limited": "fail"}

# subprocess.run-compatible callable, injectable for tests.
Runner = Callable[..., "subprocess.CompletedProcess[str]"]


@dataclass(frozen=True)
class SkillOptResult:
    """Outcome of an evolution attempt."""

    ok: bool
    adopted: bool
    detail: str
    skill_path: str | None = None
    stdout: str = ""
    n_tasks: int = 0


def cli_routing_skill_target() -> Path:
    """Return the user-skill path SkillOpt should write the evolved routing skill to.

    Nested ``<name>/SKILL.md`` under the user skills dir — the shape
    ``skills/loader.py``'s user-skill loader expects, so an adopted skill
    overrides the flat bundled seed.
    """
    from openharness.skills.loader import get_user_skills_dir

    return get_user_skills_dir() / ROUTING_SKILL_NAME / "SKILL.md"


def _bundled_seed_text() -> str:
    seed = Path(__file__).resolve().parent.parent / "skills" / "bundled" / "content" / "cli-routing.md"
    try:
        return seed.read_text(encoding="utf-8")
    except OSError:
        return f"# {ROUTING_SKILL_NAME}\n\nRoute to the backend with the most remaining quota.\n"


def _ensure_seed_skill(target: Path) -> None:
    """Seed the target skill file from the bundled skill if it doesn't exist yet.

    SkillOpt optimizes an existing skill; on the first run the user-level file
    won't exist, so start it from the bundled seed. May raise ``OSError`` — the
    caller converts that into a failed ``SkillOptResult``.
    """
    if target.exists():
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(_bundled_seed_text(), encoding="utf-8")


def _content_signature(path: Path) -> str | None:
    """Return a content hash of ``path``, or ``None`` if it can't be read."""
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _reference_backend(record: RoutingTrajectoryRecord) -> str | None:
    """Return the backend with the most headroom among fresh readings, or None."""
    fresh = [q for q in record.quotas_at_decision if not q.stale]
    if not fresh:
        return None
    return max(fresh, key=lambda q: q.fraction_remaining).provider


def trajectory_to_tasks_payload(
    records: Iterable[RoutingTrajectoryRecord],
    *,
    target_skill_path: str | Path,
    project: str = "openharness",
) -> dict:
    """Convert trajectory records into a ``skillopt_sleep.tasks.v1`` payload.

    Records with no fresh quota reading are skipped (no reference answer can be
    derived). Identical (intent, reference, outcome) tasks are de-duplicated to
    keep the tasks-file compact — the same routing situation recurring many
    times adds no training signal beyond the first.
    """
    tasks: list[dict] = []
    seen: set[tuple[str, str, str]] = set()
    for record in records:
        reference = _reference_backend(record)
        if reference is None:
            continue
        quota_str = ", ".join(
            f"{q.provider}={q.fraction_remaining:.2f}" + ("(stale)" if q.stale else "")
            for q in record.quotas_at_decision
        )
        outcome = _OUTCOME_MAP.get(record.outcome, "unknown")
        intent = (
            f"Given remaining CLI-subscription quota ({quota_str}), which backend "
            "should serve the next turn? Reply with exactly one backend name."
        )
        key = (intent, reference, outcome)
        if key in seen:
            continue
        seen.add(key)
        tasks.append(
            {
                "id": record.task_id,
                "project": project,
                "intent": intent,
                "context_excerpt": (
                    f"model={record.metadata.get('model', '')}; "
                    f"chosen={record.chosen_provider}; "
                    f"tokens={record.input_tokens + record.output_tokens}"
                ),
                "outcome": outcome,
                "reference_kind": "rule",
                "reference": reference,
                "split": "train",
            }
        )
    return {
        "format": TASKS_FORMAT,
        "project": project,
        "transcript_source": "openharness.routing",
        "n_sessions": 0,
        "target_skill_path": str(target_skill_path),
        # Safe to mark reviewed: these tasks are built purely from quota
        # fractions, provider names, token counts and outcomes — no transcript
        # text or secrets — so SkillOpt's real-backend review gate doesn't apply.
        "reviewed": True,
        "tasks": tasks,
    }


def find_skillopt_engine() -> tuple[list[str], Path | None] | None:
    """Locate the SkillOpt-Sleep engine, mirroring its own ``run-sleep.sh``.

    Returns ``(argv_prefix, cwd)`` or ``None`` when unavailable:
    * ``skillopt-sleep`` on PATH (pip/uv/pipx install) -> ``(["skillopt-sleep"], None)``.
    * ``SKILLOPT_SLEEP_REPO`` pointing at a source checkout -> run it as a module
      with ``SKILLOPT_SLEEP_PYTHON`` (or the current interpreter).
    """
    on_path = shutil.which("skillopt-sleep")
    if on_path:
        return ([on_path], None)
    repo = os.environ.get("SKILLOPT_SLEEP_REPO", "").strip()
    if repo:
        repo_path = Path(repo).expanduser()
        if (repo_path / "skillopt_sleep").is_dir():
            python = os.environ.get("SKILLOPT_SLEEP_PYTHON", "").strip() or sys.executable
            return ([python, "-m", "skillopt_sleep"], repo_path)
    return None


def run_skillopt_evolution(
    records: Sequence[RoutingTrajectoryRecord],
    *,
    backend: str = "mock",
    model: str = "",
    env: dict[str, str] | None = None,
    auto_adopt: bool = True,
    target_skill_path: str | Path | None = None,
    timeout: float = _DEFAULT_TIMEOUT_SECONDS,
    runner: Runner = subprocess.run,
) -> SkillOptResult:
    """Run one SkillOpt-Sleep evolution cycle over ``records``.

    ``backend`` defaults to ``mock`` (no provider calls). ``runner`` is injected
    so tests can stub the subprocess. Never raises for the expected failure
    modes (engine missing, no tasks, non-zero exit, timeout) — returns a
    ``SkillOptResult`` describing what happened.
    """
    target = Path(target_skill_path) if target_skill_path else cli_routing_skill_target()

    engine = find_skillopt_engine()
    if engine is None:
        return SkillOptResult(
            ok=False,
            adopted=False,
            detail=(
                "skillopt-sleep engine not found. Install `skillopt` "
                "(pip/uv) or set SKILLOPT_SLEEP_REPO to a checkout."
            ),
        )

    payload = trajectory_to_tasks_payload(records, target_skill_path=target)
    n_tasks = len(payload["tasks"])
    if n_tasks == 0:
        return SkillOptResult(
            ok=False,
            adopted=False,
            detail="no usable trajectory records to train on (need a fresh quota reading).",
        )

    try:
        _ensure_seed_skill(target)
    except OSError as exc:
        return SkillOptResult(
            ok=False,
            adopted=False,
            detail=f"failed to seed target skill at {target}: {exc}",
            n_tasks=n_tasks,
        )
    # Snapshot the skill's content so "adopted" reflects an actual change, not
    # just a zero exit — `skillopt-sleep run --auto-adopt` can exit 0 while
    # declining to adopt (e.g. the candidate didn't beat baseline, common with
    # the mock backend), leaving the seeded file untouched.
    signature_before = _content_signature(target)

    argv, cwd = engine
    with tempfile.TemporaryDirectory(prefix="oh-skillopt-") as tmp:
        tasks_path = Path(tmp) / "routing_tasks.json"
        tasks_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

        cmd = [
            *argv,
            "run",
            "--tasks-file",
            str(tasks_path),
            "--target-skill-path",
            str(target),
            "--backend",
            backend,
            "--json",
        ]
        if model:
            cmd += ["--model", model]
        if auto_adopt:
            cmd.append("--auto-adopt")

        # Extra env (e.g. SKILLOPT_OPENAI_* for the OpenAI-compatible backend
        # pointed at LM Studio / DeepSeek) is layered over the current process env.
        run_env = {**os.environ, **env} if env else None

        try:
            proc = runner(
                cmd,
                cwd=str(cwd) if cwd else None,
                capture_output=True,
                text=True,
                timeout=timeout,
                env=run_env,
            )
        except subprocess.TimeoutExpired:
            return SkillOptResult(
                ok=False,
                adopted=False,
                detail=f"skillopt-sleep timed out after {timeout:.0f}s.",
                n_tasks=n_tasks,
            )
        except (OSError, ValueError) as exc:
            return SkillOptResult(
                ok=False,
                adopted=False,
                detail=f"failed to launch skillopt-sleep: {exc}",
                n_tasks=n_tasks,
            )

    ok = proc.returncode == 0
    stdout = proc.stdout or ""
    if not ok:
        stderr = (proc.stderr or "").strip()
        return SkillOptResult(
            ok=False,
            adopted=False,
            detail=f"skillopt-sleep exited {proc.returncode}: {stderr[:400]}",
            stdout=stdout,
            n_tasks=n_tasks,
        )

    signature_after = _content_signature(target)
    # Fail closed: only call it adopted when both reads succeeded and differ. A
    # transiently unreadable before-signature must not read as "changed".
    changed = (
        signature_before is not None
        and signature_after is not None
        and signature_after != signature_before
    )
    adopted = bool(auto_adopt and changed)
    if adopted:
        detail = f"evolved cli-routing skill from {n_tasks} task(s); adopted"
    elif auto_adopt:
        detail = f"ran on {n_tasks} task(s); skill unchanged (no improvement adopted)"
    else:
        detail = f"evolved cli-routing skill from {n_tasks} task(s); staged for review (adopt manually)"
    return SkillOptResult(
        ok=True,
        adopted=adopted,
        detail=detail,
        skill_path=str(target) if adopted else None,
        stdout=stdout,
        n_tasks=n_tasks,
    )


# --- opportunistic trigger condition ---------------------------------------


def _marker_path(log: TrajectoryLog) -> Path:
    return log.path.with_suffix(log.path.suffix + ".skillopt-cursor")


def processed_count(log: TrajectoryLog) -> int:
    """Return how many records a prior evolution run consumed, per the marker."""
    marker = _marker_path(log)
    try:
        return int(marker.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return 0


def mark_processed(log: TrajectoryLog, count: int) -> None:
    """Record that ``count`` total records have now been consumed."""
    marker = _marker_path(log)
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(str(int(count)), encoding="utf-8")
    except OSError:
        pass


def should_trigger(log: TrajectoryLog, *, min_new_records: int = 50) -> bool:
    """Return True when enough new trajectory records have accrued to evolve.

    "Online" evolution fires opportunistically once at least ``min_new_records``
    have been logged since the last run — OpenHarness has no scheduler subsystem,
    so this is the intended trigger rather than a background timer.
    """
    total = sum(1 for _ in log.read())
    return (total - processed_count(log)) >= min_new_records
