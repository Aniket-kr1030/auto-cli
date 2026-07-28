"""Deterministic code-analysis passes for agent-built projects.

Leaving these to the agent's discretion does not work in practice — a build
agent asked to "use them when useful" reliably skips them. So the harness runs
them itself around each build:

* **Before** an update, a fresh `graphify` code graph is built so the agent can
  read the project's real structure instead of re-deriving it from raw files.
* **After** a build, the graph is refreshed (so the next update starts current)
  and `spokes check` runs when the project defines a dependency-shape config.

Both tools are deterministic and offline — `graphify update` is tree-sitter AST
extraction (no LLM, no network) and `spokes` is a zero-network linter — so this
adds no model cost. Every helper is best-effort: a missing binary or a failing
pass is reported, never fatal to the build.
"""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

GRAPH_DIR = "graphify-out"
GRAPH_REPORT = "GRAPH_REPORT.md"
SPOKES_CONFIG = "spokes.config.json"
_TIMEOUT_SECONDS = 180.0

# Extensions graphify can extract; used only to decide whether a pass is worth
# running, so an approximate list is fine.
_SOURCE_SUFFIXES = frozenset(
    {
        ".py", ".js", ".jsx", ".ts", ".tsx", ".go", ".rs", ".java", ".rb",
        ".c", ".h", ".cpp", ".hpp", ".cs", ".swift", ".kt", ".php", ".scala",
    }
)
_SKIP_DIRS = frozenset(
    {GRAPH_DIR, "node_modules", ".venv", "venv", "env", "__pycache__", ".git", "dist", "build"}
)


@dataclass(frozen=True)
class AnalysisResult:
    """Outcome of one analysis pass."""

    tool: str
    ran: bool
    ok: bool
    detail: str


def graphify_available() -> bool:
    return shutil.which("graphify") is not None


def spokes_available() -> bool:
    return shutil.which("spokes") is not None


def count_source_files(project_dir: Path | str) -> int:
    """Count analyzable source files, ignoring vendored/build/graph output."""
    root = Path(project_dir)
    if not root.is_dir():
        return 0
    total = 0
    for path in root.rglob("*"):
        if not path.is_file() or path.suffix.lower() not in _SOURCE_SUFFIXES:
            continue
        if any(part in _SKIP_DIRS for part in path.relative_to(root).parts):
            continue
        total += 1
    return total


def snapshot_project(project_dir: Path | str) -> dict[str, tuple[int, int]]:
    """Map each project file to ``(size, mtime_ns)``, for before/after comparison.

    Covers *every* file type (a web project's `index.html` counts just as much as
    a `.py`), but skips the manifest and the tooling's own output so a build is
    never credited for artifacts the harness itself produced.
    """
    from openharness.projects.manager import MANIFEST_NAME

    root = Path(project_dir)
    snapshot: dict[str, tuple[int, int]] = {}
    if not root.is_dir():
        return snapshot
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        if rel.name == MANIFEST_NAME or any(part in _SKIP_DIRS for part in rel.parts):
            continue
        try:
            stat = path.stat()
        except OSError:  # vanished mid-walk; treat as absent
            continue
        snapshot[str(rel)] = (stat.st_size, stat.st_mtime_ns)
    return snapshot


def classify_build_outcome(
    before: dict[str, tuple[int, int]], after: dict[str, tuple[int, int]]
) -> str:
    """Classify what a build actually did to the project.

    ``empty``     — the project holds no files at all; the build produced nothing.
    ``unchanged`` — files exist but not one was added, removed, or modified.
    ``succeeded`` — real changes landed on disk.

    A build whose agent exits cleanly without writing anything (for example when
    the backend wrote to its own scratch directory) must not be recorded as a
    success — the manifest is supposed to describe the project, not the process.
    """
    if not after:
        return "empty"
    if after == before:
        return "unchanged"
    return "succeeded"


def _run(cmd: list[str], cwd: Path) -> tuple[bool, str]:
    try:
        proc = subprocess.run(
            cmd, cwd=str(cwd), capture_output=True, text=True, timeout=_TIMEOUT_SECONDS
        )
    except subprocess.TimeoutExpired:
        return False, f"{cmd[0]} timed out after {_TIMEOUT_SECONDS:.0f}s"
    except (OSError, ValueError) as exc:
        return False, f"failed to launch {cmd[0]}: {exc}"
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip().splitlines()
        return False, (detail[-1] if detail else f"{cmd[0]} exited {proc.returncode}")
    return True, (proc.stdout or "").strip()


def build_code_graph(project_dir: Path | str, *, min_files: int = 1) -> AnalysisResult:
    """Build/refresh the graphify code graph for a project.

    Skipped when graphify is unavailable or the project has fewer than
    ``min_files`` source files (nothing meaningful to graph).
    """
    root = Path(project_dir)
    if not graphify_available():
        return AnalysisResult("graphify", False, False, "graphify not installed (uv tool install graphifyy)")
    n = count_source_files(root)
    if n < min_files:
        return AnalysisResult("graphify", False, True, f"skipped: {n} source file(s)")
    ok, detail = _run(["graphify", "update", "."], root)
    if not ok:
        return AnalysisResult("graphify", True, False, detail)
    return AnalysisResult("graphify", True, True, f"code graph built from {n} source file(s) -> {GRAPH_DIR}/")


# A generic scaffold: no hub/spoke role globs (those are project-specific and
# guessing them yields false failures), so only the universally-valid rule —
# import-cycle detection — applies. Vendored dirs are excluded by spokes itself.
_SPOKES_SCAFFOLD = {
    "include": ["**/*.{py,js,jsx,ts,tsx,mjs,cjs,mts,cts}"],
    "exclude": ["**/*.test.*", "**/*.spec.*"],
    "roles": [],
    "defaultRole": "unmarked",
    "strictCycles": True,
    "singleExport": "off",
    "typeOnlyEdges": "ignore",
}


def ensure_spokes_config(project_dir: Path | str, *, min_files: int = 3) -> AnalysisResult:
    """Scaffold a `spokes.config.json` for a multi-module project.

    Written directly into the project directory — deliberately not via
    ``spokes init``, which searches *upward* for a repo root and can therefore
    write outside the project. Never overwrites an existing config.
    """
    import json

    root = Path(project_dir)
    config = root / SPOKES_CONFIG
    if config.is_file():
        return AnalysisResult("spokes-config", False, True, "config already present")
    if not spokes_available():
        return AnalysisResult("spokes-config", False, False, "spokes not installed")
    n = count_source_files(root)
    if n < min_files:
        return AnalysisResult("spokes-config", False, True, f"skipped: {n} source file(s)")
    try:
        config.write_text(json.dumps(_SPOKES_SCAFFOLD, indent=2) + "\n", encoding="utf-8")
    except OSError as exc:
        return AnalysisResult("spokes-config", True, False, f"could not write {SPOKES_CONFIG}: {exc}")
    return AnalysisResult("spokes-config", True, True, f"scaffolded {SPOKES_CONFIG} for {n} module(s)")


def run_spokes_check(project_dir: Path | str) -> AnalysisResult:
    """Run ``spokes check`` when the project defines a spokes config.

    A non-zero exit is a real architecture finding (cycle / shape violation),
    surfaced as ``ok=False`` with the tool's own message.
    """
    root = Path(project_dir)
    if not (root / SPOKES_CONFIG).is_file():
        return AnalysisResult("spokes", False, True, f"skipped: no {SPOKES_CONFIG}")
    if not spokes_available():
        return AnalysisResult("spokes", False, False, "spokes not installed")
    ok, detail = _run(["spokes", "check"], root)
    if not ok:
        return AnalysisResult("spokes", True, False, detail or "dependency-shape violations found")
    return AnalysisResult("spokes", True, True, "dependency shape clean")


def has_code_graph(project_dir: Path | str) -> bool:
    """True when a graphify graph is present for this project."""
    return (Path(project_dir) / GRAPH_DIR / "graph.json").is_file()


# Offering the tool is not free: its schema is sent on every request. Measured
# on real projects, one call that replaces reading the codebase saves ~32k tokens
# on a large project but only ~2.7k on a small one — where the agent will just
# read the files anyway. So only advertise it once a project is big enough that
# reading it wholesale is genuinely expensive (~15k tokens of source).
_CODE_GRAPH_MIN_SOURCE_BYTES = 60_000


def source_size_bytes(project_dir: Path | str) -> int:
    """Total size of analyzable source, ignoring vendored/build/graph output."""
    root = Path(project_dir)
    if not root.is_dir():
        return 0
    total = 0
    for path in root.rglob("*"):
        if not path.is_file() or path.suffix.lower() not in _SOURCE_SUFFIXES:
            continue
        if any(part in _SKIP_DIRS for part in path.relative_to(root).parts):
            continue
        try:
            total += path.stat().st_size
        except OSError:
            continue
    return total


def code_graph_worth_offering(project_dir: Path | str) -> bool:
    """Whether the `code_graph` tool earns the per-request cost of its schema."""
    if not graphify_available():
        return False
    return source_size_bytes(project_dir) >= _CODE_GRAPH_MIN_SOURCE_BYTES


# Generated data and tool output: present in the tree, but never what an agent is
# looking for, and numerous enough to dominate a listing (118 session transcripts
# against 20 source files in one real project).
_INVENTORY_SKIP_DIRS = _SKIP_DIRS | {".skillopt-sleep", ".pytest_cache", ".mypy_cache", "htmlcov"}
_INVENTORY_SKIP_SUFFIXES = frozenset(
    {".jsonl", ".log", ".db", ".sqlite", ".sqlite3", ".png", ".jpg", ".jpeg", ".gif",
     ".pdf", ".zip", ".tar", ".gz", ".pyc", ".lock", ".ico", ".svg", ".woff", ".woff2"}
)


def project_file_inventory(project_dir: Path | str, *, max_files: int = 120) -> str:
    """List the project's meaningful files, for seeding once at session start.

    Answers "what is in this project?" without the agent spending a glob on it —
    which measured 3,307 tokens, re-sent on every later turn. Generated data,
    binaries and tool output are excluded, so this stays a few hundred tokens.
    """
    root = Path(project_dir)
    if not root.is_dir():
        return ""
    paths: list[str] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        if any(part in _INVENTORY_SKIP_DIRS for part in rel.parts):
            continue
        if path.suffix.lower() in _INVENTORY_SKIP_SUFFIXES:
            continue
        paths.append(str(rel))
    if not paths:
        return ""
    listed, extra = paths[:max_files], len(paths) - max_files
    text = ", ".join(listed)
    if extra > 0:
        text += f", … and {extra} more"
    return text


def code_graph_digest(project_dir: Path | str, *, max_nodes: int = 8) -> str:
    """Return a one-line digest of the code graph: scale plus core abstractions.

    Deliberately tiny. Two failure modes were measured: describing the graph in
    the prompt (ignored) and offering it purely as a tool (never called) leave the
    agent unaware of the structure, while pasting the whole report costs several
    thousand tokens on every turn even when the task does not need it.

    A digest is the middle: enough for the agent to know the shape exists and what
    the core abstractions are called — which is what makes it ask for detail — with
    the ``code_graph`` tool supplying depth on demand.
    """
    report = Path(project_dir) / GRAPH_DIR / GRAPH_REPORT
    try:
        lines = report.read_text(encoding="utf-8").splitlines()
    except OSError:
        return ""

    scale = ""
    nodes: list[str] = []
    in_god_section = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("- ") and "nodes ·" in stripped and not scale:
            scale = stripped.removeprefix("- ").strip()
        elif stripped.startswith("## God Nodes"):
            in_god_section = True
        elif in_god_section:
            if stripped.startswith("##"):
                break
            # entries look like: 1. `Task` - 30 edges
            if "`" in stripped:
                name = stripped.split("`")[1].strip()
                if name and name not in nodes:
                    nodes.append(name)
            if len(nodes) >= max_nodes:
                break

    if not scale and not nodes:
        return ""
    parts = []
    if scale:
        parts.append(scale)
    if nodes:
        parts.append("core abstractions: " + ", ".join(nodes))
    return " · ".join(parts)

