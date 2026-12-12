# Diagnostic explanations

`charmi explain CODE` (or `charmi explain NAME`) prints the registry record of a code (charmc/src/codes.charmi)
followed by `CODE.md` from this directory, which the CLI module charmc/src/explain.charmi embeds.  A new file
also goes into `codes.EXPLAINED` (charmc/src/codes.charmi): a diagnostic whose code is listed there ends with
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

- The heading is the code and its registered name.
- `## Example` holds one `charmi` block: a whole file that `charmi check` rejects with this code and no other.
- `## Fix` holds one `charmi` block that `charmi check` accepts with no diagnostic.
- `## Spec` names a file under docs/spec/ and the section.

tests/charmc/test_explain.py checks every file: the heading against the registry, and both examples with charmc, so
the explanations cannot rot.  Lines stay under 100 columns; this README is not embedded.
