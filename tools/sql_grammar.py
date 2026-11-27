"""Generates std/db/sql/sqlite/grammar.charmi, SQLite's grammar as Charmi data, from SQLite's own sources:
src/parse.y (the Lemon grammar: productions, operator precedences, the keywords that fall back to an identifier,
token classes) and tool/mkkeywordhash.c (the keyword table), both from third_party/deps.toml `sqlite-grammar`,
evaluated with the vendored library's defines (`sqlite`'s `defines`), so the tables are the grammar of the
engine std.db.sqlite links.  docs/design/sql-compiler.md "The grammar source: SQLite's own".

The output is checked in (std compiles without running a tool); tests/unit/test_sql_grammar.py checks it is
current.  A SQLite bump: bump both deps.toml entries, run this, read the diff of grammar.charmi.

It also writes the language server's SQL function list (charmc/src/lsp/features_sql.charmi `SQL_FUNCTIONS`)
from the dialect's function table (std/db/sql/sqlite/functions.charmi), which charmc cannot import.

Run: uv run python tools/sql_grammar.py [--check]"""

from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass, field

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import deps  # noqa: E402

OUT = os.path.join(ROOT, "std/db/sql/sqlite/grammar.charmi")
FUNCTIONS = [os.path.join(ROOT, "std/db/sql/sqlite", f) for f in
             ("functions.charmi", "functions/math.charmi", "functions/json.charmi")]
OPERATORS = os.path.join(ROOT, "std/db/sql/sqlite/operators.charmi")
LSP = os.path.join(ROOT, "charmc/src/lsp/features_sql.charmi")
LSP_KEYWORDS = "pub const SQL_KEYWORDS: [_][]u8 = ["
LSP_LIST = "pub const SQL_FUNCTIONS: [_]([]u8, []u8) = ["
LSP_OPERATORS = "pub const SQL_OPERATORS: [_]([]u8, []u8) = ["
DEP = "sqlite-grammar"
LIBRARY = "sqlite"


# ---------------------------------------------------------------------------
# Conditional compilation: Lemon's %ifdef / %ifndef / %if and the C preprocessor's #ifdef / #if defined(..)


def macro_true(name: str, defines: dict[str, str]) -> bool:
    """A macro in a condition: defined, and not defined as 0."""
    return name in defines and defines[name] != "0"


def eval_condition(expr: str, defines: dict[str, str], c_style: bool) -> bool:
    """Evaluates `!A && (B || C)`; with `c_style`, a name must be written `defined(A)` (C's `#if`), else a bare
    name is its own truth (Lemon's `%if`)."""
    py = expr.replace("&&", " and ").replace("||", " or ")
    py = re.sub(r"!(?!=)", " not ", py)
    if c_style:
        py = re.sub(r"defined\s*\(\s*(\w+)\s*\)", lambda m: str(macro_true(m.group(1), defines)), py)
    else:
        py = re.sub(r"\b([A-Za-z_]\w*)\b", lambda m: m.group(1) if m.group(1) in ("and", "or", "not")
                    else str(macro_true(m.group(1), defines)), py)
    return bool(eval(py, {"__builtins__": {}}, {}))  # noqa: S307 -- built from True/False/and/or/not only


def preprocess(lines: list[str], defines: dict[str, str], marker: str) -> list[str]:
    """`lines` with the conditional directives (`marker` is "%" for Lemon, "#" for C) and the lines they turn
    off blanked; line numbers are kept."""
    c_style = marker == "#"
    stack: list[bool] = []  # each open conditional: whether its current branch is on
    out = []
    for line in lines:
        s = line.strip()
        word = re.match(re.escape(marker) + r"\s*(ifdef|ifndef|if|elif|else|endif)\b(.*)", s) if s.startswith(marker) else None
        if word is None:
            out.append(line if all(stack) else "")
            continue
        kind, rest = word.group(1), word.group(2).strip()
        rest = re.sub(r"/\*.*?\*/|//.*", "", rest).strip()
        if kind == "elif":
            raise ValueError(f"{marker}elif is not supported: {line!r}")
        if kind in ("ifdef", "ifndef"):
            stack.append(macro_true(rest.split()[0], defines) == (kind == "ifdef"))
        elif kind == "if":
            stack.append(eval_condition(rest, defines, c_style))
        elif kind == "else":
            stack.append(not stack.pop())
        else:
            stack.pop()
        out.append("")
    if stack:
        raise ValueError(f"unterminated {marker}if")
    return out


# ---------------------------------------------------------------------------
# mkkeywordhash.c: the keyword table


@dataclass
class Keyword:
    word: str
    token: str
    fallback: bool = False


def keyword_masks(lines: list[str]) -> dict[str, int]:
    """The keyword masks (`ALTER`, `WINDOWFUNC`, ..) after preprocessing: 0 for an omitted feature."""
    masks = {}
    for line in lines:
        m = re.match(r"#\s*define\s+([A-Z_]+)\s+(0x[0-9a-fA-F]+|\d+)\s*$", line.strip())
        if m:
            masks[m.group(1)] = int(m.group(2), 0)
    return masks


def read_keywords(src: str, defines: dict[str, str]) -> list[Keyword]:
    """The keywords this build of SQLite has (a keyword whose mask is 0 is omitted), in the table's order."""
    lines = preprocess(src.replace("\\\n", " ").splitlines(), defines, "#")  # continuation lines joined
    masks = keyword_masks(lines)
    body = "\n".join(lines).split("aKeywordTable[] = {")[1].split("};")[0]
    out = []
    for m in re.finditer(r'\{\s*"(\w+)",\s*"TK_(\w+)",\s*([\w| ]+?),\s*\d+\s*\}', body):
        mask = 0
        for part in m.group(3).split("|"):
            mask |= masks[part.strip()]
        if mask:
            out.append(Keyword(m.group(1), m.group(2)))
    if not out:
        raise ValueError("no keywords found in mkkeywordhash.c")
    return out


# ---------------------------------------------------------------------------
# parse.y: a Lemon grammar


@dataclass
class Grammar:
    productions: list[tuple[str, list[str], str]] = field(default_factory=list)  # (lhs, rhs, [PREC])
    precedence: list[tuple[str, int, str]] = field(default_factory=list)  # (token, level, Left|Right|None)
    fallback: list[str] = field(default_factory=list)  # tokens that become an identifier (ID)
    classes: list[tuple[str, list[str]]] = field(default_factory=list)  # %token_class name A|B
    wildcard: str = ""


def skip_block(src: str, i: int) -> int:
    """The index after the `{ .. }` C block starting at `src[i]`, braces in strings and comments skipped."""
    depth = 0
    while i < len(src):
        c = src[i]
        if src.startswith("/*", i):
            i = src.index("*/", i) + 2
            continue
        if src.startswith("//", i):
            i = src.index("\n", i)
            continue
        if c in "\"'":
            j = i + 1
            while src[j] != c:
                j += 2 if src[j] == "\\" else 1
            i = j + 1
            continue
        depth += {"{": 1, "}": -1}.get(c, 0)
        i += 1
        if depth == 0:
            return i
    raise ValueError("unterminated { block in parse.y")


TOKEN = re.compile(r"::=|%[a-z_]+|[A-Za-z_][\w|]*|\d+|[().\[\]]")


def lemon_tokens(src: str) -> list[str]:
    """parse.y as tokens; a `{ .. }` C block is the one token `{}`, comments are dropped."""
    out, i = [], 0
    while i < len(src):
        if src[i].isspace():
            i += 1
        elif src.startswith("/*", i):
            i = src.index("*/", i) + 2
        elif src.startswith("//", i):
            i = src.find("\n", i) % (len(src) + 1)
        elif src[i] == "{":
            i = skip_block(src, i)
            out.append("{}")
        else:
            m = TOKEN.match(src, i)
            if not m:
                raise ValueError(f"parse.y: unexpected {src[i:i + 20]!r}")
            out.append(m.group(0))
            i = m.end()
    return out


LIST_DIRECTIVES = {"%left": "Left", "%right": "Right", "%nonassoc": "None"}


def until_dot(toks: list[str], i: int) -> tuple[list[str], int]:
    """The words from `toks[i]` up to the `.` that ends a directive or rule, and the index after it."""
    j = toks.index(".", i)
    return toks[i:j], j + 1


def read_directive(toks: list[str], i: int, g: Grammar, level: int) -> tuple[int, int]:
    """The directive at `toks[i]`: its data into `g`; (the index after it, the next precedence level)."""
    d = toks[i]
    if d in LIST_DIRECTIVES:
        words, i = until_dot(toks, i + 1)
        g.precedence += [(w, level, LIST_DIRECTIVES[d]) for w in words]
        return i, level + 1
    if d == "%fallback":
        words, i = until_dot(toks, i + 1)
        if words[0] == "ID":
            g.fallback += words[1:]
        return i, level
    if d == "%token_class":
        words, i = until_dot(toks, i + 1)
        g.classes.append((words[0], words[1].split("|")))
        return i, level
    if d == "%wildcard":
        words, i = until_dot(toks, i + 1)
        g.wildcard = words[0]
        return i, level
    if d == "%token":
        return until_dot(toks, i + 1)[1], level
    # %type NAME {..}, %destructor NAME {..}: a symbol and a block; any other: one word or block
    return i + (3 if d in ("%type", "%destructor") else 2), level


def read_rule(toks: list[str], i: int, g: Grammar) -> int:
    """The rule at `toks[i]` (`lhs(A) ::= a b(X) . [PREC] {..}`) into `g`; the index after it."""
    lhs, i = toks[i], i + 1
    if toks[i] == "(":
        i += 3
    if toks[i] != "::=":
        raise ValueError(f"parse.y: expected ::= after {lhs}, found {toks[i]}")
    i += 1
    rhs = []
    while toks[i] != ".":
        if toks[i] == "(":
            i += 3
            continue
        rhs.append(toks[i])
        i += 1
    i += 1
    prec = ""
    if i < len(toks) and toks[i] == "[":
        prec, i = toks[i + 1], i + 3
    if i < len(toks) and toks[i] == "{}":
        i += 1
    g.productions.append((lhs, rhs, prec))
    return i


def read_grammar(src: str, defines: dict[str, str]) -> Grammar:
    toks = lemon_tokens("\n".join(preprocess(src.splitlines(), defines, "%")))
    g, i, level = Grammar(), 0, 1
    while i < len(toks):
        if toks[i].startswith("%"):
            i, level = read_directive(toks, i, g, level)
        else:
            i = read_rule(toks, i, g)
    return g


# ---------------------------------------------------------------------------
# The Charmi file


def library_defines(manifest: dict[str, dict]) -> dict[str, str]:
    """The vendored library's `-D` defines, as name -> value ("1" when the define has none)."""
    out = {}
    for d in manifest[LIBRARY].get("defines", []):
        name, _, value = d.partition("=")
        out[name] = value or "1"
    return out


def version_number(v: str) -> int:
    major, minor, patch = (int(x) for x in v.split("."))
    return major * 1000000 + minor * 1000 + patch


def charmi_string(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


HEADER = """\
// std.db.sql.sqlite.grammar: SQLite {version}'s grammar as data (docs/design/sql-compiler.md "The grammar source").
//
// GENERATED by tools/sql_grammar.py from src/parse.y and tool/mkkeywordhash.c of third_party/deps.toml
// `sqlite-grammar` {version}, evaluated with the defines `sqlite` is built with.  Do not edit: run
// `uv run python tools/sql_grammar.py` (tests/unit/test_sql_grammar.py checks this file is current).

import std.db.sql.grammar.Assoc
import std.db.sql.grammar.Keyword
import std.db.sql.grammar.Prec
import std.db.sql.grammar.Production
import std.db.sql.grammar.Source
import std.db.sql.grammar.TokenClass
import std.db.sql.grammar.kw
import std.db.sql.grammar.prec
import std.db.sql.grammar.rule

/// The sources these tables come from.
pub const SOURCE = Source {{
    engine: "SQLite",
    version: {number},
    files: "src/parse.y, tool/mkkeywordhash.c",
    wildcard: {wildcard},
}}
"""


WIDTH = 100  # charmc fmt's line width: a longer row is written one argument per line, as fmt would


def row(call: str, args: list[str]) -> str:
    """One table row, `    call(a, b, c),`, in charmc fmt's layout."""
    line = f"    {call}({', '.join(args)}),"
    if len(line) <= WIDTH:
        return line
    return f"    {call}(\n" + "".join(f"        {a},\n" for a in args) + "    ),"


def render(keywords: list[Keyword], g: Grammar, version: str) -> str:
    fallback = set(g.fallback)
    out = [HEADER.format(version=version, number=version_number(version), wildcard=charmi_string(g.wildcard))]
    out.append("/// Every keyword, with the token parse.y reads it as; `fallback`: it is also an identifier where a")
    out.append("/// keyword cannot stand (parse.y's `%fallback ID`), so it may name a table or column unquoted.")
    out.append("pub const KEYWORDS = [")
    for k in keywords:
        out.append(f"    kw({charmi_string(k.word)}, {charmi_string(k.token)}, {'true' if k.token in fallback else 'false'}),")
    out.append("]\n")
    out.append("/// The binary and unary operators' tokens by precedence: a higher `level` binds tighter.")
    out.append("pub const PRECEDENCE = [")
    for tok, level, assoc in g.precedence:
        out.append(f"    prec({charmi_string(tok)}, {level}, Assoc.{assoc}),")
    out.append("]\n")
    out.append("/// parse.y's token classes: a class matches any of its tokens.")
    out.append("pub const TOKEN_CLASSES = [")
    for name, toks in g.classes:
        out.append(f"    TokenClass {{ name: {charmi_string(name)}, tokens: {charmi_string(' '.join(toks))} }},")
    out.append("]\n")
    out.append("/// Every production of parse.y in this build, in its order: `lhs ::= rhs` (symbols separated by a space;")
    out.append("/// upper case is a token, `A|B` either token), and the token whose precedence the rule takes, if any.")
    out.append("pub const PRODUCTIONS = [")
    for lhs, rhs, p in g.productions:
        out.append(row("rule", [charmi_string(lhs), charmi_string(" ".join(rhs)), charmi_string(p)]))
    out.append("]")
    return "\n".join(out) + "\n"


def generate_parts(cache: str = "") -> tuple[list[Keyword], Grammar, str]:
    manifest = deps.manifest()
    tree = deps.fetch(DEP, manifest, cache)
    version = manifest[DEP]["version"]
    if version != manifest[LIBRARY]["version"]:
        raise ValueError(f"deps.toml: {DEP} {version} is not {LIBRARY} {manifest[LIBRARY]['version']}: bump both")
    defines = library_defines(manifest)
    with open(os.path.join(tree, "src/parse.y"), encoding="utf-8") as f:
        g = read_grammar(f.read(), defines)
    with open(os.path.join(tree, "tool/mkkeywordhash.c"), encoding="utf-8") as f:
        keywords = read_keywords(f.read(), defines)
    return keywords, g, version


def generate(cache: str = "") -> str:
    keywords, g, version = generate_parts(cache)
    return render(keywords, g, version)


# ---------------------------------------------------------------------------
# The language server's dialect fallback lists (keywords, functions, operators)

STRING = re.compile(r'"((?:[^"\\]|\\.)*)"')
# A row of the table: a helper called with the function's name (a string) first; rows may span lines.
ROW = re.compile(r'\b(scalar|aggregate|window|math1|rounding|json_pair)(?P<paren>\()\s*"')
# A row of operators.charmi: a helper called with the operator's spelling (a string) first.
OP_ROW = re.compile(
    r'\b(op|binary|unary|compare|arithmetic|division|bitwise|json_arrow|distinct_from)(?P<paren>\()\s*"'
)
# The prefix each row helper of functions.charmi puts before its doc (json_pair: one row per form).
DOC_PREFIX = {"scalar": "", "aggregate": "aggregate: ", "window": "window: ", "math1": "", "rounding": ""}
JSON_FORMS = (("json", "TEXT (JSON)"), ("jsonb", "BLOB (JSONB)"))


def call_args(src: str, open_paren: int) -> str:
    """The text between the `(` at `open_paren` and its `)`, strings skipped."""
    depth, i = 0, open_paren
    while True:
        m = STRING.match(src, i)
        if m:
            i = m.end()
            continue
        depth += {"(": 1, ")": -1}.get(src[i], 0)
        if depth == 0:
            return src[open_paren + 1:i]
        i += 1


def lsp_functions(src: str) -> list[tuple[str, str]]:
    """(name, what it gives) of every row of functions.charmi, in its order: a row is a helper call whose first
    string is the name (json_pair: the suffix of `json` and `jsonb`) and whose last string is the doc."""
    out = []
    for m in ROW.finditer(src):
        strings = STRING.findall(call_args(src, m.start("paren")))
        name, doc = strings[0], strings[-1]
        if m.group(1) == "json_pair":
            out += [(base + name, what + doc) for base, what in JSON_FORMS]
        else:
            out.append((name, DOC_PREFIX[m.group(1)] + doc))
    if not out:
        raise ValueError("no function rows found in std/db/sql/sqlite/functions*")
    return out


def lsp_operators(src: str) -> list[tuple[str, str]]:
    """(spelling, doc) of every operator in std/db/sql/sqlite/operators.charmi, deduplicated by spelling."""
    body = src.split("pub const OPERATORS = [", 1)[1]
    out: list[tuple[str, str]] = []
    seen: dict[str, int] = {}
    for m in OP_ROW.finditer(body):
        strings = STRING.findall(call_args(body, m.start("paren")))
        spelling, doc = strings[0], strings[-1]
        if spelling in seen:
            idx = seen[spelling]
            out[idx] = (spelling, out[idx][1] + "; unary: " + doc)
        else:
            seen[spelling] = len(out)
            out.append((spelling, doc))
    if not out:
        raise ValueError("no operator rows found in std/db/sql/sqlite/operators.charmi")
    return out


def replace_lsp_list(lsp: str, header: str, body: str) -> str:
    head, rest = lsp.split(header + "\n", 1)
    tail = rest.split("\n]\n", 1)[1]
    return head + header + "\n" + body + "]\n" + tail


def with_lsp_tables(
    lsp: str,
    keywords: list[Keyword],
    funcs: list[tuple[str, str]],
    ops: list[tuple[str, str]],
) -> str:
    """features_sql.charmi with SQL_KEYWORDS, SQL_FUNCTIONS, and SQL_OPERATORS replaced."""
    kw_body = "".join(f'    "{k.word}",\n' for k in keywords)
    fn_body = "".join(f'    ("{name}", "{doc}"),\n' for name, doc in funcs)
    op_body = "".join(f'    ("{sp}", "{doc}"),\n' for sp, doc in ops)
    lsp = replace_lsp_list(lsp, LSP_KEYWORDS, kw_body)
    lsp = replace_lsp_list(lsp, LSP_LIST, fn_body)
    lsp = replace_lsp_list(lsp, LSP_OPERATORS, op_body)
    return lsp


def read_functions() -> str:
    """The function table's modules, one after the other."""
    texts = []
    for path in FUNCTIONS:
        with open(path, encoding="utf-8") as f:
            texts.append(f.read())
    return "\n".join(texts)


def read_operators() -> str:
    with open(OPERATORS, encoding="utf-8") as f:
        return f.read()


def outputs() -> dict[str, str]:
    """Each generated file and its text."""
    keywords, g, version = generate_parts()
    rows = lsp_functions(read_functions())
    ops = lsp_operators(read_operators())
    with open(LSP, encoding="utf-8") as f:
        lsp = with_lsp_tables(f.read(), keywords, rows, ops)
    return {OUT: render(keywords, g, version), LSP: lsp}


def main(argv: list[str]) -> int:
    stale = 0
    for path, text in outputs().items():
        rel = os.path.relpath(path, ROOT)
        old = open(path, encoding="utf-8").read() if os.path.exists(path) else ""
        if old == text:
            continue
        if "--check" in argv:
            print(f"{rel} is stale: run uv run python tools/sql_grammar.py")
            stale = 1
            continue
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        print(f"wrote {rel}")
    return stale


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
