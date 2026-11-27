# 44. Packages and modules

A program that outgrows one file becomes a package: a directory with a `charmi.toml` and a `src/` tree. Every
file under `src/` is a module named by its path (`src/text/words.charmi` is `text.words`), and `charmi run`,
`charmi test` and `charmi build` work from anywhere inside the package. `charmi new NAME` makes the layout.

`charmi.toml`
```toml
[package]
name = "wordstats"
```

`src/main.charmi`
```charmi
import std.io
import std.str.Str
import text.report
import text.words

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    let sample: Str = "the quick brown fox jumps over the lazy dog the end"
    let n = words.count(sample)
    out.println("{} words", n)?
    report.print_longest(&mut out, sample)?
    Ok()
}
```

`src/text/words.charmi`
```charmi
package text

import std.str.Str
import std.testing

/// Counts the words of `s`, which are separated by single spaces.
pub fn count(s: Str) usize {
    var n: usize = 0
    for _ in s.split(' ') { n +%= 1 }
    n
}

/// The longest word of `s` (the first, on a tie).
pub fn longest(s: Str) Str {
    var best: Str = ""
    for w in s.split(' ') {
        if w.len() > best.len() { best = w }
    }
    best
}

test "count" {
    testing.expect_eq(3, count("a bb ccc"))?
}

test "longest takes the first of equals" {
    testing.expect_eq(Str, "quick", longest("the quick brown fox"))?
}
```

`src/text/report.charmi`
```charmi
package text

import std.io
import std.str.Str
import text.words

/// Prints the longest word of `s`.
pub fn print_longest(out: &mut io.Stdout, s: Str) io.IoError!void {
    out.println("longest: {}", words.longest(s))?
    Ok()
}
```

```console
$ charmi run
11 words
longest: quick
```

```console
$ charmi test
test text.words: "count" ... ok
test text.words: "longest takes the first of equals" ... ok

test result: ok. 2 passed; 0 failed; 0 filtered out
```

- The notes below go beyond the files shown. Items are private to their module unless marked `pub`. `pub(package)` makes an item visible to the files of
  the same directory, which share the `package text` line at their top.
- `import text.words` imports the module, used as `words.count(..)`; `import text.words.count` imports one item,
  and `import text.words as w` renames the module.
- `main` is `src/main.charmi`. A library has `src/NAME.charmi` instead (`charmi new NAME --lib`), and a package
  adds others with `charmi add` ([Getting started](../getting-started.md)).
- `test` blocks sit beside the code they test, and `charmi test` finds those in every module.
- Other packages are dependencies: `charmi add web` (a first-party package: the toolchain ships it, and
  `charmi.lock` records which toolchain), `charmi add ../util` (a directory), `charmi add github.com/a/b@v1.2.0`
  (git), `charmi add URL --subdir pkg/z --tag v1` (a package inside a repository).  `charmi dev web ../charmi/pkg/web`
  builds one from your checkout until `charmi dev web --off`.  An error in a dependency names its file by the
  package, `web@toolchain/src/live.charmi:12`, and its types as you import them, `web.Live(u32)`.

Previous: [Event loop](43-event-loop.md) | [Index](README.md) | Next: [Embedding files](45-embedding.md)
