"""Manage agent-built project workspaces and their artifacts.

An agentic build should land in a real, reusable project directory — not the
backend CLI's scratch dir, and not wherever the shell happened to be. This store
resolves a projects root, creates/opens a per-project directory that the agent
runs *inside* (so every generated file is an artifact of that project), and keeps
a small `.oh-project.json` manifest recording the build history so the same
project can be updated later.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from pathlib import Path

from openharness.utils.fs import atomic_write_text

MANIFEST_NAME = ".oh-project.json"
_ENV_ROOT = "OPENHARNESS_PROJECTS_DIR"
_DEFAULT_ROOT = "~/openharness-projects"


def default_projects_root() -> Path:
    """Return the projects root: ``$OPENHARNESS_PROJECTS_DIR`` or ``~/openharness-projects``."""
    raw = os.environ.get(_ENV_ROOT, "").strip() or _DEFAULT_ROOT
    return Path(raw).expanduser()


def slugify_project_name(name: str) -> str:
    """Turn a display name into a safe directory name."""
    cleaned = "".join(ch.lower() if ch.isalnum() else "-" for ch in name.strip())
    while "--" in cleaned:
        cleaned = cleaned.replace("--", "-")
    return cleaned.strip("-") or "project"


@dataclass(frozen=True)
class ProjectInfo:
    """A project's directory plus manifest summary."""

    name: str
    path: Path
    created_at: float
    updated_at: float
    build_count: int


class ProjectExistsError(Exception):
    """Raised when creating a project whose directory already has contents."""


class ProjectNotFoundError(Exception):
    """Raised when an update/lookup targets a project that doesn't exist."""


class ProjectStore:
    """Create, open, and track agent-built project workspaces."""

    def __init__(self, root: Path | str | None = None) -> None:
        base = Path(root).expanduser() if root is not None else default_projects_root()
        # Resolve so a relative $OPENHARNESS_PROJECTS_DIR isn't silently
        # cwd-dependent across invocations.
        self._root = base.resolve()

    @property
    def root(self) -> Path:
        return self._root

    def project_dir(self, name: str) -> Path:
        return self._root / slugify_project_name(name)

    def resolve(self, name_or_path: str) -> Path:
        """Resolve a project by explicit path or by name under the root.

        A value is an explicit path only when it is absolute or begins with a
        path marker (``./``, ``../``, ``.``, ``~``). Everything else is a display
        *name* and is slugified under the root — so a name that happens to
        contain a separator resolves the same way :meth:`create` stored it,
        rather than diverging to an unrelated location.
        """
        candidate = Path(name_or_path).expanduser()
        if candidate.is_absolute() or name_or_path.startswith((".", "~")):
            return candidate.resolve()
        return self.project_dir(name_or_path)

    def create(self, name: str, *, dir: Path | str | None = None) -> Path:
        """Create and return a fresh project directory.

        Refuses to reuse a directory that already contains files (use
        :meth:`open_for_update` instead), so a build never silently overwrites an
        unrelated project.
        """
        target = Path(dir).expanduser().resolve() if dir else self.project_dir(name)
        if target.exists() and any(target.iterdir()):
            raise ProjectExistsError(
                f"{target} already exists and is not empty. Use `oh project update` instead."
            )
        target.mkdir(parents=True, exist_ok=True)
        now = time.time()
        self._write_manifest(
            target,
            {
                "name": name,
                "created_at": now,
                "updated_at": now,
                "builds": [],
            },
        )
        return target

    def adopt(self, name_or_path: str, *, name: str | None = None) -> Path:
        """Track an existing directory as an oh project.

        For work that predates the project system, or was built by running the
        agent directly in a directory: writes the manifest so the directory
        becomes a first-class project (`list`/`update`/build history). The
        directory's contents are left untouched, and an existing project is
        never re-initialised.
        """
        target = self.resolve(name_or_path)
        if not target.is_dir():
            raise ProjectNotFoundError(f"No directory at {target}.")
        if (target / MANIFEST_NAME).exists():
            raise ProjectExistsError(f"{target} is already an oh project.")
        now = time.time()
        self._write_manifest(
            target,
            {
                "name": name or target.name,
                "created_at": now,
                "updated_at": now,
                "adopted": True,
                "builds": [],
            },
        )
        return target

    def open_for_update(self, name_or_path: str) -> Path:
        """Return an existing project directory, or raise if it isn't one.

        Requires a ``.oh-project.json`` manifest, so `oh project update` can't be
        pointed at an arbitrary existing directory and run the agent inside it.
        """
        target = self.resolve(name_or_path)
        if not target.exists():
            raise ProjectNotFoundError(f"No project at {target}.")
        if not (target / MANIFEST_NAME).exists():
            raise ProjectNotFoundError(
                f"{target} is not an oh project (no {MANIFEST_NAME}). "
                "Use `oh project new` to create one."
            )
        return target

    def record_build(
        self,
        project_dir: Path,
        *,
        action: str,
        prompt: str,
        model: str | None = None,
        provider: str | None = None,
        status: str = "succeeded",
    ) -> None:
        """Append a build record to the project's manifest. Never raises."""
        try:
            manifest = self.read_manifest(project_dir)
            if not isinstance(manifest, dict):
                manifest = {"name": Path(project_dir).name, "created_at": time.time()}
            # Tolerate a manifest whose `builds` was hand-edited to a non-list.
            builds = manifest.get("builds")
            if not isinstance(builds, list):
                builds = []
            builds.append(
                {
                    "at": time.time(),
                    "action": action,
                    "prompt": prompt,
                    "model": model or "",
                    "provider": provider or "",
                    "status": status,
                }
            )
            manifest["builds"] = builds
            manifest["updated_at"] = time.time()
            self._write_manifest(project_dir, manifest)
        except (OSError, TypeError, ValueError):
            pass

    def read_manifest(self, project_dir: Path) -> dict | None:
        path = Path(project_dir) / MANIFEST_NAME
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None

    def list_projects(self) -> list[ProjectInfo]:
        """Return known projects (directories under the root with a manifest)."""
        if not self._root.exists():
            return []
        infos: list[ProjectInfo] = []
        for child in sorted(self._root.iterdir()):
            if not child.is_dir():
                continue
            manifest = self.read_manifest(child)
            if manifest is None:
                continue
            infos.append(
                ProjectInfo(
                    name=str(manifest.get("name", child.name)),
                    path=child,
                    created_at=float(manifest.get("created_at", 0.0) or 0.0),
                    updated_at=float(manifest.get("updated_at", 0.0) or 0.0),
                    build_count=len(manifest.get("builds", []) or []),
                )
            )
        return sorted(infos, key=lambda i: i.updated_at, reverse=True)

    def _write_manifest(self, project_dir: Path, manifest: dict) -> None:
        # Atomic write so a crash or concurrent run can't corrupt the manifest.
        path = Path(project_dir) / MANIFEST_NAME
        atomic_write_text(path, json.dumps(manifest, indent=2) + "\n")
