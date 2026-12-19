## Line differences: `std.diff`

`import std.diff`: `diff.unified(alloc, old, new, context, &mut out)` appends the hunks of a unified diff (the format
of `diff -u` and `git diff`) that turn the text `old` into `new`, each change with `context` unchanged lines around it
(`diff.CONTEXT` is 3, what `diff -u` shows); equal texts append nothing.  The caller writes the `---` / `+++` header it
wants.  The edit script is the shortest one (Myers's algorithm, as GNU diff and git use), so texts that are nearly
equal cost little whatever their size.  A last line without a line break is followed by `\ No newline at end of file`.

```charmi
import std.diff

fn demo(alloc: Allocator) !void {
    var out = List(u8).init(alloc)
    defer out.deinit()
    diff.unified(alloc, "fn g(){}\n", "fn g() {}\n", diff.CONTEXT, &mut out)?
    // "@@ -1 +1 @@\n-fn g(){}\n+fn g() {}\n"
}
```
