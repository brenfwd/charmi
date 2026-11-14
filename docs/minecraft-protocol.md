# The Minecraft protocol, as examples/minecraft speaks it

Minecraft Java Edition **1.21.1**, protocol version **767** (the same number as
1.21), data version **3955**.  Version-specific numbers live in two files
only, so a version bump touches just them and this page:

* `examples/minecraft/src/mc/proto/ids.charmi` -- every packet ID;
* `examples/minecraft/src/mc/version.charmi` -- everything else: the release
  name, the protocol and data versions, the NBT depth limit, the block states,
  items, item-to-block table and entity types this server uses, the known pack
  and the registries (a `const` table in
  `examples/minecraft/src/mc/registries.charmi`, generated from the extract
  by `examples/minecraft/scripts/gen_data.py`; the same script writes
  `examples/minecraft/src/mc/blocks.charmi`, every block state by name and
  properties, which the Anvil reader and writer use).

Sources: minecraft.wiki's protocol page for 1.21.1,
<https://minecraft.wiki/w/Java_Edition_protocol?oldid=2789623> (the revision
the wiki's "Protocol version numbers" table links for PVN 767), and the
vendored extract of PrismarineJS minecraft-data (`tests/minecraft/data/`,
commit `bd8b5c6048e5af9694374b83f25f5b4aade619cc`).
`tests/minecraft/test_data.py` checks the tables below, `ids.charmi`,
`version.charmi` and `registries.charmi` against the extract.  Decisions:
docs/decisions.md D-401 .. D-410 (6.1a), D-411 .. D-418 (6.1b).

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
| `Fixed(N)` | exactly N bytes, unprefixed (a view) | another length does not encode (`OutOfRange`) |
| `Slot` | VarInt count; if > 0 the item ID (VarInt) and the numbers of added and removed components (VarInt 0, 0) | components refused when decoding (`OutOfRange`) |
| frame | VarInt length, then the packet (VarInt ID, fields) | 2,048 bytes in handshake / status / login, then 2,097,151 |
| compressed frame | VarInt length, VarInt data length (0: uncompressed), zlib data | data length 1 .. threshold - 1 is `OutOfRange`; at most 8,388,608; must inflate to exactly that (`LimitExceeded` past it) |

Leftover bytes after a packet's fields are `TrailingBytes`.  After
Encryption Response every byte both ways is AES-128-CFB8 with key = IV = the
shared secret.

## Packets

The `minecraft-data` column is the packet's name in the extract's packet
table of that state and direction, and its fields in order.  Every other
serverbound play packet is skipped by its length (`PlayRead.SKIP`, 47 IDs,
each a constant of `ids.charmi`): Player Session (0x07), Set Creative Mode
Slot (0x32, item components are not decoded), Chunk Batch Received (0x08),
the movement-free On Ground (0x1D), Swing Arm, Use Item, Player Command, the
container, recipe, book, sign, command-block, structure and boat packets, and
the rest of the table.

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
| configuration | toServer | 0x00 | settings | `configuration.ClientInformation` | `locale: BoundedStr(16)`, `view_distance: i8`, `chat_mode: VarInt`, `chat_colors: bool`, `skin_parts: u8`, `main_hand: VarInt`, `text_filtering: bool`, `server_listing: bool` | locale, viewDistance, chatFlags, chatColors, skinParts, mainHand, enableTextFiltering, enableServerListing |
| configuration | toServer | 0x01 | cookie_response | (skipped by length) | -- | key, value |
| configuration | toServer | 0x02 | custom_payload | `configuration.PluginMessage` | `channel: Identifier`, `data: Rest(32767)` | channel, data |
| configuration | toServer | 0x03 | finish_configuration | `configuration.FinishAck` | (none) |  |
| configuration | toServer | 0x04 | keep_alive | `configuration.ConfigKeepAlive` | `id: i64` | keepAliveId |
| configuration | toServer | 0x05 | pong | `configuration.ConfigPong` | `id: i32` | id |
| configuration | toServer | 0x06 | resource_pack_receive | (skipped by length) | -- | uuid, result |
| configuration | toServer | 0x07 | select_known_packs | `configuration.KnownPacksIn` | `packs: Rest(65536)` | packs |
| configuration | toClient | 0x02 | disconnect | `configuration.ConfigDisconnect` | `reason: NbtBytes` (a text component: a nameless string tag) | reason |
| configuration | toClient | 0x03 | finish_configuration | `configuration.FinishConfiguration` | (none) |  |
| configuration | toClient | 0x07 | registry_data | `configuration.RegistryData` | `registry: Identifier`, `entries: Prefixed(RegistryEntry, 4096)` | id, entries |
| configuration | toClient | 0x0C | feature_flags | `configuration.FeatureFlags` | `features: Prefixed(Identifier, 64)` | features |
| configuration | toClient | 0x0E | select_known_packs | `configuration.KnownPacksOut` | `packs: Prefixed(KnownPack, 64)` | packs |
| play | toServer | 0x00 | teleport_confirm | `play.ConfirmTeleport` | `id: VarInt` | teleportId |
| play | toServer | 0x04 | chat_command | `play.ChatCommand` | `command: BoundedStr(256)` | command |
| play | toServer | 0x06 | chat_message | `play.ChatMessage` | `message: BoundedStr(256)`, `timestamp: i64`, `salt: i64`, `signature: ?Fixed(256)`, `offset: VarInt`, `acknowledged: Fixed(3)` | message, timestamp, salt, signature, offset, acknowledged |
| play | toServer | 0x0A | settings | `play.PlayClientInformation` | `locale: BoundedStr(16)`, `view_distance: i8`, `chat_mode: VarInt`, `chat_colors: bool`, `skin_parts: u8`, `main_hand: VarInt`, `text_filtering: bool`, `server_listing: bool` | locale, viewDistance, chatFlags, chatColors, skinParts, mainHand, enableTextFiltering, enableServerListing |
| play | toServer | 0x18 | keep_alive | `play.KeepAliveIn` | `id: i64` | keepAliveId |
| play | toServer | 0x1A | position | `play.SetPosition` | `x: f64`, `y: f64`, `z: f64`, `on_ground: bool` | x, y, z, onGround |
| play | toServer | 0x1B | position_look | `play.SetPositionRotation` | `x: f64`, `y: f64`, `z: f64`, `yaw: f32`, `pitch: f32`, `on_ground: bool` | x, y, z, yaw, pitch, onGround |
| play | toServer | 0x1C | look | `play.SetRotation` | `yaw: f32`, `pitch: f32`, `on_ground: bool` | yaw, pitch, onGround |
| play | toServer | 0x24 | block_dig | `play.PlayerAction` | `status: VarInt`, `location: Position`, `face: i8`, `sequence: VarInt` | status, location, face, sequence |
| play | toServer | 0x2F | held_item_slot | `play.SetHeldItem` | `slot: i16` | slotId |
| play | toServer | 0x38 | block_place | `play.UseItemOn` | `hand: VarInt`, `location: Position`, `face: VarInt`, `cursor_x: f32`, `cursor_y: f32`, `cursor_z: f32`, `inside: bool`, `sequence: VarInt` | hand, location, direction, cursorX, cursorY, cursorZ, insideBlock, sequence |
| play | toClient | 0x01 | spawn_entity | `play.SpawnEntity` | `id: VarInt`, `uuid: Uuid`, `kind: VarInt`, `x: f64`, `y: f64`, `z: f64`, `pitch: Angle`, `yaw: Angle`, `head_yaw: Angle`, `data: VarInt`, `vx: i16`, `vy: i16`, `vz: i16` | entityId, objectUUID, type, x, y, z, pitch, yaw, headPitch, objectData, velocity |
| play | toClient | 0x05 | acknowledge_player_digging | `play.AckBlockChange` | `sequence: VarInt` | sequenceId |
| play | toClient | 0x09 | block_change | `play.BlockUpdate` | `location: Position`, `state: VarInt` | location, type |
| play | toClient | 0x0C | chunk_batch_finished | `play.ChunkBatchFinished` | `size: VarInt` | batchSize |
| play | toClient | 0x0D | chunk_batch_start | `play.ChunkBatchStart` | (none) |  |
| play | toClient | 0x13 | window_items | `play.SetContainerContent` | `window: u8`, `state: VarInt`, `slots: Prefixed(Slot, 64)`, `carried: Slot` | windowId, stateId, items, carriedItem |
| play | toClient | 0x1D | kick_disconnect | `play.PlayDisconnect` | `reason: NbtBytes` | reason |
| play | toClient | 0x21 | unload_chunk | `play.UnloadChunk` | `z: i32`, `x: i32` | chunkZ, chunkX |
| play | toClient | 0x22 | game_state_change | `play.GameEvent` | `event: u8`, `value: f32` | reason, gameMode |
| play | toClient | 0x26 | keep_alive | `play.KeepAliveOut` | `id: i64` | keepAliveId |
| play | toClient | 0x27 | map_chunk | `play.ChunkData` | `x: i32`, `z: i32`, `heightmaps: NbtBytes`, `data: Prefixed(u8, 2097151)`, `block_entities: Prefixed(NoBlockEntity, 0)`, `sky_mask: Prefixed(i64, 1)`, `block_mask: Prefixed(i64, 1)`, `empty_sky_mask: Prefixed(i64, 1)`, `empty_block_mask: Prefixed(i64, 1)`, `sky_light: Prefixed(LightArray, 26)`, `block_light: Prefixed(LightArray, 26)` | x, z, heightmaps, chunkData, blockEntities, skyLightMask, blockLightMask, emptySkyLightMask, emptyBlockLightMask, skyLight, blockLight |
| play | toClient | 0x2B | login | `play.LoginPlay` | `entity_id: i32`, `hardcore: bool`, `worlds: Prefixed(Identifier, 16)`, `max_players: VarInt`, `view_distance: VarInt`, `simulation_distance: VarInt`, `reduced_debug_info: bool`, `respawn_screen: bool`, `limited_crafting: bool`, `dimension_type: VarInt`, `dimension_name: Identifier`, `hashed_seed: i64`, `game_mode: u8`, `previous_game_mode: i8`, `debug: bool`, `flat: bool`, `death: ?DeathLocation`, `portal_cooldown: VarInt`, `enforces_secure_chat: bool` | entityId, isHardcore, worldNames, maxPlayers, viewDistance, simulationDistance, reducedDebugInfo, enableRespawnScreen, doLimitedCrafting, worldState, enforcesSecureChat |
| play | toClient | 0x2E | rel_entity_move | `play.EntityPosition` | `id: VarInt`, `dx: i16`, `dy: i16`, `dz: i16`, `on_ground: bool` | entityId, dX, dY, dZ, onGround |
| play | toClient | 0x2F | entity_move_look | `play.EntityPositionRotation` | `id: VarInt`, `dx: i16`, `dy: i16`, `dz: i16`, `yaw: Angle`, `pitch: Angle`, `on_ground: bool` | entityId, dX, dY, dZ, yaw, pitch, onGround |
| play | toClient | 0x3D | player_remove | `play.PlayerInfoRemove` | `players: Prefixed(Uuid, 1024)` | players |
| play | toClient | 0x3E | player_info | `play.PlayerInfoUpdate` | `actions: u8`, `players: Prefixed(PlayerEntry, 1024)` | action, data |
| play | toClient | 0x40 | position | `play.SyncPosition` | `x: f64`, `y: f64`, `z: f64`, `yaw: f32`, `pitch: f32`, `flags: u8`, `teleport_id: VarInt` | x, y, z, yaw, pitch, flags, teleportId |
| play | toClient | 0x42 | entity_destroy | `play.RemoveEntities` | `entities: Prefixed(VarInt, 1024)` | entityIds |
| play | toClient | 0x48 | entity_head_rotation | `play.HeadRotation` | `id: VarInt`, `yaw: Angle` | entityId, headYaw |
| play | toClient | 0x54 | update_view_position | `play.SetCenterChunk` | `x: VarInt`, `z: VarInt` | chunkX, chunkZ |
| play | toClient | 0x56 | spawn_position | `play.SpawnPosition` | `location: Position`, `angle: f32` | location, angle |
| play | toClient | 0x6C | system_chat | `play.SystemChat` | `content: NbtBytes`, `overlay: bool` | content, isActionBar |
| play | toClient | 0x70 | entity_teleport | `play.TeleportEntity` | `id: VarInt`, `x: f64`, `y: f64`, `z: f64`, `yaw: Angle`, `pitch: Angle`, `on_ground: bool` | entityId, x, y, z, yaw, pitch, onGround |

## The flows

* **Status**: Handshake (next 1), Status Request, Status Response (JSON:
  `version {name, protocol}`, `players {max, online, sample}` (at most 12
  `{name, id}`), `description {text}`, `enforcesSecureChat: false`), Ping
  Request, Pong Response; the server then closes.
* **Login, offline** (default): Handshake (next 2), Login Start; the UUID is
  version 3 of `md5("OfflinePlayer:" + name)`; Set Compression (unless
  `--compression-threshold -1`), Login Success (no properties), Login
  Acknowledged, then configuration.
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
* **Configuration** (6.1b): the server sends Feature Flags
  (`[minecraft:vanilla]`) and Known Packs (`minecraft:core` `1.21.1`); the
  client sends Client Information (its view distance, clamped into 2..32),
  the `minecraft:brand` plugin message and its Known Packs, which must list
  `minecraft:core` (any version), else "The client does not know the
  minecraft:core data pack".  Then one Registry Data per registry, in this
  order, every entry without data (an entry's index is its network ID: biome
  `minecraft:plains` is 39, dimension type `minecraft:overworld` 0):

  | Registry | Entries |
  | --- | --- |
  | `minecraft:worldgen/biome` | 64 |
  | `minecraft:chat_type` | 7 |
  | `minecraft:trim_pattern` | 18 |
  | `minecraft:trim_material` | 10 |
  | `minecraft:wolf_variant` | 9 |
  | `minecraft:painting_variant` | 50 |
  | `minecraft:dimension_type` | 4 |
  | `minecraft:damage_type` | 47 |
  | `minecraft:banner_pattern` | 43 |
  | `minecraft:enchantment` | 42 |
  | `minecraft:jukebox_song` | 19 |

  No Update Tags.  Finish Configuration, the client's acknowledgement, play.
* **Join** (play): Login (play) -- creative, flat, `minecraft:overworld`,
  dimension type 0, the view distance (the smaller of the client's and
  `--view-distance`, default 8), hashed seed 0, `enforcesSecureChat` false --
  Game Event 13, Set Center Chunk, the first chunk batch, Set Default Spawn
  Position (8, -60, 8), Synchronize Player Position (8.5, -60, 8.5, teleport
  ID 1).  After Confirm Teleportation: Player Info Update (the tab list) and
  Set Container Content (46 slots; the hotbar 36..44 holds stone, grass block,
  dirt, cobblestone, oak planks, sand, oak log, glass and bricks, 64 each).  A
  second login of the same player kicks the first ("You logged in from another
  location").
* **Chunks**: Chunk Data and Update Light per chunk, at most 16 a tick per
  player, nearest first, each tick's inside Chunk Batch Start / Finished.  The
  flat world: bedrock at y -64, dirt -63..-62, grass block (`snowy=false`,
  state 9) -61, biome plains.  The packet: x, z (`i32`); the heightmaps as
  network NBT, a compound with `MOTION_BLOCKING` (256 values of 9 bits, 7 to a
  long, 37 longs; the top non-air block + 1 above -64); the data (VarInt
  length) of 24 sections, each a block count (`i16`, non-air), the block
  states' paletted container -- bits per entry (`u8`), then 0 bits: the value
  and a data length 0; 4..8 bits: a palette (VarInt count, VarInt states);
  15 bits (direct, 26,684 states): no palette -- then the data (VarInt count of
  longs, `64 / bits` entries to a long, low bits first, none spanning longs)
  -- and the biomes' (single-valued: 0 bits, 39, 0); no block entities; the
  sky-light mask `[0x3FFFFFF]` (26 light sections: one below and one above the
  world), an empty block-light mask, an empty empty-sky mask, the
  empty-block-light mask `[0x3FFFFFF]`; 26 sky-light arrays of 2048 bytes of
  `0xFF`; no block-light arrays.  Crossing a chunk border: Set Center Chunk,
  Unload Chunk (z then x) for what left the view, then the new chunks.
* **Play**: Keep Alive every 10 s (`--keepalive-ms`) with a random ID, a kick
  "Timed out" after three intervals without the echo.  A NaN or infinite
  move kicks; a move of more than 100 blocks is sent back with Synchronize
  Player Position.  Chat Message (at most 256 characters) becomes System Chat
  Message `<name> text` for everyone; a Chat Command is answered "Unknown
  command".  Player Action status 0 digs at once (creative); Use Item On
  places the held hotbar block on the clicked face; both within 6 blocks and
  inside the world, broadcast as Block Update and acknowledged with the
  sequence.  Set Held Item takes slots 0..8 and ignores the rest.
* **Players**: entity IDs count up from 1 (type 128).  A player entering
  another's view gets Player Info Update first, then Spawn Entity; moves go as
  Update Entity Position (1/4096 block), with Rotation when it turned, as
  Teleport Entity past 8 blocks, and Set Head Rotation; leaving the view
  Remove Entities, leaving the server also Player Info Remove.

## The world files (slice 6.1c)

Not the protocol, but version-specific in the same way (decisions D-420): `--world DIR` holds
`DIR/region/r.<cx >> 5>.<cz >> 5>.mca`, vanilla's Anvil format.

* An 8 KiB header: 1,024 big-endian locations (3-byte offset in 4 KiB sectors, 1-byte sector count; 0 for an
  absent chunk) and 1,024 timestamps (seconds since the epoch), slot `(z & 31) * 32 + (x & 31)`.
* A chunk: a 4-byte length (of what follows), compression type 2 (zlib), the zlib stream of its file-form NBT,
  padded to whole sectors; at most 255 sectors (no external `.mcc` files).
* The NBT (a named root, name empty): `DataVersion` 3955 (mc.version), `xPos`, `zPos`, `yPos` -4, `Status`
  `minecraft:full`, `LastUpdate` 0, `sections` (24 compounds: `Y` -4..19; `block_states` with `palette`, a list of
  `{Name: "minecraft:..", Properties: {..}}`, and, for more than one entry, `data`, a long array of max(4, bits)
  per entry, `64 / bits` entries a long, none spanning two; `biomes` with `palette` `["minecraft:plains"]`) and
  `Heightmaps` (`MOTION_BLOCKING`, the 37 longs of 9 bits Chunk Data sends).  No `level.dat`.
* The names and properties of the 11 states (mc.version `BLOCKS[i].ident`, `BLOCK_PROPS`): `grass_block` has
  `snowy=false`, `oak_log` has `axis=y`, the others none.
