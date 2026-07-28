from __future__ import annotations

from pathlib import Path

import openharness.projects.analysis as analysis
from openharness.projects.analysis import (
    build_code_graph,
    count_source_files,
    has_code_graph,
    run_spokes_check,
)


def _write(path: Path, text: str = "x = 1\n") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_count_source_files_ignores_vendored_and_graph_output(tmp_path: Path):
    _write(tmp_path / "a.py")
    _write(tmp_path / "pkg" / "b.py")
    _write(tmp_path / "c.ts")
    # None of these should count.
    _write(tmp_path / "node_modules" / "dep" / "junk.py")
    _write(tmp_path / ".venv" / "lib" / "junk.py")
    _write(tmp_path / "__pycache__" / "junk.py")
    _write(tmp_path / "graphify-out" / "junk.py")
    _write(tmp_path / "README.md")  # not a source suffix

    assert count_source_files(tmp_path) == 3


def test_count_source_files_missing_dir(tmp_path: Path):
    assert count_source_files(tmp_path / "nope") == 0


def test_build_code_graph_skips_empty_project(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(analysis, "graphify_available", lambda: True)
    result = build_code_graph(tmp_path)
    assert not result.ran
    assert result.ok  # skipping is not a failure
    assert "0 source file" in result.detail


def test_build_code_graph_reports_missing_tool(tmp_path: Path, monkeypatch):
    _write(tmp_path / "a.py")
    monkeypatch.setattr(analysis, "graphify_available", lambda: False)
    result = build_code_graph(tmp_path)
    assert not result.ran and not result.ok
    assert "not installed" in result.detail


def test_build_code_graph_runs_and_succeeds(tmp_path: Path, monkeypatch):
    _write(tmp_path / "a.py")
    calls: list = []
    monkeypatch.setattr(analysis, "graphify_available", lambda: True)
    monkeypatch.setattr(analysis, "_run", lambda cmd, cwd: (calls.append((cmd, cwd)), (True, ""))[1])

    result = build_code_graph(tmp_path)
    assert result.ran and result.ok
    assert calls[0][0] == ["graphify", "update", "."]


def test_build_code_graph_surfaces_failure(tmp_path: Path, monkeypatch):
    _write(tmp_path / "a.py")
    monkeypatch.setattr(analysis, "graphify_available", lambda: True)
    monkeypatch.setattr(analysis, "_run", lambda cmd, cwd: (False, "boom"))
    result = build_code_graph(tmp_path)
    assert result.ran and not result.ok and result.detail == "boom"


def test_spokes_skipped_without_config(tmp_path: Path):
    result = run_spokes_check(tmp_path)
    assert not result.ran and result.ok
    assert "no spokes.config.json" in result.detail


def test_spokes_runs_when_configured(tmp_path: Path, monkeypatch):
    (tmp_path / "spokes.config.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(analysis, "spokes_available", lambda: True)
    monkeypatch.setattr(analysis, "_run", lambda cmd, cwd: (True, ""))
    result = run_spokes_check(tmp_path)
    assert result.ran and result.ok
    assert "clean" in result.detail


def test_spokes_violation_is_not_ok(tmp_path: Path, monkeypatch):
    (tmp_path / "spokes.config.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(analysis, "spokes_available", lambda: True)
    monkeypatch.setattr(analysis, "_run", lambda cmd, cwd: (False, "cycle: a -> b -> a"))
    result = run_spokes_check(tmp_path)
    assert result.ran and not result.ok
    assert "cycle" in result.detail


def test_has_code_graph(tmp_path: Path):
    assert not has_code_graph(tmp_path)
    _write(tmp_path / "graphify-out" / "graph.json", "{}")
    assert has_code_graph(tmp_path)


def test_ensure_spokes_config_scaffolds_multi_module(tmp_path: Path, monkeypatch):
    for name in ("a.py", "b.py", "c.py"):
        _write(tmp_path / name)
    monkeypatch.setattr(analysis, "spokes_available", lambda: True)
    result = analysis.ensure_spokes_config(tmp_path)
    assert result.ran and result.ok
    cfg = tmp_path / analysis.SPOKES_CONFIG
    assert cfg.is_file()
    import json

    data = json.loads(cfg.read_text())
    assert data["strictCycles"] is True
    assert data["roles"] == []  # no guessed hub/spoke roles


def test_ensure_spokes_config_skips_small_project(tmp_path: Path, monkeypatch):
    _write(tmp_path / "a.py")
    monkeypatch.setattr(analysis, "spokes_available", lambda: True)
    result = analysis.ensure_spokes_config(tmp_path)
    assert not result.ran and result.ok
    assert not (tmp_path / analysis.SPOKES_CONFIG).exists()


def test_ensure_spokes_config_never_overwrites(tmp_path: Path, monkeypatch):
    for name in ("a.py", "b.py", "c.py"):
        _write(tmp_path / name)
    cfg = tmp_path / analysis.SPOKES_CONFIG
    cfg.write_text('{"mine": true}', encoding="utf-8")
    monkeypatch.setattr(analysis, "spokes_available", lambda: True)
    result = analysis.ensure_spokes_config(tmp_path)
    assert not result.ran
    assert cfg.read_text() == '{"mine": true}'


def test_snapshot_ignores_manifest_and_tool_output(tmp_path: Path):
    _write(tmp_path / "app.py")
    _write(tmp_path / ".oh-project.json", "{}")
    _write(tmp_path / "graphify-out" / "graph.json", "{}")
    _write(tmp_path / "node_modules" / "x" / "y.js")

    snap = analysis.snapshot_project(tmp_path)
    assert set(snap) == {"app.py"}


def test_classify_empty_build():
    assert analysis.classify_build_outcome({}, {}) == "empty"


def test_classify_unchanged_build():
    state = {"a.py": (10, 123)}
    assert analysis.classify_build_outcome(state, dict(state)) == "unchanged"


def test_classify_detects_new_and_modified_files():
    before = {"a.py": (10, 123)}
    assert analysis.classify_build_outcome(before, {"a.py": (10, 123), "b.py": (5, 9)}) == "succeeded"
    assert analysis.classify_build_outcome(before, {"a.py": (11, 456)}) == "succeeded"
    assert analysis.classify_build_outcome(before, {"c.py": (1, 1)}) == "succeeded"


_REPORT_SAMPLE = """# Graph Report - demo

## Summary
- 232 nodes · 311 edges · 17 communities

## God Nodes (most connected - your core abstractions)
1. `XPoliticalAgent` - 30 edges
2. `Storage` - 28 edges
3. `Service` - 26 edges

## Community Hubs
- something else
"""


def test_digest_extracts_scale_and_core_abstractions(tmp_path: Path):
    _write(tmp_path / "graphify-out" / "GRAPH_REPORT.md", _REPORT_SAMPLE)
    digest = analysis.code_graph_digest(tmp_path)
    assert "232 nodes" in digest
    assert "core abstractions: XPoliticalAgent, Storage, Service" in digest
    # Stops at the next section rather than swallowing the rest of the report.
    assert "something else" not in digest


def test_digest_is_small(tmp_path: Path):
    _write(tmp_path / "graphify-out" / "GRAPH_REPORT.md", _REPORT_SAMPLE + "x" * 50_000)
    assert len(analysis.code_graph_digest(tmp_path)) < 400


def test_digest_caps_node_count(tmp_path: Path):
    nodes = "\n".join(f"{i}. `Node{i}` - {i} edges" for i in range(1, 30))
    _write(tmp_path / "graphify-out" / "GRAPH_REPORT.md", f"## God Nodes\n{nodes}\n")
    digest = analysis.code_graph_digest(tmp_path, max_nodes=3)
    assert digest.count("Node") == 3


def test_digest_absent_graph_is_empty(tmp_path: Path):
    assert analysis.code_graph_digest(tmp_path) == ""


def test_code_graph_gated_off_for_small_projects(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(analysis, "graphify_available", lambda: True)
    _write(tmp_path / "small.py", "x = 1\n")
    assert analysis.source_size_bytes(tmp_path) < analysis._CODE_GRAPH_MIN_SOURCE_BYTES
    assert not analysis.code_graph_worth_offering(tmp_path)


def test_code_graph_offered_for_large_projects(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(analysis, "graphify_available", lambda: True)
    _write(tmp_path / "big.py", "# padding\n" * 12_000)
    assert analysis.code_graph_worth_offering(tmp_path)


def test_code_graph_not_offered_without_graphify(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(analysis, "graphify_available", lambda: False)
    _write(tmp_path / "big.py", "# padding\n" * 12_000)
    assert not analysis.code_graph_worth_offering(tmp_path)


def test_source_size_ignores_vendored(tmp_path: Path):
    _write(tmp_path / "a.py", "x" * 100)
    _write(tmp_path / "node_modules" / "junk.py", "y" * 10_000)
    _write(tmp_path / ".venv" / "junk.py", "z" * 10_000)
    assert analysis.source_size_bytes(tmp_path) == 100


def test_inventory_lists_working_files(tmp_path: Path):
    _write(tmp_path / "app.py")
    _write(tmp_path / "pkg" / "core.py")
    _write(tmp_path / "README.md", "# hi\n")
    inv = analysis.project_file_inventory(tmp_path)
    assert "app.py" in inv and "pkg/core.py" in inv and "README.md" in inv


def test_inventory_excludes_generated_noise(tmp_path: Path):
    """Session logs/binaries/tool output are what made globbing expensive."""
    _write(tmp_path / "app.py")
    _write(tmp_path / "projects" / "sessions" / "s1.jsonl", "{}\n")
    _write(tmp_path / "agent.log", "noise\n")
    _write(tmp_path / "data.db", "x")
    _write(tmp_path / "shot.png", "x")
    _write(tmp_path / ".skillopt-sleep" / "staging" / "report.md", "x")
    _write(tmp_path / "graphify-out" / "graph.json", "{}")
    _write(tmp_path / "venv" / "lib" / "dep.py", "x")

    inv = analysis.project_file_inventory(tmp_path)
    assert "app.py" in inv
    for noise in ("s1.jsonl", "agent.log", "data.db", "shot.png", "report.md", "dep.py"):
        assert noise not in inv


def test_inventory_caps_and_reports_remainder(tmp_path: Path):
    for i in range(50):
        _write(tmp_path / f"m{i:03d}.py")
    inv = analysis.project_file_inventory(tmp_path, max_files=10)
    assert inv.count(".py") == 10
    assert "and 40 more" in inv


def test_inventory_missing_dir_is_empty(tmp_path: Path):
    assert analysis.project_file_inventory(tmp_path / "nope") == ""
