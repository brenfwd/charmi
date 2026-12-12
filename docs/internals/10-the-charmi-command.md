## The charmi command

`charmi` is charmc's binary under the language's name (`argv[0]` decides nothing).  cli.run dispatches the
tool's own commands first: the overview (no arguments, `-h`, `help`), `--version` (`--json`: cli.version_json),
`--licenses`, `help CMD` (cli.help_for), `new` / `init` (charmc/src/tools/scaffold.charmi), `doc`, `toolchain`, `target`,
`debug`, `gdb` / `lldb`, then run_tool (`query`, `package`, `man`, and `add` / `remove` / `tree` / `clean` of
charmc/src/tools/pkgcmd.charmi, which edit charmi.toml with build/manifest_edit.charmi) and `watch`; the compiler's commands
(cli.COMMANDS: `build|run|check|test|bench|fuzz` through parse_args, `fmt`, `audit`, `bindgen`, `fetch` / `update`,
`cache`, `code`, `daemon`; `lsp` and `explain` too) come last.  `fix`, `rename` and `move` only print a pointer to
`charmi code`.  usage.charmi holds the texts: OVERVIEW and one per build command
(BUILD_USAGE, RUN_USAGE, CHECK_USAGE, TEST_USAGE; usage_of / usage_line); a usage error prints the error and
cli.usage_hint (the usage line and ``run `charmi help CMD` ``).  A package's build passes a `Unit` (name, version,
`target/` path) down run_file / cmd_build / cmd_run / cmd_check to compile_with, which writes the status lines
(`Compiling` when the compile was not a cache hit, `Finished`; only when cli.shows_status: not `-q`, `--json`
or `--error-format=json`, and stderr a terminal (sys.is_terminal) or `-v`) or, with `--json`, the events of
build/events.charmi (`diagnostic` from the `Diagnostics` accessors in the human renderer's order, `artifact`,
`finished`) on stdout instead of rendering.  The caches are below `$XDG_CACHE_HOME/charmi` (buildcache.root_dir;
deps.package_cache_dir is its `pkg/`).  driver.default_stdlib takes `CHARMI_STDLIB`, else finds `std/` above the executable's real path.

Profiles: project.read_profiles reads the root manifest's `[profile.NAME]` tables into
`Manifest.profiles` (`ProfileSpec`: only the settings written; a dependency's are skipped) and checks every
`inherits`; project.resolve_profile walks the `inherits` chain to a built-in (`builtin_profile`: dev, release, small)
and applies the tables from there outward.  cli.apply_profile (run_args, before any compile; not with `--variants`)
picks the name (`--profile` / `--release`, else `-O2` release / `-Os` small, else dev), reads the manifest around
FILE or the working directory on diagnostics of its own, and writes the profile's settings into the CliArgs flags
that were not given (`level_given`, `debug_given`, `static_given`, `profile_leak`), so the driver and the build
cache see only flags; `profile_of` names `target/<profile>/`, the `Finished` line and the `--json` events.
`tree --json` is pkgcmd.tree's `json` mode: package_event / package_event_rest per node.

Workspaces: project.read_workspace_table reads `[workspace] members` / `exclude` into
`Manifest.ws_members` / `ws_exclude` (`is_workspace`); a dependency's table is skipped.  project.read_manifest of a
root manifest (not a dependency's) sets `Manifest.workspace`: its own directory for a root, else
project.find_workspace (workspace_above: walk up to the first `charmi.toml` with `[workspace]`, parse just that table
with workspace_patterns, match the package's path with member_matches / glob_segment; the reads go through
inputs.isfile / read_text so the build cache's input log sees them).  project.lock_dir (workspace ?? dir) is where
build/deps.charmi reads and writes `charmi.lock` (lockdir; path sources relative to it; keep_other_entries keeps the other
members' entries), where cli.target_path puts `target/`, and what driver.build_inputs and the language server list.
build/workspace.charmi turns a start directory into a `Workspace` (load: the root, the members in order, `here`; K0001 /
K0101 for bad members; a package on its own is a workspace of one) and answers `find`, `unknown_package` and
`is_program`.  cli.run_members (build / run / check / test without FILE) keeps today's path (one_member on ".")
unless `-p` / `--workspace` / `--exclude` were given or it runs at a virtual root, then runs run_package (start
directory = the member's) or cmd_test (the member's directory as `test DIR`) per member on diagnostics of its own,
with the test summary at the end.  cli.apply_profile reads the root manifest's profiles for a member.  pkgcmd.tree
loops tree_of over the selected members; pkgcmd.clean removes the root's `target/` (clean_members for `-p`).
scaffold.join_workspace appends a new package to the first `[workspace]` above with manifest_edit.add_member.

