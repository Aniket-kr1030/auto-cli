from __future__ import annotations

from pathlib import Path

import pytest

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


def test_append_system_prompt_reaches_the_runtime(monkeypatch, tmp_path: Path):
    """Regression: build_runtime silently dropped append_system_prompt."""
    import asyncio

    from openharness.ui import runtime as rt

    captured: dict = {}

    def fake_load_settings():
        from openharness.config.settings import Settings

        return Settings(api_key="k", system_prompt="BASE")

    monkeypatch.setattr(rt, "load_settings", fake_load_settings)

    # Stop after the settings are resolved — that is all this regression covers.
    class _Stop(Exception):
        pass

    def fake_load_plugins(settings, cwd, extra_roots=None):
        captured["system_prompt"] = settings.system_prompt
        raise _Stop

    monkeypatch.setattr(rt, "load_plugins", fake_load_plugins)

    with pytest.raises(_Stop):
        asyncio.run(
            rt.build_runtime(cwd=str(tmp_path), append_system_prompt="EXTRA GUIDANCE")
        )

    assert captured["system_prompt"] == "BASE\n\nEXTRA GUIDANCE"


def test_project_open_requires_existing_project(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("OPENHARNESS_PROJECTS_DIR", str(tmp_path / "root"))
    result = CliRunner().invoke(app, ["project", "open", "ghost"])
    assert result.exit_code == 1
    assert "No project" in result.output


def test_project_open_starts_session_in_project_dir(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("OPENHARNESS_PROJECTS_DIR", str(tmp_path / "root"))
    store = ProjectStore(tmp_path / "root")
    project = store.create("live")

    seen: dict = {}

    async def fake_repl(**kwargs):
        seen.update(kwargs)

    monkeypatch.setattr("openharness.ui.app.run_repl", fake_repl)

    result = CliRunner().invoke(app, ["project", "open", "live", "hello there"])

    assert result.exit_code == 0, result.output
    assert seen["cwd"] == str(project)
    assert seen["prompt"] == "hello there"
    assert "dedicated project directory" in seen["append_system_prompt"]


def test_guidance_omits_graph_section_when_no_graph(tmp_path: Path):
    import openharness.cli as c

    project = tmp_path / "bare"
    project.mkdir()
    assert "Code map of this project" not in c._project_guidance_for(project)


def _project_with_graph(tmp_path: Path, source_bytes: int) -> Path:
    project = tmp_path / "proj"
    (project / "graphify-out").mkdir(parents=True)
    (project / "graphify-out" / "GRAPH_REPORT.md").write_text(
        "## Summary\n- 232 nodes · 311 edges · 17 communities\n"
        "## God Nodes\n1. `Storage` - 28 edges\n" + ("filler " * 5000),
        encoding="utf-8",
    )
    (project / "app.py").write_text("# pad\n" * (source_bytes // 6), encoding="utf-8")
    return project


def test_guidance_digest_names_abstractions_without_pasting_the_report(tmp_path: Path):
    """Cheap signal: scale and names, never the whole map."""
    import openharness.cli as c

    project = _project_with_graph(tmp_path, 1_000)
    guidance = c._project_guidance_for(project)

    assert "Storage" in guidance      # names the abstraction
    assert "232 nodes" in guidance    # states the scale
    assert "filler" not in guidance   # does NOT paste the report
    assert len(guidance) < 2500       # stays cheap


def test_guidance_advertises_tool_only_when_it_is_registered(tmp_path: Path, monkeypatch):
    """The tool's schema is billed per request, so it is gated on project size —
    and the prompt must not advertise a tool the agent was not given."""
    import openharness.cli as c
    import openharness.projects.analysis as analysis

    monkeypatch.setattr(analysis, "graphify_available", lambda: True)

    small = c._project_guidance_for(_project_with_graph(tmp_path / "s", 1_000))
    assert "code_graph" not in small

    big = c._project_guidance_for(_project_with_graph(tmp_path / "b", 80_000))
    assert "code_graph" in big


def test_guidance_seeds_the_file_inventory(tmp_path: Path):
    """Seeded once at session start so the agent need not glob for it."""
    import openharness.cli as c

    project = tmp_path / "proj"
    (project / "pkg").mkdir(parents=True)
    (project / "pkg" / "core.py").write_text("x = 1\n", encoding="utf-8")
    (project / "README.md").write_text("# hi\n", encoding="utf-8")
    (project / "session.jsonl").write_text("{}\n", encoding="utf-8")  # noise

    guidance = c._project_guidance_for(project)

    assert "pkg/core.py" in guidance
    assert "README.md" in guidance
    assert "session.jsonl" not in guidance
    assert "do not need to list or search" in guidance
