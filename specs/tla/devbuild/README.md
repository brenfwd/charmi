# Dev compiler freshness

`DevBuild.tla`: `tools/coord/devbuild.sh` writing `build/dev/charmc` and its stamp `build/dev/charmc.src`, against
`stale_source` (tools/xcli/common.py), which `./x test` (`ensure_test_charmc`), `./x try` and the probes use to
decide whether the dev compiler is this tree's or must be rebuilt.

| Spec | Code |
|---|---|
| `Edit` | an uncommitted edit under charmc/src (content and mtime change, the git index does not) |
| `Checkout` | a reset / checkout (a queue worktree moved to another merge): content, index, mtimes |
| `Start` | devbuild.sh:16 `src_key=$(git ls-files -s -- charmc/src \| sha256sum)` (the index, not the files) |
| `Read` | devbuild.sh:60 the compile reading charmc/src |
| `MvBin`, `MvStamp` | devbuild.sh:63, :64: two separate renames; `mv` keeps the link-time mtime |
| `Crash` | a kill anywhere (the trap removes only the run directory) |
| `Current` | common.py:54 `stale_source` is None: stamp key = `source_key` and no `.charmi` newer than the binary |

Invariant `CurrentIsFresh`: a compiler judged current was built from the tree as it is.

- `DevBuild.mid-edit.cfg` (one run) fails: an edit after the compile read the file but before the link is older
  than the binary, and the index key does not see it (bug `devbuild-mid-compile-edit`).
- `DevBuild.concurrent.cfg` (two runs, binary dated at its run's start, i.e. with the first bug fixed) passes
  (8177 states): interleaved renames can pair A's binary with B's stamp, but A's start-dated binary is then older
  than B's checkout, so the mtime test rejects it.  A crash between the two renames is safe (an old stamp reads as stale).
  The fix for the first bug (date the binary at the run's start, e.g. `touch -r` a file made before the compile) is
  what makes concurrent runs safe; the stamp-binary tear is not a bug on its own.
