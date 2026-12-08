## Everyday helpers (lane ergo-scan-2)

Small conveniences for the cases every program meets (decision ergo-scan-2):

| Module | Helper | Replaces |
|---|---|---|
| `collections` | `xs.contains(&x)`, `xs.first_mut()`, `xs.last_mut()`, `xs.reverse()` on `List` | a `find` closure; `get_mut(len - 1)`; a swap loop |
| `collections` | `m.get_or(&k, default)` on `Map` (a copyable `V`) | `*(m.get(&k) ?? &0)` |
| `str` | `s.rsplit_once(sep)`, `s.parse_f64()` on `Str` and `String`; `split`, `split_at`, `slice`, `char_indices`, `nth_char`, `is_ascii` on `String` | `str.parse_f64(s.as_bytes())`; `t.as_str().split(..)` |
| `str` | `b.len()`, `b.is_empty()` on `StrBuf(N)` | `b.as_str().len()` |
| `sync` | `ch.is_empty()` on `Channel(T)` | `ch.len() == 0` |
| `fs` | `fs.exists(path)` | `fs.stat(path).is_ok()` |
| `time` | `d.as_secs()`, `d.as_millis()`, `d.as_micros()` (`u64`, saturating), `d.as_secs_f64()` on `Duration` | `d.secs()`; `d.as_millis().truncate(u64)`; splitting `secs` by hand |
| `str` | `s.split_str(", ")`, `s.replace(alloc, a, b)`, `s.to_ascii_lower(alloc)`, `s.to_ascii_upper(alloc)` on `Str` (`String` forwarders take no allocator) | a `find` loop; a byte loop with `ascii.to_lower` |
| `str` | `String.push_char` returns `CharError!void`; `push_bytes` and `from_utf8` return `TextError!..` | an inferred `!void` |
| `fs` | `fs.read_file(alloc, path)` (allocator first), `fs.read_dir(path)` | `read_file(path, alloc)`; `Dir.open(fs, path)` |
| `process` | `env.spawner().status(alloc, &cmd)`; `env.spawner().output(alloc, &cmd)` (an `Output`: `status`, `stdout`, `stderr` lists, both pipes read together; decision for-try) | `spawn` then `wait`; piping, reading and closing each stream by hand |
| `fs` | `for try e in &mut dir` over `fs.read_dir(path)` (any `next` returning `E!?X`; decision for-try) | `loop { match d.next()? { Some(e) => .., None => break } }` |
| `math` | `sqrt`, `floor`, `ceil`, `round`, `trunc` (from `math.float`); `wrapping_abs(T, x)`, `saturating_abs(T, x)`; `clamp_to(T, x, lo, hi)` with run-time bounds | `math.float.sqrt`; `math.abs(T, x) ?? ..` |
| `json` | `json.parse(alloc, text)` (options: `json.parse_with(alloc, text, opts)`) | `json.parse(alloc, text, json.ParseOptions.default())` |
| `array` | `arr.get_mut(i)` (`?&mut T`) on `[N]T` | range-proof workarounds on `arr[i] = v` |
| `net` | `UdpSocket.bind_with(net, addr, v6only)` | binding `0.0.0.0:P` and `[::]:P` side by side without `v6only = true` |

```charmi
let seen = counts.get_or(&word, 0)
if names.contains(&name) { return }
let secs = elapsed.as_secs_f64()
let (dir, file) = path.rsplit_once("/") ?? (".", path)
let level = math.clamp_to(i32, wanted, min_level, max_level)
```
