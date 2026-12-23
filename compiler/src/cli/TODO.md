# cli/: the command line

Layer 11.  Depends on: everything.  Milestone 1 (`check`, `build`, `run`, `fmt`, `help`, `version`), growing
with each tool.  Behaviour: `docs/tooling.md`, the `help` output the inventory records
(`compiler/inventory/std-contract.md` section 4), and the command-line suites.

## Design

- **One options model, on `std.cli`** (done).  `cli/options.charmi`: the program's struct `Charmi`, a subcommand
  enum `Command`, one struct per command, and the shared flag groups flattened into the commands that take them.
  Parsing, `help`, `help COMMAND`, the usage line and status of an error, shell completion scripts
  (`cli.write_completions`) and the manual page (`cli.write_man`) are generated from the structs.  An unknown
  command or flag is an error with the nearest names as help.
- **Flags are typed**: a flag's value is parsed into its type by the table (an enum of optimization levels, a
  size with suffixes, a target triple), and the command function receives a struct, never strings.
- **Environment**: variables are read by `project/` and reach commands as settings.  This directory reads none.
- `main`: builds the capabilities from the environment the standard library hands it, runs the command, maps
  the result to an exit status, and nothing else.

## Invariants

- No command function parses arguments or prints usage itself.
- Help text is wrapped to the terminal width and identical for the same table; the documentation's command
  reference is generated from the same table and checked by a test.
- Exit statuses are those the documentation lists; an internal error has its own status and prints how to
  report it.

## Acceptance

- The command-line behaviour suites (class a of the test inventory) that concern parsing, help and statuses.
- A test that every command and flag in the documentation's reference exists in the table and the reverse.
- Start-up cost: `charmi version` runs in under 5 ms.

## Flags

Every flag of the options model (`cli/options.charmi` and the command structs beside the code they run), one row
each; `compiler/tests/cli_flags.py` checks that the rows and the `@cli.arg` fields are the same set.  `--help` is
generated from the same structs.

- `--help`, `-h`: print the help of the program or of the command they follow (`std.cli`'s, every command).
- `--version`, `-V`: print the version (also `charmi version`).
- `--error-format`: how diagnostics print: `human`, `short` or `json`; check, build, run, test, fmt and bindgen
  (`human` or `short`).
- `--stdlib`: read the standard library from a directory; check, build, run, test and doc.
- `--features`, `--no-default-features`, `--all-features`: choose the package features (`--features A,B`,
  repeatable); check, build, run and test.
- `--option`: a package option `NAME=VALUE` (repeatable); check, build, run and test.
- `--no-cache`: read and write no cache entry.
- `--verify-cache`: compute again what the cache answered and fail on a difference, for every entry kind a stage used.
- `--explain-cache`: print per cache entry `cache: KIND NAME: hit` or `miss: WHY`.
- `--timings`: print on stderr where the compile's time went, stage by stage, slowest first (docs/tooling.md
  "Where the time goes"); `CHARMI_PHASE_TIMES=FILE` appends the stage times as a JSON line, `=-` prints the table.
- `--leak-check`: check for leaks; `--leak-check=all` also counts what the program never frees (the value only
  after `=`).
- `--release`, `--profile`: the profile of build, run and test.
- `--opt-level`, `-O`: the optimization level, `0`, `1`, `2`, `3` or `s` (`-O2`, `-Os`).
- `--backend`: `native` or `llvm`.
- `--debug`, `-g`: debug information.
- `--debug-prefix-map`: rewrite a path prefix in debug information, `FROM=TO` (repeatable).
- `--link-arg`: pass a word to the linker (repeatable).
- `--static`: link statically (always; the negated form is F0204, as `[build] static = false`).
- `--pie`: a position-independent executable (the default); its negated form is refused as not available
  yet (no fixed-address start without the start-up module).
- `--main-stack`, `--max-grow-stack`: stack sizes (`8M`); in the settings and the cache key, refused by build, run
  and test as not available yet until the stack stage (P0202, `--stack-report`) and the generated `main` take them.
- `--c-malloc`: `scudo` or `charmi`; `charmi` is refused as not available yet (`std.heap.cexport` is not added).
- `--emit-obj`: `build` writes the object file to the path and stops before the link.
- `--filter`: `test` runs only the tests whose module or name holds the text (repeatable); `check` and `test` take several files, each run on its own.
- `-j`, `--jobs`: `test` runs at most this many tests at once (one per processor by default); the output is in table order.
- `--no-run`: `test` builds the test executable (every module checked and linked) and runs none of its tests; `./x check` is the whole package's.
- `--stdio`, `--log-file`: `lsp` talks over standard input and output; `--log-file PATH` records each message.
- `--output`, `-o`: the output of build and test (the executable), doc (the site's directory) and bindgen (the module).
- `--check`: `fmt` writes nothing, prints a diff of each file that would change and exits 1.
- `--fix`: `lint` applies the findings' fixes and writes the files back.
- `--locked`, `--offline`, `--verify`, `--dry-run`, `--insecure-transports`: `charmi pkg` switches: change no lock,
  use only the cache, hash cached files again, write nothing, allow unencrypted git transports; `--dry-run` is also
  `cache clean`'s and `clean`'s, which only report what they would remove.
- `--lib`, `--name`, `--no-git`: `new` and `init`: a library instead of a program, the package's name, no git
  repository.
- `--package-cache`, `--manifest-dir`: `charmi pkg` directories: the package cache, the directory of `charmi.toml`.
- `--tag`, `--rev`, `--branch`: the reference `charmi pkg add` records for a git dependency.
- `--open`, `--private`, `--text`: `charmi doc` switches: show the page in a browser, include private items, write plain text.
- `--target`, `--clang-arg`, `--allow`, `--block`, `--link`, `--pub`: `charmi bindgen`: the target triple, an extra
  clang argument (repeatable), the declarations to bind and never to bind (regular expressions, repeatable), the
  library of `@link`, `pub` declarations.

## Gaps tests/unit skips

What tests/unit tests and this directory does not do yet: each row is skipped by `@gap` on the tests
that need it (tests/unit/gaps.py).  A row goes, with its decorators, when the work lands.
- gap: `--c-malloc`, `--leak-check`: the C allocator choice and its checks (F0105, a C `malloc` that collides)
- gap: `--emit-deps`: depfiles
- gap: `--emit-llvm`: the IR printer
- gap: `--emit-obj`: an object of a library (no `main`) and its usage errors
- gap: `--main-stack SIZE`
- gap: `--seal-report`
- gap: `--stack-report`, `--max-grow-stack`: stack reports
- gap: `--static`, `--no-static`: static linking flags
- gap: `--target T`: cross builds
- gap: `--threads N`
- gap: `--timings` names (phases, build hits, CHARMI_PHASE_TIMES)
- gap: `--valgrind`, `--sanitize`
- gap: `--variants`
- gap: `-I DIR`: extra source roots
- gap: `charmi fetch`, `--package-cache DIR`
- gap: `charmi package`
- gap: `charmi run` of several files
- gap: `charmi test --exact`
- gap: `charmi test --no-run`, `--timeout`
- gap: `charmi` usage text, memory statistics and IR options of tests/unit/test_codegen.py
