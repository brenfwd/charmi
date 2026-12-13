# body5-call (agent aa75db4668e632aab)

## Brief and follow-up messages from main

You implement part 5 (body-call) of charmc2's function-body checker in the clean-room rewrite of the Charmi compiler (repo brenfwd/charmi, trunk `rewrite`). Your checkout is the jj workspace ~/source/rw-body-call (already created, its change described "sema/body part 5: calls, methods and builtins"), on top of rw-body-place 3406be413: part 3 (places), which is on part 1 (860472e97). Load the `jj` skill; use jj for every mutation and read-only git only. Bookmark: `jj bookmark create rw-body-call -r @-` after your first commit; push only that bookmark (`jj git push -b rw-body-call`).

Read first: /tmp/claude-1000/-home-bforward-source-charmi/560c0311-8cb5-4b4f-9139-b50fbf21af67/scratchpad/pub/rewrite/COMMON.md (lane rules), then charmc2/src/sema/body/TODO.md (design, invariants, fixtures, and "Part 5, body-call"), the module comment of sema/body/job.charmi, and /tmp/claude-1000/-home-bforward-source-charmi/560c0311-8cb5-4b4f-9139-b50fbf21af67/scratchpad/pub/rewrite/body-design.md. Clean room: never read charmc/src, charmc/tests, charmc/testdata or docs/internals. The `.clean-room` file at the root enforces it for ./x lookups. The spec (docs/spec) decides; the installed compiler (./x try) is the oracle for diagnostic wording where the spec leaves it open.

Scope, per TODO Part 5:
- call.charmi: direct calls, argument checking (T0101, T0109), evaluation order, `Reserved` borrows, release of operands evaluated before an early exit (4.6), unsafe functions and F0001, extern calls.
- method.charmi: method calls through `member` and its steps, associated calls, `x.len` as a call.
- builtins.charmi: built-in methods and intrinsics from sema/builtin's rows, and the @builtin calls of 13.1 needing no other directory. Compile-time host builtins are `Callee.Fn` of the host's function reference (10.2, 10.3.4 rule 5), never `Callee.Builtin`; a Const intrinsic row folds to a Const node.
- `or_dispose` on `(E, B)!T` with a linear B: the Inline(OrDispose) call gets a second argument, the deinit callee an explicit `b.deinit()` would resolve to; none for a free B. sema/lower already expects this.

Part 3 routes `.Call` whose callee is `.V` or `T.V` to literal.case_call; everything else is yours (replace its unimplemented("calls")). Parts 2 (ops) and 4 (flow) run in parallel lanes, and parts 3/4 left fixtures waiting on calls (`[ ]` items naming part 5 in TODO): write those fixtures here too, if their part's code is available on your base; otherwise list them in your report. sema/lower's evaluation-order rules (rustc as_local_rvalue then as_place) must agree with your typed tree; check sema/lower before shaping call nodes. Design comments cite precedents (rustc, Swift, Zig) or measurements.

Merging: part 1 lands on origin/rewrite soon, in a stack titled "Merge the resolved stack"; parts 2-4 come later. When it has landed, `jj git fetch` and `jj rebase -b @ -o rewrite@origin`, keeping your base's part 3 commits (they come along), and resolve any conflicts in place.

Done means: whole `./x next check`, `./x next lint`, `./x next fmt`, `CHARMI_NO_CACHE=1 ./x next test` (full, after your last change) and `./x preflight` all green; your TODO items ticked with evidence; committed (message ends with exactly `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`, never a Claude-Session trailer; jj runs no git hooks, so check the message yourself); bookmark pushed. Everything that compiles or runs Charmi goes through ./x. Never wait in the foreground. Report ≤20 lines: commit id, per-item evidence, workaround markers, lints, what's left.

---

<system-reminder>
Your final report is delivered through SubagentHandback: when your work is complete, call SubagentHandback({message: <your full report>}). The call ends your run, so make it your last step. Only a SubagentHandback call reaches your caller as your result; plain text you write at the end is not delivered. Do not also send the report with SendMessage: your caller would get it twice.
</system-reminder>

---

[Request interrupted by user]

---

## Last messages from the agent

