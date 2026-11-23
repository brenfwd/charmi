# Modules and packages

## The rule

See spec 7.6 for syntax; this document is why it looks the way it does.

- **One file is one module, and the directory tree is the module path.**  A module's path is its file path under a
  source root, `/` becoming `.` and `.charmi` dropped: `src/net/http/client.charmi` is `net.http.client`.  A directory
  is a package, never a module; `mod.charmi` is an ordinary module named `mod`.  A module and a package may share a
  name (`net.charmi` beside `net/`).
- **Every import is absolute.**  There is no relative import.  Forms: the module, the module `as` another name, one
  `pub` item, every `pub` item (`.*`), every module of a package.  Two single-item imports of one name are an error,
  a single-item import shadows an on-demand one, and a name supplied by two on-demand imports is an error only where
  it is used.
- **Search order.**  The package's own source roots, then `[source] path` entries, then `-I` roots, then the
  dependencies' roots, then `std`.  No environment variable adds to the path.  A file reached through overlapping
  roots is still one module, and a file under std's directory counts as std for `pub(package)` however it is reached.
- **Visibility has three levels.**  Private to the module (default), `pub(package)` (every module in the same
  directory, taken literally: two files are one package iff they share a directory), and `pub`.  Packages do not nest:
  `net.http` sees nothing `pub(package)` of `net`.  The standard library is one package for `pub(package)`.  Linear
  destructuring follows the same ladder: `destructure` in the module, `pub(package) destructure`, `pub destructure`.
- **The `package` line is optional** and, when present, must equal the file's directory (`N0202`).
- **Cycles are allowed.**  Modules may import each other and the entry module.  Sema checks all modules as one
  program in phases (constants, then recursive-type and size checks, then signatures, then bodies), so only a cycle in
  constant evaluation (`T0002`) or in by-value types (`T0502`) is an error.
- **Only the entry module's `main` is the program's `main`**, and `main` must be `pub`.
- **A package is a directory with `charmi.toml`.**  Without one, the input file's directory is the source root.
- **Dependencies** are listed in `[dependencies]` by path or git, with a registry form `"ID@VERSION"`.  The key is the
  short local name used in code (`import http.client`); the package's identity is a reverse-DNS id
  (`org.charmi.http`), spellable in an import too (`import com.baz.util.flags`).  A package sees its own roots, its
  direct dependencies and `std`; `[dev-dependencies]` are visible only under `tests/`.  `import util` of a dependency
  `util` whose root holds `util.charmi` is that module, not "`util` is a package" (`N0201`).
- **Dependency collisions are errors, not precedence.**  A dependency whose name equals a top-level module of another
  root, or whose root overlaps another root, is `K0101`.  The one precedence left is warned: a local module that
  shadows a dependency's reverse-DNS id wins with `N0205`, whose help imports through the key.
- **The lock records the choice.**  Versions are selected by minimal version selection over semver tags, pinned
  `rev`/`tag`/`branch` dependencies included.  `charmi.lock` keeps what was chosen, so a new upstream tag never moves a
  build; `charmi update` moves it, never across a major version; `--locked` refuses a build that would change it.  A
  tag that moved upstream is `K0204`: the locked commit stays.  A build checks the locked content hash.
- **Dependencies are fetched without running anything**: git runs with `GIT_*` removed and no system or global
  config, an extraction reads raw blobs (no checkout, no `.gitattributes` filters; symlinks and submodules refused),
  and the package cache is never evicted.
- **`@embed_file` is confined to its package directory** (a dependency's to its own checkout), and `c_sources` paths
  must stay inside the package (`K0004`).

## Why

**Absolute imports from a tree** are the Java rule, chosen over Rust's `mod` declarations and Python's relative
imports because the path of a module is derivable from its file name alone: a tool (formatter, language server, `grep`)
needs no parse to map a name to a file, and moving a file is the same edit as renaming its module.  The removed forms
(`./util`, a directory's `mod.charmi`) each gave one module a second spelling.

**Cycles are allowed** (as in Zig) because checking every module in phases needs no extra rule for them.  The
remaining errors are the ones that are cycles in meaning:
a constant defined by itself and a type containing itself by value.

**`pub(package)` by directory, literally**, because the directory is the unit people already reason about, and it
needs no declaration: a package split over two roots (`src/net/`, `vendor/net/`) is two packages, so a vendored root
cannot reach into internals by mirroring a directory path.  Making std one package lets its subpackages share
internal helpers (a token that only std can mint) without making them public and forgeable.

**Reverse-DNS ids with short local names** separate two jobs.  Identity must be globally unique from the first
release and verifiable at publish (a DNS record for a domain, the account for a hosted namespace such as
`io.github.*`, as on Maven Central); code needs short, local, renameable names (Go-style).  The key is the name in
code, so two dependencies that clash are fixed by renaming a key.

**A library's `import NAME` is its module `NAME`** (Rust's `use util;`, Swift's `import Util`).  The alternative, a
special file such as `lib.charmi`, makes a file name carry meaning that has to be learned.

**The lock is a cache of the choice**, not a second source of truth: the manifest says what is acceptable, the lock
what was picked, and an explicit command is the only thing that moves it.  Trust is on first use, with the content
hash enforced on every build.

**No search path in the environment**, because it makes a build depend on something invisible in the repository.
(The cache directory is the exception, and harmless: package-cache files are hashed against the lock, and the build
cache never changes a result.)

**Packages confine their files** so that a dependency's `@embed_file` reads its own checkout, never the root's
files.

## Alternatives rejected

- **Declared module trees** (`mod foo;`): a second place the structure lives, and a file that exists but is not
  declared is silently ignored.
- **Relative imports**: two spellings per module, and a move changes importers.
- **Flat registry names**: not globally unique from the first release; ids with local keys replace them.
- **First root wins for dependency name collisions**: a dependency silently shadowed by a local file.
- **A special `import @com.baz.util`** form for ids: it cannot clash, but is one more spelling to learn; the normal
  form plus the `N0205` shadowing rule covers it.
- **`update` rewriting the manifest** (Go's `get -u`): the manifest would change under the user's hands.  The lock
  is already the place that says what was built.

## What would change the answer

- A registry whose ids cannot be verified at publish would need a different identity story.
- If directory-literal `pub(package)` forces packages too coarse for large monorepos, a second visibility level (a
  named group) would be added, not nesting.
