# Vendored protocol data (Minecraft Java Edition 1.21.1, protocol 767)

* `protocol-1.21.1.json` -- a trimmed extract of
  [PrismarineJS/minecraft-data](https://github.com/PrismarineJS/minecraft-data)
  `data/pc/1.21.1/protocol.json` at commit
  `bd8b5c6048e5af9694374b83f25f5b4aade619cc` (MIT licence, as the
  repository's README.md states; the repository has no LICENSE file): the `handshaking`, `status` and `login` states whole, the
  configuration state's clientbound packet table and its `disconnect`, and
  the primitive types they name.  Made by keeping those keys of the original
  file; nothing else was changed.
* `version-1.21.1.json` -- `data/pc/1.21.1/version.json` from the same
  commit.
* `blockstates-1.21.1.json` -- `data/pc/1.21.1/blocks.json` from the same
  commit, each block trimmed to `id`, `name`, `minStateId`, `maxStateId`,
  `defaultState` and `states` (one block to a line).  The source of
  `examples/minecraft/src/mc/blocks.charmi`, which
  `examples/minecraft/scripts/gen_data.py` writes (decisions D-2910).

The packet descriptions were also checked against minecraft.wiki's protocol
page for 1.21.1: <https://minecraft.wiki/w/Java_Edition_protocol?oldid=2789623>
(the revision the wiki's "Protocol version numbers" table links for 1.21 and
1.21.1, PVN 767).

`tests/minecraft/test_data.py` checks `examples/minecraft/src/mc/proto/ids.charmi`,
`examples/minecraft/src/mc/version.charmi` and `docs/minecraft-protocol.md`
against these files; `tests/minecraft/mcclient.py` reads its packet IDs from
here, not from the Charmi code.
