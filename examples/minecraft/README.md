# A Minecraft server in Charmi (spec 11, Phase 6.1)

A Minecraft Java Edition **1.21.1** (protocol 767) server written with std
only (no `extern` of its own).  It tests the language at application scale:
linear connections that must be disconnected on every path, no panics on
malformed input, errors as values, comptime-generated packet code, fibers.

Slice 6.1a: the protocol layer, the server list ping and login, offline and
online.  Slice 6.1b: the configuration and play states -- a flat world,
creative mode, several players who see each other move, break and place
blocks and chat -- on a 20-tick-a-second tick thread.  Slice 6.1c: the
world saved in Anvil region files, load bots written in Charmi (`bot/`),
the load and soak tests, and the write-up
([docs/minecraft-writeup.md](../../docs/minecraft-writeup.md)).

## Run it

```
cd examples/minecraft && uv run charmi0 run -O2 -- --port 25565
```

Add `localhost:25565` in a 1.21.1 client's server list: it shows the MOTD
and the player count.  Type `list`, `status` (live fibers, open connections,
players) or `help` on the console; `stop` or the end of input (Ctrl-D)
disconnects everyone, saves the world, joins every fiber and thread and
prints the tick and world counters and `connections: opened N,
disconnected N` last.  Ctrl-C kills the process and skips that clean
shutdown -- and the save: what changed since the last autosave is lost.  To feed the console from elsewhere,
run it on a FIFO in the background:

```
mkfifo /tmp/mc-console
cd examples/minecraft && uv run charmi0 run -O2 -- --port 25565 < /tmp/mc-console &
exec 3> /tmp/mc-console      # keep the FIFO open
echo list >&3
exec 3>&-                    # end of input: the server stops cleanly
```

### Static build

```
cd examples/minecraft && uv run charmi0 build -O2 --static -o minecraft-server
```

makes one self-contained executable (6.2 MB; the dynamic build is 0.37 MB and needs the
host's libc and libcrypto): copy that single file to a server with no libraries installed.
The online mode's RSA key exchange and AES-128-CFB8 run on OpenSSL's `libcrypto` built for
LLVM-libc (spec 8.3, docs/std.md "Static builds"); it needs the LLVM-libc and OpenSSL
caches (`uv run python tools/llvm_libc_build.py && uv run python tools/openssl_build.py`).
`CHARMI_MC_STATIC=1 uv run python -m unittest discover -s tests/minecraft` runs the tests
below against the static server and bots.

Options: `--port N` (0: any free port; `listening on HOST:PORT` is printed
first either way), `--bind ADDR` (0.0.0.0), `--motd TEXT` (at most 1,024 bytes), `--max-players N`
(20), `--compression-threshold N` (256; -1 turns compression off),
`--login-timeout-ms N` (30000), `--online` (RSA-1024 key exchange,
AES-128-CFB8, and the session server through `curl` from PATH),
`--session-url URL` (https://sessionserver.mojang.com), `--view-distance N`
(8; 2..32, a player gets the smaller of it and its client's),
`--keepalive-ms N` (10000; no reply within three intervals is a kick),
`--world DIR` (`world`: the region files go to `DIR/region/r.X.Z.mca`; only
changed chunks are written, and the directory is made on the first save),
`--autosave-ticks N` (6000, five minutes; 0: save only at `stop`).

The world: chunks are made flat on first use and loaded from their region
file when it has them; a chunk whose saved data is cut short or corrupt is
logged (`world: chunk X Z in DIR/region is unreadable (..); regenerated`),
made flat again and written at the next save.  A region is rewritten whole
into `r.X.Z.mca.tmp` and renamed over the old file (decisions D-420).

## Bots

`bot/` is a second package: load bots, one thread per bot, that ping,
log in offline as `bot_<i>`, walk randomly at 20 Hz within 32 blocks of
spawn, chat every 5 s and place or break a block every 2 s, then
disconnect and print their counters:

```
cd examples/minecraft && uv run charmi0 run -O2 -- --port 25565 --max-players 100 &
cd examples/minecraft/bot && uv run charmi0 run -O2 -- --port 25565 --bots 10 --seconds 20
```

Options: `--host ADDR` (127.0.0.1), `--port N` (25565), `--bots N` (10;
the server's `--max-players`, 20 by default, must leave room), `--seconds
N` (20), `--view-distance N` (2).  The exit status is 1 if a bot failed.

The soak test, by hand (50 bots for an hour by default; RSS, descriptors
and tick overruns logged each minute; `stop` and the exit checked at the
end):

```
systemd-run --user --scope -q -p MemoryMax=8G -p MemorySwapMax=2G -- examples/minecraft/scripts/soak.sh
SOAK_BOTS=10 SOAK_SECONDS=120 examples/minecraft/scripts/soak.sh
```

## Checking it with a real client

Only someone with a Minecraft Java Edition 1.21.1 client can do this (the
tests use an independent Python client); it was not done in slice 6.1b:

1. `cd examples/minecraft && uv run charmi0 run -O2 -- --port 25565 --world /tmp/mcworld`
2. In the 1.21.1 client: Multiplayer, Direct Connection, `localhost:25565`.
3. Join (offline mode: any name), walk around (new chunks load, old ones
   unload), break a block (left click), place one from the hotbar (right
   click), chat, and try a command (`/help` answers "Unknown command").
4. With a second client (another name): each sees the other in the tab list
   and in the world, moving and building; chat reaches both.
5. Type `stop` on the server's console: both clients see "Server closed",
   and the server prints `world: .. saved N in M region writes`.
6. Start it again with the same `--world /tmp/mcworld` and join: the blocks
   placed and broken in step 3 are as they were left.

Things to report back: anything the client refuses (it then shows a
disconnect screen with the reason), missing chunks, players that do not
render, and whether the client complains about missing tags (the server
sends no Update Tags yet, decisions D-412).

## Layout

| Module | What |
| --- | --- |
| `main` | the options, the listener, the channels, the console, net and tick threads in a `thread.Scope` |
| `mc.version` | every version number except packet IDs (1.21.1, 767, data version 3955) |
| `mc.nbt` | NBT: a flat node list, explicit stack (depth 512), file and network forms, modified UTF-8 |
| `mc.proto.types` | the wire types (`VarInt`, `Uuid`, `Position`, `BoundedStr(N)`, `Prefixed(T, N)`, ...) and `ProtoError` |
| `mc.proto.reader`, `mc.proto.writer` | reading from one payload slice; writing into a `Sink` (a list, or an array at compile time) |
| `mc.proto.codec` | `encode` by `comptime for` over the fields, `decode` and the per-state `dispatch` `match` generated by macros |
| `mc.proto.ids` | every packet ID |
| `mc.proto.packets.{handshake,status,login,configuration,play}` | the packet structs |
| `mc.net.conn` | `Connection`: framing, compression, encryption, `disconnect` |
| `mc.net.msg` | the messages between the threads (`ToTick`, `ToNet`) and the per-connection output queues |
| `mc.net.server` | the fiber scheduler: acceptor, router, one fiber per connection; status, login, configuration and play |
| `mc.world` | the flat world: chunks of 24 sections (`SectionStore`), Chunk Data and Update Light, dirty chunks, load on first use and save |
| `mc.world.anvil` | the Anvil region files: the 8 KiB header, zlib chunks of file-form NBT (palettes of `{Name, Properties}`), rebuilding a region into `.tmp` and renaming it |
| `mc.game.tick` | the tick thread: the players, keep-alives, chunk streaming, entities, chat, blocks |
| `mc.auth.{offline,online,session}` | names and offline UUIDs; RSA and the server hash; the `curl` session check |
| `bot.main`, `bot.client`, `bot.conn` (in `bot/`) | the bots' options and threads; one bot's life; its linear `BotConn` (framing and compression) |

The protocol as implemented: [docs/minecraft-protocol.md](../../docs/minecraft-protocol.md).
Decisions: docs/decisions.md D-401 .. D-410 (6.1a), D-411 .. D-419 (6.1b),
D-420 .. D-423 (6.1c).

## Tests

* `uv run charmi0 test` here: the modules' `test` blocks (codec vectors, NBT
  vectors and depth 513, the key exchange, fibers and hand-backs).
* `uv run python -m unittest discover -s tests/minecraft` from the
  repository root (the `minecraft` stage of `./ci.sh`): an independent
  Python client (`tests/minecraft/mcclient.py`, standard library only, with
  its own AES-CFB8 and RSA) drives status, login at several compression
  thresholds, online login against a fake session server, malformed input
  (2,000 fuzzed cases, also in configuration and play), configuration and
  play (`test_play.py`: the join and its chunks, two players, blocks,
  keep-alive, movement rules, backpressure), persistence (`test_persist.py`:
  a placed block decoded from the region file independently and served
  after a restart, autosave, a region cut at 20 offsets, corrupt chunks, the
  fatal path) and shutdown, against a build made with `--leak-check`.
* `CHARMI_MC_STATIC=1` (ci.sh's `static` stage) builds the server and the bots `--static` and
  runs the same tests, the load test included, against them (`test_static_binary.py` checks they
  have no program interpreter).
* `test_load.py` (the `minecraft_load` stage): the server and 10 bots for
  20 s, both built with `--leak-check`.
* `examples/check.py` builds this package and `bot/` at -O0, runs them with
  stdin `/dev/null` (the bots with `--bots 0`) and runs their tests.
