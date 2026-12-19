# driver/pkg/: obtaining packages

Layer 8.  Depends on: `base`, `source`, `diag`, `project`, `jobs`.  Behaviour: `docs/tooling.md` (`charmi pkg`),
section 7.6 of the specification.

Done: git fetch through bare mirrors into the package cache (verified before anything is written), the lock
written through `lockfile`, `--locked` / `--offline` / `--verify` / `--dry-run`, vendoring, `tree`, `add`, `remove`,
and the tar reader and the security checks (`tar_test`, `store_test`, `fetch_test`, `commands_test`).

## Left

- `charmi pkg add REPO` without a version: pick the newest tag (now `REPO@VERSION` or `--tag` is required).
- The reference kind of a dependency (`rev` against `tag` against `branch`) is guessed in that order from the name;
  `project.graph.Resolver` does not pass it, so a `rev` spelled like an existing tag resolves as the tag.
- Handed over by `project/`: a pinned git entry's `version` as a requirement; tag aliases canonicalised with
  `targets.triple`; the diagnostic for a locked commit that no longer matches (the lock family's last code, now an
  error line); a dependency name that clashes with a source-root directory; `rev`, `tag` or `branch` on a path
  dependency has its own message; the lock's `rev` and `branch` fields are written, the documentation does not
  describe them yet.
- The build commands (`check`, `build`, `run`, `test`) reading git dependencies from the lock, the package cache and
  `vendor/` (`driver/build`'s resolver answers path dependencies only).
- Toolchain packages record no `toolchain = ".."` identity in the lock yet; `toolchain_root` is not set.
- Licence and `unsafe` audit hooks over the package set; submodules are refused, not supported.
- Windows and macOS file modes (the cache is written with POSIX modes).
