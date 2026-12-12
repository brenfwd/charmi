# driver/pkg/: obtaining packages

Layer 8.  Depends on: `base`, `source`, `diag`, `project`, `driver/jobs`.  Milestone 6.
Behaviour: section 7.6 of the specification and the package chapter of `docs/`.

`project/` defines what a package graph *is* and selects versions as a pure function.  This directory performs
the effects around it.

## Owns

- The commands the documentation lists for packages: adding and removing dependencies, fetching, updating,
  vendoring, listing the tree, verifying.
- **Fetching** from the sources the specification allows (git repositories by tag, revision or branch; local
  paths; the registry form if one is documented), into the package cache; subdirectory packages; submodules as
  specified.
- **Integrity**: content hashes in the lock; a fetched tree that does not match is an error; the allowed-hosts
  and offline settings; size limits.
- **The lock file**: written through `project.Lock`; `--locked` and `--offline` semantics.
- **Auditing** hooks: licences and the unsafe audit of dependencies as the documentation describes
  (`audit/` does the analysis; this directory supplies the package set).
- Network access uses the standard library's client with the platform's certificate store as the
  documentation says; nothing here implements a protocol or cryptography itself.

## Invariants

- With a lock file and a filled package cache, no command touches the network.
- The same lock gives the same package cache contents on every machine (content-addressed).

## Acceptance

- The package command suites of the test inventory, which run against local git repositories and need no
  external network.
- Failure tests: a tampered package, a moved tag, an unreachable host with and without `--offline`, a
  dependency cycle, a version conflict, each with the documented diagnostic.
