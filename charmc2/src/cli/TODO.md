# cli/: the command line

Layer 11.  Depends on: everything.  Milestone 1 (`check`, `build`, `run`, `fmt`, `help`, `version`), growing
with each tool.  Behaviour: `docs/tooling.md`, the `help` output the inventory records
(`charmc2/inventory/std-contract.md` section 4), and the command-line suites.

## Design

- **One options model, on `std.cli`** (done).  `cli/options.charmi`: the program's struct `Charmi`, a subcommand
  enum `Command`, one struct per command, and the shared flag groups flattened into the commands that take them.
  Parsing, `help`, `help COMMAND`, the usage line and status of an error, shell completion scripts
  (`cli.write_completions`) and the manual page (`cli.write_man`) are generated from the structs.  An unknown
  command or flag is an error with the nearest names as help.
- `charmc` and `charmi` are the same program; the name it is invoked by selects the default command set, as
  documented.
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
- Start-up cost: `charmc version` runs in under 5 ms.

## Flags

Every flag of the options model (`cli/options.charmi` and the command structs beside the code they run), one row
each; `charmc2/tests/cli_flags.py` checks that the rows and the `@cli.arg` fields are the same set.  `--help` is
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
- `--output`, `-o`: the output of build and test (the executable), doc (the site's directory) and bindgen (the module).
- `--check`: `fmt` writes nothing, prints a diff of each file that would change and exits 1.
- `--fix`: `lint` applies the findings' fixes and writes the files back.
- `--locked`, `--offline`, `--verify`, `--dry-run`, `--insecure-transports`: dependency-command switches: change no lock,
  use only the cache, hash cached files again, write nothing, allow unencrypted git transports; `--dry-run` is also
  `cache clean`'s, which only reports what it would remove.
- `--package-cache`, `--manifest-dir`: dependency-command directories: the package cache, the directory of `charmi.toml`.
- `--tag`, `--rev`, `--branch`: the reference `charmi add` records for a git dependency.
- `--open`, `--private`, `--text`: `charmi doc` switches: show the page in a browser, include private items, write plain text.
- `--target`, `--clang-arg`, `--allow`, `--block`, `--link`, `--pub`: `charmi bindgen`: the target triple, an extra
  clang argument (repeatable), the declarations to bind and never to bind (regular expressions, repeatable), the
  library of `@link`, `pub` declarations.
- `--allow-host`: a repository host that is private or local, besides `CHARMI_ALLOW_HOSTS` (`file` allows `file:` URLs); the
  dependency commands.
- `--package-cache`: also on check, build, run and test: where fetched dependencies are read.
- `--cache`: `clean` also empties the build cache.
- `--remove`: `cache verify` deletes the damaged entries it finds.
- `--json`: `query` writes a JSON array of package names.
- `--off`: `dev NAME --off` stops patching NAME.
- `--raw`: `man` prints the roff source.
- `--lib`, `--name`: `init` makes a library, or names the package.

## Rows left (command-line gap lane G2)

- `charmi debug modules|test-modules|hir|cir|cir-lowered|llvm-raw`: the views need a compile session (`driver/build`);
  they exit 70 today.  `tokens` and `ast` are written.
- `charmi man`: `std` has no terminal test, so the page is rendered with `man -l` unless `--raw`; piping needs `--raw`.
  It builds with `--emit-artifacts=DIR`, a flag lane G3 adds to `build`.
- `--locked-toolchain` and the warning of a pin that is not the running compiler (`project.pin` decides, `charmi
  toolchain show` prints it): the build does not call it yet.
- `charmi dev` writes `charmi.local.toml`; `driver/build/pkg.charmi` (`collect_manifests`) does not read its `[patch]` yet.
- `charmi query affected`: `--affected[=REV]` on build, check, run and test (`driver/test/TODO.md`) is not wired.
