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
