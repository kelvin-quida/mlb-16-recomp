"""989fls encrypted TCP session/lobby server for MLB 16: The Show (BCUS01089).

Wire protocol verified from BCUS01089 EBOOT.elf (func_00709020, func_0070AD5C,
func_0070950C, func_007165C0, func_00717498, func_00718108, func_000B0060):
  - Framing: 2-byte big-endian unsigned payload length (>H), followed by
    ((hdr_len + 15) & ~15) bytes of ciphertext.
  - Cipher: Standard FIPS-197 AES-256-ECB using the raw 32 ASCII bytes of
    fls_data@server_private_key, with zero-padding to 16-byte blocks (no extra
    block added when plaintext length is already a multiple of 16).
  - Payload: UTF-8 XML:
      <?xml version="1.0" encoding="utf-8"?><message layer="989fls"><Hello/></message>

Zero external Python dependencies.
"""

import socket
import socketserver
import struct
import threading
import xml.etree.ElementTree as ET

from xml_proto import MLB16_DEFAULT_FLS_KEY

HELLO_REPLY_XML = (
    b'<?xml version="1.0" encoding="utf-8"?>'
    b'<message layer="989fls"><Hello/></message>'
)


# ---------------------------------------------------------------------------
# Pure-Python FIPS-197 AES-256-ECB
# ---------------------------------------------------------------------------

def _xtime(a):
    return ((a << 1) ^ 0x1B) & 0xFF if (a & 0x80) else (a << 1) & 0xFF


def _gf_mul(a, b):
    res = 0
    for _ in range(8):
        if b & 1:
            res ^= a
        a = _xtime(a)
        b >>= 1
    return res


def _build_sboxes():
    sbox = [0] * 256
    inv_sbox = [0] * 256
    p = 1
    q = 1
    for _ in range(255):
        p = p ^ _xtime(p)
        p &= 0xFF
        q ^= (q << 1) & 0xFF
        q ^= (q << 2) & 0xFF
        q ^= (q << 4) & 0xFF
        if q & 0x80:
            q ^= 0x09
        q &= 0xFF
        xformed = q ^ ((q << 1) | (q >> 7)) ^ ((q << 2) | (q >> 6)) ^ ((q << 3) | (q >> 5)) ^ ((q << 4) | (q >> 4)) ^ 0x63
        xformed &= 0xFF
        sbox[p] = xformed
        inv_sbox[xformed] = p
    sbox[0] = 0x63
    inv_sbox[0x63] = 0
    return bytes(sbox), bytes(inv_sbox)


_SBOX, _INV_SBOX = _build_sboxes()
_RCON = (0x00, 0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1B, 0x36)

_MUL2 = tuple(_xtime(i) for i in range(256))
_MUL3 = tuple(_xtime(i) ^ i for i in range(256))
_MUL9 = tuple(_gf_mul(i, 9) for i in range(256))
_MUL11 = tuple(_gf_mul(i, 11) for i in range(256))
_MUL13 = tuple(_gf_mul(i, 13) for i in range(256))
_MUL14 = tuple(_gf_mul(i, 14) for i in range(256))


class AES256ECB:
    """Minimal pure-Python FIPS-197 AES-256-ECB cipher with zero-padding."""

    def __init__(self, key):
        if isinstance(key, str):
            key = key.encode("utf-8")
        if not isinstance(key, (bytes, bytearray)) or len(key) != 32:
            raise ValueError(f"AES-256 key must be exactly 32 bytes, got {len(key) if hasattr(key, '__len__') else type(key).__name__}")
        self._round_keys = self._expand_key(bytes(key))

    @staticmethod
    def _expand_key(key):
        # AES-256: Nk=8 words, Nb=4, Nr=14 -> 60 words = 15 round keys of 16 bytes
        w = [list(key[i:i + 4]) for i in range(0, 32, 4)]
        for i in range(8, 60):
            temp = w[i - 1][:]
            if i % 8 == 0:
                temp = [
                    _SBOX[temp[1]] ^ _RCON[i // 8],
                    _SBOX[temp[2]],
                    _SBOX[temp[3]],
                    _SBOX[temp[0]],
                ]
            elif i % 8 == 4:
                temp = [_SBOX[b] for b in temp]
            prev = w[i - 8]
            w.append([prev[j] ^ temp[j] for j in range(4)])
        round_keys = []
        for r in range(15):
            rk = []
            for c in range(4):
                rk.extend(w[r * 4 + c])
            round_keys.append(rk)
        return round_keys

    def encrypt_block(self, block):
        if len(block) != 16:
            raise ValueError(f"AES block must be 16 bytes, got {len(block)}")
        rks = self._round_keys
        s = [block[i] ^ rks[0][i] for i in range(16)]
        sbox = _SBOX
        m2 = _MUL2
        m3 = _MUL3

        for r in range(1, 14):
            # SubBytes + ShiftRows (column-major state)
            s = [
                sbox[s[0]],  sbox[s[5]],  sbox[s[10]], sbox[s[15]],
                sbox[s[4]],  sbox[s[9]],  sbox[s[14]], sbox[s[3]],
                sbox[s[8]],  sbox[s[13]], sbox[s[2]],  sbox[s[7]],
                sbox[s[12]], sbox[s[1]],  sbox[s[6]],  sbox[s[11]],
            ]
            # MixColumns + AddRoundKey
            rk = rks[r]
            ns = [0] * 16
            for c in (0, 4, 8, 12):
                a0, a1, a2, a3 = s[c], s[c + 1], s[c + 2], s[c + 3]
                ns[c]     = m2[a0] ^ m3[a1] ^ a2 ^ a3 ^ rk[c]
                ns[c + 1] = a0 ^ m2[a1] ^ m3[a2] ^ a3 ^ rk[c + 1]
                ns[c + 2] = a0 ^ a1 ^ m2[a2] ^ m3[a3] ^ rk[c + 2]
                ns[c + 3] = m3[a0] ^ a1 ^ a2 ^ m2[a3] ^ rk[c + 3]
            s = ns

        # Final round (no MixColumns)
        rk = rks[14]
        return bytes((
            sbox[s[0]]  ^ rk[0],  sbox[s[5]]  ^ rk[1],  sbox[s[10]] ^ rk[2],  sbox[s[15]] ^ rk[3],
            sbox[s[4]]  ^ rk[4],  sbox[s[9]]  ^ rk[5],  sbox[s[14]] ^ rk[6],  sbox[s[3]]  ^ rk[7],
            sbox[s[8]]  ^ rk[8],  sbox[s[13]] ^ rk[9],  sbox[s[2]]  ^ rk[10], sbox[s[7]]  ^ rk[11],
            sbox[s[12]] ^ rk[12], sbox[s[1]]  ^ rk[13], sbox[s[6]]  ^ rk[14], sbox[s[11]] ^ rk[15],
        ))

    def decrypt_block(self, block):
        if len(block) != 16:
            raise ValueError(f"AES block must be 16 bytes, got {len(block)}")
        rks = self._round_keys
        s = [block[i] ^ rks[14][i] for i in range(16)]
        inv_sbox = _INV_SBOX
        m9 = _MUL9
        m11 = _MUL11
        m13 = _MUL13
        m14 = _MUL14

        for r in range(13, 0, -1):
            # InvShiftRows + InvSubBytes
            s = [
                inv_sbox[s[0]],  inv_sbox[s[13]], inv_sbox[s[10]], inv_sbox[s[7]],
                inv_sbox[s[4]],  inv_sbox[s[1]],  inv_sbox[s[14]], inv_sbox[s[11]],
                inv_sbox[s[8]],  inv_sbox[s[5]],  inv_sbox[s[2]],  inv_sbox[s[15]],
                inv_sbox[s[12]], inv_sbox[s[9]],  inv_sbox[s[6]],  inv_sbox[s[3]],
            ]
            # AddRoundKey + InvMixColumns
            rk = rks[r]
            ns = [0] * 16
            for c in (0, 4, 8, 12):
                a0 = s[c]     ^ rk[c]
                a1 = s[c + 1] ^ rk[c + 1]
                a2 = s[c + 2] ^ rk[c + 2]
                a3 = s[c + 3] ^ rk[c + 3]
                ns[c]     = m14[a0] ^ m11[a1] ^ m13[a2] ^ m9[a3]
                ns[c + 1] = m9[a0]  ^ m14[a1] ^ m11[a2] ^ m13[a3]
                ns[c + 2] = m13[a0] ^ m9[a1]  ^ m14[a2] ^ m11[a3]
                ns[c + 3] = m11[a0] ^ m13[a1] ^ m9[a2]  ^ m14[a3]
            s = ns

        # Final round (no InvMixColumns)
        rk = rks[0]
        return bytes((
            inv_sbox[s[0]]  ^ rk[0],  inv_sbox[s[13]] ^ rk[1],  inv_sbox[s[10]] ^ rk[2],  inv_sbox[s[7]]  ^ rk[3],
            inv_sbox[s[4]]  ^ rk[4],  inv_sbox[s[1]]  ^ rk[5],  inv_sbox[s[14]] ^ rk[6],  inv_sbox[s[11]] ^ rk[7],
            inv_sbox[s[8]]  ^ rk[8],  inv_sbox[s[5]]  ^ rk[9],  inv_sbox[s[2]]  ^ rk[10], inv_sbox[s[15]] ^ rk[11],
            inv_sbox[s[12]] ^ rk[12], inv_sbox[s[9]]  ^ rk[13], inv_sbox[s[6]]  ^ rk[14], inv_sbox[s[3]]  ^ rk[15],
        ))

    def encrypt_padded(self, data):
        """Zero-pad to 16-byte blocks (no extra block if already aligned)."""
        if not data:
            return b""
        data = bytes(data)
        rem = len(data) % 16
        if rem:
            data = data + b"\x00" * (16 - rem)
        out = bytearray(len(data))
        for i in range(0, len(data), 16):
            out[i:i + 16] = self.encrypt_block(data[i:i + 16])
        return bytes(out)

    def decrypt(self, data):
        if not data:
            return b""
        if len(data) % 16 != 0:
            raise ValueError(f"Ciphertext length must be a multiple of 16, got {len(data)}")
        out = bytearray(len(data))
        for i in range(0, len(data), 16):
            out[i:i + 16] = self.decrypt_block(data[i:i + 16])
        return bytes(out)


# ---------------------------------------------------------------------------
# 989fls TCP Server
# ---------------------------------------------------------------------------

def _recv_exact(sock, n):
    buf = bytearray()
    while len(buf) < n:
        try:
            chunk = sock.recv(n - len(buf))
        except (ConnectionError, OSError, TimeoutError):
            return None
        if not chunk:
            return None
        buf.extend(chunk)
    return bytes(buf)


def frame_packet(cipher, xml_bytes):
    ct = cipher.encrypt_padded(xml_bytes)
    return struct.pack(">H", len(ct)) + ct


class _FLSTCPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


class FLSServer:
    """Loopback 989fls TCP session server speaking AES-256-ECB framed XML."""

    def __init__(self, host="127.0.0.1", port=10219, private_key=MLB16_DEFAULT_FLS_KEY, verbose=False, log=print):
        self.host = host
        self.private_key = private_key
        self.cipher = AES256ECB(private_key)
        self.verbose = verbose
        self.log = log

        self._lock = threading.Lock()
        self.connections_total = 0
        self.active_connections = 0
        self.hello_count = 0
        self.messages_received = 0

        self._thread = None
        fls = self

        class Handler(socketserver.BaseRequestHandler):
            def handle(self):
                fls._handle_client(self.request, self.client_address)

        self._server = _FLSTCPServer((host, port), Handler)
        self.port = self._server.server_address[1]

    def start(self):
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def shutdown(self):
        try:
            self._server.shutdown()
        finally:
            self._server.server_close()

    def _handle_client(self, sock, addr):
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass

        with self._lock:
            self.connections_total += 1
            self.active_connections += 1

        self.log(f"[FLS] connect {addr[0]}:{addr[1]}")
        try:
            while True:
                hdr = _recv_exact(sock, 2)
                if hdr is None:
                    break
                hdr_len = struct.unpack(">H", hdr)[0]
                if hdr_len == 0:
                    break
                wire_len = (hdr_len + 15) & ~15
                ct = _recv_exact(sock, wire_len)
                if ct is None:
                    break

                plain = self.cipher.decrypt(ct).rstrip(b"\x00")
                xml_str = plain.decode("utf-8", errors="replace")

                try:
                    root = ET.fromstring(xml_str)
                except ET.ParseError as exc:
                    self.log(
                        f"[FLS] XML parse error ({exc}) hdr_len={hdr_len} "
                        f"raw={ct[:32].hex()} plain={plain[:120]!r}"
                    )
                    break

                layer = root.attrib.get("layer", "")
                child = next(iter(root), None)
                msg_type = child.tag if child is not None else ""
                attrs = dict(child.attrib) if child is not None else {}

                with self._lock:
                    self.messages_received += 1

                if layer == "989fls" and msg_type == "Hello":
                    with self._lock:
                        self.hello_count += 1
                    self.log(
                        f"[FLS] <- 989fls/Hello "
                        f"(user={attrs.get('username', '')}, player_id={attrs.get('player_id', '')})"
                    )
                    pkt = frame_packet(self.cipher, HELLO_REPLY_XML)
                    try:
                        sock.sendall(pkt)
                    except (ConnectionError, OSError):
                        break
                    self.log(f"[FLS] -> 989fls/Hello ({len(pkt) - 2}B)")
                elif layer == "989fls" and msg_type in ("PluginRegister", "PluginUnregister"):
                    self.log(
                        f"[FLS] <- 989fls/{msg_type} "
                        f"(layer={attrs.get('Layer', '')}, service={attrs.get('ServiceClass', '')})"
                    )
                elif layer == "989fls" and msg_type == "Keepalive":
                    if self.verbose:
                        self.log("[FLS] <- 989fls/Keepalive")
                elif layer == "989fls" and msg_type == "disconnect":
                    self.log("[FLS] <- 989fls/disconnect")
                    break
                else:
                    self.log(f"[FLS] <- {layer}/{msg_type} attrs={attrs}")
        finally:
            with self._lock:
                self.active_connections -= 1
            self.log(f"[FLS] disconnect {addr[0]}:{addr[1]}")
