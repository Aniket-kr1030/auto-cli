# Code Review — F_0.2.0 Phase 7: project workspaces

Consolidated review across 2 rounds for `projects/manager.py`, the `oh project` CLI commands, and
tests. Independent reviewer (fresh Claude sub-agent). Converged **APPROVED** on round 2.

## Findings and dispositions

| # | Severity | Finding | Disposition |
|---|----------|---------|-------------|
| 1 | Critical | `open_for_update` only checked `target.exists()`, not for a `.oh-project.json` — so `oh project update <any-existing-dir>` would run the agent (`full_auto`) inside an arbitrary directory. | **Fixed.** Requires the manifest to exist (both the name and explicit-path branches of `resolve()` pass through the single post-resolve check). Regression-tested at manager and CLI level, incl. the name branch. |
| 2 | Major | `resolve()` used raw input (`os.sep in name`) for path-vs-name while `create()` slugifies, so a name with a separator diverged to a different location. | **Fixed.** `resolve()` treats a value as a path only if absolute or starting with `.`/`~`; a bare name (even with a separator) slugifies consistently with `create()`. `./foo` still routes as a path. Round-trip test added. |
| 3 | Major | `record_build`'s "never raises" was false — `manifest["builds"]` as a non-list `.append`ed on `None` (only `OSError` caught). | **Fixed.** Coerces a non-list `builds` to `[]`; widened except to `(OSError, TypeError, ValueError)`. Test with `builds=null`. |
| 4 | Minor | Failed builds left no manifest trace. | **Fixed.** Added a `status` field; the CLI's `_build_and_record` records the attempt (`succeeded`/`failed`) in a `try/finally`, resolving provider/model before the build. Test asserts a failed build is recorded with `status="failed"` and still exits non-zero. |
| 5 | Minor | Projects root `expanduser()`d but not `resolve()`d (relative env root cwd-dependent). | **Fixed.** `.resolve()` in `__init__`. |
| 6 | Suggestion | Non-atomic manifest write. | **Fixed.** `_write_manifest` uses `atomic_write_text`. |

## Verified clean

- `create`'s non-empty-dir refusal and explicit-`dir=` override; manifest JSON round-trip;
  `list_projects` sorting (by `updated_at`) and non-manifest-dir filtering; CLI clean exits on
  `ProjectExistsError`/`ProjectNotFoundError`.
- `_build_and_record`'s `try/finally` records on both success and exception, and the exception
  still propagates.

## Live verification

`oh project new reaction-tester "..."` built `index.html` inside `oh-projects/reaction-tester/`;
`oh project update` added neon styling + a `README.md` in place; the `.oh-project.json` manifest
records both builds — all served by the Antigravity backend. `oh project list` shows the project
with its build count.

## Testing gate

lint clean; 1267 passed (26 project tests), 6 skipped, 0 failures.

PROMOTION_READY
