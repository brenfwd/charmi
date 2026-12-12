"""Writes charmc2/src/diag/codes.charmi from charmc2/data/codes.tsv.

Run `uv run charmc2/data/gen_codes.py` after editing the table; a test in diag compares the two.
"""
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[2]
TABLE = ROOT / "charmc2/data/codes.tsv"
OUT = ROOT / "charmc2/src/diag/codes.charmi"


def pascal(text: str, sep: str) -> str:
    return "".join(w[:1].upper() + w[1:].lower() for w in text.split(sep))


def main() -> None:
    rows = [
        line.split("\t")
        for line in TABLE.read_text().splitlines()
        if line and not line.startswith("#")
    ]
    families: list[str] = []
    for row in rows:
        if row[2] not in families:
            families.append(row[2])
    out = [HEADER.rstrip("\n"), ""]
    out.append("/// The checker family a code belongs to (the table's third column).")
    out.append("pub const Family = enum {")
    for f in families:
        out.append(f"    /// {f}")
        out.append(f"    {pascal(f, ' ')},")
    out.append("")
    out.append("    /// The family's name as the table writes it.")
    out.append("    pub fn text(self: &Family) []u8 {")
    out.append("        match *self {")
    for f in families:
        out.append(f'            .{pascal(f, " ")} => "{f}",')
    out.append("        }")
    out.append("    }")
    out.append("}")
    out.append("")
    out.append(f"/// The number of codes in the table.\npub const COUNT: usize = {len(rows)}")
    out.append("")
    out.append("/// One diagnostic code; the variant is the code's kebab-case name in Pascal case.")
    out.append("pub const Code = enum(u16) {")
    for row in rows:
        out.append(f"    /// {row[0]}: {row[4]}")
        out.append(f"    {pascal(row[1], '-')},")
    out.append(CODE_METHODS.rstrip("\n"))
    out.append("}")
    out.append("")
    out.append("/// One row of the table.")
    out.append("const Row = struct {")
    out.append("    text: []u8,")
    out.append("    name: []u8,")
    out.append("    family: Family,")
    out.append("    severity: Severity,")
    out.append("    summary: []u8,")
    out.append("}")
    out.append("")
    out.append(f"const ROWS: [{len(rows)}]Row = [")
    for row in rows:
        sev = "Error" if row[3] == "error" else "Warning"
        summary = row[4].replace("\\", "\\\\").replace('"', '\\"')
        out.append(
            f'    Row {{ text: "{row[0]}", name: "{row[1]}", family: .{pascal(row[2], " ")}, '
            f'severity: .{sev}, summary: "{summary}" }},'
        )
    out.append("]")
    OUT.write_text("\n".join(out) + "\n")


HEADER = """\
// diag.codes: the diagnostic code table as an enum.  GENERATED from charmc2/data/codes.tsv by
// charmc2/data/gen_codes.py: edit the table and run `uv run charmc2/data/gen_codes.py`.
//
// Exports, each imported by name (`import diag.codes.Code`): `Code`, `Family`, `COUNT`.

import base.stop.fatal_bug
import diag.severity.Severity
"""

CODE_METHODS = """\

    /// The code as written: a letter and four digits (`T0001`).
    pub fn text(self: &Code) []u8 { self.row().text }

    /// The code's kebab-case name (`type-mismatch`).
    pub fn name(self: &Code) []u8 { self.row().name }

    /// The checker family of the code.
    pub fn family(self: &Code) Family { self.row().family }

    /// The one-line summary from the table.
    pub fn summary(self: &Code) []u8 { self.row().summary }

    /// The severity the table gives the code before any lint level changes it.
    pub fn default_severity(self: &Code) Severity { self.row().severity }

    /// The code written as `text` (`T0001`), if there is one.
    pub fn from_text(text: []u8) ?Code {
        for (i, row) in ROWS.iter().enumerate() {
            if row.text == text { return Code.try_from(i.truncate(u16)) }
        }
        None
    }

    /// The code with this kebab-case name, if there is one.
    pub fn from_name(name: []u8) ?Code {
        for (i, row) in ROWS.iter().enumerate() {
            if row.name == name { return Code.try_from(i.truncate(u16)) }
        }
        None
    }

    /// The code at position `index` of the table.
    pub fn nth(index: usize) ?Code { Code.try_from(index.try_truncate(u16)?) }

    fn row(self: &Code) &Row {
        let index = (*self) as u16
        ROWS.get(index as usize) ?? fatal_bug("code outside the table")
    }
"""

main()
