from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from openharness.cli import app
from openharness.projects.manager import ProjectStore


def _stub_build(monkeypatch, recorder: list, *, fail: bool = False) -> None:
    """Replace the real headless agent run with a recorder that writes a marker file."""

    def fake_run(project_dir, prompt, *, model):
        recorder.append({"dir": Path(project_dir), "prompt": prompt, "model": model})
        (Path(project_dir) / "OUTPUT.txt").write_text(f"built: {prompt}\n", encoding="utf-8")
        if fail:
            raise RuntimeError("backend down")

    monkeypatch.setattr("openharness.cli._run_project_build", fake_run)
    # Avoid loading real settings in the CLI test.
    monkeypatch.setattr(
        "openharness.cli._project_provider_model",
        lambda model: ("antigravity-subscription", model or "gemini-2.5-pro"),
    )


def test_project_new_creates_dir_and_records(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("OPENHARNESS_PROJECTS_DIR", str(tmp_path / "root"))
    calls: list = []
    _stub_build(monkeypatch, calls)

    result = CliRunner().invoke(app, ["project", "new", "Neon Snake", "build a snake game"])

    assert result.exit_code == 0, result.output
    project_dir = tmp_path / "root" / "neon-snake"
    # Build ran inside the project dir, and its artifacts live there.
    assert calls[0]["dir"] == project_dir
    assert (project_dir / "OUTPUT.txt").read_text().strip() == "built: build a snake game"
    # Manifest recorded the build.
    manifest = ProjectStore(tmp_path / "root").read_manifest(project_dir)
    assert manifest["builds"][0]["action"] == "new"
    assert manifest["builds"][0]["provider"] == "antigravity-subscription"


def test_project_new_refuses_existing(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("OPENHARNESS_PROJECTS_DIR", str(tmp_path / "root"))
    _stub_build(monkeypatch, [])
    store = ProjectStore(tmp_path / "root")
    project = store.create("game")
    (project / "index.html").write_text("x")

    result = CliRunner().invoke(app, ["project", "new", "game", "rebuild"])
    assert result.exit_code == 1
    assert "already exists" in result.output


def test_project_update_requires_existing(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("OPENHARNESS_PROJECTS_DIR", str(tmp_path / "root"))
    _stub_build(monkeypatch, [])

    result = CliRunner().invoke(app, ["project", "update", "ghost", "change it"])
    assert result.exit_code == 1
    assert "No project" in result.output


def test_project_update_runs_in_existing_dir(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("OPENHARNESS_PROJECTS_DIR", str(tmp_path / "root"))
    calls: list = []
    _stub_build(monkeypatch, calls)
    store = ProjectStore(tmp_path / "root")
    project = store.create("game")

    result = CliRunner().invoke(app, ["project", "update", "game", "add a scoreboard"])

    assert result.exit_code == 0, result.output
    assert calls[0]["dir"] == project
    manifest = store.read_manifest(project)
    assert manifest["builds"][-1]["action"] == "update"


def test_project_update_refuses_non_project_dir(monkeypatch, tmp_path: Path):
    # `oh project update ./some/existing/dir` must not run the agent inside a
    # directory that isn't an oh project (no manifest).
    monkeypatch.setenv("OPENHARNESS_PROJECTS_DIR", str(tmp_path / "root"))
    calls: list = []
    _stub_build(monkeypatch, calls)
    unrelated = tmp_path / "not-a-project"
    unrelated.mkdir()
    (unrelated / "important.txt").write_text("keep me")

    result = CliRunner().invoke(app, ["project", "update", str(unrelated), "mess with it"])

    assert result.exit_code == 1
    assert "not an oh project" in result.output or "No project" in result.output
    assert calls == []  # build never ran


def test_failed_build_is_recorded_with_status(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("OPENHARNESS_PROJECTS_DIR", str(tmp_path / "root"))
    _stub_build(monkeypatch, [], fail=True)

    result = CliRunner().invoke(app, ["project", "new", "game", "build it"])

    # The hard failure propagates, but the attempt is durably recorded.
    assert result.exit_code != 0
    manifest = ProjectStore(tmp_path / "root").read_manifest(tmp_path / "root" / "game")
    assert manifest["builds"][-1]["status"] == "failed"


def test_project_list(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("OPENHARNESS_PROJECTS_DIR", str(tmp_path / "root"))
    store = ProjectStore(tmp_path / "root")
    store.create("alpha")
    store.create("beta")

    result = CliRunner().invoke(app, ["project", "list"])
    assert result.exit_code == 0
    assert "alpha" in result.output
    assert "beta" in result.output


def test_build_that_writes_nothing_is_recorded_empty(monkeypatch, tmp_path: Path):
    """An agent that exits cleanly without writing must not be a false success."""
    monkeypatch.setenv("OPENHARNESS_PROJECTS_DIR", str(tmp_path / "root"))
    monkeypatch.setattr("openharness.cli._run_project_build", lambda d, p, *, model: None)
    monkeypatch.setattr(
        "openharness.cli._project_provider_model",
        lambda model: ("antigravity-subscription", model or "gemini-3-flash"),
    )

    result = CliRunner().invoke(app, ["project", "new", "ghost-town", "build something"])

    assert result.exit_code == 1
    assert "produced no files" in result.output
    manifest = ProjectStore(tmp_path / "root").read_manifest(tmp_path / "root" / "ghost-town")
    assert manifest["builds"][-1]["status"] == "empty"


def test_update_that_changes_nothing_is_recorded_unchanged(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("OPENHARNESS_PROJECTS_DIR", str(tmp_path / "root"))
    store = ProjectStore(tmp_path / "root")
    project = store.create("static")
    (project / "index.html").write_text("<html>", encoding="utf-8")

    monkeypatch.setattr("openharness.cli._run_project_build", lambda d, p, *, model: None)
    monkeypatch.setattr(
        "openharness.cli._project_provider_model",
        lambda model: ("antigravity-subscription", model or "gemini-3-flash"),
    )

    result = CliRunner().invoke(app, ["project", "update", "static", "tweak it"])

    assert result.exit_code == 0  # not a hard failure — the agent may decide no change is needed
    assert "unchanged" in result.output
    assert store.read_manifest(project)["builds"][-1]["status"] == "unchanged"
