## Command lines: `std.cli` (phase 11u, D-1800..D-1812)

A program's options are a plain struct; `cli.parse` reads them from the command line, prints `--help`, and reports
errors in the user's terms.  It returns a `cli.Parsed(T)`: linear, `deinit` frees what the options hold (a list's slice, the `--config` text), read it with `.get()`, a borrow of the `Parsed` (a view read from it cannot outlive `deinit`); options that hold none are `cli.parse(T, &env).into_plain()` (a compile error otherwise).  `@cli.arg(..)` (the struct `std.cli.arg`, an annotation, D-1760) adds what the field's name
and type cannot say:

```charmi
import std.cli

pub const Level = enum { Debug, Info, Warn }

@cli.arg("A small web server.")
const Config = struct {
    @cli.arg("Port to listen on", short = 'p', default = "8080", env = "PORT") pub port: Range(u16, 1, 65536),
    @cli.arg("Directory to serve", positional) pub root: []u8,
    @cli.arg("Log level", default = "info") pub level: Level,
    @cli.arg("Print every request", short = 'v') pub verbose: bool,
    @cli.arg("Seconds before an idle connection closes", value_name = "SECS") pub idle_timeout: ?u32,
}

pub fn main(env: Env) !void {
    defer env.finish()
    let cfg = cli.parse(Config, &env).into_plain()   // `--help` prints the help and exits 0; an error exits 2
    if cfg.root.len == 0 { cli.fail(Config, &env, "`--root` is empty") }
    ..
}
```

A value whose type cannot say what is valid is checked after `parse`; `cli.fail(T, &env, why)` rejects it the
way `parse` rejects its own (`error: WHY`, the usage line and the `--help` hint on stderr, exit 2).

* **Options.**  Each field is `--field-name` (`_` in the field is `-` on the command line; both are accepted).
  `bool` is a switch: `--verbose`, `--no-verbose`, `--verbose=false`.  Integers, `Range`s, `f32` / `f64`, `[]u8`,
  `time.Duration` (`90s`, `5m`, `1h30m`, `250ms`: numbers with units d, h, m, s, ms, us or µs, ns, summed) and
  payload-free enums take a value: `--port 80`, `--port=80`, `-p 80`, `-p80`; an enum by its variant name in kebab
  case, any case (`--level warn`, `DryRun` is `dry-run`).  `--` ends the options.  The last occurrence wins, except
  for lists and counts (below).  Short switches bundle: `-vx` is `-v -x`, and the last letter may take a value
  (`-vp 80`, `-vp80`); an unknown letter says which (`error: unknown option `-q` in `-vq``).
* **Lists** (backlog 39, 41): a field `[]T` of any value type above (`[]u8` itself is text, one value) collects every
  value, in order, and is empty when none is given.  As an option it may be repeated (`--tag a --tag b`, `-t a -t
  b`); with `env` or `default` and no flag it holds that one value.  As a positional it takes the rest of the
  positional words (operands), and must be the last positional:

  ```charmi
  @cli.arg("Run client operations in order")
  const Client = struct {
      @cli.arg("Cluster ports", positional) pub ports: []u8,
      @cli.arg("Operations: `put K V`, `get K`", positional) pub ops: [][]u8,   // client 7001,7002 put a 1 get a
      @cli.arg("Extra header", short = 'H') pub header: [][]u8,               // -H a -H b
      @cli.arg("Retry delays") pub retry: []time.Duration,                     // --retry 1s --retry 5s
  }
  ```
  The help shows `[ops]...` in the usage, `<ops>...` under Arguments and `--header <HEADER>...  [repeatable]`;
  zsh completion marks a list option repeatable (`'*--header'`) and completes operands as files.  Options may come
  between operands (`client 7001 put a -v 1`); after `--` every word is an operand (`client 7001 -- get -1`).  A second
  positional list, a positional after one, or a positional list beside a subcommand is C0005 at the field, saying
  which.  The slice is allocated on the process allocator and lives as long as the program (its words are views
  of argv, as above).
* **Counts**: `@cli.arg(count)` on an integer field counts a repeated switch: `-vvv`, `-v -v -v` and `--verbose
  --verbose --verbose` are all 3; 0 when not given.  `count` on a field that is not an integer is C0005, pointing at a
  list `[]T` to collect values instead.

  ```charmi
  @cli.arg("More output (repeat for more)", count, short = 'v') pub verbose: u8,   // -vv: 2
  ```
* **Help text**: a field's `///` doc comment, or `@cli.arg("..")`'s text, which wins over it.  An enum option whose variants have `///` docs lists them under the text, one `- debug: Verbose output`
  row per variant (D-3073); without variant docs the help ends `[possible values: debug, info]`.
* **`@cli.arg` parts** (all optional; one unnamed argument is the help text): `short = 'p'`, `long = "name"`,
  `env = "VAR"`, `default = "8080"` (written as on the command line, parsed like it; a default that does not read is C0005 at the field, D-3071), `missing = "default"` (the value of an option given
  bare, as the last word or before another option: argparse's `nargs="?"`; `--next` is `--next default`, `--next cur` and `--next=cur` give a value; the help
  shows `--next [<NEXT>]`; a single-valued option only, else C0005; std-gaps-2), `value_name = "N"` (the help's
  `<N>`), `positional` (positional, in field order; a bare name among the arguments is a `bool` part set to true, so `positional` means the same, D-3074), `flatten = true` with an optional `prefix = "log"` (a
  library's option group, below), `subcommand = true` (below), `count` (above).  `@cli.arg("..")` on the struct type is the program's (or
  subcommand's) description in `--help`.
* **Where a value comes from**: the command line, then `env`, then `default`, then `None` for a `?T` and `false` for
  a `bool`; a field with none of these is required (`error: `<root>` is required`).
* **Subcommands** are an enum whose variants carry each command's struct; the caller matches it exhaustively.  For
  global options beside them, a struct with `@cli.arg(subcommand = true) pub cmd: Command`:

  ```charmi
  @cli.arg("Serve a directory") const Serve = struct { @cli.arg("Port", short = 'p', default = "8080") pub port: u16 }
  @cli.arg("Convert a file") const Convert = struct { @cli.arg("Input", positional) pub input: []u8 }
  const Command = enum { Serve(Serve), Convert(Convert), Status }

  match cli.parse(Command, &env).into_plain() {
      .Serve(s) => serve(s.port),
      .Convert(c) => convert(c.input),
      .Status => status(),
  }
  ```
  `tool serve --help` prints `Serve`'s help; an error prints the usage line of the command it is in.  Global
  options go before the command word (`tool -v serve`); after it they are an error that says so.  A command is
  required unless the field is optional: `@cli.arg(subcommand) pub cmd: ?Command` is `None` when no command word is
  given (backlog 40), and the usage shows `[COMMAND]`:

  ```charmi
  const Opts = struct {
      @cli.arg(subcommand) pub cmd: ?Command,
  }

  let parsed = cli.parse(Opts, &env)   // `Client` has a list: `parsed` owns it
  defer parsed.deinit()
  match parsed.get().cmd {
      None => simulate(),          // `raft_kv` alone
      Some(.Serve(s)) => serve(s),
      Some(.Client(c)) => client(c),
  }
  ```
* **Library option groups, without globals.**  A library exports a struct of its options (`pub const LogFlags =
  struct { .. }`); a program composes it with `@cli.arg(flatten = true, prefix = "log") pub log: log.LogFlags` and passes
  `cfg.log` to the library.  Its options are `--log-level`, .. (without `prefix`, `--level`), listed under the group's
  own heading in `--help` (the group type's `@cli.arg("..")` text, else its name).  Groups nest.
* **Qualified names** (D-1808): every option also answers to `--<struct>.<option>`, the declaring struct's name as
  reflection gives it (`--LogFlags.level`, `--mylib.log.Flags.level` for a library's) plus its long name, whatever
  `prefix` its group has, `_` or `-` alike (`--LogFlags.log_file`); a switch's negation is `--LogFlags.no-verbose`.
  `--help` heads each group's options with it, except for a struct flattened twice under two prefixes, whose qualified
  names are one spelling for two options: its headings name the prefix (`Log (as `--a-<option>`)`), and an
  ambiguous `--Log.verbose` suggests `--a-verbose` or `--b-verbose`.  A `long` name or `prefix` holds only letters,
  digits, `-` and `_` (C0005 otherwise: `.` belongs to qualified names, and `:` or spaces break completion scripts).
* **Names are never picked silently**: when two option groups declare one name, the bare name is ambiguous: a C0006
  warning at the `cli.parse` call names both qualified spellings, and on the command line `--verbose` is "error:
  `--verbose` is ambiguous: did you mean `--Config.verbose` or `--LogFlags.verbose`?" while each qualified spelling
  works.  Two options no spelling tells apart (two fields of one struct with one name, a switch `x` and a field
  `no_x`, whose `--no-x` is the switch's, one group flattened twice without a `prefix`) and one short form twice are
  C0005 at compile time, naming the option.  `--help` and `-h` are
  the built-in help: a field named `help` or with `short = 'h'` is C0005 too.  A field type `cli.parse` cannot read
  (a struct that is not flattened, `?[]T`, ..) is C0005 naming `Struct.field: Type` and the supported types.
* **Errors** are values: `cli.try_parse(T, &argv, alloc)` with `argv: cli.Argv` (`words: [][]u8`, `words[0]` the program's
  name; `env: [][]u8` of `NAME=value` entries) returns `cli.Error!cli.Parsed(T)`.  `e.kind` is a `cli.Kind` (`Help`, `Unknown`, `MissingValue`,
  `Required`, `BadValue`, `UnknownCommand`, `MissingCommand`, `Unexpected`, `PrintConfig`, `Ambiguous`, `OutOfMemory`), `e.write_to(w)` prints one line in the
  user's terms, `e.exit_code()` is 0 for `Help`, else 2:

  ```charmi
  import std.cli.Argv

  let argv = Argv { words: &["srv", "--port", "70000", "site"], env: &[] }
  match cli.try_parse(Config, &argv, env.allocator()) {
      Ok(cfg) => { defer cfg.deinit(); run(cfg.get()) },
      Err(e) => e.write_to(dyn io.Writer(&mut out))?,   // `Kind.Help`: call `cli.write_help` instead
  }
  ```
  ```
  error: unknown option `--prot` (did you mean `--port`?)
  error: `--port 70000`: must be 1..65535
  error: `--level loud`: must be one of: debug, info, warn
  error: unknown command `serv` (did you mean `serve`?); commands: serve, convert, status
  ```
* `cli.write_help(T, prog, w)` and `cli.write_usage(T, prog, w)` write the help and the usage line;
  `cli.write_completions(T, prog, cli.Shell.Fish, w)` (also `.Bash`, `.Zsh`) a completion script: options with their
  help, short forms and enum values, subcommands (nested ones too) and their options, and `--no-x` for a switch that is on by default (D-3075); a program name that needs it is quoted (D-3072).  A program offers it as it likes, e.g. a
  `Completions(CompletionsArgs)` command whose struct has `@cli.arg(positional) pub shell: cli.Shell`.
  `cli.write_man(T, prog, w)` writes a troff man page (section 1: NAME, SYNOPSIS, OPTIONS by group, COMMANDS).
* A duration that is well formed but longer than `time.Duration` holds (`99999999999999999999d`) says so (D-3070).
* Small print: a `Range(T, lo, hi)` excludes `hi` (`Range(u16, 1, 65536)` is `1..65535` in messages); a word
  starting with `-` is an option (a negative positional number needs `--` first; an option's value may be `-5`);
  `bool` values are `true`/`false`/`1`/`0`/`yes`/`no`; an empty value is an error except for text.
* Values borrow the argument words: a `[]u8` field is a view of argv (alive for the whole program) or of the
  `Argv` given to `try_parse`.  Only a list's slice is allocated (above).
* **Sizes, paths and your own value types** (D-1811): `cli.ByteSize` reads `512`, `64k`, `2MiB`, `10MB` (a letter or
  `KiB` spelling is a power of 1024, `kB` / `MB` with a `B` and no `i` a power of 1000, case is ignored; `.bytes` is a
  `u64`), `cli.Path` any non-empty text (`.text`).  A struct or enum with `pub fn cli_parse(text: []u8) ?Self` is a
  value type too; `pub const CLI_EXPECTED: []u8` is what an error says ("must be a colour: red, green, blue or
  #rrggbb"; default "is not a valid `Color`") and `pub const CLI_VALUE_NAME: []u8` the help's `<COLOR>`.
* **Config files and `--print-config`** (D-1811): `@cli.arg(config = true)` on the program's struct adds `--config FILE`
  (TOML, read by `cli.parse`) and `--print-config`.  Layering is flag > env > config file > default.  Keys are the
  option as written without its dashes (`port`, `log-file` for `--log-file`); `[table]` headers and dotted keys work
  through `std.toml` (`toml.get(text, "log.level")`), which reads scalars only (bare words, numbers, quoted strings
  without escape translation; no arrays or inline tables).  `--print-config` prints `port = 9000  (env PORT)`,
  `level = debug  (config)`, `name = unset  (not set)` and exits 0.  Without `parse`: `cli.try_with_config(T, &argv, alloc)`
  with `argv: cli.ConfigArgv` (`words`, `env`, `config` text) and `cli.write_config(T, &argv, w)`.  `--config` and `--print-config` belong to the program's struct and go before a subcommand's word (after it: an
  error saying so); `--print-config` lists the program's options, not the chosen subcommand's, marks a value that does
  not read with `[invalid: ..]`, and a subcommand's option reads the same flat key as a
  top-level one (`[table]` keys for groups and commands are not read).  An unreadable
  file is "error: cannot read the config file `x`", status 2.
* **`parse_all`** (D-1812): `@cli.arg("..", all = true)` on a struct makes each field of a group type an option group
  without `@cli.arg(flatten = true)`; `cli.parse_all(App, &env)` is `parse` for it.  The groups are listed as fields: Charmi
  has no whole-program reflection to find every library's `Flags`, and a list in `App` is explicit.
* A list option in `--print-config` is `tag = [a, b]  (flag)`, a count `verbose = 2  (flag)`.

