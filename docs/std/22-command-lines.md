## Command lines: `std.cli`

A program's options are a plain struct; `cli.parse` reads them from the command line, prints `--help`, and reports
errors in the user's terms.  It returns a `cli.Parsed(T)`: linear, `deinit` frees what the options hold (a list's slice, the `--config` text), read it with `.get()`, a borrow of the `Parsed` (a view read from it cannot outlive `deinit`); options that hold none are `cli.parse(T, env).into_plain()` (a compile error otherwise).  `@cli.arg(..)` (the struct `std.cli.arg`, an annotation) adds what the field's name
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

pub fn main(env: &Env) !void {
    let cfg = cli.parse(Config, env).into_plain()   // `--help` prints the help and exits 0; an error exits 2
    if cfg.root.len == 0 { cli.fail(Config, env, "`--root` is empty") }
    env.stdout().println("serving {} on port {}", cfg.root, cfg.port)?
}
```

A value whose type cannot say what is valid is checked after `parse`; `cli.fail(T, env, why)` rejects it the
way `parse` rejects its own (`error: WHY`, the usage line and the `--help` hint on stderr, exit 2).

* **Options.**  Each field is `--field-name` (`_` in the field is `-` on the command line; both are accepted).
  `bool` is a switch: `--verbose`, `--no-verbose`, `--verbose=false`.  Integers, `Range`s, `f32` / `f64`, `[]u8`,
  `time.Duration` (`90s`, `5m`, `1h30m`, `250ms`: numbers with units d, h, m, s, ms, us or µs, ns, summed) and
  payload-free enums take a value: `--port 80`, `--port=80`, `-p 80`, `-p80`; an enum by its variant name in kebab
  case, any case (`--level warn`, `DryRun` is `dry-run`).  `--` ends the options.  The last occurrence wins, except
  for lists and counts (below).  Short switches bundle: `-vx` is `-v -x`, and the last letter may take a value
  (`-vp 80`, `-vp80`); an unknown letter says which (`error: unknown option `-q` in `-vq``).
* **Lists**: a field `[]T` of any value type above (`[]u8` itself is text, one value) collects every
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

  Two parts place a positional list's words.  `@cli.arg(positional, last)` takes the words after `--` and only
  them (clap's `last`): `run [FILE] [-- ARGS]...` reads `run a.charmi -- x -y` and `run -- x` (no FILE), and a
  word before `--` past the other positionals is "unexpected argument `x`: the arguments after the command's own
  go after `--`".  `@cli.arg(positional, remainder)` makes every word from the list's first on its, options too
  (argparse's `REMAINDER`): `code VERB [ARGS]...` reads `code rename a b --dry-run` and hands the verb's own
  options to its table.  Either on anything but a positional list, or both on one, is C0005.

  ```charmi
  @cli.arg("Build FILE and run it") const Run = struct {
      @cli.arg("File", positional) pub file: ?[]u8,
      @cli.arg("The program's arguments", positional, last) pub args: [][]u8,     // run a.charmi -- x -y
      @cli.arg("Check leaks", require_equals, missing = "on") pub leak_check: ?Leak, // --leak-check[=all]
  }
  ```
* **Counts**: `@cli.arg(count)` on an integer field counts a repeated switch: `-vvv`, `-v -v -v` and `--verbose
  --verbose --verbose` are all 3; 0 when not given.  `count` on a field that is not an integer is C0005, pointing at a
  list `[]T` to collect values instead.

  ```charmi
  @cli.arg("More output (repeat for more)", count, short = 'v') pub verbose: u8,   // -vv: 2
  ```
* **Help text**: a field's `///` doc comment, or `@cli.arg("..")`'s text, which wins over it.  An enum option whose variants have `///` docs lists them under the text, one `- debug: Verbose output`
  row per variant; without variant docs the help ends `[possible values: debug, info]`.
* **`@cli.arg` parts** (all optional; one unnamed argument is the help text): `short = 'p'`, `long = "name"`,
  `env = "VAR"`, `default = "8080"` (written as on the command line, parsed like it; a default that does not read is C0005 at the field), `missing = "default"` (the value of an option given
  bare, as the last word or before another option: argparse's `nargs="?"`; `--next` is `--next default`, `--next cur` and `--next=cur` give a value; the help
  shows `--next [<NEXT>]`; a single-valued option only, else C0005), `require_equals` beside `missing` (the value
  only after `=`: `--leak-check` is `missing`, `--leak-check=all` a value, and `--leak-check a.charmi` leaves
  `a.charmi` a positional word; the help shows `--leak-check[=<LEAK-CHECK>]`; clap's `require_equals`), `value_name = "N"` (the help's
  `<N>`), `positional` (positional, in field order; a bare name among the arguments is a `bool` part set to true, so `positional` means the same), `flatten = true` with an optional `prefix = "log"` (a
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

  match cli.parse(Command, env).into_plain() {
      .Serve(s) => serve(s.port),
      .Convert(c) => convert(c.input),
      .Status => status(),
  }
  ```
  `tool serve --help` prints `Serve`'s help; an error prints the usage line of the command it is in.  Global
  options go before the command word (`tool -v serve`); after it they are an error that says so.  A command is
  required unless the field is optional: `@cli.arg(subcommand) pub cmd: ?Command` is `None` when no command word is
  given, and the usage shows `[COMMAND]`:

  ```charmi
  const Opts = struct {
      @cli.arg(subcommand) pub cmd: ?Command,
  }

  let parsed = cli.parse(Opts, env)   // `Client` has a list: `parsed` owns it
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
* **Qualified names**: every option also answers to `--<struct>.<option>`, the declaring struct's name as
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
  the built-in help, and so is the command word `help`: `prog help CMD..` prints what `prog CMD.. --help` does (the usage line
  names every command word on the way: `usage: prog pkg add ..`), and a command without options is listed with its
  variant's `@cli.arg("..")` text or doc comment; a
  field named `help` or with `short = 'h'` is C0005 too.  A field type `cli.parse` cannot read
  (a struct that is not flattened, `?[]T`, ..) is C0005 naming `Struct.field: Type` and the supported types.
* **Errors** are values: `cli.try_parse(T, &argv, alloc)` with `argv: cli.Argv` (`words: [][]u8`, `words[0]` the program's
  name; `env: [][]u8` of `NAME=value` entries) returns `cli.Error!cli.Parsed(T)`; `cli.try_parse_from(T, alloc,
  words)` is the same for words alone (no environment), the form of a test, and in a test `cli.expect_parsed(T, alloc, words)` and
  `cli.expect_refused(T, alloc, words, kind)` (refused with an error of that kind) fail the test otherwise.  `e.kind` is a `cli.Kind` (`Help`, `Unknown`, `MissingValue`,
  `Required`, `BadValue`, `UnknownCommand`, `MissingCommand`, `Unexpected`, `PrintConfig`, `Ambiguous`, `OutOfMemory`, and for `@cli.app` structs `InvalidFlag`, `UnknownKey`, `PerInstance`), `e.write_to(w)` prints one line in the
  user's terms, `e.exit_code()` is 0 for `Help`, else 2; `cli.report(T, &argv, &e, env)` prints what `parse` would (the help of
  the command the words name on stdout, or the error, its usage line and the `--help` hint on stderr) and returns
  that status, for a `main` that returns its status instead of exiting:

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
  help, short forms and enum values, subcommands (nested ones too) and their options, and `--no-x` for a switch that is on by default; a program name that needs it is quoted.  A program offers it as it likes, e.g. a
  `Completions(CompletionsArgs)` command whose struct has `@cli.arg(positional) pub shell: cli.Shell`.
  `cli.write_man(T, prog, w)` writes a troff man page (section 1: NAME, SYNOPSIS, OPTIONS by group, COMMANDS).  `cli.man_text(T, prog)` and `cli.completions_text(T, prog, shell)` give the same texts as compile-time constants; inside a package, `charmi package` emits the man page and the bash, zsh and fish completions of the program's struct itself.  `cli.default_config(T)` / `cli.write_default_config(T, w)` render the documented default TOML file of an `@cli.app` struct.
* A duration that is well formed but longer than `time.Duration` holds (`99999999999999999999d`) says so.
* Small print: a `Range(T, lo, hi)` excludes `hi` (`Range(u16, 1, 65536)` is `1..65535` in messages); a word
  starting with `-` is an option (a negative positional number needs `--` first; an option's value may be `-5`);
  `bool` values are `true`/`false`/`1`/`0`/`yes`/`no`; an empty value is an error except for text.
* Values borrow the argument words: a `[]u8` field is a view of argv (alive for the whole program) or of the
  `Argv` given to `try_parse`.  Only a list's slice is allocated (above).
* **Sizes, paths and your own value types**: `cli.ByteSize` reads `512`, `64k`, `2MiB`, `10MB` (a letter or
  `KiB` spelling is a power of 1024, `kB` / `MB` with a `B` and no `i` a power of 1000, case is ignored; `.bytes` is a
  `u64`), `cli.Path` any non-empty text (`.text`).  A struct or enum with `pub fn cli_parse(text: []u8) ?Self` is a
  value type too; `pub const CLI_EXPECTED: []u8` is what an error says ("must be a colour: red, green, blue or
  #rrggbb"; default "is not a valid `Color`") and `pub const CLI_VALUE_NAME: []u8` the help's `<COLOR>`.
* **Config files and `--print-config`**: `@cli.arg(config = true)` on the program's struct adds `--config FILE`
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
* **`parse_all`**: `@cli.arg("..", all = true)` on a struct makes each field of a group type an option group
  without `@cli.arg(flatten = true)`; `cli.parse_all(App, env)` is `parse` for it.  The groups are listed as fields: Charmi
  has no whole-program reflection to find every library's `Flags`, and a list in `App` is explicit.
* A list option in `--print-config` is `tag = [a, b]  (flag)`, a count `verbose = 2  (flag)`.

### Settings: `@cli.app`

A program's settings are declared once.  `@cli.app` on the program's struct (instead of `@cli.arg`) makes every field
a flag, an environment variable and a key of a config file; the program never asks which one a value came from
(examples/cli_app).

```charmi
import std.cli
import std.time.Duration

const Tls = struct {
    /// PEM certificate chain.
    pub cert: ?cli.Path,
    /// PEM private key.
    @cli.arg(secret) pub key: ?cli.Path,                   // file and env only; [REDACTED] when printed
}

@cli.app("Ring a doorbell over HTTP.")                     // doorbell.toml, DOORBELL_*, --config, --print-config
const Doorbell = struct {
    @cli.arg("Address to listen on", short = 'l', default = "0.0.0.0:8080") pub listen: []u8,
    @cli.arg("How long a ring is remembered", default = "7d") pub keep: Duration,
    pub peers: [][]u8,                                     // --peers a --peers b, peers = ["a", "b"], DOORBELL_PEERS=a,b
    pub tls: Tls,                                          // the file's [tls] table, --tls-cert, DOORBELL_TLS_CERT
    pub token: ?cli.Secret,                                // a secret by its type
    @cli.arg("Check the settings and exit", no_file) pub check: bool,
}

pub fn main(env: &Env) !void {
    let app = cli.parse(Doorbell, env)                    // errors at the file's line or the variable
    defer app.deinit()
    let s = app.get()                                      // &Doorbell
    if s.token is Some(t) { env.println("token: {} bytes", t.expose().len) }
    env.println("listening on {}", s.listen)
}
```

* **Names.**  The program's name is the struct's name in kebab case (`Doorbell` is `doorbell`) or `@cli.app(name =
  "..")`.  The file is `NAME.toml` (`file = "rules"`: `rules.toml`); a variable is the prefix (the name in upper snake
  case, or `env_prefix = "DB"`), `_`, and the key in upper snake case: `--tls-cert` is `DOORBELL_TLS_CERT`, `env =
  "PORT"` replaces it.  A key is the option without its dashes.
* **Tables.**  A struct field of the `@cli.app` struct without an annotation is a table: `pub tls: Tls` reads
  `[tls] cert`, `--tls-cert` and `DOORBELL_TLS_CERT`.  A struct inside `Tls` needs `@cli.arg(flatten, prefix =
  "client")`: its options are `--client-..`, flat keys `client-..` in `[tls]`.  A `@cli.arg(flatten, prefix = "log")`
  group of the program's struct stays flat too (`log-level`), a `@cli.arg(flatten, prefix = "log")` group stays flat (`log-level`).
* **Precedence**: flag > environment variable > config file > `default` > `None` / `false`.  Lists replace, never
  merge: a flag `--peers a` replaces the file's `peers`, which is a TOML array; a list variable is comma-separated.
  A required setting's error says every place it can be given.
* **Where the file is**: the first of `--config FILE`, `$NAME_CONFIG`, `$XDG_CONFIG_HOME/NAME/NAME.toml` (else
  `~/.config/NAME/NAME.toml`), `<exe>/../etc/NAME/NAME.toml` and `/etc/NAME/NAME.toml` that exists.  The binary
  finds its file without knowing its install prefix: one build serves `/usr`, `/usr/local` and an archive unpacked
  into `/opt`.  None is fine; a file named by `--config` or `$NAME_CONFIG` that cannot be read is an error.
  `@cli.app(config_flag = "config-file")` renames the flag and its variable (`--config-file`, `$NAME_CONFIG_FILE`),
  for a program with a setting called `config`.  A field whose flag is a generated one (`--config`, `--print-config`,
  `--help`) is a compile error at the field that says so.
* **`--set KEY=VALUE`** (also `--set=KEY=VALUE`) gives a setting by its config-file key, dotted into a nested
  struct (`--set tls.cert=/c.pem`): flag > `--set` > env > file > default, the last `--set` of a key wins, a list is
  `--set 'tags=[a, b]'`, and `--print-config` shows `(--set)`.  A key no setting has is an error naming the nearest
  (`unknown setting `tls.cret` in `--set` (did you mean `tls.cert`?)`); so is a word with no `=`.  A secret or
  `no_flag` setting is refused as for its flag.
* **Malformed lines.**  A line of the file that is not `key = value` (`port 25566`, a `[table` without `]`) is
  `error[CF013]` at its line with the fix as help (write `port = 25566`), status 78, never skipped.
* **Per field**: `no_file` (a flag and variable, never a key: `--check`), `no_flag` (the file and the environment
  only: a long policy), `no_env` (no variable), `secret`, `non_empty` (rejects `""` with "must not be empty").
  Write boolean modifiers bare before keyword arguments (`@cli.arg("..", non_empty, default = "x")`) or named
  (`@cli.arg("..", default = "x", non_empty = true)`) in any order.
* **Secrets.**  `@cli.arg(secret)`, or a field whose type is itself secret (`cli.Secret`, a `distinct(.secret)`
  integer: any type with `NO_FORMAT`), is read from the file and the environment only: as a flag it is an error (`ps` would show it).
  `--print-config` and errors show `[REDACTED]`, and the error at a secret's line leaves the line out.  `cli.Secret`
  holds the text: `s.to_secret_bytes(alloc)` (or `cli.Secret.into_bytes(alloc, opts.key)` for `?cli.Secret`) copies it
  directly into a `SecretBytes` wiped on release without calling `expose()`; `s.expose()` borrows the bytes directly
  and `s.len()` gives the length.  A secret with a variable is read from a **systemd credential** first
  (flag > credential > variable > file > default): `$CREDENTIALS_DIRECTORY/NAME`, NAME the variable in lower case
  (`env = "UPSTREAM_API_KEY"` is `upstream_api_key`), else `APP.NAME` with the variable's `PREFIX_` left out
  (`PANTRY_TOKEN` is `pantry.token`; `ImportCredential=pantry.*` keeps the prefix).  One trailing newline is not
  part of it.  A credential that is not there falls through to the variable quietly; an empty or unreadable one is
  an error naming it (status 78).  `--print-config` says `credential pantry.token`.  Never a `.env` the
  program reads.
* **Unknown names.**  A key no field reads is an error at its line with the nearest known key; `@cli.app(open)` makes
  it a warning (a file shared with a newer version).  A key of a `no_file` field says so.  An unknown `NAME_*`
  variable is a warning with the nearest known one (the environment is shared with other programs).
* **Errors** point at the source of the value: a flag's error is a usage error (status 2, with the usage line); a
  bad value from the file is shown at its line and column, one from a variable with the variable, and both end the
  program with status 78 (`cli.CONFIG_EXIT`, sysexits' `EX_CONFIG`).

```
error: `--keep a week`: must be a duration such as 90s, 5m, 1h30m or 250ms (units d, h, m, s, ms, us or µs, ns) (from the config file, key `keep`)
 --> /etc/doorbell/doorbell.toml:4:8
  |
4 | keep = "a week"
  |        ^^^^^^^^
```

* **`--print-config`** prints each setting, its value and its source: `flag`, `env DOORBELL_KEEP`,
  `/etc/doorbell/doorbell.toml:4`, `default`, `not set`.  `--help` lists each flag with its `[env: ..]` and, under
  "Settings only in the file or the environment", the `no_flag` and secret ones by their key.
* **Tests** use `cli.try_with_config(T, &argv, alloc)` with `cli.ConfigArgv` (the file's text in `config`):
  precedence, unknown keys (`Kind.UnknownKey`) and a flag given for a secret (`Kind.InvalidFlag`) are the same there.
  A `BadValue` error's `hint` is where the value came from (`env NAME`, `file KEY`, `default`); the file's line and
  column are added by `parse` only.  `write_config` works after a failed parse too and marks a bad value
  `[invalid: ..]`.
* **Mistakes in the annotation**: a misspelt flag (`@cli.app(opne)`) is T0701 at the name with "did you mean
  `open`?".

Compared with other languages: Rust needs clap (`#[arg(env)]`) plus figment or config-rs with a second struct and a
merge; Go's cobra+viper binds each flag to a key by hand (`viper.BindPFlag`) and reads `.env`-style files the
program ships; Swift's ArgumentParser has no file or variables at all.  Here the struct is the schema of all three,
generated at compile time, with one precedence and errors at the token.

`cli.write_man` of an `@cli.app` struct has ENVIRONMENT (each variable, a secret's two credential names beside it)
and FILES (the config search order, `$CREDENTIALS_DIRECTORY/`).  `Parsed(T).config_path()` returns the resolved
config file path (`?[]u8`) — or the default candidate path when no file existed at startup, so a watcher can pick up a
file created later.

#### Instances: `@cli.app(instances)`

Many configured copies of one program on one host (two game worlds, a staging and a production API) are one word:

```charmi
@cli.app(instances)                     // --instance NAME|./PATH, DOORBELL_INSTANCE; no --config
pub const Doorbell = struct {
    @cli.arg("Address to listen on", per_instance) pub listen: []u8,   // never in the shared doorbell.toml
    @cli.arg("How long a ring is kept", default = "7d") pub keep: Duration,
    pub token: ?cli.Secret,
}

let app = cli.parse(Doorbell, env)     // unchanged call
defer app.deinit()
if app.instance() is Some(i) { env.println("{} from {}", i.name, i.file) }
```

* An instance is a file.  `--instance front` (or `DOORBELL_INSTANCE=front`) finds `front.toml` in the config search
  path (the first directory that has it); `--instance ./front.toml` is that file: only a value starting with `/` or
  `./` is a path, everything else is a name.  The extension is the app's config format's (`.toml`).  The
  shared defaults are the `doorbell.toml` **beside the instance file**, never another search directory's.
  Without `--instance`, `doorbell.toml` is read alone, as in a plain `@cli.app`.
* `@cli.app(instances, instance_dir = "instances")` keeps the instance files in a subdirectory of each config
  directory (`/etc/doorbell/instances/front.toml`); the shared `doorbell.toml` stays in `/etc/doorbell/`.
* `@cli.app(instances, instance_env)` opts in to a variable per instance: `DOORBELL_FRONT_PORT` is read before
  `DOORBELL_PORT` for instance `front` (the instance's name in upper case, `-` `.` `:` as `_`).  Other instances'
  variables are reported as unknown ones.
* Precedence: flag > credential > variable > instance file > shared file > default.  A secret's credential
  `doorbell.front.token` comes before `token` and `doorbell.token`.  The variables keep the one `DOORBELL_` prefix:
  each instance is its own process with its own environment (systemd's `EnvironmentFile=-/etc/doorbell/%i.env`).
* `--print-config` names the layer: `/etc/doorbell/front.toml:4` or `/etc/doorbell/doorbell.toml:2 (shared)`;
  secrets stay `[REDACTED]` whatever layer they came from.  Unknown keys and CF013 are reported in both files.
* Search path, by platform: `$XDG_CONFIG_HOME/NAME` when set, else `~/.config/NAME` (Linux),
  `~/Library/Application Support/NAME` (macOS), `%APPDATA%\NAME` (Windows); then `<exe>/../etc/NAME`; then
  `/etc/NAME` (`%ProgramData%\NAME` on Windows).  Nothing assumes systemd.
* `app.instance()` is `?cli.Instance { name, file, shared: ?[]u8 }` (None on a plain run), `app.instance_name()`
  the name.  `cli.parse_files(T, env, &[instance, shared])` takes the layers from the caller (a fleet agent, a
  test); `cli.ConfigArgv.shared` gives `try_with_config` a shared layer's text.
* `app.dirs(env)` is `service.dirs(env, arena, NAME, instance)`: `service.Dirs { state, logs, cache }`, each
  `?[]u8`.  systemd's `$STATE_DIRECTORY`/`$LOGS_DIRECTORY`/`$CACHE_DIRECTORY` (first `:` entry) win; else, for
  an instance, `$XDG_STATE_HOME/NAME/I` (`~/.local/state`) and `$XDG_CACHE_HOME/NAME/I` (no log root on Linux),
  `~/Library/{Application Support,Logs,Caches}/NAME/I` on macOS (`/Library` as root), `%ProgramData%\NAME\I` on
  Windows.  None on a plain run outside systemd: the program decides.  Nothing is created.
* Errors (status 78): CF010 no such instance (the directories looked in), CF011 the program's own name (that file is
  the shared defaults), CF012 a `per_instance` key in the shared file (at its line), CF014 a name outside
  `[A-Za-z0-9._:-]+` or a leading `.` (help: the name with dashes, `my-bell`).  At compile time a field named `instance` is C0005, and
  `per_instance` without `instances` is C0005.
* `@cli.app` programs without their own positional or subcommand fields get a generated
  `NAME service install|uninstall|list [INSTANCE]` subcommand (`--instance I`, `--user`, `--system`,
  `--label PREFIX`, `--listen ADDR`, `--dry-run`) backed by `std.service.manage`: it installs systemd units and
  `NAME@I.socket.d/listen.conf` drop-ins on Linux, launchd plists with `bootstrap`/`bootout` on macOS, and `sc.exe`
  services on Windows.  Pass `@cli.app(service)` or `@cli.app(label = "com.example")` to also include `service` in
  `--help`, the man page and shell completions.

### Live configuration reload: `cli.Live(T)` and `cli.watch`

For long-running services, replace `cli.parse` with `cli.watch` (or `cli.watch_validated`) to get a fiber-safe,
thread-safe `cli.Live(T)` handle backed by `std.fs` file watching:

```charmi
import std.cli
import std.http

@cli.app("My service")
const Config = struct {
    @cli.arg("Port", default = "8080") pub port: u16,
    @cli.arg("Allowed emails") pub allow_emails: [][]u8,
}

const App = linear struct {
    pub cfg: cli.Live(Config),

    pub fn deinit(self: Self) void {
        let App { cfg } = self                              // a field cannot be released in place
        cfg.deinit()
    }
}

fn index(app: &App, req: &http.Request, res: &mut http.Response) !void {
    res.text("ok\n")
}

const ROUTES = (http.get("/", index),)

pub fn main(env: &Env) !void {
    let app = App { cfg: cli.watch(Config, env, env.allocator()) }
    defer app.deinit()

    let port = {
        let g = app.cfg.read()
        defer g.deinit()
        g.get().port
    }
    env.println("starting on port {}", port)
    http.serve_with_task(env, "127.0.0.1:8080", &app, ROUTES, app.cfg.follow(App, env))?
}
```

* **Zero-copy reads**: `cfg.read()` returns a linear `cli.Guard(T)` (`defer g.deinit(); g.get()`) backed by an atomic
  refcounted snapshot arena (`sync.Shared(Parsed(T))`).  Readers never copy `T`, never allocate, and never block a
  reload; old snapshot arenas are freed automatically once every active `Guard(T)` drops.
* **Full precedence preserved**: every reload re-runs the full `@cli.app` merge (`flag > credential > env > TOML >
  default`) and optional `validate: fn(&T) ?[]u8`.  CLI flags remain pinned across file edits.
* **Safe on bad edits**: malformed TOML (syntax errors with `file:line:col`), unknown keys, bad field types, unreadable
  files, or a `validate` failure are logged to stderr and **keep the last known-good snapshot active**.
* **Atomic saves & late creation**: built on `std.fs`'s parent-directory watcher, so `vim`/`sed -i` temp+`rename()`
  saves and config files created *after* startup are picked up automatically.
* **Notifications & server tasks**: `cfg.changes()` returns `&sync.Notify` (bumped on every valid reload).  Run the
  watcher directly with `cfg.run(env, stop)` (or `cfg.run_debounced(env, stop, quiet)`), or plug it into
  `http.tasks((http.every(..), app.cfg.follow(App, env)))` (or `cli.follow(App, &app.cfg, env)`).  Call
  `cfg.reload(env)` to trigger a one-shot reload manually (e.g. on `SIGHUP`).
* **Tests**: `cli.try_watch(T, env.fs(), alloc, argv, config_path)` and `cli.try_watch_validated(...)` return
  `cli.WatchError!cli.Live(T)` without exiting the process.

### Running as a service: `std.service` and `[package.service]`

`charmi package` turns a program into a hardened `Type=notify` service with one table in `charmi.toml`; every key is optional:

```toml
[package.service]
stop_timeout = "90s"       # TimeoutStopSec= (default 90s; ExitTimeOut on macOS launchd)
watchdog = "30s"           # optional WatchdogSec=; std.service pings WATCHDOG=1 automatically
listen = "127.0.0.1:8737"  # socket activation (refused with instances = true)
```

`http.serve` (and `serve_with`, `serve_with_task`, `serve_with_options`) sends `READY=1` after binding, pings `WATCHDOG=1` when `WatchdogSec=` is set, and sends `STOPPING=1` on `SIGTERM`/`SIGINT` automatically, so an HTTP server needs no `std.service` calls.

Custom servers (TCP/UDP, game servers, RPC daemons) use the linear `std.service.Lifecycle` via `app.service(env)` (or `service.start(env)`):

```charmi
defer var app = cli.parse(Config, env)
defer var svc = app.service(env)?              // SIGTERM/SIGINT handler + automatic WATCHDOG=1
defer var tcp = svc.listen_tcp(app.get().listen)?  // inherits LISTEN_FDS/launchd socket, else binds
svc.ready()                                     // READY=1 once all listeners are bound
while not svc.is_stopping() {                   // or `svc.wait()`, `svc.poll()`, `svc.cancel()`
    tick(&tcp)?
}
svc.extend_stop(Duration.from_secs(30))         // EXTEND_TIMEOUT_USEC during long saves
save_state()?
// `defer svc.deinit()` stops the watchdog, sends STOPPING=1 if needed, and restores signal handlers
```

Outside systemd (`$NOTIFY_SOCKET` unset: terminals, macOS launchd, Windows), `ready`, `stopping`, `watchdog`, and `extend_stop` are no-ops while `SIGTERM`/`SIGINT` still trigger graceful shutdown (macOS and Windows live service manager runs are verified manually).

A Linux target gets `lib/systemd/system/NAME.service` (`Documentation=man:NAME(1)` plus `[package] homepage` when set, `Type=notify`, `TimeoutStopSec=90s`, `Restart=on-failure`, `DynamicUser=yes`, `StateDirectory=NAME`, `LogsDirectory=NAME`, `WorkingDirectory=/var/lib/NAME`, `ConfigurationDirectory=<pkg>` when `[package.dist] etc` is non-empty, `EnvironmentFile=-/etc/NAME/NAME.env`, `ImportCredential=NAME.*`, and the default hardening sandbox with per-key opt-outs in `[package.service]`), an empty `etc/NAME/NAME.env` (0600), and the generated defaults file `etc/NAME/FILE.toml` (`cli.default_config(T)`) plus `share/man/man1/NAME.1` and shell completions.  A macOS target gets `share/NAME/NAME.plist` (with `ExitTimeOut`) and Windows gets `share/NAME/NAME-service.cmd`.

**Secrets** go into systemd's credential store, encrypted at rest; one line per secret, then a restart:

```
echo -n "$KEY" | sudo systemd-creds encrypt --name=pantry.token - /etc/credstore.encrypted/pantry.token
```

(or a plain 0600 file `/etc/credstore/pantry.token`; or `PANTRY_TOKEN=..` in `/etc/pantry/pantry.env`).
The package creates nothing in `/etc/credstore`.  `ImportCredential=` needs systemd 254 (Debian 13, Ubuntu 24.04);
for Debian 12 write `systemd = 252` and `credentials = ["token"]`: each becomes
`LoadCredential=pantry.token:/etc/credstore/pantry.token`, which systemd requires to exist (keep
optional secrets in the `.env` file there).

**Moving from a `systemd --user` install** to the packaged service, once:

```
systemctl --user disable --now pantry                    # the old unit
sudo apt install ./pantry_*.deb                          # starts pantry.service with an empty /var/lib/pantry
sudo systemctl stop pantry
sudo cp ~/pantry.db /var/lib/pantry/pantry.db           # wherever --db pointed (`pantry --print-config`)
sudo chown -R --reference=/var/lib/private/pantry /var/lib/private/pantry   # the service's dynamic user
sudo mv ~/.config/pantry/pantry.toml /etc/pantry/pantry.toml   # drop a `db =` key: the default is right now
sudo systemctl start pantry
```

With `DynamicUser=yes`, `/var/lib/pantry` is a link into `/var/lib/private/`, owned by the service's user.  Secrets that were in the user unit's environment move to the credential store as above.
