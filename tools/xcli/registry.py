"""The one registry of ./x subcommands: name, usage, help, handler module, needs-slice, aliases.

`./x help` is generated from `COMMANDS`; handler modules are imported only when their subcommand runs, so `./x st`
does not load the language-server client.  Handler modules export `main(cmd, argv) -> int`.
"""

from __future__ import annotations

from trunk import ORIGIN_TRUNK

INNER = "Inner loop (auto-capped in charmi.slice on Linux):"
COORD = "Bootstrap & project tools:"
NAV = "Small-output navigation (for people and coding agents):"
HELP_COLUMN = 25


class Command:
    """One subcommand.  (A plain class: `typing.NamedTuple` would cost every `./x` call an import of `typing`.)"""

    def __init__(self, name: str, usage: str, help: str, group: str, module: str, *, needs_slice: bool = False,
                 aliases: tuple[str, ...] = ()):
        self.name = name
        self.usage = usage  # what follows `./x ` in the help
        self.help = help  # the right column; a newline continues on the next line
        self.group = group
        self.module = module  # handler module: xcli.<module>, or a dotted path (xcore.nav), with main(name, argv)
        self.needs_slice = needs_slice  # re-exec inside charmi.slice first
        self.aliases = aliases


COMMANDS = (
    Command("loop", "loop [-k CASE]... [FILE|DIR|UNITTEST...]",
            "One turn of the inner loop: build when a source is newer, then the corpus cases (-k) and tests named;\n"
            "stops at the first failure and prints the time of each step", INNER, "compiler", needs_slice=True),
    Command("check", "check [FILE.charmi...]",
            "`charmi check` of each FILE by build/bin/charmi; no FILE: the whole package's test build, run nothing", INNER,
            "compiler", needs_slice=True),
    Command("build", "build [--optimized]", "Stage 0 (the pinned `charmi`) builds this tree's compiler/ into build/bin/charmi;\n"
            "--optimized: at -O2, slower to build, over four times faster to run", INNER,
            "compiler", needs_slice=True),
    Command("test", "test [DIR|FILE|UNITTEST...] | test --affected [REV] [--dry-run]",
            "`charmi test` by build/bin/charmi, uncached: the whole compiler package, compiler source directories (`sema`), any .charmi\n"
            "file or directory, tests/unit modules; --affected: the modules a change reaches (prints why)", INNER,
            "compiler", needs_slice=True),
    Command("corpus", "corpus [-k PAT]... [-j N] [--diff OLDLOG] [--no-regressions OLDLOG] | corpus --reasons [-n TOP]",
            "The corpus (tests/run_tests.py) with build/bin/charmi: pass, fail and not-yet-supported counts, changes\n"
            "since the last run", INNER, "compiler", needs_slice=True),
    Command("lint", "lint", "Seconds: the compiler's lints (layers, sizes, patterns, workarounds, ...), clones, magic numbers\n"
            "and tools/lint.py (std style, corpus lint); one verdict line", INNER, "compiler"),
    Command("fmt", "fmt [--write]", "Is compiler/src formatted by its own `charmi fmt` (build/bin/charmi, rebuilt when stale)?", INNER,
            "compiler", needs_slice=True),
    Command("gate", "gate [--push]", "The landing gate: check, lint, fmt, preflight, doc drift, uncached test, warm build and\n"
            "run, selfhost; one Gate line in build/gate/last", INNER, "compiler", needs_slice=True),
    Command("selfhost", "selfhost [--backend native|llvm]",
            "build/bin/charmi builds compiler/ three times (uncached); 0 when stage 2 == stage 3", INNER, "compiler",
            needs_slice=True),
    Command("selfbuild", "selfbuild", "Stage 1 alone: build/bin/charmi builds compiler/ with no diagnostic", INNER,
            "compiler", needs_slice=True),
    Command("smoke", "smoke", "Run the self-built charmi (build/selfhost/selfbuild-native) from a fresh directory on a\n"
            "few commands", INNER, "compiler", needs_slice=True),
    Command("land", "land BOOKMARK... [--dry-run] [--workspace DIR]",
            "Land lane bookmarks on `rewrite` in one merge and one gate run (culprits found by halving)", INNER,
            "compiler", needs_slice=True),
    Command("preflight", "preflight [args...]", "10s fail-fast check: scratch/*, lint, fmt --check", INNER,
            "coord",
            needs_slice=True),
    Command("regen", "regen [--no-commit]", "Regenerate the VS Code spec snapshots (no compiler needed)", INNER,
            "coord",
            needs_slice=True),
    Command("run", "run [--] <cmd...>", "Run any command inside PATH + idempotent charmi.slice 8G scope", INNER, "coord",
            needs_slice=True),
    Command("bootstrap", "bootstrap [--pin | --old]",
            "Seed -> old compiler (pinned commit) -> its charmi -> this tree's charmi, stage 2 == stage 3 (cached); --pin makes stage 2 the pinned stage 0", COORD,
            "bootstrap", needs_slice=True),
    Command("doctor", "doctor [--clean-tmp]", "Check required/optional toolchain, lld/wasmtime, slice & /tmp", COORD,
            "coord"),
    Command("deps", "deps fetch [NAME] [--link DIR] | list | add NAME URL --license ID | bind NAME | build NAME | patch NAME [--save]", "Vendored dependencies (third_party/deps.toml): fetch (sha256-checked, cached by checksum), build one, edit its patches", COORD,
            "coord"),
    Command("tla", "tla check SPEC [--cfg CFG] [--workers N] [--apalache] | sany|pcal SPEC | install",
            "Model-check a TLA+ spec (TLC or Apalache, 4 workers, 4G heap, in charmi.slice): one verdict per\n"
            "model, the counterexample trace on a violation (skill charmi-tla)", COORD, "tla", needs_slice=True),
    Command("map", "map [DIR] [-k PAT]", "Files of DIR (default compiler/src): line counts and header summaries", NAV, "xcore.nav"),
    Command("outline", "outline FILE [A-B] [-k PAT] [--rev REF]",
            "Declarations (or Markdown headings) of a file with line ranges; A-B: only those in those lines", NAV,
            "xcore.nav"),
    Command("at", "at FILE[@REV]:LINE|FILE[@REV]:A-B [...] [--rev REF]",
            "The declaration holding each line (whole if <= 80 lines, else signature + 25 lines around it); A-B: those lines (max 200, then the outline of the rest); @REV: the file as of that commit (instead of git show REV:FILE | sed)", NAV, "xcore.nav"),
    Command("sym", "sym NAME [paths...] [--sigs]",
            "Where NAME is defined; prints the body when there is one definition (--sigs: and what it calls)", NAV,
            "xcore.nav"),
    Command("sig", "sig NAME [paths...]",
            "Signature, kind and doc comment of NAME's definitions, from the language server (charmi code doc)", NAV, "code",
            needs_slice=True),
    Command("hover", "hover FILE:LINE[:WORD]", "Types and signatures of the names on a line (locals, fields, calls)", NAV,
            "code",
            needs_slice=True),
    Command("def", "def FILE:LINE[:WORD]", "The same, and where each name is defined (methods and Self resolved)", NAV,
            "code",
            needs_slice=True),
    Command("uses", "uses NAME [paths...]", "Every use of NAME, each with the declaration it is in", NAV, "xcore.nav"),
    Command("st", "st", "One screen of branch state: commits, dirty files, compiler", NAV, "run"),
    Command("try", "try [run|check|test] [FILE] [-- ARGS]", "Compile and run a small program (FILE or stdin), time-limited, output capped",
            NAV, "run"),
    Command("fmt-try", "fmt-try [--rewrite] [--rules FILE] PATHS...",
            "Run an ad-hoc fmt plugin (rules on stdin) over PATHS: findings and the rewrite diff; --rewrite writes",
            NAV, "run"),
    Command("doc", "doc NAME [heading... | -k REGEX]", "One section of docs/NAME.md (spec, internals, std, ...); no heading lists them",
            NAV, "xcore.docs"),
    Command("grep", "grep [-i] [-F] [-w] [-l|-c] [-m N] [-k PAT] [--rev REF] [--at [N]] [--include GLOB] [--exclude GLOB] REGEX|-e RE [-e RE...] [paths...]",
            "Regex search grouped by file, each hit with its declaration, capped at ~60 hits; -l/-c (exclusive) list "
            "files, most hits first; -k keeps hits whose line or declaration matches PAT; --at [N]: then the first N (3) declarations "
            "hit; -e repeated: one block per pattern; no match: closest names; --rev REF: another branch or commit (no git show | grep)", NAV, "xcore.nav"),
    Command("find", "find NAME [NAME...] [paths...]",
            "Per name in one call: definition range + signature/doc (declaration text without a compiler) + uses "
            "grouped by declaration (max 20)", NAV, "xcore.nav"),
    Command("changed", "changed [BASE] [paths] [--diff [-k PAT]]",
            f"Files changed since BASE (default: merge-base with {ORIGIN_TRUNK}): +/- and declarations; --diff: the diff grouped by declaration (instead of git diff | head)", NAV, "xcore.nav"),
    Command("sub", "sub [-a] FILE OLD NEW [...]",
            "Checked literal replace: each OLD must occur once (-a: all); all pairs match or nothing is written;\n"
            "`<<<<<<<`/`=======`/`>>>>>>>` blocks on stdin; `-f FILE` repeats for several files", NAV, "edit"),
    Command("py", "py [--dry] [-c] CODE|FILE.py",
            "Python with checked edits, search and language-server helpers as one transaction: files are written only if\n"
            "the script succeeds; `--dry` shows the diff, `-c` checks the result (exit 3: edits written, not checked); `./x py --help` lists the helpers",
            NAV, "py", needs_slice=True),
    Command("q", "q [-t SECS] <cmd...>",
            "Run an ./x subcommand (or `-- command`) with output in build/q/*.log;\n"
            "print only exit status, failure lines and the tail", NAV, "xcore.q"),
    Command("wait", "wait FILE... [-k REGEX] | --pid PID",
            "Wake when a file has a matching line or a process has exited\n"
            "(inotify, no polling; exit 124 on a timeout); run it in the background", NAV, "wait"),
)


def lookup(name: str) -> Command | None:
    return next((c for c in COMMANDS if name == c.name or name in c.aliases), None)


def help_text() -> str:
    lines = ["Usage: ./x <command> [args...]"]
    group = None
    for c in COMMANDS:
        if c.group != group:
            group = c.group
            lines += ["", group]
        pad = c.usage.ljust(HELP_COLUMN) if len(c.usage) < HELP_COLUMN else c.usage + "  "
        text = c.help.replace("\n", "\n" + " " * (len("  ./x ") + HELP_COLUMN))
        lines.append(f"  ./x {pad}{text}")
    return "\n".join(lines) + "\n"
