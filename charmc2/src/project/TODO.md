# project/: the package model, as data

Layer 2.  Depends on: `base`, `source`, `diag`.  Milestone 1 (single package and the standard library), 6 (the
rest).  What a project is comes from section 7.6 of the specification and from `docs/` (the tooling and package
chapters); this directory turns the files that describe a project into values.  It performs no network access
and runs nothing: fetching and building are `driver/`'s.

## Surface

- `Manifest`: the parsed `charmi.toml`: every table and key the documentation defines (package identity and
  version, dependencies in each form, features and options, profiles, build settings, lints, formatter
  settings, audit settings, binaries, tests, steps and generators, distribution and service settings).  Unknown
  keys and wrong types are diagnostics with a span in the manifest.  The TOML reader is `std`'s.
- `Lock`: the lock file, read and written byte-stably.
- `Workspace`: the root manifest and its members.
- `PackageGraph`: packages and edges after version selection, given the manifests and the lock (selection itself
  is a pure function here; obtaining the manifests of remote packages is the driver's job).
- `SourceRoots`: for a package, where its modules are found (its source directory, each dependency by its
  reverse-DNS identity, the standard library, extra roots from the command line), in lookup order.
- `Settings`: the resolved configuration for one compile: profile after inheritance and command-line overrides,
  target, features and option values, lint levels.  Its `fingerprint()` is what the cache keys builds with.
- The user configuration file (`~/.config/charmi/config.toml`) and the environment variables the documentation
  lists, each read in one place and turned into `Settings`.

## Invariants

- Every environment variable and configuration key the tools honour is read here and nowhere else, and is
  listed in one table that `charmi help env` prints.
- Parsing the same bytes gives the same values and the same diagnostics; nothing depends on the directory the
  project is in.

## Acceptance

- Fixture manifests (valid and invalid) with expected values and diagnostics, covering every key the
  documentation and the inventory of manifests in the repository mention.
- Every `charmi.toml` in the repository parses without a diagnostic.
- Version-selection fixtures from the specification's examples.
- The reject cases of the manifest family report their codes.
