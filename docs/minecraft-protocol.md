# The Minecraft protocol, as examples/minecraft speaks it

Minecraft Java Edition **1.21.1**, protocol version **767** (the same number as
1.21), data version **3955**.  Version-specific numbers live in two files
only, so a version bump touches just them and this page:

* `examples/minecraft/src/mc/proto/ids.charmi` -- every packet ID;
* `examples/minecraft/src/mc/version.charmi` -- everything else (the release
  name, the protocol and data versions, the NBT depth limit; from 6.1b block
  states, items, entity types and registry names).

Sources: minecraft.wiki's protocol page for 1.21.1,
<https://minecraft.wiki/w/Java_Edition_protocol?oldid=2789623> (the revision
the wiki's "Protocol version numbers" table links for PVN 767), and the
vendored extract of PrismarineJS minecraft-data (`tests/minecraft/data/`,
commit `bd8b5c6048e5af9694374b83f25f5b4aade619cc`).
`tests/minecraft/test_data.py` checks the tables below and `ids.charmi`
against the extract.  Decisions: docs/decisions.md D-401 .. D-408.

## Wire types

| Type (mc.proto.types) | Encoding | Bounds |
| --- | --- | --- |
| `VarInt` | `i32`, 7 bits per byte, low groups first, high bit = more | 1..5 bytes, else `VarIntTooLong` |
| `VarLong` | `i64`, as VarInt | 1..10 bytes |
| `bool` | one byte | 0 or 1, else `OutOfRange` |
| `u8 i8 u16 i16 i32 i64 u64 f32 f64` | big endian (IEEE 754 floats) | -- |
| `Uuid` | 16 bytes, most significant first | -- |
| `Angle` | one byte, 1/256 turn | -- |
| `Position` | `u64`: x (26 bits) << 38, z (26) << 12, y (12), two's complement | x, z in `Range(i32, -2^25, 2^25)`, y in `Range(i32, -2048, 2048)` |
| `BoundedStr(N)` | VarInt byte length, UTF-8 | at most `3 N` bytes and N scalar values (vanilla counts UTF-16 units), else `StringTooLong`; bad UTF-8 is `InvalidUtf8` |
| `Identifier` | as `BoundedStr(32767)` | `namespace:path`, `[a-z0-9._-]` and `/` in the path |
| `Prefixed(T, N)` | VarInt count, then the elements | at most N, else `TooLarge`; decoded only for `u8` (a view) |
| `?T` | `bool`, then `T` when true | -- |
| `NbtBytes` | network NBT (nameless root), mc.nbt | depth at most 512 |
| frame | VarInt length, then the packet (VarInt ID, fields) | 2,048 bytes in handshake / status / login, then 2,097,151 |
| compressed frame | VarInt length, VarInt data length (0: uncompressed), zlib data | data length 1 .. threshold - 1 is `OutOfRange`; at most 8,388,608; must inflate to exactly that (`LimitExceeded` past it) |

Leftover bytes after a packet's fields are `TrailingBytes`.  After
Encryption Response every byte both ways is AES-128-CFB8 with key = IV = the
shared secret.

## Packets

The `minecraft-data` column is the packet's name in the extract's packet
table of that state and direction, and its fields in order.

| State | Direction | ID | minecraft-data | Packet (Charmi) | Fields | Fields (minecraft-data) |
| --- | --- | --- | --- | --- | --- | --- |
| handshaking | toServer | 0x00 | set_protocol | `handshake.Intention` | `protocol: VarInt`, `host: BoundedStr(255)`, `port: u16`, `next: VarInt` (1 status, 2 login, 3 transfer) | protocolVersion, serverHost, serverPort, nextState |
| handshaking | toServer | 0xFE | legacy_server_list_ping | (first byte `0xFE`, closed without a reply) | -- | payload |
| status | toServer | 0x00 | ping_start | `status.StatusRequest` | (none) | |
| status | toServer | 0x01 | ping | `status.PingRequest` | `payload: i64` | time |
| status | toClient | 0x00 | server_info | `status.StatusResponse` | `json: BoundedStr(32767)` | response |
| status | toClient | 0x01 | ping | `status.PongResponse` | `payload: i64` (echoed) | time |
| login | toServer | 0x00 | login_start | `login.LoginStart` | `name: BoundedStr(16)` (1..16 of `[A-Za-z0-9_]`), `uuid: Uuid` (ignored) | username, playerUUID |
| login | toServer | 0x01 | encryption_begin | `login.EncryptionResponse` | `secret: Prefixed(u8, 256)`, `token: Prefixed(u8, 256)` (RSA-encrypted) | sharedSecret, verifyToken |
| login | toServer | 0x02 | login_plugin_response | (skipped by length) | -- | messageId, data |
| login | toServer | 0x03 | login_acknowledged | `login.LoginAcknowledged` | (none) | |
| login | toServer | 0x04 | cookie_response | (skipped by length) | -- | key, value |
| login | toClient | 0x00 | disconnect | `login.LoginDisconnect` | `reason: BoundedStr(262144)` (a JSON text component) | reason |
| login | toClient | 0x01 | encryption_begin | `login.EncryptionRequest` | `server_id: BoundedStr(20)` (empty), `public_key: Prefixed(u8, 1024)` (DER SubjectPublicKeyInfo, RSA-1024), `token: Prefixed(u8, 16)` (4 random bytes), `authenticate: bool` (true) | serverId, publicKey, verifyToken, shouldAuthenticate |
| login | toClient | 0x02 | success | `login.LoginSuccess` | `uuid: Uuid`, `name: BoundedStr(16)`, `properties: Prefixed(Property, 16)` (`name: BoundedStr(64)`, `value: BoundedStr(32767)`, `signature: ?BoundedStr(1024)`), `strict_error_handling: bool` (true; 1.20.5 - 1.21.1 only) | uuid, username, properties, strictErrorHandling |
| login | toClient | 0x03 | compress | `login.SetCompression` | `threshold: VarInt` | threshold |
| configuration | toClient | 0x02 | disconnect | `configuration.ConfigDisconnect` | `reason: NbtBytes` (a text component: a nameless string tag) | reason |

## The flows

* **Status**: Handshake (next 1), Status Request, Status Response (JSON:
  `version {name, protocol}`, `players {max, online, sample}` (at most 12
  `{name, id}`), `description {text}`, `enforcesSecureChat: false`), Ping
  Request, Pong Response; the server then closes.
* **Login, offline** (default): Handshake (next 2), Login Start; the UUID is
  version 3 of `md5("OfflinePlayer:" + name)`; Set Compression (unless
  `--compression-threshold -1`), Login Success (no properties), Login
  Acknowledged; the configuration state is 6.1b, so the server disconnects
  with "configuration: 6.1b".
* **Login, online** (`--online`): after Login Start, Encryption Request;
  Encryption Response (secret and token decrypted with the server's key; a
  secret that is not 16 bytes is "Invalid shared secret"; encryption is
  enabled before a wrong token is answered, "Invalid verify token"); the
  server hash is the SHA-1 of `"" + secret + DER` as a signed hex number;
  the session server's `hasJoined` (through `curl`) gives the UUID, name and
  signed properties, else "Failed to verify username!"; then as offline.
* Next state 3 (transfer) enters login and is answered "Transfers are not
  accepted"; another protocol number "Outdated client! Please use 1.21.1" /
  "Outdated server! I'm still on 1.21.1"; any other next state closes.
