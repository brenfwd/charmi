# raft_kv: a replicated key-value store on Raft

Three (up to five) nodes keep a key-value map consistent with Raft (leader election, log replication, commit index,
log compaction).  Clients get, put and compare-and-set with linearizable results and exactly-once effects.  The
consensus core is a deterministic state machine, so the same code runs in two worlds:

```
raft_kv                                  # the deterministic simulation, three seeds (what examples/check.py runs)
raft_kv serve 7001,7002,7003 0 n0.wal    # node 0 of a real cluster over TCP; its write-ahead log in n0.wal
raft_kv client 7001,7002,7003 put a 1 get a cas a 1 2 get a   # each retried for 15 s (--deadline-ms)
```

Why Raft and not Multi-Paxos: Raft's single strong leader and its log-matching rules make the safety invariants
easy to state and check in a simulation (one leader per term; a committed index never changes; a new leader holds
every committed entry), and it is what widely used implementations build on (etcd/raft, tikv/raft-rs).

Run it from this directory: `charmi run` runs the simulation; `charmi build -o raft_kv` builds the binary for the
real cluster.  Read `src/main.charmi` first, then
`raft.node` (the core, with no I/O) and `raft.sim` (how the same core is driven and checked).

| Module | What it is |
|---|---|
| `raft.msg` | The RPCs as `std.wire` packets: one `Protocol` value, a dispatch enum, every bound checked on decode. |
| `raft.node` | The Raft core: `step(bytes)`, `tick()`, and a linear `Ready` that must be made durable and handed back (`advance`) before the outbox is sent, or given up (`abandon`) when the disk failed. |
| `raft.kv` | The state machine and the client sessions `(client, seq)` that make a retried command apply once. |
| `raft.wal` | The write-ahead log: CRC-32-framed `std.wire` records through a `Disk` interface (a file with `fsync`, or the simulation's disk); recovery stops at a torn tail. |
| `raft.sim` | The simulation: a seeded clock, network (delay, reorder, duplicate, drop, partition), disks that lose unsynced data and tear records, crashes and restarts, retrying clients, and the safety checks. |
| `raft.lin` | A linearizability checker (Wing and Gong's search, per key) for the clients' history. |
| `raft.tcp` | Real processes: one `Poller` per node, framed messages, cached peer connections with send deadlines, a client with per-request deadlines, redirects and jittered backoff, and SIGINT / SIGTERM shutdown. |

Tests: `charmi test` here runs the codec, WAL and checker tests and the simulation over 20 seeds, plus a run with a
planted bug (a leader that commits without a quorum), which the simulation must catch.
`tests/unit/test_raft_kv_example.py` runs three real processes, kills the leader, restarts it from its log and
stops the cluster with SIGTERM.

What it shows about Charmi: `linear` types that the compiler makes you release or hand back (`Node`, `Ready`,
`World`), `std.wire` packets with every bound checked on decode, a `Disk` interface with a file and an in-memory
implementation, and `std.cli` subcommands.

Not implemented: InstallSnapshot and log-file compaction (the in-memory log is compacted only past what every node
holds), membership changes, ReadIndex reads (every read goes through the log), and pipelining and batching of client
requests.
