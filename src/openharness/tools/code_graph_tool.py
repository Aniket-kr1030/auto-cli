"""Query a project's code knowledge-graph.

Backed by `graphify`, which extracts a deterministic AST graph of the codebase
(functions, classes, calls, imports, inheritance) with no model calls and no
network. Exposing it as a tool — rather than describing it in the system prompt
— is deliberate: an agent told to "consult the graph" reliably ignores the
instruction, but it will reach for a tool that answers the question it actually
has ("what is in this codebase, and what connects to what?").

Cheaper than reading source: the whole structure of a large project arrives in
one call, where reading files to infer the same shape costs many calls and far
more context.
"""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from openharness.tools.base import BaseTool, ToolExecutionContext, ToolResult

_GRAPH_DIR = "graphify-out"
_REPORT = "GRAPH_REPORT.md"
_TIMEOUT = 120.0
_MAX_OUTPUT = 20_000


class CodeGraphInput(BaseModel):
    """Arguments for the code_graph tool."""

    operation: Literal["overview", "explain", "path", "refresh"] = "overview"
    name: str = ""
    target: str = ""
    root: str | None = None


# Hand-written rather than derived from the model: pydantic emits per-field
# `title`/`description` keys and an `anyOf` for the optional root, which measured
# 241 tokens — charged on every request. This says the same thing in a fraction
# of that, and the operations are already documented in `description` above.
_INPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "operation": {"type": "string", "enum": ["overview", "explain", "path", "refresh"]},
        "name": {"type": "string", "description": "node for explain, or start node for path"},
        "target": {"type": "string", "description": "end node for path"},
    },
}


class CodeGraphTool(BaseTool):
    """Query the deterministic code knowledge-graph of a project."""

    name = "code_graph"
    description = (
        "Map this codebase without reading it: AST-derived structure (calls, imports, "
        "inheritance). Prefer over reading files to find your way around.\n"
        "overview: core abstractions and layout | explain(name): what connects to X | "
        "path(name,target): how two things relate | refresh: after you edit code."
    )
    input_model = CodeGraphInput

    def to_api_schema(self) -> dict:
        return {"name": self.name, "description": self.description, "input_schema": _INPUT_SCHEMA}

    def is_read_only(self, arguments: CodeGraphInput) -> bool:
        return arguments.operation != "refresh"

    async def execute(self, arguments: CodeGraphInput, context: ToolExecutionContext) -> ToolResult:
        root = Path(arguments.root).expanduser() if arguments.root else context.cwd
        root = root if root.is_absolute() else (context.cwd / root)

        if shutil.which("graphify") is None:
            return ToolResult(
                output=(
                    "code_graph is unavailable: `graphify` is not installed.\n"
                    "Install it with `uv tool install graphifyy`, or fall back to reading files."
                ),
                is_error=True,
            )

        op = arguments.operation
        if op == "overview":
            return await self._overview(root)
        if op == "refresh":
            ok, out = await _run(["graphify", "update", "."], root)
            return ToolResult(output=out or ("graph refreshed" if ok else "refresh failed"), is_error=not ok)
        if op == "explain":
            if not arguments.name:
                return ToolResult(output="`name` is required for operation='explain'.", is_error=True)
            return await self._graphify(root, ["graphify", "explain", arguments.name])
        # path
        if not arguments.name or not arguments.target:
            return ToolResult(output="`name` and `target` are required for operation='path'.", is_error=True)
        return await self._graphify(root, ["graphify", "path", arguments.name, arguments.target])

    async def _overview(self, root: Path) -> ToolResult:
        """Return the graph report, building the graph first if it is missing."""
        report = root / _GRAPH_DIR / _REPORT
        if not report.is_file():
            ok, detail = await _run(["graphify", "update", "."], root)
            if not ok and not report.is_file():
                return ToolResult(output=f"could not build the code graph: {detail}", is_error=True)
        try:
            text = report.read_text(encoding="utf-8").strip()
        except OSError as exc:
            return ToolResult(output=f"could not read the graph report: {exc}", is_error=True)
        return ToolResult(output=_truncate(text))

    async def _graphify(self, root: Path, cmd: list[str]) -> ToolResult:
        ok, out = await _run(cmd, root)
        if not out:
            out = "(no result)" if ok else "command produced no output"
        return ToolResult(output=_truncate(out), is_error=not ok)


def _truncate(text: str) -> str:
    if len(text) <= _MAX_OUTPUT:
        return text
    return text[:_MAX_OUTPUT].rstrip() + "\n… truncated; narrow the query with operation='explain'."


async def _run(cmd: list[str], cwd: Path) -> tuple[bool, str]:
    """Run a graphify command, returning (ok, combined output)."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=str(cwd),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=_TIMEOUT)
    except asyncio.TimeoutError:
        return False, f"{cmd[0]} timed out after {_TIMEOUT:.0f}s"
    except (OSError, ValueError) as exc:
        return False, f"failed to run {cmd[0]}: {exc}"
    return proc.returncode == 0, (stdout or b"").decode("utf-8", errors="replace").strip()
