"""Persistent local Diamond Dynasty state for MLB 16: The Show (BCUS01089).

Modeled on ChronoRixun's show20-pc/server/dd.py: one JSON file per --profile,
safe atomic saves, starter 25-man squad, pack opening, team/uniform/logo
editing, and CPU game settlement.
"""

import base64
import copy
import datetime
import hashlib
import json
import os
import random
import re
import struct
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from xml.sax.saxutils import quoteattr
import zlib
from pathlib import Path

from rosters import MLB16_TEAM_LEGENDS
from xml_proto import bounded_int, elem, xml_text

PROFILE_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
_PROFILE_SAVE_LOCK = threading.RLock()
TEAM_ID = 10001
DD_PLAYER_ID = 99001
DD_PLAYER_ROSTER_ID = -1
ARENA_PLAYERS_MAX_TOTAL = 64
_DEFAULT_DD_PITCH_TYPES = (0, 3, 6, 8, 12)
DEFAULT_STUBS = 5000
DEFAULT_TICKETS = 100

# Maps arena_team.upload_creation "creation_type" strings (from EBOOT 0x0107F2A0)
# to the 9 logo slots served at /arena_teams_data/<team_id>/logo<slot>.bin.
CREATION_TYPE_TO_SLOT = {
    "MAIN LOGO": "0",
    "TEAM MAIN LOGO": "0",
    "JERSEY HOME": "1",
    "HOME JERSEY LOGO": "1",
    "HAT HOME": "2",
    "HOME CAP LOGO": "2",
    "HELMET HOME": "3",
    "HOME HELMET LOGO": "3",
    "JACKET HOME": "4",
    "HOME JACKET LOGO": "4",
    "JERSEY AWAY": "5",
    "AWAY JERSEY LOGO": "5",
    "HAT AWAY": "6",
    "AWAY CAP LOGO": "6",
    "HELMET AWAY": "7",
    "AWAY HELMET LOGO": "7",
    "JACKET AWAY": "8",
    "AWAY JACKET LOGO": "8",
}

_DEFAULT_LOGO_GROUP = bytes.fromhex("ffff00000000010001000000000000000000008080ff0000")
_EMPTY_LOGO_LAYER = bytes.fromhex("ffff000000000100010000000000000000000000ffff0000")
_DEFAULT_LOGO_SLOTS = frozenset({"0", "1", "2", "5", "6"})


def _clamp_u8(value, default=0):
    try:
        num = int(value)
    except (TypeError, ValueError):
        num = int(default)
    return max(0, min(255, num))


def _resolve_logo_slot(params, fname=None, default="0"):
    if fname is not None:
        m = re.search(r"(\d+)", str(fname))
        if m:
            return m.group(1)
    ct = str((params or {}).get("creation_type", "") or "").strip().upper()
    if ct in CREATION_TYPE_TO_SLOT:
        return CREATION_TYPE_TO_SLOT[ct]
    if ct.isdigit() and 0 <= int(ct) <= 8:
        return str(int(ct))
    return str(bounded_int((params or {}).get("logo_id", (params or {}).get("slot", default)), int(default), 0, 8))


def _decode_b64_param(raw_val):
    if not raw_val:
        return None
    cleaned = re.sub(r"[\r\n\t]+", "", str(raw_val)).replace(" ", "+")
    if not cleaned:
        return None
    pad = (-len(cleaned)) % 4
    if pad:
        cleaned += "=" * pad
    try:
        decoded = base64.b64decode(cleaned, validate=True)
    except Exception:
        return None
    return decoded if decoded else None


def build_default_logo_bin(team):
    """Build a valid zlib-compressed 36,084-byte (0x8CF4) starter DD LogoData blob.

    The Logo Editor canvas is 2000x2000 world units, scale is signed int16 * (1/256),
    and base shape diameter is ~22 world units (0x007E7024), so 0x4800 (~72.0) spans
    ~79% of the canvas (~405x405 px on 512x512 textures).
    """
    t = team or {}
    p_h = _clamp_u8(t.get("primary_hue", 149), 149)
    p_s = _clamp_u8(t.get("primary_saturation", 204), 204)
    p_v = _clamp_u8(t.get("primary_brightness", 166), 166)
    s_h = _clamp_u8(t.get("secondary_hue", 0), 0)
    s_s = _clamp_u8(t.get("secondary_saturation", 0), 0)
    s_v = _clamp_u8(t.get("secondary_brightness", 242), 242)
    t_h = _clamp_u8(t.get("tertiary_hue", 25), 25)
    t_s = _clamp_u8(t.get("tertiary_saturation", 230), 230)
    t_v = _clamp_u8(t.get("tertiary_brightness", 217), 217)

    layer_outer = struct.pack(
        ">HhhHHhhhhBBBBBB",
        0, 0, 0, 0x4800, 0x4800, 0, 0, 0, 0,
        p_h, p_s, p_v, 0xFF, 0, 0,
    )
    layer_middle = struct.pack(
        ">HhhHHhhhhBBBBBB",
        0, 0, 0, 0x3800, 0x3800, 0, 0, 0, 0,
        s_h, s_s, s_v, 0xFF, 0, 0,
    )
    layer_inner = struct.pack(
        ">HhhHHhhhhBBBBBB",
        0, 0, 0, 0x2600, 0x2600, 0, 0, 0, 0,
        t_h, t_s, t_v, 0xFF, 0, 0,
    )
    header = (
        struct.pack(">IIIIIII", 0x54, 0x18, 0x3E8, 0x1F4, 0x0F, 0x2C0, 0xFFFFFFFF)
        + struct.pack(">II", 3, 0)
        + _DEFAULT_LOGO_GROUP
        + (b"\x00" * 24)
    )
    raw = header + layer_outer + layer_middle + layer_inner + (_EMPTY_LOGO_LAYER * 997) + (_DEFAULT_LOGO_GROUP * 500)
    return zlib.compress(raw)

GROUP_SIZES = {
    "lineup": 9,
    "bench": 5,
    "starters": 5,
    "relief": 7,
}

POSITIONS = ("P", "C", "1B", "2B", "3B", "SS", "LF", "CF", "RF", "DH")

POSITION_CODE = {
    "P": 0, "SP": 0, "RP": 0, "CP": 0,
    "C": 1, "1B": 2, "2B": 3, "3B": 4, "SS": 5, "LF": 6, "CF": 7, "RF": 8,
    "DH": 2, "IF": 3, "OF": 7,
}

SQUAD_POS_FILTERS = ("SP", "RP", "CP", "C", "1B", "2B", "3B", "SS", "LF", "CF", "RF")
SQUAD_POS_FILTER_INDEX = {name: idx for idx, name in enumerate(SQUAD_POS_FILTERS)}
_RP_ROLES = frozenset({"RP", "LRP", "MRP", "SU", "MR", "LR"})

HAND_CODE = {"R": 0, "L": 1, "S": 2, "0": 0, "1": 1, "2": 2}

_RELIEF_SLOT_MAP = (
    (5, 0),  # idx 0 -> LRP
    (4, 0),  # idx 1 -> MRP
    (4, 1),  # idx 2 -> MRP
    (4, 2),  # idx 3 -> MRP
    (3, 0),  # idx 4 -> SU
    (3, 1),  # idx 5 -> SU
    (2, 0),  # idx 6 -> CP
)

_RELIEF_DISPLAY_ORDERS = ("LRP", "MRP", "MRP", "MRP", "SU", "SU", "CP")

AUDIO_TEAM_NAMES = (
    "Legends", "Aces", "Blaze", "Comets", "Dragons",
    "Eagles", "Falcons", "Giants", "Hawks", "Knights",
    "Lions", "Meteors", "Ninjas", "Outlaws", "Panthers",
    "Raptors", "Sharks", "Titans", "Vipers", "Wolves",
)

AUDIO_LOCATIONS = (
    "Atlanta", "Boston", "Chicago", "Dallas", "Denver",
    "Detroit", "Houston", "Miami", "New York", "Orlando",
    "Phoenix", "Portland", "San Diego", "Seattle", "Tampa",
    "Toronto", "Austin", "Charlotte", "Nashville", "St. Louis",
)

# Official pack catalog IDs from BCUS01089 item_data.xml (type_id=4).
SHOP_PACKS = (
    {
        "id": 10081,
        "item_id": 10081,
        "type_id": 4,
        "name": "Standard Pack",
        "cost": 1000,
        "display_cost": "1,000",
        "display_value": "1 Pack",
        "sku": "PACK_STD",
        "texture_name": "16_standardpack",
        "description": "Standard Pack: Contains 6 Player Cards and 2 Items that could be Equipment or Sponsorships.",
    },
    {
        "id": 10142,
        "item_id": 10142,
        "type_id": 4,
        "name": "Position Players Pack",
        "cost": 1500,
        "display_cost": "1,500",
        "display_value": "1 Pack",
        "sku": "PACK_POS",
        "texture_name": "16_positionpack",
        "description": "Position Players Pack: Contains 6 Position Player Cards and 2 Items that could be Equipment or Sponsorships.",
    },
    {
        "id": 10143,
        "item_id": 10143,
        "type_id": 4,
        "name": "Pitchers Pack",
        "cost": 1500,
        "display_cost": "1,500",
        "display_value": "1 Pack",
        "sku": "PACK_PIT",
        "texture_name": "16_pitcherspack",
        "description": "Pitchers Pack: Contains 6 Pitcher Cards and 2 Items that could be Equipment or Sponsorships.",
    },
)

SHOP_PACK_BY_ID = {p["id"]: p for p in SHOP_PACKS}
SHOP_PACK_BY_SKU = {p["sku"].upper(): p for p in SHOP_PACKS}

_CATALOG_CACHE = {}
_ITEM_META_CACHE = {}
_ITEM_META_TAGS = ("types", "serieses", "brands", "rarities", "slot_types", "specials", "attribute_types", "partnership_bonuses")
_MLB_TEAM_RATINGS_CACHE = {}

# Play vs CPU difficulty tiers (index 0..4 maps to in-game difficulties 1..5).
VSCPU_SKILL_LEVELS = (
    {"name": "Rookie",       "common": 65, "bronze": 25, "silver": 8,  "gold": 2,  "diamond": 0},
    {"name": "Veteran",      "common": 50, "bronze": 32, "silver": 13, "gold": 4,  "diamond": 1},
    {"name": "All-Star",     "common": 35, "bronze": 35, "silver": 20, "gold": 8,  "diamond": 2},
    {"name": "Hall of Fame", "common": 20, "bronze": 35, "silver": 28, "gold": 13, "diamond": 4},
    {"name": "Legend",       "common": 10, "bronze": 28, "silver": 32, "gold": 22, "diamond": 8},
)

# All 30 MLB teams in exact D_TEAM_PROF index order (0..29) with 2014 team results.
MLB_VSCPU_TEAMS = (
    # (team_id, abbr, division, wins, losses, avg, era)
    (0,  "BAL", "AL East",    96, 66, ".256", "3.43"),
    (1,  "BOS", "AL East",    71, 91, ".244", "4.01"),
    (2,  "NYY", "AL East",    84, 78, ".245", "3.75"),
    (3,  "TB",  "AL East",    77, 85, ".247", "3.56"),
    (4,  "TOR", "AL East",    83, 79, ".259", "4.00"),
    (5,  "CWS", "AL Central", 73, 89, ".253", "4.29"),
    (6,  "CLE", "AL Central", 85, 77, ".253", "3.56"),
    (7,  "DET", "AL Central", 90, 72, ".277", "4.01"),
    (8,  "KC",  "AL Central", 89, 73, ".263", "3.51"),
    (9,  "MIN", "AL Central", 70, 92, ".254", "4.57"),
    (10, "LAA", "AL West",    98, 64, ".259", "3.58"),
    (11, "OAK", "AL West",    88, 74, ".244", "3.22"),
    (12, "SEA", "AL West",    87, 75, ".244", "3.17"),
    (13, "TEX", "AL West",    67, 95, ".256", "4.49"),
    (14, "HOU", "AL West",    70, 92, ".242", "4.11"),
    (15, "ATL", "NL East",    79, 83, ".241", "3.38"),
    (16, "MIA", "NL East",    77, 85, ".253", "3.78"),
    (17, "WSH", "NL East",    96, 66, ".253", "3.03"),
    (18, "NYM", "NL East",    79, 83, ".239", "3.49"),
    (19, "PHI", "NL East",    73, 89, ".242", "3.76"),
    (20, "CHC", "NL Central", 73, 89, ".239", "3.91"),
    (21, "CIN", "NL Central", 76, 86, ".238", "3.59"),
    (22, "MIL", "NL Central", 82, 80, ".250", "3.67"),
    (23, "PIT", "NL Central", 88, 74, ".259", "3.47"),
    (24, "STL", "NL Central", 90, 72, ".253", "3.50"),
    (25, "ARI", "NL West",    64, 98, ".248", "4.26"),
    (26, "COL", "NL West",    66, 96, ".276", "4.84"),
    (27, "LAD", "NL West",    94, 68, ".265", "3.40"),
    (28, "SD",  "NL West",    77, 85, ".226", "3.27"),
    (29, "SF",  "NL West",    88, 74, ".255", "3.50"),
)

MLB_VSCPU_BY_ID = {row[0]: row for row in MLB_VSCPU_TEAMS}

# Standard (h_deg 0..360, s_pct 0..100, v_pct 0..100) -> MLB 16 PS3 unsigned byte HSV (0..255).
def _hsv_to_ps3(h_deg, s_pct, v_pct):
    return (
        max(0, min(255, int(round(float(h_deg) * 255.0 / 360.0)))),
        max(0, min(255, int(round(float(s_pct) * 255.0 / 100.0)))),
        max(0, min(255, int(round(float(v_pct) * 255.0 / 100.0)))),
    )


# Exact CDataArena <attribute_names> table keys from BCUS01089 EBOOT.elf (0x10A6BD8 & 0x10A6B78).
# func_0072A360 parses `|`-separated fields; array fields use `,`-separated uint8s (func_0073D4E8).
ARENA_ATTRIBUTE_NAMES = (
    "ovr",
    "BAT_PRC_FLY_GB",
    "BAT_PRC_L_FIELD",
    "BAT_PRC_R_FIELD",
    "PLR_ATTRIBUTES",
    "PITCH_TYPES",
    "PITCHER_ATTS",
)

_PITCH_ROLE_CODE = {"SP": 0, "RP": 1, "CP": 2}
_ATTR_SYNC_FIELDS = (
    "potential", "contact_left", "contact_right", "power_left", "power_right",
    "batting_clutch", "bunting_ability", "drag_bunting_ability",
    "plate_vision", "plate_discipline", "durability",
    "speed", "baserunning_ability", "baserunning_aggression",
    "arm_strength", "arm_accuracy", "fielding_ability", "reaction_time", "blocking",
    "stamina", "hits_per_bf", "k_per_bf", "bb_per_bf", "hr_per_bf",
    "pitching_clutch", "control", "velocity", "movement",
    "bat_prc_fly_gb", "bat_prc_l_field", "bat_prc_r_field",
)
_ATTR_LIST_SYNC_FIELDS = (
    "pitch_types", "pitch_controls", "pitch_velocities", "pitch_breaks",
    "plr_att_20", "pitch_types_6", "pitcher_atts_24",
)
_BIO_INT_SYNC_FIELDS = ("age", "height", "weight", "service_years", "series_id")
_BIO_BOOL_SYNC_FIELDS = (
    "secondary_pos_c", "secondary_pos_1b", "secondary_pos_2b", "secondary_pos_3b",
    "secondary_pos_ss", "secondary_pos_lf", "secondary_pos_cf", "secondary_pos_rf",
)

_TIER_ABBREV_MAP = {
    "Spring Training": "ST",
    "Regular Season": "RS",
    "Division Series": "DS",
    "Championship": "CS",
    "World Series": "WS",
}

_MARKET_MAIN_FILTERS = (
    ("MLB Players", "MLB_PLAYER"),
    ("Equipment", "EQUIPMENT"),
    ("Sponsorships", "SPONSORSHIP"),
    ("Stadiums", "STADIUM"),
    ("Packs", "PACK"),
)

_TEAM_ABBR_BY_ID = {row[0]: row[1] for row in MLB_VSCPU_TEAMS}

# MLB team metadata in exact D_TEAM_PROF index order (0..29):
# (location, name, primary_hsv_deg, secondary_hsv_deg, tertiary_hsv_deg)
MLB_TEAM_META = (
    ("Baltimore",     "Orioles",      (24, 95, 88),  (0, 0, 12),    (0, 0, 95)),
    ("Boston",        "Red Sox",      (352, 85, 74), (218, 70, 32), (0, 0, 95)),
    ("New York",      "Yankees",      (218, 65, 28), (0, 0, 95),    (0, 0, 75)),
    ("Tampa Bay",     "Rays",         (215, 75, 36), (205, 65, 78), (48, 90, 90)),
    ("Toronto",       "Blue Jays",    (212, 88, 68), (220, 70, 32), (355, 85, 78)),
    ("Chicago",       "White Sox",    (0, 0, 15),    (0, 0, 78),    (0, 0, 95)),
    ("Cleveland",     "Indians",      (220, 75, 34), (352, 86, 78), (0, 0, 95)),
    ("Detroit",       "Tigers",       (216, 75, 30), (24, 92, 88),  (0, 0, 95)),
    ("Kansas City",   "Royals",       (216, 86, 65), (44, 65, 75),  (0, 0, 95)),
    ("Minnesota",     "Twins",        (218, 74, 34), (350, 82, 74), (0, 0, 95)),
    ("Los Angeles",   "Angels",       (352, 88, 74), (218, 70, 32), (0, 0, 95)),
    ("Oakland",       "Athletics",    (150, 82, 38), (45, 92, 90),  (0, 0, 95)),
    ("Seattle",       "Mariners",     (216, 76, 32), (176, 80, 52), (0, 0, 78)),
    ("Texas",         "Rangers",      (216, 86, 60), (354, 86, 78), (0, 0, 95)),
    ("Houston",       "Astros",       (216, 78, 34), (22, 92, 88),  (0, 0, 95)),
    ("Atlanta",       "Braves",       (218, 76, 34), (352, 86, 76), (0, 0, 95)),
    ("Miami",         "Marlins",      (12, 88, 88),  (0, 0, 15),    (195, 85, 78)),
    ("Washington",    "Nationals",    (354, 88, 74), (218, 74, 36), (0, 0, 95)),
    ("New York",      "Mets",         (214, 88, 62), (20, 92, 88),  (0, 0, 95)),
    ("Philadelphia",  "Phillies",     (352, 88, 78), (214, 82, 58), (0, 0, 95)),
    ("Chicago",       "Cubs",         (216, 88, 62), (354, 86, 78), (0, 0, 95)),
    ("Cincinnati",    "Reds",         (354, 88, 78), (0, 0, 15),    (0, 0, 95)),
    ("Milwaukee",     "Brewers",      (218, 76, 36), (42, 65, 72),  (0, 0, 95)),
    ("Pittsburgh",    "Pirates",      (0, 0, 14),    (46, 94, 92),  (0, 0, 95)),
    ("St. Louis",     "Cardinals",    (352, 88, 76), (218, 74, 34), (48, 88, 90)),
    ("Arizona",       "Diamondbacks", (352, 80, 62), (0, 0, 15),    (36, 42, 78)),
    ("Colorado",      "Rockies",      (266, 65, 52), (0, 0, 15),    (0, 0, 80)),
    ("Los Angeles",   "Dodgers",      (214, 88, 64), (0, 0, 95),    (354, 85, 78)),
    ("San Diego",     "Padres",       (216, 76, 34), (0, 0, 95),    (42, 55, 78)),
    ("San Francisco", "Giants",       (18, 92, 88),  (0, 0, 15),    (40, 35, 86)),
)

_MLB_ROSTER_CACHE = {}

# Curated Extra Innings CPU DD opponents (IDs 20001..20006).
XI_CPU_TEAMS = (
    {
        "team_id": 20001, "player_id": 20001,
        "team_name": "Aces", "team_location": "Emerald City", "abbreviation": "EMC",
        "team_user": "CPU_EmeraldAces", "team_tier": "Spring Training", "team_rating": 1280,
        "wins": 14, "losses": 10, "team_avg": ".262", "team_era": "3.65",
        "stadium_id": 1, "target_ovr": (68, 78),
        "primary_hue": 145, "primary_saturation": 75, "primary_brightness": 55,
        "secondary_hue": 0, "secondary_saturation": 0, "secondary_brightness": 95,
        "tertiary_hue": 45, "tertiary_saturation": 85, "tertiary_brightness": 85,
    },
    {
        "team_id": 20002, "player_id": 20002,
        "team_name": "Comets", "team_location": "Harbor", "abbreviation": "HBR",
        "team_user": "CPU_HarborComets", "team_tier": "Regular Season", "team_rating": 1410,
        "wins": 22, "losses": 14, "team_avg": ".271", "team_era": "3.42",
        "stadium_id": 2, "target_ovr": (73, 83),
        "primary_hue": 215, "primary_saturation": 85, "primary_brightness": 60,
        "secondary_hue": 30, "secondary_saturation": 90, "secondary_brightness": 90,
        "tertiary_hue": 0, "tertiary_saturation": 0, "tertiary_brightness": 95,
    },
    {
        "team_id": 20003, "player_id": 20003,
        "team_name": "Knights", "team_location": "Steel City", "abbreviation": "STC",
        "team_user": "CPU_SteelKnights", "team_tier": "Division Series", "team_rating": 1525,
        "wins": 31, "losses": 18, "team_avg": ".279", "team_era": "3.18",
        "stadium_id": 3, "target_ovr": (77, 87),
        "primary_hue": 48, "primary_saturation": 95, "primary_brightness": 85,
        "secondary_hue": 0, "secondary_saturation": 0, "secondary_brightness": 15,
        "tertiary_hue": 0, "tertiary_saturation": 0, "tertiary_brightness": 90,
    },
    {
        "team_id": 20004, "player_id": 20004,
        "team_name": "Titans", "team_location": "Metro", "abbreviation": "MTR",
        "team_user": "CPU_MetroTitans", "team_tier": "Championship", "team_rating": 1640,
        "wins": 42, "losses": 21, "team_avg": ".288", "team_era": "2.95",
        "stadium_id": 1, "target_ovr": (81, 91),
        "primary_hue": 355, "primary_saturation": 82, "primary_brightness": 68,
        "secondary_hue": 220, "secondary_saturation": 70, "secondary_brightness": 35,
        "tertiary_hue": 0, "tertiary_saturation": 0, "tertiary_brightness": 95,
    },
    {
        "team_id": 20005, "player_id": 20005,
        "team_name": "Vipers", "team_location": "Desert", "abbreviation": "DSR",
        "team_user": "CPU_DesertVipers", "team_tier": "World Series", "team_rating": 1765,
        "wins": 55, "losses": 22, "team_avg": ".294", "team_era": "2.74",
        "stadium_id": 2, "target_ovr": (85, 95),
        "primary_hue": 280, "primary_saturation": 70, "primary_brightness": 55,
        "secondary_hue": 15, "secondary_saturation": 85, "secondary_brightness": 80,
        "tertiary_hue": 0, "tertiary_saturation": 0, "tertiary_brightness": 95,
    },
    {
        "team_id": 20006, "player_id": 20006,
        "team_name": "Legends", "team_location": "Diamond", "abbreviation": "DMD",
        "team_user": "CPU_DiamondLegends", "team_tier": "World Series", "team_rating": 1890,
        "wins": 68, "losses": 19, "team_avg": ".305", "team_era": "2.48",
        "stadium_id": 3, "target_ovr": (88, 99),
        "primary_hue": 200, "primary_saturation": 88, "primary_brightness": 78,
        "secondary_hue": 225, "secondary_saturation": 75, "secondary_brightness": 30,
        "tertiary_hue": 45, "tertiary_saturation": 95, "tertiary_brightness": 92,
    },
)

XI_CPU_TEAM_BY_ID = {t["team_id"]: t for t in XI_CPU_TEAMS}
_XI_ROSTER_CACHE = {}


EQUIPMENT_ATTR_MAP = {
    0: ("ovr",),
    1: ("contact_left", "contact_right"),
    3: ("power_left", "power_right"),
    5: ("batting_clutch",),
    6: ("bunting_ability",),
    7: ("drag_bunting_ability",),
    8: ("plate_vision",),
    9: ("plate_discipline",),
    10: ("potential",),
    11: ("durability",),
    12: ("speed",),
    13: ("baserunning_ability",),
    14: ("baserunning_aggression",),
    15: ("arm_strength",),
    16: ("arm_accuracy",),
    17: ("fielding_ability",),
    18: ("reaction_time",),
    19: ("blocking",),
    20: ("stamina",),
    21: ("pitching_clutch",),
    22: ("hits_per_bf",),
    23: ("hr_per_bf",),
    24: ("k_per_bf",),
    25: ("bb_per_bf",),
}

_DD_BASE_ATTR_KEYS = (
    "ovr", "potential",
    "contact_left", "contact_right", "power_left", "power_right",
    "batting_clutch", "bunting_ability", "drag_bunting_ability",
    "plate_vision", "plate_discipline", "durability",
    "speed", "baserunning_ability", "baserunning_aggression",
    "arm_strength", "arm_accuracy", "fielding_ability", "reaction_time", "blocking",
    "stamina", "pitching_clutch", "hits_per_bf", "hr_per_bf", "k_per_bf", "bb_per_bf",
    "control", "velocity", "movement",
)


def _safe_int_attr(raw, default=-1):
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        return default


_BUILTIN_MLB16_STADIUMS = [{'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '1992',
  'capacity': 48876,
  'description': ' ',
  'elevation': 20,
  'grass_id': 1,
  'id': 10085,
  'is_official': 'True',
  'item_id': 10085,
  'name': 'Oriole Park^e^',
  'quantity': 1,
  'rarity_id': 2,
  'raw_attrs': {'built': '1992',
                'capacity': '48876',
                'description': ' ',
                'elevation': '20',
                'grass_id': '1',
                'id': '10085',
                'mlb_com_id': '2',
                'name': 'Oriole Park^e^',
                'rarity_id': '2',
                'stadium_id': '0',
                'stadium_type_id': '0',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 0,
  'stadium_type_id': 0,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '1912',
  'capacity': 37402,
  'description': ' ',
  'elevation': 21,
  'grass_id': 1,
  'id': 10086,
  'is_official': 'True',
  'item_id': 10086,
  'name': 'Fenway Park^e^',
  'quantity': 1,
  'rarity_id': 2,
  'raw_attrs': {'built': '1912',
                'capacity': '37402',
                'description': ' ',
                'elevation': '21',
                'grass_id': '1',
                'id': '10086',
                'mlb_com_id': '3',
                'name': 'Fenway Park^e^',
                'rarity_id': '2',
                'stadium_id': '1',
                'stadium_type_id': '0',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 1,
  'stadium_type_id': 0,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '2009',
  'capacity': 52325,
  'description': ' ',
  'elevation': 55,
  'grass_id': 1,
  'id': 10087,
  'is_official': 'True',
  'item_id': 10087,
  'name': 'Yankee Stadium^e^',
  'quantity': 1,
  'rarity_id': 2,
  'raw_attrs': {'built': '2009',
                'capacity': '52325',
                'description': ' ',
                'elevation': '55',
                'grass_id': '1',
                'id': '10087',
                'mlb_com_id': '3313',
                'name': 'Yankee Stadium^e^',
                'rarity_id': '2',
                'stadium_id': '2',
                'stadium_type_id': '0',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 2,
  'stadium_type_id': 0,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '1990',
  'capacity': 36973,
  'description': ' ',
  'elevation': 15,
  'grass_id': 0,
  'id': 10088,
  'is_official': 'True',
  'item_id': 10088,
  'name': 'Tropicana Field^e^',
  'quantity': 1,
  'rarity_id': 2,
  'raw_attrs': {'built': '1990',
                'capacity': '36973',
                'description': ' ',
                'elevation': '15',
                'grass_id': '0',
                'id': '10088',
                'mlb_com_id': '12',
                'name': 'Tropicana Field^e^',
                'rarity_id': '2',
                'stadium_id': '3',
                'stadium_type_id': '0',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 3,
  'stadium_type_id': 0,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '1989',
  'capacity': 49539,
  'description': ' ',
  'elevation': 300,
  'grass_id': 0,
  'id': 10089,
  'is_official': 'True',
  'item_id': 10089,
  'name': 'Rogers Centre^e^',
  'quantity': 1,
  'rarity_id': 2,
  'raw_attrs': {'built': '1989',
                'capacity': '49539',
                'description': ' ',
                'elevation': '300',
                'grass_id': '0',
                'id': '10089',
                'mlb_com_id': '14',
                'name': 'Rogers Centre^e^',
                'rarity_id': '2',
                'stadium_id': '4',
                'stadium_type_id': '0',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 4,
  'stadium_type_id': 0,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '1991',
  'capacity': 40615,
  'description': ' ',
  'elevation': 595,
  'grass_id': 1,
  'id': 10090,
  'is_official': 'True',
  'item_id': 10090,
  'name': 'U.S. Cellular Field^e^',
  'quantity': 1,
  'rarity_id': 2,
  'raw_attrs': {'built': '1991',
                'capacity': '40615',
                'description': ' ',
                'elevation': '595',
                'grass_id': '1',
                'id': '10090',
                'mlb_com_id': '4',
                'name': 'U.S. Cellular Field^e^',
                'rarity_id': '2',
                'stadium_id': '5',
                'stadium_type_id': '0',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 5,
  'stadium_type_id': 0,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '1994',
  'capacity': 45199,
  'description': ' ',
  'elevation': 660,
  'grass_id': 1,
  'id': 10091,
  'is_official': 'True',
  'item_id': 10091,
  'name': 'Progressive Field^e^',
  'quantity': 1,
  'rarity_id': 2,
  'raw_attrs': {'built': '1994',
                'capacity': '45199',
                'description': ' ',
                'elevation': '660',
                'grass_id': '1',
                'id': '10091',
                'mlb_com_id': '5',
                'name': 'Progressive Field^e^',
                'rarity_id': '2',
                'stadium_id': '6',
                'stadium_type_id': '0',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 6,
  'stadium_type_id': 0,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '2000',
  'capacity': 45010,
  'description': ' ',
  'elevation': 585,
  'grass_id': 1,
  'id': 10092,
  'is_official': 'True',
  'item_id': 10092,
  'name': 'Comerica Park^e^',
  'quantity': 1,
  'rarity_id': 2,
  'raw_attrs': {'built': '2000',
                'capacity': '45010',
                'description': ' ',
                'elevation': '585',
                'grass_id': '1',
                'id': '10092',
                'mlb_com_id': '2394',
                'name': 'Comerica Park^e^',
                'rarity_id': '2',
                'stadium_id': '7',
                'stadium_type_id': '0',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 7,
  'stadium_type_id': 0,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '1973',
  'capacity': 39000,
  'description': ' ',
  'elevation': 750,
  'grass_id': 1,
  'id': 10093,
  'is_official': 'True',
  'item_id': 10093,
  'name': 'Kauffman Stadium^e^',
  'quantity': 1,
  'rarity_id': 2,
  'raw_attrs': {'built': '1973',
                'capacity': '39000',
                'description': ' ',
                'elevation': '750',
                'grass_id': '1',
                'id': '10093',
                'mlb_com_id': '7',
                'name': 'Kauffman Stadium^e^',
                'rarity_id': '2',
                'stadium_id': '8',
                'stadium_type_id': '0',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 8,
  'stadium_type_id': 0,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '2010',
  'capacity': 42035,
  'description': ' ',
  'elevation': 815,
  'grass_id': 1,
  'id': 10094,
  'is_official': 'True',
  'item_id': 10094,
  'name': 'Target Field^e^',
  'quantity': 1,
  'rarity_id': 2,
  'raw_attrs': {'built': '2010',
                'capacity': '42035',
                'description': ' ',
                'elevation': '815',
                'grass_id': '1',
                'id': '10094',
                'mlb_com_id': '3312',
                'name': 'Target Field^e^',
                'rarity_id': '2',
                'stadium_id': '9',
                'stadium_type_id': '0',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 9,
  'stadium_type_id': 0,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '1966',
  'capacity': 45050,
  'description': ' ',
  'elevation': 160,
  'grass_id': 1,
  'id': 10095,
  'is_official': 'True',
  'item_id': 10095,
  'name': 'Angel Stadium of Anaheim^e^',
  'quantity': 1,
  'rarity_id': 2,
  'raw_attrs': {'built': '1966',
                'capacity': '45050',
                'description': ' ',
                'elevation': '160',
                'grass_id': '1',
                'id': '10095',
                'mlb_com_id': '1',
                'name': 'Angel Stadium of Anaheim^e^',
                'rarity_id': '2',
                'stadium_id': '10',
                'stadium_type_id': '0',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 10,
  'stadium_type_id': 0,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '1966',
  'capacity': 35067,
  'description': ' ',
  'elevation': 25,
  'grass_id': 1,
  'id': 10096,
  'is_official': 'True',
  'item_id': 10096,
  'name': 'O.co Coliseum^r^',
  'quantity': 1,
  'rarity_id': 2,
  'raw_attrs': {'built': '1966',
                'capacity': '35067',
                'description': ' ',
                'elevation': '25',
                'grass_id': '1',
                'id': '10096',
                'mlb_com_id': '10',
                'name': 'O.co Coliseum^r^',
                'rarity_id': '2',
                'stadium_id': '11',
                'stadium_type_id': '0',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 11,
  'stadium_type_id': 0,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '1999',
  'capacity': 47116,
  'description': ' ',
  'elevation': 16,
  'grass_id': 1,
  'id': 10097,
  'is_official': 'True',
  'item_id': 10097,
  'name': 'SAFECO Field^e^',
  'quantity': 1,
  'rarity_id': 2,
  'raw_attrs': {'built': '1999',
                'capacity': '47116',
                'description': ' ',
                'elevation': '16',
                'grass_id': '1',
                'id': '10097',
                'mlb_com_id': '680',
                'name': 'SAFECO Field^e^',
                'rarity_id': '2',
                'stadium_id': '12',
                'stadium_type_id': '0',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 12,
  'stadium_type_id': 0,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '1994',
  'capacity': 49170,
  'description': ' ',
  'elevation': 551,
  'grass_id': 1,
  'id': 10098,
  'is_official': 'True',
  'item_id': 10098,
  'name': 'Globe Life Park in Arlington^e^',
  'quantity': 1,
  'rarity_id': 2,
  'raw_attrs': {'built': '1994',
                'capacity': '49170',
                'description': ' ',
                'elevation': '551',
                'grass_id': '1',
                'id': '10098',
                'mlb_com_id': '13',
                'name': 'Globe Life Park in Arlington^e^',
                'rarity_id': '2',
                'stadium_id': '13',
                'stadium_type_id': '0',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 13,
  'stadium_type_id': 0,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '2000',
  'capacity': 40950,
  'description': ' ',
  'elevation': 40,
  'grass_id': 1,
  'id': 10099,
  'is_official': 'True',
  'item_id': 10099,
  'name': 'Minute Maid Park^e^',
  'quantity': 1,
  'rarity_id': 2,
  'raw_attrs': {'built': '2000',
                'capacity': '40950',
                'description': ' ',
                'elevation': '40',
                'grass_id': '1',
                'id': '10099',
                'mlb_com_id': '2392',
                'name': 'Minute Maid Park^e^',
                'rarity_id': '2',
                'stadium_id': '14',
                'stadium_type_id': '0',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 14,
  'stadium_type_id': 0,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '1997',
  'capacity': 50097,
  'description': ' ',
  'elevation': 1050,
  'grass_id': 1,
  'id': 10100,
  'is_official': 'True',
  'item_id': 10100,
  'name': 'Turner Field^e^',
  'quantity': 1,
  'rarity_id': 2,
  'raw_attrs': {'built': '1997',
                'capacity': '50097',
                'description': ' ',
                'elevation': '1050',
                'grass_id': '1',
                'id': '10100',
                'mlb_com_id': '16',
                'name': 'Turner Field^e^',
                'rarity_id': '2',
                'stadium_id': '15',
                'stadium_type_id': '0',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 15,
  'stadium_type_id': 0,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '2012',
  'capacity': 37000,
  'description': ' ',
  'elevation': 10,
  'grass_id': 1,
  'id': 10101,
  'is_official': 'True',
  'item_id': 10101,
  'name': 'Marlins Park^e^',
  'quantity': 1,
  'rarity_id': 2,
  'raw_attrs': {'built': '2012',
                'capacity': '37000',
                'description': ' ',
                'elevation': '10',
                'grass_id': '1',
                'id': '10101',
                'mlb_com_id': '4169',
                'name': 'Marlins Park^e^',
                'rarity_id': '2',
                'stadium_id': '16',
                'stadium_type_id': '0',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 16,
  'stadium_type_id': 0,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '2008',
  'capacity': 41888,
  'description': ' ',
  'elevation': 35,
  'grass_id': 1,
  'id': 10102,
  'is_official': 'True',
  'item_id': 10102,
  'name': 'Nationals Park^e^',
  'quantity': 1,
  'rarity_id': 2,
  'raw_attrs': {'built': '2008',
                'capacity': '41888',
                'description': ' ',
                'elevation': '35',
                'grass_id': '1',
                'id': '10102',
                'mlb_com_id': '3309',
                'name': 'Nationals Park^e^',
                'rarity_id': '2',
                'stadium_id': '17',
                'stadium_type_id': '0',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 17,
  'stadium_type_id': 0,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '2009',
  'capacity': 41800,
  'description': ' ',
  'elevation': 20,
  'grass_id': 1,
  'id': 10103,
  'is_official': 'True',
  'item_id': 10103,
  'name': 'CITI FIELD^e^',
  'quantity': 1,
  'rarity_id': 2,
  'raw_attrs': {'built': '2009',
                'capacity': '41800',
                'description': ' ',
                'elevation': '20',
                'grass_id': '1',
                'id': '10103',
                'mlb_com_id': '3289',
                'name': 'CITI FIELD^e^',
                'rarity_id': '2',
                'stadium_id': '18',
                'stadium_type_id': '0',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 18,
  'stadium_type_id': 0,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '2004',
  'capacity': 43647,
  'description': ' ',
  'elevation': 20,
  'grass_id': 1,
  'id': 10104,
  'is_official': 'True',
  'item_id': 10104,
  'name': 'Citizens Bank Park^e^',
  'quantity': 1,
  'rarity_id': 2,
  'raw_attrs': {'built': '2004',
                'capacity': '43647',
                'description': ' ',
                'elevation': '20',
                'grass_id': '1',
                'id': '10104',
                'mlb_com_id': '2681',
                'name': 'Citizens Bank Park^e^',
                'rarity_id': '2',
                'stadium_id': '19',
                'stadium_type_id': '0',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 19,
  'stadium_type_id': 0,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '1914',
  'capacity': 41160,
  'description': ' ',
  'elevation': 595,
  'grass_id': 1,
  'id': 10105,
  'is_official': 'True',
  'item_id': 10105,
  'name': 'Wrigley Field^e^',
  'quantity': 1,
  'rarity_id': 2,
  'raw_attrs': {'built': '1914',
                'capacity': '41160',
                'description': ' ',
                'elevation': '595',
                'grass_id': '1',
                'id': '10105',
                'mlb_com_id': '17',
                'name': 'Wrigley Field^e^',
                'rarity_id': '2',
                'stadium_id': '20',
                'stadium_type_id': '0',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 20,
  'stadium_type_id': 0,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '2003',
  'capacity': 42271,
  'description': ' ',
  'elevation': 550,
  'grass_id': 1,
  'id': 10106,
  'is_official': 'True',
  'item_id': 10106,
  'name': 'Great American Ball Park^e^',
  'quantity': 1,
  'rarity_id': 2,
  'raw_attrs': {'built': '2003',
                'capacity': '42271',
                'description': ' ',
                'elevation': '550',
                'grass_id': '1',
                'id': '10106',
                'mlb_com_id': '2602',
                'name': 'Great American Ball Park^e^',
                'rarity_id': '2',
                'stadium_id': '21',
                'stadium_type_id': '0',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 21,
  'stadium_type_id': 0,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '2001',
  'capacity': 41900,
  'description': ' ',
  'elevation': 635,
  'grass_id': 1,
  'id': 10107,
  'is_official': 'True',
  'item_id': 10107,
  'name': 'Miller Park^e^',
  'quantity': 1,
  'rarity_id': 2,
  'raw_attrs': {'built': '2001',
                'capacity': '41900',
                'description': ' ',
                'elevation': '635',
                'grass_id': '1',
                'id': '10107',
                'mlb_com_id': '32',
                'name': 'Miller Park^e^',
                'rarity_id': '2',
                'stadium_id': '22',
                'stadium_type_id': '0',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 22,
  'stadium_type_id': 0,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '2001',
  'capacity': 38496,
  'description': ' ',
  'elevation': 730,
  'grass_id': 1,
  'id': 10108,
  'is_official': 'True',
  'item_id': 10108,
  'name': 'PNC Park^e^',
  'quantity': 1,
  'rarity_id': 2,
  'raw_attrs': {'built': '2001',
                'capacity': '38496',
                'description': ' ',
                'elevation': '730',
                'grass_id': '1',
                'id': '10108',
                'mlb_com_id': '31',
                'name': 'PNC Park^e^',
                'rarity_id': '2',
                'stadium_id': '23',
                'stadium_type_id': '0',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 23,
  'stadium_type_id': 0,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '2006',
  'capacity': 43975,
  'description': ' ',
  'elevation': 455,
  'grass_id': 1,
  'id': 10109,
  'is_official': 'True',
  'item_id': 10109,
  'name': 'Busch Stadium^e^',
  'quantity': 1,
  'rarity_id': 2,
  'raw_attrs': {'built': '2006',
                'capacity': '43975',
                'description': ' ',
                'elevation': '455',
                'grass_id': '1',
                'id': '10109',
                'mlb_com_id': '2889',
                'name': 'Busch Stadium^e^',
                'rarity_id': '2',
                'stadium_id': '24',
                'stadium_type_id': '0',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 24,
  'stadium_type_id': 0,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '1998',
  'capacity': 49033,
  'description': ' ',
  'elevation': 1090,
  'grass_id': 1,
  'id': 10110,
  'is_official': 'True',
  'item_id': 10110,
  'name': 'Chase Field^e^',
  'quantity': 1,
  'rarity_id': 2,
  'raw_attrs': {'built': '1998',
                'capacity': '49033',
                'description': ' ',
                'elevation': '1090',
                'grass_id': '1',
                'id': '10110',
                'mlb_com_id': '15',
                'name': 'Chase Field^e^',
                'rarity_id': '2',
                'stadium_id': '25',
                'stadium_type_id': '0',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 25,
  'stadium_type_id': 0,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '1995',
  'capacity': 50445,
  'description': ' ',
  'elevation': 5280,
  'grass_id': 1,
  'id': 10111,
  'is_official': 'True',
  'item_id': 10111,
  'name': 'Coors Field^e^',
  'quantity': 1,
  'rarity_id': 2,
  'raw_attrs': {'built': '1995',
                'capacity': '50445',
                'description': ' ',
                'elevation': '5280',
                'grass_id': '1',
                'id': '10111',
                'mlb_com_id': '19',
                'name': 'Coors Field^e^',
                'rarity_id': '2',
                'stadium_id': '26',
                'stadium_type_id': '0',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 26,
  'stadium_type_id': 0,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '1962',
  'capacity': 56000,
  'description': ' ',
  'elevation': 340,
  'grass_id': 1,
  'id': 10112,
  'is_official': 'True',
  'item_id': 10112,
  'name': 'Dodger Stadium^e^',
  'quantity': 1,
  'rarity_id': 2,
  'raw_attrs': {'built': '1962',
                'capacity': '56000',
                'description': ' ',
                'elevation': '340',
                'grass_id': '1',
                'id': '10112',
                'mlb_com_id': '22',
                'name': 'Dodger Stadium^e^',
                'rarity_id': '2',
                'stadium_id': '27',
                'stadium_type_id': '0',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 27,
  'stadium_type_id': 0,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '2004',
  'capacity': 42445,
  'description': ' ',
  'elevation': 20,
  'grass_id': 1,
  'id': 10113,
  'is_official': 'True',
  'item_id': 10113,
  'name': 'PETCO Park^e^',
  'quantity': 1,
  'rarity_id': 2,
  'raw_attrs': {'built': '2004',
                'capacity': '42445',
                'description': ' ',
                'elevation': '20',
                'grass_id': '1',
                'id': '10113',
                'mlb_com_id': '2680',
                'name': 'PETCO Park^e^',
                'rarity_id': '2',
                'stadium_id': '28',
                'stadium_type_id': '0',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 28,
  'stadium_type_id': 0,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '2000',
  'capacity': 41503,
  'description': ' ',
  'elevation': 65,
  'grass_id': 1,
  'id': 10114,
  'is_official': 'True',
  'item_id': 10114,
  'name': 'AT&T Park^e^',
  'quantity': 1,
  'rarity_id': 2,
  'raw_attrs': {'built': '2000',
                'capacity': '41503',
                'description': ' ',
                'elevation': '65',
                'grass_id': '1',
                'id': '10114',
                'mlb_com_id': '2395',
                'name': 'AT&T Park^e^',
                'rarity_id': '2',
                'stadium_id': '29',
                'stadium_type_id': '0',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 29,
  'stadium_type_id': 0,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '1909',
  'capacity': 33608,
  'description': ' ',
  'elevation': 20,
  'grass_id': 1,
  'id': 10144,
  'is_official': 'True',
  'item_id': 10144,
  'name': 'Shibe Park',
  'quantity': 1,
  'rarity_id': 3,
  'raw_attrs': {'built': '1909',
                'capacity': '33608',
                'description': ' ',
                'elevation': '20',
                'grass_id': '1',
                'id': '10144',
                'mlb_com_id': '-1',
                'name': 'Shibe Park',
                'rarity_id': '3',
                'stadium_id': '42',
                'stadium_type_id': '4',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 42,
  'stadium_type_id': 4,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '1912',
  'capacity': 29603,
  'description': ' ',
  'elevation': 550,
  'grass_id': 1,
  'id': 10145,
  'is_official': 'True',
  'item_id': 10145,
  'name': 'Crosley Field',
  'quantity': 1,
  'rarity_id': 3,
  'raw_attrs': {'built': '1912',
                'capacity': '29603',
                'description': ' ',
                'elevation': '550',
                'grass_id': '1',
                'id': '10145',
                'mlb_com_id': '-1',
                'name': 'Crosley Field',
                'rarity_id': '3',
                'stadium_id': '43',
                'stadium_type_id': '4',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 43,
  'stadium_type_id': 4,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '1909',
  'capacity': 25000,
  'description': ' ',
  'elevation': 730,
  'grass_id': 1,
  'id': 10146,
  'is_official': 'True',
  'item_id': 10146,
  'name': 'Forbes Field',
  'quantity': 1,
  'rarity_id': 3,
  'raw_attrs': {'built': '1909',
                'capacity': '25000',
                'description': ' ',
                'elevation': '730',
                'grass_id': '1',
                'id': '10146',
                'mlb_com_id': '-1',
                'name': 'Forbes Field',
                'rarity_id': '3',
                'stadium_id': '44',
                'stadium_type_id': '4',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 44,
  'stadium_type_id': 4,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '1902',
  'capacity': 30500,
  'description': ' ',
  'elevation': 455,
  'grass_id': 1,
  'id': 10147,
  'is_official': 'True',
  'item_id': 10147,
  'name': "Sportsman's Park",
  'quantity': 1,
  'rarity_id': 3,
  'raw_attrs': {'built': '1902',
                'capacity': '30500',
                'description': ' ',
                'elevation': '455',
                'grass_id': '1',
                'id': '10147',
                'mlb_com_id': '-1',
                'name': "Sportsman's Park",
                'rarity_id': '3',
                'stadium_id': '45',
                'stadium_type_id': '4',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 45,
  'stadium_type_id': 4,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '1911',
  'capacity': 55000,
  'description': ' ',
  'elevation': 20,
  'grass_id': 1,
  'id': 10148,
  'is_official': 'True',
  'item_id': 10148,
  'name': 'Polo Grounds',
  'quantity': 1,
  'rarity_id': 3,
  'raw_attrs': {'built': '1911',
                'capacity': '55000',
                'description': ' ',
                'elevation': '20',
                'grass_id': '1',
                'id': '10148',
                'mlb_com_id': '-1',
                'name': 'Polo Grounds',
                'rarity_id': '3',
                'stadium_id': '46',
                'stadium_type_id': '4',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 46,
  'stadium_type_id': 4,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '1982',
  'capacity': 46632,
  'description': ' ',
  'elevation': 815,
  'grass_id': 0,
  'id': 10149,
  'is_official': 'True',
  'item_id': 10149,
  'name': 'Hubert H. Humphrey Metrodome',
  'quantity': 1,
  'rarity_id': 3,
  'raw_attrs': {'built': '1982',
                'capacity': '46632',
                'description': ' ',
                'elevation': '815',
                'grass_id': '0',
                'id': '10149',
                'mlb_com_id': '-1',
                'name': 'Hubert H. Humphrey Metrodome',
                'rarity_id': '3',
                'stadium_id': '50',
                'stadium_type_id': '4',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 50,
  'stadium_type_id': 4,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '1987',
  'capacity': 38560,
  'description': ' ',
  'elevation': 10,
  'grass_id': 1,
  'id': 10150,
  'is_official': 'True',
  'item_id': 10150,
  'name': 'Sun Life^e^ Stadium',
  'quantity': 1,
  'rarity_id': 3,
  'raw_attrs': {'built': '1987',
                'capacity': '38560',
                'description': ' ',
                'elevation': '10',
                'grass_id': '1',
                'id': '10150',
                'mlb_com_id': '-1',
                'name': 'Sun Life^e^ Stadium',
                'rarity_id': '3',
                'stadium_id': '51',
                'stadium_type_id': '4',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 51,
  'stadium_type_id': 4,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '1911',
  'capacity': 27550,
  'description': ' ',
  'elevation': 314,
  'grass_id': 1,
  'id': 10151,
  'is_official': 'True',
  'item_id': 10151,
  'name': 'Griffith Stadium',
  'quantity': 1,
  'rarity_id': 3,
  'raw_attrs': {'built': '1911',
                'capacity': '27550',
                'description': ' ',
                'elevation': '314',
                'grass_id': '1',
                'id': '10151',
                'mlb_com_id': '-1',
                'name': 'Griffith Stadium',
                'rarity_id': '3',
                'stadium_id': '47',
                'stadium_type_id': '4',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 47,
  'stadium_type_id': 4,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '1923',
  'capacity': 55300,
  'description': ' ',
  'elevation': 55,
  'grass_id': 1,
  'id': 10152,
  'is_official': 'True',
  'item_id': 10152,
  'name': 'Yankee Stadium^e^',
  'quantity': 1,
  'rarity_id': 3,
  'raw_attrs': {'built': '1923',
                'capacity': '55300',
                'description': ' ',
                'elevation': '55',
                'grass_id': '1',
                'id': '10152',
                'mlb_com_id': '-1',
                'name': 'Yankee Stadium^e^',
                'rarity_id': '3',
                'stadium_id': '48',
                'stadium_type_id': '4',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 48,
  'stadium_type_id': 4,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '1964',
  'capacity': 57333,
  'description': ' ',
  'elevation': 20,
  'grass_id': 1,
  'id': 10153,
  'is_official': 'True',
  'item_id': 10153,
  'name': 'Shea Stadium',
  'quantity': 1,
  'rarity_id': 3,
  'raw_attrs': {'built': '1964',
                'capacity': '57333',
                'description': ' ',
                'elevation': '20',
                'grass_id': '1',
                'id': '10153',
                'mlb_com_id': '-1',
                'name': 'Shea Stadium',
                'rarity_id': '3',
                'stadium_id': '49',
                'stadium_type_id': '4',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 49,
  'stadium_type_id': 4,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '1937',
  'capacity': 17000,
  'description': ' ',
  'elevation': 1030,
  'grass_id': 1,
  'id': 10154,
  'is_official': 'True',
  'item_id': 10154,
  'name': 'Wagonman Stadium',
  'quantity': 1,
  'rarity_id': 1,
  'raw_attrs': {'built': '1937',
                'capacity': '17000',
                'description': ' ',
                'elevation': '1030',
                'grass_id': '1',
                'id': '10154',
                'mlb_com_id': '-1',
                'name': 'Wagonman Stadium',
                'rarity_id': '1',
                'stadium_id': '52',
                'stadium_type_id': '5',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 52,
  'stadium_type_id': 5,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '1989',
  'capacity': 18790,
  'description': ' ',
  'elevation': 650,
  'grass_id': 1,
  'id': 10155,
  'is_official': 'True',
  'item_id': 10155,
  'name': 'Main Street Field',
  'quantity': 1,
  'rarity_id': 1,
  'raw_attrs': {'built': '1989',
                'capacity': '18790',
                'description': ' ',
                'elevation': '650',
                'grass_id': '1',
                'id': '10155',
                'mlb_com_id': '-1',
                'name': 'Main Street Field',
                'rarity_id': '1',
                'stadium_id': '58',
                'stadium_type_id': '5',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 58,
  'stadium_type_id': 5,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '2004',
  'capacity': 8750,
  'description': ' ',
  'elevation': 22,
  'grass_id': 1,
  'id': 10156,
  'is_official': 'True',
  'item_id': 10156,
  'name': 'Stomp Ground Field',
  'quantity': 1,
  'rarity_id': 1,
  'raw_attrs': {'built': '2004',
                'capacity': '8750',
                'description': ' ',
                'elevation': '22',
                'grass_id': '1',
                'id': '10156',
                'mlb_com_id': '-1',
                'name': 'Stomp Ground Field',
                'rarity_id': '1',
                'stadium_id': '64',
                'stadium_type_id': '5',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 64,
  'stadium_type_id': 5,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '2009',
  'capacity': 18330,
  'description': ' ',
  'elevation': 530,
  'grass_id': 1,
  'id': 10157,
  'is_official': 'True',
  'item_id': 10157,
  'name': 'J.M. Field',
  'quantity': 1,
  'rarity_id': 1,
  'raw_attrs': {'built': '2009',
                'capacity': '18330',
                'description': ' ',
                'elevation': '530',
                'grass_id': '1',
                'id': '10157',
                'mlb_com_id': '-1',
                'name': 'J.M. Field',
                'rarity_id': '1',
                'stadium_id': '62',
                'stadium_type_id': '5',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 62,
  'stadium_type_id': 5,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '1949',
  'capacity': 16180,
  'description': ' ',
  'elevation': 5005,
  'grass_id': 1,
  'id': 10158,
  'is_official': 'True',
  'item_id': 10158,
  'name': 'Laughing Mountain Park',
  'quantity': 1,
  'rarity_id': 1,
  'raw_attrs': {'built': '1949',
                'capacity': '16180',
                'description': ' ',
                'elevation': '5005',
                'grass_id': '1',
                'id': '10158',
                'mlb_com_id': '-1',
                'name': 'Laughing Mountain Park',
                'rarity_id': '1',
                'stadium_id': '54',
                'stadium_type_id': '5',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 54,
  'stadium_type_id': 5,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '2000',
  'capacity': 9400,
  'description': ' ',
  'elevation': 45,
  'grass_id': 1,
  'id': 10159,
  'is_official': 'True',
  'item_id': 10159,
  'name': 'Blue River Stadium',
  'quantity': 1,
  'rarity_id': 1,
  'raw_attrs': {'built': '2000',
                'capacity': '9400',
                'description': ' ',
                'elevation': '45',
                'grass_id': '1',
                'id': '10159',
                'mlb_com_id': '-1',
                'name': 'Blue River Stadium',
                'rarity_id': '1',
                'stadium_id': '53',
                'stadium_type_id': '5',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 53,
  'stadium_type_id': 5,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '1986',
  'capacity': 18200,
  'description': ' ',
  'elevation': 990,
  'grass_id': 1,
  'id': 10160,
  'is_official': 'True',
  'item_id': 10160,
  'name': 'Red Rocks Stadium',
  'quantity': 1,
  'rarity_id': 1,
  'raw_attrs': {'built': '1986',
                'capacity': '18200',
                'description': ' ',
                'elevation': '990',
                'grass_id': '1',
                'id': '10160',
                'mlb_com_id': '-1',
                'name': 'Red Rocks Stadium',
                'rarity_id': '1',
                'stadium_id': '56',
                'stadium_type_id': '5',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 56,
  'stadium_type_id': 5,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '1928',
  'capacity': 10800,
  'description': ' ',
  'elevation': 700,
  'grass_id': 1,
  'id': 10161,
  'is_official': 'True',
  'item_id': 10161,
  'name': 'Center City Field',
  'quantity': 1,
  'rarity_id': 1,
  'raw_attrs': {'built': '1928',
                'capacity': '10800',
                'description': ' ',
                'elevation': '700',
                'grass_id': '1',
                'id': '10161',
                'mlb_com_id': '-1',
                'name': 'Center City Field',
                'rarity_id': '1',
                'stadium_id': '55',
                'stadium_type_id': '5',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 55,
  'stadium_type_id': 5,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '1978',
  'capacity': 19800,
  'description': ' ',
  'elevation': 322,
  'grass_id': 1,
  'id': 10162,
  'is_official': 'True',
  'item_id': 10162,
  'name': 'Franco Park',
  'quantity': 1,
  'rarity_id': 1,
  'raw_attrs': {'built': '1978',
                'capacity': '19800',
                'description': ' ',
                'elevation': '322',
                'grass_id': '1',
                'id': '10162',
                'mlb_com_id': '-1',
                'name': 'Franco Park',
                'rarity_id': '1',
                'stadium_id': '57',
                'stadium_type_id': '5',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 57,
  'stadium_type_id': 5,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '1997',
  'capacity': 14670,
  'description': ' ',
  'elevation': 175,
  'grass_id': 1,
  'id': 10163,
  'is_official': 'True',
  'item_id': 10163,
  'name': 'Majestic Greens Stadium',
  'quantity': 1,
  'rarity_id': 1,
  'raw_attrs': {'built': '1997',
                'capacity': '14670',
                'description': ' ',
                'elevation': '175',
                'grass_id': '1',
                'id': '10163',
                'mlb_com_id': '-1',
                'name': 'Majestic Greens Stadium',
                'rarity_id': '1',
                'stadium_id': '59',
                'stadium_type_id': '5',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 59,
  'stadium_type_id': 5,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '2005',
  'capacity': 17600,
  'description': ' ',
  'elevation': 30,
  'grass_id': 1,
  'id': 10164,
  'is_official': 'True',
  'item_id': 10164,
  'name': 'Riverboat FIeld',
  'quantity': 1,
  'rarity_id': 1,
  'raw_attrs': {'built': '2005',
                'capacity': '17600',
                'description': ' ',
                'elevation': '30',
                'grass_id': '1',
                'id': '10164',
                'mlb_com_id': '-1',
                'name': 'Riverboat FIeld',
                'rarity_id': '1',
                'stadium_id': '60',
                'stadium_type_id': '5',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 60,
  'stadium_type_id': 5,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '2002',
  'capacity': 21000,
  'description': ' ',
  'elevation': 450,
  'grass_id': 1,
  'id': 10165,
  'is_official': 'True',
  'item_id': 10165,
  'name': 'Green Valley Stadium',
  'quantity': 1,
  'rarity_id': 1,
  'raw_attrs': {'built': '2002',
                'capacity': '21000',
                'description': ' ',
                'elevation': '450',
                'grass_id': '1',
                'id': '10165',
                'mlb_com_id': '-1',
                'name': 'Green Valley Stadium',
                'rarity_id': '1',
                'stadium_id': '61',
                'stadium_type_id': '5',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 61,
  'stadium_type_id': 5,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '2010',
  'capacity': 10150,
  'description': ' ',
  'elevation': 720,
  'grass_id': 1,
  'id': 10166,
  'is_official': 'True',
  'item_id': 10166,
  'name': 'Highland Park',
  'quantity': 1,
  'rarity_id': 1,
  'raw_attrs': {'built': '2010',
                'capacity': '10150',
                'description': ' ',
                'elevation': '720',
                'grass_id': '1',
                'id': '10166',
                'mlb_com_id': '-1',
                'name': 'Highland Park',
                'rarity_id': '1',
                'stadium_id': '63',
                'stadium_type_id': '5',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 63,
  'stadium_type_id': 5,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '2007',
  'capacity': 14650,
  'description': ' ',
  'elevation': 127,
  'grass_id': 1,
  'id': 10167,
  'is_official': 'True',
  'item_id': 10167,
  'name': 'Barnes Canyon Ballpark',
  'quantity': 1,
  'rarity_id': 1,
  'raw_attrs': {'built': '2007',
                'capacity': '14650',
                'description': ' ',
                'elevation': '127',
                'grass_id': '1',
                'id': '10167',
                'mlb_com_id': '-1',
                'name': 'Barnes Canyon Ballpark',
                'rarity_id': '1',
                'stadium_id': '65',
                'stadium_type_id': '5',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 65,
  'stadium_type_id': 5,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '2012',
  'capacity': 11109,
  'description': ' ',
  'elevation': 574,
  'grass_id': 1,
  'id': 10168,
  'is_official': 'True',
  'item_id': 10168,
  'name': 'Statesman Park',
  'quantity': 1,
  'rarity_id': 1,
  'raw_attrs': {'built': '2012',
                'capacity': '11109',
                'description': ' ',
                'elevation': '574',
                'grass_id': '1',
                'id': '10168',
                'mlb_com_id': '-1',
                'name': 'Statesman Park',
                'rarity_id': '1',
                'stadium_id': '77',
                'stadium_type_id': '5',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 77,
  'stadium_type_id': 5,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '2011',
  'capacity': 9446,
  'description': ' ',
  'elevation': 329,
  'grass_id': 1,
  'id': 10169,
  'is_official': 'True',
  'item_id': 10169,
  'name': 'The Porch',
  'quantity': 1,
  'rarity_id': 1,
  'raw_attrs': {'built': '2011',
                'capacity': '9446',
                'description': ' ',
                'elevation': '329',
                'grass_id': '1',
                'id': '10169',
                'mlb_com_id': '-1',
                'name': 'The Porch',
                'rarity_id': '1',
                'stadium_id': '69',
                'stadium_type_id': '5',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 69,
  'stadium_type_id': 5,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '2011',
  'capacity': 12448,
  'description': ' ',
  'elevation': 1168,
  'grass_id': 1,
  'id': 10170,
  'is_official': 'True',
  'item_id': 10170,
  'name': 'All American Park',
  'quantity': 1,
  'rarity_id': 1,
  'raw_attrs': {'built': '2011',
                'capacity': '12448',
                'description': ' ',
                'elevation': '1168',
                'grass_id': '1',
                'id': '10170',
                'mlb_com_id': '-1',
                'name': 'All American Park',
                'rarity_id': '1',
                'stadium_id': '67',
                'stadium_type_id': '5',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 67,
  'stadium_type_id': 5,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '2010',
  'capacity': 12747,
  'description': ' ',
  'elevation': 3002,
  'grass_id': 1,
  'id': 10171,
  'is_official': 'True',
  'item_id': 10171,
  'name': 'Shippett Stadium',
  'quantity': 1,
  'rarity_id': 1,
  'raw_attrs': {'built': '2010',
                'capacity': '12747',
                'description': ' ',
                'elevation': '3002',
                'grass_id': '1',
                'id': '10171',
                'mlb_com_id': '-1',
                'name': 'Shippett Stadium',
                'rarity_id': '1',
                'stadium_id': '66',
                'stadium_type_id': '5',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 66,
  'stadium_type_id': 5,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '2010',
  'capacity': 10500,
  'description': ' ',
  'elevation': 811,
  'grass_id': 1,
  'id': 10172,
  'is_official': 'True',
  'item_id': 10172,
  'name': 'Oak Street Park',
  'quantity': 1,
  'rarity_id': 1,
  'raw_attrs': {'built': '2010',
                'capacity': '10500',
                'description': ' ',
                'elevation': '811',
                'grass_id': '1',
                'id': '10172',
                'mlb_com_id': '-1',
                'name': 'Oak Street Park',
                'rarity_id': '1',
                'stadium_id': '68',
                'stadium_type_id': '5',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 68,
  'stadium_type_id': 5,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '2010',
  'capacity': 11022,
  'description': ' ',
  'elevation': 463,
  'grass_id': 1,
  'id': 10173,
  'is_official': 'True',
  'item_id': 10173,
  'name': 'Primo Yards',
  'quantity': 1,
  'rarity_id': 1,
  'raw_attrs': {'built': '2010',
                'capacity': '11022',
                'description': ' ',
                'elevation': '463',
                'grass_id': '1',
                'id': '10173',
                'mlb_com_id': '-1',
                'name': 'Primo Yards',
                'rarity_id': '1',
                'stadium_id': '70',
                'stadium_type_id': '5',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 70,
  'stadium_type_id': 5,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '2012',
  'capacity': 17650,
  'description': ' ',
  'elevation': 282,
  'grass_id': 1,
  'id': 10174,
  'is_official': 'True',
  'item_id': 10174,
  'name': 'Capitol Field',
  'quantity': 1,
  'rarity_id': 1,
  'raw_attrs': {'built': '2012',
                'capacity': '17650',
                'description': ' ',
                'elevation': '282',
                'grass_id': '1',
                'id': '10174',
                'mlb_com_id': '-1',
                'name': 'Capitol Field',
                'rarity_id': '1',
                'stadium_id': '71',
                'stadium_type_id': '5',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 71,
  'stadium_type_id': 5,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '2012',
  'capacity': 10900,
  'description': ' ',
  'elevation': 213,
  'grass_id': 1,
  'id': 10175,
  'is_official': 'True',
  'item_id': 10175,
  'name': 'Ironhorse Stadium',
  'quantity': 1,
  'rarity_id': 1,
  'raw_attrs': {'built': '2012',
                'capacity': '10900',
                'description': ' ',
                'elevation': '213',
                'grass_id': '1',
                'id': '10175',
                'mlb_com_id': '-1',
                'name': 'Ironhorse Stadium',
                'rarity_id': '1',
                'stadium_id': '75',
                'stadium_type_id': '5',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 75,
  'stadium_type_id': 5,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '2012',
  'capacity': 12700,
  'description': ' ',
  'elevation': 6,
  'grass_id': 1,
  'id': 10176,
  'is_official': 'True',
  'item_id': 10176,
  'name': 'Bayfront Park',
  'quantity': 1,
  'rarity_id': 1,
  'raw_attrs': {'built': '2012',
                'capacity': '12700',
                'description': ' ',
                'elevation': '6',
                'grass_id': '1',
                'id': '10176',
                'mlb_com_id': '-1',
                'name': 'Bayfront Park',
                'rarity_id': '1',
                'stadium_id': '73',
                'stadium_type_id': '5',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 73,
  'stadium_type_id': 5,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '2012',
  'capacity': 9800,
  'description': ' ',
  'elevation': 141,
  'grass_id': 1,
  'id': 10177,
  'is_official': 'True',
  'item_id': 10177,
  'name': 'Crystal Falls Stadium',
  'quantity': 1,
  'rarity_id': 1,
  'raw_attrs': {'built': '2012',
                'capacity': '9800',
                'description': ' ',
                'elevation': '141',
                'grass_id': '1',
                'id': '10177',
                'mlb_com_id': '-1',
                'name': 'Crystal Falls Stadium',
                'rarity_id': '1',
                'stadium_id': '72',
                'stadium_type_id': '5',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 72,
  'stadium_type_id': 5,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '2012',
  'capacity': 14399,
  'description': ' ',
  'elevation': 747,
  'grass_id': 1,
  'id': 10178,
  'is_official': 'True',
  'item_id': 10178,
  'name': 'Water Ridge Field',
  'quantity': 1,
  'rarity_id': 1,
  'raw_attrs': {'built': '2012',
                'capacity': '14399',
                'description': ' ',
                'elevation': '747',
                'grass_id': '1',
                'id': '10178',
                'mlb_com_id': '-1',
                'name': 'Water Ridge Field',
                'rarity_id': '1',
                'stadium_id': '74',
                'stadium_type_id': '5',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 74,
  'stadium_type_id': 5,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1},
 {'bonus_ids': '',
  'bonuses': [],
  'brand_id': -1,
  'built': '2012',
  'capacity': 16322,
  'description': ' ',
  'elevation': 371,
  'grass_id': 1,
  'id': 10179,
  'is_official': 'True',
  'item_id': 10179,
  'name': 'Industry Center Stadium',
  'quantity': 1,
  'rarity_id': 1,
  'raw_attrs': {'built': '2012',
                'capacity': '16322',
                'description': ' ',
                'elevation': '371',
                'grass_id': '1',
                'id': '10179',
                'mlb_com_id': '-1',
                'name': 'Industry Center Stadium',
                'rarity_id': '1',
                'stadium_id': '76',
                'stadium_type_id': '5',
                'texture_name': 'stadium_test',
                'type_id': '1'},
  'series_id': 10000,
  'slot_type_id': -1,
  'special_id': -1,
  'stadium_id': 76,
  'stadium_type_id': 5,
  'style_name': '',
  'texture_name': 'stadium_test',
  'type_id': 1}]

def _resolve_item_data_path(content_dir):
    if not content_dir:
        return None
    base = Path(content_dir)
    for name in ("item_data_client.xml", "item_data.xml"):
        cand = base / name
        if cand.is_file():
            return cand
    return None


_ITEM_TEXTURE_FIXUPS = {
    # Equipment: Wilson gloves with off-by-one tier prefix in item_data_client.xml
    "fg2_wil_a2000": "fg1_wil_a2000",
    "fg3_wil_a2k": "fg2_wil_a2k",
    # Equipment: renamed / legacy MLB 15 rituals mapped to unused real MLB 16 rituals in frontend.tx3
    "quitdisconnect": "ritual_disconnect",
    "ritual_fourleaf": "ritual_rabbitfoot",
    "ritual_undershirt": "ritual_suit",
    "ritual_trophy": "ritual_goldenhands",
    "ritual_loner": "ritual_wiffleball",
    "ritual_message": "ritual_tiki",
    "ritual_blackbristle": "ritual_axlegrease",
    "ritual_candlelight": "ritual_chocolatesyrup",
    "ritual_pouch": "ritual_shaker",
    "ritual_minuteman": "ritual_dumbbell",
    "ritual_solitaire": "ritual_coin",
    # Sponsorships: Logo_<Brand> -> <brand>_logo in frontend.tx3
    "logo_nike": "nike_logo",
    "logo_louisvilleslugger": "louisvilleslugger_logo",
    "logo_marucci": "marucci_logo",
    "logo_sambatgold": "sambatgold_logo",
    "logo_rawlings": "rawlings_logo",
    "logo_underarmour": "underarmour_logo",
    "logo_mizuno": "mizuno_logo",
    "logo_franklin_white": "franklin_logo_white",
    "logo_wilson": "wilson_logo",
    # Stadiums: placeholder stadium_test -> real stadium_itemcard in frontend.tx3
    "stadium_test": "stadium_itemcard",
}


def _resolve_item_texture_name(texture_name, default="UnknownItem"):
    raw = str(texture_name or "").strip()
    if not raw:
        return default
    return _ITEM_TEXTURE_FIXUPS.get(raw.lower(), raw)


def load_catalog_items(content_dir=None):
    """Load MLB 16 non-player items from item_data_client.xml + built-in 66 stadiums."""
    xml_path = _resolve_item_data_path(content_dir)
    key = str(xml_path.resolve()) if xml_path is not None else "__builtin_only__"
    if key in _CATALOG_CACHE:
        return _CATALOG_CACHE[key]
    items = []
    seen_ids = set()
    root = None
    if xml_path is not None:
        try:
            root = ET.fromstring(xml_path.read_text(encoding="utf-8", errors="ignore"))
        except ET.ParseError:
            root = None
    xml_items = root.findall(".//items/item") if root is not None else []
    for node in xml_items:
        tid = node.attrib.get("type_id", "")
        if tid not in ("1", "2", "3"):
            continue
        try:
            item_id = int(node.attrib["id"])
        except (KeyError, ValueError):
            continue
        bonuses = []
        for idx in range(5):
            aid = _safe_int_attr(node.attrib.get(f"attribute_{idx}_id", "-1"), -1)
            aval = _safe_int_attr(node.attrib.get(f"attribute_{idx}_value", "0"), 0)
            if aid >= 0 and aval != 0:
                bonuses.append([aid, aval])
        seen_ids.add(item_id)
        raw_attrs = dict(node.attrib)
        resolved_tex = _resolve_item_texture_name(node.attrib.get("texture_name", "UnknownItem"))
        raw_attrs["texture_name"] = resolved_tex
        items.append({
            "id": item_id,
            "item_id": item_id,
            "type_id": int(tid),
            "series_id": _safe_int_attr(node.attrib.get("series_id", "10000"), 10000),
            "name": node.attrib.get("name", f"Item {item_id}"),
            "description": node.attrib.get("description", ""),
            "texture_name": resolved_tex,
            "rarity_id": _safe_int_attr(node.attrib.get("rarity_id", "1"), 1),
            "slot_type_id": _safe_int_attr(node.attrib.get("slot_type_id", "-1"), -1),
            "brand_id": _safe_int_attr(node.attrib.get("brand_id", "-1"), -1),
            "special_id": _safe_int_attr(node.attrib.get("special_id", "-1"), -1),
            "stadium_id": _safe_int_attr(node.attrib.get("stadium_id", "-1"), -1),
            "stadium_type_id": _safe_int_attr(node.attrib.get("stadium_type_id", "-1"), -1),
            "built": node.attrib.get("built", ""),
            "capacity": _safe_int_attr(node.attrib.get("capacity", "0"), 0),
            "elevation": _safe_int_attr(node.attrib.get("elevation", "0"), 0),
            "grass_id": _safe_int_attr(node.attrib.get("grass_id", "1"), 1),
            "style_name": node.attrib.get("style_name", ""),
            "is_official": node.attrib.get("is_official", "False"),
            "bonus_ids": node.attrib.get("bonus_ids", ""),
            "bonuses": bonuses,
            "raw_attrs": raw_attrs,
            "quantity": 1,
        })
    if not any(int(it.get("type_id", -1)) == 1 for it in items):
        for st in _BUILTIN_MLB16_STADIUMS:
            if st["id"] not in seen_ids:
                st_copy = dict(st)
                resolved_tex = _resolve_item_texture_name(st_copy.get("texture_name", "stadium_itemcard"), "stadium_itemcard")
                st_copy["texture_name"] = resolved_tex
                if isinstance(st_copy.get("raw_attrs"), dict):
                    st_raw = dict(st_copy["raw_attrs"])
                    st_raw["texture_name"] = resolved_tex
                    st_copy["raw_attrs"] = st_raw
                items.append(st_copy)
    _CATALOG_CACHE[key] = items
    return items


def _fallback_item_metadata_xml():
    brands = "".join(
        elem("brand", {"id": i, "name": n, "short_name": sn, "description": ""})
        for i, n, sn in (
            (0, "Ritual", "Ritual"), (1, "Louisville Slugger", "LS"), (2, "Marucci", "Mar"),
            (3, "Mizuno", "Miz"), (4, "Rawlings", "Rawl"), (5, "Nike", "Nike"),
            (6, "Franklin", "Frank"), (7, "Under Armour", "UA"), (8, "Wilson", "Wil"),
            (9, "Sam Bat", "Sam"),
        )
    )
    rarities = "".join(
        elem("rarity", {"id": i, "name": n, "short_name": sn, "description": ""})
        for i, n, sn in (
            (0, "Common", ""), (1, "Bronze", ""), (2, "Silver", ""),
            (3, "Gold", ""), (4, "Diamond", "????"), (5, "Legend", "????"),
        )
    )
    slot_types = "".join(
        elem("slot_type", {"id": i, "name": n, "short_name": sn, "description": ""})
        for i, n, sn in (
            (0, "Bat", "Bat"), (1, "Batting Gloves", "BGloves"),
            (2, "Fielding Glove", "FGlove"), (3, "Cleats", "Clts"),
            (4, "Ritual", "Ritual"),
        )
    )
    specials = elem("special", {"id": -1, "name": "None", "short_name": "---", "description": ""})
    attr_types = elem("attribute_type", {"id": -1, "name": "None", "short_name": "---", "description": ""})
    bonuses = elem("partnership_bonus", {"id": 10000, "name": "40,000 Per Win", "short_name": "40k/Win", "description": ""})
    return (
        elem("brands", children=brands)
        + elem("rarities", children=rarities)
        + elem("slot_types", children=slot_types)
        + elem("specials", children=specials)
        + elem("attribute_types", children=attr_types)
        + elem("partnership_bonuses", children=bonuses)
    )


def load_item_metadata_xml(content_dir=None):
    """Load the metadata XML sections required by CInventoryManager from item_data_client.xml."""
    xml_path = _resolve_item_data_path(content_dir)
    if xml_path is None:
        return _fallback_item_metadata_xml()
    key = str(xml_path.resolve())
    if key in _ITEM_META_CACHE:
        return _ITEM_META_CACHE[key]
    try:
        root = ET.fromstring(xml_path.read_text(encoding="utf-8", errors="ignore"))
    except ET.ParseError:
        return _fallback_item_metadata_xml()
    parts = []
    for tag in _ITEM_META_TAGS:
        section = root.find(f".//{tag}")
        if section is not None:
            parts.append(ET.tostring(section, encoding="unicode"))
    xml_out = "".join(parts) if parts else _fallback_item_metadata_xml()
    _ITEM_META_CACHE[key] = xml_out
    return xml_out


# Minimal, copyright-clean synthetic starter cards (fictional names) so a fresh
# profile immediately has a valid 25+ player Diamond Dynasty roster.
def _make_card(card_id, first, last, pos, ovr, rarity=2, team_id=1, is_pitcher=False, role="SP"):
    base_hit = max(45, min(92, ovr - 5))
    base_pit = max(45, min(94, ovr - 2)) if is_pitcher else 25
    return {
        "id": card_id,
        "item_id": card_id,
        "type_id": 0,
        "roster_player_id": card_id,
        "name": f"{first} {last}",
        "first_name": first,
        "last_name": last,
        "position": pos,
        "display_position": role if is_pitcher else pos,
        "role": role if is_pitcher else "",
        "is_pitcher": 1 if is_pitcher else 0,
        "ovr": ovr,
        "rank": ovr,
        "rarity_id": rarity,
        "team_id": team_id,
        "bats": "R",
        "throws": "R",
        "contact_left": base_hit,
        "contact_right": base_hit + 2,
        "power_left": max(35, base_hit - 6),
        "power_right": max(35, base_hit - 4),
        "plate_vision": base_hit,
        "plate_discipline": base_hit - 2,
        "batting_clutch": base_hit,
        "speed": 72 if pos in ("CF", "SS", "2B", "LF", "RF") else 52,
        "fielding_ability": base_hit,
        "arm_strength": base_hit,
        "arm_accuracy": base_hit - 2,
        "reaction_time": base_hit,
        "stamina": 82 if role == "SP" else (35 if is_pitcher else 10),
        "pitching_clutch": base_pit,
        "hits_per_bf": base_pit,
        "hr_per_bf": base_pit,
        "k_per_bf": base_pit,
        "bb_per_bf": base_pit,
        "sell_price": 100 * rarity,
        "quantity": 1,
        "is_active": 0,
    }


def starter_cards():
    """Return a valid 26-card starter pool (9 starters, 5 bench, 5 SP, 7 RP/CP)."""
    cards = [
        # Lineup (9)
        _make_card(1001, "Alex", "Rivera", "C", 76, 2),
        _make_card(1002, "Marcus", "Cole", "1B", 79, 2),
        _make_card(1003, "Devon", "Brooks", "2B", 77, 2),
        _make_card(1004, "Rafael", "Vega", "3B", 80, 3),
        _make_card(1005, "Jalen", "Carter", "SS", 78, 2),
        _make_card(1006, "Tyler", "Hayes", "LF", 75, 2),
        _make_card(1007, "Kenji", "Sato", "CF", 81, 3),
        _make_card(1008, "Carlos", "Mendez", "RF", 77, 2),
        _make_card(1009, "Grant", "Miller", "DH", 74, 2),
        # Bench (5)
        _make_card(1010, "Sam", "Kowalski", "C", 70, 1),
        _make_card(1011, "Luis", "Navarro", "IF", 72, 1),
        _make_card(1012, "Noah", "Bennett", "1B", 71, 1),
        _make_card(1013, "Omar", "Ortiz", "OF", 73, 1),
        _make_card(1014, "Evan", "Foster", "OF", 71, 1),
        # Starting pitchers (5)
        _make_card(2001, "Caleb", "Turner", "P", 80, 3, is_pitcher=True, role="SP"),
        _make_card(2002, "Mateo", "Cruz", "P", 77, 2, is_pitcher=True, role="SP"),
        _make_card(2003, "Jordan", "Price", "P", 75, 2, is_pitcher=True, role="SP"),
        _make_card(2004, "Hiro", "Tanaka", "P", 74, 2, is_pitcher=True, role="SP"),
        _make_card(2005, "Ben", "Dawson", "P", 72, 1, is_pitcher=True, role="SP"),
        # Bullpen (7)
        _make_card(2006, "Derek", "Shaw", "P", 74, 2, is_pitcher=True, role="RP"),
        _make_card(2007, "Ivan", "Petrov", "P", 73, 1, is_pitcher=True, role="RP"),
        _make_card(2008, "Andre", "Lewis", "P", 72, 1, is_pitcher=True, role="RP"),
        _make_card(2009, "Chris", "Morgan", "P", 71, 1, is_pitcher=True, role="RP"),
        _make_card(2010, "Lucas", "Silva", "P", 71, 1, is_pitcher=True, role="RP"),
        _make_card(2011, "Owen", "Kelly", "P", 70, 1, is_pitcher=True, role="RP"),
        _make_card(2012, "Victor", "Reyes", "P", 78, 2, is_pitcher=True, role="CP"),
    ]
    return cards


def _roll_ovr_and_rarity(rng):
    roll = rng.random()
    if roll < 0.06:
        ovr = rng.randint(88, 95)
        return ovr, 4  # Diamond
    if roll < 0.22:
        ovr = rng.randint(82, 87)
        return ovr, 3  # Gold
    if roll < 0.55:
        ovr = rng.randint(75, 81)
        return ovr, 2  # Silver
    ovr = rng.randint(68, 74)
    return ovr, 1  # Bronze / Common


SYNTHETIC_STARTER_IDS = frozenset(list(range(1001, 1015)) + list(range(2001, 2013)))


def _card_from_roster_player(src):
    card = _make_card(
        src["id"],
        src["first_name"],
        src["last_name"],
        src["position"],
        src["ovr"],
        rarity=src["rarity_id"],
        team_id=src.get("team_id", 1),
        is_pitcher=bool(src.get("is_pitcher")),
        role=src.get("role") or "SP",
    )
    card["roster_player_id"] = src["roster_player_id"]
    if src.get("online_id"):
        card["online_id"] = int(src["online_id"])
    card["team_id"] = int(src.get("team_id", 0))
    card["mlb_team_id"] = int(src.get("mlb_team_id", card["team_id"]))
    card["original_team_id"] = int(src.get("original_team_id", card["team_id"]))
    card["actionshot_handle"] = str(src.get("actionshot_handle", ""))
    card["actionshot_id"] = int(src.get("actionshot_id", src.get("roster_player_id", src.get("id", 0))))
    card["has_actionshot"] = bool(src.get("has_actionshot", False))
    card["i_am_legend"] = bool(src.get("i_am_legend", False))
    card["jersey_number"] = int(src.get("jersey_number", 1))
    card["bats"] = src.get("bats", "R")
    card["throws"] = src.get("throws", "R")
    for field in _ATTR_SYNC_FIELDS:
        if field in src:
            card[field] = int(src[field])
    for list_field in _ATTR_LIST_SYNC_FIELDS:
        if list_field in src:
            card[list_field] = list(src[list_field])
    for bio_field in _BIO_INT_SYNC_FIELDS:
        if bio_field in src:
            card[bio_field] = int(src[bio_field])
    for bio_bool in _BIO_BOOL_SYNC_FIELDS:
        if bio_bool in src:
            card[bio_bool] = bool(src[bio_bool])
    return card


def build_real_starter_squad(roster_players):
    """Build a balanced 26-man MLB 16 starter squad from local live_roster.zip players.

    Returns (cards_list, squad_dict) on success, or (None, None) if the pool is too small.
    """
    if not roster_players or len(roster_players) < 26:
        return None, None

    rng = random.SystemRandom()
    used_ids = set()

    def _pick_starter(pos_filter, role_filter, ovr_range):
        is_pit = (pos_filter == ("P",))
        lo, hi = ovr_range
        # 1. Exact position + role + OVR range
        cands = [
            p for p in roster_players
            if p["id"] not in used_ids
            and p["position"] in pos_filter
            and (role_filter is None or p.get("role") in role_filter)
            and lo <= p["ovr"] <= hi
        ]
        # 2. Relax OVR range
        if not cands:
            cands = [
                p for p in roster_players
                if p["id"] not in used_ids
                and p["position"] in pos_filter
                and (role_filter is None or p.get("role") in role_filter)
            ]
        # 3. Relax role filter
        if not cands:
            cands = [
                p for p in roster_players
                if p["id"] not in used_ids and p["position"] in pos_filter
            ]
        # 4. Any unused hitter or pitcher
        if not cands:
            cands = [
                p for p in roster_players
                if p["id"] not in used_ids and bool(p.get("is_pitcher")) == is_pit
            ]
        if not cands:
            return None
        chosen = rng.choice(cands)
        used_ids.add(chosen["id"])
        return _card_from_roster_player(chosen)

    lineup_slots = [
        (("C",), None),
        (("1B",), None),
        (("2B",), None),
        (("3B",), None),
        (("SS",), None),
        (("LF",), None),
        (("CF",), None),
        (("RF",), None),
        (("1B", "LF", "RF", "3B"), None),
    ]
    silver_idxs = set(rng.sample(range(9), 2))
    lineup_cards = []
    for idx, (pfilt, rfilt) in enumerate(lineup_slots):
        ovr_rng = (78, 82) if idx in silver_idxs else (64, 76)
        card = _pick_starter(pfilt, rfilt, ovr_rng)
        if card is None:
            return None, None
        lineup_cards.append(card)

    bench_slots = [
        (("C",), None, (62, 74)),
        (("1B", "2B", "3B", "SS"), None, (62, 74)),
        (("1B", "2B", "3B", "SS"), None, (62, 74)),
        (("LF", "CF", "RF"), None, (62, 74)),
        (("LF", "CF", "RF"), None, (62, 74)),
    ]
    bench_cards = []
    for pfilt, rfilt, ovr_rng in bench_slots:
        card = _pick_starter(pfilt, rfilt, ovr_rng)
        if card is None:
            return None, None
        bench_cards.append(card)

    sp_cards = []
    for idx in range(5):
        ovr_rng = (78, 82) if idx == 0 else (64, 76)
        card = _pick_starter(("P",), ("SP",), ovr_rng)
        if card is None:
            return None, None
        sp_cards.append(card)

    rp_cards = []
    for idx in range(7):
        if idx == 6:
            card = _pick_starter(("P",), ("CP",), (74, 81))
        else:
            card = _pick_starter(("P",), ("RP",), (62, 75))
        if card is None:
            return None, None
        rp_cards.append(card)

    cards = lineup_cards + bench_cards + sp_cards + rp_cards
    squad = {
        "lineup": [c["id"] for c in lineup_cards],
        "bench": [c["id"] for c in bench_cards],
        "starters": [c["id"] for c in sp_cards],
        "relief": [c["id"] for c in rp_cards],
    }
    if (
        len(cards) != 26
        or len(squad["lineup"]) != 9
        or len(squad["bench"]) != 5
        or len(squad["starters"]) != 5
        or len(squad["relief"]) != 7
    ):
        return None, None
    return cards, squad


def _roll_real_pack_cards(roster_players, mode="standard", count=6):
    """Roll real MLB 16 cards from roster_players with fun tiered odds."""
    rng = random.SystemRandom()
    hitters = [p for p in roster_players if not p.get("is_pitcher")]
    pitchers = [p for p in roster_players if p.get("is_pitcher")]

    if mode == "position":
        want_flags = [False] * count
    elif mode == "pitchers":
        want_flags = [True] * count
    elif count == 6:
        want_flags = [False, False, False, False, True, True]
    else:
        want_flags = [rng.random() < 0.35 for _ in range(count)]

    def _pick_from(pool, min_rarity=None, max_rarity=None, used=()):
        candidates = [
            p for p in pool
            if p["id"] not in used
            and (min_rarity is None or p["rarity_id"] >= min_rarity)
            and (max_rarity is None or p["rarity_id"] <= max_rarity)
        ]
        if not candidates:
            candidates = [p for p in pool if p["id"] not in used] or pool
        return rng.choice(candidates)

    out = []
    used_ids = set()
    for i, want_p in enumerate(want_flags):
        pool = pitchers if want_p else hitters
        if not pool:
            pool = roster_players
        # Slot 0 guarantees at least Silver+ (rarity >= 2); last slot rolls boosted odds
        if i == 0:
            r = rng.random()
            if r < 0.08:
                src = _pick_from(pool, min_rarity=4, used=used_ids)
            elif r < 0.35:
                src = _pick_from(pool, min_rarity=3, used=used_ids)
            else:
                src = _pick_from(pool, min_rarity=2, used=used_ids)
        else:
            r = rng.random()
            if r < 0.04:
                src = _pick_from(pool, min_rarity=4, used=used_ids)
            elif r < 0.16:
                src = _pick_from(pool, min_rarity=3, max_rarity=3, used=used_ids)
            elif r < 0.42:
                src = _pick_from(pool, min_rarity=2, max_rarity=2, used=used_ids)
            elif r < 0.78:
                src = _pick_from(pool, min_rarity=1, max_rarity=1, used=used_ids)
            else:
                src = _pick_from(pool, max_rarity=0, used=used_ids)

        used_ids.add(src["id"])
        out.append(_card_from_roster_player(src))
    return out


def _resolve_skill_tier(skill_level):
    """Resolve MLB 16 engine difficulty ('1'..'5' = Rookie..Legend, '0' = Beginner -> Rookie) or tier name."""
    if skill_level is not None:
        raw = str(skill_level).strip()
        if raw.isdigit():
            val = int(raw)
            if val <= 1:
                return VSCPU_SKILL_LEVELS[0]
            if val <= len(VSCPU_SKILL_LEVELS):
                return VSCPU_SKILL_LEVELS[val - 1]
            return VSCPU_SKILL_LEVELS[-1]
        low = raw.lower()
        for tier in VSCPU_SKILL_LEVELS:
            if tier["name"].lower() == low:
                return tier
    return VSCPU_SKILL_LEVELS[0]


def _roll_weighted_postgame_cards(roster_players, tier, *, won=True, count=10, rng=None):
    """Roll unique postgame pick cards using difficulty tier rarity weights."""
    rng = rng or random.SystemRandom()
    if not roster_players:
        return []
    common_w = int(tier.get("common", 50))
    bronze_w = int(tier.get("bronze", 32))
    silver_w = int(tier.get("silver", 13))
    gold_w = int(tier.get("gold", 4))
    diamond_w = int(tier.get("diamond", 1))
    if not won:
        lost_gold = gold_w - (gold_w // 2)
        lost_dia = diamond_w - (diamond_w // 2)
        gold_w //= 2
        diamond_w //= 2
        common_w += lost_gold
        bronze_w += lost_dia
    weights = (common_w, bronze_w, silver_w, gold_w, diamond_w)
    buckets = {r: [] for r in range(5)}
    for p in roster_players:
        r = max(0, min(4, int(p.get("rarity_id", 0))))
        buckets[r].append(p)

    out = []
    used_ids = set()
    total_w = sum(weights)
    for _ in range(count):
        if total_w > 0:
            roll = rng.uniform(0, total_w)
            acc = 0.0
            want_r = 0
            for r_idx, w in enumerate(weights):
                acc += w
                if roll <= acc:
                    want_r = r_idx
                    break
        else:
            want_r = 0

        chosen = None
        for dist in range(5):
            order = (want_r,) if dist == 0 else (want_r - dist, want_r + dist)
            for cand_r in order:
                if 0 <= cand_r <= 4:
                    avail = [p for p in buckets[cand_r] if p["id"] not in used_ids]
                    if avail:
                        chosen = rng.choice(avail)
                        break
            if chosen is not None:
                break
        if chosen is None:
            chosen = rng.choice(roster_players)
        used_ids.add(chosen["id"])
        out.append(_card_from_roster_player(chosen))
    return out


def default_pack_pool(next_id, mode="standard", count=6):
    """Generate fictional player cards for a local pack or reward pool."""
    firsts = ("Leo", "Max", "Nico", "Troy", "Zane", "Reid", "Eli", "Gabe", "Hector", "Rico")
    lasts = ("Vargas", "Harper", "Keller", "Silva", "Boyd", "Stone", "Kim", "Ross", "Flynn", "Diaz")
    rng = random.SystemRandom()
    out = []
    for i in range(count):
        if mode == "position":
            is_p = False
        elif mode == "pitchers":
            is_p = True
        else:
            is_p = (i >= max(1, count - 2)) if count == 6 else (rng.random() < 0.35)
        ovr, rarity = _roll_ovr_and_rarity(rng)
        pos = "P" if is_p else rng.choice(POSITIONS[1:9])
        role = rng.choice(("SP", "RP", "CP")) if is_p else ""
        out.append(_make_card(
            next_id + i, rng.choice(firsts), rng.choice(lasts),
            pos, ovr, rarity=rarity, team_id=rng.randint(1, 30), is_pitcher=is_p, role=role
        ))
    return out


def default_team():
    p_h, p_s, p_b = _hsv_to_ps3(210, 80, 65)
    s_h, s_s, s_b = _hsv_to_ps3(0, 0, 95)
    t_h, t_s, t_b = _hsv_to_ps3(35, 90, 85)
    return {
        "id": TEAM_ID,
        "name": "Local Legends",
        "location": "Local",
        "abbreviation": "LOC",
        "audio_comm_name": 0,
        "audio_comm_location": 0,
        "stadium_id": 1,
        "home_stadium_id": 1,
        "home_uniform_id": 1,
        "away_uniform_id": 1,
        "home_uniform_team_id": 1,
        "away_uniform_team_id": 1,
        "primary_hue": p_h,
        "primary_saturation": p_s,
        "primary_brightness": p_b,
        "secondary_hue": s_h,
        "secondary_saturation": s_s,
        "secondary_brightness": s_b,
        "tertiary_hue": t_h,
        "tertiary_saturation": t_s,
        "tertiary_brightness": t_b,
        "logo_id": 0,
        "logo_version": 1,
        "created": False,
        "uniform": {},
    }


def _now_iso():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


_PITCHER_ENERGY_KEYS = (
    "sp_slot_1", "sp_slot_2", "sp_slot_3", "sp_slot_4", "sp_slot_5",
    "releiver_slot_1", "releiver_slot_2", "releiver_slot_3", "releiver_slot_4",
    "releiver_slot_5", "releiver_slot_6", "releiver_slot_7",
    "closer_slot_1",
)


def default_daily_login():
    return {
        "last_claim_date": "",
        "stamps": 0,
        "total_claims": 0,
        "first_login_claimed": False,
    }


def default_pitcher_rotation_energy():
    return {k: 100 for k in _PITCHER_ENERGY_KEYS}


def _new_profile_data(online_id="PS3Player", stubs=DEFAULT_STUBS, tickets=DEFAULT_TICKETS, roster_players=None):
    cards = None
    squad = None
    if roster_players:
        cards, squad = build_real_starter_squad(roster_players)
    if cards is None or squad is None:
        cards = starter_cards()
        squad = {
            "lineup": [1001, 1002, 1003, 1004, 1005, 1006, 1007, 1008, 1009],
            "bench": [1010, 1011, 1012, 1013, 1014],
            "starters": [2001, 2002, 2003, 2004, 2005],
            "relief": [2006, 2007, 2008, 2009, 2010, 2011, 2012],
        }
    inventory = {str(c["id"]): c for c in cards}
    return {
        "schema": 1,
        "player_id": TEAM_ID,
        "username": online_id,
        "favorite_team_id": 1,
        "policy_accepted": True,
        "wallet": {"stubs": stubs, "tickets": tickets},
        "rating": 1500,
        "wins": 0,
        "losses": 0,
        "ranked_wins": 0,
        "ranked_losses": 0,
        "team_stats": {},
        "team": default_team(),
        "inventory": inventory,
        "items": {},
        "next_item_id": 5000,
        "next_purchase_id": 1,
        "next_game_id": 100001,
        "pending_games": {},
        "packs": [
            {
                "id": 10081,
                "item_id": 10081,
                "type_id": 4,
                "name": "Standard Pack",
                "type": 1,
                "quantity": 5,
                "cost": 1000,
                "price": 1000,
                "texture_name": "16_standardpack",
                "description": SHOP_PACK_BY_ID[10081]["description"],
            }
        ],
        "squad": squad,
        "stadiums": [1, 2, 3],
        "logos": {},
        "games": [],
        "cloud_saves": [],
        "tutorial_screens": [],
        "new_tags": [],
        "collections_claimed": [],
        "achievements_claimed": [],
        "packs_opened": 0,
        "dd_player": None,
        "equipped_items": {str(i): 0 for i in range(1, 14)},
        "market_orders": [],
        "market_completed": [],
        "next_order_id": 1,
        "market_has_new_completed": False,
        "daily_login": default_daily_login(),
        "pending_rewards": [],
        "pitcher_rotation_energy": default_pitcher_rotation_energy(),
        "last_login": _now_iso(),
    }


def _pick_replacement_for_group(inv, squad, group_name, exclude_ids=()):
    """Pick the highest-OVR unused card compatible with group_name."""
    used = {int(x) for x in exclude_ids if x is not None}
    for gname in ("lineup", "bench", "starters", "relief"):
        for cid in squad.get(gname, []):
            used.add(int(cid))
    ranked = sorted(
        (
            (int(cid_s), card)
            for cid_s, card in inv.items()
            if isinstance(card, dict) and int(cid_s) not in used
        ),
        key=lambda item: (-int(item[1].get("ovr", 0)), -int(item[1].get("rarity_id", 0)), item[0]),
    )
    if not ranked:
        return None
    if group_name == "starters":
        for cid, card in ranked:
            if _is_pitcher_card(card) and str(card.get("role") or card.get("display_position") or "").strip().upper() in ("", "SP"):
                return cid
        for cid, card in ranked:
            if _is_pitcher_card(card):
                return cid
    elif group_name == "relief":
        for cid, card in ranked:
            if _is_pitcher_card(card) and str(card.get("role") or card.get("display_position") or "").strip().upper() in (*_RP_ROLES, "CP"):
                return cid
        for cid, card in ranked:
            if _is_pitcher_card(card):
                return cid
    else:
        for cid, card in ranked:
            if not _is_pitcher_card(card):
                return cid
    return ranked[0][0]


class LocalProfile:
    """Atomic JSON-backed local profile for MLB 16 online & Diamond Dynasty."""

    def __init__(self, path, *, online_id="PS3Player", stubs=DEFAULT_STUBS, tickets=DEFAULT_TICKETS, roster_players=None):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            self.data = json.loads(self.path.read_text(encoding="utf-8"))
            if online_id and not self.data.get("username"):
                self.data["username"] = online_id
            changed = self._migrate_legacy_data()
            if roster_players and self.upgrade_synthetic_starters(roster_players):
                changed = False  # already saved
            if changed:
                self.save()
        else:
            self.data = _new_profile_data(
                online_id=online_id, stubs=stubs, tickets=tickets, roster_players=roster_players
            )
            self.save()

    def upgrade_synthetic_starters(self, roster_players):
        """Migrate 32-bit online_id cards to 16-bit PLAYER_ID and replace unmapped starters."""
        if not roster_players:
            return False
        by_rid = {int(p["roster_player_id"]): p for p in roster_players}
        by_oid = {
            int(p["online_id"]): p
            for p in roster_players
            if p.get("online_id") and int(p["online_id"]) != int(p["roster_player_id"])
        }
        inv = self.data.setdefault("inventory", {})
        squad = self.data.get("squad", {})
        changed = False

        # Step A: Migrate already-owned real MLBPA cards from 32-bit online_id -> 16-bit PLAYER_ID
        oid_remap = {}
        for old_key in list(inv.keys()):
            try:
                old_id = int(old_key)
            except ValueError:
                continue
            src = by_oid.get(old_id)
            if not src:
                continue
            new_id = int(src["roster_player_id"])
            new_key = str(new_id)
            card = inv.pop(old_key)
            oid_remap[old_id] = new_id
            card["id"] = new_id
            card["item_id"] = new_id
            card["roster_player_id"] = new_id
            card["online_id"] = old_id
            if new_key in inv:
                inv[new_key]["quantity"] = int(inv[new_key].get("quantity", 1)) + int(card.get("quantity", 1))
            else:
                inv[new_key] = card
            changed = True

        if oid_remap:
            for grp in ("lineup", "bench", "starters", "relief"):
                if grp in squad:
                    squad[grp] = [oid_remap.get(int(cid), int(cid)) for cid in squad[grp]]
            changed = True

        # Step B: Replace legacy synthetic / unmapped starter IDs (not in by_rid)
        current_ids = []
        for grp in ("lineup", "bench", "starters", "relief"):
            current_ids.extend(int(x) for x in squad.get(grp, []))

        needs_squad_upgrade = bool(current_ids) and any(cid not in by_rid for cid in current_ids)
        if needs_squad_upgrade:
            cards, new_squad = build_real_starter_squad(roster_players)
            if cards is not None and new_squad is not None:
                remove_ids = {cid for cid in current_ids if cid not in by_rid}
                remove_ids.update(sid for sid in SYNTHETIC_STARTER_IDS if sid not in by_rid)
                for rid_rm in remove_ids:
                    inv.pop(str(rid_rm), None)
                for card in cards:
                    self._add_card_to_inventory(card)
                self.data["squad"] = new_squad
                changed = True

        # Step C: Refresh team_id / actionshot / handedness / attribute metadata on all matching MLBPA cards
        for card in inv.values():
            rid = int(card.get("roster_player_id", card.get("id", 0)) or 0)
            if "actionshot_id" not in card and rid > 0:
                card["actionshot_id"] = rid
                changed = True
            src = by_rid.get(rid)
            if not src:
                continue
            updates = [
                ("team_id", int(src.get("team_id", 0))),
                ("mlb_team_id", int(src.get("mlb_team_id", src.get("team_id", 0)))),
                ("original_team_id", int(src.get("original_team_id", src.get("team_id", 0)))),
                ("actionshot_handle", str(src.get("actionshot_handle", ""))),
                ("actionshot_id", int(src.get("actionshot_id", src.get("roster_player_id", src.get("id", 0))))),
                ("has_actionshot", bool(src.get("has_actionshot", False))),
                ("i_am_legend", bool(src.get("i_am_legend", False))),
            ]
            for field in ("bats", "throws"):
                if field in src:
                    updates.append((field, str(src[field])))
            for field in _ATTR_SYNC_FIELDS:
                if field in src:
                    updates.append((field, int(src[field])))
            for list_field in _ATTR_LIST_SYNC_FIELDS:
                if list_field in src:
                    updates.append((list_field, list(src[list_field])))
            for bio_field in _BIO_INT_SYNC_FIELDS:
                if bio_field in src:
                    updates.append((bio_field, int(src[bio_field])))
            for bio_bool in _BIO_BOOL_SYNC_FIELDS:
                if bio_bool in src:
                    updates.append((bio_bool, bool(src[bio_bool])))
            for field, val in updates:
                if card.get(field) != val:
                    card[field] = val
                    changed = True

        if changed:
            self.save()
        return changed

    def _migrate_legacy_data(self):
        changed = False
        if "items" not in self.data:
            self.data["items"] = {}
            changed = True
        if "next_purchase_id" not in self.data:
            self.data["next_purchase_id"] = 1
            changed = True
        if "next_game_id" not in self.data:
            self.data["next_game_id"] = 100001
            changed = True
        if "pending_games" not in self.data or not isinstance(self.data["pending_games"], dict):
            self.data["pending_games"] = {}
            changed = True
        for p in self.data.get("packs", []):
            if p.get("id") == 9001:
                meta = SHOP_PACK_BY_ID[10081]
                p["id"] = 10081
                p["item_id"] = 10081
                p["type_id"] = 4
                p["name"] = meta["name"]
                p["cost"] = meta["cost"]
                p["price"] = meta["cost"]
                p["texture_name"] = meta["texture_name"]
                p["description"] = meta["description"]
                changed = True
            elif p.get("id") in SHOP_PACK_BY_ID:
                meta = SHOP_PACK_BY_ID[p["id"]]
                for k in ("item_id", "type_id", "texture_name", "description", "cost"):
                    if k not in p:
                        p[k] = meta[k]
                        changed = True
            tex = str(p.get("texture_name", ""))
            _legacy_pack_tex = {
                "15_Standardpack": "16_standardpack",
                "15_Positionpack": "16_positionpack",
                "15_Pitcherspack": "16_pitcherspack",
                "StandardPack": "16_standardpack",
                "PositionPack": "16_positionpack",
                "PitcherPack": "16_pitcherspack",
                "StandardPack10": "16_box_10packs",
                "StandardPack20": "16_box_20packs",
                "LegendPack": "16_standardpack",
            }
            if tex in _legacy_pack_tex:
                p["texture_name"] = _legacy_pack_tex[tex]
                changed = True
            elif tex.startswith("15_"):
                p["texture_name"] = "16_standardpack"
                changed = True
        for it in self.data.get("items", {}).values():
            if not isinstance(it, dict):
                continue
            if "texture_name" in it:
                new_tex = _resolve_item_texture_name(it["texture_name"])
                if new_tex != it["texture_name"]:
                    it["texture_name"] = new_tex
                    changed = True
            raw_it = it.get("raw_attrs")
            if isinstance(raw_it, dict) and "texture_name" in raw_it:
                new_raw_tex = _resolve_item_texture_name(raw_it["texture_name"])
                if new_raw_tex != raw_it["texture_name"]:
                    raw_it["texture_name"] = new_raw_tex
                    changed = True
        for card in self.data.get("inventory", {}).values():
            if "type_id" not in card:
                card["type_id"] = 0
                changed = True
        if "tutorial_screens" not in self.data or not isinstance(self.data["tutorial_screens"], list):
            self.data["tutorial_screens"] = []
            changed = True
        if "new_tags" not in self.data or not isinstance(self.data["new_tags"], list):
            self.data["new_tags"] = []
            changed = True
        for k, default in (
            ("collections_claimed", []),
            ("achievements_claimed", []),
            ("packs_opened", 0),
            ("dd_player", None),
            ("equipped_items", {str(i): 0 for i in range(1, 14)}),
            ("market_orders", []),
            ("market_completed", []),
            ("next_order_id", 1),
            ("market_has_new_completed", False),
            ("daily_login", default_daily_login()),
            ("pending_rewards", []),
            ("pitcher_rotation_energy", default_pitcher_rotation_energy()),
        ):
            if k not in self.data:
                self.data[k] = copy.deepcopy(default)
                changed = True
        dl = self.data.get("daily_login")
        if not isinstance(dl, dict):
            self.data["daily_login"] = default_daily_login()
            changed = True
        else:
            for dk, dv in default_daily_login().items():
                if dk not in dl:
                    dl[dk] = dv
                    changed = True
        if not isinstance(self.data.get("pending_rewards"), list):
            self.data["pending_rewards"] = []
            changed = True
        pe = self.data.get("pitcher_rotation_energy")
        if not isinstance(pe, dict):
            self.data["pitcher_rotation_energy"] = default_pitcher_rotation_energy()
            changed = True
        else:
            for pk in _PITCHER_ENERGY_KEYS:
                if pk not in pe:
                    pe[pk] = 100
                    changed = True
        # Upgrade exact legacy default HSV (degree/pct scale) to PS3 0..255 byte scale.
        team = self.data.get("team")
        if isinstance(team, dict) and (
            team.get("primary_hue") == 210
            and team.get("primary_saturation") == 80
            and team.get("primary_brightness") == 65
            and team.get("secondary_brightness") == 95
            and team.get("tertiary_brightness") == 85
        ):
            team["primary_hue"], team["primary_saturation"], team["primary_brightness"] = _hsv_to_ps3(210, 80, 65)
            team["secondary_hue"], team["secondary_saturation"], team["secondary_brightness"] = _hsv_to_ps3(0, 0, 95)
            team["tertiary_hue"], team["tertiary_saturation"], team["tertiary_brightness"] = _hsv_to_ps3(35, 90, 85)
            changed = True
        # Migrate legacy dd_player to PS3 sentinel roster_player_id=-1 (func_007286D8(arena, -1)).
        dd_plr = self.data.get("dd_player")
        if isinstance(dd_plr, dict):
            if dd_plr.get("id") != DD_PLAYER_ID:
                dd_plr["id"] = DD_PLAYER_ID
                changed = True
            if dd_plr.get("roster_player_id") != DD_PLAYER_ROSTER_ID:
                dd_plr["roster_player_id"] = DD_PLAYER_ROSTER_ID
                changed = True
            if not dd_plr.get("is_dd_player"):
                dd_plr["is_dd_player"] = True
                changed = True
            if not isinstance(dd_plr.get("pitch_types"), list) or len(dd_plr["pitch_types"]) != 5:
                dd_plr["pitch_types"] = list(_DEFAULT_DD_PITCH_TYPES)
                changed = True
            if not isinstance(dd_plr.get("pitch_types_6"), list) or len(dd_plr["pitch_types_6"]) != 6:
                dd_plr["pitch_types_6"] = list(dd_plr["pitch_types"][:5]) + [255]
                changed = True
            had_full_base = isinstance(dd_plr.get("base_attrs"), dict) and all(
                k in dd_plr["base_attrs"] for k in _DD_BASE_ATTR_KEYS
            )
            _ensure_dd_player_base_attrs(dd_plr)
            if not had_full_base:
                changed = True
            if dd_plr.get("appearance"):
                parsed_app_dict = _parse_appearance_dict(dd_plr.get("appearance"))
                if parsed_app_dict:
                    cur_app_dict = dd_plr.get("appearance_dict")
                    if not isinstance(cur_app_dict, dict) or any(k not in cur_app_dict for k in parsed_app_dict):
                        dd_plr["appearance_dict"] = parsed_app_dict
                        changed = True
            inv_map = self.data.setdefault("inventory", {})
            inv_entry = inv_map.get(str(DD_PLAYER_ID))
            if inv_entry is not dd_plr or (isinstance(inv_entry, dict) and inv_entry.get("roster_player_id") != DD_PLAYER_ROSTER_ID):
                inv_map[str(DD_PLAYER_ID)] = dd_plr
                changed = True
        # Heal invalid non-pitcher, non-DD cards stuck in starters/relief (e.g. from cross-group DD swaps).
        squad_map = self.data.get("squad")
        inv_map = self.data.get("inventory", {}) or {}
        if isinstance(squad_map, dict) and inv_map:
            for gname in ("starters", "relief"):
                gslots = squad_map.get(gname)
                if not isinstance(gslots, list):
                    continue
                for j, cid in enumerate(gslots):
                    c = inv_map.get(str(cid))
                    if isinstance(c, dict) and not c.get("is_dd_player") and not _is_pitcher_card(c):
                        repl = _pick_replacement_for_group(inv_map, squad_map, gname, {cid})
                        if repl is not None:
                            gslots[j] = repl
                            changed = True
        # Backfill season_2015 from saved boxscores if an earlier run marked player_stats_applied with 0 matches.
        inv = self.data.get("inventory", {}) or {}
        game_logs = self.data.get("game_logs", {}) or {}
        if game_logs and not any(c.get("season_2015") for c in inv.values() if isinstance(c, dict)):
            for g in self.data.get("games", []):
                if not isinstance(g, dict):
                    continue
                gid_str = str(g.get("id", ""))
                if g.get("has_boxscore") and gid_str in game_logs:
                    g["player_stats_applied"] = False
                    parsed_box = _parse_saved_boxscore(self, g)
                    if _apply_boxscore_player_stats(self, g, parsed_box):
                        changed = True
        return changed

    @classmethod
    def from_name(cls, profile_dir, name, *, online_id="PS3Player", stubs=DEFAULT_STUBS, tickets=DEFAULT_TICKETS, roster_players=None):
        if not PROFILE_NAME_RE.match(name):
            raise ValueError(f"Invalid profile name: {name!r}")
        return cls(
            Path(profile_dir) / f"{name}.json",
            online_id=online_id,
            stubs=stubs,
            tickets=tickets,
            roster_players=roster_players,
        )

    def save(self):
        payload = json.dumps(self.data, indent=2, sort_keys=True)
        with _PROFILE_SAVE_LOCK:
            tmp = self.path.with_suffix(f"{self.path.suffix}.{threading.get_ident()}.tmp")
            tmp.write_text(payload, encoding="utf-8")
            for attempt in range(5):
                try:
                    os.replace(tmp, self.path)
                    return
                except PermissionError:
                    if attempt == 4:
                        try:
                            tmp.unlink(missing_ok=True)
                        except OSError:
                            pass
                        raise
                    time.sleep(0.05)

    @property
    def player_id(self):
        return int(self.data.get("player_id", TEAM_ID))

    @property
    def username(self):
        return str(self.data.get("username", "PS3Player"))

    @property
    def stubs(self):
        return int(self.data.get("wallet", {}).get("stubs", DEFAULT_STUBS))

    @property
    def tickets(self):
        return int(self.data.get("wallet", {}).get("tickets", DEFAULT_TICKETS))

    def has_team(self):
        return bool(self.data.get("team", {}).get("created", False))

    def touch_login(self, username=None):
        if username:
            self.data["username"] = xml_text(username, 32)
        self.data["last_login"] = _now_iso()
        self.save()

    def get_tutorial_screens(self):
        raw = self.data.get("tutorial_screens", [])
        if not isinstance(raw, list):
            return []
        seen = set()
        out = []
        for entry in raw:
            name = xml_text(entry, 128).strip()
            if name and name not in seen:
                seen.add(name)
                out.append(name)
        return out

    def merge_tutorial_screens_from_xml(self, raw_data):
        if raw_data is None:
            return False
        if isinstance(raw_data, bytes):
            text = raw_data.decode("utf-8", errors="replace")
        else:
            text = str(raw_data)
        text = text.replace("\x00", "").strip()
        if not text:
            return False
        try:
            root = ET.fromstring(text)
        except ET.ParseError:
            try:
                root = ET.fromstring(f"<_wrap>{text}</_wrap>")
            except ET.ParseError:
                return False
        existing = self.data.setdefault("tutorial_screens", [])
        if not isinstance(existing, list):
            existing = []
            self.data["tutorial_screens"] = existing
        seen = {xml_text(s, 128).strip() for s in existing if str(s).strip()}
        added = False
        for node in root.findall(".//tutorial_screens/screen"):
            name = xml_text(node.attrib.get("name", ""), 128).strip()
            if name and name not in seen:
                seen.add(name)
                existing.append(name)
                added = True
        if added:
            self.save()
        return added

    def get_new_tags(self):
        raw = self.data.get("new_tags", [])
        if not isinstance(raw, list):
            return []
        seen = set()
        out = []
        for entry in raw:
            name = xml_text(entry, 128).strip()
            if name and name not in seen:
                seen.add(name)
                out.append(name)
        return out

    def merge_new_tags_from_xml(self, raw_data):
        if raw_data is None:
            return False
        if isinstance(raw_data, bytes):
            text = raw_data.decode("utf-8", errors="replace")
        else:
            text = str(raw_data)
        text = text.replace("\x00", "").strip()
        if not text:
            return False
        try:
            root = ET.fromstring(text)
        except ET.ParseError:
            try:
                root = ET.fromstring(f"<_wrap>{text}</_wrap>")
            except ET.ParseError:
                return False
        existing = self.data.setdefault("new_tags", [])
        if not isinstance(existing, list):
            existing = []
            self.data["new_tags"] = existing
        seen = {xml_text(s, 128).strip() for s in existing if str(s).strip()}
        added = False
        for node in root.findall(".//new_tags/tag"):
            name = xml_text(node.attrib.get("name", ""), 128).strip()
            if name and name not in seen:
                seen.add(name)
                existing.append(name)
                added = True
        if added:
            self.save()
        return added

    def update_team(self, params, files=None, mark_created=False):
        team = self.data.setdefault("team", default_team())
        text_fields = ("name", "location", "abbreviation")
        int_fields = (
            "audio_comm_name", "audio_comm_location", "stadium_id", "home_stadium_id",
            "home_uniform_id", "away_uniform_id", "home_uniform_team_id", "away_uniform_team_id",
            "primary_hue", "primary_saturation", "primary_brightness",
            "secondary_hue", "secondary_saturation", "secondary_brightness",
            "tertiary_hue", "tertiary_saturation", "tertiary_brightness",
            "logo_id",
        )
        for k in text_fields:
            if k in params and params[k] != "":
                team[k] = xml_text(params[k], 64)
        for k in int_fields:
            if k in params and params[k] != "":
                team[k] = bounded_int(params[k], team.get(k, 0))
        for k, v in params.items():
            if k.startswith("uniform_"):
                team.setdefault("uniform", {})[k] = xml_text(v, 1024)
        if files:
            for fname, info in files.items():
                data = info.get("data", b"")
                if data:
                    slot = _resolve_logo_slot(params, fname=fname, default="1")
                    team["logo_version"] = int(team.get("logo_version", 1)) + 1
                    self.data.setdefault("logos", {})[slot] = {
                        "version": team["logo_version"],
                        "b64": base64.b64encode(data).decode("ascii"),
                        "md5": hashlib.md5(data).hexdigest(),
                        "sha256": hashlib.sha256(data).hexdigest(),
                        "bytes": len(data),
                    }
        elif params.get("data"):
            data = _decode_b64_param(params.get("data"))
            if data:
                slot = _resolve_logo_slot(params, fname=None, default="0")
                team["logo_version"] = int(team.get("logo_version", 1)) + 1
                self.data.setdefault("logos", {})[slot] = {
                    "version": team["logo_version"],
                    "b64": base64.b64encode(data).decode("ascii"),
                    "md5": hashlib.md5(data).hexdigest(),
                    "sha256": hashlib.sha256(data).hexdigest(),
                    "bytes": len(data),
                }
        if mark_created:
            team["created"] = True
        self.save()
        return team

    def get_logo_bytes(self, slot):
        slot_str = str(slot)
        logos = self.data.get("logos", {})
        entry = logos.get(slot_str)
        if entry:
            b64 = entry.get("b64")
            if b64:
                try:
                    return base64.b64decode(b64)
                except Exception:
                    return None
        if self.has_team() and slot_str in _DEFAULT_LOGO_SLOTS:
            if slot_str != "0":
                main_entry = logos.get("0")
                if main_entry and main_entry.get("b64"):
                    try:
                        return base64.b64decode(main_entry["b64"])
                    except Exception:
                        pass
            return build_default_logo_bin(self.data.get("team", {}))
        return None

    def buy_dlc_item(self, item_ref):
        """Buy a pack from SHOP_PACKS using Stubs; return (purchase_id, error)."""
        meta = None
        if isinstance(item_ref, int) or str(item_ref).isdigit():
            meta = SHOP_PACK_BY_ID.get(int(item_ref))
        if meta is None:
            meta = SHOP_PACK_BY_SKU.get(str(item_ref).strip().upper())
        if meta is None:
            return None, "Item not found."
        cost = int(meta["cost"])
        if self.stubs < cost:
            return None, "Insufficient Stubs."

        self.data.setdefault("wallet", {"stubs": DEFAULT_STUBS, "tickets": DEFAULT_TICKETS})
        self.data["wallet"]["stubs"] = self.stubs - cost

        packs = self.data.setdefault("packs", [])
        existing = next((p for p in packs if int(p.get("id", 0)) == meta["id"]), None)
        if existing is not None:
            existing["quantity"] = int(existing.get("quantity", 0)) + 1
        else:
            packs.append({
                "id": meta["id"],
                "item_id": meta["id"],
                "type_id": 4,
                "name": meta["name"],
                "type": 1,
                "quantity": 1,
                "cost": cost,
                "price": cost,
                "texture_name": meta["texture_name"],
                "description": meta["description"],
            })

        purchase_id = int(self.data.get("next_purchase_id", 1))
        self.data["next_purchase_id"] = purchase_id + 1
        self.save()
        return purchase_id, None

    def _add_card_to_inventory(self, card):
        inv = self.data.setdefault("inventory", {})
        key = str(card["id"])
        if key in inv:
            inv[key]["quantity"] = int(inv[key].get("quantity", 1)) + 1
        else:
            stored = copy.copy(card)
            stored["quantity"] = 1
            inv[key] = stored

    def open_pack(self, pack_id=None, catalog_items=None, roster_players=None):
        packs = self.data.setdefault("packs", [])
        chosen = None
        for p in packs:
            if p.get("quantity", 0) > 0 and (pack_id is None or int(p.get("id", 0)) == int(pack_id)):
                chosen = p
                break
        if chosen is None:
            return []
        chosen["quantity"] = int(chosen.get("quantity", 0)) - 1
        chosen_id = int(chosen.get("id", 10081))
        mode = "position" if chosen_id == 10142 else ("pitchers" if chosen_id == 10143 else "standard")
        if roster_players:
            pulled = _roll_real_pack_cards(roster_players, mode=mode, count=6)
        else:
            next_id = int(self.data.get("next_item_id", 5000))
            pulled = default_pack_pool(next_id, mode=mode, count=6)
            self.data["next_item_id"] = next_id + len(pulled)
        for card in pulled:
            self._add_card_to_inventory(card)

        self.data["packs_opened"] = int(self.data.get("packs_opened", 0)) + 1

        if catalog_items:
            rng = random.SystemRandom()
            owned_items = self.data.setdefault("items", {})
            for _ in range(2):
                picked = copy.copy(rng.choice(catalog_items))
                ikey = str(picked["id"])
                if ikey in owned_items:
                    owned_items[ikey]["quantity"] = int(owned_items[ikey].get("quantity", 1)) + 1
                else:
                    owned_items[ikey] = copy.copy(picked)
                    owned_items[ikey]["quantity"] = 1
                picked["quantity"] = 1
                pulled.append(picked)

        self.save()
        return pulled

    def create_postgame_picks(self, roster_players=None, *, skill_level=None, won=True, rng=None):
        rng = rng or random.SystemRandom()
        if roster_players:
            tier = _resolve_skill_tier(skill_level)
            candidates = _roll_weighted_postgame_cards(
                roster_players, tier, won=won, count=10, rng=rng
            )
        else:
            next_id = int(self.data.get("next_item_id", 5000))
            candidates = default_pack_pool(next_id, mode="standard", count=10)
            self.data["next_item_id"] = next_id + len(candidates)
        winner_idx = rng.randrange(len(candidates))
        other_idxs = [i for i in range(len(candidates)) if i != winner_idx]
        last_idx = rng.choice(other_idxs) if other_idxs else winner_idx
        winner = candidates[winner_idx]
        self._add_card_to_inventory(winner)
        self.save()
        return candidates, winner_idx, last_idx

    def assign_player(self, group, slot_idx, item_id):
        squad = self.data.setdefault("squad", {})
        if group not in GROUP_SIZES:
            return False
        inv = self.data.get("inventory", {})
        target_id = None
        if str(item_id).strip() == str(DD_PLAYER_ROSTER_ID) and isinstance(self.data.get("dd_player"), dict) and str(DD_PLAYER_ID) in inv:
            target_id = DD_PLAYER_ID
        elif str(item_id) in inv:
            target_id = int(item_id)
        else:
            try:
                want_int = int(item_id)
            except (TypeError, ValueError):
                return False
            for k, card in inv.items():
                raw_rpid = card.get("roster_player_id", card.get("id"))
                if raw_rpid is None:
                    continue
                try:
                    rpid = int(raw_rpid)
                except (TypeError, ValueError):
                    continue
                if rpid == want_int:
                    target_id = int(k)
                    break
        if target_id is None:
            return False
        slots = squad.setdefault(group, [])
        idx = max(0, min(GROUP_SIZES[group] - 1, slot_idx))
        while len(slots) <= idx:
            slots.append(target_id)
        old_id = int(slots[idx])
        if old_id == target_id:
            return True

        # If target_id already occupies another slot in the active squad, swap cleanly if compatible;
        # otherwise backfill the vacated slot with a compatible unused card (prevents SS in Rotation).
        old_card = inv.get(str(old_id)) or {}
        for gname in ("lineup", "bench", "starters", "relief"):
            gslots = squad.get(gname, [])
            for j, existing in enumerate(gslots):
                if (gname != group or j != idx) and int(existing) == target_id:
                    old_compat = bool(old_card.get("is_dd_player")) or (
                        _is_pitcher_card(old_card) == (gname in ("starters", "relief"))
                    )
                    if old_compat:
                        gslots[j] = old_id
                    else:
                        repl = _pick_replacement_for_group(inv, squad, gname, {target_id, old_id})
                        gslots[j] = repl if repl is not None else old_id
                    break

        slots[idx] = target_id
        self.save()
        return True

    def swap_players(self, group1, slot1, group2, slot2):
        squad = self.data.setdefault("squad", {})
        g1 = squad.get(group1)
        g2 = squad.get(group2)
        if not g1 or not g2:
            return False
        if not (0 <= slot1 < len(g1) and 0 <= slot2 < len(g2)):
            return False
        g1[slot1], g2[slot2] = g2[slot2], g1[slot1]
        self.save()
        return True

    def generate_best_lineup(self):
        inv = self.data.get("inventory", {})
        if len(inv) < 26:
            return False

        def _sort_key(item):
            cid_s, card = item
            return (
                -int(card.get("ovr", 0)),
                -int(card.get("rarity_id", 0)),
                str(card.get("last_name", "")),
                str(card.get("first_name", "")),
                int(cid_s),
            )

        ranked = sorted(inv.items(), key=_sort_key)
        used = set()

        def _pick(predicate):
            for cid_s, card in ranked:
                cid = int(cid_s)
                if cid in used:
                    continue
                if predicate(card):
                    used.add(cid)
                    return cid
            return None

        lineup = []
        for pos_name in ("C", "1B", "2B", "3B", "SS", "LF", "CF", "RF"):
            cid = _pick(lambda c, pn=pos_name: _card_matches_pos_filter(c, pn))
            if cid is None:
                cid = _pick(lambda c: not _is_pitcher_card(c))
            if cid is None:
                return False
            lineup.append(cid)

        dh_cid = _pick(lambda c: not _is_pitcher_card(c))
        if dh_cid is None:
            return False
        lineup.append(dh_cid)

        bench = []
        for _ in range(GROUP_SIZES["bench"]):
            cid = _pick(lambda c: not _is_pitcher_card(c))
            if cid is None:
                return False
            bench.append(cid)

        starters = []
        for _ in range(GROUP_SIZES["starters"]):
            cid = _pick(lambda c: _card_matches_pos_filter(c, "SP"))
            if cid is None:
                cid = _pick(lambda c: _is_pitcher_card(c))
            if cid is None:
                return False
            starters.append(cid)

        cp_cid = _pick(lambda c: _card_matches_pos_filter(c, "CP"))
        if cp_cid is None:
            cp_cid = _pick(lambda c: _card_matches_pos_filter(c, "RP"))
        if cp_cid is None:
            cp_cid = _pick(lambda c: _is_pitcher_card(c))
        if cp_cid is None:
            return False

        relievers = []
        for _ in range(GROUP_SIZES["relief"] - 1):
            cid = _pick(lambda c: _card_matches_pos_filter(c, "RP"))
            if cid is None:
                cid = _pick(lambda c: _is_pitcher_card(c))
            if cid is None:
                return False
            relievers.append(cid)
        relievers.append(cp_cid)

        self.data["squad"] = {
            "lineup": lineup,
            "bench": bench,
            "starters": starters,
            "relief": relievers,
        }
        self.save()
        return True

    def create_game(self, params=None, *, is_cpu_game=False):
        params = params or {}
        game_id = int(self.data.get("next_game_id", 100001))
        if game_id <= 0:
            game_id = 100001
        self.data["next_game_id"] = game_id + 1
        raw_opp_rating = (
            params.get("game[opp_rating]")
            or params.get("game[remote_rating]")
            or params.get("opp_rating")
            or params.get("remote_rating")
        )
        opp_rating = bounded_int(raw_opp_rating, 0, minimum=1) if raw_opp_rating not in (None, "") else 0
        pending = self.data.setdefault("pending_games", {})
        pending[str(game_id)] = {
            "id": game_id,
            "game_id": game_id,
            "timestamp": _now_iso(),
            "host_player_id": bounded_int(params.get("game[host_player_id]"), self.player_id),
            "host_team_id": bounded_int(params.get("game[host_team_id]"), self.player_id),
            "remote_player_id": bounded_int(params.get("game[remote_player_id]"), 0),
            "remote_team_id": bounded_int(params.get("game[remote_team_id]"), 0),
            "game_type": xml_text(params.get("game[game_type]", "ARENA"), 32),
            "stadium": xml_text(params.get("game[stadium]", ""), 64),
            "is_cpu_game": bool(is_cpu_game),
            "cpu_team": xml_text(params.get("cpu_team", params.get("game[cpu_team]", "")), 64),
            "opp_rating": opp_rating,
            "settled": False,
        }
        self.save()
        return game_id

    def record_game(self, params, files=None, *, settle=True, force_loss=False, friendly_quit=False):
        params = params or {}
        pending = self.data.setdefault("pending_games", {})
        games = self.data.setdefault("games", [])

        raw_gid = params.get("game_id", params.get("id"))
        gid_int = bounded_int(raw_gid, 0) if raw_gid is not None and str(raw_gid).strip() != "" else 0
        pending_entry = pending.get(str(gid_int)) if gid_int else None
        existing_entry = next((g for g in games if g.get("id") == gid_int), None) if gid_int else None

        if not gid_int and pending:
            # Fall back to the most recent unsettled pending game when game_id is omitted.
            for k in sorted(pending.keys(), key=lambda x: int(x) if x.isdigit() else 0, reverse=True):
                if not pending[k].get("settled"):
                    gid_int = int(pending[k]["id"])
                    pending_entry = pending[k]
                    existing_entry = next((g for g in games if g.get("id") == gid_int), None)
                    break

        if not gid_int:
            gid_int = int(self.data.get("next_game_id", 100001))
            if gid_int <= 0:
                gid_int = 100001
            self.data["next_game_id"] = gid_int + 1

        has_runs = "stats[b_runs]" in params and "stats[opp_b_runs]" in params
        if has_runs:
            my_runs = bounded_int(params.get("stats[b_runs]"), 0, minimum=0)
            opp_runs = bounded_int(params.get("stats[opp_b_runs]"), 0, minimum=0)
            is_complete = str(params.get("stats[is_complete]", "true")).strip().lower() not in ("false", "0")
            won = is_complete and (my_runs > opp_runs)
        else:
            my_runs = bounded_int(params.get("stats[b_runs]"), 0, minimum=0)
            opp_runs = bounded_int(params.get("stats[opp_b_runs]"), 0, minimum=0)
            won = str(params.get("win", params.get("result", "1"))).lower() in ("1", "true", "win", "w")

        stats_update = {}
        if has_runs or "stats[b_runs]" in params or "stats[opp_b_runs]" in params:
            stats_update.update({
                "my_runs": my_runs,
                "opp_runs": opp_runs,
                "my_hits": bounded_int(params.get("stats[b_hits]"), 0, minimum=0),
                "opp_hits": bounded_int(params.get("stats[opp_b_hits]"), 0, minimum=0),
                "my_errors": bounded_int(params.get("stats[f_errors]"), 0, minimum=0),
                "opp_errors": bounded_int(params.get("stats[opp_f_errors]"), 0, minimum=0),
                "innings": max(1, bounded_int(params.get("stats[innings_played]"), 9, minimum=1)),
                "win_p_name": xml_text(params.get("stats[win_p_name]", ""), 64),
                "lose_p_name": xml_text(params.get("stats[lose_p_name]", ""), 64),
                "save_p_name": xml_text(params.get("stats[save_p_name]", ""), 64),
            })

        already_settled = bool(
            (existing_entry and existing_entry.get("settled"))
            or (pending_entry and pending_entry.get("settled"))
        )

        raw_opp_rating = (
            params.get("opp_rating")
            or params.get("opponent_rating")
            or params.get("stats[opp_rating]")
            or params.get("remote_rating")
        )
        param_opp_rating = bounded_int(raw_opp_rating, 0, minimum=1) if raw_opp_rating not in (None, "") else 0

        if existing_entry is not None:
            if stats_update:
                existing_entry.update(stats_update)
                if has_runs and not already_settled:
                    existing_entry["won"] = won
            if param_opp_rating > 0 and not already_settled:
                existing_entry["opp_rating"] = param_opp_rating
            if files:
                existing_entry["attachments"] = sorted(set(existing_entry.get("attachments", [])) | set(files.keys()))
            entry = existing_entry
        else:
            reward = 250 if won else 100
            entry = {
                "id": gid_int,
                "game_id": gid_int,
                "timestamp": (pending_entry or {}).get("timestamp") or _now_iso(),
                "won": won,
                "reward_stubs": reward,
                "game_type": (pending_entry or {}).get("game_type", "ARENA"),
                "host_player_id": (pending_entry or {}).get("host_player_id", self.player_id),
                "host_team_id": (pending_entry or {}).get("host_team_id", self.player_id),
                "remote_player_id": (pending_entry or {}).get("remote_player_id", 0),
                "remote_team_id": (pending_entry or {}).get("remote_team_id", 0),
                "stadium": (pending_entry or {}).get("stadium", ""),
                "is_cpu_game": bool((pending_entry or {}).get("is_cpu_game", False)),
                "cpu_team": (pending_entry or {}).get("cpu_team", xml_text(params.get("cpu_team", ""), 64)),
                "opp_rating": param_opp_rating or int((pending_entry or {}).get("opp_rating", 0) or 0),
                "my_runs": 1 if won else 0,
                "opp_runs": 0 if won else 1,
                "my_hits": 0,
                "opp_hits": 0,
                "my_errors": 0,
                "opp_errors": 0,
                "innings": 9,
                "win_p_name": "",
                "lose_p_name": "",
                "save_p_name": "",
                "attachments": sorted(files.keys()) if files else [],
                "settled": False,
            }
            if stats_update:
                entry.update(stats_update)
            games.append(entry)

        if settle and not already_settled:
            cur_rating = int(self.data.get("rating", 1500))
            if friendly_quit:
                entry["friendly_quit"] = True
                entry["won"] = None
                entry["reward_stubs"] = 0
                entry["rating_init"] = cur_rating
                entry["rating_change"] = 0
                entry["rating_end"] = cur_rating
                if entry.get("opp_rating"):
                    opp_r = int(entry["opp_rating"])
                    entry["opp_rating_init"] = opp_r
                    entry["opp_rating_change"] = 0
                    entry["opp_rating_end"] = opp_r
                entry["settled"] = True
                if pending_entry is not None:
                    pending_entry["settled"] = True
                self.save()
                return entry

            if force_loss:
                won_final = False
                entry["won"] = False
                entry["forfeit"] = True
                entry["did_quit"] = True
            else:
                won_final = bool(entry.get("won", won))

            if force_loss:
                reward = 0
            else:
                reward = 250 if won_final else 100
                claimed_cols = len(self.data.get("collections_claimed", []) or [])
                if claimed_cols > 0:
                    reward = int(round(reward * (1.0 + 0.05 * claimed_cols)))
            entry["reward_stubs"] = reward
            if won_final:
                self.data["wins"] = int(self.data.get("wins", 0)) + 1
            else:
                self.data["losses"] = int(self.data.get("losses", 0)) + 1
            self.data.setdefault("wallet", {"stubs": DEFAULT_STUBS, "tickets": DEFAULT_TICKETS})
            self.data["wallet"]["stubs"] = int(self.data["wallet"].get("stubs", 0)) + reward
            if has_runs or "stats[b_at_bats]" in params or "stats[p_innings_pitched]" in params:
                ts = self.data.setdefault("team_stats", {})
                for key, param in (
                    ("b_at_bats", "stats[b_at_bats]"),
                    ("b_hits", "stats[b_hits]"),
                    ("b_runs", "stats[b_runs]"),
                    ("b_hr", "stats[b_hr]"),
                    ("b_sb", "stats[b_stolen_bases]"),
                    ("b_innings", "stats[innings_played]"),
                    ("p_earned_runs", "stats[p_earned_runs]"),
                    ("p_innings_pitched", "stats[p_innings_pitched]"),
                    ("p_k", "stats[p_k]"),
                    ("p_runs_allowed", "stats[p_runs_given_up]"),
                    ("p_hr_allowed", "stats[opp_b_hr]"),
                ):
                    ts[key] = int(ts.get(key, 0)) + bounded_int(params.get(param), 0, minimum=0)

            # Original MLB 16 DD rules: only ranked Head-to-Head games change Elo rating.
            # Play vs CPU and Extra Innings (CPU-controlled user squads) leave rating unchanged.
            if _is_rated_h2h_game(self, entry, params):
                if won_final:
                    self.data["ranked_wins"] = int(self.data.get("ranked_wins", 0)) + 1
                else:
                    self.data["ranked_losses"] = int(self.data.get("ranked_losses", 0)) + 1
                opp_before = int(entry.get("opp_rating") or 1500)
                raw_delta = _compute_elo_delta(cur_rating, opp_before, won_final)
                my_after = max(0, cur_rating + raw_delta)
                actual_delta = my_after - cur_rating
                opp_after = max(0, opp_before - actual_delta)
                self.data["rating"] = my_after
                entry["rating_init"] = cur_rating
                entry["rating_change"] = actual_delta
                entry["rating_end"] = my_after
                entry["opp_rating_init"] = opp_before
                entry["opp_rating_change"] = opp_after - opp_before
                entry["opp_rating_end"] = opp_after
            else:
                entry["rating_init"] = cur_rating
                entry["rating_change"] = 0
                entry["rating_end"] = cur_rating

            entry["reward_stubs"] = reward
            entry["settled"] = True
            if pending_entry is not None:
                pending_entry["settled"] = True

        energy_provided = update_pitcher_rotation_energy(self, params, save=False)
        if not energy_provided and settle and not already_settled:
            pe = self.data.setdefault("pitcher_rotation_energy", default_pitcher_rotation_energy())
            recovered = False
            for pk in _PITCHER_ENERGY_KEYS:
                cur_e = max(0, min(100, bounded_int(pe.get(pk, 100), 100, minimum=0, maximum=100)))
                if cur_e < 100:
                    pe[pk] = min(100, cur_e + 20)
                    recovered = True
            if recovered:
                _sync_squad_pitcher_energy(self)

        self.save()
        return entry


# ---------------------------------------------------------------------------
# XML serialization helpers
# ---------------------------------------------------------------------------

DEFAULT_ELO_K = 32
_AI_GAME_TYPE_TOKENS = ("XI", "EXTRA", "CPU")
_UNRANKED_GAME_TYPE_TOKENS = ("FRIENDLY", "EXHIBITION", "CASUAL", "CUSTOM", "PRACTICE")


def _compute_elo_delta(player_rating, opp_rating, won, k_factor=DEFAULT_ELO_K):
    """Standard Elo delta used for ranked Head-to-Head Diamond Dynasty games."""
    expected = 1.0 / (1.0 + 10.0 ** ((float(opp_rating) - float(player_rating)) / 400.0))
    score = 1.0 if won else 0.0
    return int(round(k_factor * (score - expected)))


def _is_ai_game(profile, entry, params=None):
    """Return True for Play vs. CPU or Extra Innings (CPU-controlled squad) games."""
    entry = entry or {}
    params = params or {}
    if entry.get("is_cpu_game"):
        return True
    game_type = str(entry.get("game_type") or params.get("game[game_type]") or "ARENA").upper()
    if any(tok in game_type for tok in _AI_GAME_TYPE_TOKENS):
        return True
    cpu_team = entry.get("cpu_team")
    if cpu_team not in (None, "") or params.get("cpu_team") not in (None, ""):
        return True
    remote_pid = bounded_int(entry.get("remote_player_id", params.get("game[remote_player_id]", 0)), 0)
    remote_tid = bounded_int(entry.get("remote_team_id", params.get("game[remote_team_id]", 0)), 0)
    host_pid = bounded_int(entry.get("host_player_id", params.get("game[host_player_id]", profile.player_id)), profile.player_id)
    if remote_pid in XI_CPU_TEAM_BY_ID or remote_tid in XI_CPU_TEAM_BY_ID or host_pid in XI_CPU_TEAM_BY_ID:
        return True
    opp_pid = remote_pid if host_pid == profile.player_id else host_pid
    if opp_pid <= 0 or opp_pid == profile.player_id:
        return True
    return False


def _is_rated_h2h_game(profile, entry, params=None):
    """Return True only for ranked Head-to-Head human-vs-human matches."""
    entry = entry or {}
    params = params or {}
    if entry.get("friendly_quit"):
        return False
    if _is_ai_game(profile, entry, params):
        return False
    game_type = str(entry.get("game_type") or params.get("game[game_type]") or "ARENA").upper()
    if any(tok in game_type for tok in _UNRANKED_GAME_TYPE_TOKENS):
        return False
    return True


def _rating_to_tier(rating):
    r = int(rating or 0)
    if r < 1350:
        return "Spring Training"
    if r < 1500:
        return "Regular Season"
    if r < 1650:
        return "Division Series"
    if r < 1800:
        return "Championship"
    return "World Series"


def _format_avg(hits, at_bats):
    if at_bats <= 0:
        return ".000"
    val = hits / at_bats
    if val >= 1.0:
        return "1.000"
    return f"{val:.3f}"[1:]


def _profile_team_stats_attrs(profile):
    ts = profile.data.get("team_stats", {}) or {}
    b_ab = int(ts.get("b_at_bats", 0))
    b_hits = int(ts.get("b_hits", 0))
    b_runs = int(ts.get("b_runs", 0))
    b_hr = int(ts.get("b_hr", 0))
    b_sb = int(ts.get("b_sb", 0))
    b_inn = float(ts.get("b_innings", 0))
    p_er = float(ts.get("p_earned_runs", 0))
    p_ip = float(ts.get("p_innings_pitched", 0))
    p_k = float(ts.get("p_k", 0))
    p_ra = float(ts.get("p_runs_allowed", 0))
    p_hra = float(ts.get("p_hr_allowed", 0))
    return {
        "team_avg": _format_avg(b_hits, b_ab),
        "team_home_runs_per_9": f"{b_hr * 9.0 / b_inn:.2f}" if b_inn > 0 else "0.00",
        "team_runs_per_9": f"{b_runs * 9.0 / b_inn:.2f}" if b_inn > 0 else "0.00",
        "team_stolen_bases_per_9": f"{b_sb * 9.0 / b_inn:.2f}" if b_inn > 0 else "0.00",
        "team_era": f"{p_er * 9.0 / p_ip:.2f}" if p_ip > 0 else "0.00",
        "team_strikeouts_per_9": f"{p_k * 9.0 / p_ip:.2f}" if p_ip > 0 else "0.00",
        "team_runs_against_per_9": f"{p_ra * 9.0 / p_ip:.2f}" if p_ip > 0 else "0.00",
        "team_home_runs_against_per_9": f"{p_hra * 9.0 / p_ip:.2f}" if p_ip > 0 else "0.00",
    }


def _derived_cpu_team_stats_attrs(team_avg, team_era, wins, losses):
    try:
        era_f = float(team_era)
    except (TypeError, ValueError):
        era_f = 3.75
    wp = float(wins) / max(1, int(wins) + int(losses))
    return {
        "team_avg": str(team_avg),
        "team_home_runs_per_9": f"{0.75 + wp * 0.55:.2f}",
        "team_runs_per_9": f"{3.40 + wp * 1.60:.2f}",
        "team_stolen_bases_per_9": f"{0.35 + wp * 0.45:.2f}",
        "team_era": str(team_era),
        "team_strikeouts_per_9": f"{6.80 + wp * 1.90:.2f}",
        "team_runs_against_per_9": f"{era_f + 0.35:.2f}",
        "team_home_runs_against_per_9": f"{max(0.55, era_f * 0.26):.2f}",
    }


def team_xml(profile):
    team = profile.data.get("team", default_team())
    rating = int(profile.data.get("rating", 1500))
    tier_name = _rating_to_tier(rating)
    tier_abbr = _TIER_ABBREV_MAP.get(tier_name, "ST")
    wins = int(profile.data.get("wins", 0))
    losses = int(profile.data.get("losses", 0))
    attrs = {
        "id": team.get("id", TEAM_ID),
        "player_id": profile.player_id,
        "name": team.get("name", "Local Legends"),
        "location": team.get("location", "Local"),
        "abbreviation": team.get("abbreviation", "LOC"),
        "username": profile.username,
        "tier": tier_name,
        "tier_abbrev": tier_abbr,
        "division": tier_name,
        "team_tier": tier_name,
        "audio_comm_name": team.get("audio_comm_name", 0),
        "audio_comm_location": team.get("audio_comm_location", 0),
        "stadium_id": team.get("stadium_id", 1),
        "home_stadium_id": team.get("home_stadium_id", 1),
        "home_uniform_id": team.get("home_uniform_id", 1),
        "away_uniform_id": team.get("away_uniform_id", 1),
        "home_uniform_team_id": team.get("home_uniform_team_id", 1),
        "away_uniform_team_id": team.get("away_uniform_team_id", 1),
        "primary_hue": team.get("primary_hue", 149),
        "primary_saturation": team.get("primary_saturation", 204),
        "primary_brightness": team.get("primary_brightness", 166),
        "secondary_hue": team.get("secondary_hue", 0),
        "secondary_saturation": team.get("secondary_saturation", 0),
        "secondary_brightness": team.get("secondary_brightness", 242),
        "tertiary_hue": team.get("tertiary_hue", 25),
        "tertiary_saturation": team.get("tertiary_saturation", 230),
        "tertiary_brightness": team.get("tertiary_brightness", 217),
        "logo_id": team.get("logo_id", 0),
        "logo_version": team.get("logo_version", 1),
        "has_team": 1 if team.get("created") else 0,
        "dh_enabled": "true" if team.get("dh_enabled") else "false",
        "budget": profile.stubs,
        "rating_escrow": 0,
        "uuid": str(uuid.uuid5(uuid.NAMESPACE_DNS, f"mlb15.team.{team.get('id', TEAM_ID)}")),
        "stubs": profile.stubs,
        "tickets": profile.tickets,
        "rating": rating,
        "team_rating": rating,
        "elo": rating,
        "rank": rating,
        "wins": wins,
        "losses": losses,
        "record": f"{wins}-{losses}",
        **_profile_team_stats_attrs(profile),
    }
    for k, v in (team.get("uniform") or {}).items():
        attrs[k] = v
    return elem("arena_team", attrs)


def _player_xml(card, tag="arena_player", extra=None):
    attrs = copy.copy(card)
    if extra:
        attrs.update(extra)
    for k, v in list(attrs.items()):
        if isinstance(v, (list, dict)):
            attrs.pop(k, None)
        elif isinstance(v, bool):
            attrs[k] = "true" if v else "false"
    return elem(tag, attrs)


def _card_ui_attrs(card):
    team_id = int(card.get("mlb_team_id", card.get("team_id", 0)))
    orig_team_id = int(card.get("original_team_id", team_id))
    is_legend = bool(card.get("i_am_legend", False)) or int(card.get("legend", 0) or 0) == 1
    is_pit = _is_pitcher_card(card)
    # func_004C61E0 clamps actionshot_id < 0 to 0 while func_004C6720 searches int16_t(id), so
    # negative IDs (e.g. DD player roster_player_id=-1) miss ActionGeneric.tx3 and render black.
    raw_ah_id = int(card.get("actionshot_id", card.get("roster_player_id", card.get("id", 0))))
    return {
        "bat_hand": str(card.get("bats", "R") or "R").strip().upper()[:1] or "R",
        "throw_hand": str(card.get("throws", "R") or "R").strip().upper()[:1] or "R",
        "team": team_id,
        # Card template has 31-page widgets (indices 0..29 MLB teams, 30=Free Agent/neutral); -1 wraps to uint8 255.
        "mlb_team_color": team_id if 0 <= team_id < 30 else (orig_team_id if 0 <= orig_team_id < 30 else 30),
        # Card template has 6-page rarity widgets (indices 0..5).
        "rarity_id": max(0, min(5, int(card.get("rarity_id", 1)))),
        # ItemCard switches to the vintage Legend layout when legend="1".
        "legend": 1 if is_legend else 0,
        # CardAttributes_Online radar chart fields
        "is_hitter": 0 if is_pit else 1,
        "pitch_velocity": int(card.get("velocity", 50)),
        "pitch_control": int(card.get("control", 50)),
        "pitch_movement": int(card.get("movement", 50)),
        # MLB 16 func_0024C23C requires BOTH actionshot_handle and actionshot_id to load card photos.
        "actionshot_handle": str(card.get("actionshot_handle", "")),
        "actionshot_id": raw_ah_id if 0 < raw_ah_id <= 32767 else 32767,
    }


def _clamp_stat(val):
    return max(0, min(99, int(round(val))))


def compute_squad_stats(profile):
    """Compute squad attributes (con, pwr, spd, def, pit, ovr) from active squad cards."""
    inv = profile.data.get("inventory", {})
    squad = profile.data.get("squad", {})

    hitter_weighted = []
    for group_name, weight in (("lineup", 2), ("bench", 1)):
        for cid in squad.get(group_name, []):
            card = inv.get(str(cid))
            if card:
                hitter_weighted.append((card, weight))

    pitcher_cards = []
    for group_name in ("starters", "relief"):
        for cid in squad.get(group_name, []):
            card = inv.get(str(cid))
            if card:
                pitcher_cards.append(card)

    if hitter_weighted:
        total_w = sum(w for _, w in hitter_weighted)
        con = sum(((float(c.get("contact_left", 0)) + float(c.get("contact_right", 0))) / 2.0) * w for c, w in hitter_weighted) / total_w
        pwr = sum(((float(c.get("power_left", 0)) + float(c.get("power_right", 0))) / 2.0) * w for c, w in hitter_weighted) / total_w
        spd = sum(float(c.get("speed", 0)) * w for c, w in hitter_weighted) / total_w
        defn = sum(
            (
                (
                    float(c.get("fielding_ability", 0))
                    + float(c.get("arm_strength", 0))
                    + float(c.get("arm_accuracy", 0))
                    + float(c.get("reaction_time", 0))
                )
                / 4.0
            )
            * w
            for c, w in hitter_weighted
        ) / total_w
    else:
        con = pwr = spd = defn = 0.0

    pit = (sum(float(c.get("ovr", 0)) for c in pitcher_cards) / len(pitcher_cards)) if pitcher_cards else 0.0
    all_cards = [c for c, _ in hitter_weighted] + pitcher_cards
    ovr = (sum(float(c.get("ovr", 0)) for c in all_cards) / len(all_cards)) if all_cards else 0.0

    return {
        "con": _clamp_stat(con),
        "pwr": _clamp_stat(pwr),
        "spd": _clamp_stat(spd),
        "def": _clamp_stat(defn),
        "pit": _clamp_stat(pit),
        "ovr": _clamp_stat(ovr),
    }


def _is_pitcher_card(card):
    return bool(card.get("is_pitcher")) or str(card.get("position", "")).strip().upper() in ("P", "SP", "RP", "CP")


def _card_all_positions_codes(card):
    if card.get("is_dd_player"):
        return [0, 1, 2, 3, 4, 5, 6, 7, 8]
    if _is_pitcher_card(card):
        return [0]
    raw_pos = str(card.get("position", "")).strip().upper()
    codes = []
    def _add(code):
        if 1 <= code <= 8 and code not in codes:
            codes.append(code)

    primary = _card_pos_code(card)
    if 1 <= primary <= 8:
        _add(primary)
    if raw_pos == "IF":
        for c in (2, 3, 4, 5):
            _add(c)
    elif raw_pos == "OF":
        for c in (6, 7, 8):
            _add(c)
    sec_map = (
        ("secondary_pos_c", 1),
        ("secondary_pos_1b", 2),
        ("secondary_pos_2b", 3),
        ("secondary_pos_3b", 4),
        ("secondary_pos_ss", 5),
        ("secondary_pos_lf", 6),
        ("secondary_pos_cf", 7),
        ("secondary_pos_rf", 8),
    )
    for key, code in sec_map:
        val = card.get(key)
        if val is True or str(val).strip().lower() in ("true", "1"):
            _add(code)
    if not codes:
        codes.append(2)
    return codes


def _card_all_positions_str(card):
    return ",".join(str(c) for c in _card_all_positions_codes(card))


def _card_matches_pos_filter(card, pos_filter):
    flt = str(pos_filter or "").strip().upper()
    if flt == "ALL":
        return True
    if flt == "DD":
        return bool(card.get("is_dd_player"))
    is_pit = _is_pitcher_card(card)
    if flt in ("SP", "RP", "CP"):
        if card.get("is_dd_player"):
            return True
        if not is_pit:
            return False
        role = str(card.get("role") or card.get("display_position") or "").strip().upper()
        if flt == "SP":
            return role == "" or role == "SP"
        if flt == "RP":
            return role in _RP_ROLES
        return role == "CP"
    if flt in POSITION_CODE:
        if is_pit:
            return False
        target_code = POSITION_CODE[flt]
        raw_pos = str(card.get("position", "")).strip().upper()
        if raw_pos == flt:
            return True
        return target_code in _card_all_positions_codes(card)
    return False


def _lineup_slot_pos_value(group_name, card, used_lineup_pos):
    if group_name in ("starters", "relief"):
        return 0
    if group_name == "bench":
        code = _card_pos_code(card)
        return code if 1 <= code <= 8 else 2
    raw_pos = str(card.get("position", "")).strip().upper()
    if raw_pos == "DH" and 9 not in used_lineup_pos:
        lineup_pos = 9
    else:
        cand = _card_pos_code(card)
        if 1 <= cand <= 8 and cand not in used_lineup_pos:
            lineup_pos = cand
        else:
            lineup_pos = next((p for p in range(1, 10) if p not in used_lineup_pos), 9)
    used_lineup_pos.add(lineup_pos)
    return lineup_pos


_POS_VAL_TO_NAME = {
    0: "P", 1: "C", 2: "1B", 3: "2B", 4: "3B", 5: "SS", 6: "LF", 7: "CF", 8: "RF", 9: "DH",
}


def squad_lineup_xml(profile):
    inv = profile.data.get("inventory", {})
    squad = profile.data.get("squad", {})
    group_chunks = []
    used_lineup_pos = set()
    for group_name in ("lineup", "bench", "starters", "relief"):
        ids = squad.get(group_name, [])
        items_xml = []
        for idx, cid in enumerate(ids):
            card = inv.get(str(cid))
            if not card:
                continue
            pos_val = _lineup_slot_pos_value(group_name, card, used_lineup_pos)
            rpid = int(card.get("roster_player_id", cid))
            ui_attrs = _card_ui_attrs(card)
            display_order = (
                _RELIEF_DISPLAY_ORDERS[idx]
                if group_name == "relief" and idx < len(_RELIEF_DISPLAY_ORDERS)
                else str(idx + 1)
            )
            hand_col = ui_attrs["throw_hand"] if group_name in ("starters", "relief") else ui_attrs["bat_hand"]
            if group_name == "lineup" and 1 <= pos_val <= 9:
                disp_pos = _POS_VAL_TO_NAME.get(pos_val, card.get("position", "1B"))
            else:
                disp_pos = card.get("display_position", card.get("role") or card.get("position", "1B"))
            items_xml.append(_player_xml(card, "position", {
                "slot": idx,
                "is_active": 1,
                "roster_id": int(cid),
                "roster_player_id": rpid,
                "pos_value": pos_val,
                "in_squad": 1,
                "display_position": disp_pos,
                "display_order": display_order,
                "bat_hand": hand_col,
                "throw_hand": ui_attrs["throw_hand"],
                "team": ui_attrs["team"],
                "mlb_team_color": ui_attrs["mlb_team_color"],
                "rarity_id": ui_attrs["rarity_id"],
                "legend": ui_attrs["legend"],
                "actionshot_handle": ui_attrs["actionshot_handle"],
                "actionshot_id": ui_attrs["actionshot_id"],
                "rank": int(card.get("rank", card.get("ovr", 75))),
                "all_positions": _card_all_positions_str(card),
                "mlb_team_id": int(card.get("mlb_team_id", card.get("team_id", 0))),
                "original_team_id": int(card.get("original_team_id", card.get("team_id", 0))),
            }))
        group_chunks.append(elem(group_name, {"count": len(items_xml)}, "".join(items_xml)))
    group_chunks.append(elem("stats", compute_squad_stats(profile)))
    return elem("arena_lineups", {"id": profile.player_id, "name": "Squad 1"}, "".join(group_chunks))


def _bool_str(val):
    return "true" if val else "false"


def _card_pos_code(card):
    raw = card.get("position", 2)
    if isinstance(raw, int):
        return max(0, min(8, raw))
    key = str(raw).strip().upper()
    if key in POSITION_CODE:
        return POSITION_CODE[key]
    try:
        return max(0, min(8, int(key)))
    except ValueError:
        return 0 if card.get("is_pitcher") else 2


def _card_hand_code(val):
    key = str(val if val is not None else "R").strip().upper()
    return HAND_CODE.get(key, 0)


def _card_player_attributes_str(card):
    ovr = max(0, min(99, int(card.get("ovr", card.get("rank", 75)))))
    is_pit = bool(card.get("is_pitcher"))
    fly_gb = max(0, min(255, int(card.get("bat_prc_fly_gb", 55))))
    l_fld = max(0, min(255, int(card.get("bat_prc_l_field", 35))))
    r_fld = max(0, min(255, int(card.get("bat_prc_r_field", 30))))

    raw_att = card.get("plr_att_20")
    if isinstance(raw_att, (list, tuple)) and len(raw_att) == 20:
        plr_att_20 = [max(0, min(255, int(v))) for v in raw_att]
    else:
        plr_att_20 = [
            ovr,
            int(card.get("contact_left", 50)),
            int(card.get("contact_right", 50)),
            int(card.get("power_left", 45)),
            int(card.get("power_right", 45)),
            int(card.get("batting_clutch", 50)),
            int(card.get("bunting_ability", 35)),
            int(card.get("drag_bunting_ability", 25)),
            int(card.get("plate_vision", 50)),
            int(card.get("plate_discipline", 50)),
            int(card.get("durability", 75)),
            int(card.get("baserunning_ability", 50)),
            int(card.get("speed", 55)),
            int(card.get("baserunning_ability", 50)),
            int(card.get("baserunning_aggression", 50)),
            int(card.get("arm_strength", 55)),
            int(card.get("arm_accuracy", 55)),
            int(card.get("fielding_ability", 55)),
            int(card.get("reaction_time", 55)),
            int(card.get("blocking", 0)),
        ]
        plr_att_20 = [max(0, min(255, int(v))) for v in plr_att_20]

    has_pitches = is_pit or bool(card.get("is_dd_player")) or bool(card.get("pitch_types"))
    raw_pt = card.get("pitch_types_6")
    if isinstance(raw_pt, (list, tuple)) and len(raw_pt) == 6:
        pitch_types_6 = [max(0, min(255, int(v))) for v in raw_pt]
    elif has_pitches:
        default_pts = list(_DEFAULT_DD_PITCH_TYPES) if card.get("is_dd_player") else [0, 3, 6, 8]
        pts = [max(0, min(255, int(v))) for v in (card.get("pitch_types") or default_pts)][:6]
        pitch_types_6 = pts + [255] * (6 - len(pts))
    else:
        pitch_types_6 = [255] * 6

    raw_pa = card.get("pitcher_atts_24")
    if isinstance(raw_pa, (list, tuple)) and len(raw_pa) == 24:
        pitcher_atts_24 = [max(0, min(255, int(v))) for v in raw_pa]
    elif has_pitches:
        ctrl = max(1, min(99, int(card.get("control", 65))))
        vel = max(1, min(99, int(card.get("velocity", 65))))
        brk = max(1, min(99, int(card.get("movement", 65))))
        p_ctrls = [max(1, min(99, int(v))) for v in (card.get("pitch_controls") or [ctrl] * 4)]
        p_vels = [max(1, min(99, int(v))) for v in (card.get("pitch_velocities") or [vel] * 4)]
        p_brks = [max(1, min(99, int(v))) for v in (card.get("pitch_breaks") or [brk] * 4)]
        slots = sum(1 for v in pitch_types_6 if v != 255)
        def _pad6(arr, fill):
            out = [arr[i] if i < len(arr) else fill for i in range(6)]
            for i in range(slots, 6):
                out[i] = 0
            return out
        pitcher_atts_24 = [
            max(0, min(255, int(card.get("stamina", 80)))),
            max(0, min(255, int(card.get("pitching_clutch", 60)))),
            max(0, min(255, int(card.get("hits_per_bf", 65)))),
            max(0, min(255, int(card.get("hr_per_bf", 65)))),
            max(0, min(255, int(card.get("k_per_bf", 65)))),
            max(0, min(255, int(card.get("bb_per_bf", 65)))),
            *_pad6(p_ctrls, ctrl),
            *_pad6(p_vels, vel),
            *_pad6(p_brks, brk),
        ]
    else:
        pitcher_atts_24 = [0] * 24

    return "|".join((
        str(ovr),
        str(fly_gb),
        str(l_fld),
        str(r_fld),
        ",".join(str(v) for v in plr_att_20),
        ",".join(str(v) for v in pitch_types_6),
        ",".join(str(v) for v in pitcher_atts_24),
    ))


def _parse_ip_thirds(val):
    if isinstance(val, int):
        return max(0, val)
    s = str(val or "0.0").strip()
    if "." in s:
        whole, frac = s.split(".", 1)
        try:
            return max(0, int(whole) * 3 + min(2, int(frac[:1] or 0)))
        except ValueError:
            return 0
    try:
        return max(0, int(s) * 3)
    except ValueError:
        return 0


def _career_stats_tuple(stats, is_pitcher):
    if not isinstance(stats, dict) or not stats:
        return (0, 0, 0, 0, 0, 0)
    if is_pitcher:
        er = max(0, min(0xFFFF, int(stats.get("er", 0))))
        ip_thirds = stats.get("ip_thirds")
        outs = _parse_ip_thirds(ip_thirds if ip_thirds is not None else stats.get("ip", "0.0"))
        outs = max(0, min(0xFFFF, int(outs)))
        w = max(0, min(0xFFFF, int(stats.get("w", 0))))
        l = max(0, min(0xFFFF, int(stats.get("l", 0))))
        sv = max(0, min(0xFFFF, int(stats.get("sv", 0))))
        so = max(0, min(0xFFFF, int(stats.get("so", 0))))
        return (er, outs, w, l, sv, so)
    return tuple(
        max(0, min(0xFFFF, int(stats.get(k, 0))))
        for k in ("ab", "h", "hr", "rbi", "sb", "so")
    )


def _arena_career_stats_str(card, is_pitcher):
    """Serialize non-zero (slot, 6x uint16) PLR_CAREER_STATS rows for C++ hook."""
    s2015 = _career_stats_tuple(card.get("season_2015") or {}, is_pitcher)
    s2014 = _career_stats_tuple(card.get("season_2014") or {}, is_pitcher)
    car = _career_stats_tuple(card.get("career_stats") or {}, is_pitcher)
    if any(s2015) and any(car):
        car = tuple(min(0xFFFF, a + b) for a, b in zip(car, s2015))
    elif any(s2015) and not any(car):
        car = tuple(min(0xFFFF, a + b) for a, b in zip(s2014, s2015))
    parts = []
    for slot, vals in ((0, s2015), (1, s2014), (28, car)):
        if any(vals):
            parts.append(f"{slot}:" + ",".join(str(v) for v in vals))
    return "|".join(parts)


def _arena_perm_stats_str(card, is_pitcher):
    """Serialize 2014 PERM_STATS row for C++ hook (PlayerCard reads PERM_STATS for 2014)."""
    s2014 = card.get("season_2014") or {}
    if not isinstance(s2014, dict) or not s2014:
        return ""
    if is_pitcher:
        ip_thirds = _parse_ip_thirds(
            s2014.get("ip_thirds") if s2014.get("ip_thirds") is not None else s2014.get("ip", "0.0")
        )
        vals = (
            max(0, min(0xFF, int(s2014.get("g", 0)))),
            max(0, min(0xFF, int(s2014.get("w", 0)))),
            max(0, min(0xFF, int(s2014.get("l", 0)))),
            max(0, min(0xFF, int(s2014.get("sv", 0)))),
            max(0, min(0xFFFF, int(s2014.get("hits", 0)))),
            max(0, min(0xFFFF, int(s2014.get("er", 0)))),
            max(0, min(0xFF, int(s2014.get("bb", 0)))),
            max(0, min(0xFFFF, int(s2014.get("so", 0)))),
            max(0, min(0xFFFF, int(ip_thirds))),
            max(0, min(0xFF, int(s2014.get("hr", 0)))),
        )
        return "P:" + ",".join(str(v) for v in vals) if any(vals) else ""
    h = max(0, min(0xFFFF, int(s2014.get("h", 0))))
    doubles = max(0, min(0xFF, int(s2014.get("doubles", 0))))
    triples = max(0, min(0xFF, int(s2014.get("triples", 0))))
    hr = max(0, min(0xFF, int(s2014.get("hr", 0))))
    tb = max(0, min(0xFFFF, int(s2014.get("tb", 0))))
    if tb == 0 and h > 0:
        tb = min(0xFFFF, h + doubles + 2 * triples + 3 * hr)
    vals = (
        max(0, min(0xFF, int(s2014.get("g", 0)))),
        max(0, min(0xFFFF, int(s2014.get("ab", 0)))),
        h,
        doubles,
        triples,
        hr,
        max(0, min(0xFFFF, int(s2014.get("r", 0)))),
        max(0, min(0xFFFF, int(s2014.get("rbi", 0)))),
        max(0, min(0xFFFF, int(s2014.get("so", 0)))),
        max(0, min(0xFF, int(s2014.get("bb", 0)))),
        max(0, min(0xFF, int(s2014.get("hbp", 0)))),
        max(0, min(0xFF, int(s2014.get("sf", 0)))),
        tb,
        max(0, min(0xFF, int(s2014.get("sb", 0)))),
    )
    return "B:" + ",".join(str(v) for v in vals) if any(vals) else ""


def _parse_appearance_dict(app_raw):
    if not app_raw:
        return None
    try:
        parsed_app = json.loads(app_raw)
    except Exception:
        return None
    if not isinstance(parsed_app, dict):
        return None
    app_obj = parsed_app.get("player") if isinstance(parsed_app.get("player"), dict) else parsed_app
    if not isinstance(app_obj, dict):
        return None
    out = {}
    for k, v in app_obj.items():
        if isinstance(v, list):
            out[str(k)] = [int(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else x for x in v]
        elif not isinstance(v, dict):
            out[str(k)] = v
    return out or None


def _format_appearance_value(val):
    if isinstance(val, (list, tuple)):
        return ",".join(str(x) for x in val)
    return str(val)


def _arena_player_attrs(card, *, is_active, rwodh_pos=-1, rwodh_ord=-1, role=0,
                        pitching_role=None, pitching_position=None, jersey_number=None,
                        appearance_keys=None):
    cid = int(card.get("id", 0))
    roster_pid = int(card.get("roster_player_id", cid))
    first_name = str(card.get("first_name", "") or "")
    last_name = str(card.get("last_name", "") or "")
    if not first_name and not last_name:
        parts = str(card.get("name", "Player One")).split(" ", 1)
        first_name = parts[0]
        last_name = parts[1] if len(parts) > 1 else ""

    is_pitcher = bool(card.get("is_pitcher")) or (pitching_role is not None and pitching_role != 0)
    pos_code = 0 if is_pitcher else _card_pos_code(card)
    if pos_code == 0 and not is_pitcher:
        pos_code = 2

    raw_pos = str(card.get("position", "")).strip().upper()
    sec_keys = (
        "secondary_pos_c",
        "secondary_pos_1b",
        "secondary_pos_2b",
        "secondary_pos_3b",
        "secondary_pos_ss",
        "secondary_pos_lf",
        "secondary_pos_cf",
        "secondary_pos_rf",
    )
    if any(k in card for k in sec_keys):
        sec_pos = {k: _bool_str(bool(card.get(k, False))) for k in sec_keys}
    elif card.get("is_dd_player"):
        sec_pos = {k: "true" for k in sec_keys}
    else:
        sec_pos = {
            "secondary_pos_c": "false",
            "secondary_pos_1b": "true" if raw_pos == "IF" else "false",
            "secondary_pos_2b": "false",
            "secondary_pos_3b": "true" if raw_pos == "IF" else "false",
            "secondary_pos_ss": "true" if raw_pos == "IF" else "false",
            "secondary_pos_lf": "true" if raw_pos == "OF" else "false",
            "secondary_pos_cf": "false",
            "secondary_pos_rf": "true" if raw_pos == "OF" else "false",
        }

    raw_jnum = card.get("jersey_number")
    try:
        card_jnum = int(raw_jnum) if raw_jnum is not None else 0
    except (TypeError, ValueError):
        card_jnum = 0
    if card.get("is_dd_player") and raw_jnum is not None and 0 <= card_jnum <= 100:
        jnum = card_jnum
    elif 1 <= card_jnum <= 99:
        jnum = card_jnum
    elif jersey_number is not None:
        jnum = jersey_number
    else:
        jnum = (abs(cid) % 99) + 1

    # On BCUS01089, player.role for pitchers is 0=SP, 1=RP, 2=CP (matches ROSTERS_PS3.BIN),
    # whereas pitching_role is the CDataArena bullpen/rotation slot (1=SP, 2=CP, 3=SU, 4=MRP, 5=LRP).
    if is_pitcher:
        role_str = str(card.get("role") or card.get("display_position") or "SP").strip().upper()
        if pitching_role == 1:
            player_role = 0
        elif pitching_role == 2:
            player_role = 2
        elif pitching_role in (3, 4, 5):
            player_role = 1
        else:
            player_role = _PITCH_ROLE_CODE.get(role_str, int(role) if int(role) in (0, 1, 2) else 1)
    else:
        player_role = 0

    ovr = int(card.get("ovr", card.get("rank", 75)))
    attrs = {
        "id": cid,
        **({"item_id": cid} if cid != DD_PLAYER_ID else {}),
        "roster_player_id": roster_pid,
        "first_name": first_name,
        "last_name": last_name,
        "age": int(card.get("age", 25)),
        "birthplace": int(card.get("birthplace", 0)),
        "ethnicity": int(card.get("ethnicity", 0)),
        "weight": max(0, int(card.get("weight", 205)) - 100),
        "height": int(card.get("height", 73)),
        "skin_tone": int(card.get("skin_tone", 2)),
        "position": pos_code,
        "role": int(player_role),
        "service_years": int(card.get("service_years", 2)),
        "mlb_service_years": int(card.get("service_years", 2)),
        "mlb_service_days": int(card.get("mlb_service_days", 0)),
        "throw_hand": _card_hand_code(card.get("throws", card.get("throw_hand", "R"))),
        "bat_hand": _card_hand_code(card.get("bats", card.get("bat_hand", "R"))),
        **sec_pos,
        "has_actionshot": _bool_str(bool(card.get("has_actionshot", False))),
        "i_am_legend": _bool_str(bool(card.get("i_am_legend", False))),
        "series_id": int(card.get("series_id", 10003 if card.get("i_am_legend", False) else 1337)),
        "rarity_id": min(4, max(0, int(card.get("rarity_id", 0)))),
        "card_year": int(card.get("card_year") or 2016),
        "matchup_rating": int(card.get("matchup_rating") or 0),
        "stars": int(card.get("stars") or 0),
        "team_id": int(card.get("team_id", 0)),
        "original_team_id": int(card.get("original_team_id", card.get("team_id", 0))),
        "jersey_number": int(jnum),
        "original_jersey_number": int(jnum),
        "first_name_id": int(card.get("first_name_id", 0)),
        "last_name_id": int(card.get("last_name_id", 0)),
        "anim_walkup": int(card.get("anim_walkup", 0)),
        "anim_take_pitch_strike": int(card.get("anim_take_pitch_strike", 0)),
        "anim_practice_swing": int(card.get("anim_practice_swing", 0)),
        "anim_stride": int(card.get("anim_stride", 0)),
        "anim_take_pitch": int(card.get("anim_take_pitch", 0)),
        "anim_miss": int(card.get("anim_miss", 0)),
        "anim_homerun_left": int(card.get("anim_homerun_left", 0)),
        "anim_homerun_right": int(card.get("anim_homerun_right", 0)),
        "anim_follow_through": int(card.get("anim_follow_through", 0)),
        "is_active": _bool_str(is_active),
        "rwodh_pos": int(rwodh_pos),
        "rwodh_ord": int(rwodh_ord),
        "ovr": ovr,
        "rank": ovr,
        "potential": int(card.get("potential", ovr)),
        "energy": max(0, min(100, int(card.get("energy", 100)))),
        "player_stats": str(max(0, min(100, int(card.get("energy", 100))))),
        "player_attributes": _card_player_attributes_str(card),
    }
    if cid != DD_PLAYER_ID and roster_pid >= 0:
        ah_handle = str(card.get("actionshot_handle") or "").strip()
        ah_id = int(card.get("actionshot_id") or (roster_pid if ah_handle else 0))
        if ah_handle:
            attrs["actionshot_handle"] = ah_handle
        if ah_id > 0:
            attrs["actionshot_id"] = ah_id
    career_str = _arena_career_stats_str(card, is_pitcher=is_pitcher)
    if career_str:
        attrs["career_stats"] = career_str
    perm_str = _arena_perm_stats_str(card, is_pitcher=is_pitcher)
    if perm_str:
        attrs["perm_stats"] = perm_str
    if pitching_role is not None and pitching_position is not None:
        attrs["pitching_role"] = int(pitching_role)
        attrs["pitching_position"] = int(pitching_position)
    if is_pitcher or card.get("is_dd_player") or card.get("pitch_types"):
        pts = list(card.get("pitch_types") or (_DEFAULT_DD_PITCH_TYPES if card.get("is_dd_player") else ()))
        for p_idx in range(5):
            if p_idx < len(pts):
                attrs[f"pitch_type_{p_idx + 1}"] = int(pts[p_idx])
    app_dict = card.get("appearance_dict")
    if appearance_keys and isinstance(app_dict, dict) and app_dict:
        attrs["player_appearances"] = "|".join(
            _format_appearance_value(app_dict.get(k, 0)) for k in appearance_keys
        )
    return attrs


def _attribute_names_xml():
    return elem("attribute_names", text="|".join(ARENA_ATTRIBUTE_NAMES))


def arena_players_xml(profile, roster_players=None):
    """Serialize <arena_players total="N"> matching BCUS01089 parsers."""
    inv = profile.data.get("inventory", {})
    squad = profile.data.get("squad", {})
    seen = set()
    selected = []

    def _select(cid, card=None, **kw):
        key = str(cid)
        if key in seen:
            return
        resolved = card if isinstance(card, dict) else inv.get(key)
        if not resolved:
            return
        seen.add(key)
        resolved = _enrich_card_from_roster(resolved, roster_players)
        selected.append((resolved, kw))

    # 1. Starting lineup (9 active hitters, unique rwodh_pos in 1..9 & rwodh_ord in 0..8)
    # Active position players must emit pitching_role="0" pitching_position="0":
    # func_00729708 requires both attributes on every is_active="true" player and
    # dispatches role=0 through func_008F154C into active position-player slots 30..69.
    used_pos = set()
    for idx, cid in enumerate(squad.get("lineup", [])[:9]):
        card = inv.get(str(cid))
        if not card or str(cid) in seen:
            continue
        raw_pos = str(card.get("position", "")).strip().upper()
        if raw_pos == "DH" and 9 not in used_pos:
            lineup_pos = 9
        else:
            cand = _card_pos_code(card)
            if 1 <= cand <= 8 and cand not in used_pos:
                lineup_pos = cand
            else:
                lineup_pos = next((p for p in range(1, 10) if p not in used_pos), 9)
        used_pos.add(lineup_pos)
        _select(
            cid,
            is_active=True,
            rwodh_pos=lineup_pos,
            rwodh_ord=idx,
            role=0,
            pitching_role=0,
            pitching_position=0,
        )

    # 2. Bench hitters (first 4 active => 13 active hitters; rest inactive so active total = 25)
    for idx, cid in enumerate(squad.get("bench", [])):
        if idx < 4:
            _select(
                cid,
                is_active=True,
                rwodh_pos=-1,
                rwodh_ord=-1,
                role=0,
                pitching_role=0,
                pitching_position=0,
            )
        else:
            _select(cid, is_active=False, rwodh_pos=-1, rwodh_ord=-1, role=0)

    pe = profile.data.get("pitcher_rotation_energy") or {}

    # 3. Starting rotation (5 active SP, pitching_role=1, pitching_position=0..4)
    for idx, cid in enumerate(squad.get("starters", [])[:5]):
        sp_card = inv.get(str(cid))
        if sp_card is not None:
            sp_card = dict(sp_card)
            sp_card["energy"] = max(0, min(100, bounded_int(pe.get(f"sp_slot_{idx + 1}", sp_card.get("energy", 100)), 100, minimum=0, maximum=100)))
        _select(
            cid,
            card=sp_card,
            is_active=True,
            rwodh_pos=-1,
            rwodh_ord=-1,
            role=1,
            pitching_role=1,
            pitching_position=idx,
        )

    # 4. Bullpen (7 active RP/CP mapped strictly inside func_00729708 bounds)
    for idx, cid in enumerate(squad.get("relief", [])[:7]):
        p_role, p_pos = _RELIEF_SLOT_MAP[idx]
        rp_card = inv.get(str(cid))
        if rp_card is not None:
            rp_card = dict(rp_card)
            e_key = "closer_slot_1" if idx == 6 else f"releiver_slot_{idx + 1}"
            rp_card["energy"] = max(0, min(100, bounded_int(pe.get(e_key, rp_card.get("energy", 100)), 100, minimum=0, maximum=100)))
        _select(
            cid,
            card=rp_card,
            is_active=True,
            rwodh_pos=-1,
            rwodh_ord=-1,
            role=p_role,
            pitching_role=p_role,
            pitching_position=p_pos,
        )

    # 5. Always include the DD player (roster_player_id=-1) so func_007286D8(arena, -1) succeeds.
    dd_plr = profile.data.get("dd_player")
    if isinstance(dd_plr, dict):
        dd_key = str(DD_PLAYER_ID)
        if dd_key not in seen:
            _select(dd_key, card=inv.get(dd_key) or dd_plr, is_active=False, rwodh_pos=-1, rwodh_ord=-1, role=0)

    # 6. Remaining inventory cards up to ARENA_PLAYERS_MAX_TOTAL (CDataArena pool cap is 149 shared).
    for cid in sorted(inv.keys(), key=lambda x: int(x)):
        if len(selected) >= ARENA_PLAYERS_MAX_TOTAL:
            break
        if cid in seen:
            continue
        card = inv[cid]
        role = 1 if card.get("is_pitcher") else 0
        _select(cid, is_active=False, rwodh_pos=-1, rwodh_ord=-1, role=role)

    appearance_keys = []
    seen_app_keys = set()
    for card, _kw in selected:
        app_dict = card.get("appearance_dict")
        if isinstance(app_dict, dict):
            for k in app_dict.keys():
                ks = str(k)
                if ks not in seen_app_keys:
                    seen_app_keys.add(ks)
                    appearance_keys.append(ks)

    rows = []
    for idx, (card, kw) in enumerate(selected):
        jersey = ((idx * 3 + 7) % 99) + 1
        rows.append(elem("arena_player", _arena_player_attrs(
            card,
            jersey_number=jersey,
            appearance_keys=appearance_keys or None,
            **kw,
        )))

    container_attrs = {
        "total": len(rows),
        "attribute_names": "|".join(ARENA_ATTRIBUTE_NAMES),
        "stat_names": "energy",
    }
    if appearance_keys:
        container_attrs["appearance_names"] = "|".join(appearance_keys)
    return elem("arena_players", container_attrs, "".join(rows))


def roster_xml(profile, roster_players=None):
    return arena_players_xml(profile, roster_players=roster_players)


def _pack_item_attrs(pack):
    pid = int(pack.get("id", 10081))
    meta = SHOP_PACK_BY_ID.get(pid, {})
    return {
        "id": pid,
        "item_id": pid,
        "type_id": 4,
        "name": pack.get("name", meta.get("name", "Standard Pack")),
        "description": pack.get("description", meta.get("description", "")),
        "texture_name": pack.get("texture_name", meta.get("texture_name", "16_standardpack")),
        "quantity": int(pack.get("quantity", 0)),
        "can_sell": "true",
        "rarity_id": 1,
    }


def _in_squad_ids(profile):
    squad_ids = set()
    for ids in profile.data.get("squad", {}).values():
        squad_ids.update(int(x) for x in ids)
    return squad_ids


def _catalog_item_xml_attrs(item, quantity):
    iid = int(item.get("id", item.get("item_id", 0)))
    it_type = int(item.get("type_id", 2))
    attrs = dict(item.get("raw_attrs") or {})
    attrs["id"] = iid
    attrs["item_id"] = iid
    attrs["type_id"] = it_type
    attrs["name"] = item.get("name", f"Item {iid}")
    attrs["description"] = item.get("description", "")
    attrs["texture_name"] = _resolve_item_texture_name(item.get("texture_name", "UnknownItem"))
    attrs["rarity_id"] = int(item.get("rarity_id", 1))
    attrs["quantity"] = int(quantity)
    attrs["min_quantity"] = int(item.get("min_quantity", 0))
    if it_type == 2:
        attrs.setdefault("brand_id", int(item.get("brand_id", 0)))
        attrs.setdefault("slot_type_id", int(item.get("slot_type_id", 0)))
        attrs.setdefault("special_id", int(item.get("special_id", -1)))
        attrs.setdefault("style_name", item.get("style_name", ""))
        attrs.setdefault("is_official", item.get("is_official", "False"))
        bonuses = list(item.get("bonuses") or [])
        for idx in range(5):
            aid_key = f"attribute_{idx}_id"
            aval_key = f"attribute_{idx}_value"
            if aid_key not in attrs or aval_key not in attrs:
                if idx < len(bonuses) and isinstance(bonuses[idx], (list, tuple)) and len(bonuses[idx]) >= 2:
                    attrs[aid_key] = int(bonuses[idx][0])
                    attrs[aval_key] = int(bonuses[idx][1])
                else:
                    attrs[aid_key] = -1
                    attrs[aval_key] = 0
    elif it_type == 3:
        attrs.setdefault("brand_id", int(item.get("brand_id", 0)))
        attrs.setdefault("is_official", item.get("is_official", "False"))
        attrs.setdefault("bonus_ids", item.get("bonus_ids", ""))
    return attrs


def _inventory_entries(profile, params=None, catalog_items=None):
    params = params or {}
    raw_type = str(params.get("type_id", params.get("filter_type", ""))).strip()
    raw_team = str(params.get("team_id", params.get("mlb_team_id", ""))).strip()
    raw_rarity = str(params.get("rarity_id", "")).strip()
    want_type = int(raw_type) if raw_type.lstrip("-").isdigit() else None
    want_team = int(raw_team) if raw_team.lstrip("-").isdigit() else None
    want_rarity = int(raw_rarity) if raw_rarity.lstrip("-").isdigit() else None

    rows = []
    inv = profile.data.get("inventory", {})
    squad_ids = _in_squad_ids(profile)
    for cid in sorted(inv.keys(), key=lambda x: int(x)):
        card = inv[cid]
        if want_type is not None and want_type != 0:
            continue
        if want_team is not None and int(card.get("mlb_team_id", card.get("team_id", 0))) != want_team:
            continue
        if want_rarity is not None and int(card.get("rarity_id", card.get("rarity", 0))) != want_rarity:
            continue
        extra = {
            "type_id": 0,
            "quantity": int(card.get("quantity", 1)),
            "in_squad": 1 if int(cid) in squad_ids else 0,
        }
        extra.update(_card_ui_attrs(card))
        rows.append(_player_xml(card, "item", extra))
    owned_items = profile.data.get("items", {}) or {}
    emitted_item_ids = set()
    if catalog_items:
        cat_equip = [
            it for it in catalog_items
            if isinstance(it, dict) and int(it.get("type_id", -1)) in (2, 3)
        ]
        cat_equip.sort(key=lambda it: int(it.get("id", 0)))
        for it in cat_equip:
            iid = int(it.get("id", 0))
            it_type = int(it.get("type_id", 2))
            it_rarity = int(it.get("rarity_id", 1))
            if want_type is not None and want_type != it_type:
                continue
            if want_team is not None:
                continue
            if want_rarity is not None and it_rarity != want_rarity:
                continue
            owned = owned_items.get(str(iid))
            qty = int(owned.get("quantity", 0)) if isinstance(owned, dict) else 0
            rows.append(elem("item", _catalog_item_xml_attrs(it, qty)))
            emitted_item_ids.add(iid)
    for iid in sorted(owned_items.keys(), key=lambda x: int(x)):
        if int(iid) in emitted_item_ids:
            continue
        it = owned_items[iid]
        it_type = int(it.get("type_id", 2))
        it_rarity = int(it.get("rarity_id", 1))
        if want_type is not None and want_type != it_type:
            continue
        if want_team is not None:
            continue
        if want_rarity is not None and it_rarity != want_rarity:
            continue
        rows.append(elem("item", _catalog_item_xml_attrs(it, int(it.get("quantity", 1)))))
    for p in profile.data.get("packs", []):
        if int(p.get("quantity", 0)) <= 0:
            continue
        if want_type is not None and want_type != 4:
            continue
        if want_team is not None:
            continue
        if want_rarity is not None and int(p.get("rarity_id", 1)) != want_rarity:
            continue
        rows.append(elem("item", _pack_item_attrs(p)))
    return rows


def inventory_xml(profile, params=None, catalog_items=None, item_metadata_xml=""):
    params = params or {}
    rows = _inventory_entries(profile, params, catalog_items=catalog_items)
    has_page = str(params.get("page", "")).strip() != ""
    has_per = str(params.get("per_page", "")).strip() != ""
    if has_page or has_per:
        per_page = max(1, min(200, bounded_int(params.get("per_page", 20), 20, minimum=1)))
        total_pages = max(1, (len(rows) + per_page - 1) // per_page)
        page = max(1, min(total_pages, bounded_int(params.get("page", 1), 1, minimum=1)))
        start = (page - 1) * per_page
        page_rows = rows[start:start + per_page]
    else:
        total_pages = 1
        page = 1
        page_rows = rows
    meta_prefix = item_metadata_xml if (item_metadata_xml and not has_page and not has_per) else ""
    return meta_prefix + elem("items", {"count": len(page_rows), "total_count": len(rows), "total_pages": total_pages, "page": page}, "".join(page_rows))


def packs_xml(profile):
    """inventory.view_packs (func_001F8844) expects <items><item type_id="4" .../></items>."""
    rows = []
    for p in profile.data.get("packs", []):
        if int(p.get("quantity", 0)) > 0:
            rows.append(elem("item", _pack_item_attrs(p)))
    return elem("items", {"count": len(rows)}, "".join(rows))


# Exact lowercase XML tag whose ui_hash matches 0x9F524961 (dd_Squad DPicon_Rarity pins, pages 0..4).
_DD_RANK_RARITIES_TAG = "arena_player_ranks_badpcfx_"


def _dd_rank_rarity(ovr):
    if ovr >= 93:
        return 4  # Diamond
    if ovr >= 85:
        return 3  # Gold
    if ovr >= 78:
        return 2  # Silver
    if ovr >= 70:
        return 1  # Bronze
    return 0  # Common


def _dd_position_overalls(dd_plr):
    """Compute per-position overalls (1..99) for My Squad Star tab's 9 field pins."""
    def _g(k, default=65):
        try:
            return int(dd_plr.get(k, default))
        except (TypeError, ValueError):
            return default

    def _wavg(pairs):
        total = sum(_g(k) * w for k, w in pairs)
        wsum = sum(w for _, w in pairs)
        return max(1, min(99, int(round(total / wsum)))) if wsum else 65

    hit_core = [
        ("contact_right", 2.0), ("contact_left", 1.0),
        ("power_right", 1.5), ("power_left", 1.0),
        ("plate_vision", 1.0), ("plate_discipline", 0.8),
        ("batting_clutch", 0.7),
    ]
    return {
        "c": _wavg(hit_core + [("blocking", 1.8), ("arm_strength", 1.5), ("arm_accuracy", 1.2), ("fielding_ability", 1.0)]),
        # Valid XML 1.0 names whose ui_hash (func_0097AEC0) matches "1b"/"2b"/"3b" ("pos_" XOR "pos_" cancels).
        "pos_pos_1b": _wavg(hit_core + [("power_right", 1.0), ("fielding_ability", 1.0), ("reaction_time", 0.6)]),
        "pos_pos_2b": _wavg(hit_core + [("fielding_ability", 1.6), ("reaction_time", 1.4), ("speed", 1.0), ("arm_accuracy", 0.8)]),
        "pos_pos_3b": _wavg(hit_core + [("arm_strength", 1.4), ("arm_accuracy", 1.0), ("reaction_time", 1.3), ("fielding_ability", 1.2)]),
        "ss": _wavg(hit_core + [("fielding_ability", 1.8), ("reaction_time", 1.6), ("arm_strength", 1.2), ("arm_accuracy", 1.2), ("speed", 1.0)]),
        "lf": _wavg(hit_core + [("power_right", 0.8), ("speed", 1.2), ("fielding_ability", 1.0), ("arm_strength", 0.8)]),
        "cf": _wavg(hit_core + [("speed", 1.8), ("fielding_ability", 1.6), ("reaction_time", 1.4), ("arm_strength", 1.0)]),
        "rf": _wavg(hit_core + [("arm_strength", 1.6), ("power_right", 0.8), ("fielding_ability", 1.1), ("speed", 1.0)]),
        "sp": _dd_pitch_overall(dd_plr),
    }


def squad_inventory_xml(profile, params=None):
    """arena_squad.view_inventory (func_0024B844) expects arena_cards, current_tab, dynamic_filters."""
    params = params or {}
    raw_filter = (
        params.get("filter_pos_name")
        or params.get("position")
        or params.get("pos_filter")
        or ""
    )
    flt = str(raw_filter).strip().upper()
    if flt == "DD":
        tab_idx = 0
    else:
        if flt != "ALL" and flt not in SQUAD_POS_FILTER_INDEX:
            flt = SQUAD_POS_FILTERS[0]
        # dd_MySquad has 12 tabs: 0=star/DD, 1=SP .. 11=RF
        tab_idx = SQUAD_POS_FILTER_INDEX.get(flt, 0) + 1

    inv = profile.data.get("inventory", {})
    squad_ids = _in_squad_ids(profile)
    matched = [
        (cid, card)
        for cid, card in inv.items()
        if _card_matches_pos_filter(card, flt)
    ]
    matched.sort(key=lambda item: (
        -int(item[1].get("ovr", 0)),
        -int(item[1].get("rarity_id", 0)),
        str(item[1].get("last_name", "")),
        str(item[1].get("first_name", "")),
        int(item[0]),
    ))
    rows = []
    for cid, card in matched:
        rpid = int(card.get("roster_player_id", cid))
        extra = {
            # Card switcher widget and func_001BFAE4 parse in_squad via strtol as 0/1, not "true"/"false".
            "in_squad": 1 if int(cid) in squad_ids else 0,
            "display_position": card.get("display_position", card.get("role") or card.get("position", "1B")),
            "rank": int(card.get("rank", card.get("ovr", 75))),
            "mlb_team_id": int(card.get("mlb_team_id", card.get("team_id", 0))),
            "original_team_id": int(card.get("original_team_id", card.get("team_id", 0))),
            "all_positions": _card_all_positions_str(card),
            "roster_id": int(cid),
            "roster_player_id": rpid,
        }
        extra.update(_card_ui_attrs(card))
        rows.append(_player_xml(card, "arena_card", extra))
    dd_xml = ""
    dd_plr = profile.data.get("dd_player")
    if isinstance(dd_plr, dict):
        _recompute_dd_player_effective_attrs(profile)
        dd_id = int(dd_plr.get("id", DD_PLAYER_ID))
        dd_rpid = int(dd_plr.get("roster_player_id", DD_PLAYER_ROSTER_ID))
        dd_extra = {
            "id": dd_id,
            "roster_id": dd_id,
            "roster_player_id": dd_rpid,
            "in_squad": 1 if dd_id in squad_ids else 0,
            "display_position": dd_plr.get("display_position", dd_plr.get("role") or dd_plr.get("position", "SS")),
            "rank": int(dd_plr.get("rank", dd_plr.get("ovr", 70))),
            "mlb_team_id": int(dd_plr.get("mlb_team_id", dd_plr.get("team_id", 30))),
            "original_team_id": int(dd_plr.get("original_team_id", dd_plr.get("team_id", 30))),
            "all_positions": "0,1,2,3,4,5,6,7,8",
        }
        dd_extra.update(_card_ui_attrs(dd_plr))
        inner_dd = _player_xml(dd_plr, "arena_player", dd_extra)
        outer_attrs = {
            k: ("true" if v else "false") if isinstance(v, bool) else v
            for k, v in {**dd_plr, **dd_extra}.items()
            if not isinstance(v, (list, dict))
        }
        outer_dd = elem("arena_player", outer_attrs, inner_dd)
        pos_ovrs = _dd_position_overalls(dd_plr)
        pos_rars = {k: _dd_rank_rarity(v) for k, v in pos_ovrs.items()}
        dd_xml = outer_dd + elem("arena_player_ranks", pos_ovrs) + elem(_DD_RANK_RARITIES_TAG, pos_rars)
    return (
        elem("arena_cards", {"count": len(rows)}, "".join(rows))
        + elem("current_tab", {"current_tab": tab_idx})
        + elem("dynamic_filters", {
            "dynamic_pos_filter": ",".join(SQUAD_POS_FILTERS),
            "dynamic_pos_filter_default": SQUAD_POS_FILTERS[0],
        })
        + dd_xml
    )


def shop_items_xml(filter_name=""):
    """dlc_item.view (func_00250810) expects <items><item .../></items> matching commerce_store_*.xml."""
    flt = str(filter_name or "").strip().upper()
    if flt in ("RTTS", "FRANCHISE"):
        return elem("items", {"count": 0})
    rows = []
    for p in SHOP_PACKS:
        rows.append(elem("item", {
            "id": p["id"],
            "name": p["name"],
            "cost": p["cost"],
            "display_cost": p["display_cost"],
            "display_value": p["display_value"],
            "sku": p["sku"],
            "texture_name": p["texture_name"],
            "description": p["description"],
        }))
    return elem("items", {"count": len(rows)}, "".join(rows))


def original_teams_xml(profile, roster_players=None):
    """mlb_players.original_teams (func_00241094) maps roster_player_id -> team_id + actionshot_handle."""
    rows = []
    if roster_players:
        for p in roster_players:
            handle = p.get("actionshot_handle", "")
            rows.append(elem("player", {
                "roster_player_id": int(p["roster_player_id"]),
                "team_id": int(p.get("original_team_id", p.get("team_id", 0))),
                "actionshot_handle": handle,
                "actionshot_id": int(p.get("actionshot_id", p["roster_player_id"])),
            }))
    else:
        for card in profile.data.get("inventory", {}).values():
            handle = card.get("actionshot_handle", "")
            if not handle:
                continue
            rpid = int(card.get("roster_player_id", card.get("id", 0)))
            rows.append(elem("player", {
                "roster_player_id": rpid,
                "team_id": int(card.get("original_team_id", card.get("team_id", 0))),
                "actionshot_handle": handle,
                "actionshot_id": int(card.get("actionshot_id", rpid)),
            }))
    return elem("original_teams", {"count": len(rows)}, "".join(rows))


def home_panels_roster_xml(profile):
    """Build <roster count="N"><position .../></roster> for DD Home BADGE0..BADGE8."""
    inv = profile.data.get("inventory", {})
    squad = profile.data.get("squad", {})
    by_pos = {}

    for group_name in ("starters", "relief"):
        for cid in squad.get(group_name, []):
            card = inv.get(str(cid))
            if card:
                by_pos[0] = (cid, card)
                break
        if 0 in by_pos:
            break

    used_lineup_pos = set()
    for cid in squad.get("lineup", [])[:9]:
        card = inv.get(str(cid))
        if not card:
            continue
        pos_val = _lineup_slot_pos_value("lineup", card, used_lineup_pos)
        if 1 <= pos_val <= 8 and pos_val not in by_pos:
            by_pos[pos_val] = (cid, card)

    rows = []
    for pos_idx in range(9):
        entry = by_pos.get(pos_idx)
        if not entry:
            continue
        cid, card = entry
        raw_team = int(card.get("mlb_team_id", card.get("team_id", 0)))
        safe_team = raw_team if 0 <= raw_team < 30 else 30
        rpid = int(card.get("roster_player_id", cid))
        ovr = int(card.get("ovr", 75))
        rarity = int(card.get("rarity_id", 0))
        raw_ah_id = int(card.get("actionshot_id", rpid))
        rows.append(elem("position", {
            "id": int(cid),
            "roster_id": rpid,
            "roster_player_id": rpid,
            "pos_value": pos_idx,
            "display_position": card.get("display_position", card.get("role") or card.get("position", "1B")),
            "name": str(card.get("last_name") or card.get("name", "")),
            "first_name": str(card.get("first_name", "")),
            "last_name": str(card.get("last_name", "")),
            "ovr": ovr,
            "rank": int(card.get("rank", ovr)),
            "quality": max(0, min(4, rarity)),
            "rarity_id": max(0, min(5, rarity)),
            "team": safe_team,
            "mlb_team_id": raw_team,
            "mlb_team_color": safe_team,
            "actionshot_handle": str(card.get("actionshot_handle", "")),
            "actionshot_id": raw_ah_id if 0 < raw_ah_id <= 32767 else 32767,
            "legend": 1 if card.get("i_am_legend") else 0,
        }))
    return elem("roster", {"count": len(rows)}, "".join(rows))


def compute_mlb_team_ratings(roster_players=None):
    """Compute (con, pwr, spd, def, pit, bat, ovr) ratings for MLB teams 0..29."""
    cache_key = (id(roster_players), len(roster_players)) if roster_players else (0, 0)
    cached = _MLB_TEAM_RATINGS_CACHE.get(cache_key)
    if cached is not None:
        return cached

    by_team = {tid: [] for tid in range(30)}
    if roster_players:
        for p in roster_players:
            tid = int(p.get("mlb_team_id", p.get("team_id", -1)))
            if 0 <= tid < 30:
                by_team[tid].append(p)

    ratings = {}
    for tid, _abbr, _div, wins, losses, _avg, _era in MLB_VSCPU_TEAMS:
        total_games = max(1, wins + losses)
        win_pct = wins / total_games
        fallback_base = _clamp_stat(66 + win_pct * 26)
        pool = by_team.get(tid, [])
        hitters = sorted(
            (p for p in pool if not p.get("is_pitcher")),
            key=lambda p: (-int(p.get("ovr", 0)), str(p.get("last_name", ""))),
        )[:13]
        pitchers = sorted(
            (p for p in pool if p.get("is_pitcher")),
            key=lambda p: (-int(p.get("ovr", 0)), str(p.get("last_name", ""))),
        )[:12]

        if hitters:
            con = _clamp_stat(sum((float(p.get("contact_left", fallback_base)) + float(p.get("contact_right", fallback_base))) / 2.0 for p in hitters) / len(hitters))
            pwr = _clamp_stat(sum((float(p.get("power_left", fallback_base)) + float(p.get("power_right", fallback_base))) / 2.0 for p in hitters) / len(hitters))
            spd = _clamp_stat(sum(float(p.get("speed", fallback_base)) for p in hitters) / len(hitters))
            defn = _clamp_stat(sum(
                (float(p.get("fielding_ability", fallback_base))
                 + float(p.get("arm_strength", fallback_base))
                 + float(p.get("arm_accuracy", fallback_base))
                 + float(p.get("reaction_time", fallback_base))) / 4.0
                for p in hitters
            ) / len(hitters))
            bat = _clamp_stat((con + pwr) / 2.0)
        else:
            con = max(70, min(86, fallback_base))
            pwr = max(70, min(86, fallback_base - 1))
            spd = max(70, min(86, fallback_base - 2))
            defn = max(70, min(86, fallback_base))
            bat = _clamp_stat((con + pwr) / 2.0)

        if pitchers:
            pit = _clamp_stat(sum(float(p.get("ovr", fallback_base)) for p in pitchers) / len(pitchers))
        else:
            pit = max(70, min(86, fallback_base))

        combined = hitters + pitchers
        if combined:
            ovr = _clamp_stat(sum(float(p.get("ovr", fallback_base)) for p in combined) / len(combined))
        else:
            ovr = max(70, min(86, _clamp_stat((bat + pit + defn) / 3.0)))

        ratings[tid] = {
            "con_val": con,
            "pwr_val": pwr,
            "spd_val": spd,
            "def_val": defn,
            "pit_val": pit,
            "bat_val": bat,
            "ovr_val": ovr,
        }

    if len(_MLB_TEAM_RATINGS_CACHE) > 8:
        _MLB_TEAM_RATINGS_CACHE.clear()
    _MLB_TEAM_RATINGS_CACHE[cache_key] = ratings
    return ratings


def vscpu_values_xml(roster_players=None):
    """Build <vscpu_value> XML for mlb_players.vscpu_values (dd_PlayNowVsCPU)."""
    ratings = compute_mlb_team_ratings(roster_players)
    skill_chunks = []
    for sk in VSCPU_SKILL_LEVELS:
        team_chunks = []
        for tid, _abbr, division, wins, losses, avg, era in MLB_VSCPU_TEAMS:
            r = ratings[tid]
            team_chunks.append(elem("team", {
                "team_id": tid,
                "division": division,
                "win_value": wins,
                "loss_value": losses,
                "record": f"{wins}-{losses}",
                "team_avg": avg,
                "team_era": era,
                "con_val": r["con_val"],
                "pwr_val": r["pwr_val"],
                "spd_val": r["spd_val"],
                "def_val": r["def_val"],
                "pit_val": r["pit_val"],
                "bat_val": r["bat_val"],
                "ovr_val": r["ovr_val"],
                "common": sk["common"],
                "bronze": sk["bronze"],
                "silver": sk["silver"],
                "gold": sk["gold"],
                "diamond": sk["diamond"],
            }))
        skill_chunks.append(elem("skill_level", {"name": sk["name"]}, "".join(team_chunks)))
    return elem("vscpu_value", children="".join(skill_chunks))


def get_xi_cpu_team(team_or_player_id):
    """Look up an Extra Innings CPU DD team by player_id/team_id."""
    try:
        tid = int(team_or_player_id)
    except (TypeError, ValueError):
        return None
    return XI_CPU_TEAM_BY_ID.get(tid)


def _build_xi_cpu_roster(xi_team, roster_players=None):
    """Build a deterministic 25-man active roster (9 lineup + 4 bench + 5 SP + 7 RP/CP) for an XI CPU team."""
    tid = int(xi_team["team_id"])
    lo, hi = xi_team.get("target_ovr", (70, 85))
    cache_key = (tid, id(roster_players) if roster_players else 0, len(roster_players) if roster_players else 0)
    cached = _XI_ROSTER_CACHE.get(cache_key)
    if cached is not None:
        return cached

    pool = list(roster_players) if roster_players and len(roster_players) >= 25 else starter_cards()
    rng = random.Random(tid)
    used = set()

    def _pick(pos_filter, role_filter):
        is_pit = (pos_filter == ("P",))
        cands = [
            p for p in pool
            if int(p["id"]) not in used
            and p.get("position") in pos_filter
            and (role_filter is None or p.get("role") in role_filter)
            and lo <= int(p.get("ovr", 75)) <= hi
        ]
        if not cands:
            cands = [
                p for p in pool
                if int(p["id"]) not in used
                and p.get("position") in pos_filter
                and (role_filter is None or p.get("role") in role_filter)
            ]
        if not cands:
            cands = [
                p for p in pool
                if int(p["id"]) not in used and p.get("position") in pos_filter
            ]
        if not cands:
            cands = [
                p for p in pool
                if int(p["id"]) not in used and bool(p.get("is_pitcher")) == is_pit
            ]
        if not cands:
            cands = [p for p in pool if int(p["id"]) not in used] or pool
        # Stable sort before rng.choice so output is deterministic across runs
        cands = sorted(cands, key=lambda x: int(x["id"]))
        chosen = rng.choice(cands)
        used.add(int(chosen["id"]))
        return chosen

    lineup_specs = (
        (("C",), None),
        (("1B",), None),
        (("2B",), None),
        (("3B",), None),
        (("SS",), None),
        (("LF",), None),
        (("CF",), None),
        (("RF",), None),
        (("DH", "1B", "LF", "RF", "3B"), None),
    )
    lineup = [_pick(pf, rf) for pf, rf in lineup_specs]
    bench = [
        _pick(("C",), None),
        _pick(("1B", "2B", "3B", "SS", "IF"), None),
        _pick(("1B", "2B", "3B", "SS", "IF"), None),
        _pick(("LF", "CF", "RF", "OF"), None),
    ]
    starters = [_pick(("P",), ("SP",)) for _ in range(5)]
    relief = [_pick(("P",), ("RP",)) for _ in range(6)] + [_pick(("P",), ("CP",))]

    result = {
        "lineup": lineup,
        "bench": bench,
        "starters": starters,
        "relief": relief,
    }
    if len(_XI_ROSTER_CACHE) > 32:
        _XI_ROSTER_CACHE.clear()
    _XI_ROSTER_CACHE[cache_key] = result
    return result


def _compute_xi_team_ratings(xi_team, roster_players=None):
    roster = _build_xi_cpu_roster(xi_team, roster_players)
    hitters = roster["lineup"] + roster["bench"]
    pitchers = roster["starters"] + roster["relief"]
    con = _clamp_stat(sum((float(c.get("contact_left", 70)) + float(c.get("contact_right", 70))) / 2.0 for c in hitters) / len(hitters))
    pwr = _clamp_stat(sum((float(c.get("power_left", 70)) + float(c.get("power_right", 70))) / 2.0 for c in hitters) / len(hitters))
    spd = _clamp_stat(sum(float(c.get("speed", 65)) for c in hitters) / len(hitters))
    defn = _clamp_stat(sum(
        (float(c.get("fielding_ability", 70))
         + float(c.get("arm_strength", 70))
         + float(c.get("arm_accuracy", 70))
         + float(c.get("reaction_time", 70))) / 4.0
        for c in hitters
    ) / len(hitters))
    bat = _clamp_stat((con + pwr) / 2.0)
    pit = _clamp_stat(sum(float(c.get("ovr", 75)) for c in pitchers) / len(pitchers))
    all_cards = hitters + pitchers
    ovr = _clamp_stat(sum(float(c.get("ovr", 75)) for c in all_cards) / len(all_cards))
    return {
        "con_val": con,
        "pwr_val": pwr,
        "spd_val": spd,
        "def_val": defn,
        "pit_val": pit,
        "bat_val": bat,
        "ovr_val": ovr,
    }


def get_mlb_cpu_team(team_id):
    """Look up a real MLB CPU team (team_id 0..29) for Play vs CPU."""
    try:
        tid = int(team_id)
    except (TypeError, ValueError):
        return None
    if not (0 <= tid < len(MLB_TEAM_META)):
        return None
    row = MLB_VSCPU_BY_ID.get(tid)
    if row is None:
        return None
    _, abbr, division, wins, losses, team_avg, team_era = row
    location, name, prim, sec, tert = MLB_TEAM_META[tid]
    p_h, p_s, p_b = _hsv_to_ps3(*prim)
    s_h, s_s, s_b = _hsv_to_ps3(*sec)
    t_h, t_s, t_b = _hsv_to_ps3(*tert)
    return {
        "team_id": tid,
        "location": location,
        "name": name,
        "abbreviation": abbr,
        "division": division,
        "wins": int(wins),
        "losses": int(losses),
        "team_avg": str(team_avg),
        "team_era": str(team_era),
        "team_rating": 1200 + int(wins * 5),
        "team_user": "MLB CPU",
        "primary_hue": p_h,
        "primary_saturation": p_s,
        "primary_brightness": p_b,
        "secondary_hue": s_h,
        "secondary_saturation": s_s,
        "secondary_brightness": s_b,
        "tertiary_hue": t_h,
        "tertiary_saturation": t_s,
        "tertiary_brightness": t_b,
    }


def _build_mlb_cpu_roster(mlb_team_id, roster_players=None):
    """Build a deterministic 25-man active roster for an MLB CPU team (0..29)."""
    tid = int(mlb_team_id)
    cache_key = (tid, id(roster_players) if roster_players else 0, len(roster_players) if roster_players else 0)
    cached = _MLB_ROSTER_CACHE.get(cache_key)
    if cached is not None:
        return cached

    team_pool = [
        p for p in (roster_players or [])
        if int(p.get("mlb_team_id", p.get("team_id", -1))) == tid
    ]
    fallback_pool = list(roster_players) if roster_players and len(roster_players) >= 25 else starter_cards()
    used = set()

    def _choose_best(pool, pos_filter, role_filter):
        is_pit = (pos_filter == ("P",))
        cands = []
        if pos_filter is not None:
            cands = [
                p for p in pool
                if int(p["id"]) not in used
                and p.get("position") in pos_filter
                and (role_filter is None or p.get("role") in role_filter)
            ]
        if not cands and pos_filter is not None:
            cands = [
                p for p in pool
                if int(p["id"]) not in used and p.get("position") in pos_filter
            ]
        if not cands:
            cands = [
                p for p in pool
                if int(p["id"]) not in used and bool(p.get("is_pitcher")) == is_pit
            ]
        if not cands:
            return None
        chosen = min(cands, key=lambda p: (-int(p.get("ovr", 0)), int(p["id"])))
        used.add(int(chosen["id"]))
        return chosen

    def _pick(pos_filter, role_filter=None):
        chosen = _choose_best(team_pool, pos_filter, role_filter)
        if chosen is None:
            chosen = _choose_best(fallback_pool, pos_filter, role_filter)
        if chosen is None:
            rem = [p for p in fallback_pool if int(p["id"]) not in used] or fallback_pool
            chosen = min(rem, key=lambda p: (-int(p.get("ovr", 0)), int(p["id"])))
            used.add(int(chosen["id"]))
        return chosen

    lineup = [
        _pick(("C",)),
        _pick(("1B",)),
        _pick(("2B",)),
        _pick(("3B",)),
        _pick(("SS",)),
        _pick(("LF",)),
        _pick(("CF",)),
        _pick(("RF",)),
        _pick(("DH", "1B", "LF", "RF", "3B")),
    ]
    bench = [
        _pick(("C",)),
        _pick(("1B", "2B", "3B", "SS", "IF")),
        _pick(("1B", "2B", "3B", "SS", "IF")),
        _pick(("LF", "CF", "RF", "OF")),
    ]
    starters = [_pick(("P",), ("SP",)) for _ in range(5)]
    relief = (
        [_pick(("P",), ("RP", "LRP", "MRP", "SU", "MR", "LR")) for _ in range(6)]
        + [_pick(("P",), ("CP",))]
    )

    result = {
        "lineup": lineup,
        "bench": bench,
        "starters": starters,
        "relief": relief,
    }
    if len(_MLB_ROSTER_CACHE) > 64:
        _MLB_ROSTER_CACHE.clear()
    _MLB_ROSTER_CACHE[cache_key] = result
    return result


def mlb_cpu_team_xml(mlb_team_id, roster_players=None):
    t = get_mlb_cpu_team(mlb_team_id)
    tid = int(t["team_id"])
    return elem("arena_team", {
        "id": tid,
        "name": t["name"],
        "location": t["location"],
        "abbreviation": t["abbreviation"],
        "username": t["team_user"],
        "tier": t["division"],
        "audio_comm_name": 0,
        "audio_comm_location": 0,
        "stadium_id": tid,
        "home_stadium_id": tid,
        "home_uniform_id": 0,
        "away_uniform_id": 0,
        "home_uniform_team_id": tid,
        "away_uniform_team_id": tid,
        "primary_hue": t["primary_hue"],
        "primary_saturation": t["primary_saturation"],
        "primary_brightness": t["primary_brightness"],
        "secondary_hue": t["secondary_hue"],
        "secondary_saturation": t["secondary_saturation"],
        "secondary_brightness": t["secondary_brightness"],
        "tertiary_hue": t["tertiary_hue"],
        "tertiary_saturation": t["tertiary_saturation"],
        "tertiary_brightness": t["tertiary_brightness"],
        "logo_id": 0,
        "logo_version": 1,
        "has_team": 1,
        "dh_enabled": "false",
        "budget": 0,
        "rating_escrow": 0,
        "uuid": str(uuid.uuid5(uuid.NAMESPACE_DNS, f"mlb15.mlbteam.{tid}")),
        "stubs": 0,
        "tickets": 0,
        "rating": t["team_rating"],
        "wins": t["wins"],
        "losses": t["losses"],
        **_derived_cpu_team_stats_attrs(t["team_avg"], t["team_era"], t["wins"], t["losses"]),
    })


def xi_team_xml(xi_team):
    tid = int(xi_team["team_id"])
    p_h, p_s, p_b = _hsv_to_ps3(
        xi_team.get("primary_hue", 210),
        xi_team.get("primary_saturation", 80),
        xi_team.get("primary_brightness", 65),
    )
    s_h, s_s, s_b = _hsv_to_ps3(
        xi_team.get("secondary_hue", 0),
        xi_team.get("secondary_saturation", 0),
        xi_team.get("secondary_brightness", 95),
    )
    t_h, t_s, t_b = _hsv_to_ps3(
        xi_team.get("tertiary_hue", 35),
        xi_team.get("tertiary_saturation", 90),
        xi_team.get("tertiary_brightness", 85),
    )
    return elem("arena_team", {
        "id": tid,
        "name": xi_team["team_name"],
        "location": xi_team["team_location"],
        "abbreviation": xi_team["abbreviation"],
        "username": xi_team["team_user"],
        "tier": xi_team["team_tier"],
        "audio_comm_name": 0,
        "audio_comm_location": 0,
        "stadium_id": xi_team.get("stadium_id", 1),
        "home_stadium_id": xi_team.get("stadium_id", 1),
        "home_uniform_id": 1,
        "away_uniform_id": 1,
        "home_uniform_team_id": 1,
        "away_uniform_team_id": 1,
        "primary_hue": p_h,
        "primary_saturation": p_s,
        "primary_brightness": p_b,
        "secondary_hue": s_h,
        "secondary_saturation": s_s,
        "secondary_brightness": s_b,
        "tertiary_hue": t_h,
        "tertiary_saturation": t_s,
        "tertiary_brightness": t_b,
        "logo_id": 0,
        "logo_version": 1,
        "has_team": 1,
        "dh_enabled": "false",
        "budget": 0,
        "rating_escrow": 0,
        "uuid": str(uuid.uuid5(uuid.NAMESPACE_DNS, f"mlb15.team.{tid}")),
        "stubs": 0,
        "tickets": 0,
        "rating": xi_team["team_rating"],
        "wins": xi_team["wins"],
        "losses": xi_team["losses"],
        **_derived_cpu_team_stats_attrs(
            xi_team["team_avg"], xi_team["team_era"], xi_team["wins"], xi_team["losses"]
        ),
    })


def _serialize_active_25_xml(roster):
    """Serialize a 25-man active roster dict (9 lineup + 4 bench + 5 SP + 7 RP/CP) to <arena_players>."""
    rows = []

    def _emit(card, **kw):
        jersey = ((len(rows) * 3 + 7) % 99) + 1
        rows.append(elem("arena_player", _arena_player_attrs(card, jersey_number=jersey, **kw)))

    used_pos = set()
    for idx, card in enumerate(roster["lineup"]):
        raw_pos = str(card.get("position", "")).strip().upper()
        if raw_pos == "DH" and 9 not in used_pos:
            lineup_pos = 9
        else:
            cand = _card_pos_code(card)
            if 1 <= cand <= 8 and cand not in used_pos:
                lineup_pos = cand
            else:
                lineup_pos = next((p for p in range(1, 10) if p not in used_pos), 9)
        used_pos.add(lineup_pos)
        _emit(
            card,
            is_active=True,
            rwodh_pos=lineup_pos,
            rwodh_ord=idx,
            role=0,
            pitching_role=0,
            pitching_position=0,
        )

    for card in roster["bench"]:
        _emit(
            card,
            is_active=True,
            rwodh_pos=-1,
            rwodh_ord=-1,
            role=0,
            pitching_role=0,
            pitching_position=0,
        )

    for idx, card in enumerate(roster["starters"]):
        _emit(
            card,
            is_active=True,
            rwodh_pos=-1,
            rwodh_ord=-1,
            role=1,
            pitching_role=1,
            pitching_position=idx,
        )

    for idx, card in enumerate(roster["relief"]):
        p_role, p_pos = _RELIEF_SLOT_MAP[idx]
        _emit(
            card,
            is_active=True,
            rwodh_pos=-1,
            rwodh_ord=-1,
            role=p_role,
            pitching_role=p_role,
            pitching_position=p_pos,
        )

    return elem("arena_players", {"total": len(rows), "attribute_names": "|".join(ARENA_ATTRIBUTE_NAMES), "stat_names": "energy"}, "".join(rows))


def mlb_cpu_arena_players_xml(mlb_team_id, roster_players=None):
    """Serialize 25 active <arena_player> entries for an MLB CPU team (0..29)."""
    return _serialize_active_25_xml(_build_mlb_cpu_roster(mlb_team_id, roster_players))


def xi_arena_players_xml(xi_team, roster_players=None):
    """Serialize 25 active <arena_player> entries for an Extra Innings CPU DD team."""
    return _serialize_active_25_xml(_build_xi_cpu_roster(xi_team, roster_players))


def find_xi_teams_xml(roster_players=None):
    """Build <vscpu_value> XML for arena_team.find_xi_teams (dd_ExtraEarningsTeamList)."""
    xi_ratings = {t["team_id"]: _compute_xi_team_ratings(t, roster_players) for t in XI_CPU_TEAMS}
    skill_chunks = []
    for sk in VSCPU_SKILL_LEVELS:
        team_chunks = []
        for t in XI_CPU_TEAMS:
            r = xi_ratings[t["team_id"]]
            team_chunks.append(elem("team", {
                "team_id": t["team_id"],
                "player_id": t["player_id"],
                "team_name": t["team_name"],
                "team_location": t["team_location"],
                "team_user": t["team_user"],
                "team_tier": t["team_tier"],
                "team_rating": t["team_rating"],
                "win_value": t["wins"],
                "loss_value": t["losses"],
                "record": f"{t['wins']}-{t['losses']}",
                "team_avg": t["team_avg"],
                "team_era": t["team_era"],
                "bat_val": r["bat_val"],
                "pit_val": r["pit_val"],
                "def_val": r["def_val"],
                "ovr_val": r["ovr_val"],
                "con_val": r["con_val"],
                "pwr_val": r["pwr_val"],
                "spd_val": r["spd_val"],
                "common": sk["common"],
                "bronze": sk["bronze"],
                "silver": sk["silver"],
                "gold": sk["gold"],
                "diamond": sk["diamond"],
            }))
        skill_chunks.append(elem("skill_level", {"name": sk["name"]}, "".join(team_chunks)))
    return elem("vscpu_value", children="".join(skill_chunks))


def team_xml_for_id(profile, team_id, roster_players=None):
    """Return <arena_team .../> for /arena_teams_data/<team_id>/team.xml."""
    if get_mlb_cpu_team(team_id) is not None:
        return mlb_cpu_team_xml(int(team_id), roster_players)
    xi = get_xi_cpu_team(team_id)
    if xi is not None:
        return xi_team_xml(xi)
    if int(team_id) == profile.player_id:
        return team_xml(profile)
    # Fallback valid <arena_team> so client caches the entry and does not spin-loop.
    tid = int(team_id)
    p_h, p_s, p_b = _hsv_to_ps3(210, 80, 65)
    s_h, s_s, s_b = _hsv_to_ps3(0, 0, 95)
    t_h, t_s, t_b = _hsv_to_ps3(35, 90, 85)
    return elem("arena_team", {
        "id": tid,
        "name": f"Team {tid}",
        "location": "Local",
        "abbreviation": "CPU",
        "audio_comm_name": 0,
        "audio_comm_location": 0,
        "stadium_id": 1,
        "home_stadium_id": 1,
        "home_uniform_id": 1,
        "away_uniform_id": 1,
        "home_uniform_team_id": 1,
        "away_uniform_team_id": 1,
        "primary_hue": p_h,
        "primary_saturation": p_s,
        "primary_brightness": p_b,
        "secondary_hue": s_h,
        "secondary_saturation": s_s,
        "secondary_brightness": s_b,
        "tertiary_hue": t_h,
        "tertiary_saturation": t_s,
        "tertiary_brightness": t_b,
        "logo_id": 0,
        "logo_version": 1,
        "has_team": 1,
        "dh_enabled": "false",
    })


def get_logo_bytes_for_team(profile, team_id, slot):
    """Return logo bytes for the local player or generated default logo for XI CPU teams."""
    if team_id is None or int(team_id) == profile.player_id:
        return profile.get_logo_bytes(slot)
    xi = get_xi_cpu_team(team_id)
    if xi is not None and str(slot) in _DEFAULT_LOGO_SLOTS:
        p_h, p_s, p_b = _hsv_to_ps3(
            xi.get("primary_hue", 210),
            xi.get("primary_saturation", 80),
            xi.get("primary_brightness", 65),
        )
        s_h, s_s, s_b = _hsv_to_ps3(
            xi.get("secondary_hue", 0),
            xi.get("secondary_saturation", 0),
            xi.get("secondary_brightness", 95),
        )
        t_h, t_s, t_b = _hsv_to_ps3(
            xi.get("tertiary_hue", 35),
            xi.get("tertiary_saturation", 90),
            xi.get("tertiary_brightness", 85),
        )
        return build_default_logo_bin({
            "primary_hue": p_h,
            "primary_saturation": p_s,
            "primary_brightness": p_b,
            "secondary_hue": s_h,
            "secondary_saturation": s_s,
            "secondary_brightness": s_b,
            "tertiary_hue": t_h,
            "tertiary_saturation": t_s,
            "tertiary_brightness": t_b,
        })
    return None


def _resolve_team_summary_meta(profile, tid):
    if int(tid) == profile.player_id:
        team = profile.data.get("team", default_team())
        return (
            team.get("name", "Local Legends"),
            team.get("location", "Local"),
            profile.username,
            int(profile.data.get("rating", 1500)),
            (
                int(team.get("primary_hue", 149)),
                int(team.get("primary_saturation", 204)),
                int(team.get("primary_brightness", 166)),
            ),
        )
    mlb = get_mlb_cpu_team(tid)
    if mlb is not None:
        return (
            mlb["name"],
            mlb["location"],
            mlb["team_user"],
            mlb["team_rating"],
            (mlb["primary_hue"], mlb["primary_saturation"], mlb["primary_brightness"]),
        )
    xi = get_xi_cpu_team(tid)
    if xi is not None:
        return (
            xi["team_name"],
            xi["team_location"],
            xi["team_user"],
            xi["team_rating"],
            _hsv_to_ps3(
                xi.get("primary_hue", 15),
                xi.get("primary_saturation", 85),
                xi.get("primary_brightness", 75),
            ),
        )
    return ("CPU", "MLB", "CPU", 1500, _hsv_to_ps3(15, 85, 75))


def _resolve_summary_team_ids(profile, g):
    raw_home = g.get("home_team")
    raw_away = g.get("away_team")
    if raw_home is not None and raw_away is not None:
        try:
            hid = int(str(raw_home).strip())
            aid = int(str(raw_away).strip())
            if hid >= 0 and aid >= 0:
                return hid, aid
        except (TypeError, ValueError):
            pass
    home_id = int(g.get("host_team_id", profile.player_id))
    raw_away_id = g.get("remote_team_id")
    if raw_away_id is None or int(raw_away_id) < 0:
        away_id = 20001
    else:
        away_id = int(raw_away_id)
    # Legacy Play vs CPU records may omit home_team/away_team and store a slot index in host_team_id.
    if (
        home_id != profile.player_id
        and away_id != profile.player_id
        and int(g.get("host_player_id", -1) or -1) == profile.player_id
    ):
        home_id = profile.player_id
    return home_id, away_id


_BOXSCORE_POS_TOKENS = frozenset({
    "P", "SP", "RP", "CP", "C", "1B", "2B", "3B", "SS", "LF", "CF", "RF",
    "DH", "PH", "PR", "IF", "OF", "UT", "UTIL",
})


def _clean_boxscore_name(raw_name):
    """Strip decision tags like '(W)'/'(L)' and trailing position suffixes like ', SS'."""
    text = re.sub(r"\s+", " ", str(raw_name or "").strip())
    if not text:
        return "", ""
    # Strip trailing parenthetical decision/note tags: "(W)", "(L)", "(S)", "(W, 1-0)", etc.
    text = re.sub(r"\s*\([^)]*\)\s*$", "", text).strip()
    pos_hint = ""
    m = re.match(r"^(.*?),\s*([A-Za-z0-9]{1,4})$", text)
    if m and m.group(2).upper() in _BOXSCORE_POS_TOKENS:
        text = m.group(1).strip()
        pos_hint = m.group(2).upper()
    return text, pos_hint


def _normalize_name_key(name):
    return re.sub(r"\s+", " ", str(name or "").strip()).lower()


def _split_display_name(raw_name):
    cleaned, _pos = _clean_boxscore_name(raw_name)
    if not cleaned:
        return "", ""
    parts = cleaned.split(" ", 1)
    if len(parts) == 1:
        return "", parts[0]
    return parts[0], parts[1]


def _names_match(name_a, name_b):
    clean_a, _ = _clean_boxscore_name(name_a)
    clean_b, _ = _clean_boxscore_name(name_b)
    na = _normalize_name_key(clean_a)
    nb = _normalize_name_key(clean_b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    pa = na.split(" ", 1)
    pb = nb.split(" ", 1)
    if len(pa) == 2 and len(pb) == 2:
        la = pa[1]
        lb = pb[1]
        fa = pa[0].replace(".", "")
        fb = pb[0].replace(".", "")
        if la == lb and fa and fb and fa[0] == fb[0]:
            if len(pa[0].rstrip(".")) == 1 or len(pb[0].rstrip(".")) == 1 or "." in pa[0] or "." in pb[0]:
                return True
    elif len(pa) == 1 and len(pb) == 2:
        return pa[0] == pb[1]
    elif len(pb) == 1 and len(pa) == 2:
        return pb[0] == pa[1]
    return False


def _card_matches_pos_hint(card, pos_hint):
    if not pos_hint:
        return False
    if pos_hint in ("P", "SP", "RP", "CP"):
        return bool(_is_pitcher_card(card))
    if pos_hint in ("PH", "PR", "DH", "UT", "UTIL"):
        return not bool(_is_pitcher_card(card))
    return _card_matches_pos_filter(card, pos_hint)


def _match_owned_card_by_name(profile, raw_name, prefer_pitcher=None):
    cleaned, pos_hint = _clean_boxscore_name(raw_name)
    target = _normalize_name_key(cleaned)
    if not target:
        return None
    if prefer_pitcher is None and pos_hint in ("P", "SP", "RP", "CP"):
        prefer_pitcher = True
    inv = profile.data.get("inventory", {})
    squad_ids = _in_squad_ids(profile)

    pool = []
    for cid_str, card in inv.items():
        if not isinstance(card, dict):
            continue
        is_sq = 0 if int(cid_str) in squad_ids else 1
        is_pit = bool(_is_pitcher_card(card))
        pit_rank = 0 if (prefer_pitcher is None or is_pit == prefer_pitcher) else 1
        pos_rank = 0 if (not pos_hint or _card_matches_pos_hint(card, pos_hint)) else 1
        pool.append((is_sq, pit_rank, pos_rank, card))

    dd_plr = profile.data.get("dd_player")
    if isinstance(dd_plr, dict) and str(dd_plr.get("id", "")) not in inv:
        is_pit = bool(_is_pitcher_card(dd_plr))
        pit_rank = 0 if (prefer_pitcher is None or is_pit == prefer_pitcher) else 1
        pos_rank = 0 if (not pos_hint or _card_matches_pos_hint(dd_plr, pos_hint)) else 1
        pool.append((1, pit_rank, pos_rank, dd_plr))

    pool.sort(key=lambda item: (item[0], item[1], item[2]))

    def _card_full(c):
        full = _normalize_name_key(c.get("name"))
        if full:
            return full
        return _normalize_name_key(f"{c.get('first_name', '')} {c.get('last_name', '')}")

    # 1. Exact full-name match (respecting squad, prefer_pitcher, pos_hint)
    for allow_other_role in (False, True):
        for _sq, pit_rank, _pos_rank, card in pool:
            if not allow_other_role and pit_rank != 0:
                continue
            if _card_full(card) == target:
                return card

    # 2. Initial + last name match (e.g. "T. Matzek (L)" / "I. Nova" / "J.D. Martinez")
    parts = target.split(" ", 1)
    if len(parts) == 2:
        t_first_clean = parts[0].replace(".", "")
        t_last = parts[1]
        if t_first_clean and t_last:
            for allow_other_role in (False, True):
                matches = []
                for _sq, pit_rank, _pos_rank, card in pool:
                    if not allow_other_role and pit_rank != 0:
                        continue
                    c_first = _normalize_name_key(card.get("first_name")).replace(".", "")
                    c_last = _normalize_name_key(card.get("last_name"))
                    if not c_first or not c_last:
                        cf, cl = _split_display_name(_card_full(card))
                        c_first = cf.replace(".", "")
                        c_last = cl
                    if c_last == t_last and c_first and c_first[0] == t_first_clean[0]:
                        matches.append(card)
                if matches:
                    return matches[0]

    # 3. Last-name-only match (real MLB 16 boxscores emit "Tulowitzki, SS", "Duda, 1B", etc.)
    for allow_other_role in (False, True):
        for scope_sq_only in (True, False):
            last_matches = []
            for is_sq, pit_rank, pos_rank, card in pool:
                if scope_sq_only and is_sq != 0:
                    continue
                if not allow_other_role and pit_rank != 0:
                    continue
                c_last = _normalize_name_key(card.get("last_name"))
                if not c_last:
                    _, c_last = _split_display_name(_card_full(card))
                if c_last == target:
                    last_matches.append((pos_rank, card))
            if not last_matches:
                continue
            if len(last_matches) == 1:
                return last_matches[0][1]
            if pos_hint:
                exact_pos = [c for pr, c in last_matches if pr == 0]
                if len(exact_pos) == 1:
                    return exact_pos[0]
            if scope_sq_only:
                # Multiple active-squad players with same last name; avoid guessing wrong one.
                return None
    return None


def _match_roster_player_by_name(roster_players, raw_name, team_id=None, prefer_pitcher=None):
    """Resolve a boxscore name (e.g. 'C. Tillman (W)', 'Machado, 3B') against live_roster."""
    if not roster_players:
        return None
    cleaned, pos_hint = _clean_boxscore_name(raw_name)
    target = _normalize_name_key(cleaned)
    if not target:
        return None
    if prefer_pitcher is None and pos_hint in ("P", "SP", "RP", "CP"):
        prefer_pitcher = True

    cands = []
    for p in roster_players:
        if not isinstance(p, dict):
            continue
        p_tid = int(p.get("mlb_team_id", p.get("team_id", -1)))
        tid_rank = 0 if (team_id is None or p_tid == int(team_id)) else 1
        pit_rank = 0 if (prefer_pitcher is None or bool(_is_pitcher_card(p)) == prefer_pitcher) else 1
        pos_rank = 0 if (not pos_hint or _card_matches_pos_hint(p, pos_hint)) else 1
        cands.append((tid_rank, pit_rank, pos_rank, -int(p.get("ovr", 0)), p))

    cands.sort(key=lambda item: (item[0], item[1], item[2], item[3]))

    def _p_full(p):
        full = _normalize_name_key(p.get("name"))
        if full:
            return full
        return _normalize_name_key(f"{p.get('first_name', '')} {p.get('last_name', '')}")

    # 1. Exact full name
    for tid_only in (True, False):
        for tid_rank, pit_rank, _pos_rank, _neg_ovr, p in cands:
            if tid_only and tid_rank != 0:
                continue
            if _p_full(p) == target:
                return p

    # 2. Initial + last name (e.g. "C. Tillman")
    parts = target.split(" ", 1)
    if len(parts) == 2:
        t_first_clean = parts[0].replace(".", "")
        t_last = parts[1]
        if t_first_clean and t_last:
            for tid_only in (True, False):
                for allow_other_role in (False, True):
                    matches = []
                    for tid_rank, pit_rank, _pos_rank, _neg_ovr, p in cands:
                        if tid_only and tid_rank != 0:
                            continue
                        if not allow_other_role and pit_rank != 0:
                            continue
                        p_first = _normalize_name_key(p.get("first_name")).replace(".", "")
                        p_last = _normalize_name_key(p.get("last_name"))
                        if p_last == t_last and p_first and p_first[0] == t_first_clean[0]:
                            matches.append(p)
                    if matches:
                        return matches[0]

    # 3. Last-name-only (prefer matching team_id + pos_hint)
    for tid_only in (True, False):
        matches = []
        for tid_rank, pit_rank, pos_rank, _neg_ovr, p in cands:
            if tid_only and tid_rank != 0:
                continue
            if pit_rank != 0:
                continue
            p_last = _normalize_name_key(p.get("last_name"))
            if p_last == target:
                matches.append((pos_rank, p))
        if matches:
            if pos_hint:
                exact_pos = [p for pr, p in matches if pr == 0]
                if exact_pos:
                    return exact_pos[0]
            if len(matches) == 1 or (tid_only and team_id is not None):
                return matches[0][1]
    return None


def _parse_highlight_counts(highlights, wanted_types=("HR", "SB")):
    want = {t.upper() for t in wanted_types}
    out = {t: {} for t in want}
    if not isinstance(highlights, list):
        return out
    for entry in highlights:
        if not isinstance(entry, dict):
            continue
        htype = str(entry.get("highlight") or "").strip().upper()
        if htype not in want:
            continue
        raw_players = str(entry.get("players") or "").strip()
        if not raw_players:
            continue
        for token in raw_players.split(","):
            tok = token.strip()
            if not tok:
                continue
            m = re.match(r"^(.*?)\s*\((\d+)\)\s*$", tok)
            if m:
                pname = m.group(1).strip()
                cnt = max(0, int(m.group(2)))
            else:
                pname = tok
                cnt = 1
            if pname and cnt > 0:
                out[htype][pname] = out[htype].get(pname, 0) + cnt
    return out


def _parse_saved_boxscore(profile, game_entry):
    g = game_entry or {}
    gid = int(g.get("id", 0) or 0)
    if not gid:
        return None
    saved = (profile.data.get("game_logs") or {}).get(str(gid))
    if not isinstance(saved, dict):
        return None
    boxscore_raw = str(saved.get("boxscore_raw") or "").strip()
    if not boxscore_raw:
        return None

    home_id, away_id = _resolve_summary_team_ids(profile, g)
    away_dict = {}
    home_dict = {}
    away_r = []
    home_r = []
    linescore_obj = None

    if boxscore_raw.startswith("<"):
        try:
            root = ET.fromstring(boxscore_raw)
            box_el = root if root.tag == "boxscore" else root.find(".//boxscore")
            if box_el is not None:
                team_els = box_el.findall("./team")
                parsed_teams = []
                for t_el in team_els[:2]:
                    ls_el = t_el.find("./linescore")
                    box_r_vals = []
                    if ls_el is not None and ls_el.attrib.get("box_r"):
                        box_r_vals = [bounded_int(x, 0, minimum=0) for x in ls_el.attrib["box_r"].split(",") if x.strip() != ""]
                    bat_list = [dict(b.attrib) for b in t_el.findall("./batting_stats/batting_stat")]
                    pit_list = [dict(p.attrib) for p in t_el.findall("./pitching_stats/pitching_stat")]
                    hl_list = [dict(h.attrib) for h in t_el.findall("./highlights/highlight")]
                    parsed_teams.append({
                        "team_name": t_el.attrib.get("team_name", ""),
                        "team_id": bounded_int(t_el.attrib.get("team_id", -1), -1),
                        "box_r": box_r_vals,
                        "batting_stats": bat_list,
                        "pitching_stats": pit_list,
                        "highlights": hl_list,
                    })
                if len(parsed_teams) >= 2:
                    away_dict, home_dict = parsed_teams[0], parsed_teams[1]
                    if parsed_teams[0]["team_id"] == home_id and parsed_teams[1]["team_id"] != home_id:
                        away_dict, home_dict = parsed_teams[1], parsed_teams[0]
                    away_r = list(away_dict.get("box_r") or [])
                    home_r = list(home_dict.get("box_r") or [])
                elif len(parsed_teams) == 1:
                    away_dict = parsed_teams[0]
                    away_r = list(away_dict.get("box_r") or [])
        except ET.ParseError:
            return None
        return {
            "away_dict": away_dict,
            "home_dict": home_dict,
            "away_r": away_r,
            "home_r": home_r,
            "linescore_obj": None,
        }

    teams_parsed = []
    for obj in _parse_lenient_json_objects(boxscore_raw):
        if not isinstance(obj, dict):
            continue
        if "innings" in obj and isinstance(obj["innings"], list):
            linescore_obj = obj
        elif "team" in obj and isinstance(obj["team"], dict):
            teams_parsed.append(obj["team"])
        elif "teams" in obj and isinstance(obj["teams"], list):
            for t in obj["teams"]:
                if isinstance(t, dict):
                    teams_parsed.append(t.get("team", t) if isinstance(t.get("team"), dict) else t)
        elif "batting_stats" in obj or "pitching_stats" in obj:
            teams_parsed.append(obj)

    if len(teams_parsed) >= 1:
        away_dict = teams_parsed[0]
    if len(teams_parsed) >= 2:
        home_dict = teams_parsed[1]
        t0_id = bounded_int(teams_parsed[0].get("team_id", -1), -1)
        t1_id = bounded_int(teams_parsed[1].get("team_id", -1), -1)
        if t0_id == home_id and t1_id != home_id:
            away_dict, home_dict = teams_parsed[1], teams_parsed[0]

    if linescore_obj and isinstance(linescore_obj.get("innings"), list):
        inns = [x for x in linescore_obj["innings"] if isinstance(x, dict)]
        if inns:
            away_r = [bounded_int(x.get("away", 0), 0, minimum=0) for x in inns]
            home_r = [bounded_int(x.get("home", 0), 0, minimum=0) for x in inns]

    if not away_r:
        br = away_dict.get("box_r")
        if isinstance(br, list):
            away_r = [bounded_int(x, 0, minimum=0) for x in br]
        elif isinstance(br, str) and br.strip():
            away_r = [bounded_int(x, 0, minimum=0) for x in br.split(",") if x.strip() != ""]
    if not home_r:
        br = home_dict.get("box_r")
        if isinstance(br, list):
            home_r = [bounded_int(x, 0, minimum=0) for x in br]
        elif isinstance(br, str) and br.strip():
            home_r = [bounded_int(x, 0, minimum=0) for x in br.split(",") if x.strip() != ""]

    return {
        "away_dict": away_dict,
        "home_dict": home_dict,
        "away_r": away_r,
        "home_r": home_r,
        "linescore_obj": linescore_obj,
    }


def _apply_boxscore_player_stats(profile, game_entry, parsed_box):
    if not game_entry or game_entry.get("player_stats_applied") or not parsed_box:
        return False
    away_dict = parsed_box.get("away_dict") or {}
    home_dict = parsed_box.get("home_dict") or {}
    home_id, away_id = _resolve_summary_team_ids(profile, game_entry)
    player_is_home = (home_id == profile.player_id) or (away_id != profile.player_id)

    user_team = home_dict if player_is_home else away_dict
    for cand in (home_dict, away_dict):
        if not isinstance(cand, dict):
            continue
        if bounded_int(cand.get("team_id", -1), -1) == profile.player_id or bounded_int(cand.get("player_id", -1), -1) == profile.player_id:
            user_team = cand
            break

    bat_list = user_team.get("batting_stats") if isinstance(user_team.get("batting_stats"), list) else []
    pit_list = user_team.get("pitching_stats") if isinstance(user_team.get("pitching_stats"), list) else []
    if not bat_list and not pit_list:
        return False

    hl_counts = _parse_highlight_counts(user_team.get("highlights") or [], ("HR", "SB"))
    hr_map = hl_counts.get("HR", {})
    sb_map = hl_counts.get("SB", {})

    def _lookup_hl(hmap, pname):
        total = 0
        for hname, cnt in hmap.items():
            if _names_match(hname, pname):
                total += cnt
        return total

    updated_any = False
    for b in bat_list:
        if not isinstance(b, dict):
            continue
        pname = str(b.get("player_name") or "").strip()
        card = _match_owned_card_by_name(profile, pname, prefer_pitcher=False)
        if card is None or _is_pitcher_card(card):
            continue
        s = card.setdefault("season_2015", {})
        s["ab"] = int(s.get("ab", 0)) + bounded_int(b.get("ab", 0), 0, minimum=0)
        s["h"] = int(s.get("h", 0)) + bounded_int(b.get("h", 0), 0, minimum=0)
        s["r"] = int(s.get("r", 0)) + bounded_int(b.get("r", 0), 0, minimum=0)
        s["rbi"] = int(s.get("rbi", 0)) + bounded_int(b.get("rbi", 0), 0, minimum=0)
        s["bb"] = int(s.get("bb", 0)) + bounded_int(b.get("bb", 0), 0, minimum=0)
        s["so"] = int(s.get("so", 0)) + bounded_int(b.get("so", 0), 0, minimum=0)
        s["hr"] = int(s.get("hr", 0)) + max(
            bounded_int(b.get("hr", 0), 0, minimum=0),
            _lookup_hl(hr_map, pname),
        )
        s["sb"] = int(s.get("sb", 0)) + max(
            bounded_int(b.get("sb", 0), 0, minimum=0),
            _lookup_hl(sb_map, pname),
        )
        s["avg"] = _format_avg(s["h"], s["ab"])
        updated_any = True

    win_p_name = str(game_entry.get("win_p_name") or "").strip()
    lose_p_name = str(game_entry.get("lose_p_name") or "").strip()
    save_p_name = str(game_entry.get("save_p_name") or "").strip()

    for p in pit_list:
        if not isinstance(p, dict):
            continue
        pname = str(p.get("player_name") or "").strip()
        card = _match_owned_card_by_name(profile, pname, prefer_pitcher=True)
        if card is None:
            continue
        s = card.setdefault("season_2015", {})
        s["er"] = int(s.get("er", 0)) + bounded_int(p.get("er", 0), 0, minimum=0)
        add_outs = _parse_ip_thirds(p.get("ip_thirds") if p.get("ip_thirds") not in (None, "") else p.get("ip", "0.0"))
        s["ip_thirds"] = int(s.get("ip_thirds", _parse_ip_thirds(s.get("ip", "0.0")))) + add_outs
        s["so"] = int(s.get("so", 0)) + bounded_int(p.get("so", 0), 0, minimum=0)
        s["bb"] = int(s.get("bb", 0)) + bounded_int(p.get("bb", 0), 0, minimum=0)
        s["h"] = int(s.get("h", 0)) + bounded_int(p.get("h", 0), 0, minimum=0)
        s["r"] = int(s.get("r", 0)) + bounded_int(p.get("r", 0), 0, minimum=0)
        w_add = bounded_int(p.get("w", p.get("win", 0)), 0, minimum=0)
        l_add = bounded_int(p.get("l", p.get("loss", 0)), 0, minimum=0)
        sv_add = bounded_int(p.get("sv", p.get("save", 0)), 0, minimum=0)
        if not w_add and win_p_name and _names_match(pname, win_p_name):
            w_add = 1
        if not l_add and lose_p_name and _names_match(pname, lose_p_name):
            l_add = 1
        if not sv_add and save_p_name and _names_match(pname, save_p_name):
            sv_add = 1
        s["w"] = int(s.get("w", 0)) + w_add
        s["l"] = int(s.get("l", 0)) + l_add
        s["sv"] = int(s.get("sv", 0)) + sv_add
        outs = int(s["ip_thirds"])
        s["ip"] = f"{outs // 3}.{outs % 3}"
        s["era"] = f"{(int(s['er']) * 27.0 / outs):.2f}" if outs > 0 else "0.00"
        updated_any = True

    if updated_any:
        game_entry["player_stats_applied"] = True
    return updated_any


def _apply_direct_player_stats(profile, game_entry, raw_stats):
    """Apply optional JSON players/player_stats payload from arena_player.update_stats."""
    if not game_entry or game_entry.get("player_stats_applied") or not raw_stats:
        return False
    objs = _parse_lenient_json_objects(raw_stats) if isinstance(raw_stats, str) else (raw_stats if isinstance(raw_stats, list) else [raw_stats])
    if not objs:
        return False
    inv = profile.data.get("inventory", {})
    by_rid = {}
    for card in inv.values():
        if isinstance(card, dict):
            raw_rid = card.get("roster_player_id", card.get("id"))
            if raw_rid is None or str(raw_rid).strip() == "":
                continue
            rid = int(raw_rid)
            if rid != 0:
                by_rid[rid] = card

    applied = False
    for row in objs:
        if not isinstance(row, dict):
            continue
        card = None
        for key in ("roster_player_id", "id", "player_id"):
            raw_id = row.get(key)
            if raw_id not in (None, ""):
                s_id = str(raw_id).strip()
                if s_id in inv:
                    card = inv[s_id]
                    break
                if s_id.isdigit() and int(s_id) in by_rid:
                    card = by_rid[int(s_id)]
                    break
        if card is None and row.get("player_name"):
            card = _match_owned_card_by_name(profile, row.get("player_name"))
        if card is None:
            continue
        s = card.setdefault("season_2015", {})
        if _is_pitcher_card(card) or any(k in row for k in ("ip", "ip_thirds", "er", "w", "l", "sv")):
            s["er"] = int(s.get("er", 0)) + bounded_int(row.get("er", 0), 0, minimum=0)
            add_outs = _parse_ip_thirds(row.get("ip_thirds") if row.get("ip_thirds") not in (None, "") else row.get("ip", "0.0"))
            s["ip_thirds"] = int(s.get("ip_thirds", _parse_ip_thirds(s.get("ip", "0.0")))) + add_outs
            s["so"] = int(s.get("so", 0)) + bounded_int(row.get("so", 0), 0, minimum=0)
            s["w"] = int(s.get("w", 0)) + bounded_int(row.get("w", 0), 0, minimum=0)
            s["l"] = int(s.get("l", 0)) + bounded_int(row.get("l", 0), 0, minimum=0)
            s["sv"] = int(s.get("sv", 0)) + bounded_int(row.get("sv", 0), 0, minimum=0)
            outs = int(s["ip_thirds"])
            s["ip"] = f"{outs // 3}.{outs % 3}"
            s["era"] = f"{(int(s['er']) * 27.0 / outs):.2f}" if outs > 0 else "0.00"
        else:
            for k in ("ab", "h", "hr", "rbi", "sb", "so"):
                s[k] = int(s.get(k, 0)) + bounded_int(row.get(k, 0), 0, minimum=0)
            s["avg"] = _format_avg(s["h"], s["ab"])
        applied = True

    if applied:
        game_entry["player_stats_applied"] = True
    return applied


def _find_pitcher_box_line(pitching_stats, pitcher_name):
    if not pitcher_name or not isinstance(pitching_stats, list):
        return None
    for p in pitching_stats:
        if isinstance(p, dict) and _names_match(p.get("player_name", ""), pitcher_name):
            return p
    return None


def _select_potg(team_dict, highlights=None):
    if not isinstance(team_dict, dict):
        return "", None
    hl_map = _parse_highlight_counts(highlights if highlights is not None else (team_dict.get("highlights") or []), ("HR",))
    hr_map = hl_map.get("HR", {})

    def _lookup_hr(pname):
        total = 0
        for hname, cnt in hr_map.items():
            if _names_match(hname, pname):
                total += cnt
        return total

    best_score = -1e9
    best_name = ""
    best_stats = None

    for b in (team_dict.get("batting_stats") or []):
        if not isinstance(b, dict):
            continue
        pname = str(b.get("player_name") or "").strip()
        if not pname:
            continue
        ab = bounded_int(b.get("ab", 0), 0, minimum=0)
        h = bounded_int(b.get("h", 0), 0, minimum=0)
        hr = bounded_int(b.get("hr", _lookup_hr(pname)), 0, minimum=0)
        rbi = bounded_int(b.get("rbi", 0), 0, minimum=0)
        r = bounded_int(b.get("r", 0), 0, minimum=0)
        bb = bounded_int(b.get("bb", 0), 0, minimum=0)
        score = h * 2.0 + hr * 4.0 + rbi * 2.0 + r * 1.0 + bb * 0.5
        if score > best_score:
            best_score = score
            best_name = pname
            best_stats = {
                "stat1_name": "AB", "stat1_val": str(ab),
                "stat2_name": "H", "stat2_val": str(h),
                "stat3_name": "HR", "stat3_val": str(hr),
                "stat4_name": "RBI", "stat4_val": str(rbi),
            }

    for p in (team_dict.get("pitching_stats") or []):
        if not isinstance(p, dict):
            continue
        pname = str(p.get("player_name") or "").strip()
        if not pname:
            continue
        ip_thirds = _parse_ip_thirds(p.get("ip_thirds") if p.get("ip_thirds") not in (None, "") else p.get("ip", "0.0"))
        er = bounded_int(p.get("er", 0), 0, minimum=0)
        h = bounded_int(p.get("h", 0), 0, minimum=0)
        so = bounded_int(p.get("so", 0), 0, minimum=0)
        score = (ip_thirds / 3.0) * 1.5 + so * 0.75 - er * 2.0 - h * 0.25
        if score > best_score:
            best_score = score
            best_name = pname
            best_stats = {
                "stat1_name": "IP", "stat1_val": f"{ip_thirds // 3}.{ip_thirds % 3}",
                "stat2_name": "H", "stat2_val": str(h),
                "stat3_name": "ER", "stat3_val": str(er),
                "stat4_name": "SO", "stat4_val": str(so),
            }

    return best_name, best_stats


def _game_summary_xml(profile, game_entry=None, roster_players=None):
    g = game_entry or {}
    my_runs = int(g.get("my_runs", 0))
    opp_runs = int(g.get("opp_runs", 0))
    my_hits = int(g.get("my_hits", 0))
    opp_hits = int(g.get("opp_hits", 0))
    my_err = int(g.get("my_errors", 0))
    opp_err = int(g.get("opp_errors", 0))
    innings = max(0, int(g.get("innings", 9)))
    won = bool(g.get("won", True))

    home_id, away_id = _resolve_summary_team_ids(profile, g)
    player_is_home = (home_id == profile.player_id) or (away_id != profile.player_id)

    if player_is_home:
        home_runs, away_runs = my_runs, opp_runs
        home_hits, away_hits = my_hits, opp_hits
        home_err, away_err = my_err, opp_err
    else:
        away_runs, home_runs = my_runs, opp_runs
        away_hits, home_hits = my_hits, opp_hits
        away_err, home_err = my_err, opp_err

    if "home_won" in g and str(g["home_won"]).strip() != "":
        home_won = str(g["home_won"]).strip().lower() in ("true", "1")
    else:
        home_won = won if player_is_home else (not won)

    home_name, home_loc, home_owner, home_rating, (home_h, home_s, home_b) = _resolve_team_summary_meta(profile, home_id)
    away_name, away_loc, away_owner, away_rating, (away_h, away_s, away_b) = _resolve_team_summary_meta(profile, away_id)

    win_h, win_s, win_b = (home_h, home_s, home_b) if home_won else (away_h, away_s, away_b)
    lose_h, lose_s, lose_b = (away_h, away_s, away_b) if home_won else (home_h, home_s, home_b)

    parsed_box = _parse_saved_boxscore(profile, g)
    saved_away_r = g.get("away_inning_runs")
    saved_home_r = g.get("home_inning_runs")
    if isinstance(saved_away_r, list) and isinstance(saved_home_r, list) and (saved_away_r or saved_home_r):
        box_away_r = [bounded_int(x, 0, minimum=0) for x in saved_away_r]
        box_home_r = [bounded_int(x, 0, minimum=0) for x in saved_home_r]
    else:
        box_away_r = (parsed_box or {}).get("away_r") or []
        box_home_r = (parsed_box or {}).get("home_r") or []
    if box_away_r or box_home_r:
        num_innings = max(9, innings, len(box_away_r), len(box_home_r))
        raw_away_inn = list(box_away_r) + [0] * (num_innings - len(box_away_r))
        raw_home_inn = list(box_home_r) + [0] * (num_innings - len(box_home_r))
    else:
        num_innings = max(9, innings)
        raw_away_inn = [0] * num_innings
        raw_home_inn = [0] * num_innings
        if away_runs > 0:
            for r_idx in range(away_runs):
                raw_away_inn[r_idx % max(1, min(max(1, innings), num_innings))] += 1
        if home_runs > 0:
            for r_idx in range(home_runs):
                raw_home_inn[r_idx % max(1, min(max(1, innings), num_innings))] += 1
    inning_nodes = "".join(
        elem("inning", {"inning": i + 1, "away": raw_away_inn[i], "home": raw_home_inn[i]})
        for i in range(num_innings)
    )
    start_inn = max(0, num_innings - 9)
    inn_attrs = {}
    for i in range(9):
        src_idx = start_inn + i
        inn_attrs[f"inning_{i + 1}"] = src_idx + 1
        inn_attrs[f"away_runs_{i + 1}"] = raw_away_inn[src_idx]
        inn_attrs[f"home_runs_{i + 1}"] = raw_home_inn[src_idx]
    game_node = elem("game", {
        "id": int(g.get("id", 0)),
        "innings": innings,
        "away_runs": away_runs,
        "away_hits": away_hits,
        "away_errors": away_err,
        "home_runs": home_runs,
        "home_hits": home_hits,
        "home_errors": home_err,
        **inn_attrs,
    })
    linescore = elem("linescore", {
        "away_runs": away_runs,
        "away_hits": away_hits,
        "away_errors": away_err,
        "home_runs": home_runs,
        "home_hits": home_hits,
        "home_errors": home_err,
    }, inning_nodes)

    empty_stats = {
        "stat1_name": "", "stat1_val": "",
        "stat2_name": "", "stat2_val": "",
        "stat3_name": "", "stat3_val": "",
        "stat4_name": "", "stat4_val": "",
    }
    away_dict = (parsed_box or {}).get("away_dict") or {}
    home_dict = (parsed_box or {}).get("home_dict") or {}
    all_pitchers = list(away_dict.get("pitching_stats") or []) + list(home_dict.get("pitching_stats") or [])

    def _resolve_person(raw_name, fallback_team_id, prefer_pitcher=None):
        first_n, last_n = _split_display_name(raw_name)
        card = _match_owned_card_by_name(profile, raw_name, prefer_pitcher=prefer_pitcher) if raw_name else None
        if card is not None:
            cf = str(card.get("first_name") or first_n)
            cl = str(card.get("last_name") or last_n)
            cid = int(card.get("roster_player_id", card.get("id", 0)))
            tid = int(card.get("mlb_team_id", card.get("team_id", fallback_team_id)))
            return cid, cf, cl, tid
        rp = _match_roster_player_by_name(roster_players, raw_name, team_id=fallback_team_id, prefer_pitcher=prefer_pitcher) if raw_name else None
        if rp is not None:
            rf = str(rp.get("first_name") or first_n)
            rl = str(rp.get("last_name") or last_n)
            rid = int(rp.get("roster_player_id", rp.get("id", 0)))
            rtid = int(rp.get("mlb_team_id", rp.get("team_id", fallback_team_id)))
            return rid, rf, rl, rtid
        return 0, first_n, last_n, fallback_team_id

    def _pitcher_node(tag_name, raw_name, fallback_team_id):
        stats_attrs = dict(empty_stats)
        line = _find_pitcher_box_line(all_pitchers, raw_name)
        if line is not None:
            outs = _parse_ip_thirds(line.get("ip_thirds") if line.get("ip_thirds") not in (None, "") else line.get("ip", "0.0"))
            stats_attrs = {
                "stat1_name": "IP", "stat1_val": f"{outs // 3}.{outs % 3}",
                "stat2_name": "H", "stat2_val": str(bounded_int(line.get("h", 0), 0, minimum=0)),
                "stat3_name": "ER", "stat3_val": str(bounded_int(line.get("er", 0), 0, minimum=0)),
                "stat4_name": "SO", "stat4_val": str(bounded_int(line.get("so", 0), 0, minimum=0)),
            }
        cid, first_n, last_n, tid = _resolve_person(raw_name, fallback_team_id, prefer_pitcher=True)
        return elem(tag_name, {"id": cid, "first_name": first_n, "last_name": last_n, "team_id": tid, **stats_attrs})

    win_team_dict = home_dict if home_won else away_dict
    lose_team_dict = away_dict if home_won else home_dict
    win_tid = home_id if home_won else away_id
    lose_tid = away_id if home_won else home_id

    potg_name, potg_stats = _select_potg(win_team_dict)
    potg_tid = win_tid
    if not potg_name:
        potg_name, potg_stats = _select_potg(lose_team_dict)
        potg_tid = lose_tid
    potg_cid, potg_first, potg_last, potg_tid = _resolve_person(potg_name, potg_tid, prefer_pitcher=None)
    potg_node = elem("potg", {
        "id": potg_cid,
        "first_name": potg_first,
        "last_name": potg_last,
        "team_id": potg_tid if potg_name else 0,
        **(potg_stats or empty_stats),
    })

    my_rating_init = int(g.get("rating_init", home_rating if player_is_home else away_rating))
    my_rating_change = int(g.get("rating_change", 0))
    my_rating_end = int(g.get("rating_end", my_rating_init + my_rating_change))

    default_opp_rating = away_rating if player_is_home else home_rating
    if "opp_rating_init" in g:
        opp_rating_init = int(g.get("opp_rating_init", default_opp_rating))
        opp_rating_change = int(g.get("opp_rating_change", 0))
        opp_rating_end = int(g.get("opp_rating_end", opp_rating_init + opp_rating_change))
    else:
        opp_rating_init = default_opp_rating
        opp_rating_change = 0
        opp_rating_end = default_opp_rating

    if player_is_home:
        home_rating_init, home_rating_change, home_rating_end = my_rating_init, my_rating_change, my_rating_end
        away_rating_init, away_rating_change, away_rating_end = opp_rating_init, opp_rating_change, opp_rating_end
    else:
        away_rating_init, away_rating_change, away_rating_end = my_rating_init, my_rating_change, my_rating_end
        home_rating_init, home_rating_change, home_rating_end = opp_rating_init, opp_rating_change, opp_rating_end

    summary_children = (
        elem("home_team", {
            "id": home_id,
            "name": home_name,
            "location": home_loc,
            "owner_name": home_owner,
            "rating_init": home_rating_init,
            "rating_change": home_rating_change,
            "rating_end": home_rating_end,
        })
        + elem("away_team", {
            "id": away_id,
            "name": away_name,
            "location": away_loc,
            "owner_name": away_owner,
            "rating_init": away_rating_init,
            "rating_change": away_rating_change,
            "rating_end": away_rating_end,
        })
        + game_node
        + linescore
        + _pitcher_node("winning_pitcher", g.get("win_p_name", ""), win_tid)
        + _pitcher_node("losing_pitcher", g.get("lose_p_name", ""), lose_tid)
        + potg_node
    )

    winning_team_name = "" if g.get("friendly_quit") else (home_name if home_won else away_name)
    return elem("arena_game_summary", {
        "id": int(g.get("id", 0)),
        "game_type": g.get("game_type", "ARENA"),
        "inning": innings,
        "winning_team": winning_team_name,
        "date": g.get("timestamp", _now_iso()),
        "away_primary_hue": away_h,
        "away_primary_saturation": away_s,
        "away_primary_brightness": away_b,
        "home_primary_hue": home_h,
        "home_primary_saturation": home_s,
        "home_primary_brightness": home_b,
        "win_primary_hue": win_h,
        "win_primary_saturation": win_s,
        "win_primary_brightness": win_b,
        "lose_primary_hue": lose_h,
        "lose_primary_saturation": lose_s,
        "lose_primary_brightness": lose_b,
    }, summary_children)


# ---------------------------------------------------------------------------
# Player Card, Pack Reveal, Market, Collection, Standings, Achievements,
# Game History, Dynasty Player & Inventory helpers
# ---------------------------------------------------------------------------

def _enrich_card_from_roster(card, roster_players=None):
    if not card or not roster_players:
        return card
    bio_keys = (
        "age", "height", "weight", "service_years",
        "secondary_pos_c", "secondary_pos_1b", "secondary_pos_2b", "secondary_pos_3b",
        "secondary_pos_ss", "secondary_pos_lf", "secondary_pos_cf", "secondary_pos_rf",
    )
    if card.get("season_2014") and card.get("career_stats") and all(k in card for k in bio_keys):
        return card
    rid = int(card.get("roster_player_id", card.get("id", -1)))
    if rid <= 0:
        return card
    for p in roster_players:
        if int(p.get("roster_player_id", -1)) == rid or int(p.get("id", -1)) == rid:
            merged = copy.copy(card)
            if p.get("season_2014") and not merged.get("season_2014"):
                merged["season_2014"] = p["season_2014"]
            if p.get("career_stats") and not merged.get("career_stats"):
                merged["career_stats"] = p["career_stats"]
            for k in bio_keys:
                if k not in merged and k in p:
                    merged[k] = p[k]
            return merged
    return card


def _resolve_card_any(profile, params, roster_players=None):
    params = params or {}
    for key in ("item_mlb_player_id", "arena_player_id", "roster_player_id", "id", "player_id", "roster_id", "item_id"):
        raw = params.get(key)
        if raw is None or str(raw).strip() == "":
            continue
        target = str(raw).strip()
        inv = profile.data.get("inventory", {})
        if target in inv:
            return _enrich_card_from_roster(inv[target], roster_players)
        try:
            target_int = int(target)
        except ValueError:
            continue
        dd_plr = profile.data.get("dd_player")
        if isinstance(dd_plr, dict) and target_int in (DD_PLAYER_ROSTER_ID, DD_PLAYER_ID):
            return dd_plr
        for card in inv.values():
            raw_rpid = card.get("roster_player_id")
            raw_id = card.get("id")
            raw_iid = card.get("item_id")
            if (
                (raw_rpid is not None and int(raw_rpid) == target_int)
                or (raw_id is not None and int(raw_id) == target_int)
                or (raw_iid is not None and int(raw_iid) == target_int)
            ):
                return _enrich_card_from_roster(card, roster_players)
        if isinstance(dd_plr, dict):
            dd_id = dd_plr.get("id")
            dd_rpid = dd_plr.get("roster_player_id")
            if (dd_id is not None and int(dd_id) == target_int) or (dd_rpid is not None and int(dd_rpid) == target_int):
                return dd_plr
        if roster_players:
            for p in roster_players:
                p_rpid = p.get("roster_player_id")
                p_id = p.get("id")
                p_iid = p.get("item_id")
                if (
                    (p_rpid is not None and int(p_rpid) == target_int)
                    or (p_id is not None and int(p_id) == target_int)
                    or (p_iid is not None and int(p_iid) == target_int)
                ):
                    return p
    return None


def _card_team_hsv(card):
    tid = int(card.get("mlb_team_id", card.get("team_id", 0)))
    if 0 <= tid < len(MLB_TEAM_META):
        return _hsv_to_ps3(*MLB_TEAM_META[tid][2])
    return _hsv_to_ps3(210, 75, 55)


def _rating_progress_attrs(rating):
    r = int(rating or 0)
    # Exact texture names from BCUS01089 PS3\ui\frontend\frontend.tx3 (ONLINE UTILS texture lookup).
    tiers = (
        (0, 1350, "Spring Training", "achievement_st"),
        (1350, 1500, "Regular Season", "achievement_ss"),
        (1500, 1650, "Division Series", "achievement_ds"),
        (1650, 1800, "Championship", "achievement_cs"),
        (1800, 2200, "World Series", "achievement_ws"),
    )
    idx = 0
    for i, (lo, hi, _name, _tex) in enumerate(tiers):
        if r >= lo:
            idx = i
    lo, hi, cur_name, cur_tex = tiers[idx]
    prev_name, prev_tex = (tiers[idx - 1][2], tiers[idx - 1][3]) if idx > 0 else (cur_name, cur_tex)
    next_name, next_tex = (tiers[idx + 1][2], tiers[idx + 1][3]) if idx + 1 < len(tiers) else (cur_name, cur_tex)
    return {
        "rating_current": r,
        "rating_min": lo,
        "rating_max": hi,
        "division_min": prev_name,
        "division_max": next_name,
        "division_tex": cur_tex,
        "division_min_tex": prev_tex,
        "division_max_tex": next_tex,
    }


_PITCH_TYPE_NAMES = {
    0: "4 Seam FB",
    1: "2 Seam FB",
    2: "Cutter",
    3: "Sinker",
    4: "Slider",
    5: "Curveball",
    6: "Changeup",
    7: "Splitter",
    8: "Forkball",
    9: "Screwball",
    10: "Knuckleball",
    11: "Knuckle-Curve",
    12: "Circle Change",
    13: "Palmball",
    14: "Sweeping Curve",
    15: "12-6 Curve",
    16: "Running FB",
}


def _potential_letter(pot):
    p = int(pot or 70)
    if p >= 90:
        return "A"
    if p >= 80:
        return "B"
    if p >= 70:
        return "C"
    if p >= 60:
        return "D"
    return "F"


def _player_card_xml(card, tag="player"):
    if not card:
        return elem(tag)
    ph, ps, pb = _card_team_hsv(card)
    is_pit = _is_pitcher_card(card)
    ovr = int(card.get("ovr", card.get("rank", 75)))
    pot = int(card.get("potential", ovr))
    age = int(card.get("age", 26))
    height = int(card.get("height", 73))
    weight = int(card.get("weight", 205))
    bats = str(card.get("bats", "R"))[:1].upper()
    throws = str(card.get("throws", "R"))[:1].upper()
    jnum = int(card.get("jersey_number", 0) or 0)
    role_code = _PITCH_ROLE_CODE.get(str(card.get("role") or card.get("display_position") or "SP").upper(), 0) if is_pit else 0
    pos_code = 0 if is_pit else _card_pos_code(card)
    pos_label = str(card.get("role") or "SP").upper() if is_pit else str(card.get("position") or "1B").upper()
    attrs = copy.copy(card)
    raw_pitches = list(card.get("pitch_types") or [])
    for list_k in (
        "pitch_types", "pitch_types_6", "pitch_controls", "pitch_velocities", "pitch_breaks",
        "season_2014", "career_stats", "appearance", "appearance_dict", "base_attrs",
    ):
        attrs.pop(list_k, None)
    pitch_attrs = {}
    for idx in range(5):
        if is_pit and idx < len(raw_pitches):
            pt_id = int(raw_pitches[idx])
            pitch_attrs[f"pitch{idx}"] = _PITCH_TYPE_NAMES.get(pt_id, f"Pitch {pt_id}") if pt_id != 255 else ""
        else:
            pitch_attrs[f"pitch{idx}"] = ""
    attrs.update({
        "id": int(card.get("id", card.get("roster_player_id", 0))),
        "roster_player_id": int(card.get("roster_player_id", card.get("id", 0))),
        "position": pos_label,
        "position_code": pos_code,
        "role": role_code,
        "is_pitcher": 1 if is_pit else 0,
        "is_mlb": 1,
        "number": jnum,
        "jersey_number": jnum,
        "throw_hand": _card_hand_code(throws),
        "bat_hand": _card_hand_code(bats),
        "bt_n": "B/T",
        "bt_v": f"{bats}/{throws}",
        "ga_n": "AGE",
        "ga_v": str(age),
        "htwt_n": "HT/WT",
        "htwt_v": f"{height // 12}'{height % 12}\"/{weight} LBS",
        "apt_n": "POTENTIAL",
        "apt_v": _potential_letter(pot),
        "age": age,
        "height": height,
        "weight": weight,
        "service_years": int(card.get("service_years", 3)),
        "mlb_service_time": int(card.get("service_years", 3)),
        "ovr": ovr,
        "rank": ovr,
        "overall": ovr,
        "potential": pot,
        "primary_hue": ph,
        "primary_saturation": ps,
        "primary_brightness": pb,
        "player_attributes": _card_player_attributes_str(card),
        **pitch_attrs,
        **_card_ui_attrs(card),
    })
    for k, v in list(attrs.items()):
        if isinstance(v, bool):
            attrs[k] = "true" if v else "false"
    # Sibling <statbars><statpage><column header="..."><stat name="..." value="..."/>
    # Plus <statgrid><statcol header="..."><stat name="..." value="..."/></statcol> x 7 columns
    # matching dd_PlayerCard: online[arenapc][statgrid][statcol][0..6][stat][0..2][name|value].
    s2015 = card.get("season_2015") or {}
    s2014 = card.get("season_2014") or {}
    car = card.get("career_stats") or {}
    if is_pit:
        col1_hdr = "PITCHING"
        col1_stats = (
            ("STAMINA", int(card.get("stamina", 75))),
            ("H/9", int(card.get("hits_per_bf", 70))),
            ("K/9", int(card.get("k_per_bf", 70))),
            ("BB/9", int(card.get("bb_per_bf", 70))),
            ("HR/9", int(card.get("hr_per_bf", 70))),
            ("CLUTCH", int(card.get("pitching_clutch", 70))),
            ("CONTROL", int(card.get("control", 70))),
            ("VELOCITY", int(card.get("velocity", 70))),
            ("BREAK", int(card.get("movement", 70))),
        )
        w15 = int(s2015.get("w", 0))
        l15 = int(s2015.get("l", 0))
        er15 = int(s2015.get("er", 0))
        so15 = int(s2015.get("so", 0))
        sv15 = int(s2015.get("sv", 0))
        ip15_thirds = _parse_ip_thirds(s2015.get("ip_thirds") if s2015.get("ip_thirds") not in (None, "") else s2015.get("ip", "0.0"))
        ip15 = f"{ip15_thirds // 3}.{ip15_thirds % 3}"
        era15 = f"{(er15 * 27.0 / ip15_thirds):.2f}" if ip15_thirds > 0 else "0.00"
        has_s15 = any((w15, l15, er15, so15, sv15, ip15_thirds))

        base_car = car if any((int(car.get("w", 0)), int(car.get("l", 0)), int(car.get("er", 0)), int(car.get("so", 0)), int(car.get("sv", 0)), _parse_ip_thirds(car.get("ip_thirds") if car.get("ip_thirds") not in (None, "") else car.get("ip", "0.0")))) else (s2014 if has_s15 else car)
        car_w = int(base_car.get("w", 0)) + w15
        car_l = int(base_car.get("l", 0)) + l15
        car_er = int(base_car.get("er", 0)) + er15
        car_so = int(base_car.get("so", 0)) + so15
        car_sv = int(base_car.get("sv", 0)) + sv15
        car_outs = _parse_ip_thirds(base_car.get("ip_thirds") if base_car.get("ip_thirds") not in (None, "") else base_car.get("ip", "0.0")) + ip15_thirds
        car_ip = f"{car_outs // 3}.{car_outs % 3}" if has_s15 else base_car.get("ip", "0.0")
        car_era = (f"{(car_er * 27.0 / car_outs):.2f}" if car_outs > 0 else "0.00") if has_s15 else base_car.get("era", "0.00")

        grid_cols = (
            ("W",    (w15,   int(s2014.get("w", 0)),   car_w)),
            ("L",    (l15,   int(s2014.get("l", 0)),   car_l)),
            ("ERA",  (era15, s2014.get("era", "0.00"), car_era)),
            ("IP",   (ip15,  s2014.get("ip", "0.0"),   car_ip)),
            ("SO",   (so15,  int(s2014.get("so", 0)),  car_so)),
            ("SV",   (sv15,  int(s2014.get("sv", 0)),  car_sv)),
            ("ER",   (er15,  int(s2014.get("er", 0)),  car_er)),
        )
    else:
        col1_hdr = "HITTING"
        col1_stats = (
            ("CON R", int(card.get("contact_right", 65))),
            ("CON L", int(card.get("contact_left", 65))),
            ("POW R", int(card.get("power_right", 60))),
            ("POW L", int(card.get("power_left", 60))),
            ("VISION", int(card.get("plate_vision", 65))),
            ("DISC", int(card.get("plate_discipline", 65))),
            ("CLUTCH", int(card.get("batting_clutch", 65))),
            ("SPEED", int(card.get("speed", 65))),
            ("STEAL", int(card.get("baserunning_ability", 55))),
        )
        ab15 = int(s2015.get("ab", 0))
        h15 = int(s2015.get("h", 0))
        hr15 = int(s2015.get("hr", 0))
        rbi15 = int(s2015.get("rbi", 0))
        sb15 = int(s2015.get("sb", 0))
        so15 = int(s2015.get("so", 0))
        avg15 = _format_avg(h15, ab15)
        has_s15 = any((ab15, h15, hr15, rbi15, sb15, so15))

        base_car = car if any((int(car.get("ab", 0)), int(car.get("h", 0)), int(car.get("hr", 0)), int(car.get("rbi", 0)), int(car.get("sb", 0)), int(car.get("so", 0)))) else (s2014 if has_s15 else car)
        car_ab = int(base_car.get("ab", 0)) + ab15
        car_h = int(base_car.get("h", 0)) + h15
        car_hr = int(base_car.get("hr", 0)) + hr15
        car_rbi = int(base_car.get("rbi", 0)) + rbi15
        car_sb = int(base_car.get("sb", 0)) + sb15
        car_so = int(base_car.get("so", 0)) + so15
        car_avg = _format_avg(car_h, car_ab) if has_s15 else base_car.get("avg", ".000")

        grid_cols = (
            ("AVG", (avg15, s2014.get("avg", ".000"), car_avg)),
            ("HR",  (hr15,  int(s2014.get("hr", 0)),  car_hr)),
            ("RBI", (rbi15, int(s2014.get("rbi", 0)), car_rbi)),
            ("SB",  (sb15,  int(s2014.get("sb", 0)),  car_sb)),
            ("H",   (h15,   int(s2014.get("h", 0)),   car_h)),
            ("AB",  (ab15,  int(s2014.get("ab", 0)),  car_ab)),
            ("SO",  (so15,  int(s2014.get("so", 0)),  car_so)),
        )
    col2_stats = (
        ("FIELDING", int(card.get("fielding_ability", 65))),
        ("ARM STR", int(card.get("arm_strength", 65))),
        ("ARM ACC", int(card.get("arm_accuracy", 65))),
        ("REACTION", int(card.get("reaction_time", 65))),
    )
    col1_xml = elem("column", {"header": col1_hdr}, "".join(elem("stat", {"name": n, "value": v}) for n, v in col1_stats))
    col2_xml = elem("column", {"header": "FIELDING"}, "".join(elem("stat", {"name": n, "value": v}) for n, v in col2_stats))
    statbars = elem("statbars", children=elem("statpage", {"name": "ATTRIBUTES"}, col1_xml + col2_xml))
    row_labels = ("2015", "2014", "CAR")
    statcols_xml = "".join(
        elem("statcol", {"header": col_name}, "".join(
            elem("stat", {"name": f"{row_lbl} {col_name}", "value": row_vals[r_idx]})
            for r_idx, row_lbl in enumerate(row_labels)
        ))
        for col_name, row_vals in grid_cols
    )
    statgrid = elem("statgrid", children=statcols_xml)
    return elem(tag, attrs) + statbars + statgrid


def _pack_item_reveal_attrs(card):
    """Populate the 5 preview stat bars and metadata for ol_OpenPacksArena / ol_Marketplace."""
    if int(card.get("type_id", 0)) != 0:
        return {
            "bar_1": 0, "bar_2": 0, "bar_3": 0, "bar_4": 0, "bar_5": 0,
            "stat_1_name": "", "stat_2_name": "", "stat_3_name": "", "stat_4_name": "", "stat_5_name": "",
            "stat_1_val": 0, "stat_2_val": 0, "stat_3_val": 0, "stat_4_val": 0, "stat_5_val": 0,
            "attribute_0_name": "", "attribute_1_name": "", "attribute_2_name": "", "attribute_3_name": "", "attribute_4_name": "",
            "attribute_0_value": 0, "attribute_1_value": 0, "attribute_2_value": 0, "attribute_3_value": 0, "attribute_4_value": 0,
        }
    is_pit = _is_pitcher_card(card)
    if is_pit:
        stats = (
            ("STA", int(card.get("stamina", 70))),
            ("H/9", int(card.get("hits_per_bf", 70))),
            ("K/9", int(card.get("k_per_bf", 70))),
            ("BB/9", int(card.get("bb_per_bf", 70))),
            ("HR/9", int(card.get("hr_per_bf", 70))),
        )
    else:
        con = int(round((int(card.get("contact_left", 60)) + int(card.get("contact_right", 60))) / 2.0))
        pwr = int(round((int(card.get("power_left", 55)) + int(card.get("power_right", 55))) / 2.0))
        stats = (
            ("CON", con),
            ("PWR", pwr),
            ("SPD", int(card.get("speed", 60))),
            ("FLD", int(card.get("fielding_ability", 60))),
            ("ARM", int(card.get("arm_strength", 60))),
        )
    out = _card_ui_attrs(card)
    for idx, (label, val) in enumerate(stats, 1):
        out[f"stat_{idx}_name"] = label
        out[f"stat_{idx}_val"] = val
        out[f"bar_{idx}"] = val
        out[f"attribute_{idx - 1}_name"] = label
        out[f"attribute_{idx - 1}_value"] = val
    return out


# ---------------------------------------------------------------------------
# Offline Community Market
# ---------------------------------------------------------------------------

def _market_base_price(entry):
    tid = int(entry.get("type_id", 0))
    rarity = max(0, min(5, int(entry.get("rarity_id", 1))))
    if tid == 4:
        return int(entry.get("cost", 1000))
    if tid == 0:
        ovr = int(entry.get("ovr", 70))
        if ovr >= 93:
            return max(12000, 12000 + (ovr - 93) * 4500)
        if ovr >= 85:
            return max(2500, 2500 + (ovr - 85) * 900)
        if ovr >= 78:
            return max(400, 400 + (ovr - 78) * 200)
        if ovr >= 70:
            return max(100, 100 + (ovr - 70) * 30)
        return max(30, 30 + max(0, ovr - 55) * 5)
    return {0: 50, 1: 150, 2: 500, 3: 1800, 4: 5500, 5: 10000}.get(rarity, 250)


def _market_catalog(catalog_items=None, roster_players=None, main_filter="MLB_PLAYER"):
    flt = str(main_filter or "MLB_PLAYER").strip().upper()
    out = []
    if flt in ("", "ALL", "MLB_PLAYER", "PLAYERS", "PLAYER", "0"):
        pool = list(roster_players) if roster_players else starter_cards()
        for p in sorted(pool, key=lambda x: (-int(x.get("ovr", 0)), str(x.get("last_name", "")), int(x["id"]))):
            price = _market_base_price(p)
            buy_now = price
            sell_now = max(25, int(round(price * 0.85)))
            p_team_id = int(p.get("mlb_team_id", p.get("team_id", 0)))
            p_orig_team_id = int(p.get("original_team_id", p_team_id))
            out.append({
                "id": int(p["id"]),
                "item_id": int(p["id"]),
                "listing_id": int(p["id"]),
                "type_id": 0,
                "roster_id": int(p["id"]),
                "roster_player_id": int(p.get("roster_player_id", p["id"])),
                "actionshot_handle": str(p.get("actionshot_handle", "")),
                "actionshot_id": int(p.get("actionshot_id", p.get("roster_player_id", p["id"]))),
                "has_actionshot": _bool_str(bool(p.get("has_actionshot", bool(p.get("actionshot_handle"))))),
                "original_team_id": p_orig_team_id,
                "i_am_legend": _bool_str(bool(p.get("i_am_legend", False))),
                "legend": 1 if p.get("i_am_legend") else 0,
                "name": str(p.get("name", "")),
                "market_name": str(p.get("name", "")),
                "first_name": str(p.get("first_name", "")),
                "last_name": str(p.get("last_name", "")),
                "position": str(p.get("position", "1B")),
                "display_position": str(p.get("display_position", p.get("role") or p.get("position", "1B"))),
                "ovr": int(p.get("ovr", 70)),
                "rank": int(p.get("rank", p.get("ovr", 70))),
                "rarity_id": max(0, min(5, int(p.get("rarity_id", 1)))),
                "team_id": p_team_id,
                "mlb_team_id": p_team_id,
                "mlb_team_color": p_team_id if 0 <= p_team_id < 30 else (p_orig_team_id if 0 <= p_orig_team_id < 30 else 30),
                "best_buy_price": sell_now,
                "best_sell_price": buy_now,
                "buy_now": buy_now,
                "sell_now": sell_now,
                "is_pitcher": int(p.get("is_pitcher", 0)),
                "bat_hand": str(p.get("bats", "R"))[:1],
                "throw_hand": str(p.get("throws", "R"))[:1],
                **{k: p[k] for k in _DD_BASE_ATTR_KEYS if k in p},
                **_pack_item_reveal_attrs(p),
                "source": p,
            })
    elif flt in ("EQUIPMENT", "EQUIP", "2"):
        for it in (catalog_items or []):
            if int(it.get("type_id", 0)) != 2:
                continue
            price = _market_base_price(it)
            out.append({**it, "market_name": str(it.get("name", "")), "listing_id": int(it["id"]), "best_buy_price": max(25, int(price * 0.85)), "best_sell_price": price, "buy_now": price, "sell_now": max(25, int(price * 0.85)), "source": it})
    elif flt in ("SPONSORSHIP", "SPONSORSHIPS", "PARTNERSHIP", "3"):
        for it in (catalog_items or []):
            if int(it.get("type_id", 0)) != 3:
                continue
            price = _market_base_price(it)
            out.append({**it, "market_name": str(it.get("name", "")), "listing_id": int(it["id"]), "best_buy_price": max(25, int(price * 0.85)), "best_sell_price": price, "buy_now": price, "sell_now": max(25, int(price * 0.85)), "source": it})
    elif flt in ("STADIUM", "STADIUMS", "1"):
        for it in (catalog_items or []):
            if int(it.get("type_id", 0)) != 1:
                continue
            price = _market_base_price(it)
            out.append({**it, "market_name": str(it.get("name", "")), "listing_id": int(it["id"]), "best_buy_price": max(25, int(price * 0.85)), "best_sell_price": price, "buy_now": price, "sell_now": max(25, int(price * 0.85)), "source": it})
    elif flt in ("PACK", "PACKS", "4"):
        for p in SHOP_PACKS:
            price = int(p["cost"])
            out.append({**p, "market_name": str(p.get("name", "")), "listing_id": int(p["id"]), "best_buy_price": int(price * 0.85), "best_sell_price": price, "buy_now": price, "sell_now": int(price * 0.85), "rarity_id": 1, "source": p})
    return out


def _find_market_entry(item_id, catalog_items=None, roster_players=None):
    try:
        iid = int(item_id)
    except (TypeError, ValueError):
        return None
    for cat in ("MLB_PLAYER", "EQUIPMENT", "SPONSORSHIP", "STADIUM", "PACK"):
        for row in _market_catalog(catalog_items, roster_players, cat):
            if int(row["id"]) == iid:
                return row
    return None


def _market_order_fill_delay(price, buy_now, sell_now, is_sell):
    price = max(1, int(price))
    buy_now = max(1, int(buy_now))
    sell_now = max(1, int(sell_now))
    if not is_sell:
        if price >= buy_now:
            return 10
        if price >= sell_now:
            return 30
        if price >= max(1, int(sell_now * 0.70)):
            return 90
        return 300
    if price <= sell_now:
        return 10
    if price <= buy_now:
        return 30
    if price <= max(1, int(round(buy_now * 1.30))):
        return 90
    return 300


def _order_created_epoch(order):
    raw_ep = order.get("created_epoch")
    if raw_ep is not None:
        try:
            return float(raw_ep)
        except (TypeError, ValueError):
            pass
    ts = str(order.get("timestamp") or "").strip()
    if ts:
        try:
            dt = datetime.datetime.fromisoformat(ts.replace("Z", "+00:00"))
            return dt.timestamp()
        except ValueError:
            pass
    return 0.0


def _settle_due_market_orders(profile, catalog_items=None, roster_players=None, now=None):
    orders = profile.data.get("market_orders") or []
    if not orders:
        return 0
    now_ts = time.time() if now is None else float(now)
    remaining = []
    settled_count = 0
    for order in orders:
        created_ep = _order_created_epoch(order)
        fill_after = float(order.get("fill_after_sec", 30))
        if (now_ts - created_ep) < fill_after:
            remaining.append(order)
            continue
        qty = max(1, int(order.get("quantity", 1)))
        is_sell = int(order.get("is_sell", 0)) == 1
        if is_sell:
            unit_payout = int(order.get("payout", max(1, int(round(int(order.get("price", 0)) * 0.90)))))
            profile.data.setdefault("wallet", {"stubs": DEFAULT_STUBS, "tickets": DEFAULT_TICKETS})
            profile.data["wallet"]["stubs"] = profile.stubs + unit_payout * qty
        else:
            entry = _find_market_entry(order.get("item_id", order.get("listing_id", 0)), catalog_items, roster_players)
            if entry is not None:
                for _ in range(qty):
                    _grant_market_item(profile, entry)
        ts_now = _now_iso()
        comp = {
            **order,
            "status": "completed",
            "is_instant": 0,
            "filled_at": ts_now,
            "timestamp": ts_now,
        }
        profile.data.setdefault("market_completed", []).append(comp)
        profile.data["market_has_new_completed"] = True
        settled_count += 1
    if settled_count:
        profile.data["market_orders"] = remaining
        profile.save()
    return settled_count


def marketplace_view_xml(profile, params, catalog_items=None, roster_players=None):
    _settle_due_market_orders(profile, catalog_items=catalog_items, roster_players=roster_players)
    params = params or {}
    rarity_map = {"COMMON": 0, "BRONZE": 1, "SILVER": 2, "GOLD": 3, "DIAMOND": 4, "LEGEND": 5}
    valid_main = {k for _, k in _MARKET_MAIN_FILTERS}
    raw_main = str(params.get("main_filter") or "").strip().upper()
    raw_dyn = str(params.get("dynamic_filter") or "").strip().upper()
    if raw_main in valid_main:
        catalog_filter = raw_main
        effective_dyn = raw_dyn
    else:
        # EBOOT (func_00246C2C) binds dynamic_filters options (e.g. GOLD, DIAMOND) to HTTP param main_filter.
        catalog_filter = "MLB_PLAYER"
        effective_dyn = raw_dyn or raw_main
    page = max(1, bounded_int(params.get("page", 1), 1, minimum=1))
    per_page = 20
    search = str(params.get("search_filter") or params.get("name") or "").strip().lower()

    entries = _market_catalog(catalog_items, roster_players, catalog_filter)
    raw_ref_id = params.get("item_ref_id")
    if raw_ref_id is not None and str(raw_ref_id).strip() != "":
        ref_id = bounded_int(raw_ref_id, 0)
        if ref_id > 0:
            entries = [
                e for e in entries
                if int(e.get("id", 0)) == ref_id or int(e.get("roster_player_id", 0)) == ref_id
            ]
    if effective_dyn and effective_dyn != "ALL":
        if effective_dyn in rarity_map:
            if effective_dyn == "LEGEND":
                entries = [
                    e for e in entries
                    if int(e.get("rarity_id", 0)) == 5 or bool(e.get("source", e).get("i_am_legend"))
                ]
            else:
                want_rarity = rarity_map[effective_dyn]
                entries = [e for e in entries if int(e.get("rarity_id", 0)) == want_rarity]
        elif effective_dyn in POSITION_CODE or effective_dyn in ("SP", "RP", "CP"):
            entries = [e for e in entries if _card_matches_pos_filter(e.get("source", e), effective_dyn)]
    if search:
        entries = [e for e in entries if search in str(e.get("name", "")).lower()]

    total_pages = max(1, (len(entries) + per_page - 1) // per_page)
    page = min(page, total_pages)
    slice_rows = entries[(page - 1) * per_page : page * per_page]

    squad_ids = _in_squad_ids(profile)
    items_xml = []
    for e in slice_rows:
        attrs = {k: v for k, v in e.items() if k != "source" and not isinstance(v, (list, dict))}
        attrs["in_squad"] = 1 if (int(e.get("type_id", 0)) == 0 and int(e["id"]) in squad_ids) else 0
        items_xml.append(elem("item", attrs))

    has_new = 1 if profile.data.get("market_has_new_completed") else 0
    dyn_opts = "ALL,LEGEND,DIAMOND,GOLD,SILVER,BRONZE,COMMON"
    mf_xml = "".join(elem("filter", {"name": label, "value": val}) for label, val in _MARKET_MAIN_FILTERS)
    return (
        elem("items", {"count": len(slice_rows), "total_pages": total_pages, "page": page, "has_newly_completed_orders": has_new}, "".join(items_xml))
        + elem("dynamic_filters", {"dynamic_filter": dyn_opts, "dynamic_filter_default": "ALL"})
        + elem("main_filter", children=mf_xml)
        + elem("search_filters", children=elem("search_filter", {"name": "Name"}))
    )


def marketplace_listing_xml(params, catalog_items=None, roster_players=None, profile=None):
    if profile is not None:
        _settle_due_market_orders(profile, catalog_items=catalog_items, roster_players=roster_players)
    lid = params.get("listing_id", params.get("id", params.get("item_id", 0)))
    entry = _find_market_entry(lid, catalog_items, roster_players)
    if entry is None:
        return elem("items_to_sell", {"count": 0}) + elem("items_to_buy", {"count": 0})
    buy_now = int(entry["buy_now"])
    sell_now = int(entry["sell_now"])
    sell_rows = (
        elem("item", {"id": entry["id"], "price": buy_now, "display_price": str(buy_now), "quantity": 1, "display_quantity": "1", "listing_id": entry["id"]})
        + elem("item", {"id": entry["id"], "price": int(round(buy_now * 1.05)), "display_price": str(int(round(buy_now * 1.05))), "quantity": 1, "display_quantity": "1", "listing_id": entry["id"]})
    )
    buy_rows = (
        elem("item", {"id": entry["id"], "price": sell_now, "display_price": str(sell_now), "quantity": 1, "display_quantity": "1", "listing_id": entry["id"]})
        + elem("item", {"id": entry["id"], "price": max(10, int(round(sell_now * 0.92))), "display_price": str(max(10, int(round(sell_now * 0.92)))), "quantity": 1, "display_quantity": "1", "listing_id": entry["id"]})
    )
    owned_qty = _owned_market_item_qty(profile, entry) if profile is not None else 0
    sellable_qty = _available_market_item_qty(profile, entry) if profile is not None else 0
    return (
        elem("items_to_sell", {"count": 2, "aaabaqj8d": f"BUY NOW: {buy_now:,}"}, sell_rows)
        + elem("items_to_buy", {"count": 2, "arbaa_ciy": f"SELL NOW: {sell_now:,}"}, buy_rows)
        + elem("marketplace", {"sales_tax": 10, "display_sales_tax": "10%", "owned": owned_qty, "sellable": sellable_qty})
    )


def _grant_market_item(profile, entry):
    tid = int(entry.get("type_id", 0))
    src = entry.get("source", entry)
    if tid == 0:
        card = _card_from_roster_player(src) if "roster_player_id" in src else copy.deepcopy(src)
        profile._add_card_to_inventory(card)
    elif tid == 4:
        packs = profile.data.setdefault("packs", [])
        existing = next((p for p in packs if int(p.get("id", 0)) == int(entry["id"])), None)
        if existing is not None:
            existing["quantity"] = int(existing.get("quantity", 0)) + 1
        else:
            packs.append({**copy.deepcopy(src), "quantity": 1, "type": 1})
    else:
        owned = profile.data.setdefault("items", {})
        key = str(entry["id"])
        if key in owned:
            owned[key]["quantity"] = int(owned[key].get("quantity", 1)) + 1
        else:
            stored = copy.deepcopy(src)
            stored["quantity"] = 1
            owned[key] = stored
        if tid == 1:
            sid = _safe_int_attr(src.get("stadium_id", entry.get("stadium_id", -1)), -1)
            if sid >= 0:
                stadiums = profile.data.setdefault("stadiums", [1, 2, 3])
                if sid not in stadiums:
                    stadiums.append(sid)


def _owned_market_item_qty(profile, entry):
    tid = int(entry.get("type_id", 0))
    key = str(entry["id"])
    if tid == 0:
        card = profile.data.get("inventory", {}).get(key)
        return max(0, int(card.get("quantity", 1))) if card else 0
    if tid == 4:
        for p in profile.data.get("packs", []):
            if int(p.get("id", 0)) == int(entry["id"]):
                return max(0, int(p.get("quantity", 0)))
        return 0
    it = profile.data.get("items", {}).get(key)
    return max(0, int(it.get("quantity", 1))) if it else 0


def _available_market_item_qty(profile, entry):
    tid = int(entry.get("type_id", 0))
    key = str(entry["id"])
    if tid == 0:
        card = profile.data.get("inventory", {}).get(key)
        if not card:
            return 0
        qty = int(card.get("quantity", 1))
        if int(entry["id"]) in _in_squad_ids(profile):
            return max(0, qty - 1)
        return max(0, qty)
    if tid == 4:
        for p in profile.data.get("packs", []):
            if int(p.get("id", 0)) == int(entry["id"]):
                return max(0, int(p.get("quantity", 0)))
        return 0
    it = profile.data.get("items", {}).get(key)
    if not it:
        return 0
    return max(0, int(it.get("quantity", 1)))


def _remove_market_item(profile, entry, quantity=1):
    qty_to_remove = max(1, int(quantity))
    if _available_market_item_qty(profile, entry) < qty_to_remove:
        return False
    tid = int(entry.get("type_id", 0))
    key = str(entry["id"])
    if tid == 0:
        inv = profile.data.get("inventory", {})
        card = inv.get(key)
        cur = int(card.get("quantity", 1))
        if cur > qty_to_remove:
            card["quantity"] = cur - qty_to_remove
        else:
            inv.pop(key, None)
        return True
    if tid == 4:
        for p in profile.data.get("packs", []):
            if int(p.get("id", 0)) == int(entry["id"]):
                p["quantity"] = max(0, int(p.get("quantity", 0)) - qty_to_remove)
                return True
        return False
    owned = profile.data.get("items", {})
    it = owned.get(key)
    cur = int(it.get("quantity", 1))
    if cur > qty_to_remove:
        it["quantity"] = cur - qty_to_remove
    else:
        owned.pop(key, None)
    return True


def marketplace_submit_order(profile, params, catalog_items=None, roster_players=None):
    lid = params.get("listing_id", params.get("item_id", params.get("id", 0)))
    entry = _find_market_entry(lid, catalog_items, roster_players)
    if entry is None:
        return elem("order", {"id": 0, "error": "Listing not found."})

    is_instant = str(params.get("is_instant", "false")).strip().lower() in ("1", "true", "yes")
    is_sell = str(params.get("is_sell", "false")).strip().lower() in ("1", "true", "yes")
    price = max(1, bounded_int(params.get("price", entry["sell_now"] if is_sell else entry["buy_now"]), int(entry["buy_now"]), minimum=1))
    qty = max(1, bounded_int(params.get("quantity", 1), 1, minimum=1))
    oid = int(profile.data.get("next_order_id", 1))
    profile.data["next_order_id"] = oid + 1

    if is_sell:
        if not _remove_market_item(profile, entry, qty):
            return elem("order", {"id": 0, "error": "You do not own an available copy of this item."})
        payout = max(1, int(round(price * 0.90)))
        if is_instant:
            profile.data.setdefault("wallet", {"stubs": DEFAULT_STUBS, "tickets": DEFAULT_TICKETS})
            profile.data["wallet"]["stubs"] = profile.stubs + payout * qty
            comp = {
                "id": oid, "listing_id": entry["id"], "item_id": entry["id"],
                "name": entry["name"], "price": price, "payout": payout,
                "is_sell": 1, "is_instant": 1, "quantity": qty,
                "type_id": entry["type_id"], "timestamp": _now_iso(), "status": "completed",
            }
            profile.data.setdefault("market_completed", []).append(comp)
            profile.data["market_has_new_completed"] = True
            profile.save()
            return elem("order", {**comp, "stubs": profile.stubs})
        active = {
            "id": oid, "listing_id": entry["id"], "item_id": entry["id"],
            "name": entry["name"], "price": price, "payout": payout,
            "is_sell": 1, "quantity": qty, "type_id": entry["type_id"],
            "timestamp": _now_iso(), "created_epoch": time.time(),
            "fill_after_sec": _market_order_fill_delay(price, int(entry["buy_now"]), int(entry["sell_now"]), True),
            "status": "active",
        }
        profile.data.setdefault("market_orders", []).append(active)
        profile.save()
        return elem("order", {**active, "stubs": profile.stubs})

    # Buy or Buy Now
    total_cost = price * qty
    if profile.stubs < total_cost:
        return elem("order", {"id": 0, "error": "Insufficient Stubs."})
    profile.data.setdefault("wallet", {"stubs": DEFAULT_STUBS, "tickets": DEFAULT_TICKETS})
    profile.data["wallet"]["stubs"] = profile.stubs - total_cost
    if is_instant:
        for _ in range(qty):
            _grant_market_item(profile, entry)
        comp = {
            "id": oid, "listing_id": entry["id"], "item_id": entry["id"],
            "name": entry["name"], "price": price, "payout": price,
            "is_sell": 0, "is_instant": 1, "quantity": qty,
            "type_id": entry["type_id"], "timestamp": _now_iso(), "status": "completed",
        }
        profile.data.setdefault("market_completed", []).append(comp)
        profile.data["market_has_new_completed"] = True
        profile.save()
        return elem("order", {**comp, "stubs": profile.stubs})

    active = {
        "id": oid, "listing_id": entry["id"], "item_id": entry["id"],
        "name": entry["name"], "price": price, "payout": price,
        "is_sell": 0, "quantity": qty, "type_id": entry["type_id"],
        "timestamp": _now_iso(), "created_epoch": time.time(),
        "fill_after_sec": _market_order_fill_delay(price, int(entry["buy_now"]), int(entry["sell_now"]), False),
        "status": "active",
    }
    profile.data.setdefault("market_orders", []).append(active)
    profile.save()
    return elem("order", {**active, "stubs": profile.stubs})


def marketplace_cancel_order(profile, params, catalog_items=None, roster_players=None):
    oid = bounded_int(params.get("id", params.get("order_id", 0)), 0)
    orders = profile.data.setdefault("market_orders", [])
    idx = next((i for i, o in enumerate(orders) if int(o.get("id", 0)) == oid), None)
    if idx is None:
        return elem("order", {"id": oid, "status": "not_found", "stubs": profile.stubs})
    order = orders.pop(idx)
    qty = max(1, int(order.get("quantity", 1)))
    if int(order.get("is_sell", 0)) == 0:
        profile.data.setdefault("wallet", {"stubs": DEFAULT_STUBS, "tickets": DEFAULT_TICKETS})
        profile.data["wallet"]["stubs"] = profile.stubs + int(order.get("price", 0)) * qty
    else:
        entry = _find_market_entry(order.get("item_id", 0), catalog_items, roster_players)
        if entry is not None:
            for _ in range(qty):
                _grant_market_item(profile, entry)
    profile.save()
    return elem("order", {"id": oid, "status": "cancelled", "stubs": profile.stubs})


def marketplace_my_orders_xml(profile, catalog_items=None, roster_players=None):
    _settle_due_market_orders(profile, catalog_items=catalog_items, roster_players=roster_players)
    orders = profile.data.get("market_orders", [])
    rows = "".join(
        elem("order", {**o, "display_date": str(o.get("timestamp", ""))[:10]})
        for o in orders
    )
    return elem("orders", {"count": len(orders), "total_pages": 1, "stubs": profile.stubs}, rows)


def marketplace_completed_orders_xml(profile, params, catalog_items=None, roster_players=None):
    _settle_due_market_orders(profile, catalog_items=catalog_items, roster_players=roster_players)
    page = max(1, bounded_int((params or {}).get("page", 1), 1, minimum=1))
    per_page = 20
    completed = list(reversed(profile.data.get("market_completed", [])))
    total_pages = max(1, (len(completed) + per_page - 1) // per_page)
    page = min(page, total_pages)
    slice_rows = completed[(page - 1) * per_page : page * per_page]
    if profile.data.get("market_has_new_completed"):
        profile.data["market_has_new_completed"] = False
        profile.save()
    rows = "".join(
        elem("order", {**o, "display_date": str(o.get("timestamp", ""))[:10]})
        for o in slice_rows
    )
    return elem("orders", {"count": len(slice_rows), "total_pages": total_pages, "page": page, "stubs": profile.stubs}, rows)


# ---------------------------------------------------------------------------
# Card Collections (30 MLB teams + Legend / top Diamond rewards)
# ---------------------------------------------------------------------------

def _team_collection_pool(team_id, roster_players=None):
    pool = [
        p for p in (roster_players or [])
        if int(p.get("mlb_team_id", p.get("team_id", -1))) == int(team_id)
    ]
    pool.sort(key=lambda x: (-int(x.get("ovr", 0)), str(x.get("last_name", "")), int(x["id"])))
    return pool


def _collection_required_count(total_cards):
    total_cards = max(0, int(total_cards))
    return min(total_cards, 5) if total_cards > 0 else 0


def _team_collection_reward(team_id, roster_players=None):
    legend_pid = MLB16_TEAM_LEGENDS.get(int(team_id))
    if legend_pid is not None and roster_players:
        for p in roster_players:
            rid = int(p.get("roster_player_id", p.get("id", -1)))
            pid = int(p.get("id", -1))
            if rid == legend_pid or pid == legend_pid:
                return p
    pool = _team_collection_pool(team_id, roster_players)
    if pool:
        return pool[0]
    return starter_cards()[0]


def _collection_team_names():
    return [row[1] for row in MLB_VSCPU_TEAMS]


def _team_id_from_filter(filter_team_name):
    raw = str(filter_team_name or "").strip().upper()
    if raw.isdigit():
        tid = int(raw)
        if 0 <= tid < 30:
            return tid
    for tid, abbr, *_ in MLB_VSCPU_TEAMS:
        if abbr.upper() == raw or MLB_TEAM_META[tid][1].upper() == raw:
            return tid
    return 0


def collections_calculate_xml(profile, roster_players=None):
    inv = profile.data.get("inventory", {})
    owned_ids = {int(c.get("roster_player_id", k)) for k, c in inv.items()}
    claimed_set = {int(x) for x in profile.data.get("collections_claimed", [])}
    rows = []
    eligible_count = 0
    total_owned = 0
    total_cards = 0
    for tid, abbr, *_ in MLB_VSCPU_TEAMS:
        pool = _team_collection_pool(tid, roster_players)
        t_total = len(pool)
        t_owned = sum(1 for p in pool if int(p.get("roster_player_id", p["id"])) in owned_ids)
        req = _collection_required_count(t_total)
        claimed = tid in claimed_set
        can_reward = (not claimed) and t_total > 0 and t_owned >= req
        if can_reward:
            eligible_count += 1
        total_owned += t_owned
        total_cards += t_total
        reward = _team_collection_reward(tid, roster_players)
        rows.append(elem("collection", {
            "team_id": tid,
            "abbr": abbr,
            "team_name": MLB_TEAM_META[tid][1],
            "owned": t_owned,
            "total": t_total,
            "required": req,
            "can_reward": "true" if can_reward else "false",
            "claimed": "true" if claimed else "false",
            "reward_id": int(reward.get("roster_player_id", reward.get("id", 0))),
            "reward_name": str(reward.get("name", "")),
        }))
    claimed_count = len(claimed_set)
    return elem("collections", {
        "count": 30,
        "claimed": claimed_count,
        "eligible": eligible_count,
        "reward": eligible_count,
        "total_owned": total_owned,
        "total_cards": total_cards,
        "bonus_pct": claimed_count * 5,
    }, "".join(rows))


def collections_view_xml(profile, params, roster_players=None):
    params = params or {}
    team_id = _team_id_from_filter(params.get("filter_team_name") or params.get("team_id") or "BAL")
    show_owned = str(params.get("show_owned", "0")).strip().lower() in ("1", "true", "yes")
    inv = profile.data.get("inventory", {})
    owned_ids = {int(c.get("roster_player_id", k)) for k, c in inv.items()}
    pool = _team_collection_pool(team_id, roster_players)
    total_cards = len(pool)
    owned_count = sum(1 for p in pool if int(p.get("roster_player_id", p["id"])) in owned_ids)
    req_count = _collection_required_count(total_cards)
    claimed = team_id in set(profile.data.get("collections_claimed", []))
    can_reward = (not claimed) and total_cards > 0 and owned_count >= req_count

    displayed = [p for p in pool if int(p.get("roster_player_id", p["id"])) in owned_ids] if show_owned else pool
    squad_ids = _in_squad_ids(profile)
    cards_xml = []
    for p in displayed:
        rid = int(p.get("roster_player_id", p["id"]))
        owned = rid in owned_ids
        cards_xml.append(_player_xml(p, "arena_card", {
            "ref_id": int(p["id"]),
            "roster_id": int(p["id"]),
            "roster_player_id": rid,
            "owned": "true" if owned else "false",
            "in_squad": 1 if int(p["id"]) in squad_ids else 0,
            "display_position": p.get("display_position", p.get("role") or p.get("position", "1B")),
            "rank": int(p.get("rank", p.get("ovr", 75))),
            **_card_ui_attrs(p),
        }))

    reward = _team_collection_reward(team_id, roster_players)
    reward_xml = _player_xml(reward, "reward_card", {
        "ref_id": int(reward["id"]),
        "roster_player_id": int(reward.get("roster_player_id", reward["id"])),
        "display_position": reward.get("display_position", reward.get("role") or reward.get("position", "1B")),
        "rank": int(reward.get("rank", reward.get("ovr", 90))),
        **_card_ui_attrs(reward),
    })
    team_names = _collection_team_names()
    return (
        elem("arena_cards", {"count": len(displayed), "owned": owned_count, "total": total_cards}, "".join(cards_xml))
        + elem("side_data", {
            "team_id": team_id,
            "team_name": MLB_TEAM_META[team_id][1],
            "owned": owned_count,
            "total": total_cards,
            "required": req_count,
            "progress": owned_count,
            "progress_cur": owned_count,
            "progress_total": total_cards,
            "progress_text": f"{owned_count}/{total_cards}",
            "collection_progress_display": f"{owned_count}/{total_cards}",
            "has_reward": "true",
            "can_reward": "true" if can_reward else "false",
            "claimed": "true" if claimed else "false",
            "reward_stubs": 500,
        })
        + reward_xml
        + elem("dynamic_filters", {
            "dynamic_team_filter": ",".join(team_names),
            "dynamic_team_filter_default": team_names[team_id],
        })
    )


def collections_reward_me(profile, params, roster_players=None):
    team_id = _team_id_from_filter((params or {}).get("filter_team_name") or (params or {}).get("team_id") or "BAL")
    claimed = profile.data.setdefault("collections_claimed", [])
    inv = profile.data.get("inventory", {})
    owned_ids = {int(c.get("roster_player_id", k)) for k, c in inv.items()}
    pool = _team_collection_pool(team_id, roster_players)
    total_cards = len(pool)
    owned_count = sum(1 for p in pool if int(p.get("roster_player_id", p["id"])) in owned_ids)
    req_count = _collection_required_count(total_cards)
    if team_id in claimed or total_cards == 0 or owned_count < req_count:
        return elem("collections", {
            "count": 0,
            "reward": 0,
            "claimed": "true" if team_id in claimed else "false",
            "can_reward": "false",
            "owned": owned_count,
            "required": req_count,
            "stubs": profile.stubs,
        })
    reward = _team_collection_reward(team_id, roster_players)
    card = _card_from_roster_player(reward) if "roster_player_id" in reward else copy.deepcopy(reward)
    profile._add_card_to_inventory(card)
    claimed.append(team_id)
    profile.data.setdefault("wallet", {"stubs": DEFAULT_STUBS, "tickets": DEFAULT_TICKETS})
    profile.data["wallet"]["stubs"] = profile.stubs + 500
    profile.save()
    return elem("collections", {
        "count": 1,
        "reward": 1,
        "reward_stubs": 500,
        "bonus_pct": len(claimed) * 5,
        "stubs": profile.stubs,
    }, _player_xml(card, "reward_card", _card_ui_attrs(card)))


# ---------------------------------------------------------------------------
# Stadiums (66 real stadiums from item_data.xml)
# ---------------------------------------------------------------------------

_FALLBACK_STADIUMS = (
    {"id": 10085, "item_id": 10085, "type_id": 1, "stadium_id": 0, "stadium_type_id": 0, "rarity_id": 2, "name": "Oriole Park", "built": "1992", "capacity": 48876, "elevation": 20, "grass_id": 1, "texture_name": "stadium_test"},
    {"id": 10086, "item_id": 10086, "type_id": 1, "stadium_id": 1, "stadium_type_id": 0, "rarity_id": 2, "name": "Fenway Park", "built": "1912", "capacity": 37402, "elevation": 21, "grass_id": 1, "texture_name": "stadium_test"},
    {"id": 10087, "item_id": 10087, "type_id": 1, "stadium_id": 2, "stadium_type_id": 0, "rarity_id": 2, "name": "Yankee Stadium", "built": "2009", "capacity": 52325, "elevation": 55, "grass_id": 1, "texture_name": "stadium_test"},
    {"id": 10088, "item_id": 10088, "type_id": 1, "stadium_id": 3, "stadium_type_id": 0, "rarity_id": 2, "name": "Tropicana Field", "built": "1990", "capacity": 36973, "elevation": 15, "grass_id": 0, "texture_name": "stadium_test"},
)


def _clean_stadium_name(name):
    return str(name or "").replace("^e^", "").strip()


def _stadium_price(rarity_id, stadium_type_id):
    stype = int(stadium_type_id)
    rar = int(rarity_id)
    if stype == 4 or rar >= 3:
        return 1500
    if stype == 0 or rar == 2:
        return 500
    return 150


def _stadium_catalog(catalog_items=None):
    rows = []
    for it in (catalog_items or []):
        if int(it.get("type_id", -1)) != 1:
            continue
        sid = _safe_int_attr(it.get("stadium_id", -1), -1)
        if sid < 0:
            continue
        rows.append(it)
    if not rows:
        return [dict(s) for s in _FALLBACK_STADIUMS]
    rows.sort(key=lambda it: (
        _safe_int_attr(it.get("stadium_type_id", 99), 99),
        _safe_int_attr(it.get("stadium_id", 0), 0),
        int(it.get("id", 0)),
    ))
    return rows


def _unlocked_stadium_ids(profile, catalog_items=None):
    unlocked = {int(x) for x in profile.data.get("stadiums", [1, 2, 3])}
    cat_by_item_id = {int(it["id"]): it for it in _stadium_catalog(catalog_items)}
    for iid_str, it in (profile.data.get("items", {}) or {}).items():
        if int(it.get("type_id", -1)) != 1 or int(it.get("quantity", 1)) <= 0:
            continue
        sid = _safe_int_attr(it.get("stadium_id", -1), -1)
        if sid < 0 and str(iid_str).isdigit():
            cat = cat_by_item_id.get(int(iid_str))
            if cat is not None:
                sid = _safe_int_attr(cat.get("stadium_id", -1), -1)
        if sid >= 0:
            unlocked.add(sid)
    return sorted(unlocked)


def unlocked_stadiums_xml(profile, catalog_items=None):
    cat_by_sid = {int(it["stadium_id"]): it for it in _stadium_catalog(catalog_items)}
    s_ids = _unlocked_stadium_ids(profile, catalog_items=catalog_items)
    rows = []
    for sid in s_ids:
        meta = cat_by_sid.get(sid)
        name = _clean_stadium_name(meta.get("name", f"Stadium {sid}")) if meta else f"Stadium {sid}"
        rows.append(elem("stadium", {"id": sid, "stadium_id": sid, "unlocked": 1, "name": name}))
    return elem("stadiums", {"count": len(s_ids)}, "".join(rows))


def view_stadiums_xml(profile, params=None, catalog_items=None):
    catalog = _stadium_catalog(catalog_items)
    unlocked = set(_unlocked_stadium_ids(profile, catalog_items=catalog_items))
    per_page = 10
    total_pages = max(1, (len(catalog) + per_page - 1) // per_page)
    all_rows = []
    page_nodes = []
    for page_idx in range(total_pages):
        chunk = catalog[page_idx * per_page : (page_idx + 1) * per_page]
        chunk_xml = []
        for it in chunk:
            sid = int(it["stadium_id"])
            rar = _safe_int_attr(it.get("rarity_id", 2), 2)
            stype = _safe_int_attr(it.get("stadium_type_id", 0), 0)
            price = _stadium_price(rar, stype)
            row_xml = elem("stadium", {
                "id": sid,
                "item_id": int(it["id"]),
                "stadium_id": sid,
                "name": _clean_stadium_name(it.get("name", f"Stadium {sid}")),
                "price": price,
                "cost": price,
                "unlocked": 1 if sid in unlocked else 0,
                "rarity_id": rar,
                "stadium_type_id": stype,
                "built": str(it.get("built", "")),
                "capacity": _safe_int_attr(it.get("capacity", 0), 0),
                "elevation": _safe_int_attr(it.get("elevation", 0), 0),
                "grass_id": _safe_int_attr(it.get("grass_id", 1), 1),
                "texture_name": _resolve_item_texture_name(it.get("texture_name", "stadium_itemcard"), "stadium_itemcard"),
            })
            all_rows.append(row_xml)
            chunk_xml.append(row_xml)
        page_nodes.append(elem("page", {"name": str(page_idx + 1), "count": len(chunk_xml)}, "".join(chunk_xml)))
    return (
        elem("view_stadiums", {"count": len(catalog), "total_pages": total_pages}, "".join(page_nodes))
        + elem("stadiums", {"count": len(catalog)}, "".join(all_rows))
    )


def buy_stadium_xml(profile, params=None, catalog_items=None):
    params = params or {}
    raw_id = bounded_int(params.get("stadium_id", params.get("id", -1)), -1)
    catalog = _stadium_catalog(catalog_items)
    entry = next(
        (it for it in catalog if int(it["stadium_id"]) == raw_id or int(it["id"]) == raw_id),
        None,
    )
    if entry is not None:
        sid = int(entry["stadium_id"])
        item_id = int(entry["id"])
        rar = _safe_int_attr(entry.get("rarity_id", 2), 2)
        stype = _safe_int_attr(entry.get("stadium_type_id", 0), 0)
        price = _stadium_price(rar, stype)
        unlocked = set(_unlocked_stadium_ids(profile, catalog_items=catalog_items))
        if sid in unlocked:
            return elem("stadium", {
                "id": sid, "item_id": item_id, "stadium_id": sid,
                "unlocked": 1, "price": 0, "stubs": profile.stubs,
            })
        if profile.stubs < price:
            return elem("stadium", {
                "id": sid, "item_id": item_id, "stadium_id": sid,
                "unlocked": 0, "error": "Insufficient Stubs.",
                "price": price, "stubs": profile.stubs,
            })
        profile.data.setdefault("wallet", {"stubs": DEFAULT_STUBS, "tickets": DEFAULT_TICKETS})
        profile.data["wallet"]["stubs"] = profile.stubs - price
        stadiums = profile.data.setdefault("stadiums", [1, 2, 3])
        if sid not in stadiums:
            stadiums.append(sid)
        owned_items = profile.data.setdefault("items", {})
        key = str(item_id)
        if key in owned_items:
            owned_items[key]["quantity"] = int(owned_items[key].get("quantity", 1)) + 1
        else:
            stored = copy.deepcopy(entry)
            stored["quantity"] = 1
            owned_items[key] = stored
        profile.save()
        return elem("stadium", {
            "id": sid, "item_id": item_id, "stadium_id": sid,
            "unlocked": 1, "price": price, "stubs": profile.stubs,
        })
    if raw_id >= 0:
        stadiums = profile.data.setdefault("stadiums", [1, 2, 3])
        if raw_id not in stadiums:
            stadiums.append(raw_id)
            profile.save()
    return elem("stadium", {"id": raw_id, "stadium_id": raw_id, "unlocked": 1, "stubs": profile.stubs})


# ---------------------------------------------------------------------------
# Standings (arena_team_stats.view)
# ---------------------------------------------------------------------------

def standings_xml(profile, params=None, roster_players=None):
    params = params or {}
    req_tier = str(params.get("tier") or "ALL").strip().upper()
    sort_col = str(params.get("sort_column") or "rating").strip().lower()
    sort_order = str(params.get("sort_order") or "desc").strip().lower()
    page = max(1, bounded_int(params.get("page", 1), 1, minimum=1))
    per_page = 10

    team = profile.data.get("team", default_team())
    rating = int(profile.data.get("rating", 1500))
    # Original MLB 16 DD rules: competitive Standings track only ranked Head-to-Head W/L,
    # not Play vs CPU or Extra Innings. HR/SB come from real accumulated team_stats.
    wins = int(profile.data.get("ranked_wins", 0))
    losses = int(profile.data.get("ranked_losses", 0))
    ts = profile.data.get("team_stats", {}) or {}
    my_hr = int(ts.get("b_hr", 0))
    my_sb = int(ts.get("b_sb", 0))
    p_stats = _profile_team_stats_attrs(profile)
    sq_stats = compute_squad_stats(profile)
    entries = [{
        "team_id": profile.player_id,
        "player_id": profile.player_id,
        "username": profile.username,
        "name": team.get("name", "Local Legends"),
        "location": team.get("location", "Local"),
        "tier": _TIER_ABBREV_MAP.get(_rating_to_tier(rating), "ST"),
        "rating": rating,
        "wins": wins,
        "losses": losses,
        "avg": p_stats["team_avg"],
        "era": p_stats["team_era"],
        "hr": my_hr,
        "sb": my_sb,
        "hue": int(team.get("primary_hue", 149)),
        "sat": int(team.get("primary_saturation", 204)),
        "bright": int(team.get("primary_brightness", 166)),
        "topstatv1": int(sq_stats.get("con", 65)),
        "topstatv2": int(sq_stats.get("pwr", 60)),
        "topstatv3": int(sq_stats.get("spd", 60)),
        "topstatv4": int(sq_stats.get("def", 65)),
        "topstatv5": int(sq_stats.get("pit", 70)),
        "topstatv6": int(sq_stats.get("ovr", 70)),
        "topstatv7": rating,
        "topstatv8": wins,
        "topstatv9": losses,
        "topstatv10": p_stats["team_avg"],
        "topstatv11": p_stats["team_era"],
    }]
    for xi in XI_CPU_TEAMS:
        xh, xs, xb = _hsv_to_ps3(xi["primary_hue"], xi["primary_saturation"], xi["primary_brightness"])
        xr = _compute_xi_team_ratings(xi, roster_players)
        entries.append({
            "team_id": xi["team_id"],
            "player_id": xi["player_id"],
            "username": xi["team_user"],
            "name": xi["team_name"],
            "location": xi["team_location"],
            "tier": _TIER_ABBREV_MAP.get(xi["team_tier"], "ST"),
            "rating": int(xi["team_rating"]),
            "wins": int(xi["wins"]),
            "losses": int(xi["losses"]),
            "avg": xi["team_avg"],
            "era": xi["team_era"],
            "hue": xh,
            "sat": xs,
            "bright": xb,
            "topstatv1": int(xr.get("con_val", 70)),
            "topstatv2": int(xr.get("pwr_val", 70)),
            "topstatv3": int(xr.get("spd_val", 65)),
            "topstatv4": int(xr.get("def_val", 70)),
            "topstatv5": int(xr.get("pit_val", 70)),
            "topstatv6": int(xr.get("ovr_val", 70)),
            "topstatv7": int(xi["team_rating"]),
            "topstatv8": int(xi["wins"]),
            "topstatv9": int(xi["losses"]),
            "topstatv10": xi["team_avg"],
            "topstatv11": xi["team_era"],
        })

    # Compute overall rank before tier filtering for my_stats
    for e in entries:
        e.setdefault("con", e["topstatv1"])
        e.setdefault("pwr", e["topstatv2"])
        e.setdefault("spd", e["topstatv3"])
        e.setdefault("def", e["topstatv4"])
        e.setdefault("pit", e["topstatv5"])
        e.setdefault("ovr", e["topstatv6"])
        e.setdefault("hr", int(e["wins"]) * 2)
        e.setdefault("sb", int(e["wins"]))
    all_sorted = sorted(entries, key=lambda e: e["rating"], reverse=True)
    my_rank = next((i for i, e in enumerate(all_sorted, 1) if e["player_id"] == profile.player_id), 1)
    for e in entries:
        e["topstatv12"] = my_rank if e["player_id"] == profile.player_id else 1

    if req_tier and req_tier not in ("ALL", "LIFETIME"):
        filtered = [e for e in entries if e["tier"] == req_tier]
        if filtered:
            entries = filtered

    key_map = {
        "rating": lambda e: e["rating"],
        "name": lambda e: str(e["name"]).lower(),
        "wins": lambda e: e["wins"],
        "losses": lambda e: e["losses"],
        "avg": lambda e: float(e["avg"]) if str(e["avg"]).replace(".", "").isdigit() else 0.0,
        "era": lambda e: float(e["era"]) if str(e["era"]).replace(".", "").isdigit() else 9.99,
        "hr": lambda e: e["hr"],
        "sb": lambda e: e["sb"],
    }
    reverse = (sort_order != "asc")
    entries.sort(key=key_map.get(sort_col, key_map["rating"]), reverse=reverse)
    for idx, e in enumerate(entries, 1):
        e["rank"] = idx
        e["topstatv12"] = idx

    total_pages = max(1, (len(entries) + per_page - 1) // per_page)
    page = min(page, total_pages)
    slice_rows = entries[(page - 1) * per_page : page * per_page]

    cols = (
        ("name", "TEAM", "false"),
        ("wins", "W", "true"),
        ("losses", "L", "true"),
        ("avg", "AVG", "true"),
        ("era", "ERA", "true"),
        ("hr", "HR", "true"),
        ("sb", "SB", "true"),
    )
    cols_xml = "".join(
        elem("column", {"name": cname, "display_name": label, "label": label, "sortable": sortable})
        for cname, label, sortable in cols
    )
    top_headers = {
        "topstatd1": "CON",
        "topstatd2": "PWR",
        "topstatd3": "SPD",
        "topstatd4": "DEF",
        "topstatd5": "PIT",
        "topstatd6": "OVR",
        "topstatd7": "RATING",
        "topstatd8": "WINS",
        "topstatd9": "LOSSES",
        "topstatd10": "AVG",
        "topstatd11": "ERA",
        "topstatd12": "RANK",
        "topstatv1": "con",
        "topstatv2": "pwr",
        "topstatv3": "spd",
        "topstatv4": "def",
        "topstatv5": "pit",
        "topstatv6": "ovr",
        "topstatv7": "rating",
        "topstatv8": "wins",
        "topstatv9": "losses",
        "topstatv10": "avg",
        "topstatv11": "era",
        "topstatv12": "rank",
    }
    my_stats_xml = elem("my_stats", {
        "rank": my_rank,
        "team_name": team.get("name", "Local Legends"),
        "name": team.get("name", "Local Legends"),
        "location": team.get("location", "Local"),
        "username": profile.username,
        "rating": rating,
        "wins": wins,
        "losses": losses,
        "avg": p_stats["team_avg"],
        "era": p_stats["team_era"],
        "hr": my_hr,
        "sb": my_sb,
    })
    players_xml = "".join(elem("player", e) for e in slice_rows)
    return (
        elem("leaderboard", {"page": page, "total_pages": total_pages, "tier": req_tier, "count": len(slice_rows), **top_headers}, players_xml)
        + elem("leaderboard_columns", {"count": len(cols)}, cols_xml)
        + my_stats_xml
    )


# ---------------------------------------------------------------------------
# Achievements & Patches
# ---------------------------------------------------------------------------

def _evaluate_achievements(profile):
    """Build 16 Diamond Dynasty achievements mapped 1-to-1 to the 16 FRONTEND.TX3 badge textures."""
    wins = int(profile.data.get("wins", 0))
    games = len(profile.data.get("games", []))
    rating = int(profile.data.get("rating", 1500))
    ts = profile.data.get("team_stats", {}) or {}
    b_hits = int(ts.get("b_hits", 0))
    b_runs = int(ts.get("b_runs", 0))
    b_hr = int(ts.get("b_hr", 0))
    b_sb = int(ts.get("b_sb", 0))
    p_k = int(ts.get("p_k", 0))
    p_ip = int(ts.get("p_innings_pitched", 0))

    return (
        ("Season & Division", (
            ("spring_training", "Spring Training", "Play 1 Diamond Dynasty game", min(games, 1), 1, 100, "achievement_st"),
            ("regular_season", "Regular Season", "Play 5 Diamond Dynasty games", min(games, 5), 5, 200, "achievement_ss"),
            ("first_victory", "First Victory", "Win 1 Diamond Dynasty game", min(wins, 1), 1, 250, "achievement_win"),
            ("division_pennant", "Division Pennant", "Win 10 Diamond Dynasty games", min(wins, 10), 10, 500, "achievement_divisionpennant"),
            ("champions", "Champions", "Win 25 Diamond Dynasty games", min(wins, 25), 25, 1000, "achievement_champions"),
            ("division_series", "Division Series", "Reach a 1550 Diamond Dynasty rating", min(max(rating, 0), 1550), 1550, 350, "achievement_ds"),
            ("championship_series", "Championship Series", "Reach a 1650 Diamond Dynasty rating", min(max(rating, 0), 1650), 1650, 600, "achievement_cs"),
            ("world_series", "World Series", "Reach an 1800 Diamond Dynasty rating", min(max(rating, 0), 1800), 1800, 1200, "achievement_ws"),
        )),
        ("Batting", (
            ("batting_title", "Batting Title", "Record 25 team hits", min(b_hits, 25), 25, 250, "achievement_battingtitle"),
            ("hr_title", "Home Run Title", "Hit 5 team home runs", min(b_hr, 5), 5, 300, "achievement_hrtitle"),
            ("rbi_title", "RBI Title", "Score 20 team runs", min(b_runs, 20), 20, 250, "achievement_rbititle"),
            ("stolen_base_title", "Stolen Base Title", "Steal 5 bases", min(b_sb, 5), 5, 250, "achievement_stolenbasetitle"),
            ("hank_aaron", "Hank Aaron Award", "Hit 15 team home runs", min(b_hr, 15), 15, 600, "achievement_hankaaronaward"),
            ("triple_crown", "Triple Crown", "Record 50 team hits", min(b_hits, 50), 50, 750, "achievement_triplecrown"),
        )),
        ("Pitching", (
            ("strikeout_king", "Strikeout King", "Record 25 team strikeouts", min(p_k, 25), 25, 400, "achievement_strikeoutking"),
            ("delivery_man", "Delivery Man", "Pitch 27 team innings", min(p_ip, 27), 27, 400, "achievement_deliveryman"),
        )),
    )


def _claim_completed_achievements(profile, categories):
    """Automatically credit Stubs for newly completed achievements (idempotent)."""
    claimed = profile.data.setdefault("achievements_claimed", [])
    claimed_set = set(claimed)
    newly_claimed = []
    for _cat_name, items in categories:
        for key, _name, _desc, prog, goal, reward, _logo in items:
            if prog >= goal and key not in claimed_set:
                profile.data.setdefault("wallet", {"stubs": DEFAULT_STUBS, "tickets": DEFAULT_TICKETS})
                profile.data["wallet"]["stubs"] = int(profile.data["wallet"].get("stubs", 0)) + int(reward)
                claimed.append(key)
                claimed_set.add(key)
                newly_claimed.append((key, int(reward)))
    if newly_claimed:
        profile.save()
    return newly_claimed


def achievements_xml(profile):
    categories = _evaluate_achievements(profile)
    _claim_completed_achievements(profile, categories)
    claimed_set = set(profile.data.get("achievements_claimed", []))

    cat_nodes = []
    ach_id = 1
    total_count = 0
    for cat_name, items in categories:
        rows = []
        for key, name, desc, prog, goal, reward, logo_tex in items:
            completed = prog >= goal
            is_claimed = key in claimed_set
            rows.append(elem("achievement", {
                "id": ach_id,
                "name": name,
                "description": desc,
                "desc": desc,
                "details1": f"Progress: {prog} / {goal}",
                "details2": f"Claimed (+{reward} Stubs)" if is_claimed else "In Progress",
                "details3": cat_name,
                "progress": prog,
                "goal": goal,
                "completed": "true" if completed else "false",
                "claimed": "true" if is_claimed else "false",
                "logo": logo_tex,
                "reward": reward,
                "reward_type": "STUBS",
                "reward_value": reward,
            }))
            ach_id += 1
            total_count += 1
        cat_nodes.append(elem("achievement_catagory", {"name": cat_name, "count": len(items)}, "".join(rows)))
    return elem("arena_achievements", {"count": total_count, "categories": len(categories)}, "".join(cat_nodes))


def patches_xml(profile):
    wins = int(profile.data.get("wins", 0))
    games = len(profile.data.get("games", []))
    rows = (
        elem("patch", {"id": 1, "name": "Games Played", "value": games})
        + elem("patch", {"id": 2, "name": "Wins", "value": wins})
    )
    return elem("patches", {"count": 2}, rows)


# ---------------------------------------------------------------------------
# Game Log & Box Score (game_log.create / game_log.view)
# Exact XML schema verified from BCUS01089 func_001C9E30 / func_001CAF60.
# ---------------------------------------------------------------------------

def _parse_lenient_json_objects(raw_text):
    """Parse single JSON object, JSON array, or concatenated {...}{...} payloads."""
    if not raw_text:
        return []
    text = str(raw_text).strip()
    if not text:
        return []
    # MLB 16's C sprintf builder can leave trailing commas or leading-dot floats.
    text = re.sub(r",\s*([\]}])", r"\1", text)
    text = re.sub(r":\s*\.(\d+)", r":0.\1", text)
    decoder = json.JSONDecoder()
    items = []
    idx = 0
    n = len(text)
    while idx < n:
        while idx < n and text[idx] in " \t\r\n,":
            idx += 1
        if idx >= n:
            break
        try:
            obj, end_idx = decoder.raw_decode(text, idx)
        except json.JSONDecodeError:
            # Try skipping stray bracket or character up to next object/array start.
            next_brace = text.find("{", idx + 1)
            next_brack = text.find("[", idx + 1)
            candidates = [c for c in (next_brace, next_brack) if c >= 0]
            if not candidates:
                break
            idx = min(candidates)
            continue
        if isinstance(obj, list):
            items.extend(obj)
        else:
            items.append(obj)
        idx = end_idx
    return items


def _extract_param_or_file_text(params, files, key, limit=65536):
    if key in params and params[key] is not None:
        return xml_text(params[key], limit)
    if files and key in files:
        raw = files[key].get("data", b"")
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", errors="replace")
        return xml_text(raw, limit)
    return ""


def _save_game_log(profile, params, files=None):
    params = params or {}
    files = files or {}
    games = profile.data.get("games", [])
    gid = bounded_int(params.get("game_id", params.get("id", 0)), 0)
    match = next((g for g in games if g.get("id") == gid), None) if gid else (games[-1] if games else None)
    if not gid and match is not None:
        gid = int(match.get("id", 0))
    if not gid:
        gid = int(profile.data.get("next_game_id", 100001)) - 1
    if gid <= 0:
        gid = 1

    log_data = _extract_param_or_file_text(params, files, "log_data", limit=65536)
    boxscore_raw = _extract_param_or_file_text(params, files, "boxscore", limit=262144)
    stadium_id = params.get("stadium_id")

    entry = {
        "game_id": gid,
        "log_data": log_data,
        "boxscore_raw": boxscore_raw,
        "timestamp": _now_iso(),
    }
    if stadium_id not in (None, ""):
        entry["stadium_id"] = bounded_int(stadium_id, 0)

    logs = profile.data.setdefault("game_logs", {})
    existing_gl = logs.get(str(gid))
    if isinstance(existing_gl, dict) and existing_gl.get("arena_player_stats") and not entry.get("arena_player_stats"):
        entry["arena_player_stats"] = existing_gl["arena_player_stats"]
    logs[str(gid)] = entry
    if match is not None:
        if log_data:
            match["has_game_log"] = True
        if boxscore_raw:
            match["has_boxscore"] = True
            parsed_box = _parse_saved_boxscore(profile, match)
            _apply_boxscore_player_stats(profile, match, parsed_box)
    profile.save()
    return gid


def _distribute_innings(total, num_innings, active_innings):
    arr = [0] * num_innings
    total = max(0, int(total or 0))
    span = max(1, min(active_innings, num_innings))
    for i in range(total):
        arr[i % span] += 1
    return arr


def _safe_float(val, default=0.0):
    try:
        return float(str(val).strip())
    except (TypeError, ValueError):
        return default


def _fmt_avg_float(val, h=0, ab=0):
    if val not in (None, ""):
        return f"{_safe_float(val):.3f}"
    return f"{(h / ab):.3f}" if ab > 0 else ".000"


def _fmt_era_float(val, er=0, ip=0.0):
    if val not in (None, ""):
        return f"{_safe_float(val):.2f}"
    outs = int(round(ip)) * 3 + int(round((ip - int(ip)) * 10))
    if outs <= 0:
        return "0.00"
    return f"{(er * 27.0 / outs):.2f}"


def _fmt_ip_float(val):
    if val in (None, ""):
        return "0.0"
    return f"{_safe_float(val):.1f}"


def _serialize_boxscore_team_xml(
    team_dict,
    fallback_name,
    fallback_id,
    fallback_r_list,
    fallback_h_list,
    fallback_e_list,
    fallback_pitchers=None,
):
    td = team_dict if isinstance(team_dict, dict) else {}
    t_name = str(td.get("team_name") or fallback_name or "Team")
    t_id = bounded_int(td.get("team_id", fallback_id), fallback_id)

    # Linescore attributes (box_r / box_h / box_e are comma-separated per-inning lists).
    ls = td.get("linescore") if isinstance(td.get("linescore"), dict) else {}
    box_r = td.get("box_r") or ls.get("box_r")
    box_h = td.get("box_h") or ls.get("box_h")
    box_e = td.get("box_e") or ls.get("box_e")
    if isinstance(box_r, list):
        box_r = ",".join(str(bounded_int(x, 0, minimum=0)) for x in box_r)
    if isinstance(box_h, list):
        box_h = ",".join(str(bounded_int(x, 0, minimum=0)) for x in box_h)
    if isinstance(box_e, list):
        box_e = ",".join(str(bounded_int(x, 0, minimum=0)) for x in box_e)
    box_r_str = str(box_r) if box_r not in (None, "") else ",".join(str(x) for x in fallback_r_list)
    box_h_str = str(box_h) if box_h not in (None, "") else ",".join(str(x) for x in fallback_h_list)
    box_e_str = str(box_e) if box_e not in (None, "") else ",".join(str(x) for x in fallback_e_list)
    linescore_xml = elem("linescore", {"box_r": box_r_str, "box_h": box_h_str, "box_e": box_e_str})

    # Batting stats & totals.
    raw_bat = td.get("batting_stats") if isinstance(td.get("batting_stats"), list) else []
    bat_nodes = []
    tot_ab = tot_r = tot_h = tot_rbi = tot_bb = tot_so = 0
    for idx, b in enumerate(raw_bat):
        if not isinstance(b, dict):
            continue
        ab = bounded_int(b.get("ab", 0), 0, minimum=0)
        r = bounded_int(b.get("r", 0), 0, minimum=0)
        h = bounded_int(b.get("h", 0), 0, minimum=0)
        rbi = bounded_int(b.get("rbi", 0), 0, minimum=0)
        bb = bounded_int(b.get("bb", 0), 0, minimum=0)
        so = bounded_int(b.get("so", 0), 0, minimum=0)
        tot_ab += ab
        tot_r += r
        tot_h += h
        tot_rbi += rbi
        tot_bb += bb
        tot_so += so
        bat_nodes.append(elem("batting_stat", {
            "p_inx": bounded_int(b.get("p_inx", idx), idx),
            "player_name": str(b.get("player_name", "")),
            "ab": ab,
            "r": r,
            "h": h,
            "rbi": rbi,
            "bb": bb,
            "so": so,
            "avg": _fmt_avg_float(b.get("avg"), h, ab),
        }))

    bt = td.get("batting_totals") if isinstance(td.get("batting_totals"), dict) else {}
    bt_ab = bounded_int(bt.get("ab", tot_ab), tot_ab, minimum=0)
    bt_r = bounded_int(bt.get("r", tot_r if raw_bat else sum(fallback_r_list)), 0, minimum=0)
    bt_h = bounded_int(bt.get("h", tot_h if raw_bat else sum(fallback_h_list)), 0, minimum=0)
    bt_rbi = bounded_int(bt.get("rbi", tot_rbi), 0, minimum=0)
    bt_bb = bounded_int(bt.get("bb", tot_bb), 0, minimum=0)
    bt_so = bounded_int(bt.get("so", tot_so), 0, minimum=0)
    batting_totals_xml = elem("batting_totals", {
        "p_inx": bounded_int(bt.get("p_inx", 0), 0),
        "player_name": str(bt.get("player_name") or "Totals"),
        "ab": bt_ab,
        "r": bt_r,
        "h": bt_h,
        "rbi": bt_rbi,
        "bb": bt_bb,
        "so": bt_so,
    })

    # Pitching stats & totals.
    raw_pit = td.get("pitching_stats") if isinstance(td.get("pitching_stats"), list) else []
    if not raw_pit and fallback_pitchers:
        raw_pit = fallback_pitchers
    pit_nodes = []
    tot_ip = 0.0
    tot_pr = tot_ph = tot_er = tot_pbb = tot_pso = 0
    tot_outs = 0
    for idx, p in enumerate(raw_pit):
        if not isinstance(p, dict):
            continue
        ip_val = _safe_float(p.get("ip", 0.0))
        whole = int(ip_val)
        frac = int(round((ip_val - whole) * 10))
        tot_outs += whole * 3 + min(2, max(0, frac))
        pr = bounded_int(p.get("r", 0), 0, minimum=0)
        ph = bounded_int(p.get("h", 0), 0, minimum=0)
        er = bounded_int(p.get("er", 0), 0, minimum=0)
        pbb = bounded_int(p.get("bb", 0), 0, minimum=0)
        pso = bounded_int(p.get("so", 0), 0, minimum=0)
        tot_pr += pr
        tot_ph += ph
        tot_er += er
        tot_pbb += pbb
        tot_pso += pso
        pit_nodes.append(elem("pitching_stat", {
            "p_inx": bounded_int(p.get("p_inx", p.get("p_idx", idx)), idx),
            "player_name": str(p.get("player_name", "")),
            "ip": _fmt_ip_float(ip_val),
            "r": pr,
            "h": ph,
            "er": er,
            "bb": pbb,
            "so": pso,
            "era": _fmt_era_float(p.get("era"), er, ip_val),
        }))
    tot_ip = float(f"{tot_outs // 3}.{tot_outs % 3}") if tot_outs > 0 else 0.0

    pt = td.get("pitching_totals") if isinstance(td.get("pitching_totals"), dict) else {}
    pitching_totals_xml = elem("pitching_totals", {
        "p_inx": bounded_int(pt.get("p_inx", 0), 0),
        "player_name": str(pt.get("player_name") or "Totals"),
        "ip": _fmt_ip_float(pt.get("ip", tot_ip)),
        "r": bounded_int(pt.get("r", tot_pr), 0, minimum=0),
        "h": bounded_int(pt.get("h", tot_ph), 0, minimum=0),
        "er": bounded_int(pt.get("er", tot_er), 0, minimum=0),
        "bb": bounded_int(pt.get("bb", tot_pbb), 0, minimum=0),
        "so": bounded_int(pt.get("so", tot_pso), 0, minimum=0),
    })

    # Pinch hitters, pinch runners, highlights.
    ph_nodes = []
    for entry in (td.get("pinch_hitters") or []):
        text = entry.get("pinch_hitter", "") if isinstance(entry, dict) else str(entry)
        if text:
            ph_nodes.append(elem("pinch_hitter", {"pinch_hitter": text}))
    pr_nodes = []
    for entry in (td.get("pinch_runners") or []):
        text = entry.get("pinch_runner", "") if isinstance(entry, dict) else str(entry)
        if text:
            pr_nodes.append(elem("pinch_runner", {"pinch_runner": text}))
    hl_nodes = []
    for entry in (td.get("highlights") or []):
        if isinstance(entry, dict):
            hl_nodes.append(elem("highlight", {
                "highlight": str(entry.get("highlight", "")),
                "players": str(entry.get("players", "")),
            }))

    inner = (
        linescore_xml
        + batting_totals_xml
        + pitching_totals_xml
        + elem("batting_stats", children="".join(bat_nodes))
        + elem("pitching_stats", children="".join(pit_nodes))
        + elem("pinch_hitters", children="".join(ph_nodes))
        + elem("pinch_runners", children="".join(pr_nodes))
        + elem("highlights", children="".join(hl_nodes))
    )
    return elem("team", {"team_name": t_name, "team_id": t_id}, inner)


def _attr_raw_newlines(val, limit=65536):
    """Quote an XML attribute value while encoding newlines as &#10; for preservation."""
    text = xml_text(val, limit).replace("\r\n", "\n").replace("\r", "\n")
    quoted = quoteattr(text)
    return quoted.replace("\n", "&#10;")


def _build_game_log_view_xml(profile, gid=0):
    games = profile.data.get("games", [])
    match = next((g for g in games if g.get("id") == gid), None) if gid else (games[-1] if games else None)
    resolved_gid = int((match or {}).get("id", gid or 0))
    saved_logs = profile.data.get("game_logs", {}) or {}
    saved = saved_logs.get(str(resolved_gid)) or (saved_logs.get(str(gid)) if gid else None) or {}

    home_id, away_id = _resolve_summary_team_ids(profile, match or {})
    player_is_home = (home_id == profile.player_id) or (away_id != profile.player_id)
    home_name, _hl, _ho, _hr, _hc = _resolve_team_summary_meta(profile, home_id)
    away_name, _al, _ao, _ar, _ac = _resolve_team_summary_meta(profile, away_id)

    g = match or {}
    innings = max(1, int(g.get("innings", 9) or 9))
    num_innings = max(9, innings)
    my_r = int(g.get("my_runs", 0) or 0)
    opp_r = int(g.get("opp_runs", 0) or 0)
    my_h = int(g.get("my_hits", 0) or 0)
    opp_h = int(g.get("opp_hits", 0) or 0)
    my_e = int(g.get("my_errors", 0) or 0)
    opp_e = int(g.get("opp_errors", 0) or 0)
    if player_is_home:
        home_r, away_r = my_r, opp_r
        home_h, away_h = my_h, opp_h
        home_e, away_e = my_e, opp_e
    else:
        away_r, home_r = my_r, opp_r
        away_h, home_h = my_h, opp_h
        away_e, home_e = my_e, opp_e

    away_r_list = _distribute_innings(away_r, num_innings, innings)
    home_r_list = _distribute_innings(home_r, num_innings, innings)
    away_h_list = _distribute_innings(away_h, num_innings, innings)
    home_h_list = _distribute_innings(home_h, num_innings, innings)
    away_e_list = _distribute_innings(away_e, num_innings, innings)
    home_e_list = _distribute_innings(home_e, num_innings, innings)

    if "home_won" in g and str(g["home_won"]).strip() != "":
        home_won = str(g["home_won"]).strip().lower() in ("true", "1")
    else:
        home_won = bool(g.get("won", True)) if player_is_home else (not bool(g.get("won", True)))

    log_data = str(saved.get("log_data") or "").strip()
    if not log_data:
        win_p = str(g.get("win_p_name") or "").strip()
        lose_p = str(g.get("lose_p_name") or "").strip()
        save_p = str(g.get("save_p_name") or "").strip()
        lines = [
            f"Final ({innings} inn): {away_name} {away_r}, {home_name} {home_r}",
            f"{away_name}: {away_r} R, {away_h} H, {away_e} E",
            f"{home_name}: {home_r} R, {home_h} H, {home_e} E",
        ]
        pitcher_parts = []
        if win_p:
            pitcher_parts.append(f"W: {win_p}")
        if lose_p:
            pitcher_parts.append(f"L: {lose_p}")
        if save_p:
            pitcher_parts.append(f"SV: {save_p}")
        if pitcher_parts:
            lines.append("  ".join(pitcher_parts))
        log_data = "\n".join(lines)

    boxscore_raw = str(saved.get("boxscore_raw") or "").strip()
    boxscore_xml = ""
    if boxscore_raw.startswith("<"):
        try:
            root = ET.fromstring(boxscore_raw)
            box_el = root if root.tag == "boxscore" else root.find(".//boxscore")
            if box_el is not None and len(box_el.findall("./team")) >= 2:
                boxscore_xml = ET.tostring(box_el, encoding="unicode")
        except ET.ParseError:
            boxscore_xml = ""

    if not boxscore_xml:
        teams_parsed = []
        linescore_obj = None
        if boxscore_raw:
            for obj in _parse_lenient_json_objects(boxscore_raw):
                if not isinstance(obj, dict):
                    continue
                if "innings" in obj and isinstance(obj["innings"], list):
                    linescore_obj = obj
                elif "team" in obj and isinstance(obj["team"], dict):
                    teams_parsed.append(obj["team"])
                elif "teams" in obj and isinstance(obj["teams"], list):
                    for t in obj["teams"]:
                        if isinstance(t, dict):
                            teams_parsed.append(t.get("team", t) if isinstance(t.get("team"), dict) else t)
                elif "batting_stats" in obj or "pitching_stats" in obj:
                    teams_parsed.append(obj)

        if linescore_obj and isinstance(linescore_obj.get("innings"), list):
            inns = linescore_obj["innings"]
            if inns:
                away_r_list = [bounded_int(x.get("away", 0), 0, minimum=0) for x in inns if isinstance(x, dict)]
                home_r_list = [bounded_int(x.get("home", 0), 0, minimum=0) for x in inns if isinstance(x, dict)]
                if len(away_r_list) < 9:
                    away_r_list.extend([0] * (9 - len(away_r_list)))
                if len(home_r_list) < 9:
                    home_r_list.extend([0] * (9 - len(home_r_list)))
                ls_a = linescore_obj.get("away") if isinstance(linescore_obj.get("away"), dict) else {}
                ls_h = linescore_obj.get("home") if isinstance(linescore_obj.get("home"), dict) else {}
                if "hits" in ls_a:
                    away_h_list = _distribute_innings(ls_a["hits"], len(away_r_list), len(inns))
                if "errors" in ls_a:
                    away_e_list = _distribute_innings(ls_a["errors"], len(away_r_list), len(inns))
                if "hits" in ls_h:
                    home_h_list = _distribute_innings(ls_h["hits"], len(home_r_list), len(inns))
                if "errors" in ls_h:
                    home_e_list = _distribute_innings(ls_h["errors"], len(home_r_list), len(inns))

        win_p = str(g.get("win_p_name") or "").strip()
        lose_p = str(g.get("lose_p_name") or "").strip()
        away_fb_pitchers = []
        home_fb_pitchers = []
        if win_p:
            target = home_fb_pitchers if home_won else away_fb_pitchers
            target.append({"p_inx": 0, "player_name": win_p, "ip": float(innings), "r": home_r if home_won else away_r, "h": home_h if home_won else away_h, "er": 0, "bb": 0, "so": 0})
        if lose_p:
            target = away_fb_pitchers if home_won else home_fb_pitchers
            target.append({"p_inx": 0, "player_name": lose_p, "ip": float(innings), "r": away_r if home_won else home_r, "h": away_h if home_won else home_h, "er": 0, "bb": 0, "so": 0})

        away_dict = teams_parsed[0] if len(teams_parsed) >= 1 else {}
        home_dict = teams_parsed[1] if len(teams_parsed) >= 2 else {}
        if len(teams_parsed) >= 2:
            t0_id = bounded_int(teams_parsed[0].get("team_id", -1), -1)
            t1_id = bounded_int(teams_parsed[1].get("team_id", -1), -1)
            if t0_id == home_id and t1_id != home_id:
                away_dict, home_dict = teams_parsed[1], teams_parsed[0]
        away_team_xml = _serialize_boxscore_team_xml(
            away_dict, away_name, away_id, away_r_list, away_h_list, away_e_list, away_fb_pitchers
        )
        home_team_xml = _serialize_boxscore_team_xml(
            home_dict, home_name, home_id, home_r_list, home_h_list, home_e_list, home_fb_pitchers
        )
        boxscore_xml = elem("boxscore", children=away_team_xml + home_team_xml)

    return f'<game_log game_id="{resolved_gid}" log_data={_attr_raw_newlines(log_data)}>{boxscore_xml}</game_log>'


# ---------------------------------------------------------------------------
# Game History (game_archive.history)
# ---------------------------------------------------------------------------

def game_history_xml(profile, params=None):
    params = params or {}
    page = max(1, bounded_int(params.get("page", 1), 1, minimum=1))
    per_page = 10
    gtype_filter = str(params.get("game_type") or "ALL").strip().upper()
    all_games = list(reversed(profile.data.get("games", [])))
    if gtype_filter not in ("", "ALL"):
        filtered = [g for g in all_games if str(g.get("game_type", "ARENA")).upper() == gtype_filter]
        if filtered:
            all_games = filtered

    total_pages = max(1, (len(all_games) + per_page - 1) // per_page)
    page = min(page, total_pages)
    slice_rows = all_games[(page - 1) * per_page : page * per_page]

    rows = []
    for g in slice_rows:
        home_id, away_id = _resolve_summary_team_ids(profile, g)
        home_name, _hl, home_owner, _hr, (hh, hs, hb) = _resolve_team_summary_meta(profile, home_id)
        away_name, _al, away_owner, _ar, (ah, asat, ab) = _resolve_team_summary_meta(profile, away_id)
        player_is_home = (home_id == profile.player_id) or (away_id != profile.player_id)
        my_runs = int(g.get("my_runs", 0))
        opp_runs = int(g.get("opp_runs", 0))
        my_hits = int(g.get("my_hits", 0))
        opp_hits = int(g.get("opp_hits", 0))
        my_err = int(g.get("my_errors", 0))
        opp_err = int(g.get("opp_errors", 0))
        home_runs, away_runs = (my_runs, opp_runs) if player_is_home else (opp_runs, my_runs)
        home_hits, away_hits = (my_hits, opp_hits) if player_is_home else (opp_hits, my_hits)
        home_err, away_err = (my_err, opp_err) if player_is_home else (opp_err, my_err)
        home_mlb = home_id if 0 <= home_id < 30 else 30
        away_mlb = away_id if 0 <= away_id < 30 else 30
        innings = max(1, int(g.get("innings", 9)))
        if "home_won" in g and str(g["home_won"]).strip() != "":
            home_won = str(g["home_won"]).strip().lower() in ("true", "1")
        else:
            home_won = bool(g.get("won", True)) == player_is_home
        parsed_box = _parse_saved_boxscore(profile, g)
        box_away_r = (parsed_box or {}).get("away_r") or []
        box_home_r = (parsed_box or {}).get("home_r") or []
        if box_away_r and box_home_r:
            inn_away = list(box_away_r[:9]) + [0] * max(0, 9 - len(box_away_r))
            inn_home = list(box_home_r[:9]) + [0] * max(0, 9 - len(box_home_r))
        else:
            inn_away = [0] * 9
            inn_home = [0] * 9
            for r_idx in range(away_runs):
                inn_away[r_idx % max(1, min(innings, 9))] += 1
            for r_idx in range(home_runs):
                inn_home[r_idx % max(1, min(innings, 9))] += 1
        inn_attrs = {}
        for i in range(9):
            inn_attrs[f"inning_{i + 1}"] = i + 1
            inn_attrs[f"away_runs_{i + 1}"] = inn_away[i]
            inn_attrs[f"home_runs_{i + 1}"] = inn_home[i]
        ts_str = str(g.get("timestamp", ""))
        rows.append(elem("game", {
            "id": int(g.get("id", 0)),
            "game_type": str(g.get("game_type", "ARENA")),
            "date": ts_str,
            "display_date": ts_str[:10],
            "is_ai_game": "true" if _is_ai_game(profile, g) else "false",
            "home_player_id": home_id,
            "away_player_id": away_id,
            "home_username": home_owner,
            "away_username": away_owner,
            "home_name": home_name,
            "away_name": away_name,
            "home_team_name": home_name,
            "away_team_name": away_name,
            "home_mlb_team_id": home_mlb,
            "away_mlb_team_id": away_mlb,
            "winning_mlb_team_id": home_mlb if home_won else away_mlb,
            "home_score": home_runs,
            "away_score": away_runs,
            "home_runs": home_runs,
            "away_runs": away_runs,
            "home_hits": home_hits,
            "away_hits": away_hits,
            "home_errors": home_err,
            "away_errors": away_err,
            "innings": innings,
            "home_primary_hue": hh,
            "home_primary_saturation": hs,
            "home_primary_brightness": hb,
            "away_primary_hue": ah,
            "away_primary_saturation": asat,
            "away_primary_brightness": ab,
            "winner": home_owner if home_won else away_owner,
            **inn_attrs,
        }))
    return (
        elem("games", {"count": len(slice_rows), "total_pages": total_pages, "page": page}, "".join(rows))
        + elem("dynamic_filters", {"dynamic_filters_default": "ALL", "type_filter": "ALL,ARENA,XI"})
    )


# ---------------------------------------------------------------------------
# Dynasty Player (Create / Feed / Equipment)
# ---------------------------------------------------------------------------

_POS_CODE_TO_NAME = {
    0: "P", 1: "C", 2: "1B", 3: "2B", 4: "3B", 5: "SS", 6: "LF", 7: "CF", 8: "RF",
}


def _ensure_dd_player_base_attrs(dd_plr):
    base = dd_plr.get("base_attrs")
    if not isinstance(base, dict):
        base = {}
        dd_plr["base_attrs"] = base
    for key in _DD_BASE_ATTR_KEYS:
        if key not in base:
            default_val = 70 if key in ("ovr", "potential") else 55
            base[key] = max(0, min(99, int(dd_plr.get(key, default_val) or 0)))
    return base


def _build_item_lookup(profile, catalog_items=None):
    lookup = {}
    for it in (catalog_items or []):
        if isinstance(it, dict) and it.get("id") is not None:
            lookup[int(it["id"])] = it
    for iid_s, it in (profile.data.get("items", {}) or {}).items():
        if isinstance(it, dict):
            iid = int(it.get("id", iid_s))
            if iid in lookup and not it.get("bonuses"):
                continue
            lookup[iid] = it
    return lookup


def _recompute_dd_player_effective_attrs(profile, catalog_items=None):
    dd_plr = profile.data.get("dd_player")
    if not isinstance(dd_plr, dict):
        return None
    base = _ensure_dd_player_base_attrs(dd_plr)
    item_lookup = _build_item_lookup(profile, catalog_items)
    eq = profile.data.get("equipped_items", {}) or {}

    bonus_totals = {}
    has_explicit_ovr = False
    non_ovr_total = 0
    for slot_key in tuple(str(i) for i in range(1, 14)):
        iid = bounded_int(eq.get(slot_key, 0), 0)
        if iid <= 0:
            continue
        item = item_lookup.get(iid)
        if not item:
            continue
        for pair in (item.get("bonuses") or []):
            if not isinstance(pair, (list, tuple)) or len(pair) < 2:
                continue
            aid, aval = int(pair[0]), int(pair[1])
            if aval == 0:
                continue
            targets = EQUIPMENT_ATTR_MAP.get(aid)
            if not targets:
                continue
            if aid == 0:
                has_explicit_ovr = True
            else:
                non_ovr_total += aval
            for attr_key in targets:
                bonus_totals[attr_key] = bonus_totals.get(attr_key, 0) + aval

    for key in _DD_BASE_ATTR_KEYS:
        dd_plr[key] = max(0, min(99, int(base.get(key, 55)) + int(bonus_totals.get(key, 0))))
    if not has_explicit_ovr and non_ovr_total > 0:
        dd_plr["ovr"] = max(0, min(99, int(base.get("ovr", 70)) + min(6, non_ovr_total // 12)))
    dd_plr["rank"] = int(dd_plr["ovr"])

    profile.data.setdefault("inventory", {})[str(dd_plr["id"])] = dd_plr
    return dd_plr


def _normalize_hand(raw_val, default="R", allow_switch=True):
    s = str(raw_val if raw_val is not None else "").strip().upper()
    if s in ("0", "R"):
        return "R"
    if s in ("1", "L"):
        return "L"
    if allow_switch and s in ("2", "S", "B"):
        return "S"
    return default


def _apply_appearance_params(card, params, files=None):
    changed = False
    if "age" in params and str(params["age"]).strip() != "":
        card["age"] = max(18, min(50, bounded_int(params["age"], card.get("age", 22), minimum=18)))
        changed = True
    if "jersey_number" in params and str(params["jersey_number"]).strip() != "":
        card["jersey_number"] = max(0, min(100, bounded_int(params["jersey_number"], card.get("jersey_number", 18), minimum=0)))
        changed = True
    if "height" in params and str(params["height"]).strip() != "":
        card["height"] = max(60, min(86, bounded_int(params["height"], card.get("height", 73), minimum=60)))
        changed = True
    if "weight" in params and str(params["weight"]).strip() != "":
        raw_w = bounded_int(params["weight"], max(40, int(card.get("weight", 205)) - 100), minimum=0)
        if raw_w <= 250:
            raw_w += 100
        card["weight"] = max(140, min(350, raw_w))
        changed = True
    if "birthplace" in params and str(params["birthplace"]).strip() != "":
        card["birthplace"] = max(0, min(127, bounded_int(params["birthplace"], card.get("birthplace", 0), minimum=0)))
        changed = True
    if "ethnicity" in params and str(params["ethnicity"]).strip() != "":
        card["ethnicity"] = max(0, min(15, bounded_int(params["ethnicity"], card.get("ethnicity", 0), minimum=0)))
        changed = True
    if "skin_tone" in params and str(params["skin_tone"]).strip() != "":
        card["skin_tone"] = max(0, min(15, bounded_int(params["skin_tone"], card.get("skin_tone", 2), minimum=0)))
        changed = True
    if "bats" in params or "bat_hand" in params:
        raw_b = params.get("bats", params.get("bat_hand"))
        if raw_b not in (None, ""):
            card["bats"] = _normalize_hand(raw_b, card.get("bats", "R"), allow_switch=True)
            changed = True
    if "throws" in params or "throw_hand" in params:
        raw_t = params.get("throws", params.get("throw_hand"))
        if raw_t not in (None, ""):
            card["throws"] = _normalize_hand(raw_t, card.get("throws", "R"), allow_switch=False)
            changed = True
    if "position" in params and str(params["position"]).strip() != "":
        raw_pos = str(params["position"]).strip().upper()
        if raw_pos.isdigit():
            pos_name = _POS_CODE_TO_NAME.get(int(raw_pos))
        elif raw_pos in ("P", "SP", "RP", "CP", "C", "1B", "2B", "3B", "SS", "LF", "CF", "RF"):
            pos_name = "P" if raw_pos in ("P", "SP", "RP", "CP") else raw_pos
        else:
            pos_name = None
        if pos_name:
            is_pit = (pos_name == "P")
            card["position"] = pos_name
            card["is_pitcher"] = 1 if is_pit else 0
            if is_pit:
                role = raw_pos if raw_pos in ("SP", "RP", "CP") else (card.get("role") or "SP")
                card["role"] = role
                card["display_position"] = role
            else:
                card["role"] = ""
                card["display_position"] = pos_name
            changed = True
    for k in ("first_name_id", "last_name_id"):
        if k in params and str(params[k]).strip() != "":
            card[k] = bounded_int(params[k], card.get(k, 0), minimum=0)
            changed = True
    for k, v in params.items():
        if k.startswith("anim_") and str(v).strip() != "":
            card[k] = bounded_int(v, 0, minimum=0)
            changed = True
        elif k.startswith("secondary_pos_"):
            card[k] = str(v).strip().lower() in ("1", "true", "yes")
            changed = True
    pitch_updates = {}
    for p_idx in range(1, 6):
        raw_pt = params.get(f"pitch_{p_idx}_type")
        if raw_pt is None or str(raw_pt).strip() == "":
            raw_pt = params.get(f"pitch_type_{p_idx}")
        if raw_pt is not None and str(raw_pt).strip() != "":
            pitch_updates[p_idx - 1] = max(0, min(255, bounded_int(raw_pt, _DEFAULT_DD_PITCH_TYPES[p_idx - 1], minimum=0)))
    if pitch_updates:
        existing_pts = list(card.get("pitch_types") or _DEFAULT_DD_PITCH_TYPES)
        while len(existing_pts) < 5:
            existing_pts.append(_DEFAULT_DD_PITCH_TYPES[len(existing_pts)])
        pts = [max(0, min(255, int(existing_pts[i]))) for i in range(5)]
        for idx, val in pitch_updates.items():
            pts[idx] = val
        card["pitch_types"] = pts
        card["pitch_types_6"] = pts + [255]
        changed = True
    app_raw = params.get("arena_player_appearances") or params.get("appearance") or params.get("appearance_data")
    if not app_raw and files:
        for fkey in ("appearance", "data"):
            if fkey in files:
                raw_b = files[fkey].get("data", b"")
                app_raw = raw_b.decode("utf-8", errors="replace") if isinstance(raw_b, bytes) else str(raw_b)
                break
    if app_raw:
        card["appearance"] = xml_text(app_raw, 8192)
        parsed_dict = _parse_appearance_dict(app_raw)
        if parsed_dict:
            card["appearance_dict"] = parsed_dict
        changed = True
    return changed


def _create_or_update_dd_player(profile, params, files=None, catalog_items=None):
    existing = profile.data.get("dd_player") or _make_card(
        DD_PLAYER_ID, "Dynasty", "Star", "SS", 70, rarity=1, team_id=30, is_pitcher=False
    )
    existing["id"] = DD_PLAYER_ID
    existing["roster_player_id"] = DD_PLAYER_ROSTER_ID
    existing["is_dd_player"] = True
    existing.setdefault("pitch_types", list(_DEFAULT_DD_PITCH_TYPES))
    existing.setdefault("pitch_types_6", list(_DEFAULT_DD_PITCH_TYPES) + [255])
    for k in ("first_name", "last_name"):
        if params.get(k):
            existing[k] = xml_text(params[k], 32)
    existing["name"] = f"{existing.get('first_name', 'Dynasty')} {existing.get('last_name', 'Star')}".strip()
    _apply_appearance_params(existing, params, files=files)
    _ensure_dd_player_base_attrs(existing)
    profile.data["dd_player"] = existing
    _recompute_dd_player_effective_attrs(profile, catalog_items=catalog_items)
    profile.save()
    return existing


def _update_player_appearances(profile, params, files=None, catalog_items=None):
    params = params or {}
    target_id = None
    for key in ("id", "roster_player_id", "player_id"):
        raw = str(params.get(key) or "").strip()
        if raw:
            target_id = raw
            break
    inv = profile.data.get("inventory", {})
    if target_id and target_id not in (str(DD_PLAYER_ROSTER_ID), str(DD_PLAYER_ID)) and target_id in inv and not inv[target_id].get("is_dd_player"):
        card = inv[target_id]
        if _apply_appearance_params(card, params, files=files):
            profile.save()
        return card
    dd_plr = profile.data.get("dd_player")
    if not isinstance(dd_plr, dict):
        return _create_or_update_dd_player(profile, params, files=files, catalog_items=catalog_items)
    for k in ("first_name", "last_name"):
        if params.get(k):
            dd_plr[k] = xml_text(params[k], 32)
    dd_plr["name"] = f"{dd_plr.get('first_name', 'Dynasty')} {dd_plr.get('last_name', 'Star')}".strip()
    _apply_appearance_params(dd_plr, params, files=files)
    _recompute_dd_player_effective_attrs(profile, catalog_items=catalog_items)
    profile.save()
    return dd_plr


def _feed_cards_xml(profile, params=None):
    params = params or {}
    squad_ids = _in_squad_ids(profile)
    inv = profile.data.get("inventory", {})
    pos_flt = str(params.get("filter_pos_name") or "ALL").strip().upper()
    page = max(1, bounded_int(params.get("page", 1), 1, minimum=1))
    per_page = 12
    cands = [
        (cid, c) for cid, c in inv.items()
        if int(cid) not in squad_ids and not c.get("is_dd_player")
        and (pos_flt == "ALL" or _card_matches_pos_filter(c, pos_flt))
    ]
    cands.sort(key=lambda item: (int(item[1].get("ovr", 0)), int(item[0])))
    total_pages = max(1, (len(cands) + per_page - 1) // per_page)
    page = min(page, total_pages)
    slice_rows = cands[(page - 1) * per_page : page * per_page]
    rows = "".join(
        _player_xml(c, "arena_card", {
            "in_squad": 0,
            "roster_id": int(cid),
            "roster_player_id": int(c.get("roster_player_id", cid)),
            "display_position": c.get("display_position", c.get("role") or c.get("position", "1B")),
            "rank": int(c.get("rank", c.get("ovr", 70))),
            **_card_ui_attrs(c),
        })
        for cid, c in slice_rows
    )
    return (
        elem("arena_cards", {"count": len(slice_rows)}, rows)
        + elem("pages", {"page": page, "total_pages": total_pages})
        + elem("current_tab", {"current_tab": 0})
        + elem("dynamic_filters", {
            "dynamic_pos_filter": ",".join(SQUAD_POS_FILTERS),
            "dynamic_pos_filter_default": "ALL",
        })
    )


_FEED_RESULT_PAGES = (
    ("HITTING", (
        ("CON R", "contact_right"),
        ("CON L", "contact_left"),
        ("PWR R", "power_right"),
        ("PWR L", "power_left"),
        ("VIS", "plate_vision"),
        ("DISC", "plate_discipline"),
    )),
    ("OFFENSE", (
        ("CLU", "batting_clutch"),
        ("BNT", "bunting_ability"),
        ("DBNT", "drag_bunting_ability"),
        ("DUR", "durability"),
        ("SPD", "speed"),
        ("STL", "baserunning_ability"),
    )),
    ("FIELDING", (
        ("FLD", "fielding_ability"),
        ("ARM", "arm_strength"),
        ("ACC", "arm_accuracy"),
        ("REAC", "reaction_time"),
        ("BLK", "blocking"),
        ("BR AGG", "baserunning_aggression"),
    )),
    ("PITCHING", (
        ("STA", "stamina"),
        ("H/9", "hits_per_bf"),
        ("K/9", "k_per_bf"),
        ("BB/9", "bb_per_bf"),
        ("HR/9", "hr_per_bf"),
        ("PCLU", "pitching_clutch"),
    )),
    ("PITCHING 2", (
        ("VEL", "velocity"),
        ("CTRL", "control"),
        ("BRK", "movement"),
    )),
)

_FEED_POS_OVR_KEYS = (
    "contact_right", "contact_left", "power_right", "power_left",
    "plate_vision", "plate_discipline", "batting_clutch",
    "speed", "fielding_ability", "arm_strength", "arm_accuracy", "reaction_time",
)

_FEED_PITCH_OVR_KEYS = (
    "stamina", "hits_per_bf", "k_per_bf", "bb_per_bf", "hr_per_bf",
    "pitching_clutch", "velocity", "control", "movement",
)

_FEED_HITTER_BOOST_KEYS = (
    "contact_right", "contact_left", "power_right", "power_left",
    "plate_vision", "plate_discipline", "batting_clutch",
    "bunting_ability", "drag_bunting_ability", "durability",
    "speed", "baserunning_ability", "baserunning_aggression",
    "fielding_ability", "arm_strength", "arm_accuracy", "reaction_time", "blocking",
)

_FEED_PITCHER_BOOST_KEYS = (
    "stamina", "hits_per_bf", "k_per_bf", "bb_per_bf", "hr_per_bf",
    "pitching_clutch", "velocity", "control", "movement",
)

_FEED_PITCHER_SECONDARY_KEYS = ("bunting_ability", "fielding_ability", "arm_strength")


def _dd_pos_overall(attrs):
    vals = [int(attrs.get(k, 65)) for k in _FEED_POS_OVR_KEYS]
    return max(1, min(99, int(round(sum(vals) / len(vals)))))


def _dd_pitch_overall(attrs):
    vals = [int(attrs.get(k, 65)) for k in _FEED_PITCH_OVR_KEYS]
    return max(1, min(99, int(round(sum(vals) / len(vals)))))


def _feed_execute(profile, params, catalog_items=None):
    params = params or {}
    raw_do = str(params.get("display_only", "") or "").strip().lower()
    display_only = raw_do in ("1", "true", "yes")
    raw_ids = str(
        params.get("players")
        or params.get("card_ids")
        or params.get("items")
        or params.get("ids")
        or params.get("roster_player_id")
        or ""
    )
    feed_ids = [s.strip() for s in raw_ids.split(",") if s.strip()][:16]
    inv = profile.data.setdefault("inventory", {})
    squad_ids = _in_squad_ids(profile)
    dd_plr = profile.data.get("dd_player")
    if not isinstance(dd_plr, dict):
        if display_only:
            dd_plr = _make_card(DD_PLAYER_ID, "Dynasty", "Star", "SS", 70, rarity=1, team_id=30, is_pitcher=False)
            dd_plr["id"] = DD_PLAYER_ID
            dd_plr["roster_player_id"] = DD_PLAYER_ROSTER_ID
            dd_plr["is_dd_player"] = True
        else:
            dd_plr = _create_or_update_dd_player(profile, {}, catalog_items=catalog_items)
    base = _ensure_dd_player_base_attrs(dd_plr)

    all_keys = {key for _, items in _FEED_RESULT_PAGES for _, key in items}
    before_attrs = {}
    for k in all_keys:
        if k in base:
            before_attrs[k] = max(0, min(99, int(base.get(k, 65))))
        else:
            before_attrs[k] = max(0, min(99, int(dd_plr.get(k, 65))))
    after_attrs = dict(before_attrs)

    remaining_qty = {}
    matched = []
    for fid in feed_ids:
        inv_key = None
        card = None
        if fid in inv:
            inv_key = fid
            card = inv[fid]
        else:
            for cid_k, c in inv.items():
                if str(c.get("id", "")) == fid or str(c.get("roster_player_id", "")) == fid:
                    inv_key = cid_k
                    card = c
                    break
        if not card or inv_key is None or int(inv_key) in squad_ids or card.get("is_dd_player"):
            continue
        avail = remaining_qty.get(inv_key, int(card.get("quantity", 1)))
        if avail <= 0:
            continue
        remaining_qty[inv_key] = avail - 1
        matched.append((inv_key, card))

        card_boost = max(1, (int(card.get("ovr", 65)) - 55) // 10)
        if _is_pitcher_card(card):
            for k in _FEED_PITCHER_BOOST_KEYS:
                after_attrs[k] = min(99, after_attrs[k] + card_boost)
            sec_boost = max(1, card_boost // 2)
            for k in _FEED_PITCHER_SECONDARY_KEYS:
                after_attrs[k] = min(99, after_attrs[k] + sec_boost)
        else:
            for k in _FEED_HITTER_BOOST_KEYS:
                after_attrs[k] = min(99, after_attrs[k] + card_boost)

    pos_before = _dd_pos_overall(before_attrs)
    pos_after = _dd_pos_overall(after_attrs)
    pitch_before = _dd_pitch_overall(before_attrs)
    pitch_after = _dd_pitch_overall(after_attrs)

    best_pos = str(dd_plr.get("display_position") or dd_plr.get("position") or "SS").strip().upper()
    if best_pos in ("P", "SP", "RP", "CP", ""):
        best_pos = "1B"

    if not display_only and matched:
        for inv_key, _ in matched:
            card = inv.get(inv_key)
            if not card:
                continue
            qty = int(card.get("quantity", 1))
            if qty > 1:
                card["quantity"] = qty - 1
            else:
                inv.pop(inv_key, None)
        for k, v in after_attrs.items():
            if v != before_attrs[k]:
                base[k] = v
        base["ovr"] = max(1, min(99, max(int(base.get("ovr", 70)), pos_after, pitch_after)))
        profile.data["dd_player"] = dd_plr
        _recompute_dd_player_effective_attrs(profile, catalog_items=catalog_items)
        profile.save()

    player_el = elem("player", {
        "first_name": str(dd_plr.get("first_name", "Dynasty")),
        "last_name": str(dd_plr.get("last_name", "Star")),
        "roster_player_id": int(dd_plr.get("id", DD_PLAYER_ID)),
        "arena_team_id": int(profile.player_id),
    })
    stats_el = elem("stats", {
        "best_pos": best_pos,
        "pos_rank_before": pos_before,
        "pos_rank_after": pos_after,
        "pitch_rank_before": pitch_before,
        "pitch_rank_after": pitch_after,
    })
    page_nodes = []
    for page_name, items in _FEED_RESULT_PAGES:
        attr_nodes = []
        for label, key in items:
            old_val = before_attrs[key]
            new_val = after_attrs[key]
            delta = max(0, new_val - old_val)
            attr_nodes.append(elem("attrib", {
                "name": label,
                "attr": old_val,
                "levels_up": f"+{delta}" if delta > 0 else "",
                "prog_old": old_val,
                "prog_current": new_val,
                "prog_total": 99,
            }))
        page_nodes.append(elem("page", {"name": page_name}, "".join(attr_nodes)))
    pages_el = elem("pages", {"count": len(page_nodes)}, "".join(page_nodes))
    return player_el + stats_el + pages_el


def _equipped_items_xml(profile):
    eq = profile.data.setdefault("equipped_items", {str(i): 0 for i in range(1, 14)})
    owned = profile.data.get("items", {})
    attrs = {
        f"item_id_{s}": (int(eq.get(str(s + 1), 0) or 0) if int(eq.get(str(s + 1), 0) or 0) > 0 else -1)
        for s in range(13)
    }
    rows = []
    for iid, it in owned.items():
        it_attrs = {
            "id": int(it.get("id", iid)),
            "item_id": int(it.get("item_id", iid)),
            "type_id": int(it.get("type_id", 2)),
            "name": it.get("name", ""),
            "texture_name": _resolve_item_texture_name(it.get("texture_name", "UnknownItem")),
            "rarity_id": int(it.get("rarity_id", 1)),
            "quantity": int(it.get("quantity", 1)),
        }
        if it.get("slot_type_id", -1) >= 0:
            it_attrs["slot_type_id"] = int(it["slot_type_id"])
        rows.append(elem("item", it_attrs))
    return elem("items", {"count": len(owned), **attrs}, "".join(rows))


def dd_player_xml_for_team(profile, team_id, catalog_items=None):
    """Return <arena_players> for /arena_teams_data/<team_id>/player.xml and /player.xml."""
    dd_plr = profile.data.get("dd_player")
    if int(team_id) == profile.player_id and isinstance(dd_plr, dict):
        _recompute_dd_player_effective_attrs(profile, catalog_items=catalog_items)
        is_active = int(dd_plr.get("id", DD_PLAYER_ID)) in _in_squad_ids(profile)
        app_dict = dd_plr.get("appearance_dict")
        app_keys = [str(k) for k in app_dict.keys()] if isinstance(app_dict, dict) and app_dict else None
        container_attrs = {
            "total": 1,
            "attribute_names": "|".join(ARENA_ATTRIBUTE_NAMES),
            "stat_names": "energy",
        }
        if app_keys:
            container_attrs["appearance_names"] = "|".join(app_keys)
        return elem(
            "arena_players",
            container_attrs,
            elem("arena_player", _arena_player_attrs(dd_plr, is_active=is_active, appearance_keys=app_keys)),
        )
    return elem("arena_players", {"total": 0})


def handle_dd_route(route, profile, params, files, catalog_items=None, roster_players=None, item_metadata_xml=""):
    from dd_mlb16 import handle_mlb16_dd_route
    mlb16_inner = handle_mlb16_dd_route(
        route,
        profile,
        params,
        files,
        catalog_items=catalog_items,
        roster_players=roster_players,
        item_metadata_xml=item_metadata_xml,
    )
    if mlb16_inner is not None:
        return mlb16_inner
    """Handle Diamond Dynasty / inventory / marketplace / game_player routes."""
    if route == "arena_team.create":
        profile.update_team(params, files, mark_created=True)
        return team_xml(profile) + arena_players_xml(profile, roster_players=roster_players)

    if route in ("arena_team.edit_team", "arena_team.update_uniform", "arena_team.upload_creation"):
        profile.update_team(params, files, mark_created=profile.has_team())
        return team_xml(profile) + (arena_players_xml(profile, roster_players=roster_players) if profile.has_team() else "")

    if route == "arena_team.clear":
        profile.data["team"] = default_team()
        profile.save()
        return team_xml(profile)

    if route == "arena_team.view":
        req_pid = bounded_int(params.get("player_id", params.get("team_id", 0)), 0)
        xi = get_xi_cpu_team(req_pid)
        if xi is not None:
            return xi_team_xml(xi) + xi_arena_players_xml(xi, roster_players)
        if not profile.has_team():
            return ""
        return team_xml(profile) + arena_players_xml(profile, roster_players=roster_players)

    if route == "arena_team.view_by_team":
        if "team_id" in params:
            req_tid = bounded_int(params.get("team_id"), profile.player_id)
        elif "player_id" in params:
            req_tid = bounded_int(params.get("player_id"), profile.player_id)
        else:
            req_tid = profile.player_id
        if get_mlb_cpu_team(req_tid) is not None:
            return mlb_cpu_team_xml(req_tid, roster_players) + mlb_cpu_arena_players_xml(req_tid, roster_players)
        xi = get_xi_cpu_team(req_tid)
        if xi is not None:
            return xi_team_xml(xi) + xi_arena_players_xml(xi, roster_players)
        return team_xml(profile) + arena_players_xml(profile, roster_players=roster_players)

    if route == "arena_team.find_xi_teams":
        return find_xi_teams_xml(roster_players=roster_players)

    if route in ("arena_team.view_uniform", "arena_team.validate_first_page",
                 "arena_team.entitlement", "arena_team.view_budget"):
        return team_xml(profile)

    if route in ("arena_team.view_player", "arena_player.view"):
        req_id = 0
        for key in ("item_mlb_player_id", "arena_player_id", "id", "roster_player_id", "player_id", "roster_id", "item_id"):
            val = bounded_int(params.get(key, 0), 0, minimum=-2147483648)
            if val != 0:
                req_id = val
                break
        card = _resolve_card_any(profile, params, roster_players=roster_players)
        if not card:
            if req_id != 0:
                fallback_card = {
                    "id": req_id,
                    "roster_player_id": req_id,
                    "first_name": "Player",
                    "last_name": str(req_id),
                    "position": "1B",
                    "ovr": 70,
                }
                return elem(
                    "arena_player",
                    {
                        **_arena_player_attrs(fallback_card, is_active=False),
                        "attribute_names": "|".join(ARENA_ATTRIBUTE_NAMES),
                        "stat_names": "energy",
                    },
                )
            return elem("arena_player")
        app_dict = card.get("appearance_dict")
        app_keys = [str(k) for k in app_dict.keys()] if isinstance(app_dict, dict) and app_dict else None
        attrs = {
            **_arena_player_attrs(card, is_active=True, appearance_keys=app_keys),
            "attribute_names": "|".join(ARENA_ATTRIBUTE_NAMES),
            "stat_names": "energy",
        }
        if app_keys:
            attrs["appearance_names"] = "|".join(app_keys)
        if route == "arena_player.view" and req_id != 0 and ("item_mlb_player_id" in params or int(attrs.get("id", 0)) <= 0):
            attrs["id"] = req_id
        return elem("arena_player", attrs)

    if route == "arena_team_stats.view":
        return standings_xml(profile, params, roster_players=roster_players)

    if route == "arena_home.panels":
        rating = int(profile.data.get("rating", 1500))
        return (
            team_xml(profile)
            + elem("squad_stats", compute_squad_stats(profile))
            + elem("progress", _rating_progress_attrs(rating))
            + home_panels_roster_xml(profile)
            + elem("panels", {"count": 0, "has_team": 1 if profile.has_team() else 0, "rating": rating, "tier": _rating_to_tier(rating)})
        )

    if route in ("arena_squad.view_lineup", "arena_lineup.view", "arena_pitching_rotation.view"):
        return squad_lineup_xml(profile)

    if route == "arena_squad.view_inventory":
        return squad_inventory_xml(profile, params)

    if route == "arena_squad.generate_lineup":
        profile.generate_best_lineup()
        return squad_lineup_xml(profile)

    if route in ("arena_squad.assign_player", "arena_lineup.assign_player", "arena_pitching_rotation.assign_player"):
        group = params.get("type", params.get("group", "lineup" if route != "arena_pitching_rotation.assign_player" else "starters"))
        slot = bounded_int(params.get("slot", params.get("slot_to", 0)), 0)
        item_id = bounded_int(
            params.get(
                "item_mlb_player_id",
                params.get("roster_id", params.get("player_id", params.get("arena_player_id", params.get("item_id", 0)))),
            ),
            0,
            minimum=-1,
        )
        if item_id:
            profile.assign_player(group, slot, item_id)
        return squad_lineup_xml(profile)

    if route in ("arena_squad.swap_player", "arena_squad.swap_position",
                 "arena_lineup.swap_defensive_position"):
        g1 = params.get("type1", params.get("group", "lineup"))
        g2 = params.get("type2", g1)
        s1 = bounded_int(params.get("slot_from", params.get("slot1", 0)), 0)
        s2 = bounded_int(params.get("slot_to", params.get("slot2", 0)), 0)
        profile.swap_players(g1, s1, g2, s2)
        return squad_lineup_xml(profile)

    if route == "arena_player.view_roster":
        return roster_xml(profile)

    if route == "arena_player.view_items":
        return _equipped_items_xml(profile)

    if route == "arena_player.equip_item":
        iid = bounded_int(params.get("item_id", 0), 0)
        raw_slot = str(params.get("slot", "") or "").strip()
        lookup = _build_item_lookup(profile, catalog_items)
        it_meta = lookup.get(iid) or {}
        st_id = _safe_int_attr(it_meta.get("slot_type_id", -1), -1)
        if 0 <= st_id <= 12:
            slot = str(st_id + 1)
        else:
            # PS3 client (func_001BD1D0) sends 0-based slot 0..4; view_items returns 1-based item_id_1..5.
            slot = str(bounded_int(raw_slot, 0, minimum=0, maximum=12) + 1) if raw_slot else "1"
        profile.data.setdefault("equipped_items", {str(i): 0 for i in range(1, 14)})[slot] = iid
        _recompute_dd_player_effective_attrs(profile, catalog_items=catalog_items)
        profile.save()
        return _equipped_items_xml(profile)

    if route == "arena_player.unequip_item":
        # PS3 client (func_001BDD48) sends 0-based slot 0..4; view_items returns 1-based item_id_1..5.
        slot = str(bounded_int(params.get("slot", 0), 0, minimum=0, maximum=12) + 1)
        profile.data.setdefault("equipped_items", {str(i): 0 for i in range(1, 14)})[slot] = 0
        _recompute_dd_player_effective_attrs(profile, catalog_items=catalog_items)
        profile.save()
        return _equipped_items_xml(profile)

    if route == "arena_player.create_dd_player":
        dd_plr = _create_or_update_dd_player(profile, params, files=files, catalog_items=catalog_items)
        return _player_card_xml(dd_plr, "arena_player")

    if route == "arena_player.update_appearances":
        _update_player_appearances(profile, params, files=files, catalog_items=catalog_items)
        return roster_xml(profile, roster_players=roster_players)

    if route == "arena_player.release":
        inv = profile.data.setdefault("inventory", {})
        squad_ids = _in_squad_ids(profile)
        target_key = None
        for key in ("id", "roster_player_id", "item_id", "player_id"):
            raw = str(params.get(key) or "").strip()
            if not raw:
                continue
            if raw in inv:
                target_key = raw
                break
            if raw.isdigit():
                tid = int(raw)
                for cid_s, c in inv.items():
                    if int(c.get("roster_player_id", -1)) == tid:
                        target_key = cid_s
                        break
                if target_key:
                    break
        if target_key and target_key in inv:
            card = inv[target_key]
            if int(target_key) not in squad_ids and not card.get("is_dd_player"):
                qty = int(card.get("quantity", 1))
                if qty > 1:
                    card["quantity"] = qty - 1
                else:
                    inv.pop(target_key, None)
                payout = max(25, int(card.get("sell_price", 50)))
                profile.data.setdefault("wallet", {"stubs": DEFAULT_STUBS, "tickets": DEFAULT_TICKETS})
                profile.data["wallet"]["stubs"] = profile.stubs + payout
                profile.save()
        return roster_xml(profile, roster_players=roster_players)

    if route == "arena_player.feed_cards":
        return _feed_cards_xml(profile, params)

    if route == "arena_player.feed":
        return _feed_execute(profile, params, catalog_items=catalog_items)

    if route in ("arena_player.view_card", "arena_player.view_card_hof"):
        card = _resolve_card_any(profile, params, roster_players=roster_players)
        return _player_card_xml(card, "player")

    if route == "arena_player.create_picks":
        gid = bounded_int(params.get("game_id", 0), 0)
        req_uuid = str(params.get("uuid") or params.get("game_uuid") or "").strip()
        games = profile.data.get("games", [])
        match = None
        if req_uuid:
            match = next((g for g in games if str(g.get("game_uuid") or "") == req_uuid), None)
        if match is None and gid:
            match = next((g for g in games if g.get("id") == gid), None)
        if match is None and games:
            match = games[-1]
        if match is not None and (
            match.get("did_quit")
            or match.get("forfeit")
            or match.get("friendly_quit")
            or match.get("is_complete") is False
        ):
            # MLB 16's service parser (func_00752C60) only sets tx state=4 (ERROR) when
            # <status><id> starts with '-' (0x2D). With dd_GameRewards configured as
            # `bail_screen no_warn`, status_id=-1 silently exits dd_GameRewards cleanly.
            return ("", -1, "No post-game reward for quit or incomplete game.")
        raw_skill = params.get("skill_level")
        if raw_skill is not None and str(raw_skill).strip() != "":
            skill_level = raw_skill
        elif match is not None and match.get("skill_level") is not None:
            skill_level = match.get("skill_level")
        else:
            skill_level = None
        won = bool(match.get("won", True)) if match else True
        candidates, winner_idx, last_idx = profile.create_postgame_picks(
            roster_players=roster_players, skill_level=skill_level, won=won
        )
        cards_xml = "".join(
            _player_xml(c, "arena_card", {
                "in_squad": 0,
                "display_position": c.get("display_position", c.get("role") or c.get("position", "1B")),
                "rank": int(c.get("rank", c.get("ovr", 75))),
                **_card_ui_attrs(c),
            })
            for c in candidates
        )
        return (
            elem("arena_cards", {"count": len(candidates)}, cards_xml)
            + elem("final_result", {"result": winner_idx, "last": last_idx})
        )

    if route == "arena_player.update_stats":
        gid = bounded_int(params.get("game_id", 0), 0)
        games = profile.data.get("games", [])
        match = next((g for g in games if g.get("id") == gid), None) if gid else None
        if match is None and games:
            match = games[-1]
        if match is not None:
            for field in ("home_team", "away_team", "cpu_team", "skill_level", "home_won", "inning", "complete"):
                if field in params:
                    match[field] = xml_text(params.get(field, ""), 64)
            for field in ("arena_line_score", "pog"):
                if field in params:
                    match[field] = xml_text(params.get(field, ""), 4096)
            if "inning" in params:
                match["innings"] = max(1, bounded_int(params.get("inning"), match.get("innings", 1), minimum=1))
            if "arena_player_stats" in params and params.get("arena_player_stats"):
                logs = profile.data.setdefault("game_logs", {})
                gl_entry = logs.setdefault(str(match.get("id", gid)), {"game_id": int(match.get("id", gid)), "timestamp": _now_iso()})
                gl_entry["arena_player_stats"] = xml_text(params.get("arena_player_stats"), 65536)
            raw_pstats = params.get("players") or params.get("player_stats")
            if raw_pstats:
                _apply_direct_player_stats(profile, match, raw_pstats)
            profile.save()
        return roster_xml(profile)

    if route.startswith("arena_player."):
        return roster_xml(profile)

    if route.startswith("arena_player_training."):
        return elem("training", {"count": 0})

    if route == "arena_buy_stadiums.unlocked_stadiums":
        return unlocked_stadiums_xml(profile, catalog_items=catalog_items)

    if route == "arena_buy_stadiums.view_stadiums":
        return view_stadiums_xml(profile, params, catalog_items=catalog_items)

    if route == "arena_buy_stadiums.buy_stadium":
        return buy_stadium_xml(profile, params, catalog_items=catalog_items)

    if route == "arena_achievements.view_patches":
        return patches_xml(profile)

    if route == "arena_achievements.view":
        return achievements_xml(profile)

    if route == "arena_audio.view":
        teams_xml = "".join(elem("team", {"index": i, "name": n}) for i, n in enumerate(AUDIO_TEAM_NAMES))
        locs_xml = "".join(elem("location", {"index": i, "name": n}) for i, n in enumerate(AUDIO_LOCATIONS))
        return (
            elem("teams", {"total": len(AUDIO_TEAM_NAMES)}, teams_xml)
            + elem("locations", {"total": len(AUDIO_LOCATIONS)}, locs_xml)
        )

    if route == "mlb_players.original_teams":
        return original_teams_xml(profile, roster_players=roster_players)

    if route == "mlb_players.vscpu_values":
        return vscpu_values_xml(roster_players=roster_players)

    if route == "arena_collection.view":
        return collections_view_xml(profile, params, roster_players=roster_players)

    if route == "arena_collection.calculate":
        return collections_calculate_xml(profile, roster_players=roster_players)

    if route == "arena_collection.reward_me":
        return collections_reward_me(profile, params, roster_players=roster_players)

    if route in ("inventory.view", "inventory.view2"):
        return inventory_xml(profile, params, catalog_items=catalog_items, item_metadata_xml=item_metadata_xml)

    if route == "inventory.view_packs":
        return packs_xml(profile)

    if route == "inventory.open_pack":
        pid = bounded_int(params.get("item_id", params.get("pack_id", params.get("id", 0))), 0) or None
        pulled = profile.open_pack(pid, catalog_items=catalog_items, roster_players=roster_players)
        cards_xml = "".join(
            _player_xml(c, "item", _pack_item_reveal_attrs(c))
            for c in pulled
        )
        return elem("items", {"count": len(pulled)}, cards_xml)

    if route == "inventory.check_for_rewards":
        return check_for_rewards_xml(profile)

    if route == "items.total_pages":
        per_page = max(1, min(200, bounded_int(params.get("per_page", 20), 20, minimum=1)))
        filtered = _inventory_entries(profile, params, catalog_items=catalog_items)
        total_pages = max(1, (len(filtered) + per_page - 1) // per_page)
        return elem("items", {"total_pages": total_pages, "count": len(filtered)})

    if route == "marketplace.sales_tax":
        return elem("marketplace", {"sales_tax": 0.10, "tax_rate": 10})

    if route == "marketplace.view":
        return marketplace_view_xml(profile, params, catalog_items=catalog_items, roster_players=roster_players)

    if route == "marketplace.view_listing":
        return marketplace_listing_xml(params, catalog_items=catalog_items, roster_players=roster_players, profile=profile)

    if route == "marketplace.submit_order":
        return marketplace_submit_order(profile, params, catalog_items=catalog_items, roster_players=roster_players)

    if route == "marketplace.cancel_order":
        return marketplace_cancel_order(profile, params, catalog_items=catalog_items, roster_players=roster_players)

    if route == "marketplace.view_my_orders":
        return marketplace_my_orders_xml(profile, catalog_items=catalog_items, roster_players=roster_players)

    if route == "marketplace.view_completed_orders":
        return marketplace_completed_orders_xml(profile, params, catalog_items=catalog_items, roster_players=roster_players)

    if route == "orders.total_pages":
        _settle_due_market_orders(profile, catalog_items=catalog_items, roster_players=roster_players)
        total = max(1, (len(profile.data.get("market_completed", [])) + 19) // 20)
        return elem("orders", {"total_pages": total, "count": len(profile.data.get("market_completed", []))})

    if route == "dlc_item.view":
        return shop_items_xml(params.get("filter", ""))

    if route == "dlc_item.buy":
        item_ref = params.get("item_id", params.get("id", params.get("sku", "")))
        purchase_id, err = profile.buy_dlc_item(item_ref)
        if err is not None:
            return elem("purchase_id", {"id": 0, "error": err})
        return elem("purchase_id", {"id": purchase_id})

    if route == "dlc_item.purchase_complete":
        pid = bounded_int(params.get("purchase_id", params.get("id", 0)), 0)
        return elem("purchase", {"id": pid, "status": "complete", "stubs": profile.stubs})

    if route.startswith("dlc_item."):
        return elem("items", {"count": 0, "stubs": profile.stubs, "tickets": profile.tickets})

    if route in ("game_player.create_game_and_join_server", "game_player.create_game_and_join_server_cpu"):
        game_id = profile.create_game(params, is_cpu_game=(route == "game_player.create_game_and_join_server_cpu"))
        return elem("game", {
            "id": game_id,
            "game_id": game_id,
            "session_id": game_id,
            "status": "started",
            "server_address": "127.0.0.1",
            "server_port": 0,
        })

    if route in ("game_player.friendly_quit", "game_player.friendly_quit_on"):
        entry = profile.record_game(params, files, settle=True, friendly_quit=True)
        return elem("game", {
            "id": entry["id"],
            "status": "cancelled",
            "reward_stubs": 0,
            "stubs": profile.stubs,
            "rating": int(profile.data.get("rating", 1500)),
            "rating_change": 0,
            "wins": profile.data.get("wins", 0),
            "losses": profile.data.get("losses", 0),
        })

    if route in ("game_player.quit", "game_player.forfeit", "game_player.forfeit_on", "game_player.disconnect_on"):
        entry = profile.record_game(params, files, settle=True, force_loss=True)
        return elem("game", {
            "id": entry["id"],
            "status": "forfeit",
            "reward_stubs": entry["reward_stubs"],
            "stubs": profile.stubs,
            "rating": int(profile.data.get("rating", 1500)),
            "rating_change": int(entry.get("rating_change", 0)),
            "wins": profile.data.get("wins", 0),
            "losses": profile.data.get("losses", 0),
        })

    if route in ("game_player.finish", "game_player.post_stats"):
        entry = profile.record_game(params, files, settle=True)
        return elem("game", {
            "id": entry["id"],
            "reward_stubs": entry["reward_stubs"],
            "stubs": profile.stubs,
            "rating": int(profile.data.get("rating", 1500)),
            "rating_change": int(entry.get("rating_change", 0)),
            "wins": profile.data.get("wins", 0),
            "losses": profile.data.get("losses", 0),
        })

    if route == "arena_game.extra_innings":
        games = [
            g for g in profile.data.get("games", [])
            if any(tok in str(g.get("game_type", "")).upper() for tok in ("XI", "EXTRA"))
        ][-20:]
        rows = "".join(
            elem("game", {
                "id": g.get("id", 0),
                "name": g.get("remote_user", "CPU"),
                "date": g.get("timestamp", ""),
                "is_new": 0,
                "opponent_id": g.get("remote_player_id", 20001),
                "opponent_team_id": g.get("remote_team_id", 20001),
            })
            for g in games
        )
        return elem("extra_innings", {"count": len(games)}, rows)

    if route == "arena_game.summary":
        req_uuid = str(params.get("uuid") or params.get("game_uuid") or "").strip()
        gid = bounded_int(params.get("id", params.get("game_id", 0)), 0)
        games = profile.data.get("games", [])
        match = None
        if req_uuid:
            match = next((g for g in games if str(g.get("game_uuid") or "") == req_uuid), None)
        if match is None and gid:
            match = next((g for g in games if g.get("id") == gid), None)
        if match is None and games:
            match = games[-1]
        return _game_summary_xml(profile, match, roster_players=roster_players)

    if route == "arena_game.details":
        gid = bounded_int(params.get("id", params.get("game_id", 0)), 0)
        games = profile.data.get("games", [])
        match = next((g for g in games if g.get("id") == gid), None) if gid else (games[-1] if games else None)
        g = match or {}
        home_id, away_id = _resolve_summary_team_ids(profile, g)
        home_name, home_loc, home_owner, _hr, _hc = _resolve_team_summary_meta(profile, home_id)
        away_name, away_loc, away_owner, _ar, _ac = _resolve_team_summary_meta(profile, away_id)
        player_is_home = (home_id == profile.player_id) or (away_id != profile.player_id)
        my_r, opp_r = int(g.get("my_runs", 0) or 0), int(g.get("opp_runs", 0) or 0)
        my_h, opp_h = int(g.get("my_hits", 0) or 0), int(g.get("opp_hits", 0) or 0)
        my_e, opp_e = int(g.get("my_errors", 0) or 0), int(g.get("opp_errors", 0) or 0)
        home_r, away_r = (my_r, opp_r) if player_is_home else (opp_r, my_r)
        home_h, away_h = (my_h, opp_h) if player_is_home else (opp_h, my_h)
        home_e, away_e = (my_e, opp_e) if player_is_home else (opp_e, my_e)
        return elem(
            "arena_game_details",
            {"id": int(g.get("id", gid))},
            elem("home_team", {"id": home_id, "name": home_name, "location": home_loc, "owner_name": home_owner})
            + elem("away_team", {"id": away_id, "name": away_name, "location": away_loc, "owner_name": away_owner})
            + elem("linescore", {
                "away_runs": away_r,
                "away_hits": away_h,
                "away_errors": away_e,
                "home_runs": home_r,
                "home_hits": home_h,
                "home_errors": home_e,
            }),
        )

    if route.startswith("game_player.") or route.startswith("arena_game."):
        return elem("game", {"status": "ok", "count": 0})

    if route == "game_archive.history":
        return game_history_xml(profile, params)

    if route == "game_log.create":
        gid = _save_game_log(profile, params, files)
        return elem("game_log", {"game_id": gid, "status": "ok"})

    if route == "game_log.view":
        gid = bounded_int(params.get("game_id", params.get("id", 0)), 0)
        return _build_game_log_view_xml(profile, gid)

    if route == "game_status.create":
        return elem("game_log", {"status": "ok"})

    if route == "game.vcount":
        return elem("game", {"vcount": len(profile.data.get("games", []))})

    if route in ("team.vcount", "location.vcount"):
        return elem(route.split(".")[0], {"vcount": 1})

    if route == "pitcher_rotation_energy.update":
        update_pitcher_rotation_energy(profile, params)
        return pitcher_rotation_energy_xml(profile)

    if route.startswith("pitcher_rotation_energy."):
        return pitcher_rotation_energy_xml(profile)

    return None


# ---------------------------------------------------------------------------
# Step 4: Daily Login Reward, Pending Rewards & Pitcher Rotation Energy
# ---------------------------------------------------------------------------

def _grant_standard_pack(profile, pack_id=10081):
    meta = SHOP_PACK_BY_ID.get(pack_id, SHOP_PACK_BY_ID[10081])
    packs = profile.data.setdefault("packs", [])
    existing = next((p for p in packs if int(p.get("id", 0)) == pack_id), None)
    if existing is not None:
        existing["quantity"] = int(existing.get("quantity", 0)) + 1
    else:
        packs.append({
            "id": meta["id"],
            "item_id": meta["id"],
            "type_id": 4,
            "name": meta["name"],
            "type": 1,
            "quantity": 1,
            "cost": int(meta["cost"]),
            "price": int(meta["cost"]),
            "texture_name": meta["texture_name"],
            "description": meta["description"],
        })
    return {
        "id": meta["id"],
        "item_id": meta["id"],
        "type_id": 4,
        "name": meta["name"],
        "description": meta["description"],
        "texture_name": meta["texture_name"],
        "rarity_id": 2,
        "quantity": 1,
        "team_id": 30,
        "can_sell": "true",
    }


def _time_till_daily_reset_str(now_utc=None):
    now = now_utc or datetime.datetime.now(datetime.timezone.utc)
    next_reset = (now + datetime.timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    rem_secs = max(60, int((next_reset - now).total_seconds()))
    hours = rem_secs // 3600
    mins = (rem_secs % 3600) // 60
    return f"{hours} HRS {mins} MINS" if hours > 0 else f"{mins} MINS"


def check_daily_login_xml(profile, roster_players=None, catalog_items=None, today_str=None):
    """Build mlb_login.check_daily response (func_001EF4F8 / DailyLogin_HasRewards)."""
    today = today_str or datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
    dl = profile.data.setdefault("daily_login", default_daily_login())
    reset_str = _time_till_daily_reset_str()
    if dl.get("last_claim_date") == today:
        stamps = max(0, min(9, int(dl.get("stamps", 0))))
        stamp_index = max(0, min(8, stamps - 1))
        return (
            elem("login_data", {
                "is_first_login": "false",
                "is_daily_login": "false",
                "stamps": stamps,
                "stamp_count": stamps,
                "login_stamp_index": stamp_index,
                "time_till_daily_reset": reset_str,
                "reward_pack_texture_name": "16_standardpack",
                "loyalty_reward_tab": 0,
                "consecutive_days": stamps,
                "daily_logins": stamps,
                "login_count": int(dl.get("total_claims", 0)),
                "streak": stamps,
                "max_stamps": 9,
            })
            + elem("items", {"count": 0})
        )

    stamps = (max(0, int(dl.get("stamps", 0))) % 9) + 1
    stamp_index = max(0, min(8, stamps - 1))
    dl["stamps"] = stamps
    dl["last_claim_date"] = today
    dl["total_claims"] = int(dl.get("total_claims", 0)) + 1
    dl["first_login_claimed"] = True

    if roster_players:
        card = _roll_real_pack_cards(roster_players, mode="standard", count=1)[0]
    else:
        next_id = int(profile.data.get("next_item_id", 5000))
        card = default_pack_pool(next_id, mode="standard", count=1)[0]
        profile.data["next_item_id"] = next_id + 1
    profile._add_card_to_inventory(card)
    reward_nodes = [_player_xml(card, "item", _pack_item_reveal_attrs(card))]

    if stamps == 9:
        pack_entry = _grant_standard_pack(profile, 10081)
        pack_attrs = _pack_item_attrs(pack_entry)
        pack_attrs["team_id"] = 30
        pack_attrs["rarity_id"] = 2
        reward_nodes.append(elem("item", pack_attrs))

    profile.save()
    return (
        elem("login_data", {
            "is_first_login": "false",
            "is_daily_login": "true",
            "stamps": stamps,
            "stamp_count": stamps,
            "login_stamp_index": stamp_index,
            "time_till_daily_reset": reset_str,
            "reward_pack_texture_name": "16_standardpack",
            "loyalty_reward_tab": 0,
            "consecutive_days": stamps,
            "daily_logins": stamps,
            "login_count": int(dl["total_claims"]),
            "streak": stamps,
            "max_stamps": 9,
        })
        + elem("items", {"count": len(reward_nodes)}, "".join(reward_nodes))
    )


def check_for_rewards_xml(profile):
    """Drain profile.data['pending_rewards'] for inventory.check_for_rewards (func_001F9100)."""
    pending = profile.data.get("pending_rewards")
    if not isinstance(pending, list) or not pending:
        return elem("items", {"count": 0})
    nodes = []
    for entry in pending:
        if not isinstance(entry, dict):
            continue
        etype = int(entry.get("type_id", 0))
        already_granted = bool(entry.get("granted", False))
        if etype == 0:
            if not already_granted:
                profile._add_card_to_inventory(entry)
            nodes.append(_player_xml(entry, "item", _pack_item_reveal_attrs(entry)))
        elif etype in (1, 2, 3):
            if not already_granted:
                owned_items = profile.data.setdefault("items", {})
                iid_s = str(int(entry.get("id", entry.get("item_id", 0))))
                if iid_s in owned_items:
                    owned_items[iid_s]["quantity"] = int(owned_items[iid_s].get("quantity", 1)) + int(entry.get("quantity", 1))
                else:
                    stored = copy.copy(entry)
                    stored["quantity"] = int(entry.get("quantity", 1))
                    owned_items[iid_s] = stored
            nodes.append(elem("item", _catalog_item_xml_attrs(entry, int(entry.get("quantity", 1)))))
        elif etype == 4:
            pid = int(entry.get("id", entry.get("item_id", 10081)))
            if not already_granted:
                _grant_standard_pack(profile, pid)
            pack_attrs = _pack_item_attrs(entry)
            pack_attrs.setdefault("team_id", 30)
            nodes.append(elem("item", pack_attrs))
    profile.data["pending_rewards"] = []
    profile.save()
    return elem("items", {"count": len(nodes)}, "".join(nodes))


def _sync_squad_pitcher_energy(profile):
    pe = profile.data.get("pitcher_rotation_energy") or {}
    inv = profile.data.get("inventory") or {}
    squad = profile.data.get("squad") or {}
    for idx, cid in enumerate(squad.get("starters", [])[:5]):
        card = inv.get(str(cid))
        if isinstance(card, dict):
            card["energy"] = max(0, min(100, bounded_int(pe.get(f"sp_slot_{idx + 1}", 100), 100, minimum=0, maximum=100)))
    for idx, cid in enumerate(squad.get("relief", [])[:7]):
        card = inv.get(str(cid))
        if isinstance(card, dict):
            e_key = "closer_slot_1" if idx == 6 else f"releiver_slot_{idx + 1}"
            card["energy"] = max(0, min(100, bounded_int(pe.get(e_key, 100), 100, minimum=0, maximum=100)))


def update_pitcher_rotation_energy(profile, params, *, save=True):
    """Update pitcher rotation energy slots from pitcher_rotation_energy.update or post_stats."""
    if not params:
        return False
    pe = profile.data.setdefault("pitcher_rotation_energy", default_pitcher_rotation_energy())
    updated = False
    for key in _PITCHER_ENERGY_KEYS:
        candidates = (key, f"energy[{key}]")
        if key.startswith("releiver_slot_"):
            alt = "reliever_slot_" + key[len("releiver_slot_"):]
            candidates = (key, f"energy[{key}]", alt, f"energy[{alt}]")
        raw_val = None
        for ck in candidates:
            if ck in params and str(params[ck]).strip() != "":
                raw_val = params[ck]
                break
        if raw_val is not None:
            pe[key] = bounded_int(raw_val, pe.get(key, 100), minimum=0, maximum=100)
            updated = True
    if updated:
        _sync_squad_pitcher_energy(profile)
        if save:
            profile.save()
    return updated


def pitcher_rotation_energy_xml(profile):
    """Serialize <pitcher_rotation sp_slot_1..5 releiver_slot_1..7 closer_slot_1> (func_000B2A54)."""
    pe = profile.data.setdefault("pitcher_rotation_energy", default_pitcher_rotation_energy())
    attrs = {
        key: bounded_int(pe.get(key, 100), 100, minimum=0, maximum=100)
        for key in _PITCHER_ENERGY_KEYS
    }
    return elem("pitcher_rotation", attrs)
