# cli/: the command line

Layer 11.  Depends on: everything.  Milestone 1 (`check`, `build`, `run`, `fmt`, `help`, `version`), growing
with each tool.  Behaviour: `docs/tooling.md`, the `help` output the inventory records
(`charmc2/inventory/std-contract.md` section 4), and the command-line suites.

## Design

- **One command table.**  Each command and subcommand is an entry: name, aliases, summary, its flags (name,
  value type, default, help, whether repeatable), positional arguments, and the function that runs it.  Parsing,
  `help`, `help COMMAND`, shell completion scripts and the manual pages are generated from the table.
  An unknown command or flag is an error with the nearest names as help.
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

Every flag `args.charmi` accepts, one row each; `charmc2/tests/cli_flags.py` checks the rows, the parser and the `HELP`
text of `run.charmi` are the same set (`--leak-check=all` and `--flag=VALUE` forms are the flag's).

- `--help`, `-h`: print the help text.
- `--version`, `-V`: print the version.
- `--error-format`: how diagnostics print: `human`, `short` or `json`; every command.
- `--stdlib`: read the standard library from a directory; every command.
- `--features`, `--no-default-features`, `--all-features`: choose the package features; every command.
- `--option`: a package option `NAME=VALUE` (repeatable); every command.
- `--no-cache`: read and write no cache entry.
- `--verify-cache`: compute again what the cache answered and fail on a difference, for every entry kind a stage used.
- `--explain-cache`: print per cache entry `cache: KIND NAME: hit` or `miss: WHY`.
- `--leak-check`: check for leaks; `--leak-check=all` also counts what the program never frees.
- `--release`, `--profile`, `-O0`, `-O1`, `-O2`, `-O3`, `-Os`: the profile and optimization level of build, run and test.
- `--backend`: `native` or `llvm`.
- `-g`: debug information.
- `--debug-prefix-map`: rewrite a path prefix in debug information (repeatable).
- `--link-arg`: pass a word to the linker (repeatable).
- `-o`: the output file of build and test.
- `--check`: `fmt` writes nothing, prints a diff of each file that would change and exits 1.
- `--fix`: `lint` applies the findings' fixes and writes the files back.
- `--locked`, `--offline`, `--verify`, `--dry-run`, `--insecure-transports`: `charmi pkg` switches: change no lock, use only the cache, hash cached files again, write nothing, allow unencrypted git transports.
- `--package-cache`, `--manifest-dir`: `charmi pkg` directories: the package cache, the directory of `charmi.toml`.
- `--tag`, `--rev`, `--branch`: the reference `charmi pkg add` records for a git dependency.
- `--open`, `--private`, `--text`: `charmi doc` switches: show the page in a browser, include private items, write plain text.
- `--dry-run`: `cache clean` only reports what it would remove.
