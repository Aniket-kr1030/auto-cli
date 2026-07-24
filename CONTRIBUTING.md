# Contributing to OpenHarness

OpenHarness is an open-source agent harness focused on clarity, hackability, and compatibility with Claude-style workflows.

## Ways to contribute

- Fix bugs or tighten edge-case handling in the harness runtime.
- Improve docs, onboarding, examples, and architecture notes.
- Add tests for tools, permissions, plugins, MCP, or multi-agent flows.
- Contribute new skills, plugins, or provider compatibility improvements.
- Share real usage patterns that can be added to [`docs/SHOWCASE.md`](docs/SHOWCASE.md).

## Development setup

```bash
git clone https://github.com/Aniket-kr1030/auto-cli.git
cd auto-cli
uv sync --extra dev
```

If you want to work on the React terminal UI as well:

```bash
cd frontend/terminal
npm ci
cd ../..
```

## Local checks

Run the same core checks that CI runs before opening a PR:

```bash
uv run ruff check src tests scripts
uv run pytest -q
```

Frontend sanity check:

```bash
cd frontend/terminal
npx tsc --noEmit
```

Architecture-shape check for the `routing/` module (optional, dev-only — needs Node/npm, which
CI's Python jobs do not currently set up, so this is not yet a CI gate):

```bash
# spokes is not on the public npm registry — install from the fork (ships a
# built dist/, so no build step is needed):
git clone https://github.com/Aniket-kr1030/spokes && cd spokes && npm install && npm link
cd -                                        # back to the openharness checkout
spokes check                                # enforces hub/spoke import rules on src/openharness/routing (see spokes.config.json)
```

[`spokes`](https://github.com/Aniket-kr1030/spokes) is a deterministic, zero-network dependency-shape
linter: it keeps the new `routing/` subsystem's import graph legible (each file a hub or a spoke, no
cycles). This fork always ignores vendored/virtual-env trees (`node_modules`, `.venv`, …). `spokes graph`
renders `spokes-graph.html` if you want to see the shape.

### Skill evolution (optional): SkillOpt

`oh routing evolve` drives [microsoft/SkillOpt](https://github.com/microsoft/SkillOpt)'s `skillopt-sleep`
to evolve the `cli-routing` skill. It needs the **fork** that adds the OpenAI-compatible and Antigravity
evolution backends (upstream only ships CLI/Azure backends):

```bash
uv pip install "git+https://github.com/Aniket-kr1030/SkillOpt.git@openharness-openai-backend"
oh routing evolve            # auto-picks a backend: Antigravity -> DeepSeek -> LM Studio (never Claude)
```

### Code comprehension (optional): Graphify

For navigating this codebase with an AI assistant, [`graphify`](https://github.com/safishamsi/graphify)
builds a queryable knowledge graph (functions, calls, imports, inheritance) and registers itself as a
`/graphify` skill for Claude Code, Codex, and Gemini CLI. OpenHarness's user-skill loader already scans
`~/.claude/skills`, so an installed Graphify skill is discovered automatically:

```bash
uv tool install graphifyy && graphify install   # PyPI package is `graphifyy`; installs onto PATH + the /graphify skill
```

Unlike `spokes` (which is a zero-network gate), Graphify makes model API calls for non-code content
(docs, images, PDFs); code parsing itself is local. It is a comprehension aid, not a validation gate.

## Pull request expectations

- Keep PRs scoped. Small, reviewable changes merge faster than broad rewrites.
- Include the problem, the change, and how you verified it.
- Add or update tests when behavior changes.
- Update docs when CLI flags, workflows, or compatibility claims change.
- Add a short entry under `Unreleased` in [`CHANGELOG.md`](CHANGELOG.md) for user-visible changes.
- If you are improving type coverage, feel free to run `uv run mypy src/openharness`, but it is not yet a required green check for the whole repo.

## Documentation and community contributions

Issue [#7](https://github.com/HKUDS/OpenHarness/issues/7) surfaced several high-value docs needs. Useful contributions in that area include:

- README accuracy improvements and compatibility notes.
- Short, reproducible examples for common workflows.
- Showcase entries based on real usage rather than generic marketing claims.
- Contribution and maintenance docs that make the repo easier to navigate.

## Reporting bugs and proposing features

- Use the GitHub issue templates when possible.
- Include environment details, exact commands, and error output for bugs.
- For features, explain the concrete workflow gap and expected behavior.
- If the request is mostly documentation or maintenance related, say that explicitly so it can be scoped as a docs PR.
