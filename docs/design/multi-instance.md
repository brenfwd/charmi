# Multi-instance daemons: `@cli.app(instances)`

Builds on docs/std/22-command-lines.md ("Settings: `@cli.app`", "Instances") and docs/design/app-packager.md
sections 4 and 5.

One binary, many configured copies of it on one host: two game worlds, a staging and a production API, one relay per
customer.  Without support every adopter writes the instance lookup, the shared-file layering and the directory
rules by hand.  This is one word on the settings struct and one key in `charmi.toml`.

## 1. The model

The `wg-quick@` model.  An instance is a file; there is no registry.

| Thing | Where |
|---|---|
| instance `front` | `/etc/doorbell/front.toml`, run as the unit `doorbell@front` |
| shared defaults (optional) | `/etc/doorbell/doorbell.toml`: the existing single-instance file, beside the instance files |
| its state, its logs | `/var/lib/doorbell/front`, `/var/log/doorbell/front` (systemd), else `$XDG_STATE_HOME/doorbell/front` |
| its environment and secrets | `/etc/doorbell/front.env` (0600), credentials `doorbell.front.KEY` |

Adding an instance:

```
sudoedit /etc/doorbell/back.toml               # listen = "0.0.0.0:8081"
sudo systemctl enable --now doorbell@back
```

Removing it is `systemctl disable --now doorbell@back` and deleting the file.  The same file works with no systemd:
`doorbell --instance back` (or `--instance ./back.toml`, or `DOORBELL_INSTANCE=back`).

Rules:

* The program's own name (`doorbell`) is reserved: `doorbell.toml` is the defaults, never an instance.
* An instance name matches `[A-Za-z0-9._:-]+` and does not start with `.`, so the name is a safe file name, unit
  instance and credential part.  Anything else is refused with a suggestion that uses a dash (`front-eu`), both for
  `--instance NAME` and for a path whose file stem breaks the rule (section 5).
* `--instance X` is a **path** when `X` starts with `/` or `./`, else a **name** looked up as `X.toml` in the config
  search path `@cli.app` already uses: `$XDG_CONFIG_HOME/NAME` (`~/.config/NAME`), `<exe>/../etc/NAME`, `/etc/NAME`;
  the first directory that has it wins.
* The shared file is the `NAME.toml` **in the same directory as the instance file**, never one from another search
  directory: a user's `~/.config/doorbell/doorbell.toml` does not leak into `/etc/doorbell/front.toml`.
* Nothing per-instance is packaged: address and secrets live in the instance file (or its `.env` / credentials).
  The package ships the template unit and the commented shared defaults only.

## 2. The API

### Hobby: one word

```charmi
import std.cli
import std.time.Duration

/// Ring a doorbell over HTTP.
@cli.app("Ring a doorbell over HTTP.", instances)     // --instance NAME|PATH, DOORBELL_INSTANCE
pub const Doorbell = struct {
    @cli.arg("Address to listen on", per_instance) pub listen: []u8,   // never in the shared doorbell.toml
    @cli.arg("How long a ring is remembered", default = "7d") pub keep: Duration,
    pub token: ?cli.Secret,
}

pub fn main(env: &Env) !void {
    let app = cli.parse(Doorbell, env)                // unchanged call; instance file + shared file + env + flags
    defer app.deinit()
    let dirs = app.dirs(env)                          // this instance's state and logs directories
    env.stdout().println("{} {}", app.get().listen, dirs.state ?? ".")
}
```

`cli.parse` keeps every existing `@cli.app` behaviour: systemd credentials, unknown-variable warnings, unknown keys
with "did you mean", errors with the file's line and snippet, `--print-config`, `--help`, exit status 78.

### What `instances` changes

| | `@cli.app` | `@cli.app(instances)` |
|---|---|---|
| file flag | `--config FILE`, `$NAME_CONFIG` | `--instance NAME\|PATH`, `$NAME_INSTANCE` (replaces `--config`) |
| files read | the first `NAME.toml` found | the instance file over the `NAME.toml` beside it; without `--instance`, the first `NAME.toml` (a plain run) |
| precedence | flag > credential > env > file > default | flag > credential > env > **instance file > shared file** > default |
| credentials | `$CREDENTIALS_DIRECTORY/key`, `NAME.key` | `NAME.I.key` first, then the same two |
| `--print-config` | `/etc/doorbell/doorbell.toml:4` | `/etc/doorbell/front.toml:4` or `/etc/doorbell/doorbell.toml:2 (shared)`; secrets from `%i.env` or credentials stay `[REDACTED]` |

`--config` goes away in an `instances` app because `--instance PATH` is the explicit-path form: one flag, one
variable, one meaning.  A plain run (no `--instance`) of an `instances` app reads `NAME.toml` as a whole config, so a
single-instance install keeps working unchanged.

### Per-field: `per_instance`

`@cli.arg(per_instance)` marks a setting every instance must own (a port, a state directory, a world).  The shared
file setting it is an error at its line (CF012, section 5).  It is still a flag and a variable.

### Reading the instance

```charmi
app.instance()      // ?cli.Instance: None on a plain run
//   .name          // "front"
//   .file          // "/etc/doorbell/front.toml"
//   .shared        // ?[]u8: "/etc/doorbell/doorbell.toml" when it exists
app.instance_name() // ?[]u8, the same name
app.dirs(env)       // service.Dirs, below
app.config_path()   // the instance file when there is one
```

### State and log directories: `std.service.Dirs`

The table is Linux; macOS and Windows roots are in section 3a, behind the same fields.

`std.service.dirs(env, arena, name, instance)` (and `app.dirs(env)`, which passes the program's name and instance)
gives:

| field | first of |
|---|---|
| `state: ?[]u8` | the first entry of `$STATE_DIRECTORY` (systemd: `StateDirectory=NAME/%i`); for an instance `$XDG_STATE_HOME/NAME/I` (`~/.local/state/NAME/I`); None on a plain run |
| `logs: ?[]u8` | the first entry of `$LOGS_DIRECTORY` (`LogsDirectory=NAME/%i`); else None |
| `cache: ?[]u8` | `$CACHE_DIRECTORY`; for an instance `$XDG_CACHE_HOME/NAME/I`; else None |

None means "the program decides" (the current directory; a web app: the working directory systemd already set).  The
helpers do not create directories: systemd creates its own, and a user run creates the state directory on first
write via `fs.create_dir_all`, which the program already calls.  `$STATE_DIRECTORY` with several `:`-separated
entries uses the first, as systemd documents.

### Fleet seam: explicit layers

For a program that wants its own discovery (a fleet agent that writes instance files from an inventory, a test):

```charmi
let app = cli.parse_files(Doorbell, env, &["/run/doorbell/front.toml", "/etc/doorbell/doorbell.toml"])
```

The same parse with the layers given (first wins) and no `--instance` lookup; credentials, warnings, snippets and
`per_instance` (the last layer is the shared one) behave as in `cli.parse`.  `cli.ConfigArgv.shared` gives
`cli.try_with_config` a shared layer's text for tests of the layering without files.

### Environment variables do not collide

The prefix stays `NAME_` for every instance: no `DOORBELL_FRONT_LISTEN`.  Variables are per process, and each
instance is its own process with its own environment: under systemd from `EnvironmentFile=-/etc/NAME/%i.env` (after
the shared `NAME.env`), in a container from `-e`.  A mangled `NAME_I_` prefix would be ambiguous (instance `a` key
`b-c` vs instance `a-b` key `c`) and break the one-name-per-setting rule of `--print-config`.  The only shared
environment is an operator's shell; `--print-config` shows `env DOORBELL_LISTEN` as the source, so the surprise is
visible.  (`@cli.app(instances, instance_env)` opts in to a per-instance variable `DOORBELL_FRONT_LISTEN`, read
before the plain one.)

## 3. Packaging: `[package.service] instances = true`

```toml
[package.service]
kind = "notify"
instances = true           # NAME@.service and NAME.target; no NAME.service
```

`charmi package --show lib/systemd/system/doorbell@.service` prints the template (the sandbox is that of
`NAME.service`, docs/design/app-packager.md section 5):

```ini
[Unit]
Description=Ring a doorbell over HTTP, instance %i
PartOf=doorbell.target

[Service]
Type=notify
ExecStart=/usr/bin/doorbell --instance %i
DynamicUser=yes
StateDirectory=doorbell/%i
LogsDirectory=doorbell/%i
WorkingDirectory=/var/lib/doorbell/%i
EnvironmentFile=-/etc/doorbell/doorbell.env
EnvironmentFile=-/etc/doorbell/%i.env
ImportCredential=doorbell.*
Restart=on-failure
# the sandbox

[Install]
WantedBy=doorbell.target multi-user.target
```

`lib/systemd/system/doorbell.target` groups the instances (`systemctl restart doorbell.target` acts on all of
them):

```ini
[Unit]
Description=Ring a doorbell over HTTP, all instances

[Install]
WantedBy=multi-user.target
```

* The package enables no instance.  On an upgrade the `.deb` restarts the target, which restarts (through
  `PartOf=`) every running instance and starts none.
* No `ConditionPathExists`: the program's own CF010 reports a missing instance file (with the directories it
  searched), which also covers an /opt install whose files are in `<exe>/../etc`.
* `listen` and `ports` are refused with `instances = true` (one value cannot be every instance's): see section 5.
* With systemd < 254 (`systemd = 252`), `credentials = ["token"]` becomes `LoadCredential=` lines.
* **macOS** gets no template (launchd has none): `share/NAME/NAME@.plist.in` with `INSTANCE` to replace.
* **OCI**: one image, no instance baked in.  The image sets `XDG_CONFIG_HOME=/etc` and `XDG_STATE_HOME=/var/lib` so
  the rules above find `/etc/doorbell/I.toml` and state `/var/lib/doorbell/I`; no default `Cmd`.

```
docker run -v /srv/doorbell/etc:/etc/doorbell:ro -v /srv/doorbell/front:/var/lib/doorbell/front doorbell --instance front
```

* **Man page**: FILES lists `/etc/NAME/I.toml`, `/etc/NAME/NAME.toml (shared)`, `/etc/NAME/I.env`, the state and log
  directories.

## 3a. Platforms and service backends

The model is OS-neutral: an instance is a config file, selected by `--instance NAME|PATH`; `app.instance()` and
`app.dirs(env)` are the same API on every platform, and no std API assumes systemd.  Only the roots differ:

| | config search path | state, logs (`app.dirs(env)`) |
|---|---|---|
| Linux | `$XDG_CONFIG_HOME/NAME`, `<exe>/../etc/NAME`, `/etc/NAME` | systemd's `$STATE_DIRECTORY`/`$LOGS_DIRECTORY`; else `$XDG_STATE_HOME/NAME/I` |
| macOS | `~/Library/Application Support/NAME`, `<exe>/../etc/NAME` (covers `$(brew --prefix)/etc/NAME`), `/etc/NAME` | user: `~/Library/Application Support/NAME/I`, `~/Library/Logs/NAME/I`; daemon (root): `/Library/Application Support/NAME/I`, `/Library/Logs/NAME/I` |

Service backends, generated from the same settings struct:

* **systemd**: the `NAME@.service` template plus `NAME.target` (section 3), installed by the package.
* **launchd**: one plist per instance, `Label` `<reverse-dns>.NAME.I`, `ProgramArguments` `[NAME, --instance, I]`,
  `KeepAlive`, `StandardOutPath` and `StandardErrorPath` in the instance's log directory.
* **`NAME service install|uninstall|list --instance I`**: a subcommand std.service generates that writes (or removes,
  or lists) the platform's unit for an instance.  The same command everywhere; it is how instances are added on macOS,
  where a package cannot install a template.  On Linux it runs `systemctl enable --now NAME@I` (the template is
  packaged).
* **brew services** supports one service per formula: the formula's `service do` covers the single default instance
  (a plain run); instances go through `NAME service install`.

## 4. Scaling ladder

| Rung | Who | What they write |
|---|---|---|
| 0 | a script, one copy | `@cli.app`; nothing changes |
| 1 | two copies on a laptop | `@cli.app(instances)`; `~/.config/NAME/a.toml`; `NAME --instance a` |
| 2 | a server | `instances = true`; drop `/etc/NAME/I.toml`, `systemctl enable --now NAME@I` |
| 3 | secrets per instance | `/etc/NAME/I.env` or credentials `NAME.I.key`; nothing in code |
| 4 | containers | the same image, `-v` config and state, `--instance I` |
| 5 | a fleet | config management writes `I.toml` files (no registry to sync), or the program calls `cli.parse_files` with layers from its inventory |

Each rung adds a file or a key, never a rewrite of the one before.

## 5. Errors

All end with status 78 (`cli.CONFIG_EXIT`) except the compile-time ones, in the compiler's format.

```
error[CF010]: no instance `back`
  = note: looked for back.toml in /home/u/.config/doorbell, /opt/doorbell/etc/doorbell, /etc/doorbell
  = help: create /etc/doorbell/back.toml (`listen = ".."` is enough), or give a file: `--instance ./back.toml`
```

```
error[CF011]: `doorbell` is the defaults every instance shares (doorbell.toml), not an instance
  = help: run without --instance to use doorbell.toml alone, or name an instance file such as /etc/doorbell/front.toml
```

```
error[CF012]: `listen` cannot be shared: every instance would get the same one
 --> /etc/doorbell/doorbell.toml:3:1
  |
3 | listen = "0.0.0.0:8080"
  | ^^^^^^
  = help: move it to each instance's file (/etc/doorbell/front.toml, /etc/doorbell/back.toml)
```

```
error[CF013]: line 5 is not `key = value`
 --> /etc/doorbell/front.toml:5:8
  |
5 | listen 0.0.0.0:8080
  |        ^
  = help: write `listen = 0.0.0.0:8080`
```

```
error[CF014]: `Front EU` is not an instance name
  = note: an instance name (or an instance file's stem) uses only A-Z, a-z, 0-9, `.`, `:`, `-` and `_`
  = help: use a dash: `front-eu`
```

Compile time (the struct's field, the `@cli.app` token):

```
error[C0005]: field `config` takes the flag `--config` that @cli.app adds to name the config file
 --> src/main.charmi:12:9
   |
12 |     pub config: ?[]u8,
   |         ^^^^^^
   = help: rename the field, or rename the generated flag: `@cli.app(config_flag = "config-file")`
```

The same check covers every generated name: `help`, `print-config`, `config` and `instance` (std.cli generates no
`--version`).  The `config_flag = ".."` option renames the flag and its variable (`NAME_CONFIG_FILE`); with
`instances` there is no `--config`, so a field named `config` is fine.  `per_instance` without `instances` is also
`C0005`.

Packager (in the `charmi package` format, at the manifest key): `listen` and `ports` under `instances = true` are
refused, with the help "set the address in each instance file".

## 6. Comparison

* **systemd templates** (`wg-quick@`, `openvpn-server@`, `postgresql@`) are the model; each of those programs parses
  its instance argument and finds its file by hand, and none layers a shared file.  Here the program gets both from
  the settings struct.
* **nginx / Apache `sites-enabled`** are a registry of symlinks inside one process: one failure takes all sites down.
  Rejected: an instance is a process.
* **Rust** (clap + figment), **Go** (cobra + viper), **Swift ArgumentParser**: no instance concept; a `--profile`
  is hand-written per program, with per-profile env prefixes a common bug source.  **Kubernetes** gets
  instances from replicas and ConfigMaps: rung 4/5 here is the same image and a mounted file, no change to the program.
* Charmi's spelling: one word on the struct, one per field, one key in the manifest; the binary works the same with
  and without systemd.

## 7. Choices

* The instance model: an instance is `/etc/NAME/I.toml`, no registry; `NAME` reserved; the shared file comes from
  the instance file's own directory.
* `@cli.app(instances)` replaces `--config` / `$NAME_CONFIG` with `--instance NAME|PATH` / `$NAME_INSTANCE`.
* Precedence flag > credential > env > instance file > shared file > default; lists replace.
* One `NAME_` env prefix for every instance; isolation by per-process `%i.env`.
* `@cli.arg(per_instance)`; CF010..CF014.
* `std.service.dirs` returns None where systemd and XDG say nothing, and never creates.
* `[package.service] instances = true`: template and `NAME.target`, neither enabled, restart of the target on
  upgrade, `listen` / `ports` refused, credentials `NAME.I.key`.
* A generated-flag clash is a compile error; `@cli.app(config_flag = "..")` renames; the TOML reader reports
  malformed lines (CF013).
* No plain `NAME.service` next to the template when `instances = true`: a single-instance user runs `NAME@main`.
* `per_instance` does not imply required: `?T` already says optional.
