# Package cache extraction (TOCTOU)

`PkgExtract.tla`: charmi processes extracting the same package and commit into a shared package cache, and a
running charmi reading the installed tree.  compiler/ does not extract packages yet (`charmi fetch`, docs/tooling.md);
the code column names the retired compiler's `deps/trees.charmi`, whose protocol the new one must keep, fix included.

| Spec action | Code |
|---|---|
| `Marker(p)` | `deps/trees.charmi` `extract` 984-993 (`read_marker`, `marker_is`, `content_matches`) |
| `Exists(p)` | 997-1005: `final` exists but had no marker -> `Git.Fail` |
| `Build(p)` | 1007-1044: `.tmp-NAME-PID-N` dir, `make_tree`; marker written into tmp (`install_extracted_tree` 940-950) |
| `Install(p)` | 951 `rename(tmp, final)`, else adopt the winner when its marker matches (955-960) |
| `Read` | a running charmi reading `final` |

| Model | Result |
|---|---|
| `PkgExtract_fixed.cfg` | `ReadsWhole`, `NoSpuriousFail`, liveness `AllFinish` hold with the re-check fix |
| `PkgExtract.race.cfg` | **violated**, depth 7: `final` appears between the marker read and the exists check; the loser fails |

The tree is never visible partial (marker inside tmp, read-only, one rename).  The race is bug
`pkg-extract-concurrent-fail` (local, spurious build failure; no lock guards the cache).
