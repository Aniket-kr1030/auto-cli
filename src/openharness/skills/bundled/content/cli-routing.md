---
name: cli-routing
description: Decide which CLI-subscription backend (claude vs antigravity) should serve the next turn, given each backend's remaining quota.
user-invocable: false
disable-model-invocation: true
---

# cli-routing

Choose which CLI-subscription backend serves the next turn, balancing remaining
quota against getting the work done. This is a seed policy; SkillOpt evolves it
from logged routing outcomes and may replace it with a `best_skill.md` that
takes priority.

## Inputs

You are given each candidate backend and its remaining quota as a fraction in
`[0, 1]` (1.0 = full headroom, 0.0 = exhausted). A reading marked `(stale)` is
untrustworthy — treat it as unknown, not as any particular value.

## Policy

1. **Never pick an exhausted backend.** If a backend is at or near 0.0 remaining,
   route to another one even if it is otherwise less preferred.
2. **Prefer the backend with more remaining headroom.** When both have ample
   quota, this keeps either from being drained to zero and preserves the ability
   to fail over later.
3. **Break near-ties by stability, not by chasing small differences.** If two
   backends are within a small margin of each other, keep using the one already
   in use rather than flip-flopping every turn.
4. **When a reading is stale, do not route toward it on faith.** Prefer a backend
   whose quota you can actually see, unless the only fresh backend is exhausted.

## Output

Reply with exactly one backend name from the provided list and nothing else.
