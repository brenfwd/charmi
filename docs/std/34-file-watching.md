# File watching: `std.fs.watch`

`std.fs` provides first-class, fiber-aware, zero-polling filesystem watching backed by `inotify` on Linux and `kqueue` (`EVFILT_VNODE`) on macOS (`aarch64-apple-darwin`).

## Quick start

Watch any file or directory through the `Fs` capability (`env.fs()`):

```charmi
import std.fs
import std.sync.Cancel

var w = env.fs().watch(alloc, "config.toml")?
defer w.close()

while w.next_until(stop)? is Some(ev) {
    // ev.path is []u8, ev.kind is fs.WatchKind
    reload(ev.path)
}
```

When watching a file, `Watcher` automatically watches its parent directory under the hood and filters by basename. Atomic temp-file + `rename()` saves (`vim`, `sed -i`, VS Code), delete + recreate, and files that do not exist yet when the watch starts all deliver events without losing the watch.

## Multi-path and recursive trees

- **Multiple paths:** `var w = env.fs().watcher(alloc)?`, then `w.add(path)?` for any mix of files and directories, and `w.remove(path)` to stop watching one.
- **Recursive trees:** `var w = env.fs().watch_recursive(alloc, "assets")?` (or `w.add_recursive(dir)?`) walks existing subdirectories and automatically registers newly created or moved-in subdirectories as events arrive, so nested writes are never missed.

## Receiving events

`Watcher` satisfies `std.event.Source` (`raw_fd()`), so all blocking waits park the current fiber on `std.event`'s reactor with 0% idle CPU:

| Method | Behavior |
|---|---|
| `w.try_next()` | Non-blocking; `Ok(None)` if no event is ready |
| `w.next()` | Parks until the next `WatchEvent` |
| `w.next_timeout(d)` | Parks up to `d`; `Ok(None)` on timeout |
| `w.next_until(cancel)` | Parks on the OS watcher and `sync.Cancel` (`http.Stop`) simultaneously; `Ok(None)` immediately on cancel |
| `w.next_until_timeout(cancel, d)` | Parks on the OS watcher, `cancel`, and `d` |
| `w.next_debounced(cancel, quiet)` | Coalesces editor save bursts arriving within `quiet` into one event |

`WatchEvent { path: []u8, kind: WatchKind }` borrows `path` from the `Watcher` until the next call on `w` (no per-event allocation or `deinit`). `WatchKind` is `Created`, `Modified`, `Removed`, `Renamed`, or `Rescan` (OS event queue overflow — re-read watched state).

## Composable helpers

- **`fs.follow(alloc, path, stop, quiet, on_change)`** / **`fs.follow_recursive(...)`**: opens a watcher, coalesces bursts within `quiet`, calls `on_change(ev)` on each change, and closes cleanly when `stop` is cancelled.
- **`fs.watch_into_notify(alloc, path, &notify, stop, quiet)`** / **`w.pump_notify(&notify, stop, quiet)`**: bridges any watcher into a `std.sync.Notify`, so any number of fibers or HTTP SSE streams can subscribe with `notify.subscribe()` and wait via `stop.wait_change(&mut sub)`.
- **Live `@cli.app` config reload (`std.cli.watch`)**: for reloading a service's TOML config without writing a watch loop by hand, use `cli.watch(Config, &env, alloc)` / `cli.watch_validated(...)` and `app.cfg.follow(App, &env)` (see [Command lines](22-command-lines.md#live-configuration-reload-clilivet-and-cliwatch)).

## Portability

- **Linux:** `inotify_init1(IN_NONBLOCK | IN_CLOEXEC)` registered on `std.event`'s epoll reactor.
- **macOS (`aarch64-apple-darwin`):** `kqueue` `EVFILT_VNODE` with `O_EVTONLY` on parent directories and target files, registered on `std.event`'s kqueue reactor.
- **WASI:** returns `IoError.Os(ENOSYS)`.
