# Code Review — F_0.2.0 Phase 4: SkillOpt-Sleep trigger

Consolidated review across 2 rounds for the Phase 4 change (`routing/skillopt_trigger.py`,
`oh routing` CLI, tests). Independent reviewer (fresh Claude sub-agent). Converged **APPROVED** on
round 2.

## Findings and dispositions

| # | Severity | Finding | Disposition |
|---|----------|---------|-------------|
| 1 | Major | `adopted` collapsed to just `auto_adopt`: `_ensure_seed_skill` creates the target before the run, so `target.exists()` was always true afterward. A `skillopt-sleep run --auto-adopt` that exits 0 without adopting (mock backend / no improvement) would falsely report `adopted=True` and a skill path. | **Fixed.** `adopted` now derives from an actual content change — a sha256 signature captured after seeding vs after the run (`signature_after != signature_before`), fail-closed when either read fails. Three-way detail message. Verified live: mock backend now honestly reports `adopted=False, "skill unchanged"`. |
| 2 | Minor | `_ensure_seed_skill`'s mkdir/write_text was unguarded, so a read-only target dir raised `OSError` through the module's "never raises" contract. | **Fixed.** Wrapped in `try/except OSError` → `SkillOptResult(ok=False, ...)`. `_content_signature` has its own guard. |
| 3 | Nit | Theoretical false-positive if the before-signature read failed transiently between two successful writes. | **Fixed** (fail-closed: require both signatures non-None). |
| 4 | Coverage | `auto_adopt=False` path was untested. | **Fixed.** Added `test_run_evolution_no_adopt_stages_only`. |

## Verified clean (round 1)

- Tasks-payload conversion: reference = most-headroom **fresh** backend; dedup by
  `(intent, reference, outcome)`; records with no fresh reading skipped; outcomes mapped
  `succeeded→success`, `errored`/`rate_limited`→`fail`.
- `find_skillopt_engine` PATH / `SKILLOPT_SLEEP_REPO` logic.
- Tasks-file tempdir lifecycle (file exists for the whole subprocess call).
- No `skillopt` package import — subprocess-only dependency.
- Tasks payload is secret-free (quota numbers, provider names, token counts, outcomes only), so
  `reviewed:true` is safe.
- Marker / `should_trigger` arithmetic; CLI follows the existing sub-app pattern.

## Real-engine verification

Beyond the 19 stubbed tests: the trigger drove a **real cloned SkillOpt engine** (`--backend mock`)
end-to-end — a 6-record trajectory log → 2-task tasks-file → `skillopt-sleep run --auto-adopt` →
skill seeded and processed in place. Post-fix it honestly reports `adopted=False, "skill unchanged"`
for the mock backend (which makes no model calls).

## Testing gate

lint clean; 1224 passed, 6 skipped, 0 failures. Phase 4 added 19 tests.

PROMOTION_READY
