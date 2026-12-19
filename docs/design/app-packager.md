# App packager: `charmi package`

`charmi package` turns a package into archives that are a sysroot (`bin/`, `share/man/`, `etc/` configs), with man
pages and completions generated from the program and a declarative manifest.  The bar is the one for every Charmi
feature: the right thing is the easy thing, errors point at the token, boilerplate is generated at comptime.
`std.cli` (its flag, environment and config layering) and `std.wire` are the models.

The pitch: **a program that already uses `cli.parse` gets a reproducible, man-paged, completion-ready release
tarball from `charmi package` with zero new lines of code and zero new manifest keys.**  Everything else is opt-in
and climbs a ladder.  `charmi help package` is the reference for the command line; this note holds the reasons.

## 1. User-facing UX

### Commands

| Command | Does |
|---|---|
| `charmi package` | Release-builds the package for the host target and writes `target/package/NAME-VERSION-TARGET.tar.gz`, its `.sha256` and `SHA256SUMS`. |
| `charmi package --target T` (repeatable), `--all-targets` | Cross-builds for each target; `--all-targets` takes `[package.dist] targets`. |
| `charmi package --dry-run` | Prints the sysroot tree with sizes and where each file came from (`build artifacts`, `[package.service]`, `LICENSE*`); the binary is still built (the build cache reuses an unchanged one), no archive is made. |
| `charmi package --show PATH` | Prints one staged generated file (`lib/systemd/system/NAME.service`) without building the binary. |
| `charmi package --format deb,rpm,brew,oci,zip` | Also writes the extra formats from the same metadata (section 5). |
| `charmi package --sign KEYFILE` | Writes `.minisig` signatures beside each artifact and the checksum file (section 2). |
| `charmi package keygen`, `charmi package verify FILE` | Writes a key pair; checks an archive against its checksum and signature (`--reproduce` rebuilds and compares). |
| `charmi man [CMD]` | Renders the generated man page in the terminal (`man -l`), for writing help text without packaging. |
| `charmi package --json` | NDJSON events: `staged` per staged file, `artifact` per file written (path, profile, size, SHA-256), then `finished`. |

`charmi package` is a profile like any build: it uses `release`, so the build cache is shared with
`charmi build --release`.

### `charmi.toml` keys

Every key is optional except `name` and `version`.

```toml
[package]
name = "greet"
version = "1.2.0"
description = "Say hello to people"        # unit Description, deb, rpm and OCI metadata
license = "Apache-2.0"                     # SPDX; LICENSE* files are copied to share/doc/NAME/
authors = ["Ada <ada@example.com>"]        # deb Maintainer (the first author)
homepage = "https://example.com/greet"     # unit Documentation, brew/deb/rpm/OCI metadata

[package.dist]
targets = ["x86_64-linux", "aarch64-linux", "aarch64-macos"]   # default: host only
formats = ["deb", "rpm", "oci", "zip"]     # tar.gz is always written; brew needs `url`
url = "https://github.com/o/greet/releases/download/v{version}/{archive}"   # brew formula
include = ["README.md", "CHANGELOG.md"]    # extra files to share/doc/NAME/ (LICENSE* always)

[package.service]                          # daemons only; section 5
kind = "notify"                            # simple | notify | oneshot
user = "dynamic"                           # dynamic (DynamicUser=yes) | NAME | root
state = true                               # StateDirectory=NAME
```

An unknown key is a note (as in `[build]`); a bad value is an error at the value's token in `charmi.toml`.

### Before / after: a small CLI

Before, the program is already this:

```charmi
import std.cli

/// Say hello to people.
pub const Args = struct {
    @cli.arg("Who to greet", positional) pub names: [][]u8,
    @cli.arg("Print in capitals", short = 's') pub shout: bool,
}

pub fn main(env: &Env) !void {
    let args = cli.parse(Args, env)
    defer args.deinit()
    for n in args.get().names { env.stdout().println("Hello, {}!", n) }
}
```

To ship it without the packager a user writes a release script: build per target, copy the binary, hand-write
`greet.1` in roff (and keep it in sync with `--help`), write completions by hand, tar it with whatever mtimes and
owners the machine has, `sha256sum`, sign with an external tool.

After: the same source, and `charmi package --all-targets` writes, per target, an archive whose tree is

```
greet-1.2.0-x86_64-linux/bin/greet
greet-1.2.0-x86_64-linux/share/bash-completion/completions/greet
greet-1.2.0-x86_64-linux/share/doc/greet/LICENSE
greet-1.2.0-x86_64-linux/share/doc/greet/THIRD_PARTY.md
greet-1.2.0-x86_64-linux/share/fish/vendor_completions.d/greet.fish
greet-1.2.0-x86_64-linux/share/man/man1/greet.1
greet-1.2.0-x86_64-linux/share/zsh/site-functions/_greet
```

`greet.1` has NAME, SYNOPSIS and OPTIONS (and ENVIRONMENT and FILES for an `@cli.app` program), all from the struct.

### Before / after: a daemon

The daemon reads a config file, has a couple of flags, and runs under systemd (the full model of `@cli.app` is
docs/std/22-command-lines.md "Settings: `@cli.app`").

```charmi
import std.cli
import std.time.Duration

/// TLS for the listener.  Off unless both files are set.
const Tls = struct {
    /// PEM certificate chain.
    pub cert: ?cli.Path,
    /// PEM private key.
    @cli.arg(secret) pub key: ?cli.Path,           // file and env only; `[REDACTED]` when printed
}

@cli.app("Ring a doorbell over HTTP.")             // flags + env vars + doorbell.toml, one struct
const Doorbell = struct {
    @cli.arg("Address to listen on", short = 'l', default = "0.0.0.0:8080") pub listen: []u8,
    @cli.arg("How long a ring is remembered", default = "7d") pub keep: Duration,
    pub tls: Tls,                                  // a nested struct is a [tls] table and --tls-* flags
    @cli.arg("Check the settings and exit", no_file) pub check: bool,   // a flag, never a file key
}

pub fn main(env: &Env) !void {
    let app = cli.parse(Doorbell, env)             // errors at the file's line, the flag or the env var
    defer app.deinit()
    env.stdout().println("listening on {}", app.get().listen)
}
```

`charmi package` with `[package.service]` then adds, with no further code:

```
doorbell-0.4.0-x86_64-linux/bin/doorbell
doorbell-0.4.0-x86_64-linux/etc/doorbell/doorbell.toml        # every key, its default, its doc comment
doorbell-0.4.0-x86_64-linux/etc/doorbell/doorbell.env         # empty, mode 0600: secrets for the unit
doorbell-0.4.0-x86_64-linux/lib/systemd/system/doorbell.service
doorbell-0.4.0-x86_64-linux/share/man/man1/doorbell.1          # ENVIRONMENT and FILES sections filled in
...
```

Every setting is also a flag (`--listen`, `--tls-cert`) and an environment variable (`DOORBELL_LISTEN`,
`DOORBELL_TLS_CERT`); layering is flag > env > file > default, as `std.cli` does.  Section 4 has the rules.

## 2. The archive

### Layout

One top directory `NAME-VERSION-TARGET/` (extracting anywhere is safe), below it an FHS prefix:

| Path | Holds | When |
|---|---|---|
| `bin/NAME` | the static executable (stripped on Linux unless `[package.dist] strip = false`; `[package.dist] links` adds symlinks) | always |
| `etc/NAME/NAME.toml` | the generated defaults file | the program parses a `@cli.app` struct |
| `etc/NAME/NAME.env` | an empty file for the unit's secrets, mode 0600 | `[package.service]` |
| `lib/systemd/system/NAME.service` | the unit | `[package.service]` |
| `share/NAME/NAME.plist` | the launchd job | `[package.service]`, macOS targets |
| `share/man/man1/NAME.1` | the man page | a CLI struct exists |
| `share/{bash-completion,zsh,fish}/...` | completions | a CLI struct exists |
| `share/doc/NAME/` | `LICENSE*`, `include` files, `THIRD_PARTY.md` (every vendored dependency's license, as release charmi embeds them) | always |

**No shared libraries.**  Every binary is fully static against LLVM-libc (macOS: libSystem only), so there is no
`.so` / `.dylib` to ship.  `charmi package` checks this: an executable with a dynamic loader or a shared-library
dependency is refused, naming the library.  The check is part of the command, not a convention.

**Relocatable.**  The program finds its config without knowing the prefix: `cli.parse` of an `@cli.app` struct looks
at `--config`, then `$NAME_CONFIG`, then `$XDG_CONFIG_HOME/NAME/NAME.toml`, then `<exe>/../etc/NAME/NAME.toml`, then
`/etc/NAME/NAME.toml` (the first that exists).  The man page's FILES section lists the same order.  So
`tar -xf ... -C /opt`, `--strip-components=1 -C /usr/local`, and a `.deb` installing to `/usr` all work with the same
binary.

### Reproducible

Two runs of `charmi package` on the same commit and toolchain produce byte-identical archives:

- entries sorted by path, directories listed;
- mtime of every entry = `SOURCE_DATE_EPOCH` if set, else the commit time of `HEAD`, else 0;
- uid/gid 0, owner `root`, mode `0755` for directories and executables, `0644` otherwise (no umask leak);
- ustar headers;
- gzip without a file name or time;
- the binary itself is already reproducible (the build cache is relocatable) and `charmi package` passes the build
  no path.

### Targets

`x86_64-linux`, `aarch64-linux` (static cross builds) and `x86_64-macos`, `aarch64-macos`.  macOS archives carry the
linker's ad-hoc code signature (arm64 macOS will not run an unsigned binary).  A target that cannot be built (no
macOS SDK stubs on this host) is an error naming `charmi target add`, not a skipped archive.

### Checksums and signatures

- `target/package/SHA256SUMS` (the `sha256sum -c` format) plus one `ARCHIVE.sha256` per archive.  SHA-256 comes from
  `std.crypto.hash` (aws-lc).
- `--sign KEYFILE` (or `[package.dist] sign-key = "KEYFILE"`; `--passphrase-file FILE` or `sign-passphrase-file`)
  signs each archive and `SHA256SUMS` with Ed25519 from aws-lc, written in the minisign file format (`.minisig`), so
  users verify with `minisign`, `rsign2` or `charmi package verify`.  Only the file format (base64 lines and a key
  id) is written in Charmi; every primitive is aws-lc's.  `charmi package keygen` writes a key pair (the secret key
  encrypted with a passphrase unless `--no-passphrase`).
- **The hook.**  `[package.dist] sign = "command ARGS {file}"` runs an external signer instead (cosign, a cloud KMS
  CLI, gpg) for each artifact and keeps whatever files it writes.  The hook is the scaling rung for organisations
  whose keys never leave an HSM; Charmi never implements a signature itself.

## 3. Man pages from std.cli

`--help`, the man page and the completions are printings of the same comptime reflection of the program's CLI struct
(`cli.write_man(T, ..)` renders roff: `.TH`, `.SH`, `.TP`, escaping `-` as `\-` and a leading `.` or `'`), so they
cannot disagree.  The page has NAME (with the summary), SYNOPSIS, OPTIONS, COMMANDS for a subcommand enum, and
ENVIRONMENT and FILES for an `@cli.app` struct.

### How `charmi package` gets the page without running the program

The program is not run (cross targets cannot run on the host, and running code at build time is what the build tool
rules out).  Instead a comptime facility writes files while the program compiles:

```charmi
// std.build
/// Under `charmi package` (or `charmi build --emit-artifacts`) writes `bytes` to
/// `target/<profile>/artifacts/PATH`, the tree `charmi package` archives at the same relative paths as the
/// install prefix; otherwise does nothing.  Comptime only.
pub fn emit(comptime path: []u8, comptime bytes: []u8) void
```

`cli.parse(T, ..)` calls it in its comptime body when instantiated, for the man page, the completions and the
config defaults file.  So **any program that calls `cli.parse` gets its man page for free**, and the artifacts are
keyed in the build cache with the compile (no extra build when they are not asked for).

## 4. Settings: flags, environment and config file from one struct (`@cli.app`)

**One struct, one annotation vocabulary, three sources.**  A program's settings are declared once.  Each field is,
by default, a flag, an environment variable and a key of the config file; the program never asks which one a value
came from.  There is no second module and no override adapter: two vocabularies for one idea would be the
boilerplate this feature exists to remove.  The user documentation is docs/std/22-command-lines.md; the reasons:

- **Every key is a flag by default**, because a setting you cannot override for one run is the first thing an
  operator asks for.  The exceptions are explicit (`no_flag`), and two follow from the type: a secret field is never
  a flag (a flag shows in `ps`), and a list of tables has no readable command-line form.
- **Precedence** is flag > environment variable > config file > `default` > `None` / `false`, `std.cli`'s order.
  Lists replace, never merge (a flag `--peers a` replaces the file's `peers`), as Cargo and kubectl do; merging is a
  surprise nobody debugs well.
- **No `.env` file read by the program.**  It is a development convenience that ends up deployed with secrets in
  it, and its precedence is never what anyone expects.  In production the systemd unit reads an optional
  `EnvironmentFile=-/etc/NAME/NAME.env` (mode 0600, shipped empty), which is where secrets go.
- **Errors point at the source that gave the value**: the file's line, the command-line argument or the variable.  A
  bad file or variable exits 78 (`EX_CONFIG`); a bad flag is a usage error (2).
- **An unknown key in the file is an error** with the nearest known key; `@cli.app(open)` makes it a warning.  An
  unknown `NAME_*` variable is a warning (the environment is shared with other programs).
- **One binary serves every prefix**: the config search order puts the directory beside the binary before `/etc`.

## 5. The scaling ladder (optional extras)

Each rung is one more key, never a rewrite.

| Rung | Who | What they add | What they get |
|---|---|---|---|
| 0 | a hobby CLI | nothing | tarball, man page, completions, checksums |
| 1 | a published tool | `[package.dist] targets`, `--sign` | multi-target release, signatures, `SHA256SUMS` |
| 2 | a self-hosted daemon | `@cli.app`, `[package.service]` | defaults file, systemd unit, launchd job |
| 3 | distro users | `formats = ["deb", "rpm", "brew", "zip"]`, `url` | packages and a Homebrew formula from the same metadata |
| 4 | a container platform | `formats = ["oci"]` | a from-scratch OCI image |
| 5 | an organisation | `sign = "cosign .."`, hooks | HSM signing, code signing and notarization through hooks |

**systemd unit** (`[package.service]`; `charmi package --show lib/systemd/system/NAME.service` prints it):
`ExecStart=/usr/bin/NAME`, `Type=` from `kind`, `DynamicUser=yes` by default, `StateDirectory`, `LogsDirectory` and
working directory `/var/lib/NAME`, `Restart=on-failure`, `EnvironmentFile=-/etc/NAME/NAME.env`, `ImportCredential`
for secrets, and a hardening set on by default (`NoNewPrivileges`, `ProtectSystem=strict`, `ProtectHome`,
`PrivateTmp`, `PrivateDevices`, `Protect*`, `Restrict*`, an empty `CapabilityBoundingSet`).  On macOS the same table
writes a launchd plist in `share/NAME/`.  A `.deb` enables and starts the unit.

**Shell completions**: bash, zsh and fish scripts generated from the CLI struct (subcommands, flags, enum values).
They are static scripts with no callback into the binary, so they work for a cross-built archive.

**.deb**: written natively (no `dpkg` needed): `Package`, `Version`, `Architecture`, `Maintainer`, `Description`,
`Homepage` from `[package]`; files of `etc/` ship as defaults that the postinst copies to `/etc` only when absent.  No
`Depends:` (the binaries are static). **.rpm**: written natively (no `rpmbuild`), reproducible, installing like the
.deb; units enable on install and restart on upgrade. **.zip**: the same tree as the tarball in a reproducible zip
(fixed DOS time, Unix modes in the attributes). **Homebrew**: a formula `.rb` with one `url`/`sha256` per macOS and
Linux tarball from `[package.dist] url`, written for the user's tap. **OCI**: an image layout directory and a `docker
load`-able tar, from scratch (static binaries need no base image), plus a compose file.  `Entrypoint` and labels come
from `[package]` and `[package.dist] entrypoint`; the Linux targets give a multi-arch index.  CA roots are bundled
when the program imports `std.crypto.tls`; `[package.dist] ca-roots = false` turns it off.  Pushing to a registry is
out of scope (`crane` and `skopeo` push a layout).

## 6. Comparison

| | cargo-dist | goreleaser | nfpm | Zig `install` step | `charmi package` |
|---|---|---|---|---|---|
| Config | `[workspace.metadata.dist]` in Cargo.toml | `.goreleaser.yaml` | `nfpm.yaml` | `build.zig` code | `charmi.toml` keys, all optional |
| Build | cargo, per target in CI | go build | none (packages files) | yes | yes (static cross builds) |
| Archive | tar.xz/zip, top dir | tar.gz/zip | n/a | `zig-out/` prefix, no archive | reproducible tar.gz, FHS prefix |
| Man pages | no (clap_mangen in build.rs, by hand) | via hooks running the binary | files given | `installFile` | generated at comptime from the CLI struct |
| Completions | no | via hooks | files given | no | generated |
| Config file + docs | no | no | files given | no | `@cli.app`: one struct gives flags, env, file, defaults file |
| deb/rpm | no (msi, installers) | via nfpm | yes (deb, rpm, apk, arch) | no | deb, rpm natively |
| Homebrew | yes | yes | no | no | yes |
| OCI | no | yes (docker) | no | no | yes, from scratch, no Docker needed |
| Signing | via GitHub attestations | cosign/gpg external | gpg | no | Ed25519 (aws-lc) + external hook |

What it takes: cargo-dist's "zero config gives a correct release" and per-target archive naming; goreleaser's single
metadata feeding many formats; nfpm's minimal deb/rpm field set; Zig's idea that the install prefix is the layout.
What is new: man pages, completions and the config file are not files the user writes or a hook that runs the
binary; they are comptime products of the types the program already declares (as `std.wire` derives codecs), so they
cannot drift and they work for cross targets.  In Rust this takes clap + clap_mangen + clap_complete + a build.rs +
a config crate with its own schema; in Go cobra's doc generator runs the program; Swift ArgumentParser's
`generate-manual` plugin also runs it.

## 7. Several programs per package

A package may ship more than one program (`tailscale` and `tailscaled`, `git` and its helpers).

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
overview = "OVERVIEW.md"           # tailscale(7); default: the root module's doc comment
```

- **Discovery.**  With no `[[bin]]`, a package is one program named after it.  Files under `src/bin/*.charmi` with a
  `main` are programs named by their stems, as Cargo does; `[[bin]]` names or overrides them.  `charmi build`, `run`
  and `test` take `--bin NAME` (one) or `--bins` (all).
- **Man pages.**  Each program gets its own `NAME(1)` from its own CLI struct.  The package gets one shared page,
  `PACKAGE(7)`, from `overview` (Markdown) or the root module's doc comment: what the parts are and how they fit.
  Every page's SEE ALSO lists its siblings and the overview.
- **Shared settings.**  Two programs that parse the same `@cli.app` struct share one file
  (`etc/PACKAGE/FILE.toml`, written once).  Two different structs claiming one file name are refused by
  `charmi package`: the packager sees each program's artifacts, not one compile.
- **Services.**  `service` on a `[[bin]]` entry (same keys as `[package.service]`, which stays as the shorthand for a
  one-program package) gives that program a unit, `NAME.service`.  A daemon and its client are the common shape: the
  unit is the daemon's, the client only gets completions.
- **Packages.**  One archive (`tailscale-1.80.0-TARGET.tar.gz`) with every program in `bin/`; one .deb / .rpm /
  formula / image (the OCI `Entrypoint` is the program with `service`, or `[package.dist] entrypoint`).

## 8. Code signing: the seam

The packager does not implement code signing or notarization; it has the seam they slot into.  `charmi package` runs
in fixed stages, and two hook points sit between them:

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
  may rewrite the file in place (code signatures do).  `post-archive` receives each archive (`{archive}`, `{target}`,
  `{name}`); it may write files beside it, which are uploaded with it.  Checksums and minisign signatures are
  computed after both, so they cover the signed bytes.
- A failing hook fails the package with its output.  The environment is only `PATH`, `HOME` and the variables named
  in `pass-env = [..]` (secrets).
- Notarization accepts zip, pkg and dmg, not tar.gz: `formats = ["zip"]` writes a reproducible zip for
  `post-archive` to submit; the tar.gz stays for curl-pipe installs.
- **Reproducibility with signatures.**  A signed binary is not reproducible by others.  `charmi package` keeps the
  unsigned archive's checksum in `SHA256SUMS.unsigned`; `charmi package verify FILE --reproduce` rebuilds without
  hooks or signatures (`--unsigned`) and compares.

## 9. Decisions

1. **Top directory in the archive**: `NAME-VERSION-TARGET/`; no flat mode.
2. **Compression**: gzip.
3. **Config search order**: beside the binary before `/etc` (section 2), so one binary serves every prefix.
4. **Unknown config keys**: an error; `@cli.app(open)` makes them warnings.
5. **Signatures**: minisign (Ed25519 from aws-lc), plus the external signer hook (`sign =`).
6. **Config errors exit 78** (`EX_CONFIG`).
7. **CA roots in OCI images**: bundled when the program imports `std.crypto.tls`; `[package.dist] ca-roots = false`
   turns it off.
8. **Lists across layers** replace, never merge.
