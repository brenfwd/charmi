"""An independent Minecraft 1.21.1 (protocol 767) test client.

Python standard library only, written from docs/minecraft-protocol.md and the
vendored minecraft-data extract (tests/minecraft/data), never from the Charmi
code: the packet IDs come from the extract's packet tables.

* VarInt / VarLong, strings, UUIDs, framing, the compression threshold (zlib).
* AES-128-CFB8 in pure Python (FIPS-197's block cipher; checked against NIST
  SP 800-38A F.3.7 / F.3.8 by `self_test`).  It is slow -- about 20-50 KB/s --
  so only the login tests encrypt.
* RSA PKCS#1 v1.5 encryption with `pow()`, after a minimal parser of the
  server's SubjectPublicKeyInfo DER.
* The server hash (SHA-1 read as a signed number, hex).
* Configuration and play (6.1b): `Player` joins (Client Information, the
  brand, Known Packs, every Registry Data, Finish Configuration), then reads
  play packets by name; `parse_chunk` checks a Chunk Data and Update Light
  packet (24 sections, their paletted containers, the heightmap NBT, the
  light arrays) and decodes its block states.
"""

import hashlib
import json
import os
import socket
import struct
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
PROTOCOL = 767


def _packet_ids():
    """{(state, direction, name): id} from the vendored protocol.json."""
    with open(os.path.join(HERE, "data", "protocol-1.21.1.json"), encoding="utf-8") as f:
        data = json.load(f)
    ids = {}
    for state in ("handshaking", "status", "login", "configuration", "play"):
        for direction in ("toServer", "toClient"):
            part = data.get(state, {}).get(direction)
            if part is None:
                continue
            mapper = part["types"]["packet"][1][0]["type"][1]["mappings"]
            for hexid, name in mapper.items():
                ids[(state, direction, name)] = int(hexid, 16)
    return ids


IDS = _packet_ids()


def pid(state, direction, name):
    return IDS[(state, direction, name)]


NAMES = {(state, direction, i): name for (state, direction, name), i in IDS.items()}


def name_of(state, direction, packet_id):
    return NAMES.get((state, direction, packet_id), f"?{packet_id:#x}")


# -- primitives -----------------------------------------------------------------


def varint(v):
    v &= 0xFFFFFFFF
    out = bytearray()
    while True:
        b = v & 0x7F
        v >>= 7
        if v:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def read_varint(buf, pos=0):
    """(value, new position) of the VarInt at `pos`; ValueError if malformed."""
    value = 0
    for i in range(5):
        if pos >= len(buf):
            raise ValueError("truncated varint")
        b = buf[pos]
        pos += 1
        value |= (b & 0x7F) << (7 * i)
        if not b & 0x80:
            if value >= 1 << 31:
                value -= 1 << 32
            return value, pos
    raise ValueError("varint too long")


def string(s):
    b = s.encode("utf-8") if isinstance(s, str) else s
    return varint(len(b)) + b


def read_string(buf, pos):
    n, pos = read_varint(buf, pos)
    return buf[pos:pos + n].decode("utf-8"), pos + n


def read_bytes(buf, pos):
    n, pos = read_varint(buf, pos)
    return buf[pos:pos + n], pos + n


def offline_uuid(name):
    d = bytearray(hashlib.md5(b"OfflinePlayer:" + name.encode()).digest())
    d[6] = (d[6] & 0x0F) | 0x30
    d[8] = (d[8] & 0x3F) | 0x80
    return bytes(d)


def server_hash(server_id, secret, der):
    d = hashlib.sha1(server_id + secret + der).digest()
    n = int.from_bytes(d, "big", signed=True)
    return "-" + format(-n, "x") if n < 0 else format(n, "x")


# -- AES-128 and CFB8 (FIPS-197) -------------------------------------------------


def _xtime(a):
    a <<= 1
    return (a ^ 0x1B) & 0xFF if a & 0x100 else a


def _make_sbox():
    sbox = [0] * 256
    p = q = 1
    while True:
        # p * 3; q / 3 in GF(2^8)
        p = p ^ _xtime(p)
        q ^= q << 1
        q ^= q << 2
        q ^= q << 4
        q &= 0xFF
        if q & 0x80:
            q ^= 0x09
        x = q ^ ((q << 1) | (q >> 7)) ^ ((q << 2) | (q >> 6)) ^ ((q << 3) | (q >> 5)) ^ ((q << 4) | (q >> 4))
        sbox[p] = (x ^ 0x63) & 0xFF
        if p == 1:
            break
    sbox[0] = 0x63
    return sbox


SBOX = _make_sbox()


def _expand_key(key):
    rcon = 1
    w = [list(key[i:i + 4]) for i in range(0, 16, 4)]
    for i in range(4, 44):
        t = list(w[i - 1])
        if i % 4 == 0:
            t = t[1:] + t[:1]
            t = [SBOX[b] for b in t]
            t[0] ^= rcon
            rcon = _xtime(rcon)
        w.append([w[i - 4][j] ^ t[j] for j in range(4)])
    return [sum(w[r * 4:r * 4 + 4], []) for r in range(11)]


def _encrypt_block(rk, block):
    s = [block[i] ^ rk[0][i] for i in range(16)]
    for rnd in range(1, 11):
        s = [SBOX[b] for b in s]
        # ShiftRows (state is column-major: s[c*4 + r])
        s = [s[((c + r) % 4) * 4 + r] for c in range(4) for r in range(4)]
        if rnd != 10:
            m = []
            for c in range(4):
                a = s[c * 4:c * 4 + 4]
                t = a[0] ^ a[1] ^ a[2] ^ a[3]
                m += [a[r] ^ t ^ _xtime(a[r] ^ a[(r + 1) % 4]) for r in range(4)]
            s = m
        s = [s[i] ^ rk[rnd][i] for i in range(16)]
    return s


class Cfb8:
    """AES-128-CFB8 with key = `key`, IV = `iv`; `encrypt` / `decrypt`."""

    def __init__(self, key, iv):
        self.rk = _expand_key(key)
        self.reg = bytearray(iv)

    def encrypt(self, data):
        out = bytearray()
        for b in data:
            c = _encrypt_block(self.rk, self.reg)[0] ^ b
            out.append(c)
            self.reg = self.reg[1:] + bytes([c])
        return bytes(out)

    def decrypt(self, data):
        out = bytearray()
        for c in data:
            out.append(_encrypt_block(self.rk, self.reg)[0] ^ c)
            self.reg = self.reg[1:] + bytes([c])
        return bytes(out)


def self_test():
    """NIST SP 800-38A F.3.7 (CFB8-AES128.Encrypt) and F.3.8 (Decrypt)."""
    key = bytes.fromhex("2b7e151628aed2a6abf7158809cf4f3c")
    iv = bytes.fromhex("000102030405060708090a0b0c0d0e0f")
    pt = bytes.fromhex("6bc1bee22e409f96e93d7e117393172aae2d")
    ct = bytes.fromhex("3b79424c9c0dd436bace9e0ed4586a4f32b9")
    assert Cfb8(key, iv).encrypt(pt) == ct, "F.3.7"
    assert Cfb8(key, iv).decrypt(ct) == pt, "F.3.8"
    assert _encrypt_block(_expand_key(bytes(range(16))), bytes.fromhex("00112233445566778899aabbccddeeff")) == list(
        bytes.fromhex("69c4e0d86a7b0430d8cdb78070b4c55a")), "FIPS-197 C.1"


# -- RSA (PKCS#1 v1.5) -----------------------------------------------------------


def _der(buf, pos):
    """(tag, content, next position) of the DER element at `pos`."""
    tag = buf[pos]
    n = buf[pos + 1]
    pos += 2
    if n & 0x80:
        k = n & 0x7F
        n = int.from_bytes(buf[pos:pos + k], "big")
        pos += k
    return tag, buf[pos:pos + n], pos + n


def parse_spki(der):
    """(n, e) of an RSA SubjectPublicKeyInfo."""
    tag, spki, _ = _der(der, 0)
    assert tag == 0x30
    tag, _algo, pos = _der(spki, 0)
    assert tag == 0x30
    tag, bits, _ = _der(spki, pos)
    assert tag == 0x03 and bits[0] == 0
    tag, rsakey, _ = _der(bits, 1)
    assert tag == 0x30
    tag, n, pos = _der(rsakey, 0)
    assert tag == 0x02
    tag, e, _ = _der(rsakey, pos)
    assert tag == 0x02
    return int.from_bytes(n, "big"), int.from_bytes(e, "big")


def rsa_encrypt(n, e, msg):
    k = (n.bit_length() + 7) // 8
    ps = b""
    while len(ps) < k - 3 - len(msg):
        ps += bytes(b for b in os.urandom(k) if b != 0)
    em = b"\x00\x02" + ps[:k - 3 - len(msg)] + b"\x00" + msg
    return pow(int.from_bytes(em, "big"), e, n).to_bytes(k, "big")


# -- a connection ----------------------------------------------------------------


class Disconnected(Exception):
    """The server closed the connection (`reason` is its Disconnect text)."""

    def __init__(self, reason=None):
        super().__init__(reason)
        self.reason = reason


class Client:
    def __init__(self, port, host="127.0.0.1", timeout=5.0):
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.threshold = None
        self.enc = None
        self.dec = None
        self.inbuf = b""

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass

    def raw(self, data):
        if self.enc is not None:
            data = self.enc.encrypt(data)
        self.sock.sendall(data)

    def send(self, packet_id, payload=b""):
        body = varint(packet_id) + payload
        if self.threshold is not None:
            if len(body) >= self.threshold:
                body = varint(len(body)) + zlib.compress(body)
            else:
                body = varint(0) + body
        self.raw(varint(len(body)) + body)

    def _fill(self):
        chunk = self.sock.recv(65536)
        if not chunk:
            raise Disconnected()
        if self.dec is not None:
            chunk = self.dec.decrypt(chunk)
        self.inbuf += chunk

    def recv(self):
        """(packet id, payload) of the next packet."""
        while True:
            try:
                n, pos = read_varint(self.inbuf)
            except ValueError:
                self._fill()
                continue
            if len(self.inbuf) - pos < n:
                self._fill()
                continue
            frame = self.inbuf[pos:pos + n]
            self.inbuf = self.inbuf[pos + n:]
            if self.threshold is not None:
                dl, p2 = read_varint(frame)
                frame = frame[p2:]
                if dl != 0:
                    frame = zlib.decompress(frame)
                    assert len(frame) == dl, "declared length"
            packet_id, p3 = read_varint(frame)
            return packet_id, frame[p3:]

    def closed(self):
        """True if the server closes the connection (EOF) within the timeout."""
        try:
            while True:
                if not self.sock.recv(4096):
                    return True
        except (ConnectionResetError, BrokenPipeError):
            return True
        except socket.timeout:
            return False

    def handshake(self, next_state, protocol=PROTOCOL, host="localhost", port=25565):
        payload = varint(protocol) + string(host) + struct.pack(">H", port) + varint(next_state)
        self.send(pid("handshaking", "toServer", "set_protocol"), payload)


def status(port):
    """The status JSON (dict) and the Pong's echo."""
    c = Client(port)
    try:
        c.handshake(1)
        c.send(pid("status", "toServer", "ping_start"))
        packet_id, payload = c.recv()
        assert packet_id == pid("status", "toClient", "server_info")
        text, _ = read_string(payload, 0)
        token = 0x0123456789ABCDEF
        c.send(pid("status", "toServer", "ping"), struct.pack(">q", token))
        packet_id, payload = c.recv()
        assert packet_id == pid("status", "toClient", "ping")
        return json.loads(text), struct.unpack(">q", payload)[0] == token
    finally:
        c.close()


class LoginResult:
    def __init__(self):
        self.uuid = None
        self.name = None
        self.properties = []
        self.strict = None
        self.compression = None
        self.encrypted = False
        self.config_disconnect = None
        self.first_config = None


def read_disconnect_json(payload):
    text, _ = read_string(payload, 0)
    return json.loads(text).get("text")


def read_nbt_string(payload):
    """The text of a nameless network NBT string tag (a text component)."""
    if payload[0] != 8:
        return None
    n = struct.unpack(">H", payload[1:3])[0]
    return payload[3:3 + n].decode("utf-8")


def login(port, name, secret=None, bad_token=False, ack=True, protocol=PROTOCOL, join=None):
    """Logs in as `name`; returns a LoginResult, raises Disconnected with the
    server's reason when it refuses.  Online mode: `secret` (default 16
    random bytes) is the shared secret, `bad_token` sends a wrong verify
    token, `join(server_hash)` runs before the Encryption Response (the
    client's call to the session server's `join`).  After the
    acknowledgement `first_config` is the name of the first configuration
    packet (Feature Flags)."""
    c = Client(port)
    try:
        return login_on(c, name, secret, bad_token, ack, protocol, join, keep=False)
    finally:
        c.close()


def login_on(c, name, secret=None, bad_token=False, ack=True, protocol=PROTOCOL, join=None, keep=True):
    """`login` on the client `c`; with `keep` it returns after Login
    Acknowledged without reading further (the caller configures)."""
    res = LoginResult()
    c.handshake(2, protocol=protocol)
    c.send(pid("login", "toServer", "login_start"), string(name) + offline_uuid(name))
    while True:
        try:
            packet_id, payload = c.recv()
        except Disconnected:
            raise Disconnected(None)
        if packet_id == pid("login", "toClient", "disconnect"):
            raise Disconnected(read_disconnect_json(payload))
        if packet_id == pid("login", "toClient", "encryption_begin"):
            server_id, pos = read_string(payload, 0)
            der, pos = read_bytes(payload, pos)
            token, pos = read_bytes(payload, pos)
            assert payload[pos] == 1, "should authenticate"
            n, e = parse_spki(der)
            key = secret if secret is not None else os.urandom(16)
            send_token = token if not bad_token else bytes(b ^ 1 for b in token)
            if join is not None:
                join(server_hash(server_id.encode(), key, der))
            c.send(pid("login", "toServer", "encryption_begin"),
                   string(rsa_encrypt(n, e, key)) + string(rsa_encrypt(n, e, send_token)))
            if len(key) == 16:
                c.enc = Cfb8(key, key)
                c.dec = Cfb8(key, key)
                res.encrypted = True
            continue
        if packet_id == pid("login", "toClient", "compress"):
            t, _ = read_varint(payload, 0)
            c.threshold = t
            res.compression = t
            continue
        if packet_id == pid("login", "toClient", "success"):
            res.uuid = payload[:16]
            res.name, pos = read_string(payload, 16)
            count, pos = read_varint(payload, pos)
            for _ in range(count):
                pn, pos = read_string(payload, pos)
                pv, pos = read_string(payload, pos)
                signed = payload[pos]
                pos += 1
                sig = None
                if signed:
                    sig, pos = read_string(payload, pos)
                res.properties.append((pn, pv, sig))
            res.strict = payload[pos] == 1
            assert pos + 1 == len(payload), "Login Success has trailing bytes"
            if not ack:
                return res
            c.send(pid("login", "toServer", "login_acknowledged"))
            if keep:
                return res
            try:
                packet_id, payload = c.recv()
            except Disconnected:
                return res
            if packet_id == pid("configuration", "toClient", "disconnect"):
                res.config_disconnect = read_nbt_string(payload)
            res.first_config = name_of("configuration", "toClient", packet_id)
            return res
        raise AssertionError(f"unexpected login packet {packet_id}")


# -- NBT (network form, enough for heightmaps and text components) ---------------


def read_nbt(buf, pos=0):
    """(value, position after) of a network NBT tag at `pos` (nameless root);
    compounds are dicts, lists and arrays Python lists, strings str."""
    tag = buf[pos]
    return _nbt_payload(buf, pos + 1, tag, 0)


def read_nbt_file(buf, pos=0):
    """(root name, value, position after) of a file-form NBT tag at `pos`
    (a named root, as in region files)."""
    tag = buf[pos]
    name, pos = _nbt_name(buf, pos + 1)
    value, pos = _nbt_payload(buf, pos, tag, 0)
    return name, value, pos


def _nbt_name(buf, pos):
    n = struct.unpack(">H", buf[pos:pos + 2])[0]
    return modified_utf8(bytes(buf[pos + 2:pos + 2 + n])), pos + 2 + n


def modified_utf8(b):
    """Java's modified UTF-8 (NBT strings), strictly: NUL is C0 80, a
    supplementary character a surrogate pair of two 3-byte sequences
    (CESU-8); a 4-byte UTF-8 sequence, a raw NUL or a lone surrogate is an
    error, as for Java's `DataInput.readUTF`."""
    for x in b:
        if x == 0 or x >= 0xF0:
            raise ValueError("not modified UTF-8: byte %#x" % x)
    s = b.replace(b"\xc0\x80", b"\x00").decode("utf-8", "surrogatepass")
    return s.encode("utf-16-be", "surrogatepass").decode("utf-16-be")


def _nbt_payload(buf, pos, tag, depth):
    if depth > 512:
        raise ValueError("NBT too deep")
    fixed = {1: ">b", 2: ">h", 3: ">i", 4: ">q", 5: ">f", 6: ">d"}
    if tag in fixed:
        f = fixed[tag]
        n = struct.calcsize(f)
        return struct.unpack(f, buf[pos:pos + n])[0], pos + n
    if tag == 7:
        n = struct.unpack(">i", buf[pos:pos + 4])[0]
        return list(buf[pos + 4:pos + 4 + n]), pos + 4 + n
    if tag == 8:
        return _nbt_name(buf, pos)
    if tag == 9:
        elem = buf[pos]
        n = struct.unpack(">i", buf[pos + 1:pos + 5])[0]
        pos += 5
        out = []
        for _ in range(max(n, 0)):
            v, pos = _nbt_payload(buf, pos, elem, depth + 1)
            out.append(v)
        return out, pos
    if tag == 10:
        out = {}
        while True:
            t = buf[pos]
            pos += 1
            if t == 0:
                return out, pos
            name, pos = _nbt_name(buf, pos)
            out[name], pos = _nbt_payload(buf, pos, t, depth + 1)
    if tag in (11, 12):
        size = 4 if tag == 11 else 8
        n = struct.unpack(">i", buf[pos:pos + 4])[0]
        pos += 4
        f = ">i" if tag == 11 else ">q"
        return [struct.unpack(f, buf[pos + i * size:pos + (i + 1) * size])[0] for i in range(n)], pos + n * size
    raise ValueError(f"NBT tag {tag}")


def text_of(payload_nbt):
    """The text of a text component: a string tag, or a compound's `text`."""
    v, pos = read_nbt(payload_nbt)
    if isinstance(v, dict):
        return v.get("text"), pos
    return v, pos


# -- chunks -------------------------------------------------------------------------

STATE_COUNT = 26684


def _container(buf, pos, entries, direct_bits):
    """(values, position) of a paletted container of `entries` values."""
    bits = buf[pos]
    pos += 1
    palette = None
    if bits == 0:
        v, pos = read_varint(buf, pos)
        n, pos = read_varint(buf, pos)
        assert n == 0, "single-valued container with data"
        return [v] * entries, pos, bits
    if bits <= 8 and direct_bits == 15:
        assert bits >= 4, f"indirect blocks below 4 bits: {bits}"
    if bits <= 8 and direct_bits != 15 or (direct_bits == 15 and bits <= 8):
        k, pos = read_varint(buf, pos)
        palette = []
        for _ in range(k):
            v, pos = read_varint(buf, pos)
            palette.append(v)
    else:
        assert bits == direct_bits, f"direct container of {bits} bits"
    n, pos = read_varint(buf, pos)
    per = 64 // bits
    assert n == (entries + per - 1) // per, f"data length {n} for {bits} bits"
    longs = struct.unpack(f">{n}Q", buf[pos:pos + 8 * n])
    pos += 8 * n
    mask = (1 << bits) - 1
    out = []
    for i in range(entries):
        v = (longs[i // per] >> ((i % per) * bits)) & mask
        if palette is not None:
            assert v < len(palette), "palette index out of range"
            v = palette[v]
        out.append(v)
    return out, pos, bits


class Chunk:
    def __init__(self):
        self.x = self.z = None
        self.sections = []      # 24 lists of 4096 states
        self.biomes = []        # 24 lists of 64 biome IDs
        self.counts = []
        self.bits = []
        self.heights = None     # 256 values
        self.sky = []

    def block(self, x, y, z):
        s = self.sections[(y + 64) // 16]
        return s[((y + 64) % 16) * 256 + (z & 15) * 16 + (x & 15)]


def parse_chunk(payload):
    """A Chunk Data and Update Light payload, checked: 24 sections with valid
    containers and block counts, the MOTION_BLOCKING heightmap (37 longs of 9
    bits), no block entities, light masks and arrays of 2048 bytes."""
    ch = Chunk()
    ch.x, ch.z = struct.unpack(">ii", payload[:8])
    hm, pos = read_nbt(payload, 8)
    longs = hm["MOTION_BLOCKING"]
    assert len(longs) == 37, f"{len(longs)} heightmap longs"
    ch.heights = []
    for i in range(256):
        word = longs[i // 7] & 0xFFFFFFFFFFFFFFFF
        ch.heights.append((word >> ((i % 7) * 9)) & 511)
    n, pos = read_varint(payload, pos)
    data = payload[pos:pos + n]
    pos += n
    p = 0
    for _ in range(24):
        count = struct.unpack(">h", data[p:p + 2])[0]
        p += 2
        states, p, bits = _container(data, p, 4096, 15)
        biomes, p, _ = _container(data, p, 64, 6)
        assert all(0 <= v < STATE_COUNT for v in states)
        assert count == sum(1 for v in states if v != 0), "block count"
        ch.sections.append(states)
        ch.biomes.append(biomes)
        ch.counts.append(count)
        ch.bits.append(bits)
    assert p == len(data), "section data has trailing bytes"
    nbe, pos = read_varint(payload, pos)
    assert nbe == 0, "block entities"
    masks = []
    for _ in range(4):
        k, pos = read_varint(payload, pos)
        masks.append(list(struct.unpack(f">{k}q", payload[pos:pos + 8 * k])))
        pos += 8 * k
    sky_n, pos = read_varint(payload, pos)
    for _ in range(sky_n):
        k, pos = read_varint(payload, pos)
        assert k == 2048, "light array length"
        ch.sky.append(payload[pos:pos + k])
        pos += k
    block_n, pos = read_varint(payload, pos)
    for _ in range(block_n):
        k, pos = read_varint(payload, pos)
        pos += k
    assert pos == len(payload), "chunk packet has trailing bytes"
    ch.masks = masks
    return ch


def spiral_count(view):
    return (2 * view + 1) ** 2


# -- a player ----------------------------------------------------------------------


def client_information(view=2, locale="en_us"):
    return (string(locale) + struct.pack(">b", view) + varint(0) + b"\x01" + bytes([0x7F]) + varint(1) + b"\x00"
            + b"\x01")


def known_packs(packs):
    out = varint(len(packs))
    for ns, i, v in packs:
        out += string(ns) + string(i) + string(v)
    return out


SYNC_PREFIX = b"~sync"  # the chat text of Player.sync()'s sentinel starts with it


class Player:
    """A client that logs in (offline unless `online` gives a `join`
    callback), configures and enters play.  `config` records the
    configuration packets by name, `registries` {id: [entries]};
    `recv_play()` gives (name, payload); `keep_alive` answers keep-alives
    while reading (on by default)."""

    def __init__(self, port, name, view=2, packs=(("minecraft", "core", "1.21.1"),), timeout=5.0, secret=None,
                 join=None):
        self.c = Client(port, timeout=timeout)
        self.name = name
        self.config = []
        self.registries = {}
        self.feature_flags = None
        self.known_packs = None
        self.keep_alive = True
        self.sync_token = b"\0"
        self.log = []
        self.res = login_on(self.c, name, secret=secret, join=join)
        self.uuid = self.res.uuid
        self.disconnect = None
        c = self.c
        cid = lambda n: pid("configuration", "toServer", n)  # noqa: E731
        c.send(cid("settings"), client_information(view))
        c.send(cid("custom_payload"), string("minecraft:brand") + string("vanilla"))
        while True:
            packet_id, payload = c.recv()
            n = name_of("configuration", "toClient", packet_id)
            self.config.append(n)
            if n == "disconnect":
                self.disconnect = read_nbt_string(payload)
                raise Disconnected(self.disconnect)
            if n == "feature_flags":
                k, pos = read_varint(payload, 0)
                flags = []
                for _ in range(k):
                    f, pos = read_string(payload, pos)
                    flags.append(f)
                assert pos == len(payload)
                self.feature_flags = flags
            elif n == "select_known_packs":
                k, pos = read_varint(payload, 0)
                got = []
                for _ in range(k):
                    a, pos = read_string(payload, pos)
                    b, pos = read_string(payload, pos)
                    v, pos = read_string(payload, pos)
                    got.append((a, b, v))
                assert pos == len(payload)
                self.known_packs = got
                c.send(cid("select_known_packs"), known_packs(list(packs)))
            elif n == "registry_data":
                rid, pos = read_string(payload, 0)
                k, pos = read_varint(payload, pos)
                entries = []
                for _ in range(k):
                    e, pos = read_string(payload, pos)
                    has = payload[pos]
                    pos += 1
                    assert has == 0, "registry entry with data"
                    entries.append(e)
                assert pos == len(payload)
                self.registries[rid] = entries
            elif n == "finish_configuration":
                assert payload == b""
                c.send(cid("finish_configuration"))
                break
            elif n == "keep_alive":
                c.send(cid("keep_alive"), payload)

    def send(self, name, payload=b""):
        self.c.send(pid("play", "toServer", name), payload)

    def recv_play(self):
        while True:
            packet_id, payload = self.c.recv()
            n = name_of("play", "toClient", packet_id)
            if n == "keep_alive" and self.keep_alive:
                self.send("keep_alive", payload)
            if n == "kick_disconnect":
                self.disconnect, _ = text_of(payload)
                raise Disconnected(self.disconnect)
            if n == "system_chat" and SYNC_PREFIX in payload and self.sync_token not in payload:
                continue  # another player's sync() sentinel: not part of any test's story
            self.log.append(n)
            return n, payload

    def until(self, want, timeout=5.0):
        """Reads until a packet named `want` (or one of a tuple); its
        payload.  Everything read is in `log`."""
        import time
        end = time.time() + timeout
        names = want if isinstance(want, tuple) else (want,)
        while time.time() < end:
            n, payload = self.recv_play()
            self.handle(n, payload)
            if n in names:
                return n, payload
        raise AssertionError(f"no {want} within {timeout} s (got {self.log[-20:]})")

    def enter(self, timeout=5.0):
        """Reads the join: Login (play) ... Synchronize Player Position
        (answered with Confirm Teleportation) ... Set Container Content.
        Parsed chunks go to `chunks` {(x, z): Chunk}; returns the names read."""
        import time
        self.chunks = getattr(self, "chunks", {})
        end = time.time() + timeout
        start = len(self.log)
        while time.time() < end:
            n, payload = self.recv_play()
            self.handle(n, payload)
            if n == "window_items":
                self.hotbar = parse_window_items(payload)
                return self.log[start:]
        raise AssertionError(f"no Set Container Content within {timeout} s: {self.log[start:][:40]}")

    def handle(self, n, payload):
        """Bookkeeping for a play packet: chunks, the teleport, the login."""
        if n == "map_chunk":
            ch = parse_chunk(payload)
            self.chunks[(ch.x, ch.z)] = ch
        elif n == "unload_chunk":
            z, x = struct.unpack(">ii", payload[:8])
            self.chunks.pop((x, z), None)
        elif n == "position":
            x, y, z = struct.unpack(">ddd", payload[:24])
            self.pos = (x, y, z)
            tid, _ = read_varint(payload, 24 + 8 + 1)
            self.teleports = getattr(self, "teleports", 0) + 1
            self.send("teleport_confirm", varint(tid))
        elif n == "login":
            self.login_play = parse_login_play(payload)

    def sync(self):
        """A round trip through the server: sends a chat message nobody else
        sends and reads (handling everything) until it comes back.  Packets
        arrive in the order the server queued them, so the result, [(name,
        payload)] with the sentinel last, holds everything the server had sent
        this player for what it had been sent before: "nothing arrives" is
        checked without waiting a while (CLAUDE.md "No wall-clock tests").
        Another player's request counts as handled only once that player has
        synced as well, so `b.sync()` before `a.sync()`."""
        self.syncs = getattr(self, "syncs", 0) + 1
        token = SYNC_PREFIX + self.uuid.hex()[:8].encode() + str(self.syncs).encode() + b"."  # unique per player and call
        self.sync_token = token
        self.chat(token.decode())
        got = []
        while True:
            n, payload = self.recv_play()
            self.handle(n, payload)
            got.append((n, payload))
            if n == "system_chat" and token in payload:
                self.sync_token = b"\0"
                return got

    def wait_for(self, done):
        """Reads (and handles) packets until `done()` is true; the packets
        read, [(name, payload)].  The socket's timeout is the only bound."""
        got = []
        while not done():
            n, payload = self.recv_play()
            self.handle(n, payload)
            got.append((n, payload))
        return got

    def collect_until(self, want):
        """Reads until a packet named `want`; everything read, `want` last."""
        got = []
        while not got or got[-1][0] != want:
            n, payload = self.recv_play()
            self.handle(n, payload)
            got.append((n, payload))
        return got

    def move(self, x, y, z, on_ground=True):
        self.send("position", struct.pack(">ddd?", x, y, z, on_ground))

    def chat(self, text):
        self.send("chat_message", string(text) + struct.pack(">qq", 0, 0) + b"\x00" + varint(0) + b"\x00\x00\x00")

    def close(self):
        self.c.close()


def parse_login_play(payload):
    """The fields of Login (play) as a dict (checks the whole payload)."""
    d = {}
    d["entity"], = struct.unpack(">i", payload[:4])
    pos = 4
    d["hardcore"] = payload[pos] == 1
    pos += 1
    k, pos = read_varint(payload, pos)
    worlds = []
    for _ in range(k):
        w, pos = read_string(payload, pos)
        worlds.append(w)
    d["worlds"] = worlds
    d["max_players"], pos = read_varint(payload, pos)
    d["view_distance"], pos = read_varint(payload, pos)
    d["simulation_distance"], pos = read_varint(payload, pos)
    d["reduced_debug"], d["respawn_screen"], d["limited_crafting"] = payload[pos:pos + 3]
    pos += 3
    d["dimension_type"], pos = read_varint(payload, pos)
    d["dimension"], pos = read_string(payload, pos)
    d["hashed_seed"], = struct.unpack(">q", payload[pos:pos + 8])
    pos += 8
    d["game_mode"] = payload[pos]
    d["previous_game_mode"] = struct.unpack(">b", payload[pos + 1:pos + 2])[0]
    d["debug"], d["flat"] = payload[pos + 2] == 1, payload[pos + 3] == 1
    pos += 4
    assert payload[pos] == 0, "a death location"
    pos += 1
    d["portal_cooldown"], pos = read_varint(payload, pos)
    d["secure_chat"] = payload[pos] == 1
    assert pos + 1 == len(payload), "Login (play) has trailing bytes"
    return d


def parse_window_items(payload):
    """(window, [(item, count) or None for 46 slots]) of Set Container Content."""
    window = payload[0]
    _, pos = read_varint(payload, 1)
    n, pos = read_varint(payload, pos)
    slots = []
    for _ in range(n + 1):
        count, pos = read_varint(payload, pos)
        if count == 0:
            slots.append(None)
            continue
        item, pos = read_varint(payload, pos)
        added, pos = read_varint(payload, pos)
        removed, pos = read_varint(payload, pos)
        assert added == 0 and removed == 0
        slots.append((item, count))
    assert pos == len(payload)
    return window, slots[:n]


def position(x, y, z):
    return struct.pack(">Q", ((x & 0x3FFFFFF) << 38) | ((z & 0x3FFFFFF) << 12) | (y & 0xFFF))


def parse_position(b):
    v, = struct.unpack(">Q", b[:8])
    x, z, y = v >> 38, (v >> 12) & 0x3FFFFFF, v & 0xFFF
    if x >= 1 << 25:
        x -= 1 << 26
    if z >= 1 << 25:
        z -= 1 << 26
    if y >= 1 << 11:
        y -= 1 << 12
    return x, y, z
