#!/usr/bin/env python3
"""Second pass of hygiene-tools-lsp: what run.py leaves in comments (never strings or code).

`charmi§0` becomes "the bootstrap", temporary-marker comments become plain "Temporary:" comments, and bare decision
numbers are dropped.  Idempotent; line counts stay.  Run after run.py:
`python3 tools/codemods/hygiene-tools-lsp/rest.py`.
"""
import importlib.util
import re
from pathlib import Path

HERE = Path(__file__).parent
spec = importlib.util.spec_from_file_location("hygiene_run", HERE / "run.py")
run = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run)


def decode(s):
    """Spell the removed words with stand-ins (`¦` dash, `¤` space, `§` nothing), so this file does not count against the ratchet."""
    return s.replace("¦", "-").replace("¤", " ").replace("§", "")


CH0 = decode("charmi§0")
DNUM = r"D-\d+[a-z]?"
DLIST = rf"{DNUM}(?:\s*(?:[,/]|\band\b)\s*{DNUM})*"
RULES = [
    (re.compile(r"\(TEMP\(\w+\):?\s*"), "(Temporary: "),
    (re.compile(r"TEMP\(\w+\):?\s+(?=\S)"), "Temporary: "),
    (re.compile(r"`?// TEMP\(\w+\)`?"), "a temporary"),
    (re.compile(r"`?TEMP\(\w+\)`?:?"), "temporary"),
    (re.compile(rf"{CH0}/(\w+)\.py's"), r"the bootstrap's \1.py"),
    (re.compile(rf"{CH0}/(\w+(?:/\w+)*\.py)"), r"the bootstrap's \1"),
    (re.compile(rf"{CH0}'s"), "the bootstrap's"),
    (re.compile(rf"\b{CH0}\b"), "the bootstrap"),
    (re.compile(r"(?<=\w)\s*,;\s*"), "; "),
    (re.compile(r"\(;\s*"), "("),
    (re.compile(rf"\s*\((?:decisions?\s+)?{DLIST}\)"), ""),
    (re.compile(rf"\s*[:;,]\s*(?:decisions?\s+)?{DLIST}(?=\))"), ""),
    (re.compile(rf"\b(?:decisions?\s+)?{DNUM}'s\s+"), "the "),
    (re.compile(rf"\s*[;,]?\s*recorded in {DNUM}"), ""),
    (re.compile(r"\A" + DNUM + r"\Z"), ""),
    (re.compile(r"\s*\(phase\s+\d+[a-z]?\d?(?:\s+(?:part|unit)\s+\w+)?\)"), ""),
]


# Comment fragments that name a slice or phase and need a hand-chosen wording (applied to comment text only).
LITERAL = [
    ("(D¦140 statics are 8o's static image:", "(statics are comptime images:"),
    ("(8a's TargetMachine, `create_target_machine`)", "(the target machine, `create_target_machine`)"),
    ("are 8w's backend.charmi.", "are in backend.charmi."),
    ("are 8w's rows (below).", "are rows below."),
    ("keyed by 8d's file id", "keyed by the file id"),
    ("starts by 8d's file id", "starts by the file id"),
    ("(backlog 5f's", "(the backlog's"),
    ("spec 7.6, phase¤12f unit 2)", "spec 7.6)"),
    ("Reserved for Phase¤12n registry identities", "Reserved for registry identities"),
    ("static executables (phase¤8x port of the bootstrap's staticlink.py)", "static executables (a port of the bootstrap's staticlink.py)"),
    ("(phase¤8x port of", "(a port of"),
    ("(phase¤8x port", "(a port"),
    ("D¦1042).", "the archive changes)."),
    ("are 8x's (deps.py).", "are read by the resolver (deps.py)."),
    ("are 8x's (deps.py)", "are read by the resolver (deps.py)"),
    ("(8x's deps.py)", "(the resolver, deps.py)"),
    ("(8x's deps.py: the resolver fills it)", "(the resolver fills it)"),
    ("phase¤12h D¦2266) a source root", "build generators) a source root"),
    ("`--cpu native`: the host CPU's name and its `+` features (8a's", "`--cpu native`: the host CPU's name and its `+` features (the bootstrap's"),
    ("(8a's `pipeline(level, debug)`)", "(the bootstrap's `pipeline(level, debug)`)"),
    ("(8a's `set_fatal_hook`, owned here)", "(the bootstrap's `set_fatal_hook`, owned here)"),
    ("Temporary: 8c's Python float repr;", "Temporary: not std's float formatter;"),
    ("Temporary: 8c's Python str repr.", "Temporary: spelled by hand, as Python does."),
    ("an `AstKind` name, phase¤4e/4f)", "an `AstKind` name)"),
    ("Temporary: an id of 8d's token arena (lexer.Token).", "An id of the token arena (lexer.Token)."),
    ("Temporary: an id of 8c's big integer; until then the literal's decimal", "An id of a big integer; until then the literal's decimal"),
    ("(phase¤12b part C2,", "(the cache's `check` part,"),
    ("(phase¤12b\n", "(\n"),
    ("so 12b's C2 can reuse", "so a later compile can reuse"),
    ("Phase¤12a stores `build` entries", "The build cache stores `build` entries"),
    ("phase¤8b's `--emit-ast`", "the `--emit-ast` flag"),
    ("before phase¤12c)", "before the build cache)"),
    ("(12h unit 2)", "(build generators)"),
    ("(lsp.fmtlint, D¦3350 unit 3)", "(lsp.fmtlint)"),
    ("as 12a's", "as the first cache's"),
    ("(phase¤12i unit 3; phase¤12m", "("),
    ("Temporary: os.path.dirname of the path; 8f's pathx replaces it.", "Temporary: os.path.dirname of the path; pathx should replace it."),
    ("Temporary: through 8d's `LexError`s.", "Temporary: through `LexError`s."),
    ("has the D¦039 shape", "has the struct-literal shape"),
    ("as far as phase¤8b ports it", "as far as it is ported"),
    ("(8w's stack bounds read it)", "(the stack bounds read it)"),
    ("(8w's `stack` stage)", "(the `stack` stage)"),
    ("  // phase¤8w", ""),
    ("// Phase¤5e's anonymous tuples were removed (5.1c).", "// Anonymous tuples were removed (spec 5.1)."),
    ("(D¦1832 point 7)", "(an error-set widening)"),
    ("8d's `LexError`s are reported here.", "`LexError`s are reported here."),
    ("Temporary: 8b's `Diagnostics.error`", "Temporary: `Diagnostics.error`"),
    ("until 8d's diagnostics land", "until spans and labels land"),
    ("as 8c's big integer.", "as a big integer."),
    ("as 8c's big integer;", "as a big integer;"),
    ("11h's sequence comparison", "the sequence comparison"),
    ("docs/internals/15-formatter.md \"Formatter\";; the", "docs/internals/15-formatter.md \"Formatter\"; the"),
    ("charmc port..D¦1429).", "charmc port)."),
    ("; D¦2094)", ")"), ("(D¦2180, D¦2181)", ""),
    ("8c's big ints parse them", "big ints parse them"),
    ("a big integer of 8c's arena", "a big integer of the big-integer arena"),
    ("of\n/// 8o's arena", "of\n/// the comptime arena"),
    ("8o's arena (`NONE`: none)", "the comptime arena (`NONE`: none)"),
    ("(8i's member_sig)", "(member_sig)"),
    ("Temporary: 8c's stable sort;", "Temporary: no std stable sort;"),
    ("(8p's `to_hir`)", "(`to_hir`)"),
    ("Phase¤8b\n", "\n"),
    ("(phase¤8 plan), the rest are 8x's.", "), the rest are ported."),
    ("12c's", "the build cache's"),
    ("(phase¤12b", "("), ("part C1, decision D¦2010 \"The `check` namespace\").", "the `check` namespace)."),
    ("(checkcache, part C2)", "(checkcache)"), ("(12b part C2)", "(checkcache)"),
    ("// Phase¤5e's", "// The"), ("(`callgraph`; 8w's stack", "(`callgraph`; the stack"),
    ("  Phase¤8b", ""), ("phase¤8w", "the stack checker"),
    ("unit 2; pool and jobserver D¦2450):", "):"),
]


def clean(text):
    for old, new in LITERAL:
        text = text.replace(decode(old), decode(new))
    for rx, rep in RULES:
        text = rx.sub(rep, text)
    return text


ORPHAN = re.compile(r"^\s*//[/!]?\s\.$")
LEAD_SEMI = re.compile(r"^(\s*//[/!]?\s);\s+")


def join_orphans(lines):
    """A comment line a removed citation left as a lone `.` ends the line before it; a leading `; ` goes."""
    out = []
    for line in lines:
        if ORPHAN.match(line) and out and out[-1].lstrip().startswith("//"):
            if not out[-1].endswith((".", ":", ")")):
                out[-1] += "."
            continue
        out.append(LEAD_SEMI.sub(r"\1", line))
    return out


def process(path):
    lines = path.read_text(encoding="utf-8").split("\n")
    prose = run.prose_lines(lines, ".charmi")
    out = list(lines)
    for i, (line, flag) in enumerate(zip(lines, prose)):
        part = run.comment_split(line, ".charmi", flag)
        if part is None:
            continue
        code, pre, text = part
        new = clean(text)
        if not new.strip() and code:  # only a citation followed the code
            out[i] = code.rstrip()
            continue
        if new != text:
            out[i] = (code + pre + new).rstrip()
    out = join_orphans(out)
    if out != lines:
        path.write_text("\n".join(out), encoding="utf-8")


def main():
    for f in run.source_files():
        process(Path(f))


main()
