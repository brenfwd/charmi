"""The one registry of ./x subcommands: name, usage, help, handler module, needs-slice, aliases.

`./x help` is generated from `COMMANDS`; handler modules are imported only when their subcommand runs, so `./x st`
does not load the language-server client.  Handler modules export `main(cmd, argv) -> int`.
"""

from __future__ import annotations

from trunk import ORIGIN_TRUNK

INNER = "Inner loop (auto-capped in charmi.slice on Linux):"
COORD = "Bootstrap, landing & coordination:"
NAV = "Small-output navigation for agents (.agents/skills/charmi-nav):"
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
        self.needs_slice = needs_slice  # re-exec inside charmi.slice first (gate, land and queue open two scopes)
        self.aliases = aliases


COMMANDS = (
    Command("check", "check [FILE.charmi...]",
            "Fast type-check of charmc/src/main.charmi (~8s, no link); with files: their diagnostics from the language\n"
            "server (file-local; ~1s, up to 10 s+ for files that import the compiler, waits at most 90 s).\n"
            "Exit codes with files: 0 clean, 1 diagnostics, 3 not checked (no answer from the server)", INNER, "build", needs_slice=True),
    Command("dev", "dev [prev_charmc]", "Build -O0 build/dev/charmc under charmc-slot + lld (~90s)", INNER, "coord",
            needs_slice=True),
    Command("fmt", "fmt [--check] [paths...]", "Format Charmi trees (or check formatting with --check)", INNER, "build",
            needs_slice=True),
    Command("test", "test [targets...]", "Run any mix of std modules, charmc/*.charmi files, unittest modules, -k/corpus names (one summary), or quick tier", INNER,
            "build",
            needs_slice=True),
    Command("remote", "remote [-t SECS] q test <targets...>",
            "Opt-in: run a test command on machost (macOS arm64) from an rsynced copy; falls back to local when it is\n"
            "unreachable or under 20% battery; only q test|test|try (never the gate)", INNER, "remote"),
    Command("preflight", "preflight [args...]", "10s fail-fast check: scratch/*, lint, fmt --check, and $STAGE1 check", INNER,
            "coord",
            needs_slice=True),
    Command("ratchet", "ratchet [--update [--force]]", "1s: counts that may only fall (decision cites, phase wording, long files/fns, CHARMI_* vars); `lint` and `preflight` run it", INNER,
            "coord"),
    Command("style-lint", "style-lint [--update] [--fix-script [-k RULE]]", "1s: std/charmc naming and readability rules (fmt plugin tools/lint-plugin + tools/style_lint.py), temporary baseline only shrinks; `lint` and `preflight` run it", INNER,
            "coord"),
    Command("lint", "lint [-q]", "Seconds: the fast lint tests behind cross-lane breaks (codes, check keys, corpus, flags); exit 1 on any", INNER,
            "coord"),
    Command("regen", "regen [--no-commit]", "Regenerate VS Code spec snapshots and decision numbers (no charmc needed)", INNER,
            "coord",
            needs_slice=True),
    Command("run", "run [--] <cmd...>", "Run any command inside PATH + idempotent charmi.slice 8G scope", INNER, "coord",
            needs_slice=True),
    Command("bootstrap", "bootstrap [--verify]",
            "Seed -> stage 0 -> stage 1 -> build/bin/charmc (HEAD, cached); --verify adds stages 2 and 3 and compares them", COORD,
            "bootstrap", needs_slice=True),
    Command("seed-step", "seed-step [-m MSG]", "Refresh bootstrap/charmc.wasm.{gz,txt} + warm stage 1 on Phase A", COORD,
            "coord",
            needs_slice=True),
    Command("rebase", "rebase [target_ref]", f"Rebase onto {ORIGIN_TRUNK} auto-resolving goldens/logs/manifests", COORD,
            "coord"),
    Command("gate", "gate [smoke|full|co]", "Run pre-merge gate (two 8G scopes: affected CI + bootstrap)", COORD, "coord"),
    Command("land", "land [auto|smoke|full]", f"Gate and push to {ORIGIN_TRUNK} with optimistic rebase retry", COORD,
            "coord"),
    Command("queue", "queue add LANE [--tests T] [--priority] | list | stats | promote CAT | run | rm|remove LANE | evict LANE [--reason R] | edit LANE --tests T | restart | status",
            "The landing queue: a done lane is added; a fast one (nothing charmc compiles) lands alone after preflight\n"
            "and its tests, an optimistic one (diagnostics/lsp/fmt/tools/cli charmc code) also after the affected quick\n"
            "tier, a gated one in a batch of up to 4 after the full gate; a red or conflict -> needs-author", COORD, "coord"),
    Command("autopilot", "autopilot status|run|install|seed|phaseb|seed-now|enable|disable [--dry-run]",
            "Install, seed and phase B with no coordinator (timer every 10 min; queues priority lanes, never pushes the\n"
            "trunk): status, one pass, a manual seed trigger, the timer on/off", COORD, "coord"),
    Command("known-good", "known-good [--set HASH] [--publish CHECKOUT [--charmc PATH] [--sha SHA]]",
            "The known-good charmc + std at ~/.local/share/charmi/known-good/current (the autopilot refreshes it after each\n"
            "install whose canary passed; last 3 kept, never cleaned): show it, pin another build, or publish a checkout's",
            COORD, "coord"),
    Command("canary", "canary [--app tuff|fridgie|all] [--compiler PATH] [--stdlib DIR] [--rebaseline]",
            "Downstream canary: `charmc check` of Tuff's and fridgie's current tree with an -O2 charmc (default: the installed one);\n"
            "exit 1 on errors the installed charmc does not report.  master-ci runs it on every trunk; before a checkers/sema/std\n"
            "lane run it with your -O2 charmc: ./x canary --compiler build/wasm-bin/charmc --stdlib std", COORD,
            "coord"),
    Command("clean-wave", "clean-wave [lanes...]", "Archive STATE.md and prune merged remote branches & worktrees", COORD,
            "coord"),
    Command("worktrees", "worktrees [--prune [--dry-run] [--unmerged-pushed] [--keep PATH...]]",
            "Table of every worktree (branch, merged, dirty, pushed, locked, age); --prune removes merged clean ones\n"
            "(+ `branch -d`) and stale agent-* ones, --unmerged-pushed also the pushed unmerged ones (branch kept)",
            COORD, "coord"),
    Command("decision", "decision <new|assign>", "Manage conflict-free notes in docs/decisions/unassigned/", COORD,
            "coord"),
    Command("doctor", "doctor [--clean-tmp]", "Check required/optional toolchain, lld/wasmtime, slice & /tmp", COORD,
            "coord"),
    Command("deps", "deps fetch [NAME] [--link DIR] | list | add NAME URL --license ID | bind NAME", "Fetch vendored dependencies (third_party/deps.toml): sha256-checked, cached by checksum", COORD,
            "coord"),
    Command("map", "map [DIR] [-k PAT]", "Files of DIR (default charmc/src): line counts and header summaries", NAV, "xcore.nav"),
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
    Command("todo", "todo [CHECKLIST]",
            "Open items of a checklist (11c, phase12a, a path); no argument: all with open items", NAV, "docs"),
    Command("st", "st", "One screen of lane state: branch, commits, dirty files, compiler, last gate", NAV, "run"),
    Command("try", "try [run|check|test] [FILE] [-- ARGS]", "Compile and run a small program (FILE or stdin), time-limited, output capped",
            NAV, "run"),
    Command("fmt-try", "fmt-try [--rewrite] [--rules FILE] PATHS...",
            "Run an ad-hoc fmt plugin (rules on stdin) over PATHS: findings and the rewrite diff; --rewrite writes",
            NAV, "run"),
    Command("d", "d D-1479 [...] | -k PAT [--rev REF]", "Print decisions by number, or search decision titles; --rev: as of a branch", NAV, "docs"),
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
    Command("wait", "wait FILE... [-k REGEX] | --pid PID | --master-ci [SHA]",
            "Wake when a file has a matching line, a process has exited, or master-ci has a verdict\n"
            "(inotify, no polling; exit 124 on a timeout); run it in the background", NAV, "wait"),
    Command("tla", "tla check SPEC [--cfg CFG] [--workers N] [--apalache] | sany|pcal SPEC | install",
            "Model-check a TLA+ spec (TLC or Apalache, 4 workers, 4G heap, in charmi.slice): one verdict per\n"
            "model, the counterexample trace on a violation (skill charmi-tla)", COORD, "tla", needs_slice=True),
    Command("why", "why [LANE|LOGDIR]", "Why a gate failed: verdict, failed stages, distinct failure lines", NAV, "run"),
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
