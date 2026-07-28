from __future__ import annotations

from pathlib import Path

import pytest

import openharness.tools.code_graph_tool as cgt
from openharness.tools.base import ToolExecutionContext
from openharness.tools.code_graph_tool import CodeGraphInput, CodeGraphTool


@pytest.fixture
def tool() -> CodeGraphTool:
    return CodeGraphTool()


def _ctx(path: Path) -> ToolExecutionContext:
    return ToolExecutionContext(cwd=path)


def _write_report(root: Path, text: str = "# Graph Report\n\nGod Nodes: Storage\n") -> None:
    out = root / "graphify-out"
    out.mkdir(parents=True, exist_ok=True)
    (out / "GRAPH_REPORT.md").write_text(text, encoding="utf-8")


def _write_graph(root: Path) -> None:
    """A minimal networkx node-link graph, as graphify emits."""
    import json as _json

    out = root / "graphify-out"
    out.mkdir(parents=True, exist_ok=True)
    graph = {
        "nodes": [
            {"id": "storage", "label": "Storage", "source_file": "app/storage.py"},
            {"id": "service", "label": "Service", "source_file": "app/service.py"},
            {"id": "cli", "label": "Cli", "source_file": "app/cli.py"},
        ],
        "links": [
            {"source": "service", "target": "storage"},
            {"source": "cli", "target": "service"},
            {"source": "cli", "target": "storage"},
        ],
    }
    (out / "graph.json").write_text(_json.dumps(graph), encoding="utf-8")


@pytest.mark.asyncio
async def test_reports_clearly_when_graphify_missing(tool, tmp_path, monkeypatch):
    monkeypatch.setattr(cgt.shutil, "which", lambda _n: None)
    result = await tool.execute(CodeGraphInput(operation="overview"), _ctx(tmp_path))
    assert result.is_error
    assert "not installed" in result.output
    assert "uv tool install graphifyy" in result.output


@pytest.mark.asyncio
async def test_overview_returns_existing_report_without_rebuilding(tool, tmp_path, monkeypatch):
    _write_report(tmp_path)
    monkeypatch.setattr(cgt.shutil, "which", lambda _n: "/usr/local/bin/graphify")

    ran: list = []

    async def fake_run(cmd, cwd):
        ran.append(cmd)
        return True, ""

    monkeypatch.setattr(cgt, "_run", fake_run)

    result = await tool.execute(CodeGraphInput(operation="overview"), _ctx(tmp_path))
    assert not result.is_error
    assert "God Nodes: Storage" in result.output
    assert ran == []  # report already present -> no rebuild


@pytest.mark.asyncio
async def test_overview_builds_graph_when_absent(tool, tmp_path, monkeypatch):
    monkeypatch.setattr(cgt.shutil, "which", lambda _n: "/usr/local/bin/graphify")

    async def fake_run(cmd, cwd):
        _write_report(tmp_path, "# Built now\n")
        return True, "built"

    monkeypatch.setattr(cgt, "_run", fake_run)

    result = await tool.execute(CodeGraphInput(operation="overview"), _ctx(tmp_path))
    assert not result.is_error
    assert "Built now" in result.output


@pytest.mark.asyncio
async def test_explain_requires_a_name(tool, tmp_path, monkeypatch):
    monkeypatch.setattr(cgt.shutil, "which", lambda _n: "/usr/local/bin/graphify")
    result = await tool.execute(CodeGraphInput(operation="explain"), _ctx(tmp_path))
    assert result.is_error
    assert "`name` is required" in result.output


@pytest.mark.asyncio
async def test_explain_invokes_graphify(tool, tmp_path, monkeypatch):
    monkeypatch.setattr(cgt.shutil, "which", lambda _n: "/usr/local/bin/graphify")
    seen: list = []

    async def fake_run(cmd, cwd):
        seen.append(cmd)
        return True, "Node: Storage\n  Degree: 28"

    monkeypatch.setattr(cgt, "_run", fake_run)

    result = await tool.execute(CodeGraphInput(operation="explain", name="Storage"), _ctx(tmp_path))
    assert not result.is_error
    assert seen == [["graphify", "explain", "Storage"]]
    assert "Degree: 28" in result.output


@pytest.mark.asyncio
async def test_path_requires_both_endpoints(tool, tmp_path, monkeypatch):
    monkeypatch.setattr(cgt.shutil, "which", lambda _n: "/usr/local/bin/graphify")
    result = await tool.execute(CodeGraphInput(operation="path", name="A"), _ctx(tmp_path))
    assert result.is_error
    assert "`name` and `target`" in result.output


@pytest.mark.asyncio
async def test_path_invokes_graphify(tool, tmp_path, monkeypatch):
    monkeypatch.setattr(cgt.shutil, "which", lambda _n: "/usr/local/bin/graphify")
    seen: list = []

    async def fake_run(cmd, cwd):
        seen.append(cmd)
        return True, "A -> B"

    monkeypatch.setattr(cgt, "_run", fake_run)
    result = await tool.execute(
        CodeGraphInput(operation="path", name="A", target="B"), _ctx(tmp_path)
    )
    assert seen == [["graphify", "path", "A", "B"]]
    assert "A -> B" in result.output


def test_read_only_except_refresh(tool):
    assert tool.is_read_only(CodeGraphInput(operation="overview"))
    assert tool.is_read_only(CodeGraphInput(operation="explain", name="X"))
    assert not tool.is_read_only(CodeGraphInput(operation="refresh"))


@pytest.mark.asyncio
async def test_large_output_is_truncated(tool, tmp_path, monkeypatch):
    _write_report(tmp_path, "y" * 60_000)
    monkeypatch.setattr(cgt.shutil, "which", lambda _n: "/usr/local/bin/graphify")
    result = await tool.execute(CodeGraphInput(operation="overview"), _ctx(tmp_path))
    assert len(result.output) < 21_000
    assert "truncated" in result.output


def test_registration_is_opt_out():
    from openharness.tools import create_compact_tool_registry, create_default_tool_registry

    for factory in (create_default_tool_registry, create_compact_tool_registry):
        assert "code_graph" in [t.name for t in factory().list_tools()]
        assert "code_graph" not in [
            t.name for t in factory(include_code_graph=False).list_tools()
        ]


def test_schema_stays_cheap():
    """The schema is billed on every request, so guard against it creeping back up."""
    import json

    schema = CodeGraphTool().to_api_schema()
    # ~152 tokens measured; chars/4 is a safe proxy for a regression guard.
    assert len(json.dumps(schema)) < 900
    assert "title" not in json.dumps(schema)  # pydantic noise stays out


@pytest.mark.asyncio
async def test_overview_is_compact_and_lists_files(tool, tmp_path, monkeypatch):
    """The default overview must stay small: it is re-sent on every later turn."""
    _write_graph(tmp_path)
    _write_report(tmp_path, "# Graph Report\n" + ("verbose human prose\n" * 500))
    monkeypatch.setattr(cgt.shutil, "which", lambda _n: "/usr/local/bin/graphify")

    result = await tool.execute(CodeGraphInput(operation="overview"), _ctx(tmp_path))

    assert not result.is_error
    assert "3 files" in result.output
    # The file inventory is included, so the agent need not glob for it.
    assert "app/storage.py" in result.output and "app/cli.py" in result.output
    # Core abstractions are ranked by connectivity.
    assert "Storage" in result.output
    # The human-facing prose from the report is NOT included.
    assert "verbose human prose" not in result.output
    assert len(result.output) < 1500


@pytest.mark.asyncio
async def test_full_returns_the_whole_report(tool, tmp_path, monkeypatch):
    _write_graph(tmp_path)
    _write_report(tmp_path, "# Graph Report\nverbose human prose\n")
    monkeypatch.setattr(cgt.shutil, "which", lambda _n: "/usr/local/bin/graphify")

    result = await tool.execute(CodeGraphInput(operation="full"), _ctx(tmp_path))
    assert "verbose human prose" in result.output


@pytest.mark.asyncio
async def test_overview_falls_back_to_report_without_graph_json(tool, tmp_path, monkeypatch):
    _write_report(tmp_path, "# Graph Report\nfallback content\n")
    monkeypatch.setattr(cgt.shutil, "which", lambda _n: "/usr/local/bin/graphify")

    result = await tool.execute(CodeGraphInput(operation="overview"), _ctx(tmp_path))
    assert "fallback content" in result.output
