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
    for state in ("handshaking", "status", "login", "configuration"):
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
    client's call to the session server's `join`)."""
    c = Client(port)
    res = LoginResult()
    try:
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
                try:
                    packet_id, payload = c.recv()
                except Disconnected:
                    return res
                if packet_id == pid("configuration", "toClient", "disconnect"):
                    res.config_disconnect = read_nbt_string(payload)
                return res
            raise AssertionError(f"unexpected login packet {packet_id}")
    finally:
        c.close()
