# Multi-instance daemons: `@cli.app(instances)` (proposal, G63)

Status: design, not implemented.  Decisions: the `g63-*` notes in docs/decisions/unassigned/ (numbered by
`decisions.py assign` when they land).  Checklist: docs/checklists/g63-multi-instance.md.  Builds on docs/std/22-command-lines.md
("Settings: `@cli.app`", "Running as a service") and docs/proposals/app-packager.md sections 4 and 5.

One binary, many configured copies of it on one host: two Minecraft worlds, a staging and a production API, one
relay per customer.  Today every adopter writes it by hand (Tuff's `config/app.charmi`, ~300 lines of 443).  This
proposal makes it one word on the settings struct and one key in `charmi.toml`.

## 1. The model (decided with the user, 2026-11-29)

The `wg-quick@` model.  An instance is a file; there is no registry.

| Thing | Where |
|---|---|
| instance `survival` | `/etc/tuff/survival.toml`, run as the unit `tuff@survival` |
| shared defaults (optional) | `/etc/tuff/tuff.toml`: the existing single-instance file, beside the instance files |
| its state, its logs | `/var/lib/tuff/survival`, `/var/log/tuff/survival` (systemd), else `$XDG_STATE_HOME/tuff/survival` |
| its environment and secrets | `/etc/tuff/survival.env` (0600), credentials `tuff.survival.KEY` |

Adding an instance:

```
sudoedit /etc/tuff/creative.toml               # port = 25566
sudo systemctl enable --now tuff@creative
```

Removing it is `systemctl disable --now tuff@creative` and deleting the file.  The same file works with no systemd:
`tuff --instance creative` (or `--instance ./creative.toml`, or `TUFF_INSTANCE=creative`).

Rules:

* The instance name `NAME` (the program's own name, here `tuff`) is reserved: `tuff.toml` is the defaults, never an
  instance.
* An instance name matches `[a-z0-9_-]+`, so `%i` and `%I` are equal and the name is a safe file name, unit instance
  and credential part.  Anything else is refused with a suggestion that uses a dash (`survival-eu`), both for
  `--instance NAME` and for a path whose file stem breaks the rule (section 5).
* `--instance X` is a **path** when `X` has a `/` or ends in `.toml`, else a **name** looked up as `X.toml` in the
  config search path `@cli.app` already uses: `$XDG_CONFIG_HOME/NAME` (`~/.config/NAME`), `<exe>/../etc/NAME`,
  `/etc/NAME`; the first directory that has it wins.
* The shared file is the `NAME.toml` **in the same directory as the instance file**, never one from another search
  directory: a user's `~/.config/tuff/tuff.toml` does not leak into `/etc/tuff/survival.toml`.
* Nothing per-instance is packaged: port, bind address and secrets live in the instance file (or its `.env` /
  credentials).  The package ships the template unit and the commented shared defaults only.

## 2. The API

### Hobby: one word

```charmi
/// Ring a doorbell over HTTP.
@cli.app(instances)                                   // --instance NAME|PATH, DOORBELL_INSTANCE
pub const Doorbell = struct {
    @cli.arg("Address to listen on", per_instance) pub listen: []u8,   // never in the shared doorbell.toml
    @cli.arg("How long a ring is remembered", default = "7d") pub keep: Duration,
    pub token: ?cli.Secret,
}

pub fn main(env: Env) !void {
    defer env.finish()
    let app = cli.parse(Doorbell, &env)               // unchanged call; instance file + shared file + env + flags
    defer app.deinit()
    let dirs = app.dirs(&env)                             // this instance's state and logs directories
    ..
}
```

`cli.parse` does everything Tuff does by hand, with every existing `@cli.app` behaviour kept: systemd credentials,
unknown-variable warnings, unknown keys with "did you mean", errors with the file's line and snippet, `--print-config`,
`--help`, exit status 78.

### What `instances` changes

| | `@cli.app` | `@cli.app(instances)` |
|---|---|---|
| file flag | `--config FILE`, `$NAME_CONFIG` | `--instance NAME\|PATH`, `$NAME_INSTANCE` (replaces `--config`) |
| files read | the first `NAME.toml` found | the instance file over the `NAME.toml` beside it; without `--instance`, the first `NAME.toml` (a plain run) |
| precedence | flag > credential > env > file > default | flag > credential > env > **instance file > shared file** > default |
| credentials | `$CREDENTIALS_DIRECTORY/key`, `NAME.key` | `NAME.I.key` first, then the same two |
| `--print-config` | `/etc/doorbell/doorbell.toml:4` | `/etc/doorbell/front.toml:4` or `/etc/doorbell/doorbell.toml:2 (shared)`; secrets from `%i.env` or credentials stay `[REDACTED]` (tested) |

`--config` goes away in an `instances` app because `--instance PATH` is the explicit-path form: one flag, one
variable, one meaning.  A plain run (no `--instance`) of an `instances` app reads `NAME.toml` as a whole config, so a
single-instance install keeps working unchanged.

### Per-field: `per_instance`

`@cli.arg(per_instance)` marks a setting every instance must own (a port, a state directory, a world).  The shared
file setting it is an error at its line (CF012, section 5).  It is still a flag and a variable.  Generic, so Tuff's
`OWN_KEYS` list becomes three annotations.

### Reading the instance

```charmi
app.instance()      // ?cli.Instance: None on a plain run
//   .name          // "survival"
//   .file          // "/etc/tuff/survival.toml"
//   .shared        // ?[]u8: "/etc/tuff/tuff.toml" when it exists
app.instance_name() // ?[]u8, the same name
app.dirs(&env)          // service.Dirs, below
app.config_path()   // existing; the instance file when there is one
```

### State and log directories: `std.service.Dirs`

The table is Linux; macOS and Windows roots are in section 3a, behind the same fields.

`std.service.dirs(&env, arena, name, instance)` (and `app.dirs(&env)`, which passes the program's name and instance) gives:

| field | first of |
|---|---|
| `state: ?[]u8` | the first entry of `$STATE_DIRECTORY` (systemd: `StateDirectory=NAME/%i`); for an instance `$XDG_STATE_HOME/NAME/I` (`~/.local/state/NAME/I`); None on a plain run |
| `logs: ?[]u8` | the first entry of `$LOGS_DIRECTORY` (`LogsDirectory=NAME/%i`); else None |
| `cache: ?[]u8` | `$CACHE_DIRECTORY`; for an instance `$XDG_CACHE_HOME/NAME/I`; else None |

None means "the program decides" (Tuff: `.`; a web app: the working directory systemd already set).  The helpers do
not create directories: systemd creates its own, and a user run creates the state directory on first write via
`fs.create_dir_all`, which the program already calls.  `$STATE_DIRECTORY` with several `:`-separated entries uses
the first, as systemd documents.

### Fleet seam: explicit layers

For a program that wants its own discovery (a fleet agent that writes instance files from an inventory, a test):

```charmi
let app = cli.parse_files(Doorbell, &env, &["/run/doorbell/front.toml", "/etc/doorbell/doorbell.toml"])
```

The same parse with the layers given (first wins) and no `--instance` lookup; credentials, warnings, snippets and
`per_instance` (the last layer is the shared one) behave as in `cli.parse`.  `cli.try_with_config` gains
`ConfigArgv.shared: []u8` for tests of the layering without files.

### Environment variables do not collide

The prefix stays `NAME_` for every instance: no `TUFF_SURVIVAL_PORT`.  Variables are per process, and each instance
is its own process with its own environment: under systemd from `EnvironmentFile=-/etc/NAME/%i.env` (after the shared
`NAME.env`), in a container from `-e`.  A mangled `NAME_I_` prefix would be ambiguous (`tuff` instance `a` key `b-c`
vs instance `a-b` key `c`) and break the one-name-per-setting rule of `--print-config`.  The only shared environment is
an operator's shell; `--print-config` shows `env TUFF_PORT` as the source, so the surprise is visible.  Documented
in 22-command-lines.md.

## 3. Packaging: `[package.service] instances = true`

```toml
[package.service]
kind = "notify"
instances = true           # NAME@.service and NAME.target; no NAME.service
```

`lib/systemd/system/tuff@.service`:

```ini
[Unit]
Description=A Minecraft server (Charmi port of Tuff), instance %i
After=network-online.target
Wants=network-online.target
PartOf=tuff.target

[Service]
Type=notify
ExecStart=/usr/bin/tuff --instance %i
DynamicUser=yes
StateDirectory=tuff/%i
LogsDirectory=tuff/%i
WorkingDirectory=/var/lib/tuff/%i
EnvironmentFile=-/etc/tuff/tuff.env
EnvironmentFile=-/etc/tuff/%i.env
ImportCredential=tuff.*
Restart=on-failure
# sandbox as for NAME.service

[Install]
WantedBy=tuff.target
```

`lib/systemd/system/tuff.target` groups the instances (`systemctl restart tuff.target` acts on all of them):

```ini
[Unit]
Description=A Minecraft server (Charmi port of Tuff), all instances

[Install]
WantedBy=multi-user.target
```

* **postinst** runs `daemon-reload` and enables nothing: not the template, not `tuff.target`.  On an upgrade it runs
  `systemctl try-restart tuff.target`, which restarts (through `PartOf=`) every running instance and starts none.
* **prerm** on removal stops `'tuff@*.service'`; purge leaves `/etc/tuff/*.toml` (conffiles are only the packaged
  `tuff.toml` and `tuff.env`).
* No `ConditionPathExists`: the program's own CF010 reports a missing instance file (with the directories it
  searched), which also covers an /opt install whose files are in `<exe>/../etc`.
* `listen` and `ports` are refused with `instances = true` (one value cannot be every instance's): see section 5.
* With systemd < 254 (`systemd = 252`), `credentials = ["token"]` becomes
  `LoadCredential=tuff.%i.token:/etc/credstore/tuff.%i.token`.
* **macOS** gets no template (launchd has none): `share/NAME/NAME@.plist.in` with `INSTANCE` to replace, and the man
  page says so.  **Windows**: later rung; one service per instance named `NAME@I`, created by the installer from the file.
* **OCI**: one image, no instance baked in.  The image sets `XDG_CONFIG_HOME=/etc` and `XDG_STATE_HOME=/var/lib` so the
  rules above find `/etc/tuff/I.toml` and state `/var/lib/tuff/I`; no `ExposedPorts`, no default `Cmd`.

```
docker run -v /srv/tuff/etc:/etc/tuff:ro -v /srv/tuff/survival:/var/lib/tuff/survival -p 25565:25565 tuff --instance survival
```

* **Man page**: FILES lists `/etc/NAME/I.toml`, `/etc/NAME/NAME.toml (shared)`, `/etc/NAME/I.env`, the state and log
  directories; `NAME.toml(5)` marks `per_instance` keys.

## 3a. Platforms and service backends

The model is OS-neutral: an instance is a config file, selected by `--instance NAME|PATH`; `app.instance()` and
`app.dirs(&env)` are the same API on every platform, and no std API assumes systemd.  Only the roots differ:

| | config search path | state, logs (`app.dirs(&env)`) |
|---|---|---|
| Linux | `$XDG_CONFIG_HOME/NAME`, `<exe>/../etc/NAME`, `/etc/NAME` | systemd's `$STATE_DIRECTORY`/`$LOGS_DIRECTORY`; else `$XDG_STATE_HOME/NAME/I` |
| macOS | `~/Library/Application Support/NAME`, `<exe>/../etc/NAME` (covers `$(brew --prefix)/etc/NAME`), `/etc/NAME` | user: `~/Library/Application Support/NAME/I`, `~/Library/Logs/NAME/I`; daemon (root): `/Library/Application Support/NAME/I`, `/Library/Logs/NAME/I` |
| Windows | `%APPDATA%\NAME`, `<exe>\..\etc\NAME`, `%ProgramData%\NAME` | `%ProgramData%\NAME\I` (state), `%ProgramData%\NAME\I\logs` |

Service backends, one per platform, all generated from the same settings struct:

* **systemd**: the `NAME@.service` template plus `NAME.target` (section 3), installed by the package.
* **launchd**: one plist per instance, `Label` `<reverse-dns>.NAME.I`, `ProgramArguments` `[NAME, --instance, I]`,
  `KeepAlive`, `StandardOutPath` and `StandardErrorPath` in the instance's log directory.
* **Windows SCM**: one service per instance, named `NAME-I`.
* **`NAME service install|uninstall|list --instance I`**: a subcommand std.service generates that writes (or removes,
  or lists) the platform's unit for an instance.  The same command everywhere; it is how instances are added on macOS
  and Windows, where a package cannot install a template.  On Linux it runs `systemctl enable --now NAME@I` (the template is packaged).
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
| 5 | a fleet | config management writes `I.toml` files (no registry to sync), or the program calls `cli.parse_files` with layers from its inventory; `cli.watch` reloads either |

Each rung adds a file or a key, never a rewrite of the one before.

## 5. Errors

All end with status 78 (`cli.CONFIG_EXIT`) except the compile-time ones, in the compiler's format.

```
error[CF010]: no instance `creative`
  = note: looked for creative.toml in /home/u/.config/tuff, /opt/tuff/etc/tuff, /etc/tuff
  = help: create /etc/tuff/creative.toml (`port = 25566` is enough), or give a file: `--instance ./creative.toml`
```

```
error[CF011]: `tuff` is the defaults every instance shares (tuff.toml), not an instance
  = help: run without --instance to use tuff.toml alone, or name an instance file such as /etc/tuff/survival.toml
```

```
error[CF012]: `port` cannot be shared: every instance would get the same one
 --> /etc/tuff/tuff.toml:3:1
  |
3 | port = 25565
  | ^^^^
  = help: move it to each instance's file (/etc/tuff/survival.toml, /etc/tuff/creative.toml)
```

```
error[CF013]: line 5 is not `key = value`
 --> /etc/tuff/survival.toml:5:6
  |
5 | port 25566
  |      ^
  = help: write `port = 25566`
```

```
error[CF014]: `Survival.EU` is not an instance name
  = note: an instance name (or an instance file's stem) uses only a-z, 0-9, `-` and `_`
  = help: use a dash: `survival-eu`
```

Compile time (the struct's field, the `@cli.app` token):

```
error[C0005]: field `config` takes the flag `--config` that @cli.app adds to name the config file
 --> src/main.charmi:12:9
   |
12 |     pub config: ?[]u8,
   |         ^^^^^^
   = help: rename the field, or rename the generated flag: `@cli.app(config_flag = "config-file")`
   = note: with `@cli.app(instances)` there is no --config; the file is `--instance PATH`
```

The same check covers every generated name: `help`, `print-config`, `config` (and `instance` from S2; std.cli
generates no `--version`).  The
`config_flag = ".."` option renames the flag and its variable (`NAME_CONFIG_FILE`).

Packager (in the `charmi package` format, at the manifest key):

```
error: `listen` cannot be packaged with `instances = true`: each instance listens on its own address
 --> charmi.toml:14:1
   = help: remove `listen`; set the address in each instance file (/etc/tuff/I.toml)
```

## 6. Gaps from Tuff, each resolved

| Gap | Resolution | Slice |
|---|---|---|
| a field `config` is silently taken by `--config` | C0005 at the field (std.cli's `@compile_error_at`, as every other `@cli` misuse) with help; `@cli.app(config_flag = "..")`; gone under `instances` | S1 |
| `cli.CONFIG_EXIT` documented, not exported | `pub const CONFIG_EXIT: u8 = 78` in std.cli, used by app.charmi's exits | S1 |
| `toml.entries` skips malformed lines | `Entries.next()` stops at a line it cannot read; `it.malformed() ?toml.Malformed` (line, column, text, reason) after the loop, as a scanner's `err()`; `@cli.app` reports it as CF013 | S1 |
| a `cli.parse` entry for an instance or an explicit path keeping credentials, warnings, snippets | `@cli.app(instances)` in `cli.parse`; `cli.parse_files` for given layers | S2 |
| env prefix per instance must not collide | one `NAME_` prefix; per-process environment (`%i.env`); section 2 | S2 |
| state and log dir helpers | `std.service.dirs`, `app.dirs(&env)` | S3 |

## 7. Before / after: Tuff (`tuff/charmi/src/tuff/config/app.charmi`, 443 lines)

Before: `with` (34 lines) plus `argv_of`, `var_in`, `instance_arg`, `search_roots`, `find`, `name_of`, `layered`,
`instance_text`, `state_dir`, `logs_dir`, `dirs`, `fail_instance`, `fail_parse`, `InstanceError`, `SHARED`,
`OWN_KEYS`, its own `CONFIG_EXIT`, and three tests of them: about 250 lines that rebuild `cli.parse` and lose its
credentials, unknown-variable warnings and line snippets on the instance path (`fail_parse` can only say
"` --> FILE (or the tuff.toml beside it)`").

After (the whole non-test part that changes):

```charmi
@cli.app("A Minecraft server (Charmi port of Tuff).", name = "tuff", instances)
pub const Options = struct {
    @cli.arg("State directory: server.properties, ops, whitelist, worlds (default: the instance's, else .)", per_instance)
    pub state_dir: ?[]u8,
    @cli.arg("World directory (default STATE_DIR/level-name)", per_instance) pub world: ?[]u8,
    @cli.arg("Port to listen on, over server-port (an instance sets one of the two)", per_instance) pub port: ?u16,
    @cli.arg("Address to listen on, over server-ip") pub bind: ?[]u8,
    ..                                                  // the other fields unchanged; `instance` is gone
}

/// Runs `body` with this run's settings: `tuff` alone, or the instance `--instance` names.
pub fn with(comptime B: fn(&Run) _, env: &Env, body: B) B.result {
    let app = cli.parse(Options, env)
    defer app.deinit()
    let dirs = app.dirs(&env)
    let dir = app.get().state_dir ?? dirs.state ?? "."
    defer var under = fmt("{}/logs", dir).to_string(env.allocator()).ok() ?? cli.fail(Options, env, "out of memory")
    body(&Run { opts: app.get(), instance: app.instance_name(), dir: dir, logs: dirs.logs ?? under.as_bytes() })
}
```

Kept, because only Tuff has them: `port_of` (an instance must set `port` or `server-port` in server.properties, a
file std.cli does not read), `define`/`set` (`-D KEY=VALUE` over server.properties), `fail`.  The three removed
tests move to std.cli's own (`tests/run/cli_instances.charmi`), generic.  Expected size: ~200 lines (443 now), with
the instance path gaining what it lacked.  The `per_instance` rule is the one Tuff rule that became generic: the shared
file setting `port`, `state-dir` or `world` is now CF012 at its line instead of a message without one.

## 8. Comparison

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

## 9. Slices

S1 (fixes, small): CONFIG_EXIT, the C0005 clash + `config_flag`, `toml.entries` malformed lines.  S2 (gated): `@cli.app(instances)`, `per_instance`, `parse_files`, credentials, `--print-config`.  S3:
`std.service.dirs`, `app.dirs(&env)`.  S4 (charmc tools): `[package.service] instances = true`, postinst/prerm, OCI env,
man FILES.  S5: Tuff adopts (in the Tuff repo), by-example page, ergonomics review.  S6 (later): `cli.watch` follows
both files of an instance.  S7: launchd backend (plists, macOS roots, `NAME service` on macOS).  S8: Windows SCM
backend (`NAME-I` services, `%ProgramData%` roots).  Order S1 -> S2 -> S3 -> S4 -> S5; S3 and S4 may run in parallel after S2.

## 10. Decisions (docs/decisions/unassigned/g63-*.md, numbered at landing)

* `g63-instance-model`: the wg-quick@ model: an instance is `/etc/NAME/I.toml`, no registry; `NAME` reserved; shared file from the
  instance file's own directory.
* `g63-instance-flag`: `@cli.app(instances)` replaces `--config`/`$NAME_CONFIG` with `--instance NAME|PATH`/`$NAME_INSTANCE`.
* `g63-instance-precedence`: precedence flag > credential > env > instance file > shared file > default; lists replace.
* `g63-instance-env-prefix`: one `NAME_` env prefix for every instance; isolation by per-process `%i.env`.
* `g63-per-instance`: `@cli.arg(per_instance)`; CF010..CF014.
* `g63-service-dirs`: `std.service.dirs` returns None where systemd and XDG say nothing; never creates.
* `g63-package-instances`: `[package.service] instances = true`: template and `NAME.target`, neither enabled, try-restart of the target on upgrade, `listen`/`ports`
  refused, credentials `NAME.I.key`.
* `g63-generated-flag-clash`: generated-flag clash is T07NN; `@cli.app(config_flag = "..")`; `toml.entries` reports malformed lines.

## 11. Open questions (with the default taken)

1. Ship a plain `NAME.service` next to the template when `instances = true`?  Default: no; a single-instance user
   runs `NAME@main`.  (A `both` value can come later.)
2. A `NAME.target` so `systemctl restart NAME.target` acts on all instances?  Answered (Tuff's user, 2026-11-29): yes;
   each instance has `PartOf=` and `WantedBy=NAME.target`, the package never enables it, upgrades restart through it.
3. Should `per_instance` imply required on an instance run?  Default: no; Tuff's port rule needs server.properties,
   and `?T` already says optional.  A `required_per_instance` modifier waits for a second adopter.
4. Instance names with dots (`eu.prod`)?  Answered (Tuff's user, 2026-11-29): no; names match `[a-z0-9_-]+`, and the
   error suggests a dash (`eu-prod`), for `--instance NAME` and for a path's file stem alike.

Questions 1 and 3 keep their defaults (Tuff's user, 2026-11-29).
