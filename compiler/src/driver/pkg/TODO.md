# driver/pkg/: obtaining packages

Layer 8.  Depends on: `base`, `source`, `diag`, `project`, `jobs`.  Behaviour: `docs/tooling.md` (`charmi pkg`),
section 7.6 of the specification.

Done: git fetch through bare mirrors into the package cache (verified before anything is written), the lock
written through `lockfile`, `--locked` / `--offline` / `--verify` / `--dry-run`, vendoring, `tree`, `add`, `remove`,
and the tar reader and the security checks (`tar_test`, `store_test`, `fetch_test`, `commands_test`); `add REPO`
takes the newest release tag; a reference travels with its kind (`project.graph.RefKind`); first-party packages
record the toolchain; the build commands read git packages through `locked` (`locked_test`,
`driver/build/git_deps_test`).

## Left

- Handed over by `project/`: a pinned git entry's `version` as a requirement; tag aliases canonicalised with
  `targets.triple`; the diagnostic for a locked commit that no longer matches (the lock family's last code, now an
  error line); a dependency name that clashes with a source-root directory; `rev`, `tag` or `branch` on a path
  dependency has its own message; the lock's `rev` and `branch` fields are written, the documentation does not
  describe them yet.
- Licence and `unsafe` audit hooks over the package set; submodules are refused, not supported.
- Windows and macOS file modes (the cache is written with POSIX modes).

## Gaps tests/unit skips

What tests/unit tests and this directory does not do yet: each row is skipped by `@gap` on the tests
that need it (tests/unit/gaps.py).  A row goes, with its decorators, when the work lands.
- gap: path and git dependency diagnostics (K0101, K0201)
