"""Extract local MLB 16 disc assets (rosters, services.xml, item_data_client.xml) to server/content/.

Reads directly from the user's own PS3 ISO (3k3y/Redump encrypted with sibling
.dkey or unencrypted) or an extracted PS3_GAME folder dump. Writes output into
the gitignored server/content/ directory — never commit extracted files.

Examples:
    python -B server/extract_disc_assets.py
    python -B server/extract_disc_assets.py --iso "D:\\MLB 16 - The Show (USA).iso"
    python -B server/extract_disc_assets.py --dump "D:\\MLB16_DUMP"
"""

import argparse
import hashlib
import os
import string
import struct
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
PROJECT_ROOT = ROOT.parent
DEFAULT_OUT_DIR = ROOT / "content"
DEFAULT_CONFIG_INI = PROJECT_ROOT / "build" / "mlb16_config.ini"
CONFIG_INI_CANDIDATES = (
    PROJECT_ROOT / "mlb16_config.ini",
    PROJECT_ROOT / "build" / "mlb16_config.ini",
)
DUMP_CANDIDATES = (
    PROJECT_ROOT / "vfs",
    PROJECT_ROOT / "vfs" / "PS3_GAME" / "USRDIR",
)

SEC = 2048

# Exact WAD paths inside MLBPS3_GD.WAD (BCUS01089)
WAD_PLAYERS = r"FRONTEND\STATS\PLAYERS_PS3.BIN"
WAD_ROSTERS = r"FRONTEND\STATS\ROSTERS_PS3.BIN"
WAD_STATS = r"FRONTEND\STATS\STATS_PS3.BIN"
WAD_SERVICES = r"FRONTEND\SERVICES.XML"
WAD_ITEM_DATA = r"FRONTEND\ITEM_DATA_CLIENT.XML"


def wad_hash(path):
    """Exact BKDRHash-131 used by BCUS01089 WAD lookup (func_00070E1C)."""
    norm = path.replace("/", "\\").upper()
    h = 0
    for b in norm.encode("ascii"):
        if b >= 128:
            b -= 256
        h = (h * 131 + b) & 0xFFFFFFFF
    return h


def _parse_wad_header(hdr_bytes):
    """Parse MLBPS3_*_WAD.HDR into {hash_u32: (size_u32, offset_u64)}."""
    if len(hdr_bytes) < 0x18:
        raise ValueError(f"WAD header too short ({len(hdr_bytes)} bytes)")
    count = struct.unpack_from("<Q", hdr_bytes, 0x10)[0]
    expected = 0x18 + count * 16
    if expected > len(hdr_bytes):
        raise ValueError(f"WAD header truncated: count={count}, need {expected}B, got {len(hdr_bytes)}B")
    table = {}
    for i in range(count):
        h, sz, off = struct.unpack_from("<IIQ", hdr_bytes, 0x18 + i * 16)
        table[h] = (sz, off)
    return table


class _PureAES128Decryptor:
    """Pure-Python FIPS-197 AES-128-CBC decryptor fallback (no pycryptodome needed)."""

    def __init__(self, key_bytes):
        if len(key_bytes) != 16:
            raise ValueError(f"AES-128 key must be 16 bytes, got {len(key_bytes)}")
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from fls import _INV_SBOX, _MUL9, _MUL11, _MUL13, _MUL14, _RCON, _SBOX
        self._inv_sbox = _INV_SBOX
        self._mul9 = _MUL9
        self._mul11 = _MUL11
        self._mul13 = _MUL13
        self._mul14 = _MUL14

        w = [list(key_bytes[i:i + 4]) for i in range(0, 16, 4)]
        for i in range(4, 44):
            temp = w[i - 1][:]
            if i % 4 == 0:
                temp = [
                    _SBOX[temp[1]] ^ _RCON[i // 4],
                    _SBOX[temp[2]],
                    _SBOX[temp[3]],
                    _SBOX[temp[0]],
                ]
            w.append([w[i - 4][j] ^ temp[j] for j in range(4)])
        self._rks = [bytes(sum(w[r * 4:(r + 1) * 4], [])) for r in range(11)]

    def decrypt_block(self, block):
        inv_sbox = self._inv_sbox
        mul9, mul11, mul13, mul14 = self._mul9, self._mul11, self._mul13, self._mul14
        rks = self._rks

        s = [block[i] ^ rks[10][i] for i in range(16)]
        # InvShiftRows + InvSubBytes
        s = [
            inv_sbox[s[0]],  inv_sbox[s[13]], inv_sbox[s[10]], inv_sbox[s[7]],
            inv_sbox[s[4]],  inv_sbox[s[1]],  inv_sbox[s[14]], inv_sbox[s[11]],
            inv_sbox[s[8]],  inv_sbox[s[5]],  inv_sbox[s[2]],  inv_sbox[s[15]],
            inv_sbox[s[12]], inv_sbox[s[9]],  inv_sbox[s[6]],  inv_sbox[s[3]],
        ]
        for rnd in range(9, 0, -1):
            rk = rks[rnd]
            for i in range(16):
                s[i] ^= rk[i]
            # InvMixColumns
            ns = [0] * 16
            for c in range(0, 16, 4):
                a0, a1, a2, a3 = s[c], s[c + 1], s[c + 2], s[c + 3]
                ns[c]     = mul14[a0] ^ mul11[a1] ^ mul13[a2] ^ mul9[a3]
                ns[c + 1] = mul9[a0]  ^ mul14[a1] ^ mul11[a2] ^ mul13[a3]
                ns[c + 2] = mul13[a0] ^ mul9[a1]  ^ mul14[a2] ^ mul11[a3]
                ns[c + 3] = mul11[a0] ^ mul13[a1] ^ mul9[a2]  ^ mul14[a3]
            s = [
                inv_sbox[ns[0]],  inv_sbox[ns[13]], inv_sbox[ns[10]], inv_sbox[ns[7]],
                inv_sbox[ns[4]],  inv_sbox[ns[1]],  inv_sbox[ns[14]], inv_sbox[ns[11]],
                inv_sbox[ns[8]],  inv_sbox[ns[5]],  inv_sbox[ns[2]],  inv_sbox[ns[15]],
                inv_sbox[ns[12]], inv_sbox[ns[9]],  inv_sbox[ns[6]],  inv_sbox[ns[3]],
            ]
        return bytes(s[i] ^ rks[0][i] for i in range(16))

    def decrypt_cbc(self, chunk, iv):
        out = bytearray(len(chunk))
        prev = iv
        for off in range(0, len(chunk), 16):
            blk = chunk[off:off + 16]
            pt = self.decrypt_block(blk)
            for j in range(16):
                out[off + j] = pt[j] ^ prev[j]
            prev = blk
        return bytes(out)


def _make_aes_cbc_decryptor(key_bytes):
    """Return decrypt(chunk, iv) using pycryptodome if available, else pure-Python AES-128-CBC."""
    try:
        from Crypto.Cipher import AES  # type: ignore

        def _dec(chunk, iv):
            return AES.new(key_bytes, AES.MODE_CBC, iv).decrypt(chunk)

        return _dec
    except ImportError:
        cipher = _PureAES128Decryptor(key_bytes)
        return cipher.decrypt_cbc


class PS3IsoReader:
    """Multi-extent ISO9660 reader for unencrypted or 3k3y/Redump encrypted PS3 ISOs."""

    def __init__(self, iso_path, dkey_hex=None):
        self.path = Path(iso_path)
        self.f = self.path.open("rb")
        self.unenc = []
        self._decrypt = None

        h = self.f.read(SEC)
        n = struct.unpack(">I", h[:4])[0]
        if 0 < n <= 64:
            bounds = struct.unpack(">%dI" % (2 * n), h[8:8 + 8 * n])
            self.unenc = [(bounds[2 * i], bounds[2 * i + 1]) for i in range(n)]
            if dkey_hex:
                key = bytes.fromhex(dkey_hex.strip())
                if len(key) != 16:
                    raise ValueError(f"Invalid dkey length ({len(key)} bytes, expected 16)")
                self._decrypt = _make_aes_cbc_decryptor(key)

    def close(self):
        self.f.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def _is_encrypted(self, sector):
        if not self.unenc or self._decrypt is None:
            return False
        for a, e in self.unenc:
            if a <= sector <= e:
                return False
        return True

    def read_sectors(self, sector, count):
        self.f.seek(sector * SEC)
        data = self.f.read(count * SEC)
        out = bytearray()
        for i in range(len(data) // SEC):
            s = sector + i
            chunk = data[i * SEC:(i + 1) * SEC]
            if self._is_encrypted(s):
                iv = b"\x00" * 12 + struct.pack(">I", s)
                chunk = self._decrypt(chunk, iv)
            out.extend(chunk)
        return bytes(out)

    def _listdir(self, lba, size):
        data = self.read_sectors(lba, (size + SEC - 1) // SEC)
        entries = []
        p = 0
        while p < len(data):
            ln = data[p]
            if ln == 0:
                p = (p // SEC + 1) * SEC
                continue
            elba = struct.unpack("<I", data[p + 2:p + 6])[0]
            esz = struct.unpack("<I", data[p + 10:p + 14])[0]
            flags = data[p + 25]
            nl = data[p + 32]
            name = data[p + 33:p + 33 + nl]
            if name not in (b"\x00", b"\x01"):
                nm = name.decode("latin1").split(";")[0]
                entries.append((nm, elba, esz, bool(flags & 2)))
            p += ln
        return entries

    def _root(self):
        pvd = self.read_sectors(16, 1)
        if pvd[1:6] != b"CD001":
            raise ValueError(f"Not an ISO9660 image (PVD magic={pvd[1:6]!r}). Check .dkey if encrypted.")
        r = pvd[156:190]
        return struct.unpack("<I", r[2:6])[0], struct.unpack("<I", r[10:14])[0]

    def find_extents(self, path):
        """Return list of (lba, size) extents for a file path inside the ISO."""
        lba, size = self._root()
        parts = [p for p in path.split("/") if p]
        if not parts:
            raise FileNotFoundError(path)
        for part in parts[:-1]:
            matches = [e for e in self._listdir(lba, size) if e[0].upper() == part.upper() and e[3]]
            if not matches:
                raise FileNotFoundError(path)
            lba, size = matches[0][1], matches[0][2]
        target = parts[-1].upper()
        extents = [(elba, esz) for nm, elba, esz, isdir in self._listdir(lba, size) if nm.upper() == target and not isdir]
        if not extents:
            raise FileNotFoundError(path)
        return extents

    def read_extents_slice(self, extents, offset, size):
        out = bytearray()
        rem = size
        pos = offset
        for lba, esz in extents:
            if pos >= esz:
                pos -= esz
                continue
            take = min(rem, esz - pos)
            sec_off = pos // SEC
            byte_in_sec = pos % SEC
            sec_cnt = (byte_in_sec + take + SEC - 1) // SEC
            raw = self.read_sectors(lba + sec_off, sec_cnt)
            out.extend(raw[byte_in_sec:byte_in_sec + take])
            rem -= take
            pos = 0
            if rem == 0:
                break
        if rem != 0:
            raise IOError(f"Unexpected EOF reading WAD slice (offset=0x{offset:X}, size={size}, short={rem})")
        return bytes(out)

    def read_file(self, path):
        extents = self.find_extents(path)
        total = sum(sz for _, sz in extents)
        return self.read_extents_slice(extents, 0, total)


def _find_dkey_for_iso(iso_path):
    iso_p = Path(iso_path)
    cand = iso_p.with_suffix(".dkey")
    if cand.is_file():
        return cand.read_text(encoding="utf-8", errors="ignore").strip()
    dkey_name = iso_p.with_suffix(".dkey").name
    for local_cand in (PROJECT_ROOT / dkey_name, ROOT / dkey_name):
        if local_cand.is_file():
            return local_cand.read_text(encoding="utf-8", errors="ignore").strip()
    for letter in string.ascii_uppercase:
        root_cand = Path(f"{letter}:\\{dkey_name}")
        if root_cand.is_file():
            return root_cand.read_text(encoding="utf-8", errors="ignore").strip()
    return None


def _read_config_sources(config_path=None):
    candidates = (Path(config_path),) if config_path else CONFIG_INI_CANDIDATES
    for p in candidates:
        if not p.is_file():
            continue
        iso_path = None
        dkey = None
        dump_dir = None
        for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            low = line.lower()
            if low.startswith("iso_path="):
                val = line.split("=", 1)[1].strip()
                if val and Path(val).is_file():
                    iso_path = Path(val)
            elif low.startswith("dkey="):
                val = line.split("=", 1)[1].strip()
                if len(val) == 32:
                    dkey = val
            elif low.startswith("dump_dir="):
                val = line.split("=", 1)[1].strip()
                if val and Path(val).is_dir():
                    dump_dir = Path(val)
        if iso_path is not None or dump_dir is not None:
            return iso_path, dkey, dump_dir

    appdata = os.environ.get("APPDATA")
    if appdata:
        launcher_ini = Path(appdata) / "MLB16Launcher" / "launcher.ini"
        if launcher_ini.is_file():
            for line in launcher_ini.read_text(encoding="utf-8", errors="ignore").splitlines():
                line = line.strip()
                if line.lower().startswith("source="):
                    val = line.split("=", 1)[1].strip()
                    if val:
                        src = Path(val)
                        if src.is_file():
                            return src, None, None
                        if src.is_dir():
                            return None, None, src
    return None, None, None


def _discover_local_dump():
    for base in DUMP_CANDIDATES:
        usrdir = base / "PS3_GAME" / "USRDIR" if (base / "PS3_GAME" / "USRDIR").is_dir() else base
        if (usrdir / "MLBPS3_GD.WAD").is_file() and (
            (usrdir / "MLBPS3_GD_WAD.HDR").is_file() or (usrdir / "MLBPS3_GD.WAD.HDR").is_file()
        ):
            return base
    return None


def _validate_blob_magic(name, data):
    magic = data[:4]
    if len(data) < 4 or magic[:2] not in (b"BE", b"LE") or magic[2:4] not in (b"53", b"54", b"55", b"56", b"57", b"58", b"59"):
        raise ValueError(f"Unexpected magic {magic!r} in {name} (expected BE53..59/LE53..59)")


def build_live_roster_zip(players_bin, rosters_bin, stats_bin, out_zip_path):
    """Package PLAYERS/ROSTERS/STATS blobs into roster.dat inside live_roster.zip."""
    _validate_blob_magic("PLAYERS_PS3.BIN", players_bin)
    _validate_blob_magic("ROSTERS_PS3.BIN", rosters_bin)
    _validate_blob_magic("STATS_PS3.BIN", stats_bin)
    header = struct.pack(">III", len(players_bin), len(rosters_bin), len(stats_bin))
    roster_dat = header + players_bin + rosters_bin + stats_bin
    out_zip_path = Path(out_zip_path)
    out_zip_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("roster.dat", roster_dat)
    zip_bytes = out_zip_path.read_bytes()
    return len(roster_dat), len(zip_bytes), hashlib.md5(zip_bytes).hexdigest()


def _extract_from_iso(iso_path, dkey_hex, out_dir):
    with PS3IsoReader(iso_path, dkey_hex) as iso:
        hdr_bytes = None
        for hdr_cand in ("/PS3_GAME/USRDIR/MLBPS3_GD.WAD.HDR", "/PS3_GAME/USRDIR/MLBPS3_GD_WAD.HDR"):
            try:
                hdr_bytes = iso.read_file(hdr_cand)
                break
            except FileNotFoundError:
                continue
        if hdr_bytes is None:
            raise FileNotFoundError("Could not find MLBPS3_GD.WAD.HDR in ISO")
        table = _parse_wad_header(hdr_bytes)
        wad_extents = iso.find_extents("/PS3_GAME/USRDIR/MLBPS3_GD.WAD")

        def get_entry(vpath):
            h = wad_hash(vpath)
            if h not in table:
                raise KeyError(f"Missing WAD entry {vpath} (hash=0x{h:08X})")
            sz, off = table[h]
            return iso.read_extents_slice(wad_extents, off, sz)

        return _write_outputs(get_entry, out_dir)


def _extract_from_dump(dump_dir, out_dir):
    usrdir = Path(dump_dir) / "PS3_GAME" / "USRDIR"
    if not usrdir.is_dir():
        usrdir = Path(dump_dir)
    wad_path = usrdir / "MLBPS3_GD.WAD"
    hdr_path = usrdir / "MLBPS3_GD_WAD.HDR"
    if not hdr_path.is_file():
        hdr_path = usrdir / "MLBPS3_GD.WAD.HDR"
    if not wad_path.is_file() or not hdr_path.is_file():
        raise FileNotFoundError(f"Could not find MLBPS3_GD.WAD and header in {usrdir}")
    table = _parse_wad_header(hdr_path.read_bytes())
    with wad_path.open("rb") as wf:
        def get_entry(vpath):
            h = wad_hash(vpath)
            if h not in table:
                raise KeyError(f"Missing WAD entry {vpath} (hash=0x{h:08X})")
            sz, off = table[h]
            wf.seek(off)
            data = wf.read(sz)
            if len(data) != sz:
                raise IOError(f"Short read for {vpath}: expected {sz}B, got {len(data)}B")
            return data

        return _write_outputs(get_entry, out_dir)


def _write_outputs(get_entry, out_dir):
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    players = get_entry(WAD_PLAYERS)
    rosters = get_entry(WAD_ROSTERS)
    stats = get_entry(WAD_STATS)
    services = get_entry(WAD_SERVICES)
    item_data = get_entry(WAD_ITEM_DATA)

    (out_dir / "services.xml").write_bytes(services)
    (out_dir / "item_data_client.xml").write_bytes(item_data)
    zip_path = out_dir / "live_roster.zip"
    raw_len, zip_len, zip_md5 = build_live_roster_zip(players, rosters, stats, zip_path)

    print(f"[extract] Extracted to {out_dir}")
    print(f"  PLAYERS_PS3.BIN : {len(players):>10d} B ({players[:4].decode('ascii', errors='replace')})")
    print(f"  ROSTERS_PS3.BIN : {len(rosters):>10d} B ({rosters[:4].decode('ascii', errors='replace')})")
    print(f"  STATS_PS3.BIN   : {len(stats):>10d} B ({stats[:4].decode('ascii', errors='replace')})")
    print(f"  services.xml    : {len(services):>10d} B")
    print(f"  item_data_client.xml   : {len(item_data):>10d} B")
    print(f"  live_roster.zip : {zip_len:>10d} B (roster.dat={raw_len}B, md5={zip_md5})")
    return zip_md5


def main(argv=None):
    parser = argparse.ArgumentParser(description="Extract MLB 16 local disc assets into server/content/")
    parser.add_argument("--iso", default=None, help="Path to MLB 16 PS3 ISO (default: read from build/mlb16_config.ini)")
    parser.add_argument("--dkey", default=None, help="32-hex-char disc key for encrypted ISOs (default: sibling .dkey)")
    parser.add_argument("--dump", default=None, help="Path to extracted PS3_GAME folder dump")
    parser.add_argument("--out", default=str(DEFAULT_OUT_DIR), help="Output directory (default: server/content)")
    args = parser.parse_args(argv)

    if args.dump:
        _extract_from_dump(args.dump, args.out)
        return 0

    if args.iso:
        iso_path = Path(args.iso)
        if iso_path.is_file():
            dkey = args.dkey or _find_dkey_for_iso(iso_path)
            _extract_from_iso(iso_path, dkey, args.out)
            return 0

    iso_path, cfg_dkey, dump_dir = _read_config_sources()
    if iso_path is not None and iso_path.is_file():
        dkey = args.dkey or cfg_dkey or _find_dkey_for_iso(iso_path)
        _extract_from_iso(iso_path, dkey, args.out)
        return 0
    if dump_dir is not None and dump_dir.is_dir():
        _extract_from_dump(dump_dir, args.out)
        return 0

    if not args.iso:
        local_dump = _discover_local_dump()
        if local_dump is not None:
            _extract_from_dump(local_dump, args.out)
            return 0

    print(
        "[extract] ERROR: No ISO or dump found. Pass --iso <path> or --dump <path>, "
        "or configure iso_path in mlb16_config.ini / build/mlb16_config.ini.",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
