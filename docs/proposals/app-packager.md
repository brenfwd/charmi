# App packager: `charmi package` (proposal, build tool)

Status: approved (2026-11-22; section 11 "Decided"); being built in the units of docs/checklists/app-packager.md.  Slice id proposed: **12o**,
after 12n in `docs/spec/index.md` the build tool chapter.

The user's request: `charmi package` turns a package into a tarball that is a sysroot (`bin/`, `lib/` if any,
`share/man/`, `etc/` configs), with man pages generated from the program and a declarative config.  The bar is the
`charmi-language-feature` ergonomics gate: the right thing is the easy thing, errors point at the token, boilerplate is
generated at comptime.  `std.cli` (its flag, environment and config layering) and `std.wire` are the models.

The one-line pitch: **a program that already uses `cli.parse` gets a correct, reproducible, man-paged, completion-ready
release tarball from `charmi package` with zero new lines of code and zero new manifest keys.**  Everything else is
opt-in and climbs a ladder.

## 1. User-facing UX

### Commands

| Command | Does |
|---|---|
| `charmi package` | Release-builds the package for the host target and writes `target/package/NAME-VERSION-TRIPLE.tar.gz` and its `.sha256`. |
| `charmi package --target T` (repeatable), `--all-targets` | Cross-builds (12j) for each target; `--all-targets` takes `[package.dist] targets`. |
| `charmi package --dry-run` | Prints the sysroot tree with sizes and where each file came from (`generated from main.Args`, `README.md`), builds nothing it can reuse. |
| `charmi package --format deb,rpm,brew,oci` | Also writes the extra formats from the same metadata (section 5). |
| `charmi package --sign KEYFILE` | Writes `.minisig` signatures beside each artifact and the checksum file (section 2). |
| `charmi package verify FILE` | Checks a tarball against its checksum and signature; the release consumer's half. |
| `charmi man [CMD]` | Renders the generated man page in the terminal (`man -l`), for writing help text without packaging. |
| `charmi package --json` | NDJSON events (the shared `--json` event format): one `artifact` event per file written with its path, size and SHA-256. |

`charmi package` is a profile like any build: it uses `release` unless `--profile` says otherwise, so the build cache
(12a/12b) is shared with `charmi build --release`.

### `charmi.toml` keys

Every key is optional.  `name` and `version` (both already in `[package]`) are enough.

```toml
[package]
name = "greet"
version = "1.2.0"
description = "Say hello to people"        # default: the first line of the CLI struct's doc comment
license = "Apache-2.0"                     # SPDX; LICENSE* files are copied to share/doc/NAME/
authors = ["Ada <ada@example.com>"]        # man page AUTHORS section, deb Maintainer
homepage = "https://example.com/greet"     # man page SEE ALSO, brew/deb/rpm/OCI metadata

[package.dist]
targets = ["x86_64-linux", "aarch64-linux", "aarch64-macos"]   # default: host only
formats = ["tar.gz"]                       # tar.gz | tar.zst | deb | rpm | brew | oci
url = "https://github.com/o/greet/releases/download/v{version}/{archive}"   # brew formula, install docs
include = ["README.md", "CHANGELOG.md"]    # extra files to share/doc/NAME/ (LICENSE* always)
data = { "share/greet/templates" = "assets/templates" }   # extra data dirs (`lib/` is data only)

[package.service]                          # daemons only; section 5
kind = "notify"                            # simple | notify | oneshot
user = "dynamic"                           # dynamic (DynamicUser=yes) | NAME | root
state = true                               # StateDirectory=NAME, passed as --data-dir default
```

An unknown key is a note (as in `[build]`); a bad value is `K0001` at the value's token in `charmi.toml`, as
today.

### Before / after: a small CLI

Before (today), the program is already this:

```charmi
import std.cli

/// Say hello to people.
///
/// Greets each NAME on its own line.  With no NAME it greets the world.
///
/// # Examples
///
///     greet Ada Grace        # Hello, Ada! / Hello, Grace!
///     greet --shout          # HELLO, WORLD!
@cli.arg(exits = Exit)
pub const Args = struct {
    @cli.arg("Who to greet", positional) pub names: [][]u8,
    @cli.arg("Print in capitals", short = 's') pub shout: bool,
}

/// Exit status.
pub const Exit = enum(u8) {
    /// Everyone was greeted.
    Ok = 0,
    /// A name was empty.
    EmptyName = 1,
}

pub fn main(env: Env) !void {
    let args = cli.parse(Args, &env)
    defer args.deinit()
    ..
}
```

To ship it today a user writes a release script: build per target, copy the binary, hand-write `greet.1` in roff (and
keep it in sync with `--help`), write completions by hand, tar it with whatever mtimes and owners the machine has,
`sha256sum`, sign with an external tool.

After: the same source (the doc comment's `# Examples` section and the `Exit` enum are the only additions, and both
also improve `--help`), and

```
$ charmi package --all-targets
   Compiling greet v1.2.0 (release, x86_64-linux, aarch64-linux, aarch64-macos)
   Packaging greet-1.2.0-x86_64-linux.tar.gz (612 KiB)
   Packaging greet-1.2.0-aarch64-linux.tar.gz (598 KiB)
   Packaging greet-1.2.0-aarch64-macos.tar.gz (640 KiB)
    Finished 3 archives, checksums in target/package/SHA256SUMS
$ tar -tzf target/package/greet-1.2.0-x86_64-linux.tar.gz
greet-1.2.0-x86_64-linux/bin/greet
greet-1.2.0-x86_64-linux/share/bash-completion/completions/greet
greet-1.2.0-x86_64-linux/share/doc/greet/LICENSE
greet-1.2.0-x86_64-linux/share/doc/greet/THIRD_PARTY.md
greet-1.2.0-x86_64-linux/share/fish/vendor_completions.d/greet.fish
greet-1.2.0-x86_64-linux/share/man/man1/greet.1
greet-1.2.0-x86_64-linux/share/zsh/site-functions/_greet
```

`greet.1` has NAME, SYNOPSIS, DESCRIPTION, OPTIONS, EXAMPLES, EXIT STATUS, AUTHORS and SEE ALSO, all from the struct,
its doc comment and `[package]`.

### Before / after: a daemon

The daemon reads a config file, has a couple of flags, and runs under systemd.

```charmi
import std.cli
import std.service

/// Ring a doorbell over HTTP.
@cli.app                                           // flags + env vars + doorbell.toml, one struct (section 4)
pub const Doorbell = struct {
    /// Address to listen on.
    @cli.arg(short = 'l', default = "0.0.0.0:8080") pub listen: net.Addr,
    /// How long a ring is remembered.
    @cli.arg(default = "7d") pub keep: Duration,
    pub tls: Tls,                                  // a nested struct is a [tls] table and --tls-* flags
    /// Check the settings and exit.
    @cli.arg(no_file) pub check: bool,             // a flag, never a file key
}

/// TLS for the listener.  Off unless both files are set.
pub const Tls = struct {
    /// PEM certificate chain.
    pub cert: ?cli.Path,
    /// PEM private key.
    @cli.arg(secret) pub key: ?cli.Path,           // file and env only; `<secret>` in --print-config
}

pub fn main(env: Env) !void {
    let app = cli.parse(Doorbell, &env)            // errors at the file's line, the flag or the env var
    defer app.deinit()
    let server = try http.listen(app.get().listen)
    service.ready(&env)            // sd_notify READY=1 under systemd; nothing elsewhere
    ..
}
```

`charmi package` then adds, with no further code:

```
doorbell-0.4.0-x86_64-linux/bin/doorbell
doorbell-0.4.0-x86_64-linux/etc/doorbell/doorbell.toml        # every key, its default, its doc comment
doorbell-0.4.0-x86_64-linux/lib/systemd/system/doorbell.service
doorbell-0.4.0-x86_64-linux/share/man/man1/doorbell.1          # FILES and ENVIRONMENT sections filled in
doorbell-0.4.0-x86_64-linux/share/man/man5/doorbell.toml.5     # the config file's own page
...
```

A bad config value reads like a compile error, at the file's token:

```
error[CF003]: `keep` is not a duration
 --> /etc/doorbell/doorbell.toml:4:8
  |
4 | keep = "a week"
  |        ^^^^^^^^ expected a number and a unit
  |
  = help: write `keep = "7d"`; units are ms, s, m, h, d
  = note: the key is documented in doorbell.toml(5)
```

Every setting is also a flag (`--listen`, `--tls-cert`) and an environment variable (`DOORBELL_LISTEN`,
`DOORBELL_TLS_CERT`); layering is flag > env > file > default, as std.cli does.  Section 4 has the rules.

## 2. The archive

### Layout

One top directory `NAME-VERSION-TRIPLE/` (extracting anywhere is safe), below it an FHS prefix:

| Path | Holds | When |
|---|---|---|
| `bin/NAME` | the static executable | always |
| `etc/NAME/NAME.toml` | the generated defaults file | the program parses a `@cli.app` struct |
| `lib/systemd/system/NAME.service` | the unit | `[package.service]` |
| `lib/NAME/...`, `share/NAME/...` | data from `[package.dist] data` | given |
| `share/man/man1/NAME.1`, `man5/NAME.toml.5` | man pages | always / config |
| `share/{bash-completion,zsh,fish}/...` | completions | a CLI struct exists |
| `share/doc/NAME/` | `LICENSE*`, `include` files, `THIRD_PARTY.md` (every vendored dependency's license, as release charmc embeds them) | always |

**`lib/` never holds code.**  Every binary is fully static against LLVM-libc (macOS: libSystem only), so there is no
`.so` / `.dylib` to ship.  `charmi package` checks this: an executable with a dynamic section (`PT_INTERP`,
`DT_NEEDED`, or on macOS a load command other than libSystem) is error `P0101` naming the library; `[package.dist]
data` that contains an ELF shared object or Mach-O dylib is `P0102`.  These are a check, not a convention.

**Relocatable.**  The program finds its config without knowing the prefix: `cli.parse` of an `@cli.app` struct looks at `--config`, then
`$NAME_CONFIG`, then `$XDG_CONFIG_HOME/NAME/NAME.toml`, then `<exe>/../etc/NAME/NAME.toml`, then `/etc/NAME/NAME.toml`
(the first that exists).  The man page's FILES section lists the same order.  So `tar -xf ... -C /opt`, `--strip-components=1 -C /usr/local`, and a
`.deb` installing to `/usr` all work with the same binary.

### Reproducible

Two runs of `charmi package` on the same commit and toolchain (12n) produce byte-identical archives:

- entries sorted by path (bytewise), directories before their contents, every directory listed;
- mtime of every entry = `SOURCE_DATE_EPOCH` if set, else the commit time of `HEAD`, else 0;
- uid/gid 0, uname/gname `root`, mode `0755` for directories and executables, `0644` otherwise (no umask leak);
- ustar headers only (POSIX pax only for a path over 100 bytes, with no time or user records);
- gzip with header mtime 0, no file name, OS byte 255; zstd (if chosen) with a fixed level and no dictionary;
- the binary itself is already reproducible (relocatable cache, 12a2) and `charmi package` passes the build no path.

A test packages a fixture twice in two directories with different umasks and clocks and compares bytes; another
extracts with `tar` and checks owners and modes.

### Targets

`x86_64-linux`, `aarch64-linux` (12j's static cross builds) and `x86_64-macos`, `aarch64-macos`.  macOS archives
carry the linker's ad-hoc code signature (arm64 macOS will not run an unsigned binary); notarization needs Apple's
service and is an open question (section 7).  A target that cannot be built (no macOS SDK stubs on this host) is an
error naming `charmi target add`, not a skipped archive.

### Checksums and signatures

- `target/package/SHA256SUMS` (the `sha256sum -c` format) plus one `ARCHIVE.sha256` per archive.  SHA-256 comes from
  `std.crypto.hash` (aws-lc).
- `--sign KEYFILE` (or `[package.dist] sign-key = "KEYFILE"`; `--passphrase-file FILE` or `sign-passphrase-file`, else a prompt) signs each archive and `SHA256SUMS` with Ed25519 from
  `std.crypto.sign.ed25519` (aws-lc), written in the minisign file format (`.minisig`), so users verify with
  `minisign`, `rsign2` or `charmi package verify`.  Only the file format (base64 lines and a key id) is written in
  Charmi; every primitive is aws-lc's.  `charmi package keygen` writes a key pair (the secret key encrypted with a
  passphrase through `std.crypto.kdf` / `std.crypto.password`).
- **The hook.**  `[package.dist] sign = "command ARGS {file}"` runs an external signer instead (cosign, a cloud KMS
  CLI, gpg) for each artifact and keeps whatever files it writes.  The hook is the scaling rung for organisations
  whose keys never leave an HSM; Charmi still never implements a signature.

## 3. Man pages from std.cli

### One model, three renderers

Today `--help` is printed at run time by `write_help_of(T, ..)` walking the struct.  The change: a comptime function
`cli.doc(T)` builds one value, `cli.Doc`, holding everything a reader is told:

- name, one-line summary and long description (the struct's doc comment: first line, then the rest as Markdown);
- the synopsis (computed from positionals, required options, subcommands);
- options with short/long names, value name, help, default, env var, possible values (enums), `[required]`;
- subcommands, recursively, each with its own `Doc`;
- sections from doc-comment headings: `# Examples`, `# Notes`, `# See also` (any other heading becomes a man
  section of that name);
- exit status: from `@cli.arg(exits = Exit)`, an `enum(u8)` whose variants' doc comments explain them; always plus
  `2  usage error` (std.cli's own) when the program does not name 2;
- FILES and ENVIRONMENT: from `@cli.arg(env = ..)` fields and every setting of an `@cli.app` struct (section 4).

Three renderers read `Doc`: the terminal help (`--help`, wrapped to the terminal width, the long form; `-h` the short
form, as clap), roff (`cli.man(T)`, `man(7)` macros: `.TH`, `.SH`, `.TP`, `.B`, `.I`, escaping `-` as `\-` and
leading `.`/`'`), and Markdown (for `charmi doc`, so the package's docs page shows its command line).  `--help` and
the man page cannot disagree: they are two printings of one comptime value, and a test renders both for the corpus's
CLI programs and checks every option and subcommand appears in each.

### How `charmi package` gets the page without running the program

The program is not run (cross targets cannot run on the host, and running code at build time is what the build tool rules
out).  Instead, a new comptime facility (work item 12o-1):

```charmi
// std.build
/// Under `charmi package` (or `charmi build --emit-artifacts`) writes `bytes` to `target/<profile>/artifacts/PATH`, the tree `charmi package` archives at the same relative paths as the install prefix (`share/man/man1/..`, `etc/NAME/..`);
/// otherwise does nothing.  Comptime only.
pub fn emit(comptime path: []u8, comptime bytes: []u8) void
```

`cli.parse(T, ..)` (and `try_parse`, `parse_all`) call it in their comptime body when instantiated:
`emit("man/man1/" ++ build.program_name() ++ ".1", man(T))` (the binary's name: the package's, or its `[[bin]]`
entry's, section 7), the completions, the config defaults file.  So **any
program that calls `cli.parse` gets its man page for free**, and the artifacts are keyed in the build cache with the
compile (no extra build when they are not asked for).  Two different root types parsed in one program is error
`P010` at the second `cli.parse` call, with help: "name the program's command line: `[package.dist] cli =
\"main.Args\"`".  A subcommand's man page: one page with SUBCOMMANDS by default; `[package.dist] man = "split"` writes
`NAME-SUB.1` pages as git does.

Diagnostics for help text are compile errors at the annotation: an `exits` type that is not an `enum(u8)` (`P011` at
the `exits =` value), an `# Examples` block that is not indented code (`P012` at the doc line), an exit-status variant
with no doc comment (`P013` warning, at the variant).

## 4. Settings: flags, environment and config file from one struct (`@cli.app`)

**Recommendation: one struct, one annotation vocabulary, three sources.**  A program's settings are declared once.
Each field is, by default, a flag, an environment variable and a key of the config file; the program never asks
which one a value came from.  No second module (`std.config`) and no `Overrides(T)` adapter: two vocabularies for
one idea would be the boilerplate this proposal exists to remove.

### The annotations

`@cli.app` on the program's struct (instead of `@cli.arg` there) turns on all three sources for its fields.  A plain
`@cli.arg` struct keeps today's behaviour (flags only; `env =` opt-in per field; `config = true` flat files), so no
existing program starts reading new variables.

```charmi
@cli.app                                  // NAME.toml, NAME_* env vars, --config, --print-config
@cli.app(file = "rules", open)            // the file is rules.toml; unknown keys warn instead of failing
@cli.app(env_prefix = "DB")               // DB_* instead of NAME_*

// on a field (every part optional; the existing ones keep their meaning)
@cli.arg("help", short = 'p', default = "8080", env = "PORT", value_name = "N", example = "..")
@cli.arg(no_file)                         // a flag (and env var), never a file key: --check, --dry-run
@cli.arg(no_flag)                         // file and env only: a list of tables, a long policy
@cli.arg(no_env)                          // flag and file only
@cli.arg(secret)                          // file and env only (a flag would show in `ps`); `<secret>` when printed
```

**Is every key a flag?**  Yes, by default ("always"), because a setting you cannot override for one run is the
first thing an operator asks for.  The exceptions are explicit (`no_flag`), and two follow from the type: a `secret`
field is never a flag, and a list of tables (`[]Rule`) is not a flag (no readable command-line form).  A nested
struct `tls` gives `--tls-cert`, the file's `[tls] cert`, and `DOORBELL_TLS_CERT`.

### Precedence

flag > environment variable > config file > `default` > `None` / `false` (std.cli's existing order, unchanged).  A field with
none of them and not `?T` is required, and the error says every place it can be given.  Lists replace, never merge
(a flag `--peer a` replaces the file's `peers`), as Cargo and kubectl do; merging is a surprise nobody debugs well.

### Environment variables

Yes, for every setting of an `@cli.app` struct, flags included.  Name: the env prefix (the program's name, `-` as
`_`, upper case), `_`, the key path in upper snake case: `doorbell --tls-cert` is `DOORBELL_TLS_CERT`.  `env = "PORT"`
replaces the name (one name per field, never two, so `--print-config` can say which one was read).  A list reads a
comma-separated value (`DOORBELL_PEERS=a,b`); a list of tables has no variable.  `--config` itself is
`DOORBELL_CONFIG`.

### `.env` files

**No, not in the program.**  A `.env` file read by the binary is a development convenience that ends up deployed
with secrets in it, and its precedence is never what anyone expects.  Instead: `charmi run --env-file .env` (and
`charmi test`) loads one for development; in production the systemd unit gets an optional
`EnvironmentFile=-/etc/NAME/NAME.env` (mode 0600, written empty by the .deb), which is where secrets go.

### How it shows

`-h` lists flags as today.  `--help` adds, per option, its default and its other names:

```
  -l, --listen <ADDR>      Address to listen on
                           [default: 0.0.0.0:8080] [env: DOORBELL_LISTEN] [file: listen]
      --tls-cert <PATH>    PEM certificate chain   [env: DOORBELL_TLS_CERT] [file: tls.cert]
      --check              Check the settings and exit
Settings only in the file or environment:
      tls.key              PEM private key (secret) [env: DOORBELL_TLS_KEY]
```

The man page has OPTIONS (as `--help`), ENVIRONMENT (every variable, alphabetically), FILES (the search order and
the defaults file) and a `NAME.toml(5)` page with every key, its type, default and doc comment.  `--print-config`
prints each value and its source (`flag`, `env DOORBELL_KEEP`, `/etc/doorbell/doorbell.toml:4`, `default`).

### Errors point at the source that gave the value

One error format (the compiler's), with the location of whichever layer won:

```
error[CF003]: `keep` is not a duration                  error[CF003]: `keep` is not a duration
 --> /etc/doorbell/doorbell.toml:4:8                     --> command line, argument 2
  |                                                       |
4 | keep = "a week"                                      | doorbell --keep "a week"
  |        ^^^^^^^^ expected a number and a unit          |                 ^^^^^^^^ expected a number and a unit

error[CF003]: `keep` is not a duration
 --> environment variable DOORBELL_KEEP
  |
  | DOORBELL_KEEP=a week
  |               ^^^^^^ expected a number and a unit
  = help: units are ms, s, m, h, d: `DOORBELL_KEEP=7d`
```

A value that overrides a lower layer adds `note: this overrides keep = "7d" at /etc/doorbell/doorbell.toml:4`, only
when the override is the one that failed.  An unknown key in the file is an error with the nearest known key ("did you
mean `listen`?"); an unknown `DOORBELL_*` variable is a warning (the environment is shared with other programs).
Checks across fields are a method `fn check(self: &Self) ?cli.Problem` naming a field (`cli.Problem.at("tls.key",
"set with tls.cert")`); the error points at whichever source set that field.  All errors exit 2 for the command
line and 78 (`EX_CONFIG`) for the file and environment.

### What is generated at comptime

The parser (one cursor for all three sources), the defaults file `etc/NAME/NAME.toml` (every key, its doc comment
as a comment, its default; required keys commented out with `example`), `NAME.toml(5)`, ENVIRONMENT and FILES,
completions for the flags, and `--print-config`.

Types: the scalars std.cli reads (integers, `Range`, floats, text, enums, `Duration`, `ByteSize`, `cli.Path`, a type
with `cli_parse`), `?T`, `[]T` (TOML arrays), nested structs (tables), `[]Struct` (arrays of tables, `no_flag`).

**Errors at the right line** need a TOML reader that keeps spans: `std.toml` today is std.cli's small reader (no
arrays, no positions); work item 12o-6a grows it into a full TOML 1.0 reader with a span per value.  Reload (SIGHUP) is
out of scope for v1; `cli.reload(T, &env)` can come later.  the `config = true` of std.cli becomes `@cli.app` with every
field `no_env` and a flat file, and is kept as an alias.

## 5. The scaling ladder (optional extras)

The hobby → Google-scale rule: each rung is one more key, never a rewrite.

| Rung | Who | What they add | What they get |
|---|---|---|---|
| 0 | a hobby CLI | nothing | tarball, man page, completions, checksums |
| 1 | a published tool | `[package.dist] targets`, `--sign` | multi-target release, signatures, `SHA256SUMS` |
| 2 | a self-hosted daemon | `@cli.app`, `[package.service]` | defaults file, config man page, systemd unit, `service.ready` |
| 3 | distro users | `formats = ["deb", "rpm", "brew"]`, `url` | packages and a Homebrew formula from the same metadata |
| 4 | a container platform | `formats = ["oci"]` | a from-scratch OCI image |
| 5 | an organisation | `sign = "cosign .."`, `[package.dist] sbom = true`, CI | HSM signing, an SPDX SBOM from `charmi.lock` and the vendored-deps list |

**systemd unit** (`[package.service]`): `ExecStart=/usr/bin/NAME` (the path follows the install prefix in a .deb;
`charmi package` writes it for `/usr` and the tarball's README section says to edit it for another prefix), `Type=`
from `kind`, `DynamicUser=yes` by default, and a hardening set on by default (`NoNewPrivileges`, `ProtectSystem=strict`,
`ProtectHome`, `PrivateTmp`, `RestrictAddressFamilies` from what the program imports: `std.net` adds `AF_INET
AF_INET6`, nothing else adds `AF_UNIX` only).  `state = true` adds `StateDirectory=NAME` and passes its path as the
default of a `cli.Path` field named `data_dir`.  `std.service.ready(&env)` sends `READY=1` to `$NOTIFY_SOCKET` (a
datagram; no-op without it); on macOS the same table writes a launchd plist in `share/NAME/` (rung 2 on macOS).
Socket activation (`std.service.listeners`) is a later rung.

**Shell completions**: bash, zsh, fish scripts generated from `cli.Doc` (subcommands, flags, enum values, `cli.Path`
as file completion).  Static scripts, no callback into the binary, so they work for a cross-built archive.

**.deb**: written natively (an `ar` archive of `control.tar.gz` and `data.tar.gz` with the same reproducible tar
writer); `Package`, `Version`, `Architecture`, `Maintainer`, `Description`, `Homepage` from `[package]`; conffiles
for `etc/`; a postinst that runs `systemctl daemon-reload` only when a unit is present.  No `Depends:` (static).
**.rpm**: written natively (rpm v4 lead, header, payload as cpio + gzip); larger because rpm's header format is.
**Homebrew**: a formula `.rb` with one `url`/`sha256` per macOS and Linux target from `[package.dist] url`, `bin.install`,
`man1.install`, completions; written to `target/package/NAME.rb` for the user's tap.
**OCI**: an image layout directory (or `docker load`-able tar) with one layer: the sysroot under `/` (binary in
`/usr/bin`, config in `/etc`), `Entrypoint`, `ExposedPorts` if `[package.service] ports` is set, labels from
`[package]`, from scratch (static binaries need no base image).  Multi-arch index for the Linux targets.  Digests are
`std.crypto.hash` SHA-256.  Pushing to a registry is out of scope (`crane`/`skopeo` push a layout).

## 6. Comparison

| | cargo-dist | goreleaser | nfpm | Zig `install` step | `charmi package` |
|---|---|---|---|---|---|
| Config | `[workspace.metadata.dist]` in Cargo.toml | `.goreleaser.yaml` | `nfpm.yaml` | `build.zig` code | `charmi.toml` keys, all optional |
| Build | cargo, per target in CI | go build | none (packages files) | yes | yes (12j cross) |
| Archive | tar.xz/zip, top dir | tar.gz/zip | n/a | `zig-out/` prefix, no archive | reproducible tar.gz/zst, FHS prefix |
| Man pages | no (clap_mangen in build.rs, by hand) | via hooks running the binary | files given | `installFile` | generated at comptime from the CLI struct |
| Completions | no | via hooks | files given | no | generated |
| Config file + docs | no | no | files given | no | `@cli.app`: one struct gives flags, env, file, defaults file, man(5) |
| deb/rpm | no (msi, installers) | via nfpm | yes (deb, rpm, apk, arch) | no | deb, rpm natively |
| Homebrew | yes | yes | no | no | yes |
| OCI | no | yes (docker) | no | no | yes, from scratch, no Docker needed |
| Signing | via GitHub attestations | cosign/gpg external | gpg | no | Ed25519 (aws-lc) + external hook |
| Windows | zip, msi, PowerShell installer | zip, scoop, winget, nsis | msi no | `.exe` install | zip, scoop, winget, later MSI (section 9) |
| CI generation | yes (GitHub Actions) | no (an action runs it) | no | no | `--ci github` (section 10) |

What we take: cargo-dist's "zero config gives a correct release" and per-target archive naming; goreleaser's single
metadata feeding many formats; nfpm's minimal deb/rpm field set; Zig's idea that the install prefix is the layout.
What is new: man pages, completions and the config file are not files the user writes or a hook that runs the
binary; they are comptime products of the types the program already declares (as `std.wire` derives codecs), so they
cannot drift and they work for cross targets.  In Rust this takes clap + clap_mangen + clap_complete + a build.rs +
a config crate with its own schema; in Go cobra's doc generator runs the program; Swift ArgumentParser's
`generate-manual` plugin also runs it.

## 7. Several programs per package

A package may ship more than one program (`tailscale` and `tailscaled`, `git` and its helpers).  Today a package
has one entry (`[package] main`).

```toml
[package]
name = "tailscale"
version = "1.80.0"
description = "A mesh VPN"

[[bin]]
name = "tailscale"                 # the client
main = "cli.main"                  # module; default src/bin/NAME.charmi's main

[[bin]]
name = "tailscaled"                # the daemon
main = "daemon.main"
service = { kind = "notify", user = "root", state = true }   # this program's unit

[package.dist]
overview = "docs/overview.md"      # tailscale(7); default: the root module's doc comment
```

- **Discovery.**  With no `[[bin]]`, a package is one program named after it (today's behaviour).  Files under
  `src/bin/*.charmi` with a `main` are programs named by their stems, as Cargo does; `[[bin]]` names or overrides them.
  `charmi build`, `run`, `test` take `--bin NAME` (one) or `--bins` (all); `run` with several and no `--bin` is error
  `K0006` (the proposal's `X0101` was taken), listing them.
- **Man pages.**  Each program gets its own `NAME(1)` from its own CLI struct (`build.program_name()` in 12o-1's
  `emit`).  The package gets one shared page, `PACKAGE(7)`, from `overview` (Markdown) or the root module's doc
  comment: what the parts are and how they fit.  Every page's SEE ALSO lists its siblings and the overview, and
  `NAME.toml(5)` for each settings file.
- **Shared settings.**  Two programs that parse the same `@cli.app` struct share one file (`etc/PACKAGE/FILE.toml`,
  written once).  Programs with their own structs get their own files; two different structs claiming one file name
  is refused by `charmi package` (the proposal's `P014`: the packager sees each program's artifacts, not one compile).
- **Services.**  `service` on a `[[bin]]` entry (same keys as `[package.service]`, which stays as the shorthand for a
  one-program package) gives that program a unit, `NAME.service`.  A daemon and its client are the common shape: the
  unit is the daemon's, the client only gets completions.  `after = ["other-bin"]` orders units in one package.
- **Packages.**  One archive (`tailscale-1.80.0-TRIPLE.tar.gz`) with every program in `bin/`; one .deb / .rpm /
  formula / image (the OCI `Entrypoint` is the program with `service`, or `[package.dist] entrypoint`).

## 8. Code signing and notarization: the seam

Notarization is not built now; the seam is, so it (and Windows Authenticode, section 9) slots in without changing
the pipeline.  `charmi package` runs in fixed stages, and two hook points sit between them:

```
build -> post-link hook (per binary) -> stage sysroot -> generate (man, completions, units)
      -> archive -> post-archive hook (per archive) -> checksums -> signatures (minisign / sign =)
```

```toml
[package.dist.hooks."aarch64-macos"]          # per target, or [package.dist.hooks] for every target
post-link = "codesign --sign 'Developer ID Application: ..' --options runtime --timestamp {binary}"
post-archive = "xcrun notarytool submit {archive} --keychain-profile ci --wait"
```

- `post-link` receives each linked binary before it is copied into the sysroot (`{binary}`, `{target}`, `{name}`); it
  may rewrite the file in place (code signatures do).  `post-archive` receives each archive (`{archive}`); it may
  write files beside it, which are uploaded with it.  Checksums and minisign signatures are computed after both, so
  they cover the signed bytes.
- Hooks run on the host doing the packaging; a hook for a macOS target on a Linux host is error `P020` ("this hook
  needs a macOS host; run it in the macOS CI job"), which section 10's workflow arranges.  A failing hook fails the
  package with its output.  Environment: only `PATH`, `HOME` and variables named in `pass-env = [..]` (secrets).
- Notarization accepts zip, pkg and dmg, not tar.gz: `formats = ["zip"]` for macOS targets writes a reproducible
  zip (the same writer as Windows) for `post-archive` to submit; the tar.gz stays for curl-pipe installs.  Stapling
  does not apply to bare binaries, so nothing re-archives after notarization.
- **Reproducibility with signatures.**  A signed binary is not reproducible by others.  `charmi package` keeps the
  unsigned archive's checksum in `SHA256SUMS.unsigned`; `charmi package verify --reproduce` rebuilds and strips the
  signature (Mach-O `LC_CODE_SIGNATURE`, PE certificate table) before comparing.
- Later, built in: `notarize = { profile = "ci" }` expands to the hooks above; same seam, no new stage.

## 9. Windows

Charmi has no Windows target today (WASI only).  This section specifies what the packager needs; the target
itself (std.sys and std.os on Win32, the PE/COFF link, threads, files, sockets, processes, unwinding) is its own phase
of several L slices and comes first.

### Fully static on Windows

The rule's meaning on Windows: **no C runtime DLL and no third-party DLL**.  The binary imports only system DLLs
that are the operating system's ABI, as libSystem is on macOS: `kernel32.dll`, `ntdll.dll`, `advapi32.dll`
(services, registry), `ws2_32.dll` (sockets), `bcrypt.dll` (aws-lc's random numbers), `crypt32.dll` (the system trust
store, if TLS asks for it).  Never `ucrtbase.dll`, `msvcrt.dll`, `vcruntime*.dll` or `api-ms-win-crt-*`.  `P0101`
checks the import table against that list.

- **libc.**  LLVM-libc, built for Windows from its own sources, for what it provides (strings, math, conversions,
  allocation front ends); Charmi's std calls Win32 directly for I/O, threads, memory and time, as Go and Zig do.
  No UCRT: neither the DLL nor the static `libucrt.lib` (Microsoft-licensed, outside the license allowlist, and it
  needs the Windows SDK).  A C function vendored code needs that LLVM-libc lacks on Windows is a shim in std over
  Win32, recorded with the dep.
- **Link.**  `lld-link /NODEFAULTLIB` with import libraries generated from vendored `.def` files (`llvm-dlltool`), so
  Windows binaries cross-build from Linux with no Windows SDK; `/SUBSYSTEM:CONSOLE`, `/DYNAMICBASE`, `/HIGHENTROPYVA`,
  `/guard:cf` where LLVM supports it.
- **Resources**, written natively as a COFF `.res`: `VERSIONINFO` from `[package]` (name, version, description,
  copyright from `authors` and `license`), an application manifest (UTF-8 active code page so `[]u8` paths are UTF-8,
  `longPathAware`, `asInvoker`), and `[package.windows] icon = "assets/app.ico"`.

Targets: `x86_64-windows`, `aarch64-windows`.

### Archive layout

`NAME-VERSION-x86_64-windows.zip`, a top folder as on Unix, the same tree with Windows names:

```
NAME-1.2.0-x86_64-windows\bin\NAME.exe               every [[bin]] as NAME.exe
NAME-1.2.0-x86_64-windows\etc\NAME\NAME.toml         the defaults file, CRLF-free (Notepad reads LF)
NAME-1.2.0-x86_64-windows\share\doc\NAME\NAME.html   the manual: cli.Doc's Markdown through charmi doc's renderer
NAME-1.2.0-x86_64-windows\share\doc\NAME\LICENSE, THIRD_PARTY.md
NAME-1.2.0-x86_64-windows\share\powershell\NAME.ps1  completions (Register-ArgumentCompleter, from cli.Doc)
```

No roff pages (no `man` on Windows); the HTML page is the same content.  The zip is reproducible: entries sorted,
DOS time 1980-01-01 (or `SOURCE_DATE_EPOCH`), no extra fields, fixed external attributes, deflate from std.compress.

### Where settings live

The search order keeps its shape: `--config`, `NAME_CONFIG`, `%APPDATA%\NAME\NAME.toml` (per user, roaming; the
XDG analogue), beside the binary (`<exe>\..\etc\NAME\NAME.toml`, the portable install), then
`%ProgramData%\NAME\NAME.toml` (machine-wide; the `/etc` analogue).  `state = true` maps to
`%ProgramData%\NAME\data` for a service and `%LOCALAPPDATA%\NAME` for a user program.  Environment variable names are
the same (Windows compares them case-insensitively, which changes nothing).  FILES in the HTML manual lists the
Windows paths on the Windows target.

### Services

`std.service` on Windows talks to the Service Control Manager: when started by the SCM, `cli.parse` notices
(`StartServiceCtrlDispatcherW` succeeds) and runs `main` on the service thread; `service.ready(&env)` reports
`SERVICE_RUNNING`; a stop or shutdown request arrives as the same shutdown signal `std.os.signal` delivers for
SIGTERM, so one `main` serves systemd, launchd and the SCM.  `[package.service]` gives: account `NT SERVICE\NAME` (a
virtual account; `user = "dynamic"`'s analogue) or `LocalSystem` for `user = "root"`, start type automatic (delayed),
recovery "restart after 5 s, twice".  The zip's README gives the `sc.exe create` line; the MSI installs it.

### Installers (a ladder again)

| Rung | Format | How |
|---|---|---|
| 0 | zip | always, as above |
| 1 | scoop | a manifest JSON (`url`, `hash`, `bin`, `persist: etc`) per release, for the user's bucket |
| 1 | winget | manifests YAML (`InstallerType: zip`, `NestedInstallerType: portable`), for a PR to winget-pkgs |
| 2 | MSI | written natively (the compound-file container and the MSI database tables): per-machine install to `%ProgramFiles%\NAME`, PATH entry, `ServiceInstall`/`ServiceControl` for a service, upgrade code from the package id, uninstall; what enterprises deploy with Intune / GPO |

No WiX (a .NET toolchain on Windows only, and MS-RL) and no NSIS: the MSI writer is Charmi's, as the .deb's is.

### Signing (Authenticode)

The `post-link` hook of section 8 on Windows targets: `signtool sign /fd sha256 /tr URL {binary}` on a Windows host,
or `jsign` / `osslsigncode` / Azure Trusted Signing from Linux.  The MSI is signed by `post-archive`.  Charmi does not
compute Authenticode itself in v1; the keys are nearly always in an HSM or a cloud signer, which the hook already
reaches.  SmartScreen reputation follows the certificate, not anything the packager controls.

## 10. CI generation: `charmi package --ci github`

```
$ charmi package --ci github
     Created .github/workflows/release.yml (targets: x86_64-linux, aarch64-linux, aarch64-macos, x86_64-windows)
        Note set `[package.dist.ci] sign-secret = "NAME"` to sign with minisign; keyless attestations need no secret
```

The file starts `# generated by charmi package --ci github from charmi.toml; edit charmi.toml and rerun`.  It is
not edited by hand; `charmi package --ci github --check` fails when it is stale, and the workflow runs that check
first (cargo-dist's model).  Customisation goes through `[package.dist.ci]` and the hooks, never through YAML edits.

### The workflow

- **Triggers.**  A pushed tag `v*`, which must equal `v` + `[package] version` (the plan job fails with both values
  otherwise); `pull_request` runs the same jobs with `--dry-run` and no upload, so a broken release is caught before
  the tag; `workflow_dispatch` for a manual dry run.
- **plan** (ubuntu): installs the pinned toolchain (the `toolchain` hash of 12n; downloads that release of charmi and
  checks its SHA-256 against the value written into the workflow), runs `--ci github --check`, and
  `charmi package --plan --json`, which prints the matrix: target, runner, formats, hooks.
- **build** (matrix): Linux and Windows targets cross-build on `ubuntu-24.04` (static, no SDK); macOS targets on
  `macos-14` (Apple's SDK, ad-hoc or Developer ID signing, notarization through the hooks).  Each job runs
  `charmi package --target T`, then uploads `target/package/*` as an artifact.  `~/.cache/charmi` is cached by
  `charmi.lock` and the toolchain hash.
- **reproduce** (ubuntu, a second, independent job): rebuilds the Linux and Windows archives from scratch (no cache)
  and compares them with the build job's `SHA256SUMS.unsigned`; a difference fails the release and prints the
  first differing entry (`charmi package verify --reproduce --diff`).
- **release** (needs all): downloads the artifacts, merges `SHA256SUMS`, signs, creates the GitHub release with notes
  from `CHANGELOG.md`'s section for this version (or the tag message), uploads everything; optionally pushes the
  Homebrew formula to `[package.dist.ci] tap = "owner/homebrew-tap"` (secret `TAP_TOKEN`) and attaches the scoop and
  winget manifests.
- **Signing**, either or both: **keyed**, minisign with the GitHub secret named by `[package.dist.ci] sign-secret` (and
  `sign-passphrase-secret`), which the workflow writes to a key file and passes as `--sign`; **keyless**, GitHub's OIDC token and `actions/attest-build-provenance` (SLSA build
  provenance in Sigstore, verified with `gh attestation verify`), on by default because it needs no secret.  Apple and
  Windows signing read secrets named in `pass-env` of their hooks (`APPLE_API_KEY`, `AZURE_TENANT_ID`, ..), with the
  steps omitted when the hooks are not configured.
- **Hygiene.**  Every third-party action is pinned by commit SHA (with the tag as a comment); `permissions:` is
  `contents: read` by default and `contents: write`, `id-token: write`, `attestations: write` only on the release job;
  no `pull_request_target`; tag-triggered jobs only.

```toml
[package.dist.ci]
provider = "github"              # the only one in v1
tap = "owner/homebrew-tap"       # optional
keyless = true                   # default
pr-dry-run = true                # default
```

**Other providers later**: Forgejo / Gitea Actions next (nearly the same YAML; one slice, S), then GitLab CI (S).  The
plan JSON is the provider-neutral part, so each provider is only a template.

## 11. Slices, order and open questions

Each slice is one lane with its own checklist (`docs/checklists/phase12o-*.md`) and passes the language-feature gate
where it adds user-facing API.

| Slice | Size | Content | Needs |
|---|---|---|---|
| 12o-1 comptime artifacts | M | `std.build.emit`, `charmi build --emit-artifacts`, cache keying, `P010`.  std uses it, so two phases (`charmi-seed`): charmc support, seed refresh, then std calls it. | - |
| 12o-2 one help model + man | M | `cli.Doc`, terminal/roff/Markdown renderers, doc-comment sections, `exits`, `charmi man`, help/man agreement test, `P011..P013` | 12o-1 |
| 12o-3 the tarball | M | `std.archive.tar` writer (reproducible), `charmi package` (host + `--target`), layout, `P0101`/`P0102` static checks, licenses/THIRD_PARTY, `SHA256SUMS`, `--dry-run`, `--json` | 12o-2 |
| 12o-4 completions | S | bash/zsh/fish from `cli.Doc` | 12o-2 |
| 12o-5 signing | S | minisign-format Ed25519 via std.crypto, `keygen`, `verify`, `sign =` hook | 12o-3 |
| 12o-6a TOML with spans | M | std.toml grows to TOML 1.0 (arrays, tables, arrays of tables, escapes) with a span per value; charmc's reader untouched | - |
| 12o-6b `@cli.app` | L | one struct for flags, env and file: `no_file`/`no_flag`/`no_env`/`secret`, env naming, precedence, errors at the source (file line, argument, variable), `check`, `--print-config` sources, defaults file, man(5), FILES/ENVIRONMENT, search order, `charmi run --env-file` | 12o-2, 12o-6a |
| 12o-7 services | M | `[package.service]`, systemd unit + hardening, launchd plist, `std.service.ready` | 12o-3 |
| 12o-8 deb + Homebrew | M | native .deb, formula `.rb` | 12o-3 |
| 12o-9 rpm | M | native rpm v4 | 12o-8 |
| 12o-10 OCI | M | image layout, multi-arch index | 12o-3 |
| 12o-11 several programs | M | `[[bin]]`, `src/bin/` discovery, `--bin`/`--bins` in build/run/test, `program_name()`, `PACKAGE(7)`, SEE ALSO links, per-bin `service`, `P014`, `X0101` | 12o-2, 12o-3 |
| 12o-12 hook seam | S | the stage pipeline, `post-link` / `post-archive` hooks per target, `pass-env`, `P020`, reproducible zip for macOS, `SHA256SUMS.unsigned`, `verify --reproduce` | 12o-3 |
| 12o-13 CI: GitHub | M | `--ci github` / `--check`, `--plan --json`, plan/build/reproduce/release jobs, minisign secret + keyless attestation, tap push, pinned actions | 12o-5, 12o-12 |
| 12o-14 CI: Forgejo, GitLab | S each | templates over the same plan | 12o-13 |
| W (prerequisite) Windows target | L x several | its own phase: std.sys/std.os on Win32, LLVM-libc for Windows + shims, lld-link with generated import libs, threads, fs, sockets, processes, unwinding | - |
| 12o-15 Windows archive | M | `.exe`, resources (version, manifest, icon), zip layout, HTML manual, PowerShell completions, import-table `P0101`, Windows config paths | W, 12o-12 |
| 12o-16 Windows services | M | SCM in `std.service`, virtual account, recovery | W, 12o-7 |
| 12o-17 scoop + winget | S | manifests from the same metadata | 12o-15 |
| 12o-18 MSI | L | native MSI writer, PATH, `ServiceInstall`, upgrades | 12o-16 |

Order: 1, 2, 3, then 4, 5, 12 in parallel (v1: a signed, man-paged, completing release tarball), then 6a, 6b, 11
and 13, then 7, 8, 10 in parallel, 9 and 14.  Windows (15..18) follows its target phase, which can start any time
in parallel.

### Decided (the user, 2026-11-22)

1. **Top directory in the archive**: yes, `NAME-VERSION-TRIPLE/`; no `--flat` mode.
2. **Compression**: `tar.gz` now; `tar.zst` once zstd (BSD) is vendored through `./x deps`.
3. **Config search order**: beside the binary before `/etc` (section 2), so one binary serves every prefix.
4. **Unknown config keys**: an error; `@cli.app(open)` makes them warnings.
5. **Signatures**: minisign (Ed25519 from aws-lc), plus the external signer hook (`sign =`).
6. **Config errors exit 78** (`EX_CONFIG`), listed in EXIT STATUS automatically.
7. **The command is `charmi package`.**
8. **CA roots in OCI images**: bundled when the program imports `std.crypto.tls`; `[package.dist] ca-roots = false`
   turns it off.
9. **Notarization**: not now; the seam of section 8 is specified so it slots in.
10. **Windows** (section 9) and **CI generation** (section 10): specified now.

### Open questions (with the default this proposal takes)

1. **Every setting a flag, or only on request?**  Default: every setting of an `@cli.app` struct (section 4), with
   `no_flag` and `secret` as exceptions.
2. **`.env` files**: default no in the program; `charmi run --env-file` for development and systemd's
   `EnvironmentFile` for production secrets.
3. **Lists across layers**: default replace, never merge.
4. **Windows C runtime**: default LLVM-libc plus std shims over Win32, no UCRT; if a vendored C library cannot work
   that way, the fallback is to port the shim, not to link UCRT.
5. **MSI writer**: default native (no WiX); scoop and winget first.
6. **Keyless signing in CI**: default on (GitHub attestations); minisign added when the secret exists.
