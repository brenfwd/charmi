## From Rust

With `a` = `env.allocator()` or `other.alloc` (a container's stored
allocator):

| Rust | Charmi |
| --- | --- |
| `Vec::new()` | `List(T).init(a)` |
| `vec![1, 2, 3]` | `List(u32).from_slice(a, &[1, 2, 3])?` |
| `v.push(x)` | `v.push(x)?` |
| `String::from(s)` | `String.from(a, s)?` |
| `drop(v)` | `v.deinit()` |
| `*m.entry(w).or_insert(0) += 1` (`HashMap<String, u32>`) | `let n = m.entry_str(w, 0)?` (`m: Map(String, u32)`) then `*n = (*n).saturating_add(1)` |
| `v.sort_unstable()` | `v.sort_unstable()` |
| `v.sort_by_key(\|r\| r.id)` | `v.sort_by_key(fn (r) { r.id })?` |
| `ids.sort_with(\|a, b\| s[*a].cmp(&s[*b]))` (captures `s`) | `ids.sort_with_ctx(&s, fn (s, a, b) { .. })?` (the state is the context) |
| `HashMap<(u32, u32), V>` / `#[derive(Hash, Eq)] struct K` | `Map((u32, u32), V)` / `struct { pub a: u32, pub b: u32 }`, no derive |
| `write!(buf, "{}:{}", h, p)?` (`buf: Vec<u8>`) | `fmt("{}:{}", h, p).append_to_bytes(&mut buf)?` |
| `format!("{:>w$}", x)` | `fmt("{:>w$}", x)` (`w: usize` in scope) |
| `strum`'s `e.as_ref()` / Zig `@tagName(e)` | `meta.tag_name(E, &e)` |
| `Box::new(x)` | `Box(T).init(a, x)?` |
| `fs::read_to_string(p)?` | `env.fs().read_to_string(p, &mut s)?` |
| `f.lock()?` ... `drop(f)` (Rust 1.89 `File::lock`) | `f.lock()?` ... `f.close()?` (the lock goes with the file) |
| `println!("{}", x)` | `fmt("{}\n", x).write_to(dyn io.Writer(&mut out))?` with `var out = env.stdout()` |
| `std::process::exit(3)` | `process.exit(3)` |
| `std::env::args()` | `env.args()` |
| `Command::new("sh").arg("-c").output()` | `env.spawner().output(a, &Command.init(&argv))?` (`.status`, `.stdout`, `.stderr`; `deinit()`) |
| `Command::new("sh").status()` | `env.spawner().status(a, &Command.init(&argv))?` |

