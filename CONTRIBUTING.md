# Contributing to Charmi

Charmi is pre-1.0 and moves fast: the language, the standard library and the tools still change, and nothing is
kept only for backward compatibility.  Bug reports with a small reproduction, fixes with a regression test,
documentation, examples and standard-library work are all welcome.  For a change to the language itself, open an
issue first and describe the problem it solves: the bar for new syntax is high
([.agents/skills/charmi-language-feature](.agents/skills/charmi-language-feature/SKILL.md)).

## Getting set up

Build the toolchain as the [README](README.md#quick-start) says (`./x doctor`, then `make install`).  `./x help`
lists the developer commands; on Linux `./x` runs every build inside a memory-capped systemd scope, so use it
(or `./x run -- <command>`) for anything that compiles or runs Charmi code.

| Where | What |
|---|---|
| `charmc/src/` | the compiler, written in Charmi ([docs/internals](docs/internals/index.md)) |
| `std/`, `pkg/` | the standard library and the first-party packages |
| `tests/run`, `tests/reject`, `tests/test` | the corpus: programs that run and print, programs that are rejected with given codes, `test` blocks |
| `tests/unit`, `tests/lsp`, `tests/fmt` | Python-driven tests, language-server tests, formatter fixtures |
| `examples/`, `docs/` | programs and documentation ([docs/README.md](docs/README.md) is the map) |
| `tools/`, `./x`, `ci.sh` | the developer tools and the test tiers |
| `third_party/deps.toml` | every vendored dependency, pinned by sha256 |

## The loop

```sh
git checkout -b my-change main
./x check                       # type-check the compiler (~10 s)
./x try <<'EOF' ... EOF         # run a small program
./x test tests.unit.test_x      # the tests you touched (unit modules, `std.NAME`, corpus names with -k)
./x fmt PATHS                   # format what you touched
./x preflight                   # the fast checks; run before every push
./ci.sh --quick                 # the quick tier: before pushing a compiler change
git push -u origin my-change    # then open a pull request against `main`
```

- **Test tiers.**  `./ci.sh --quick` (`make check`) is the corpus at `-O0`, the unit tests and std's tests: about
  a minute once the compiler is built.  `./ci.sh` (`make test`) is the full tier: every optimization level, the
  examples, cross builds, the tooling and static-link stages.  `./ci.sh --bootstrap` checks that the compiler
  still reproduces itself.  A maintainer runs the full tier before landing.
- **Where a test goes.**  A program that must run: `tests/run/NAME.charmi` with an `// expect-output:` block.  One
  that must be rejected: `tests/reject/NAME.charmi` with `// expect-error: CODE at line N`.  `test` blocks:
  `tests/test/`, or beside the code in `std/`.  Anything that needs several processes or a build: a
  `tests/unit/test_*.py`.
- **Commits.**  A subject of the form `area: what changed`, and a body that says why.  Keep one logical change
  per pull request.

## Rules the project keeps

These are short here; [AGENTS.md](AGENTS.md) has them in full, and they bind people and coding agents alike.

- **Bugs come with a regression test**, and are fixed where they are found.
- **Docs are part of the change.**  If behaviour, an API name, a flag or a diagnostic changes, the pages and
  examples that show it change with it, and every statement in a doc is checked against the implementation
  ([charmi-docs](.agents/skills/charmi-docs/SKILL.md) lists the tests that hold the docs to that).
- **Language features and std APIs must be pleasant to use**, not only correct: diagnostics point at the user's
  token and say how to fix it; style rules are lints with automatic fixes.
- **No panics in safe code, and no new `unsafe` without a `// SAFETY:` comment** that says why it holds.
- **Fully static.**  Everything Charmi builds links statically against LLVM-libc (libSystem on macOS).  No other
  libc, no shared libraries.
- **No home-made cryptography.**  Primitives come from the vendored libraries (aws-lc) through `std.crypto`.
- **Permissive dependencies only**, each pinned in `third_party/deps.toml` with its license text
  (`tools/third_party_licenses.py` holds the allowlist).
- **No compatibility shims before 1.0.**  Rename or move, update every caller, and give users the one-off
  `charmi code fix` rule that migrates their code.
- **No wall-clock tests**: synchronize on events, count work, inject a clock.
- **The compiler must keep building itself.**  `charmc/` and `std/` may use only what the bootstrap seed's commit
  accepts; a new language feature is used there one step later, after the seed is refreshed
  ([docs/bootstrap.md](docs/bootstrap.md)).  `./x preflight` checks this.

## Working with coding agents

The repository is set up for them.  [AGENTS.md](AGENTS.md) (also `CLAUDE.md`) is the ground every agent reads
first, and [.agents/skills](.agents/skills/README.md) holds task-specific procedures: finding code without
reading whole files, the edit-check-test loop, the definition of done for a language feature, keeping docs true,
refreshing the seed, model checking concurrent code.  [skills/charmi](skills/charmi/SKILL.md) is a compact, compiled
skill for writing Charmi itself; give it to an agent that works on a Charmi project of your own.  Claude Code
also loads the hooks in `.claude/hooks`, which refuse unchecked shell edits of repository files and foreground
waits.

## License

Charmi is licensed under Apache-2.0 with LLVM exceptions ([LICENSE](LICENSE)); contributions are accepted under
the same terms.
