"""Local roster & content update manifest helper for MLB 16: The Show (BCUS01089).

When --roster-source <dir> is provided (or server/content/ exists), files inside
that directory are served at http://127.0.0.1:<port>/content/<name> with real
MD5 checksums.

Supports MLB 16 BE59 binary schemas (PLAYERS_PS3.BIN, ROSTERS_PS3.BIN, STATS_PS3.BIN)
packaged inside live_roster.zip -> roster.dat.
"""

import hashlib
import struct
import unicodedata
import uuid
import zipfile
from pathlib import Path

from xml_proto import elem

_POS_NAMES = {
    0: "P", 1: "C", 2: "1B", 3: "2B", 4: "3B",
    5: "SS", 6: "LF", 7: "CF", 8: "RF",
}
_ROLE_NAMES = {0: "SP", 1: "RP", 2: "CP"}

# Verified MLB 16 BE59 binary table strides
_PLR_PROF_STRIDE = 143       # 0x8F: 113B PLR_PROFS + 20B D_PLYR_CONTRACT hdr + 10B record
_PLR_ATT_STRIDE = 36         # 0x24
_PLR_PITCH_ATT_STRIDE = 32   # 0x20
_PLR_STATS_STRIDE = 103      # 0x67
_PLR_PITCH_STATS_STRIDE = 102  # 0x66
_D_CAREER_TOTALS_STRIDE = 44   # 0x2C
_ROSTER_HLPR_STRIDE = 0x1F7    # 503B
_ACTIONSHOT_STRIP = str.maketrans("", "", " '.,`-")

# Authentic 55 MLB 16: The Show Diamond Dynasty Legends (roster_player_id -> 0-based MLB franchise team_id)
MLB16_LEGEND_TO_TEAM = {
    3076: 0,   # BAL - Brooks Robinson (3B, 88)
    2512: 0,   # BAL - Cal Ripken Jr. (SS, 95)
    3794: 1,   # BOS - Ted Williams (LF, 99)
    3477: 1,   # BOS - Carlton Fisk (C, 86)
    15893: 1,  # BOS - Luis Tiant (SP, 89)
    3039: 2,   # NYY - Yogi Berra (C, 95)
    3054: 2,   # NYY - Reggie Jackson (RF, 91)
    1026: 3,   # TB  - Fred McGriff (1B, 83)
    15644: 4,  # TOR - Joe Carter (LF, 87)
    15647: 5,  # CWS - Jack McDowell (SP, 89)
    295: 5,    # CWS - Paul Konerko (1B, 89)
    291: 6,    # CLE - Kenny Lofton (CF, 89)
    3056: 7,   # DET - Al Kaline (RF, 97)
    15890: 7,  # DET - Jack Morris (SP, 90)
    15643: 8,  # KC  - George Brett (3B, 94)
    1305: 8,   # KC  - Bret Saberhagen (SP, 94)
    3058: 9,   # MIN - Harmon Killebrew (1B, 90)
    3043: 10,  # LAA - Rod Carew (2B, 84)
    15924: 9,  # MIN - Bert Blyleven (SP, 94)
    3476: 11,  # OAK - Dennis Eckersley (CP, 94)
    3049: 11,  # OAK - Rollie Fingers (CP, 93)
    3052: 11,  # OAK - Catfish Hunter (SP, 92)
    656: 12,   # SEA - Edgar Martinez (1B, 93)
    3077: 13,  # TEX - Nolan Ryan (SP, 96)
    1139: 14,  # HOU - Jeff Bagwell (1B, 96)
    15892: 14, # HOU - Mike Scott (SP, 92)
    1126: 14,  # HOU - Billy Wagner (CP, 93)
    3070: 15,  # ATL - Phil Niekro (SP, 92)
    3065: 15,  # ATL - Eddie Mathews (3B, 92)
    858: 16,   # MIA - Cliff Floyd (LF, 92)
    15646: 17, # WSH - Andre Dawson (RF, 95)
    15925: 18, # NYM - Gary Carter (C, 93)
    3080: 18,  # NYM - Tom Seaver (SP, 99)
    3078: 19,  # PHI - Mike Schmidt (3B, 99)
    3037: 20,  # CHC - Ernie Banks (SS, 93)
    8028: 20,  # CHC - Ryne Sandberg (2B, 94)
    3299: 21,  # CIN - Johnny Bench (C, 98)
    3067: 21,  # CIN - Joe Morgan (2B, 99)
    1083: 21,  # CIN - Barry Larkin (SS, 94)
    3088: 22,  # MIL - Robin Yount (SS, 93)
    3059: 23,  # PIT - Ralph Kiner (LF, 93)
    3083: 23,  # PIT - Willie Stargell (1B, 90)
    3627: 24,  # STL - Ozzie Smith (SS, 93)
    1313: 24,  # STL - Jim Edmonds (CF, 90)
    1369: 25,  # ARI - Steve Finley (CF, 91)
    1367: 25,  # ARI - Luis Gonzalez (LF, 93)
    152: 26,   # COL - Dante Bichette (RF, 85)
    8253: 27,  # LAD - Orel Hershiser (SP, 91)
    3011: 27,  # LAD - Jackie Robinson (2B, 99)
    9024: 28,  # SD  - Dave Winfield (RF, 94)
    2492: 28,  # SD  - Tony Gwynn (RF, 95)
    15645: 29, # SF  - Will Clark (1B, 92)
    3044: 29,  # SF  - Orlando Cepeda (1B, 94)
    3064: 29,  # SF  - Juan Marichal (SP, 94)
    3072: 29,  # SF  - Gaylord Perry (SP, 94)
}

# First legend per franchise for collection/legacy convenience
MLB16_TEAM_LEGENDS = {}
for _pid, _tid in MLB16_LEGEND_TO_TEAM.items():
    MLB16_TEAM_LEGENDS.setdefault(_tid, _pid)

_MINOR_TO_MLB_TEAM = {
    # AAA (34..63)
    34: 4,   # Buffalo Bisons -> TOR
    35: 1,   # Pawtucket Red Sox -> BOS
    36: 9,   # Rochester Red Wings -> MIN
    37: 2,   # Scranton/WB RailRiders -> NYY
    38: 19,  # Lehigh Valley IronPigs -> PHI
    39: 17,  # Syracuse Chiefs -> WSH
    40: 15,  # Gwinnett Braves -> ATL
    41: 3,   # Durham Bulls -> TB
    42: 0,   # Norfolk Tides -> BAL
    43: 5,   # Charlotte Knights -> CWS
    44: 6,   # Columbus Clippers -> CLE
    45: 21,  # Louisville Bats -> CIN
    46: 23,  # Indianapolis Indians -> PIT
    47: 7,   # Toledo Mud Hens -> DET
    48: 22,  # Colorado Springs Sky Sox -> MIL
    49: 20,  # Iowa Cubs -> CHC
    50: 27,  # Oklahoma City Dodgers -> LAD
    51: 8,   # Omaha Storm Chasers -> KC
    52: 24,  # Memphis Redbirds -> STL
    53: 11,  # Nashville Sounds -> OAK
    54: 16,  # New Orleans Zephyrs -> MIA
    55: 13,  # Round Rock Express -> TEX
    56: 14,  # Fresno Grizzlies -> HOU
    57: 25,  # Reno Aces -> ARI
    58: 29,  # Sacramento River Cats -> SF
    59: 12,  # Tacoma Rainiers -> SEA
    60: 26,  # Albuquerque Isotopes -> COL
    61: 28,  # El Paso Chihuahuas -> SD
    62: 18,  # Las Vegas 51s -> NYM
    63: 10,  # Salt Lake Bees -> LAA
    # AA (64..93)
    64: 4,   # New Hampshire Fisher Cats -> TOR
    65: 18,  # Binghamton Mets -> NYM
    66: 26,  # New Britain Rock Cats -> COL
    67: 19,  # Reading Fightin Phils -> PHI
    68: 1,   # Portland Sea Dogs -> BOS
    69: 2,   # Trenton Thunder -> NYY
    70: 23,  # Altoona Curve -> PIT
    71: 7,   # Erie SeaWolves -> DET
    72: 0,   # Bowie Baysox -> BAL
    73: 29,  # Richmond Flying Squirrels -> SF
    74: 6,   # Akron RubberDucks -> CLE
    75: 17,  # Harrisburg Senators -> WSH
    76: 9,   # Chattanooga Lookouts -> MIN
    77: 5,   # Birmingham Barons -> CWS
    78: 3,   # Montgomery Biscuits -> TB
    79: 12,  # Jackson Generals -> SEA
    80: 20,  # Tennessee Smokies -> CHC
    81: 21,  # Pensacola Blue Wahoos -> CIN
    82: 15,  # Mississippi Braves -> ATL
    83: 16,  # Jacksonville Suns -> MIA
    84: 25,  # Mobile BayBears -> ARI
    85: 22,  # Biloxi Shuckers -> MIL
    86: 24,  # Springfield Cardinals -> STL
    87: 8,   # NW Arkansas Naturals -> KC
    88: 27,  # Tulsa Drillers -> LAD
    89: 10,  # Arkansas Travelers -> LAA
    90: 14,  # Corpus Christi Hooks -> HOU
    91: 13,  # Frisco RoughRiders -> TEX
    92: 28,  # San Antonio Missions -> SD
    93: 11,  # Midland RockHounds -> OAK
    # A (94..123)
    94: 12,  # Bakersfield Blaze -> SEA
    95: 26,  # Modesto Nuts -> COL
    96: 29,  # San Jose Giants -> SF
    97: 11,  # Stockton Ports -> OAK
    98: 25,  # Visalia Rawhide -> ARI
    99: 13,  # High Desert Mavericks -> TEX
    100: 10, # Inland Empire 66ers -> LAA
    101: 28, # Lake Elsinore Storm -> SD
    102: 14, # Lancaster JetHawks -> HOU
    103: 27, # Rancho Cucamonga Quakes -> LAD
    104: 0,  # Frederick Keys -> BAL
    105: 6,  # Lynchburg Hillcats -> CLE
    106: 17, # Potomac Nationals -> WSH
    107: 8,  # Wilmington Blue Rocks -> KC
    108: 15, # Carolina Mudcats -> ATL
    109: 20, # Myrtle Beach Pelicans -> CHC
    110: 1,  # Salem Red Sox -> BOS
    111: 5,  # Winston-Salem Dash -> CWS
    112: 22, # Brevard County Manatees -> MIL
    113: 19, # Clearwater Threshers -> PHI
    114: 21, # Daytona Cubs/Tortugas -> CIN
    115: 4,  # Dunedin Blue Jays -> TOR
    116: 7,  # Lakeland Flying Tigers -> DET
    117: 2,  # Tampa Yankees -> NYY
    118: 3,  # Charlotte Stone Crabs -> TB
    119: 9,  # Fort Myers Miracle -> MIN
    120: 16, # Jupiter Hammerheads -> MIA
    121: 24, # Palm Beach Cardinals -> STL
    122: 18, # St. Lucie Mets -> NYM
    123: 23, # Bradenton Marauders -> PIT
}



def _clean_actionshot_part(text):
    norm = "".join(
        ch for ch in unicodedata.normalize("NFKD", str(text or ""))
        if not unicodedata.combining(ch)
    )
    return norm.translate(_ACTIONSHOT_STRIP)


def _parse_roster_team_map(rosters_bin):
    """Map 1-based player index -> 0-based MLB team_id (or 30=FA) from ROSTERS_PS3.BIN."""
    if not rosters_bin:
        return {}
    data_tag = rosters_bin.find(b"[DATA]D_TEAM_PROF\x00")
    if data_tag == -1:
        return {}
    hlpr_data = rosters_bin.find(b"D_ROSTER_HLPR\x00", data_tag)
    if hlpr_data == -1 or hlpr_data + 20 > len(rosters_bin):
        return {}
    hcnt = struct.unpack_from(">I", rosters_bin, hlpr_data + 16)[0]
    hstart = hlpr_data + 20

    direct = {}
    free_agents = {}
    minors = {}
    for t in range(hcnt):
        base = hstart + t * _ROSTER_HLPR_STRIDE
        if base + 384 > len(rosters_bin):
            break
        nums = struct.unpack_from(">95I", rosters_bin, base + 4)
        for pnum in nums:
            if pnum == 0:
                continue
            if 0 <= t <= 29:
                direct.setdefault(pnum, t)
            elif t in (32, 33, 138, 139):
                free_agents.setdefault(pnum, 30)
            elif t in _MINOR_TO_MLB_TEAM:
                minors.setdefault(pnum, _MINOR_TO_MLB_TEAM[t])

    out = {}
    out.update(minors)
    out.update(free_agents)
    out.update(direct)
    return out


def _fmt_avg(hits, ab):
    if ab <= 0:
        return ".000"
    val = int(round((hits * 1000.0) / ab))
    return f"{val / 1000.0:.3f}" if val >= 1000 else f".{val:03d}"


def _fmt_ip(ip_thirds):
    if ip_thirds <= 0:
        return "0.0"
    return f"{ip_thirds // 3}.{ip_thirds % 3}"


def _fmt_era(er, ip_thirds):
    if ip_thirds <= 0:
        return "0.00"
    return f"{(er * 27.0) / ip_thirds:.2f}"


def _fmt_whip(hits, bb, ip_thirds):
    if ip_thirds <= 0:
        return "0.00"
    return f"{((hits + bb) * 3.0) / ip_thirds:.2f}"


def _extract_stats_tables(stats_bin, prof_cnt):
    """Locate 2015 season and career total stat sections inside MLB 16 STATS_PS3.BIN (BE59)."""
    if not stats_bin:
        return None
    ps_tag = stats_bin.find(b"[DATA]PLR_STATS\x00")
    if ps_tag == -1 or ps_tag + 26 > len(stats_bin):
        return None
    ps_cnt = struct.unpack_from(">I", stats_bin, ps_tag + 22)[0]
    ps_start = ps_tag + 26
    if ps_cnt < prof_cnt or ps_start + prof_cnt * _PLR_STATS_STRIDE > len(stats_bin):
        return None

    pp_tag = stats_bin.find(b"PLR_PITCH_STATS\x00", ps_start)
    pp_cnt, pp_start = 0, -1
    if pp_tag != -1 and pp_tag + 20 <= len(stats_bin):
        pp_cnt = struct.unpack_from(">I", stats_bin, pp_tag + 16)[0]
        pp_start = pp_tag + 20

    ct_tag = stats_bin.find(b"D_CAREER_TOTALS\x00", ps_start)
    ct_cnt, ct_start = 0, -1
    if ct_tag != -1 and ct_tag + 20 <= len(stats_bin):
        ct_cnt = struct.unpack_from(">I", stats_bin, ct_tag + 16)[0]
        ct_start = ct_tag + 20

    return {
        "buf": stats_bin,
        "ps_start": ps_start,
        "pp_cnt": pp_cnt,
        "pp_start": pp_start,
        "ct_cnt": ct_cnt,
        "ct_start": ct_start,
    }


def _player_historical_stats(stats_tables, idx, p_idx, is_pitcher):
    """Return (prior_season_dict, career_dict) extracted from MLB 16 BE59 STATS_PS3.BIN."""
    if not stats_tables:
        return {}, {}
    sb = stats_tables["buf"]
    s_base = stats_tables["ps_start"] + idx * _PLR_STATS_STRIDE
    ct_start = stats_tables["ct_start"]
    has_ct = ct_start != -1 and idx < stats_tables["ct_cnt"] and ct_start + (idx + 1) * _D_CAREER_TOTALS_STRIDE <= len(sb)

    if is_pitcher:
        pp_start = stats_tables["pp_start"]
        if pp_start != -1 and 0 <= p_idx < stats_tables["pp_cnt"] and pp_start + (p_idx + 1) * _PLR_PITCH_STATS_STRIDE <= len(sb):
            pb = pp_start + p_idx * _PLR_PITCH_STATS_STRIDE
            g = int(sb[pb + 0])
            w = int(sb[pb + 9])
            l = int(sb[pb + 15])
            sv = int(sb[pb + 21])
            hits = struct.unpack_from(">H", sb, pb + 40)[0]
            er = struct.unpack_from(">H", sb, pb + 52)[0]
            hr = int(sb[pb + 61])
            bb = int(sb[pb + 64])
            so = struct.unpack_from(">H", sb, pb + 67)[0]
            ip_thirds = struct.unpack_from(">H", sb, pb + 84)[0]
        else:
            g = w = l = sv = hits = er = hr = bb = so = ip_thirds = 0
        season_2015 = {
            "g": g, "w": int(w), "l": int(l), "sv": int(sv),
            "hits": int(hits), "er": int(er), "bb": int(bb), "hr": int(hr),
            "so": int(so), "ip_thirds": int(ip_thirds),
            "ip": _fmt_ip(ip_thirds), "era": _fmt_era(er, ip_thirds),
            "whip": _fmt_whip(hits, bb, ip_thirds),
        }
        career_stats = {}
        if has_ct:
            ct_off = ct_start + idx * _D_CAREER_TOTALS_STRIDE
            totals = struct.unpack_from(">18H", sb, ct_off)
            c_ip_thirds = struct.unpack_from(">I", sb, ct_off + 36)[0]
            c_w, c_l, c_sv, c_er, c_so = totals[0], totals[1], totals[5], totals[8], totals[11]
            career_stats = {
                "w": int(c_w), "l": int(c_l), "sv": int(c_sv),
                "er": int(c_er), "so": int(c_so), "ip_thirds": int(c_ip_thirds),
                "ip": _fmt_ip(c_ip_thirds), "era": _fmt_era(c_er, c_ip_thirds),
            }
        return season_2015, career_stats

    g = int(sb[s_base + 0])
    ab = struct.unpack_from(">H", sb, s_base + 1)[0]
    h = struct.unpack_from(">H", sb, s_base + 17)[0]
    doubles = int(sb[s_base + 31])
    triples = int(sb[s_base + 35])
    hr = int(sb[s_base + 39])
    runs = struct.unpack_from(">H", sb, s_base + 49)[0]
    rbi = struct.unpack_from(">H", sb, s_base + 51)[0]
    so = struct.unpack_from(">H", sb, s_base + 61)[0]
    bb = int(sb[s_base + 67])
    hbp = int(sb[s_base + 71])
    sf = int(sb[s_base + 72])
    tb = struct.unpack_from(">H", sb, s_base + 86)[0]
    sb_cnt = int(sb[s_base + 96])
    obp_den = ab + bb + hbp + sf
    obp = _fmt_avg(h + bb + hbp, obp_den)
    slg = _fmt_avg(tb, ab)
    ops_val = int(round((((h + bb + hbp) / obp_den) if obp_den > 0 else 0.0) * 1000.0 + ((tb / ab) if ab > 0 else 0.0) * 1000.0))
    ops = f"{ops_val / 1000.0:.3f}" if ops_val >= 1000 else f".{ops_val:03d}"
    season_2015 = {
        "g": g, "ab": int(ab), "h": int(h), "r": int(runs),
        "doubles": doubles, "triples": triples, "hr": hr,
        "rbi": int(rbi), "sb": sb_cnt, "so": int(so), "bb": bb,
        "hbp": int(hbp), "sf": int(sf), "tb": int(tb),
        "avg": _fmt_avg(h, ab), "obp": obp, "slg": slg, "ops": ops,
    }
    career_stats = {}
    if has_ct:
        ct_off = ct_start + idx * _D_CAREER_TOTALS_STRIDE
        totals = struct.unpack_from(">18H", sb, ct_off)
        c_ab, c_h, c_hr, c_rbi, c_sb, c_so = totals[0], totals[1], totals[4], totals[6], totals[9], totals[14]
        career_stats = {
            "ab": int(c_ab), "h": int(c_h), "hr": int(c_hr),
            "rbi": int(c_rbi), "sb": int(c_sb), "so": int(c_so),
            "avg": _fmt_avg(c_h, c_ab),
        }
    return season_2015, career_stats


def _rarity_from_ovr(ovr):
    if ovr >= 93:
        return 4  # Diamond
    if ovr >= 85:
        return 3  # Gold
    if ovr >= 78:
        return 2  # Silver
    if ovr >= 70:
        return 1  # Bronze
    return 0  # Common


def load_roster_players(zip_path):
    """Parse real MLB 16 players from local live_roster.zip (PLAYERS_PS3.BIN BE59).

    Returns [] cleanly if the archive is absent or uses a synthetic test payload.
    """
    if not zip_path:
        return []
    zp = Path(zip_path)
    if not zp.is_file():
        return []
    try:
        with zipfile.ZipFile(zp, "r") as zf:
            if "roster.dat" not in zf.namelist():
                return []
            raw = zf.read("roster.dat")
    except (OSError, zipfile.BadZipFile):
        return []

    if len(raw) < 12:
        return []
    s1, s2, s3 = struct.unpack_from(">III", raw, 0)
    if 12 + s1 > len(raw):
        return []
    players = raw[12:12 + s1]
    rosters_bin = raw[12 + s1:12 + s1 + s2] if 12 + s1 + s2 <= len(raw) else b""
    stats_bin = raw[12 + s1 + s2:12 + s1 + s2 + s3] if 12 + s1 + s2 + s3 <= len(raw) else b""
    team_map = _parse_roster_team_map(rosters_bin)

    prof_tag = players.find(b"[DATA]PLR_PROFS\x00")
    if prof_tag == -1 or prof_tag + 26 > len(players):
        return []
    prof_cnt = struct.unpack_from(">I", players, prof_tag + 22)[0]
    prof_start = prof_tag + 26
    if prof_start + prof_cnt * _PLR_PROF_STRIDE > len(players):
        return []

    att_tag = players.find(b"PLR_ATT\x00", prof_start)
    if att_tag == -1 or att_tag + 20 > len(players):
        return []
    att_cnt = struct.unpack_from(">I", players, att_tag + 16)[0]
    att_start = att_tag + 20
    if att_cnt < prof_cnt or att_start + prof_cnt * _PLR_ATT_STRIDE > len(players):
        return []

    patt_tag = players.find(b"PLR_PITCH_ATT\x00", att_start)
    patt_cnt = 0
    patt_start = -1
    if patt_tag != -1 and patt_tag + 20 <= len(players):
        patt_cnt = struct.unpack_from(">I", players, patt_tag + 16)[0]
        patt_start = patt_tag + 20

    stats_tables = _extract_stats_tables(stats_bin, prof_cnt)

    def _clamp(v, lo=1, hi=99):
        return max(lo, min(hi, int(v)))

    out = []
    seen_ids = set()
    pitcher_seq = 0
    for i in range(prof_cnt):
        b = prof_start + i * _PLR_PROF_STRIDE
        u0 = struct.unpack_from(">I", players, b)[0]
        u2 = struct.unpack_from(">I", players, b + 8)[0]
        u3 = struct.unpack_from(">I", players, b + 12)[0]
        u4 = struct.unpack_from(">I", players, b + 16)[0]
        sp = struct.unpack_from(">i", players, b + 28)[0]
        pos_code = (sp >> 11) & 0xF
        p_idx = -1
        if pos_code == 0:
            p_idx = pitcher_seq
            pitcher_seq += 1

        first = players[b + 40:b + 56].split(b"\x00", 1)[0].decode("latin1").strip()
        last = players[b + 56:b + 72].split(b"\x00", 1)[0].decode("latin1").strip()
        if not first and not last:
            continue
        if pos_code > 8:
            continue
        online_id = struct.unpack_from(">I", players, b + 109)[0]
        if online_id == 0:
            continue

        player_id = struct.unpack_from(">H", players, b + 32)[0]
        roster_pid = int(player_id) if player_id > 0 else (i + 1)
        if roster_pid in seen_ids:
            continue
        seen_ids.add(roster_pid)

        is_pitcher = (pos_code == 0)
        role_code = (sp >> 8) & 0x7
        role = _ROLE_NAMES.get(role_code, "RP") if is_pitcher else ""
        pos = _POS_NAMES[pos_code]
        jersey = ((u4 >> 25) & 0x7F) or 1
        bats = {0: "R", 1: "L", 2: "S"}.get((u0 >> 7) & 3, "R")
        # Verified on MLB 16 BE59: Kershaw/Sale/Bumgarner/Chapman have bit 21 set in u3.
        throws = "L" if ((u3 >> 21) & 1) else "R"
        weight_lbs = ((u0 >> 23) & 0x1FF) + 100
        height_in = (u0 >> 16) & 0x7F
        age = (u0 >> 9) & 0x7F
        service_years = u2 & 0xFF
        sec_positions = {
            f"secondary_pos_{_POS_NAMES[code].lower()}": bool(pos_code != code and ((u4 >> (11 - code)) & 1))
            for code in range(1, 9)
        }
        in_team_map = (i + 1) in team_map
        team_id = team_map.get(i + 1, 30)
        actionshot_handle = f"{_clean_actionshot_part(last)}_{_clean_actionshot_part(first)}"

        ab = att_start + i * _PLR_ATT_STRIDE
        bat_prc_fly_gb = int(players[ab + 0])
        bat_prc_l_field = int(players[ab + 1])
        bat_prc_r_field = int(players[ab + 2])
        plr_att_20 = [int(v) for v in players[ab + 3:ab + 23]]
        ovr = _clamp(players[ab + 3], 40, 99)
        con_l = _clamp(players[ab + 4], 0, 99)
        con_r = _clamp(players[ab + 5], 0, 99)
        pow_l = _clamp(players[ab + 6], 0, 99)
        pow_r = _clamp(players[ab + 7], 0, 99)
        bat_clutch = _clamp(players[ab + 8], 0, 99)
        bunting = _clamp(players[ab + 9], 0, 99)
        drag_bunt = _clamp(players[ab + 10], 0, 99)
        vision = _clamp(players[ab + 11], 0, 99)
        discipline = _clamp(players[ab + 12], 0, 99)
        durability = _clamp(players[ab + 13], 0, 99)
        speed = _clamp(players[ab + 15], 0, 99)
        br_ability = _clamp(players[ab + 16], 0, 99)
        br_aggr = _clamp(players[ab + 17], 0, 99)
        arm_str = _clamp(players[ab + 18], 0, 99)
        arm_acc = _clamp(players[ab + 19], 0, 99)
        fielding = _clamp(players[ab + 20], 0, 99)
        reaction = _clamp(players[ab + 21], 0, 99)
        blocking = _clamp(players[ab + 22], 0, 99)
        potential = _clamp(players[ab + 1] if players[ab + 1] >= 40 else ovr, 40, 99)
        rarity = _rarity_from_ovr(ovr)

        pitch_types = []
        pitch_controls = []
        pitch_velocities = []
        pitch_breaks = []
        pitch_types_6 = [255] * 6
        pitcher_atts_24 = [0] * 24
        if is_pitcher and patt_start != -1 and 0 <= p_idx < patt_cnt and patt_start + (p_idx + 1) * _PLR_PITCH_ATT_STRIDE <= len(players):
            pb = patt_start + p_idx * _PLR_PITCH_ATT_STRIDE
            pitch_types_6 = [int(v) for v in players[pb:pb + 6]]
            pitcher_atts_24 = [int(v) for v in players[pb + 6:pb + 30]]
            stamina = _clamp(players[pb + 6], 10, 99)
            pit_clutch = _clamp(players[pb + 7], 1, 99)
            h_per_bf = _clamp(players[pb + 8], 1, 99)
            hr_per_bf = _clamp(players[pb + 9], 1, 99)
            k_per_bf = _clamp(players[pb + 10], 1, 99)
            bb_per_bf = _clamp(players[pb + 11], 1, 99)
            for s in range(5):
                pt = int(players[pb + s])
                if pt != 255:
                    pitch_types.append(pt)
                    pitch_controls.append(_clamp(players[pb + 12 + s], 1, 99))
                    pitch_velocities.append(_clamp(players[pb + 18 + s], 1, 99))
                    pitch_breaks.append(_clamp(players[pb + 24 + s], 1, 99))
            control = int(round(sum(pitch_controls) / len(pitch_controls))) if pitch_controls else 60
            velocity = max(pitch_velocities) if pitch_velocities else 60
            movement = max(pitch_breaks) if pitch_breaks else 60
        elif is_pitcher:
            stamina = 80 if role == "SP" else 30
            h_per_bf = _clamp(ovr - 4, 30, 99)
            k_per_bf = _clamp(ovr - 4, 30, 99)
            bb_per_bf = _clamp(ovr - 6, 30, 99)
            hr_per_bf = _clamp(ovr - 5, 30, 99)
            pit_clutch = _clamp(ovr - 2, 30, 99)
            control = _clamp(ovr - 4, 30, 99)
            velocity = _clamp(ovr - 2, 30, 99)
            movement = _clamp(ovr - 4, 30, 99)
        else:
            stamina = 10
            h_per_bf = 20
            k_per_bf = 20
            bb_per_bf = 20
            hr_per_bf = 20
            pit_clutch = 20
            control = 20
            velocity = 20
            movement = 20

        is_legend = (roster_pid in MLB16_LEGEND_TO_TEAM) or (not in_team_map)
        legend_team = MLB16_LEGEND_TO_TEAM.get(roster_pid, team_id if team_id < 30 else 0)
        effective_team_id = legend_team if is_legend else team_id
        effective_orig_team_id = legend_team if is_legend else team_id
        series_id = 10003 if is_legend else 1337  # Legend Series vs Live Series (MLB 16 item_data_client.xml)

        card = {
            "id": roster_pid,
            "item_id": roster_pid,
            "type_id": 0,
            "series_id": series_id,
            "roster_player_id": roster_pid,
            "online_id": int(online_id),
            "name": f"{first} {last}".strip(),
            "first_name": first,
            "last_name": last,
            "position": pos,
            "display_position": role if is_pitcher else pos,
            "role": role,
            "is_pitcher": 1 if is_pitcher else 0,
            "ovr": ovr,
            "rank": ovr,
            "potential": potential,
            "rarity_id": rarity,  # MLB 16 rarities are 0..4 (Common..Diamond)
            "team_id": effective_team_id,
            "mlb_team_id": effective_team_id,
            "original_team_id": effective_orig_team_id,
            "legend_team_id": legend_team if is_legend else -1,
            "actionshot_handle": actionshot_handle,
            "actionshot_id": roster_pid,
            "has_actionshot": True,
            "i_am_legend": is_legend,
            "jersey_number": jersey,
            "age": age,
            "height": height_in,
            "weight": weight_lbs,
            "service_years": service_years,
            **sec_positions,
            "bats": bats,
            "throws": throws,
            "contact_right": con_r,
            "contact_left": con_l,
            "power_right": pow_r,
            "power_left": pow_l,
            "batting_clutch": bat_clutch,
            "bunting_ability": bunting,
            "drag_bunting_ability": drag_bunt,
            "plate_vision": vision,
            "plate_discipline": discipline,
            "durability": durability,
            "speed": speed,
            "baserunning_ability": br_ability,
            "baserunning_aggression": br_aggr,
            "arm_strength": arm_str,
            "arm_accuracy": arm_acc,
            "fielding_ability": fielding,
            "reaction_time": reaction,
            "blocking": blocking,
            "stamina": stamina,
            "hits_per_bf": h_per_bf,
            "k_per_bf": k_per_bf,
            "bb_per_bf": bb_per_bf,
            "hr_per_bf": hr_per_bf,
            "pitching_clutch": pit_clutch,
            "control": control,
            "velocity": velocity,
            "movement": movement,
            "pitch_types": pitch_types,
            "pitch_controls": pitch_controls,
            "pitch_velocities": pitch_velocities,
            "pitch_breaks": pitch_breaks,
            "bat_prc_fly_gb": bat_prc_fly_gb,
            "bat_prc_l_field": bat_prc_l_field,
            "bat_prc_r_field": bat_prc_r_field,
            "plr_att_20": plr_att_20,
            "pitch_types_6": pitch_types_6,
            "pitcher_atts_24": pitcher_atts_24,
            "sell_price": {0: 5, 1: 25, 2: 100, 3: 1000, 4: 5000}.get(rarity, 25),
        }
        prior_season, career_stats = _player_historical_stats(stats_tables, i, p_idx, is_pitcher)
        if prior_season:
            card["season_2015"] = prior_season
            card["season_2014"] = prior_season  # compat alias for shared DD serializers
        if career_stats:
            card["career_stats"] = career_stats
        out.append(card)
    return out


class RosterStore:
    def __init__(self, source_dir=None):
        self.source_dir = Path(source_dir).resolve() if source_dir else None
        self.files = {}
        self._players = None
        if self.source_dir and self.source_dir.is_dir():
            self.scan()

    def scan(self):
        self.files.clear()
        self._players = None
        if not self.source_dir or not self.source_dir.is_dir():
            return
        for entry in sorted(self.source_dir.iterdir()):
            if not entry.is_file():
                continue
            digest = hashlib.md5(entry.read_bytes()).hexdigest()
            self.files[entry.name] = {
                "path": entry,
                "name": entry.name,
                "size": entry.stat().st_size,
                "md5": digest,
            }

    def load_players(self):
        """Return cached list of real MLB 16 players from local live_roster.zip."""
        if self._players is None:
            info = self._pick_live_roster()
            self._players = load_roster_players(info["path"]) if info else []
        return self._players

    def get_file(self, name):
        safe_name = Path(name).name
        if safe_name != name:
            return None
        return self.files.get(safe_name)

    def _pick_live_roster(self):
        if "live_roster.zip" in self.files:
            return self.files["live_roster.zip"]
        for name, info in self.files.items():
            if name.lower().endswith(".zip") and "retire" not in name.lower():
                return info
        for name, info in self.files.items():
            if not name.lower().endswith(".xml") and "retire" not in name.lower():
                return info
        return None

    def _pick_retirement(self):
        if "retirements.xml" in self.files:
            return self.files["retirements.xml"]
        for name, info in self.files.items():
            if "retire" in name.lower():
                return info
        return None

    def manifest_xml(self, base_url, kind="latest"):
        if kind == "retirement":
            info = self._pick_retirement()
            if info is None:
                return ""
            return elem("content_update", {
                "uuid": str(uuid.UUID(info["md5"])),
                "content_url": f"{base_url.rstrip('/')}/content/{info['name']}",
            })

        info = self._pick_live_roster()
        if info is None:
            return ""
        return elem("content_update", {
            "id": 1,
            "name": "MLB 16 Local Live Roster",
            "description": "Local disc roster pack (BCUS01089)",
            "uuid": str(uuid.UUID(info["md5"])),
            "created_at": "2016-03-29T00:00:00-07:00",
            "data_md5": info["md5"],
            "content_url": f"{base_url.rstrip('/')}/content/{info['name']}",
        })
