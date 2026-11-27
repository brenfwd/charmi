# 38. Time and clocks

`std.time` has `Duration` (exact seconds and nanoseconds), `Instant` (the monotonic clock, for measuring), and
`SystemTime` (the wall clock). Reading a clock is a capability: `env.clock()`. For code that must be repeatable,
`time.manual_clock()` makes a clock that only moves when you tell it to.

```charmi
import std.io
import std.time
import std.time.Duration

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()

    // Durations are exact (seconds and nanoseconds), and their arithmetic is checked.
    let d = Duration.from_millis(1500)
    out.println("{} s + {} ns", d.as_secs(), d.subsec_nanos())?
    let sum = d.checked_add(Duration.from_secs(2)) ?? Duration.ZERO
    out.println("sum: {} ms", sum.as_millis())?
    let one = Duration.from_secs(1)
    let two = Duration.from_secs(2)
    out.println("checked 1s - 2s is None: {}", one.checked_sub(two).is_none())?
    out.println("saturating 1s - 2s is zero: {}", one.saturating_sub(two).is_zero())?

    // The real clock is a capability, like `env.stdout()`: it reads the time, so a test cannot predict it.
    let real = env.clock()
    let t0 = real.now()
    let t1 = real.now()
    out.println("monotonic: {}", t1.since(t0).is_some())?  // `since` is None if time ran backwards
    out.println("wall clock is after 1970: {}", real.wall().since_epoch().is_some())?

    // A manual clock only moves when told to, so code that sleeps or measures is deterministic.
    let clock = time.manual_clock()
    defer time.retire_manual_clock(clock)  // clocks are linear, like every capability
    let start = clock.now()
    clock.sleep(Duration.from_millis(250))  // does not wait: it advances the clock by 250 ms
    clock.advance(Duration.from_secs(2))
    let since = clock.now().since(start) ?? Duration.ZERO
    out.println("manual clock: {} ms later", since.as_millis())?
    Ok()
}
```

```console
$ charmi run 38-time-and-clocks.charmi
1 s + 500000000 ns
sum: 3500 ms
checked 1s - 2s is None: true
saturating 1s - 2s is zero: true
monotonic: true
wall clock is after 1970: true
manual clock: 2250 ms later
```

- `Duration` arithmetic never overflows silently: `checked_add`, `checked_sub` and `checked_mul` return an
  [option](10-options.md), the `saturating_*` forms stop at zero or `Duration.MAX`.
- `a.since(b)` is `None` when `b` is later than `a`; `saturating_since` gives zero instead.
- `clock.sleep(d)` on a manual clock does not wait: it advances the clock. A [fiber](28-fibers.md) scheduler made
  with a manual clock jumps to its next timer, so timeouts and ordering do not depend on how fast the machine is.
  That is how to test code that waits.
- `SystemTime` is for dates: `since_epoch()` gives the time since `time.UNIX_EPOCH`. Use `Instant` to measure.
- For wall-clock dates and times in an IANA time zone (embedded, no `/usr/share/zoneinfo` dependency), use
  `time.TimeZone.load("America/Los_Angeles")?`, `clock.now_in(tz)` (with `.rfc3339()` for strict RFC 3339),
  `time.DateTime`, `time.TimeOfDay.parse("08:30")?`, and `tz.resolve(dt, time.Disambiguate.Compatible)?`
  (or `tz.resolve_ambiguous(dt)` to inspect `Unique`, `Fold`, and `Gap`).

Previous: [Unsafe code and audit](37-unsafe.md) | [Index](README.md) | Next: [Hashing](39-hashing.md)
