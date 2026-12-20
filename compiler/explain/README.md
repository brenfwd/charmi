# Diagnostic explanations

`charmi explain CODE` (or `charmi explain NAME`) prints the record of a code (its row in `compiler/data/codes.tsv`)
followed by `CODE.md` from this directory.  A code that has a file here is one whose diagnostics end with
`= for more: charmi explain CODE`.

Each file is named after its code (`T0001.md`) and has exactly these parts, in this order:

````
# T0001: type-mismatch

What the code means: one or two short paragraphs, in the reader's terms.

## Example

```charmi
pub fn main() void {
    let n: i32 = "seven"
}
```

## Fix

How to fix it, then the example fixed:

```charmi
pub fn main() void {
    let n: i32 = 7
}
```

## Spec

docs/spec/03-type-system.md, 3.4 Type equality and coercion
````

- The heading is the code and its name in `codes.tsv`.
- `## Example` holds one `charmi` block: a whole file that `charmi check` rejects with this code and no other.
- `## Fix` holds one `charmi` block that `charmi check` accepts with no diagnostic.
- `## Spec` names a file under docs/spec/ and the section.

A test checks every file: the heading against the table, and both examples with the compiler, so the explanations
cannot rot.  Lines stay under 100 columns; this README is not embedded.
