# Lane: charmc2/src/driver/jobs

Rules: /tmp/claude-1000/-home-bforward-source-charmi/560c0311-8cb5-4b4f-9139-b50fbf21af67/scratchpad/pub/rewrite/COMMON.md
Worktree: ~/source/rw-jobs (branch rw-jobs).
Contract: `charmc2/src/driver/jobs/TODO.md` (and `charmc2/TODO.md`: the conventions; `charmc2/PLAN.md` section 6:
the development-speed budgets this directory exists to meet).
`base/` is implemented (read its modules' doc comments: `Ctx` is linear and made by the job runner, which is you;
`Scratch` is the per-job arena with `reset()` for reuse by one worker; cancellation is an `Atomic(bool)`).
Nothing else you depend on exists yet: test with jobs that compute numbers, sleep on events (never on time) and
fail on purpose.  This is concurrent code that every other directory runs inside: specify the scheduler's
protocol first in the module doc comment (states of a job, who may move it between them, what a waiter holds),
model-check it if a TLA+ model is cheap (`charmi-tla` skill, `./x tla check`), then implement.  Tests must be
deterministic: no assertions on durations; stress tests count work and repeat under the release profile.
The one budget (one number of running workers across nested pools and child processes) is the reason this
directory exists: an acceptance test must show nested fan-out never exceeds it.
