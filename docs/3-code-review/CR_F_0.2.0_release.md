# Code Review — F_0.2.0 release (v0.2.0)

Consolidated release review for **F_0.2.0: dual-CLI usage-aware routing**. Each phase was
reviewed independently (fresh Claude sub-agent, multi-round `claude-review` loop) and converged
**APPROVED** before its commit. This document rolls those up for the release.

**Verdict: APPROVED.**

## Phase reviews

| Phase | Scope | Review | Verdict |
|-------|-------|--------|---------|
| 1 | Antigravity CLI subscription auth workflow (keyring credential-reuse) | (inline, w/ Phase 3) | APPROVED |
| 2 | Remaining-quota probes for both CLI backends | (inline, w/ Phase 3) | APPROVED |
| 3 | Routing subsystem: trajectories + skill-driven backend choice | `CR_F_0.2.0_phase3_routing.md` | APPROVED (2 rounds) |
| 4 | `oh routing evolve` — SkillOpt-Sleep skill evolution | `CR_F_0.2.0_phase4_skillopt.md` | APPROVED (2 rounds) |
| 5 | spokes + Graphify architecture linting integration | (housekeeping commit) | APPROVED |
| 6 | Google Antigravity serving client (Cloud Code Assist) | `CR_F_0.2.0_phase6_antigravity_client.md` | APPROVED (2 rounds) |
| 7 | Project workspaces (`oh project new/update/list`) | `CR_F_0.2.0_phase7_project_workspaces.md` | APPROVED (2 rounds) |

## Notable defects caught and fixed during review

- **Phase 7 (Critical):** `oh project update` only checked directory existence, not for a
  `.oh-project.json` manifest — it would have run the agent (`full_auto`, with file tools) inside
  an arbitrary existing directory. Fixed to require the manifest; regression-tested.
- **Phase 6 (Major):** `functionResponse.name` used the `toolu_` id instead of the tool name in the
  Cloud Code Assist envelope. Fixed with a `name_by_id` map.
- **Phase 4 (Major):** `adopted` collapsed to `auto_adopt` because the seed skill was created before
  the run. Fixed with a content-hash before/after comparison.

## Testing gate

lint clean; full suite **1267 passed**, 6 skipped, 0 failures. `spokes check` green for `routing/`.

## Release

- Version: `0.2.0` (previously `0.1.9`) in `pyproject.toml`.
- Changelog: `CHANGELOG.md` `[0.2.0] - 2026-07-24`.
- 9 commits on `feat/dual-cli-usage-aware-routing`, fast-forward merged to `main`, tagged `v0.2.0`.
