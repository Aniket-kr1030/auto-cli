"""Append-only trajectory log for routing decisions.

Each completed user turn appends one :class:`RoutingTrajectoryRecord` as a JSON
line under the harness data dir. The SkillOpt trigger (Phase 4) reads these back
as scored rollouts when evolving the routing skill.
"""

from __future__ import annotations

import dataclasses
import json
import time
from pathlib import Path
from typing import Iterator

from openharness.config.paths import get_data_dir
from openharness.routing.types import (
    RemainingQuota,
    RoutingOutcome,
    RoutingTrajectoryRecord,
)

_VALID_OUTCOMES = ("succeeded", "errored", "rate_limited")


def default_trajectory_path() -> Path:
    """Return the default trajectory log path under the harness data dir."""
    return get_data_dir() / "routing" / "trajectories.jsonl"


class TrajectoryLog:
    """Append and read :class:`RoutingTrajectoryRecord` rows as JSONL."""

    def __init__(self, path: str | Path | None = None) -> None:
        self._path = Path(path) if path is not None else default_trajectory_path()

    @property
    def path(self) -> Path:
        return self._path

    def append(self, record: RoutingTrajectoryRecord) -> None:
        """Append one record as a JSON line, creating the log if needed."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(_record_to_json(record), separators=(",", ":"))
        with self._path.open("a", encoding="utf-8") as stream:
            stream.write(line + "\n")

    def read(self) -> Iterator[RoutingTrajectoryRecord]:
        """Yield stored records in append order, skipping unparseable lines.

        A corrupt line (partial write, hand-edit) must not abort consumption of
        an otherwise-valid training log, so malformed rows are skipped rather
        than raised.
        """
        if not self._path.exists():
            return
        with self._path.open("r", encoding="utf-8") as stream:
            for line in stream:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = _record_from_json(json.loads(line))
                except (json.JSONDecodeError, KeyError, TypeError, ValueError):
                    continue
                yield record


def _record_to_json(record: RoutingTrajectoryRecord) -> dict:
    return {
        "task_id": record.task_id,
        "chosen_provider": record.chosen_provider,
        "quotas_at_decision": [dataclasses.asdict(q) for q in record.quotas_at_decision],
        "input_tokens": record.input_tokens,
        "output_tokens": record.output_tokens,
        "outcome": record.outcome,
        "recorded_at": record.recorded_at,
        "metadata": record.metadata,
    }


def _record_from_json(payload: dict) -> RoutingTrajectoryRecord:
    outcome = payload["outcome"]
    if outcome not in _VALID_OUTCOMES:
        raise ValueError(f"unknown outcome: {outcome!r}")
    quotas = tuple(
        RemainingQuota(
            provider=str(q["provider"]),
            fraction_remaining=float(q["fraction_remaining"]),
            sampled_at=float(q["sampled_at"]),
            stale=bool(q.get("stale", False)),
            detail=str(q.get("detail", "")),
        )
        for q in payload["quotas_at_decision"]
    )
    return RoutingTrajectoryRecord(
        task_id=str(payload["task_id"]),
        chosen_provider=str(payload["chosen_provider"]),
        quotas_at_decision=quotas,
        input_tokens=int(payload["input_tokens"]),
        output_tokens=int(payload["output_tokens"]),
        outcome=outcome,
        recorded_at=float(payload["recorded_at"]),
        metadata=dict(payload.get("metadata", {})),
    )


class RoutingTrajectoryRecorder:
    """Turn per-turn engine signals into full trajectory records.

    The engine knows a turn's ``usage`` and ``outcome`` but not the routing
    decision that governed it; this recorder is constructed at the routing call
    site with the ``chosen_provider`` and the ``quotas`` observed there, then
    passed to the engine, which calls :meth:`record_turn` once per turn. That
    keeps the engine ignorant of quota mechanics while still producing complete
    records.
    """

    def __init__(
        self,
        *,
        chosen_provider: str,
        quotas: tuple[RemainingQuota, ...] = (),
        log: TrajectoryLog | None = None,
    ) -> None:
        self._chosen_provider = chosen_provider
        self._quotas = tuple(quotas)
        self._log = log if log is not None else TrajectoryLog()

    def record_turn(
        self,
        *,
        task_id: str,
        input_tokens: int,
        output_tokens: int,
        outcome: RoutingOutcome,
        metadata: dict[str, object] | None = None,
    ) -> None:
        """Write one trajectory record for a completed turn. Never raises."""
        try:
            self._log.append(
                RoutingTrajectoryRecord(
                    task_id=task_id,
                    chosen_provider=self._chosen_provider,
                    quotas_at_decision=self._quotas,
                    input_tokens=int(input_tokens),
                    output_tokens=int(output_tokens),
                    outcome=outcome,
                    recorded_at=time.time(),
                    metadata=dict(metadata or {}),
                )
            )
        except Exception:  # noqa: BLE001 - telemetry must never break a turn
            pass
