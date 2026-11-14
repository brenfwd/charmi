"""./x: the one registry of subcommands.  `x` (a POSIX sh wrapper) execs `python3 -I tools/xcli/__main__.py`.

Every subcommand is one `Command`: its help line, the module that handles it (imported only when it is run, so
`./x st` does not load the language-server client) and whether it enters the charmi.slice scope first.  `./x help`
is generated from this table.  Handler modules export `main(cmd, argv) -> int`.
"""

from __future__ import annotations

import importlib
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # tools/, for `import xcli`

INNER = "Inner loop (auto-capped in charmi.slice on Linux):"
COORD = "Bootstrap, landing & coordination:"
NAV = "Small-output navigation for agents (.agents/skills/charmi-nav):"
HELP_COLUMN = 25


class Command:
    """One subcommand.  (A plain class: `typing.NamedTuple` would cost every `./x` call an import of `typing`.)"""

    def __init__(self, name: str, usage: str, help: str, group: str, module: str, needs_slice: bool = False,
                 aliases: tuple[str, ...] = ()):
        self.name = name
        self.usage = usage  # what follows `./x ` in the help
        self.help = help  # the right column; a newline continues on the next line
        self.group = group
        self.module = module  # handler module: xcli.<module>.main(name, argv)
        self.needs_slice = needs_slice  # re-exec inside charmi.slice first (gate, land and queue open two scopes)
        self.aliases = aliases


COMMANDS = (
    Command("check", "check [args...]", "Fast type-check of charmc/src/main.charmi (~8s, no link)", INNER, "build", True),
    Command("dev", "dev [prev_charmc]", "Build -O0 build/dev/charmc under charmc-slot + lld (~90s)", INNER, "coord",
            True, ("devbuild",)),
    Command("fmt", "fmt [--check] [paths...]", "Format Charmi trees (or check formatting with --check)", INNER, "build", True),
    Command("test", "test [targets...]", "Run targeted unittest modules, run_tests.py (-k ...), or quick tier", INNER,
            "build", True),
    Command("preflight", "preflight [args...]", "10s fail-fast check: scratch/*, fmt --check, and $STAGE1 check", INNER,
            "coord", True),
    Command("regen", "regen [--spec-only]", "Regenerate dump goldens, VS Code spec snapshots, and decisions", INNER,
            "coord", True),
    Command("run", "run [--] <cmd...>", "Run any command inside PATH + idempotent charmi.slice 8G scope", INNER, "coord",
            True),
    Command("seed-step", "seed-step [-m MSG]", "Refresh bootstrap/charmc.wasm.{gz,txt} + warm stage 1 on Phase A", COORD,
            "coord", True),
    Command("rebase", "rebase [target_ref]", "Rebase onto origin/master auto-resolving goldens/logs/manifests", COORD,
            "coord"),
    Command("gate", "gate [smoke|full|co]", "Run pre-merge gate (two 8G scopes: affected CI + bootstrap)", COORD, "coord"),
    Command("land", "land [auto|smoke|full]", "Gate and push to origin/master with optimistic rebase retry", COORD,
            "coord", False, ("gatepush",)),
    Command("queue", "queue [lanes...]", "Merge, gate, and auto-bisect a 1-4 lane micro-batch", COORD, "coord"),
    Command("clean-wave", "clean-wave [lanes...]", "Archive STATE.md and prune merged remote branches & worktrees", COORD,
            "coord"),
    Command("decision", "decision <new|assign>", "Manage conflict-free notes in docs/decisions/unassigned/", COORD,
            "coord", False, ("decisions",)),
    Command("doctor", "doctor [--clean-tmp]", "Check required/optional toolchain, lld/wasmtime, slice & /tmp", COORD,
            "coord"),
    Command("map", "map [DIR] [-k PAT]", "Files of DIR (default charmc/src): line counts and header summaries", NAV, "nav"),
    Command("outline", "outline FILE [-k PAT]", "Declarations (or Markdown headings) of a file with line ranges", NAV,
            "nav"),
    Command("sym", "sym NAME [paths...]", "Where NAME is defined; prints the body when there is one definition", NAV, "nav"),
    Command("sig", "sig NAME [paths...]",
            "Signature, kind and doc comment of NAME's definitions, from the language server", NAV, "lsp", True),
    Command("hover", "hover FILE:LINE[:WORD]", "Types and signatures of the names on a line (locals, fields, calls)", NAV,
            "lsp", True),
    Command("def", "def FILE:LINE[:WORD]", "The same, and where each name is defined (methods and Self resolved)", NAV,
            "lsp", True),
    Command("uses", "uses NAME [paths...]", "Every use of NAME, each with the declaration it is in", NAV, "nav"),
    Command("todo", "todo [CHECKLIST]",
            "Open items of a checklist (11c, phase12a, a path); no argument: all with open items", NAV, "docs"),
    Command("st", "st", "One screen of lane state: branch, commits, dirty files, compiler, last gate", NAV, "run"),
    Command("try", "try [run|check|test] [FILE]", "Compile and run a small program (FILE or stdin), time-limited, output capped",
            NAV, "run"),
    Command("d", "d D-1479 [...] | -k PAT", "Print decisions by number, or search decision titles", NAV, "docs"),
    Command("doc", "doc NAME [heading...]", "One section of docs/NAME.md (spec, internals, std, ...); no heading lists them",
            NAV, "docs"),
    Command("grep", "grep [-i] [-F] [-w] [-l|-c] REGEX [paths...]",
            "Regex search grouped by file, each hit with its declaration, capped at ~60 hits; -l/-c (exclusive) list "
            "files, most hits first", NAV, "nav"),
    Command("changed", "changed [BASE]",
            "Files changed since BASE (default: merge-base with origin/master): +/- and declarations", NAV, "nav"),
    Command("q", "q [-t SECS] <cmd...>",
            "Run an ./x subcommand (or `-- command`) with output in build/q/*.log;\n"
            "print only exit status, failure lines and the tail", NAV, "run"),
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


def main(argv: list[str]) -> int:
    cmd = argv[0] if argv else "help"
    args = argv[1:]
    if cmd in ("help", "-h", "--help"):
        sys.stdout.write(help_text())
        return 0
    entry = lookup(cmd)
    if entry is None:
        print(f"x: unknown subcommand '{cmd}' (run './x help' for usage)", file=sys.stderr)
        return 2
    if entry.needs_slice and not (entry.name == "run" and args in ([], ["--"])):  # `./x run`: usage error first
        from xcli import scope

        scope.enter(cmd, args)
    handler = importlib.import_module("xcli." + entry.module)
    return handler.main(entry.name, args)


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except BrokenPipeError:
        sys.exit(0)
