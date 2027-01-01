"""MLB 16: The Show (BCUS01089) Diamond Dynasty extensions.

Handles all new and changed MLB 16 DD routes cleanly outside the shared MLB 15
dd.py core:
  - Show Shop (show_shop_product.*)
  - Card Collection & Quick Sell (inventory.view_collection, inventory.quick_sell, item.view_player)
  - Unified game create/view/details & history (mlb_game.*, player_archive.history, player.deserter*)
  - Captains & Ticket Counter (faction.view, faction.view_store, faction.purchase_product)
  - Missions (mlb_quest.view, mlb_quest.advance, mlb_quest.complete)
  - Conquest hex map (arena_quests.*)
  - Battle Royale / Gauntlet (arena_gauntlet.*, arena_squad.view_picks/pick_card/view_rewards/delete_gauntlet)
  - Additional MLB 16 DD/profile/announcement routes
"""

import datetime
import json
import random
import time
import xml.etree.ElementTree as ET

from xml_proto import bounded_int, elem

# ---------------------------------------------------------------------------
# Quick-sell values per MLB 16 rarity (0..4)
# ---------------------------------------------------------------------------
QUICK_SELL_VALUES = {
    0: 5,     # Common
    1: 25,    # Bronze
    2: 100,   # Silver
    3: 1000,  # Gold
    4: 5000,  # Diamond
}

# ---------------------------------------------------------------------------
# Show Shop (replaces dlc_item.*)
# ---------------------------------------------------------------------------
SHOW_SHOP_PRODUCTS = (
    {
        "id": 10081,
        "product_id": 10081,
        "pack_id": 10081,
        "pack_type": "standard",
        "name": "Standard Pack",
        "description": "6 player cards and 2 items (equipment, stadiums, or sponsorships).",
        "product_enum": 400,
        "product_enum_value": 10081,
        "psn_product_id": "PACKSTD",
        "display_value": "1 Pack",
        "display_cost": "1,000",
        "cost": 1000,
        "uses": 0,
        "texture_name": "16_standardpack",
        "count": 1,
    },
    {
        "id": 10142,
        "product_id": 10142,
        "pack_id": 10142,
        "pack_type": "position",
        "name": "Position Players Pack",
        "description": "6 position players with boosted odds for Silver and Gold hitters.",
        "product_enum": 400,
        "product_enum_value": 10142,
        "psn_product_id": "PACKPOS",
        "display_value": "1 Pack",
        "display_cost": "1,500",
        "cost": 1500,
        "uses": 0,
        "texture_name": "16_positionpack",
        "count": 1,
    },
    {
        "id": 10143,
        "product_id": 10143,
        "pack_id": 10143,
        "pack_type": "pitcher",
        "name": "Pitchers Pack",
        "description": "6 pitchers with boosted odds for Silver and Gold arms.",
        "product_enum": 400,
        "product_enum_value": 10143,
        "psn_product_id": "PACKPIT",
        "display_value": "1 Pack",
        "display_cost": "1,500",
        "cost": 1500,
        "uses": 0,
        "texture_name": "16_pitcherspack",
        "count": 1,
    },
    {
        "id": 10084,
        "product_id": 10084,
        "pack_id": 10081,
        "pack_type": "standard",
        "name": "10-Pack Bundle",
        "description": "10 Standard Packs plus a guaranteed Silver or better player topper.",
        "product_enum": 400,
        "product_enum_value": 10084,
        "psn_product_id": "PACK10",
        "display_value": "10 Packs",
        "display_cost": "10,000",
        "cost": 10000,
        "uses": 0,
        "texture_name": "16_box_10packs",
        "count": 10,
    },
    {
        "id": 10085,
        "product_id": 10085,
        "pack_id": 10081,
        "pack_type": "standard",
        "name": "20-Pack Bundle",
        "description": "20 Standard Packs for building your Diamond Dynasty squad.",
        "product_enum": 400,
        "product_enum_value": 10085,
        "psn_product_id": "PACK20",
        "display_value": "20 Packs",
        "display_cost": "20,000",
        "cost": 20000,
        "uses": 0,
        "texture_name": "16_box_20packs",
        "count": 20,
    },
    {
        "id": 10086,
        "product_id": 10086,
        "pack_id": 10086,
        "pack_type": "legend",
        "name": "Bases Loaded Pack",
        "description": "Premium pack featuring boosted odds for Diamond and Legend Series cards.",
        "product_enum": 400,
        "product_enum_value": 10086,
        "psn_product_id": "PACKLEG",
        "display_value": "1 Pack",
        "display_cost": "5,000",
        "cost": 5000,
        "uses": 0,
        "texture_name": "16_standardpack",
        "count": 1,
    },
)

SHOW_SHOP_FRAN_PRODUCTS = (
    {
        "id": 10016,
        "name": "Franchise Budget Increase",
        "cost": 1000,
        "display_cost": "1,000",
        "display_value": "4 Mil",
        "psn_product_id": "FRAN20",
        "texture_name": "gmlogo_franchise",
        "description": "Franchise Budget is used to pay your players contracts. Bonus Budget means more to spend on free agents, contract extentions, contract renewals, and financial leeway to make blockbuster trades.",
        "product_enum": 200,
        "product_enum_value": 4000000,
        "uses": 0,
    },
    {
        "id": 10017,
        "name": "Franchise Budget Increase",
        "cost": 5500,
        "display_cost": "5,500",
        "display_value": "22 Mil",
        "psn_product_id": "FRA120",
        "texture_name": "gmlogo_franchise",
        "description": "Franchise Budget is used to pay your players contracts. Bonus Budget means more to spend on free agents, contract extentions, contract renewals, and financial leeway to make blockbuster trades.",
        "product_enum": 200,
        "product_enum_value": 22000000,
        "uses": 0,
    },
    {
        "id": 10018,
        "name": "Franchise Budget Increase",
        "cost": 12000,
        "display_cost": "12,000",
        "display_value": "48 Mil",
        "psn_product_id": "FRA250",
        "texture_name": "gmlogo_franchise",
        "description": "Franchise Budget is used to pay your players contracts. Bonus Budget means more to spend on free agents, contract extentions, contract renewals, and financial leeway to make blockbuster trades.",
        "product_enum": 200,
        "product_enum_value": 48000000,
        "uses": 0,
    },
)

SHOW_SHOP_RTTS_PRODUCTS = (
    {
        "id": 10002,
        "name": "Road to the Show Training Points",
        "cost": 1000,
        "display_cost": "1,000",
        "display_value": "1,000",
        "psn_product_id": "RTTS1K",
        "texture_name": "gmlogo_roadshow",
        "description": "Road to the Show Training Points are used to increase your player's attributes. Visit the Training screen to allocate your points and execute the training of your choice.",
        "product_enum": 100,
        "product_enum_value": 1000,
        "uses": 0,
    },
    {
        "id": 10004,
        "name": "Road to the Show Training Points",
        "cost": 5500,
        "display_cost": "5,500",
        "display_value": "5,500",
        "psn_product_id": "RTTS6K",
        "texture_name": "gmlogo_roadshow",
        "description": "Road to the Show Training Points are used to increase your player's attributes. Visit the Training screen to allocate your points and execute the training of your choice.",
        "product_enum": 100,
        "product_enum_value": 5500,
        "uses": 0,
    },
    {
        "id": 10005,
        "name": "Road to the Show Training Points",
        "cost": 12000,
        "display_cost": "12,000",
        "display_value": "12,000",
        "psn_product_id": "RTTS12K",
        "texture_name": "gmlogo_roadshow",
        "description": "Road to the Show Training Points are used to increase your player's attributes. Visit the Training screen to allocate your points and execute the training of your choice.",
        "product_enum": 100,
        "product_enum_value": 12000,
        "uses": 0,
    },
    {
        "id": 10019,
        "name": "Road to the Show Heal Injury",
        "cost": 1000,
        "display_cost": "1,000",
        "display_value": "1",
        "psn_product_id": "HEAL01",
        "texture_name": "gmlogo_roadshow",
        "description": "Road to the Show Heal Injury uses advanced medicine from the future to get your player right back in the action. NOTE: Usage of advanced medicine from the future has not yet been outlined in the MLB rulebook.",
        "product_enum": 101,
        "product_enum_value": 0,
        "uses": 0,
    },
    {
        "id": 10020,
        "name": "RTTS 2x Boost for Position Player",
        "cost": 1000,
        "display_cost": "1,000",
        "display_value": "20 Games",
        "psn_product_id": "TRPS2X",
        "texture_name": "gmlogo_roadshow",
        "description": "RTTS 2x Boost will double your performance based training point earnings for a duration.",
        "product_enum": 102,
        "product_enum_value": 20,
        "uses": 0,
    },
    {
        "id": 10021,
        "name": "RTTS 2x Boost for Position Player",
        "cost": 5500,
        "display_cost": "5,500",
        "display_value": "120 games",
        "psn_product_id": "TRPS4X",
        "texture_name": "gmlogo_roadshow",
        "description": "RTTS 2x Boost will double your performance based training point earnings for a duration.",
        "product_enum": 102,
        "product_enum_value": 120,
        "uses": 0,
    },
    {
        "id": 10022,
        "name": "RTTS 2x Boost for Pitcher",
        "cost": 1000,
        "display_cost": "1,000",
        "display_value": "25 innings",
        "psn_product_id": "TRPT2X",
        "texture_name": "gmlogo_roadshow",
        "description": "RTTS 2x Boost will double your performance based training point earnings for a duration.",
        "product_enum": 103,
        "product_enum_value": 25,
        "uses": 0,
    },
    {
        "id": 10023,
        "name": "RTTS 2x Boost for Pitcher",
        "cost": 5500,
        "display_cost": "5,500",
        "display_value": "150 innings",
        "psn_product_id": "TRPT4X",
        "texture_name": "gmlogo_roadshow",
        "description": "RTTS 2x Boost will double your performance based training point earnings for a duration.",
        "product_enum": 103,
        "product_enum_value": 150,
        "uses": 0,
    },
)

SHOW_SHOP_ALL_BY_ID = {
    int(p["id"]): p
    for p in (*SHOW_SHOP_PRODUCTS, *SHOW_SHOP_FRAN_PRODUCTS, *SHOW_SHOP_RTTS_PRODUCTS)
}


def _product_xml(p):
    return elem("product", {
        "id": int(p["id"]),
        "name": p["name"],
        "cost": int(p["cost"]),
        "display_cost": p["display_cost"],
        "display_value": p["display_value"],
        "psn_product_id": p["psn_product_id"],
        "texture_name": p["texture_name"],
        "description": p["description"],
        "product_enum": int(p["product_enum"]),
        "product_enum_value": int(p["product_enum_value"]),
        "uses": int(p.get("uses", 0)),
    })

# ---------------------------------------------------------------------------
# Captains / Factions (MLB 16 Ticket Counter)
# ---------------------------------------------------------------------------
MLB16_CAPTAINS = (
    {
        "faction_id": 1,
        "faction_index": 0,
        "name": "Josh Donaldson",
        "team_id": 4,
        "description": "Earn bonus XP with Clutch (75+) players.",
        "mission_name": "Clutch Hitters",
        "mission_description": "Play innings with Clutch (75+) players on your Diamond Dynasty squad.",
        "mission_target": 100,
        "mission_reward_tickets": 25,
    },
    {
        "faction_id": 2,
        "faction_index": 1,
        "name": "Jacob deGrom",
        "team_id": 18,
        "description": "Earn bonus XP with MLB players 26 or younger.",
        "mission_name": "Young Guns",
        "mission_description": "Play innings with MLB players age 26 or younger.",
        "mission_target": 100,
        "mission_reward_tickets": 25,
    },
    {
        "faction_id": 3,
        "faction_index": 2,
        "name": "Jose Altuve",
        "team_id": 14,
        "description": "Earn bonus XP with players 5'10\" or shorter.",
        "mission_name": "Small Ball",
        "mission_description": "Play innings with players 5'10\" or shorter.",
        "mission_target": 100,
        "mission_reward_tickets": 25,
    },
    {
        "faction_id": 4,
        "faction_index": 3,
        "name": "Anthony Rizzo",
        "team_id": 20,
        "description": "Earn bonus XP with NL Central players.",
        "mission_name": "NL Central Stars",
        "mission_description": "Play innings with NL Central players on your squad.",
        "mission_target": 100,
        "mission_reward_tickets": 25,
    },
    {
        "faction_id": 5,
        "faction_index": 4,
        "name": "Eric Hosmer",
        "team_id": 8,
        "description": "Earn bonus XP with players from the AL Central or West.",
        "mission_name": "AL Central & West",
        "mission_description": "Play innings with AL Central or AL West players.",
        "mission_target": 100,
        "mission_reward_tickets": 25,
    },
    {
        "faction_id": 6,
        "faction_index": 5,
        "name": "David Ortiz",
        "team_id": 1,
        "description": "Earn bonus XP with Power hitters and AL East players.",
        "mission_name": "Power & AL East",
        "mission_description": "Play innings with Power hitters and AL East players.",
        "mission_target": 100,
        "mission_reward_tickets": 25,
    },
)

_MLB_TEAM_SHORT = (
    "BAL", "BOS", "NYY", "TB", "TOR", "CWS", "CLE", "DET", "KC", "MIN",
    "LAA", "OAK", "SEA", "TEX", "HOU", "ATL", "MIA", "WSH", "NYM", "PHI",
    "CHC", "CIN", "MIL", "PIT", "STL", "ARI", "COL", "LAD", "SD", "SF",
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _now_iso():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _truthy(val):
    if isinstance(val, bool):
        return val
    return str(val or "").strip().lower() in ("1", "true", "yes", "on")


def _bool_str(val):
    return "true" if val else "false"


def _next_id(profile):
    nid = int(profile.data.get("next_item_id", 5000))
    profile.data["next_item_id"] = nid + 1
    return nid


def _add_stubs(profile, amount):
    wallet = profile.data.setdefault("wallet", {})
    wallet["stubs"] = int(wallet.get("stubs", profile.stubs)) + int(amount)


def _add_tickets(profile, amount):
    wallet = profile.data.setdefault("wallet", {})
    wallet["tickets"] = int(wallet.get("tickets", profile.tickets)) + int(amount)


def _add_pack_to_profile(profile, pack_def, qty=1):
    packs = profile.data.setdefault("packs", [])
    pid = int(pack_def["pack_id"])
    inc = max(1, int(qty))
    existing = next((p for p in packs if int(p.get("id", 0)) == pid), None)
    if existing is not None:
        existing["quantity"] = int(existing.get("quantity", 0)) + inc
    else:
        packs.append({
            "id": pid,
            "pack_id": pid,
            "item_id": pid,
            "type_id": 4,
            "name": pack_def["name"],
            "description": pack_def["description"],
            "texture_name": pack_def["texture_name"],
            "pack_type": pack_def["pack_type"],
            "type": 1,
            "cost": int(pack_def["cost"]),
            "price": int(pack_def["cost"]),
            "quantity": inc,
        })


def _quick_sell_value(card_or_item):
    rarity = min(4, max(0, int(card_or_item.get("rarity_id", 0) or 0)))
    return QUICK_SELL_VALUES.get(rarity, 25)


def _grant_player_card(profile, card_src):
    if not card_src:
        return None
    inv = profile.data.setdefault("inventory", {})
    cid = int(card_src.get("id", card_src.get("roster_player_id", _next_id(profile))))
    if str(cid) in inv:
        entry = inv[str(cid)]
        entry["quantity"] = int(entry.get("quantity", 1)) + 1
        return entry
    entry = dict(card_src)
    entry["id"] = cid
    entry["item_id"] = cid
    entry["roster_player_id"] = int(card_src.get("roster_player_id", cid))
    entry["type_id"] = 0
    entry["quantity"] = 1
    entry["rarity_id"] = min(4, max(0, int(entry.get("rarity_id", 0))))
    entry["series_id"] = int(entry.get("series_id", 10003 if entry.get("i_am_legend") else 1337))
    inv[str(cid)] = entry
    return entry


def _captain_qualifying_count(profile, faction_id):
    """Count qualifying players in the active starting lineup + top SP."""
    inv = profile.data.get("inventory") or {}
    squad = profile.data.get("squad") or {}
    raw_ids = list(squad.get("lineup") or []) + list((squad.get("rotation") or [])[:1])
    seen = set()
    squad_cards = []
    for raw_id in raw_ids:
        try:
            cid = int(raw_id)
        except (TypeError, ValueError):
            continue
        if cid in seen or cid <= 0:
            continue
        card = inv.get(str(cid))
        if isinstance(card, dict):
            seen.add(cid)
            squad_cards.append(card)
    if not squad_cards:
        return 1

    fid = int(faction_id or 1)
    count = 0
    for c in squad_cards:
        team_id = int(c.get("team_id", c.get("mlb_team_id", -1)))
        if fid == 1:
            # Josh Donaldson — Clutch Hitters (Clutch 75+)
            ok = max(int(c.get("batting_clutch", 0)), int(c.get("pitching_clutch", 0))) >= 75
        elif fid == 2:
            # Jacob deGrom — Young Guns (age 26 or younger)
            if "age" in c and c.get("age") is not None:
                ok = int(c["age"]) <= 26
            else:
                ok = (not c.get("i_am_legend")) and int(c.get("potential", 75)) >= 80
        elif fid == 3:
            # Jose Altuve — Small Ball (5'10" or shorter)
            if "height" in c and c.get("height") is not None:
                ok = int(c["height"]) <= 70
            else:
                ok = (
                    int(c.get("speed", 0)) >= 65
                    or max(int(c.get("contact_left", 0)), int(c.get("contact_right", 0))) >= 70
                )
        elif fid == 4:
            # Anthony Rizzo — NL Central Stars
            ok = team_id in {20, 21, 22, 23, 24}
        elif fid == 5:
            # Eric Hosmer — AL Central & West
            ok = team_id in {5, 6, 7, 8, 9, 10, 11, 12, 13, 14}
        elif fid == 6:
            # David Ortiz — Power & AL East
            ok = (
                max(int(c.get("power_left", 0)), int(c.get("power_right", 0))) >= 70
                or team_id in {0, 1, 2, 3, 4}
            )
        else:
            ok = False
        if ok:
            count += 1
    return count


def _advance_captain_mission(profile, innings=9):
    fstate = _ensure_factions_state(profile)
    active_id = max(1, min(len(MLB16_CAPTAINS), int(fstate.get("active_faction_id", 1))))
    cmeta = MLB16_CAPTAINS[active_id - 1]
    cstate = fstate["captains"][str(active_id)]
    gain = max(0, _captain_qualifying_count(profile, active_id)) * max(1, int(innings))
    cstate["mission_progress"] = int(cstate.get("mission_progress", 0)) + gain
    target = max(1, int(cmeta["mission_target"]))
    while cstate["mission_progress"] >= target:
        cstate["mission_progress"] -= target
        cstate["mission_completed"] = int(cstate.get("mission_completed", 0)) + 1
        _award_captain_xp(
            profile,
            xp_gain=250,
            ticket_gain=int(cmeta["mission_reward_tickets"]),
        )


# Exact 51-entry cumulative XP threshold table extracted from EBOOT.elf (0x01136104)
# Used by func_0077E148 -> func_007790F8 on universal_profile.update / update_lite.
MLB16_XP_THRESHOLDS = (
    0, 500, 2500, 4500, 6500, 8500, 10500, 12500, 15135, 19905,
    25502, 31977, 39375, 47742, 57122, 67558, 79092, 91765, 105615, 120683,
    137006, 154621, 173565, 193873, 215582, 238726, 263339, 289454, 317106, 346326,
    377146, 409600, 443717, 479529, 517067, 556360, 597440, 640335, 685074, 731688,
    780203, 830650, 883055, 937447, 993853, 1052301, 1112818, 1175431, 1240165, 1307049,
    1376107,
)


def _xp_level_stats(total_xp):
    """Return (level, level_prog, cur_level_xp, next_level_xp) matching EBOOT func_007790F8."""
    xp = max(0, int(total_xp or 0))
    level = 0
    for idx, thresh in enumerate(MLB16_XP_THRESHOLDS):
        if xp >= thresh:
            level = idx
        else:
            break
    if level >= len(MLB16_XP_THRESHOLDS) - 1:
        return (50, 100, 0, 0)
    base = MLB16_XP_THRESHOLDS[level]
    nxt = MLB16_XP_THRESHOLDS[level + 1]
    span = max(1, nxt - base)
    in_lvl = xp - base
    prog = min(99, int((in_lvl * 100) // span))
    return (level, prog, in_lvl, span)


def _award_profile_xp(profile, xp_gain=0):
    gain = max(0, int(xp_gain))
    if gain > 0:
        profile.data["profile_xp"] = max(0, int(profile.data.get("profile_xp", 0))) + gain


def _award_captain_xp(profile, xp_gain=250, ticket_gain=25):
    fstate = _ensure_factions_state(profile)
    active_id = int(fstate.get("active_faction_id", 1))
    cap = fstate["captains"].get(str(active_id))
    gain = max(0, int(xp_gain))
    if cap is not None:
        cap["xp"] = max(0, int(cap.get("xp", 0))) + gain
        lvl, prog, _cur, _span = _xp_level_stats(cap["xp"])
        cap["level"] = lvl
        cap["level_prog"] = prog
    _award_profile_xp(profile, gain)
    _add_tickets(profile, ticket_gain)


# ---------------------------------------------------------------------------
# Factions / Captains persistent state
# ---------------------------------------------------------------------------
def _ensure_factions_state(profile):
    st = profile.data.get("factions")
    if not isinstance(st, dict) or not isinstance(st.get("captains"), dict):
        st = {
            "active_faction_id": 1,
            "captains": {
                str(c["faction_id"]): {
                    "faction_id": c["faction_id"],
                    "level": 0,
                    "xp": 0,
                    "level_prog": 0,
                    "mission_progress": 0,
                    "mission_completed": 0,
                }
                for c in MLB16_CAPTAINS
            },
        }
        profile.data["factions"] = st
    else:
        for c in MLB16_CAPTAINS:
            cap = st["captains"].setdefault(
                str(c["faction_id"]),
                {
                    "faction_id": c["faction_id"],
                    "level": 0,
                    "xp": 0,
                    "level_prog": 0,
                    "mission_progress": 0,
                    "mission_completed": 0,
                },
            )
            cap.setdefault("mission_progress", 0)
            cap.setdefault("mission_completed", 0)
            cxp = max(0, int(cap.get("xp", 0)))
            lvl, prog, _cur, _span = _xp_level_stats(cxp)
            cap["xp"] = cxp
            cap["level"] = lvl
            cap["level_prog"] = prog
    return st


def _build_captain_store_products(faction_id, roster_players=None):
    week_sec = 7 * 86400
    exp_rem = week_sec - (int(time.time()) % week_sec)
    if exp_rem < 3600:
        exp_rem += week_sec
    all_players = list(roster_players or [])
    all_players.sort(key=lambda p: (-int(p.get("ovr", 0)), int(p.get("roster_player_id", 0))))
    fid = max(1, min(6, int(faction_id or 1)))
    products = []

    if all_players:
        bronzes = [p for p in all_players if 68 <= int(p.get("ovr", 0)) < 78] or all_players
        silvers = [p for p in all_players if 78 <= int(p.get("ovr", 0)) < 85] or all_players
        golds_lo = [p for p in all_players if 85 <= int(p.get("ovr", 0)) < 89] or all_players
        golds_hi = [p for p in all_players if 89 <= int(p.get("ovr", 0)) < 93] or all_players
        diamonds_lo = [p for p in all_players if 93 <= int(p.get("ovr", 0)) < 96] or all_players
        diamonds_hi = [p for p in all_players if int(p.get("ovr", 0)) >= 96] or diamonds_lo

        tier_specs = (
            (bronzes, 100, 0, 5),
            (silvers, 250, 0, 3),
            (golds_lo, 500, 10, 2),
            (golds_hi, 750, 20, 4),
            (diamonds_lo, 1250, 30, 1),
            (diamonds_hi, 2300, 40, 1),
        )
        used_ids = set()
        for idx, (tier_pool, cost, req_lvl, step) in enumerate(tier_specs, start=1):
            pick = None
            start_i = ((fid - 1) * step) % len(tier_pool)
            for off in range(len(tier_pool)):
                cand = tier_pool[(start_i + off) % len(tier_pool)]
                cid = int(cand.get("roster_player_id", cand.get("id", 0)))
                if cid not in used_ids:
                    pick = cand
                    used_ids.add(cid)
                    break
            if pick is None:
                pick = tier_pool[start_i]
            prod_id = fid * 100 + idx
            rpid = int(pick.get("roster_player_id", pick.get("id", 0)))
            products.append({
                "id": rpid,
                "faction_product_id": prod_id,
                "product_id": prod_id,
                "faction_id": fid,
                "type_id": 0,
                "item_id": rpid,
                "name": pick.get("name", f"{pick.get('first_name', '')} {pick.get('last_name', '')}").strip(),
                "description": f"{pick.get('display_position', pick.get('position', ''))} ({pick.get('ovr', 80)} OVR) - Captain Level {req_lvl}",
                "cost": cost,
                "product_display_cost": f"{cost:,}",
                "product_currency_type_id": 1,  # Tickets
                "product_rank": req_lvl,
                "required_level": req_lvl,
                "rarity_id": min(4, max(0, int(pick.get("rarity_id", 2)))),
                "product_expires_at": exp_rem,
                "card": pick,
            })
    else:
        prod_id = fid * 100 + 1
        products.append({
            "id": 10081,
            "faction_product_id": prod_id,
            "product_id": prod_id,
            "faction_id": fid,
            "type_id": 4,
            "item_id": 10081,
            "name": "Standard Pack",
            "description": "Redeem Tickets for a Standard Pack (6 players + 2 items).",
            "cost": 50,
            "product_display_cost": "50",
            "product_currency_type_id": 1,
            "product_rank": 0,
            "required_level": 0,
            "rarity_id": 2,
            "texture_name": "16_standardpack",
            "product_expires_at": exp_rem,
            "card": None,
        })
    return products


def _faction_view_xml(profile, params=None):
    st = _ensure_factions_state(profile)
    req_fid = bounded_int((params or {}).get("faction_id", 0), 0)
    old_fid = int(st.get("active_faction_id", 1))
    if 1 <= req_fid <= len(MLB16_CAPTAINS) and req_fid != old_fid:
        st["active_faction_id"] = req_fid
        profile.save()
    active_fid = int(st.get("active_faction_id", 1))
    rows = []
    for c in MLB16_CAPTAINS:
        fid = c["faction_id"]
        cstate = st["captains"][str(fid)]
        rows.append(elem("faction", {
            "id": fid,
            "faction_id": fid,
            "faction_index": int(c["faction_index"]),
            "name": c["name"],
            "description": c["description"],
            "team_id": c["team_id"],
            "level": int(cstate["level"]),
            "xp": int(cstate["xp"]),
            "level_prog": int(cstate["level_prog"]),
            "is_current": _bool_str(fid == active_fid),
            "tickets": int(profile.tickets),
        }))
    return elem("factions", {
        "count": len(rows),
        "active_faction_id": active_fid,
        "old_faction": old_fid,
        "new_faction": active_fid,
        "tickets": int(profile.tickets),
    }, "".join(rows))


def _faction_store_xml(profile, params=None, roster_players=None):
    from dd import _card_ui_attrs, _player_xml

    st = _ensure_factions_state(profile)
    fid = bounded_int((params or {}).get("faction_id", st.get("active_faction_id", 1)), st.get("active_faction_id", 1))
    fid = max(1, min(len(MLB16_CAPTAINS), fid))
    cmeta = MLB16_CAPTAINS[fid - 1]
    cstate = st["captains"][str(fid)]
    cap_level = int(cstate.get("level", 1))
    products = _build_captain_store_products(fid, roster_players)
    prod_parts = []
    for p in products:
        is_locked = 0 if cap_level >= int(p["product_rank"]) else 1
        store_attrs = {
            "id": int(p["item_id"]),
            "item_id": int(p["item_id"]),
            "type_id": int(p["type_id"]),
            "product_id": int(p["product_id"]),
            "faction_product_id": int(p["faction_product_id"]),
            "faction_id": int(p["faction_id"]),
            "cost": int(p["cost"]),
            "product_display_cost": str(p["product_display_cost"]),
            "product_currency_type_id": 1,
            "product_rank": int(p["product_rank"]),
            "required_level": int(p["required_level"]),
            "product_is_locked": is_locked,
            "product_expires_at": int(p["product_expires_at"]),
        }
        card = p.get("card")
        if card is not None:
            rpid = int(card.get("roster_player_id", card.get("id", p["item_id"])))
            ui_attrs = _card_ui_attrs(card)
            merged_extra = dict(ui_attrs)
            merged_extra.update(store_attrs)
            merged_extra["id"] = rpid
            merged_extra["item_id"] = rpid
            merged_extra["roster_player_id"] = rpid
            merged_extra["type_id"] = 0
            merged_extra["series_id"] = int(card.get("series_id", 10003 if card.get("i_am_legend") else 1337))
            if ui_attrs.get("actionshot_handle"):
                merged_extra["has_actionshot"] = "true"
            prod_parts.append(_player_xml(card, "product", merged_extra))
        else:
            store_attrs["name"] = p["name"]
            store_attrs["description"] = p["description"]
            store_attrs["rarity_id"] = int(p["rarity_id"])
            store_attrs["texture_name"] = p.get("texture_name", "16_standardpack")
            prod_parts.append(elem("product", store_attrs))

    mission_el = elem("mission", {
        "name": cmeta["mission_name"],
        "description": cmeta["mission_description"],
        "progress": int(cstate.get("mission_progress", 0)),
        "progress_max": int(cmeta["mission_target"]),
        "reward_tickets_amount": int(cmeta["mission_reward_tickets"]),
        "completed": int(cstate.get("mission_completed", 0)),
        # ol_Captains binds "COMPLETED ^d0^ TIMES" to attribute hash 0xd9636714 (func_0097AEC0).
        "total_achived": int(cstate.get("mission_completed", 0)),
    })
    products_el = elem("products", {"count": len(products)}, "".join(prod_parts))
    return elem("faction", {
        "id": fid,
        "faction_id": fid,
        "faction_index": int(cmeta["faction_index"]),
        "name": cmeta["name"],
        "level": cap_level,
        "xp": int(cstate["xp"]),
        "level_prog": int(cstate["level_prog"]),
        "tickets": int(profile.tickets),
    }, mission_el + products_el)


def _faction_purchase_xml(profile, params=None, roster_players=None):
    st = _ensure_factions_state(profile)
    p = params or {}
    fp_id = bounded_int(p.get("faction_product_id", p.get("product_id", 0)), 0)
    if "faction_id" not in p and 100 <= fp_id <= 699:
        fid = fp_id // 100
    else:
        fid = bounded_int(p.get("faction_id", st.get("active_faction_id", 1)), st.get("active_faction_id", 1))
    fid = max(1, min(len(MLB16_CAPTAINS), fid))
    products = _build_captain_store_products(fid, roster_players)
    prod = next((x for x in products if x["faction_product_id"] == fp_id or x["product_id"] == fp_id), products[0])
    cstate = st["captains"][str(fid)]
    cap_level = int(cstate.get("level", 1))
    req_level = int(prod.get("required_level", prod.get("product_rank", 0)))
    if cap_level < req_level:
        return (
            elem("purchase", {
                "status": "level_locked",
                "success": "false",
                "required_level": req_level,
                "level": cap_level,
            }),
            -1,
            f"Captain level {req_level} is required to purchase {prod['name']} (current level: {cap_level}).",
        )
    cost = int(prod["cost"])
    if int(profile.tickets) < cost:
        return (
            elem("purchase", {
                "status": "insufficient_tickets",
                "success": "false",
                "tickets": int(profile.tickets),
                "cost": cost,
            }),
            -1,
            f"Not enough tickets to purchase {prod['name']} (need {cost:,}, have {int(profile.tickets):,}).",
        )
    _add_tickets(profile, -cost)
    if prod["type_id"] == 4:
        _add_pack_to_profile(profile, SHOW_SHOP_PRODUCTS[0], qty=1)
    elif prod["card"] is not None:
        _grant_player_card(profile, prod["card"])
    profile.save()
    return elem("purchase", {
        "status": "ok",
        "success": "true",
        "faction_product_id": prod["faction_product_id"],
        "product_id": prod["product_id"],
        "name": prod["name"],
        "cost": cost,
        "tickets": int(profile.tickets),
        "stubs": int(profile.stubs),
    })


# ---------------------------------------------------------------------------
# Missions (mlb_quest.*)
# ---------------------------------------------------------------------------
_MISSION_GROUPS = (
    ("All", "ALL MISSIONS"),
    ("Starter", "STARTER"),
    ("Statistical", "STATISTICAL"),
    ("Collections", "COLLECTIONS"),
    ("Conquest", "CONQUEST"),
)

_MISSION_DEFS = (
    {
        "id": 1001, "group": "Starter", "rarity_id": 1,
        "name": "Create Your Dynasty", "short_label": "Create DD Team",
        "description": "Create your Diamond Dynasty team.",
        "target": 1, "reward_stubs": 500, "reward_tickets": 25, "reward_xp": 500,
    },
    {
        "id": 1002, "group": "Starter", "rarity_id": 1,
        "name": "First Victory", "short_label": "Win 1 DD Game",
        "description": "Win 1 Diamond Dynasty game.",
        "target": 1, "reward_stubs": 750, "reward_tickets": 40, "reward_xp": 750,
    },
    {
        "id": 1003, "group": "Starter", "rarity_id": 1,
        "name": "Pack Collector", "short_label": "Open 1 Pack",
        "description": "Open 1 item pack in Diamond Dynasty.",
        "target": 1, "reward_stubs": 250, "reward_tickets": 20, "reward_xp": 300,
    },
    {
        "id": 1004, "group": "Starter", "rarity_id": 2,
        "name": "Create Your Star", "short_label": "Create DD Player",
        "description": "Create your custom Diamond Dynasty player.",
        "target": 1, "reward_stubs": 1000, "reward_tickets": 50, "reward_xp": 750,
    },
    {
        "id": 2001, "group": "Statistical", "rarity_id": 3,
        "name": "Five-Win Streak", "short_label": "Win 5 DD Games",
        "description": "Win 5 Diamond Dynasty games.",
        "target": 5, "reward_stubs": 2500, "reward_tickets": 100, "reward_xp": 1500,
        "reward_card_ovr_min": 85, "reward_card_ovr_max": 89, "reward_card_index": 0,
    },
    {
        "id": 2002, "group": "Statistical", "rarity_id": 4,
        "name": "Dynasty Veteran", "short_label": "Play 10 DD Games",
        "description": "Play 10 Diamond Dynasty games.",
        "target": 10, "reward_stubs": 3000, "reward_tickets": 150, "reward_xp": 2000,
        "reward_card_ovr_min": 93, "reward_card_ovr_max": 99, "reward_card_index": 0,
    },
    {
        "id": 2003, "group": "Statistical", "rarity_id": 2,
        "name": "Run Producer", "short_label": "Score 25 Runs",
        "description": "Score 25 total runs in Diamond Dynasty games.",
        "target": 25, "reward_stubs": 1500, "reward_tickets": 60, "reward_xp": 1000,
    },
    {
        "id": 2004, "group": "Statistical", "rarity_id": 2,
        "name": "Hit Parade", "short_label": "Collect 50 Hits",
        "description": "Record 50 total hits in Diamond Dynasty games.",
        "target": 50, "reward_stubs": 1500, "reward_tickets": 60, "reward_xp": 1000,
    },
    {
        "id": 3001, "group": "Collections", "rarity_id": 2,
        "name": "Clubhouse Builder", "short_label": "Own 35 Cards",
        "description": "Own at least 35 player cards.",
        "target": 35, "reward_stubs": 1000, "reward_tickets": 50, "reward_xp": 1000,
    },
    {
        "id": 3002, "group": "Collections", "rarity_id": 3,
        "name": "50-Card Collection", "short_label": "Own 50 Cards",
        "description": "Own at least 50 player cards.",
        "target": 50, "reward_stubs": 2000, "reward_tickets": 100, "reward_xp": 1500,
        "reward_card_ovr_min": 86, "reward_card_ovr_max": 91, "reward_card_index": 2,
    },
    {
        "id": 3003, "group": "Collections", "rarity_id": 3,
        "name": "Team Collector", "short_label": "Claim 1 Team Set",
        "description": "Complete and claim 1 MLB team card collection.",
        "target": 1, "reward_stubs": 2500, "reward_tickets": 100, "reward_xp": 1500,
        "reward_card_ovr_min": 90, "reward_card_ovr_max": 95, "reward_card_index": 1,
    },
    {
        "id": 4001, "group": "Conquest", "rarity_id": 2,
        "name": "First Territory", "short_label": "Hold 5 Hexes",
        "description": "Control 5 Conquest territories.",
        "target": 5, "reward_stubs": 500, "reward_tickets": 40, "reward_xp": 500,
    },
    {
        "id": 4002, "group": "Conquest", "rarity_id": 3,
        "name": "Stronghold Conqueror", "short_label": "Take 3 Strongholds",
        "description": "Capture 3 MLB Conquest strongholds.",
        "target": 3, "reward_stubs": 2500, "reward_tickets": 125, "reward_xp": 2000,
        "reward_card_ovr_min": 88, "reward_card_ovr_max": 92, "reward_card_index": 3,
    },
    {
        "id": 4003, "group": "Conquest", "rarity_id": 4,
        "name": "Manifest Destiny", "short_label": "Take 10 Strongholds",
        "description": "Capture 10 MLB Conquest strongholds.",
        "target": 10, "reward_stubs": 5000, "reward_tickets": 250, "reward_xp": 3000,
        "reward_card_ovr_min": 94, "reward_card_ovr_max": 99, "reward_card_index": 2,
    },
)


def _mission_reward_card(mdef, roster_players=None):
    if "reward_card_ovr_min" not in mdef or not roster_players:
        return None
    all_players = list(roster_players)
    if not all_players:
        return None
    ovr_min = int(mdef["reward_card_ovr_min"])
    ovr_max = int(mdef.get("reward_card_ovr_max", 99))
    pool = [p for p in all_players if ovr_min <= int(p.get("ovr", 0)) <= ovr_max]
    if not pool:
        pool = all_players
    pool.sort(key=lambda p: (-int(p.get("ovr", 0)), int(p.get("roster_player_id", p.get("id", 0)))))
    idx = int(mdef.get("reward_card_index", 0)) % len(pool)
    return pool[idx]


def _mission_reward_xml(mdef, roster_players=None):
    from dd import _card_ui_attrs, _player_xml

    card = _mission_reward_card(mdef, roster_players)
    base_attrs = {
        "xp": int(mdef["reward_xp"]),
        "stubs": int(mdef["reward_stubs"]),
        "tickets": int(mdef["reward_tickets"]),
    }
    if card is not None:
        rpid = int(card.get("roster_player_id", card.get("id", 0)))
        ui_attrs = _card_ui_attrs(card)
        merged = dict(ui_attrs)
        merged.update(base_attrs)
        merged["display_index"] = 7
        merged["id"] = rpid
        merged["item_id"] = rpid
        merged["roster_player_id"] = rpid
        merged["type_id"] = 0
        merged["series_id"] = int(card.get("series_id", 10003 if card.get("i_am_legend") else 1337))
        if ui_attrs.get("actionshot_handle"):
            merged["has_actionshot"] = "true"
        return _player_xml(card, "reward", merged)
    base_attrs["display_index"] = 6
    return elem("reward", base_attrs)


def _mission_progress(profile, mdef):
    mid = mdef["id"]
    games = profile.data.get("games", []) or []
    wins = int(profile.data.get("wins", 0))
    inv_count = len(profile.data.get("inventory", {}) or {})
    if mid == 1001:
        return 1 if profile.has_team() else 0
    if mid == 1002:
        return wins
    if mid == 1003:
        return int(profile.data.get("packs_opened", 0))
    if mid == 1004:
        return 1 if profile.data.get("dd_player") else 0
    if mid == 2001:
        return wins
    if mid == 2002:
        return len(games)
    if mid == 2003:
        return sum(max(0, int(g.get("my_runs", 0) or 0)) for g in games)
    if mid == 2004:
        return sum(max(0, int(g.get("my_hits", 0) or 0)) for g in games)
    if mid in (3001, 3002):
        return inv_count
    if mid == 3003:
        return len(profile.data.get("collections_claimed", []) or [])
    if mid == 4001:
        cq = _ensure_conquest_state(profile)
        return sum(1 for h in cq["hexes"] if int(h.get("owner", _CONQUEST_EMPTY_OWNER)) == _CONQUEST_USER_OWNER)
    if mid in (4002, 4003):
        cq = _ensure_conquest_state(profile)
        return sum(
            1
            for h in cq["hexes"]
            if h.get("is_cap")
            and int(h.get("original_owner", _CONQUEST_EMPTY_OWNER)) != _CONQUEST_USER_OWNER
            and int(h.get("owner", _CONQUEST_EMPTY_OWNER)) == _CONQUEST_USER_OWNER
        )
    return 0


def _ensure_missions_state(profile):
    st = profile.data.get("missions")
    if not isinstance(st, dict):
        st = {}
        profile.data["missions"] = st
    for m in _MISSION_DEFS:
        st.setdefault(str(m["id"]), {"state_id": 2, "claimed": False})
    return st


def _mission_advancement_lines(mdef, prog, claimed, reward_card=None):
    target = int(mdef["target"])
    status_line = "Completed and redeemed." if claimed else (
        f"Ready to redeem ({prog} / {target})." if prog >= target else f"Progress: {prog} / {target} ({mdef['short_label']})."
    )
    lines = [
        status_line,
        f"Rewards: {mdef['reward_xp']:,} XP, {mdef['reward_stubs']:,} Stubs, {mdef['reward_tickets']:,} Tickets.",
    ]
    if reward_card is not None:
        cname = str(reward_card.get("name") or f"{reward_card.get('first_name', '')} {reward_card.get('last_name', '')}").strip()
        ovr = int(reward_card.get("ovr", 0))
        lines.append(f"Bonus Player Card: {cname} ({ovr} OVR).")
    return lines


def _redeem_mission(profile, mdef, ms, roster_players=None):
    ms["claimed"] = True
    ms["state_id"] = 4
    _add_stubs(profile, mdef["reward_stubs"])
    _award_captain_xp(profile, xp_gain=mdef["reward_xp"], ticket_gain=mdef["reward_tickets"])
    card = _mission_reward_card(mdef, roster_players)
    if card is not None:
        _grant_player_card(profile, card)
    profile.save()
    return card


def _missions_view_xml(profile, params=None, roster_players=None):
    st = _ensure_missions_state(profile)
    raw_filter = str((params or {}).get("filter_quest_group", "") or "").strip()
    selected_group = "All"
    for val, _label in _MISSION_GROUPS:
        if raw_filter and raw_filter.lower() in (val.lower(), _label.lower()):
            selected_group = val
            break

    entries = []
    for def_idx, m in enumerate(_MISSION_DEFS):
        if selected_group != "All" and m["group"].lower() != selected_group.lower():
            continue
        ms = st[str(m["id"])]
        target = int(m["target"])
        prog = min(target, _mission_progress(profile, m))
        claimed = bool(ms.get("claimed"))
        ready = (not claimed) and prog >= target
        # ol_Quests state_id: 2=In Progress, 3=Ready for redemption, 4=Completed.
        state_id = 4 if claimed else (3 if ready else 2)
        ms["state_id"] = state_id

        display_prog = f"{prog}/{target}"
        body_text = f"{m['description']} (+{int(m['reward_tickets'])} Tickets)"
        reward_el = _mission_reward_xml(m, roster_players)
        sort_rank = 0 if state_id == 3 else (1 if state_id == 2 else 2)
        entries.append((
            sort_rank,
            def_idx,
            elem("quest", {
                "id": m["id"],
                "mlb_quest_id": m["id"],
                "group": m["group"],
                "name": m["name"],
                "description": m["description"],
                "discovery_text": m["description"],
                "rarity_id": int(m.get("rarity_id", 1)),
                "current_progress": prog,
                "max_progress": target,
                "display_progress": display_prog,
                # ol_Quests binds the single-line heading (y=0x07a0, no wrap) to hash 0x8d00445f (text_hx0t)
                # and the multiline wrapped body description (y=0x09a0) to hash 0xf96c6a13 (progress_lex7h).
                "text_hx0t": m["short_label"],
                "progress_lex7h": body_text,
                "progress": prog,
                "target": target,
                "state_id": state_id,
                "is_ready_index": 1 if ready else 0,
                "is_complete": _bool_str(claimed),
                "json_data": json.dumps({"progress": prog, "target": target}),
            }, reward_el),
        ))

    entries.sort(key=lambda item: (item[0], item[1]))
    rows = [item[2] for item in entries]
    filter_el = elem("dynamic_filter", {
        "opt_type": "enum",
        "name": "filter_quest_group",
        "display_name": "Category",
        "values": ",".join(v for v, _ in _MISSION_GROUPS),
        "display_values": ",".join(lbl for _, lbl in _MISSION_GROUPS),
        "tool_tip": "Filter missions by category.",
        "min_length": "0",
        "max_length": "0",
        "step": "1",
        "default_value": selected_group,
        "read_only": "false",
    })
    return elem("quests", {"count": len(rows)}, "".join(rows)) + filter_el


def _mission_advance_xml(profile, params=None, roster_players=None):
    st = _ensure_missions_state(profile)
    p = params or {}
    qid = bounded_int(p.get("mlb_quest_id", p.get("id", 0)), 0)
    mdef = next((m for m in _MISSION_DEFS if m["id"] == qid), None)
    if mdef is None:
        return (
            elem("advancement_results", {"status": "not_found", "mlb_quest_id": qid}),
            -1,
            "Mission not found.",
        )

    is_preview = None
    raw_json = p.get("json_data")
    if raw_json:
        try:
            parsed = json.loads(raw_json)
            if isinstance(parsed, dict) and "is_preview" in parsed:
                is_preview = bool(parsed["is_preview"])
        except (TypeError, ValueError):
            pass

    ms = st[str(qid)]
    target = int(mdef["target"])
    prog = min(target, _mission_progress(profile, mdef))
    claimed = bool(ms.get("claimed"))
    ready = (not claimed) and prog >= target
    reward_card = _mission_reward_card(mdef, roster_players)
    result_lines = _mission_advancement_lines(mdef, prog, claimed, reward_card)
    results_children = "".join(elem("advancement_result", {"text": line}) for line in result_lines)

    if claimed:
        return elem("advancement_results", {
            "status": "already_claimed",
            "mlb_quest_id": qid,
            "state_id": 3,
            "is_ready_index": 0,
            "header": mdef["name"],
            "description": "Mission already completed.",
            "progress_current": target,
            "progress_max": target,
            "progress_text": f"{target} / {target}",
        }, results_children)

    if (not ready) or (is_preview is True):
        return elem("advancement_results", {
            "status": "preview",
            "mlb_quest_id": qid,
            "state_id": 3,
            "is_ready_index": 1 if ready else 0,
            "header": mdef["name"],
            "description": result_lines[0],
            "progress_current": prog,
            "progress_max": target,
            "progress_text": f"{prog} / {target}",
        }, results_children)

    _redeem_mission(profile, mdef, ms, roster_players)
    reward_el = _mission_reward_xml(mdef, roster_players)
    done_children = reward_el + "".join(
        elem("advancement_result", {"text": line})
        for line in _mission_advancement_lines(mdef, target, True, reward_card)
    )
    return elem("advancement_results", {
        "status": "ok",
        "mlb_quest_id": qid,
        "state_id": 4,
        "is_ready_index": 0,
        "header": mdef["name"],
        "description": "Mission redeemed!",
        "progress_current": target,
        "progress_max": target,
        "progress_text": f"{target} / {target}",
        "stubs_earned": int(mdef["reward_stubs"]),
        "tickets_earned": int(mdef["reward_tickets"]),
        "xp_earned": int(mdef["reward_xp"]),
        "stubs": int(profile.stubs),
        "tickets": int(profile.tickets),
    }, done_children)


def _mission_complete_xml(profile, params=None, roster_players=None):
    st = _ensure_missions_state(profile)
    p = params or {}
    qid = bounded_int(p.get("mlb_quest_id", p.get("id", 0)), 0)
    mdef = next((m for m in _MISSION_DEFS if m["id"] == qid), None)
    if mdef is None:
        return (
            elem("advancement_results", {"status": "not_found", "mlb_quest_id": qid}),
            -1,
            "Mission not found.",
        )

    ms = st[str(qid)]
    target = int(mdef["target"])
    prog = min(target, _mission_progress(profile, mdef))
    if ms.get("claimed"):
        return (
            elem("advancement_results", {"status": "already_claimed", "mlb_quest_id": qid, "state_id": 4}),
            -1,
            "Mission already redeemed.",
        )
    if prog < target:
        return (
            elem("advancement_results", {
                "status": "incomplete",
                "mlb_quest_id": qid,
                "state_id": 2,
                "progress_current": prog,
                "progress_max": target,
            }),
            -1,
            f"Mission not complete yet ({prog}/{target}).",
        )

    reward_card = _mission_reward_card(mdef, roster_players)
    _redeem_mission(profile, mdef, ms, roster_players)
    reward_el = _mission_reward_xml(mdef, roster_players)
    done_children = reward_el + "".join(
        elem("advancement_result", {"text": line})
        for line in _mission_advancement_lines(mdef, target, True, reward_card)
    )
    return elem("advancement_results", {
        "status": "ok",
        "mlb_quest_id": qid,
        "state_id": 4,
        "is_ready_index": 0,
        "header": mdef["name"],
        "description": "Mission redeemed!",
        "progress_current": target,
        "progress_max": target,
        "progress_text": f"{target} / {target}",
        "stubs_earned": int(mdef["reward_stubs"]),
        "tickets_earned": int(mdef["reward_tickets"]),
        "xp_earned": int(mdef["reward_xp"]),
        "stubs": int(profile.stubs),
        "tickets": int(profile.tickets),
    }, done_children)


# ---------------------------------------------------------------------------
# Conquest (arena_quests.*) — BCUS01089 19x32 US hex map (387 hexes)
# ---------------------------------------------------------------------------
_CONQUEST_ROW_MASKS = (
    0x08000000, 0x3FC000C6, 0x1FFFF0FB, 0x3FFFFEFE,
    0x3FFFFFFE, 0x7FFFFFFE, 0x7FFFFFFC, 0x7FFFFFF8,
    0x3FFFFFF8, 0x3FFFFFF8, 0x3FFFFFF8, 0x3FFFFFF0,
    0x0FFFFFF0, 0x07FFFFE0, 0x00FFFFE0, 0x001FFFE0,
    0x000BCC70, 0x00038030, 0x00018010,
)

_CONQUEST_USER_OWNER = 30
_CONQUEST_EMPTY_OWNER = 63

_CONQUEST_PHASE_ATTACK = 0
_CONQUEST_PHASE_CAPTURE = 3
_CONQUEST_PHASE_REINFORCE = 4
_CONQUEST_PHASE_MOVE = 5
_CONQUEST_PHASE_DEFEAT = 6
_CONQUEST_PHASE_VICTORY = 7

# Geographic stronghold coords (x, y) on the 19x32 grid for MLB team_id 0..29
_CONQUEST_MLB_STRONGHOLD_COORDS = {
    0: (27, 7),   # BAL
    1: (30, 4),   # BOS
    2: (28, 5),   # NYY
    3: (26, 16),  # TB
    4: (25, 1),   # TOR
    5: (21, 6),   # CWS
    6: (24, 5),   # CLE
    7: (24, 3),   # DET
    8: (17, 8),   # KC
    9: (17, 3),   # MIN
    10: (4, 11),  # LAA
    11: (2, 7),   # OAK
    12: (3, 1),   # SEA
    13: (15, 13), # TEX
    14: (17, 15), # HOU
    15: (23, 12), # ATL
    16: (27, 18), # MIA
    17: (26, 8),  # WSH
    18: (29, 6),  # NYM
    19: (28, 6),  # PHI
    20: (20, 5),  # CHC
    21: (23, 8),  # CIN
    22: (20, 4),  # MIL
    23: (25, 6),  # PIT
    24: (19, 8),  # STL
    25: (7, 12),  # ARI
    26: (11, 7),  # COL
    27: (3, 10),  # LAD
    28: (5, 12),  # SD
    29: (1, 6),   # SF
}
_CONQUEST_USER_STRONGHOLD_COORD = (13, 6)


def _build_conquest_topology():
    coords = []
    grid = {}
    for y, mask in enumerate(_CONQUEST_ROW_MASKS):
        for x in range(32):
            if (mask >> (31 - x)) & 1:
                hid = len(coords)
                coords.append((x, y))
                grid[(x, y)] = hid
    neighbors = []
    for x, y in coords:
        off = -1 if (y % 2 == 0) else 0
        cands = (
            (x + off, y - 1),
            (x + off + 1, y - 1),
            (x + off, y + 1),
            (x + off + 1, y + 1),
            (x - 1, y),
            (x + 1, y),
        )
        neighbors.append(tuple(grid[c] for c in cands if c in grid))
    return tuple(coords), grid, tuple(neighbors)


_CONQUEST_COORDS, _CONQUEST_GRID, _CONQUEST_NEIGHBORS = _build_conquest_topology()
_CONQUEST_HEX_COUNT = len(_CONQUEST_COORDS)

assert _CONQUEST_HEX_COUNT == 387
assert _CONQUEST_USER_STRONGHOLD_COORD in _CONQUEST_GRID
assert len(_CONQUEST_MLB_STRONGHOLD_COORDS) == 30
_all_sh_coords = set(_CONQUEST_MLB_STRONGHOLD_COORDS.values()) | {_CONQUEST_USER_STRONGHOLD_COORD}
assert len(_all_sh_coords) == 31 and all(c in _CONQUEST_GRID for c in _all_sh_coords)
del _all_sh_coords


def _conquest_pack_hex(h):
    owner = int(h.get("owner", _CONQUEST_EMPTY_OWNER)) & 0x3F
    fans = max(0, min(99, int(h.get("fans", 0))))
    is_cap = 1 if h.get("is_cap") else 0
    cap_fans = max(0, min(99, int(h.get("cap_fans", fans)))) if is_cap else 0
    return (cap_fans & 0x7F) | ((fans & 0x7F) << 7) | (owner << 14) | (is_cap << 20)


def _conquest_set_fans(h, val):
    clamped = max(0, min(99, int(val)))
    h["fans"] = clamped
    if h.get("is_cap"):
        h["cap_fans"] = clamped


def _default_conquest_state():
    hexes = [
        {
            "owner": _CONQUEST_EMPTY_OWNER,
            "original_owner": _CONQUEST_EMPTY_OWNER,
            "fans": 0,
            "cap_fans": 0,
            "is_cap": False,
        }
        for _ in range(_CONQUEST_HEX_COUNT)
    ]
    user_hid = _CONQUEST_GRID[_CONQUEST_USER_STRONGHOLD_COORD]
    hexes[user_hid] = {
        "owner": _CONQUEST_USER_OWNER,
        "original_owner": _CONQUEST_USER_OWNER,
        "fans": 10,
        "cap_fans": 10,
        "is_cap": True,
    }
    for tid, coord in _CONQUEST_MLB_STRONGHOLD_COORDS.items():
        hid = _CONQUEST_GRID[coord]
        sh_fans = 6 + (tid % 5)
        hexes[hid] = {
            "owner": tid,
            "original_owner": tid,
            "fans": sh_fans,
            "cap_fans": sh_fans,
            "is_cap": True,
        }
    return {
        "version": 2,
        "turn": 1,
        "phase": _CONQUEST_PHASE_ATTACK,
        "reinforcements": 5,
        "stolen_fans_bonus": 0,
        "pending_fight": None,
        "hexes": hexes,
    }


def _ensure_conquest_state(profile):
    cq = profile.data.get("conquest")
    valid = (
        isinstance(cq, dict)
        and int(cq.get("version", 0) or 0) == 2
        and isinstance(cq.get("hexes"), list)
        and len(cq["hexes"]) == _CONQUEST_HEX_COUNT
        and isinstance(cq.get("phase"), int)
        and not isinstance(cq.get("phase"), bool)
    )
    if not valid:
        cq = _default_conquest_state()
        profile.data["conquest"] = cq
        profile.save()
    return cq


def _conquest_check_win_loss(cq):
    hexes = cq["hexes"]
    mlb_caps = [
        h for h in hexes
        if h.get("is_cap") and 0 <= int(h.get("original_owner", _CONQUEST_EMPTY_OWNER)) < 30
    ]
    if mlb_caps and all(int(h.get("owner", _CONQUEST_EMPTY_OWNER)) == _CONQUEST_USER_OWNER for h in mlb_caps):
        cq["phase"] = _CONQUEST_PHASE_VICTORY
    elif not any(int(h.get("owner", _CONQUEST_EMPTY_OWNER)) == _CONQUEST_USER_OWNER for h in hexes):
        cq["phase"] = _CONQUEST_PHASE_DEFEAT


def _conquest_connected_from(cq, start_ids, exclude_start=False):
    hexes = cq["hexes"]
    starts = [int(s) for s in start_ids if 0 <= int(s) < _CONQUEST_HEX_COUNT]
    visited = set(starts)
    queue = list(starts)
    while queue:
        cur = queue.pop(0)
        for nb in _CONQUEST_NEIGHBORS[cur]:
            if nb not in visited and int(hexes[nb].get("owner", _CONQUEST_EMPTY_OWNER)) == _CONQUEST_USER_OWNER:
                visited.add(nb)
                queue.append(nb)
    if exclude_start:
        visited.difference_update(starts)
    return sorted(visited)


def _conquest_stories_xml(stories):
    rows = "".join(elem("story", s) for s in stories)
    return elem("stories", {"count": len(stories)}, rows)


def _conquest_view_xml(profile, extra=None):
    from dd import MLB_TEAM_META, _hsv_to_ps3

    cq = _ensure_conquest_state(profile)
    hexes = cq["hexes"]
    bits = ",".join(str(_conquest_pack_hex(h)) for h in hexes)
    reinf = int(cq.get("reinforcements", 0))
    owned_count = sum(1 for h in hexes if int(h.get("owner", _CONQUEST_EMPTY_OWNER)) == _CONQUEST_USER_OWNER)
    total_fans = sum(int(h.get("fans", 0)) for h in hexes if int(h.get("owner", _CONQUEST_EMPTY_OWNER)) == _CONQUEST_USER_OWNER)
    attrs = {
        "phase": int(cq.get("phase", _CONQUEST_PHASE_ATTACK)),
        "turn": int(cq.get("turn", 1)),
        "bits": bits,
        "skip": 0,
        "reinforce": reinf,
        "reinforcements": reinf,
        "get_story": 0,
        "owned_count": owned_count,
        "territories": owned_count,
        "fans": total_fans,
        "ter_benlx": owned_count,  # ui_hash == 0x801c336e (GAME DETAILS -> TERRITORIES)
        "fan_aalll": total_fans,   # ui_hash == 0x8002336b (GAME DETAILS -> FANS)
        "strongholds_owned": sum(
            1 for h in hexes if h.get("is_cap") and int(h.get("owner", _CONQUEST_EMPTY_OWNER)) == _CONQUEST_USER_OWNER
        ),
    }
    if extra:
        attrs.update(extra)

    team_rows = []
    for tid in range(30):
        meta = MLB_TEAM_META[tid]
        h_deg, s_pct, v_pct = meta[2]
        ph, ps, pb = _hsv_to_ps3(h_deg, s_pct, v_pct)
        team_rows.append(elem("team", {
            "id": tid,
            "primary_hue": ph,
            "primary_saturation": ps,
            "primary_brightness": pb,
        }))
    user_team = profile.data.get("team", {}) if isinstance(profile.data.get("team"), dict) else {}
    def_h, def_s, def_b = _hsv_to_ps3(210, 80, 65)
    team_rows.append(elem("team", {
        "id": _CONQUEST_USER_OWNER,
        "primary_hue": max(0, min(255, int(user_team.get("primary_hue", def_h)))),
        "primary_saturation": max(0, min(255, int(user_team.get("primary_saturation", def_s)))),
        "primary_brightness": max(0, min(255, int(user_team.get("primary_brightness", def_b)))),
    }))

    quest_xml = elem("quest", attrs)
    container_xml = elem("container", {"empty": 1})
    teams_xml = elem("teams", {"count": len(team_rows)}, "".join(team_rows))
    return elem("quests", {"count": 1}, quest_xml + container_xml + teams_xml)


def _conquest_run_ai_turn(cq):
    hexes = cq["hexes"]
    stories = []
    # Reinforce AI strongholds by +1 (up to 30)
    for h in hexes:
        owner = int(h.get("owner", _CONQUEST_EMPTY_OWNER))
        if h.get("is_cap") and 0 <= owner < 30 and int(h.get("fans", 0)) < 30:
            _conquest_set_fans(h, int(h.get("fans", 0)) + 1)

    # Expand up to 6 AI teams into 1 adjacent empty hex
    expanded = 0
    for tid in range(30):
        if expanded >= 6:
            break
        moved = False
        for hid, h in enumerate(hexes):
            if int(h.get("owner", _CONQUEST_EMPTY_OWNER)) != tid or int(h.get("fans", 0)) < 2:
                continue
            for nb in _CONQUEST_NEIGHBORS[hid]:
                dst = hexes[nb]
                if int(dst.get("owner", _CONQUEST_EMPTY_OWNER)) == _CONQUEST_EMPTY_OWNER:
                    send = int(h["fans"]) - 1
                    _conquest_set_fans(h, 1)
                    dst["owner"] = tid
                    _conquest_set_fans(dst, send)
                    stories.append({
                        "att_hex_id": hid,
                        "def_hex_id": nb,
                        "att_hex_result": int(h["fans"]),
                        "def_hex_result": int(dst["fans"]),
                        "def_owner_res": tid,
                    })
                    expanded += 1
                    moved = True
                    break
            if moved:
                break
    return stories


def _settle_conquest_fight(profile, won, skill_level=None):
    cq = profile.data.get("conquest")
    if not isinstance(cq, dict) or not isinstance(cq.get("hexes"), list) or len(cq["hexes"]) != _CONQUEST_HEX_COUNT:
        return
    pf = cq.get("pending_fight")
    if not isinstance(pf, dict):
        return
    cq["pending_fight"] = None
    hexes = cq["hexes"]
    terr_id = int(pf.get("terr_id", -1))
    terr_from = int(pf.get("terr_from", -1))
    phase = int(pf.get("phase", _CONQUEST_PHASE_ATTACK))

    if terr_from < 0 or phase == _CONQUEST_PHASE_CAPTURE:
        if won and 0 <= terr_id < _CONQUEST_HEX_COUNT:
            dst = hexes[terr_id]
            amt = max(1, min(5, int(skill_level or 0) + 1))
            cur_fans = int(dst.get("fans", 0))
            if dst.get("is_cap"):
                stolen = min(amt, max(0, cur_fans - 1))
            else:
                stolen = min(amt, max(0, cur_fans))
            if stolen > 0:
                _conquest_set_fans(dst, cur_fans - stolen)
            cq["stolen_fans_bonus"] = int(cq.get("stolen_fans_bonus", 0) or 0) + amt
        owned = sum(1 for h in hexes if int(h.get("owner", _CONQUEST_EMPTY_OWNER)) == _CONQUEST_USER_OWNER)
        bonus = int(cq.get("stolen_fans_bonus", 0) or 0)
        cq["phase"] = _CONQUEST_PHASE_REINFORCE
        cq["reinforcements"] = max(3, owned // 3) + bonus
        cq["stolen_fans_bonus"] = 0
        return

    if 0 <= terr_from < _CONQUEST_HEX_COUNT and 0 <= terr_id < _CONQUEST_HEX_COUNT:
        src = hexes[terr_from]
        dst = hexes[terr_id]
        if won:
            move_fans = max(1, int(src.get("fans", 1)) - 1)
            dst["owner"] = _CONQUEST_USER_OWNER
            _conquest_set_fans(dst, move_fans)
            _conquest_set_fans(src, 1)
            _add_stubs(profile, 100)
            _conquest_check_win_loss(cq)
        else:
            _conquest_set_fans(src, 1)


def _handle_conquest_route(route, profile, params):
    params = params or {}
    cq = _ensure_conquest_state(profile)
    hexes = cq["hexes"]

    if route == "arena_quests.view":
        return _conquest_view_xml(profile)

    if route == "arena_quests.restart":
        profile.data["conquest"] = _default_conquest_state()
        profile.save()
        return _conquest_view_xml(profile)

    if route == "arena_quests.skip_phase":
        cur = int(cq.get("phase", _CONQUEST_PHASE_ATTACK))
        stories = []
        if cur in (0, 1, 2):
            cq["phase"] = _CONQUEST_PHASE_CAPTURE
        elif cur == _CONQUEST_PHASE_CAPTURE:
            owned = sum(1 for h in hexes if int(h.get("owner", _CONQUEST_EMPTY_OWNER)) == _CONQUEST_USER_OWNER)
            bonus = int(cq.get("stolen_fans_bonus", 0) or 0)
            cq["reinforcements"] = max(3, owned // 3) + bonus
            cq["stolen_fans_bonus"] = 0
            cq["phase"] = _CONQUEST_PHASE_REINFORCE
        elif cur == _CONQUEST_PHASE_REINFORCE:
            cq["phase"] = _CONQUEST_PHASE_MOVE
        else:
            stories = _conquest_run_ai_turn(cq)
            cq["turn"] = int(cq.get("turn", 1)) + 1
            cq["phase"] = _CONQUEST_PHASE_ATTACK
            _conquest_check_win_loss(cq)
        profile.save()
        return _conquest_stories_xml(stories)

    if route == "arena_quests.attack_empty":
        src_id = bounded_int(params.get("hex_id_from", params.get("terr_id_from", -1)), -1)
        dst_id = bounded_int(params.get("hex_id_to", params.get("terr_id_to", -1)), -1)
        if 0 <= src_id < _CONQUEST_HEX_COUNT and 0 <= dst_id < _CONQUEST_HEX_COUNT:
            src = hexes[src_id]
            dst = hexes[dst_id]
            if (
                int(src.get("owner", _CONQUEST_EMPTY_OWNER)) == _CONQUEST_USER_OWNER
                and int(dst.get("owner", _CONQUEST_EMPTY_OWNER)) == _CONQUEST_EMPTY_OWNER
                and int(src.get("fans", 0)) > 1
            ):
                move_fans = int(src["fans"]) - 1
                _conquest_set_fans(src, 1)
                dst["owner"] = _CONQUEST_USER_OWNER
                _conquest_set_fans(dst, move_fans)
                profile.save()
        return _conquest_stories_xml([])

    if route in ("arena_quests.sim", "arena_quests.do_sim"):
        src_id = bounded_int(params.get("attacker_id", params.get("terr_id_from", params.get("hex_id_from", -1))), -1)
        dst_id = bounded_int(params.get("defender_id", params.get("terr_id_to", params.get("hex_id_to", -1))), -1)
        if 0 <= src_id < _CONQUEST_HEX_COUNT and 0 <= dst_id < _CONQUEST_HEX_COUNT:
            src = hexes[src_id]
            dst = hexes[dst_id]
            if int(src.get("owner", _CONQUEST_EMPTY_OWNER)) == _CONQUEST_USER_OWNER and int(src.get("fans", 0)) > 1:
                if "attacker_score" in params and "defender_score" in params:
                    atk_rem = max(0, bounded_int(params.get("attacker_score"), 1))
                    def_rem = max(0, bounded_int(params.get("defender_score"), 0))
                else:
                    atk_fans = int(src["fans"]) - 1
                    def_fans = max(1, int(dst.get("fans", 1)))
                    rng = random.Random(src_id * 97 + dst_id * 31 + int(cq.get("turn", 1)))
                    while atk_fans > 0 and def_fans > 0:
                        if rng.random() * (atk_fans + def_fans) <= atk_fans * 1.1:
                            def_fans -= 1
                        else:
                            atk_fans -= 1
                    atk_rem = atk_fans
                    def_rem = def_fans
                if def_rem == 0:
                    dst["owner"] = _CONQUEST_USER_OWNER
                    _conquest_set_fans(dst, max(1, min(99, atk_rem)))
                    _conquest_set_fans(src, 1)
                    _add_stubs(profile, 50)
                    _conquest_check_win_loss(cq)
                else:
                    _conquest_set_fans(dst, max(1, min(99, def_rem)))
                    _conquest_set_fans(src, 1)
                profile.save()
        return _conquest_stories_xml([])

    if route == "arena_quests.challenge_team_view":
        src_id = bounded_int(params.get("terr_id_from", -1), -1)
        dst_id = bounded_int(params.get("terr_id_to", -1), -1)
        if 0 <= src_id < _CONQUEST_HEX_COUNT:
            atk = max(1, int(hexes[src_id].get("fans", 1)) - 1)
        else:
            atk = 1
        if 0 <= dst_id < _CONQUEST_HEX_COUNT:
            dh = hexes[dst_id]
            dfn = max(1, int(dh.get("cap_fans", dh.get("fans", 1)) if dh.get("is_cap") else dh.get("fans", 1)))
        else:
            dfn = 1
        ratio = float(atk) / float(max(1, dfn))
        locked_flags = (
            0 if ratio >= 2.0 else 1,  # 0: Rookie
            0 if ratio >= 1.0 else 1,  # 1: Veteran
            0 if ratio >= 0.5 else 1,  # 2: All-Star
            0,                         # 3: Hall of Fame
            0,                         # 4: Legend
        )
        win_prob = float(atk) / float(max(1, atk + dfn))
        bar_pos = max(1, min(10, int(round(win_prob * 10.0))))
        if win_prob >= 0.72:
            win_chance_desc = "HIGH"
        elif win_prob >= 0.56:
            win_chance_desc = "MEDIUM-HIGH"
        elif win_prob >= 0.44:
            win_chance_desc = "MEDIUM"
        elif win_prob >= 0.28:
            win_chance_desc = "LOW-MEDIUM"
        else:
            win_chance_desc = "LOW"
        rows = "".join(elem("skill_level", {"id": i, "locked": lk}) for i, lk in enumerate(locked_flags))
        return elem("challenge", {"count": 5, "win_chance_desc": win_chance_desc, "bar_pos": bar_pos}, rows)

    if route == "arena_quests.steal_fans_view":
        diff_names = ("Rookie", "Veteran", "All-Star", "Hall of Fame", "Legend")
        team_xmls = []
        for tid in range(30):
            target_hid = -1
            for hid, h in enumerate(hexes):
                if h.get("is_cap") and int(h.get("owner", _CONQUEST_EMPTY_OWNER)) == tid:
                    target_hid = hid
                    break
            if target_hid < 0:
                for hid, h in enumerate(hexes):
                    if int(h.get("owner", _CONQUEST_EMPTY_OWNER)) == tid:
                        target_hid = hid
                        break
            if target_hid >= 0:
                fans = int(hexes[target_hid].get("fans", 0))
            else:
                fans = 0
            if target_hid >= 0 and fans > 0:
                skills = "".join(
                    elem("skill", {
                        "id": i,
                        "difficulty": i,
                        "skill_name": diff_names[i],
                        "value": min(i + 1, fans),
                        "terr_id": target_hid,
                    })
                    for i in range(5)
                )
            else:
                skills = "".join(
                    elem("skill", {
                        "id": i,
                        "difficulty": i,
                        "skill_name": diff_names[i],
                        "value": 0,
                        "terr_id": -1,
                    })
                    for i in range(5)
                )
            team_xmls.append(elem("team", {"id": tid, "aux": fans}, skills))
        return elem("steal_fans", {}, elem("teams", {"count": 30}, "".join(team_xmls)))

    if route == "arena_quests.get_connected_capital":
        starts = [
            hid for hid, h in enumerate(hexes)
            if h.get("is_cap") and int(h.get("owner", _CONQUEST_EMPTY_OWNER)) == _CONQUEST_USER_OWNER
        ]
        if not starts:
            starts = [
                hid for hid, h in enumerate(hexes)
                if int(h.get("owner", _CONQUEST_EMPTY_OWNER)) == _CONQUEST_USER_OWNER
            ]
        conn = _conquest_connected_from(cq, starts, exclude_start=False)
        rows = "".join(elem("con", {"id": cid}) + elem("owned", {"id": cid}) for cid in conn)
        return elem("connected", {"count": len(conn)}, rows)

    if route == "arena_quests.get_connected_terr":
        tid = bounded_int(params.get("terr_id", params.get("hex_id", -1)), -1)
        if 0 <= tid < _CONQUEST_HEX_COUNT and int(hexes[tid].get("owner", _CONQUEST_EMPTY_OWNER)) == _CONQUEST_USER_OWNER:
            conn = _conquest_connected_from(cq, [tid], exclude_start=True)
        else:
            conn = []
        rows = "".join(elem("con", {"id": cid}) + elem("owned", {"id": cid}) for cid in conn)
        return elem("connected", {"count": len(conn)}, rows)

    if route == "arena_quests.reinforce":
        dst_id = bounded_int(params.get("terr_id", params.get("hex_id", -1)), -1)
        amt = bounded_int(params.get("amount", params.get("fans", 1)), 1)
        avail = int(cq.get("reinforcements", 0))
        if 0 <= dst_id < _CONQUEST_HEX_COUNT and avail > 0:
            dst = hexes[dst_id]
            if int(dst.get("owner", _CONQUEST_EMPTY_OWNER)) == _CONQUEST_USER_OWNER:
                add = min(max(0, amt), avail, max(0, 99 - int(dst.get("fans", 0))))
                if add > 0:
                    _conquest_set_fans(dst, int(dst.get("fans", 0)) + add)
                    cq["reinforcements"] = avail - add
        if int(cq.get("reinforcements", 0)) <= 0 and int(cq.get("phase", 0)) == _CONQUEST_PHASE_REINFORCE:
            cq["phase"] = _CONQUEST_PHASE_MOVE
        profile.save()
        return _conquest_view_xml(profile)

    if route == "arena_quests.move":
        src_id = bounded_int(params.get("terr_from_id", params.get("terr_id_from", params.get("hex_id_from", -1))), -1)
        dst_id = bounded_int(params.get("terr_to_id", params.get("terr_id_to", params.get("hex_id_to", -1))), -1)
        amt = bounded_int(params.get("amount", params.get("fans", 1)), 1)
        if 0 <= src_id < _CONQUEST_HEX_COUNT and 0 <= dst_id < _CONQUEST_HEX_COUNT and src_id != dst_id:
            src = hexes[src_id]
            dst = hexes[dst_id]
            if (
                int(src.get("owner", _CONQUEST_EMPTY_OWNER)) == _CONQUEST_USER_OWNER
                and int(dst.get("owner", _CONQUEST_EMPTY_OWNER)) == _CONQUEST_USER_OWNER
            ):
                move_fans = min(max(0, amt), max(0, int(src.get("fans", 0)) - 1), max(0, 99 - int(dst.get("fans", 0))))
                if move_fans > 0:
                    _conquest_set_fans(src, int(src["fans"]) - move_fans)
                    _conquest_set_fans(dst, int(dst["fans"]) + move_fans)
                    profile.save()
        return _conquest_view_xml(profile)

    if route == "arena_quests.fight":
        terr_id = bounded_int(params.get("terr_id", -1), -1)
        terr_from = bounded_int(params.get("terr_from", -1), -1)
        action = bounded_int(params.get("action", 1), 1)
        cq["pending_fight"] = {
            "terr_id": terr_id,
            "terr_from": terr_from,
            "action": action,
            "phase": int(cq.get("phase", _CONQUEST_PHASE_ATTACK)),
        }
        profile.save()
        return _conquest_view_xml(profile, {"status": "ok"})

    if route == "arena_quests.def_cards":
        return elem("def_cards", {"count": 0})

    if route == "arena_quests.def_pick":
        return _conquest_view_xml(profile, {"status": "ok"})

    return None


# ---------------------------------------------------------------------------
# Battle Royale / Gauntlet (arena_gauntlet.* + arena_squad.*)
# ---------------------------------------------------------------------------
GAUNTLET_PRICE = 1500


_GAUNTLET_ROUND_RARITIES = (
    "diamond", "diamond",
    "gold", "gold", "gold",
    "silver", "silver", "silver", "silver", "silver", "silver", "silver",
    "bronze", "bronze", "bronze", "bronze", "bronze", "bronze", "bronze", "bronze",
    "common", "common", "common", "common", "common",
)
assert len(_GAUNTLET_ROUND_RARITIES) == 25


def _default_gauntlet_state():
    return {
        "active": False,
        "entry_paid": False,
        "wins": 0,
        "losses": 0,
        "draft_state": -1,  # -1=not entered, 0..24=drafting, 25=ready to play
        "pick_pool": [],
        "squad": [],
        "groups": {"lineup": [], "bench": [], "starters": [], "relief": []},
        "rewards_claimed": [],
    }


def _ensure_gauntlet_state(profile):
    st = profile.data.get("gauntlet")
    if not isinstance(st, dict):
        st = _default_gauntlet_state()
        profile.data["gauntlet"] = st
        return st
    changed = False
    if (
        not st.get("active")
        and not st.get("entry_paid")
        and int(st.get("draft_state", 0)) == 0
        and not st.get("squad")
    ):
        st["draft_state"] = -1
        changed = True
    if not isinstance(st.get("groups"), dict):
        st["groups"] = {"lineup": [], "bench": [], "starters": [], "relief": []}
        changed = True
    else:
        for g in ("lineup", "bench", "starters", "relief"):
            if not isinstance(st["groups"].get(g), list):
                st["groups"][g] = []
                changed = True
    if changed:
        profile.save()
    return st


def _gauntlet_remaining_rarities(draft_state):
    idx = max(0, int(draft_state))
    rem = {"diamond": 0, "gold": 0, "silver": 0, "bronze": 0, "common": 0}
    for r in _GAUNTLET_ROUND_RARITIES[idx:]:
        if r in rem:
            rem[r] += 1
    return rem


def _gauntlet_card_id(card):
    return int(card.get("id", card.get("roster_player_id", 0)) or 0)


def _gauntlet_card_rpid(card):
    return int(card.get("roster_player_id", card.get("id", 0)) or 0)


def _gauntlet_is_sp(card):
    from dd import _is_pitcher_card

    if not _is_pitcher_card(card):
        return False
    disp = str(card.get("display_position", card.get("role") or card.get("position", "SP"))).strip().upper()
    return disp == "SP" or (disp in ("P", "") and not card.get("is_reliever"))


def _gauntlet_is_rp(card):
    from dd import _is_pitcher_card

    return _is_pitcher_card(card) and not _gauntlet_is_sp(card)


def _gauntlet_filled_positions(squad):
    from dd import _card_pos_code, _is_pitcher_card

    filled = set()
    for c in (squad or ()):
        if _is_pitcher_card(c):
            continue
        pcode = _card_pos_code(c)
        if 1 <= pcode <= 8:
            filled.add(pcode)
    return filled


def _gauntlet_choose_category(round_idx, squad):
    from dd import _is_pitcher_card

    cur_sp = sum(1 for c in (squad or ()) if _gauntlet_is_sp(c))
    cur_rp = sum(1 for c in (squad or ()) if _gauntlet_is_rp(c))
    cur_hit = sum(1 for c in (squad or ()) if not _is_pitcher_card(c))
    need_sp = max(0, 5 - cur_sp)
    need_rp = max(0, 7 - cur_rp)
    need_hit = max(0, 13 - cur_hit)
    filled_pos = _gauntlet_filled_positions(squad)
    missing_pos = [p for p in range(1, 9) if p not in filled_pos]

    if need_hit > 0 and need_hit <= len(missing_pos):
        return "hit", missing_pos[0]

    # Balanced cadence across 25 rounds (5 SP, 7 RP/CP, 13 hitters)
    pattern = ("hit", "sp", "hit", "rp", "hit", "rp", "hit", "sp", "hit", "rp")
    preferred = pattern[int(round_idx) % len(pattern)]
    needs = {"hit": need_hit, "sp": need_sp, "rp": need_rp}
    if needs[preferred] > 0:
        cat = preferred
    else:
        avail_cats = [k for k in ("hit", "sp", "rp") if needs[k] > 0]
        if not avail_cats:
            return "hit", None
        cat = max(avail_cats, key=lambda k: needs[k])
    if cat == "hit" and missing_pos:
        return "hit", missing_pos[0]
    return cat, None


def _roll_gauntlet_picks(round_idx, roster_players=None, exclude_ids=None, squad=None, seed=None):
    from dd import _card_pos_code, _is_pitcher_card

    rng = random.Random(seed if seed is not None else (int(round_idx) * 7919 + 16))
    pool = list(roster_players or [])
    if not pool:
        return []
    excl = {int(x) for x in (exclude_ids or ()) if int(x or 0) != 0}
    avail = [p for p in pool if _gauntlet_card_rpid(p) not in excl and _gauntlet_card_id(p) not in excl]
    if len(avail) < 4:
        avail = pool

    idx = max(0, min(len(_GAUNTLET_ROUND_RARITIES) - 1, int(round_idx)))
    tier = _GAUNTLET_ROUND_RARITIES[idx]

    def _in_tier(p):
        ovr = int(p.get("ovr", 0))
        if tier == "diamond":
            return ovr >= 93 or int(p.get("rarity_id", 0)) >= 4
        if tier == "gold":
            return 85 <= ovr <= 92
        if tier == "silver":
            return 78 <= ovr <= 84
        if tier == "bronze":
            return 69 <= ovr <= 77
        return ovr < 69

    cat, target_pos = _gauntlet_choose_category(idx, squad)

    def _in_cat(p, strict_pos=True):
        if cat == "sp":
            return _gauntlet_is_sp(p)
        if cat == "rp":
            return _gauntlet_is_rp(p)
        if _is_pitcher_card(p):
            return False
        if strict_pos and target_pos is not None:
            return _card_pos_code(p) == target_pos
        return True

    # Prefer strict category + target pos + rarity tier; relax rarity tier before relaxing category.
    tier_cat_pos = [p for p in avail if _in_cat(p, True) and _in_tier(p)]
    tier_cat = [p for p in avail if _in_cat(p, False) and _in_tier(p)]
    cat_pos = [p for p in avail if _in_cat(p, True)]
    cat_all = [p for p in avail if _in_cat(p, False)]
    tier_all = [p for p in avail if _in_tier(p)]

    if len(tier_cat_pos) >= 4:
        cand = tier_cat_pos
    elif target_pos is not None and len(cat_pos) >= 4:
        # Relax rarity tier first so exact missing field position stays guaranteed
        cand = cat_pos
    elif len(tier_cat) >= 4:
        cand = tier_cat
    elif len(cat_all) >= 4:
        cand = cat_all
    else:
        cand = list(cat_pos or cat_all or tier_all or avail)
        seen = {_gauntlet_card_rpid(c) for c in cand}
        extras = [p for p in (cat_all + tier_all + avail) if _gauntlet_card_rpid(p) not in seen]
        rng.shuffle(extras)
        cand = cand + extras

    # When relaxing rarity tier for a strict position, sort closest to target tier first with shuffle inside.
    if cand is cat_pos and len(tier_cat_pos) < 4:
        tier_targets = {"diamond": 95, "gold": 88, "silver": 81, "bronze": 73, "common": 62}
        want_ovr = tier_targets.get(tier, 75)
        rng.shuffle(cand)
        cand.sort(key=lambda p: abs(int(p.get("ovr", 75)) - want_ovr))
        cand = cand[:8]
        rng.shuffle(cand)
    else:
        rng.shuffle(cand)

    out = []
    for p in cand[:4]:
        c = dict(p)
        rpid = _gauntlet_card_rpid(c)
        cid = _gauntlet_card_id(c) or rpid
        c["id"] = cid
        c["roster_player_id"] = rpid or cid
        out.append(c)
    return out


def _gauntlet_card_pos_role_attrs(card):
    from dd import _card_pos_code, _is_pitcher_card

    raw_disp = str(card.get("display_position", card.get("role") or card.get("position", ""))).strip().upper()
    if _is_pitcher_card(card):
        if raw_disp == "CP":
            role_int = 2
            disp_pos = "CP"
        elif raw_disp == "RP":
            role_int = 1
            disp_pos = "RP"
        else:
            role_int = 0
            disp_pos = "SP"
        return 0, role_int, disp_pos
    pos_int = _card_pos_code(card)
    if pos_int < 1 or pos_int > 8:
        pos_int = 2
    disp_pos = raw_disp if raw_disp and raw_disp not in ("P", "SP", "RP", "CP") else "1B"
    return pos_int, -1, disp_pos


def _gauntlet_pick_xml(card, tag="arena_card", extra_attrs=None):
    from dd import _card_all_positions_str, _card_ui_attrs, _player_xml

    rpid = _gauntlet_card_rpid(card)
    cid = _gauntlet_card_id(card) or rpid
    ui_attrs = _card_ui_attrs(card)
    handle = ui_attrs["actionshot_handle"]
    team_id = int(card.get("mlb_team_id", card.get("team_id", 0)))
    orig_team_id = int(card.get("original_team_id", team_id))
    pos_int, role_int, disp_pos = _gauntlet_card_pos_role_attrs(card)
    extra = {
        **ui_attrs,
        "id": cid,
        "item_mlb_player_id": cid,
        "roster_id": cid,
        "roster_player_id": rpid or cid,
        "rank": int(card.get("rank", card.get("ovr", 75))),
        "ovr": int(card.get("ovr", card.get("rank", 75))),
        "display_position": disp_pos,
        "position": pos_int,
        "role": role_int,
        "series_id": int(card.get("series_id", 1337)),
        "i_am_legend": _bool_str(bool(card.get("i_am_legend", False))),
        "team_id": team_id,
        "mlb_team_id": team_id,
        "original_team_id": orig_team_id,
        "all_positions": _card_all_positions_str(card),
    }
    if handle:
        extra["has_actionshot"] = "true"
    if extra_attrs:
        extra.update(extra_attrs)
    return _player_xml(card, tag, extra)


_GAUNTLET_TIER_TO_SHIELD = {
    "diamond": 0,
    "gold": 1,
    "silver": 2,
    "bronze": 3,
    "common": 4,
}


def _gauntlet_picks_response_xml(st):
    ds = int(st.get("draft_state", -1))
    wins = int(st.get("wins", 0))
    losses = int(st.get("losses", 0))
    pool = st.get("pick_pool", [])
    round_1based = 0 if ds < 0 else min(25, ds + 1)
    cur_tier = _GAUNTLET_ROUND_RARITIES[max(0, min(len(_GAUNTLET_ROUND_RARITIES) - 1, ds))]
    shield_idx = _GAUNTLET_TIER_TO_SHIELD.get(cur_tier, 0)
    rem_rarities = _gauntlet_remaining_rarities(ds)
    picks_xml = "".join(_gauntlet_pick_xml(c) for c in pool)
    return (
        elem("arena_cards", {
            "count": len(pool),
            "draft_state": ds,
            "wins": wins,
            "losses": losses,
        }, picks_xml)
        + elem("draft_state", {"draft_round": round_1based})
        + elem("eabezmx", {
            "pdbd1zxz": shield_idx,  # ui_hash == 0xc11e1a1e (active rarity shield 0..4: Diamond..Common)
            "round": round_1based,
            **rem_rarities,
        })
    )


def _gauntlet_sync_groups(st):
    from dd import _card_pos_code, _is_pitcher_card

    squad = st.get("squad", [])
    groups = st.setdefault("groups", {"lineup": [], "bench": [], "starters": [], "relief": []})
    for g in ("lineup", "bench", "starters", "relief"):
        groups.setdefault(g, [])
    by_id = {_gauntlet_card_id(c): c for c in squad if _gauntlet_card_id(c)}
    # Prune stale IDs
    for g in ("lineup", "bench", "starters", "relief"):
        groups[g] = [int(cid) for cid in groups[g] if int(cid) in by_id]
    placed = {cid for g in ("lineup", "bench", "starters", "relief") for cid in groups[g]}
    used_pos = {
        _card_pos_code(by_id[cid])
        for cid in groups["lineup"]
        if cid in by_id and 1 <= _card_pos_code(by_id[cid]) <= 8
    }
    unplaced_hitters = []
    for card in squad:
        cid = _gauntlet_card_id(card)
        if not cid or cid in placed:
            continue
        if _is_pitcher_card(card):
            if _gauntlet_is_sp(card):
                if len(groups["starters"]) < 5:
                    groups["starters"].append(cid)
                else:
                    groups["relief"].append(cid)
            else:
                if len(groups["relief"]) < 7:
                    groups["relief"].append(cid)
                else:
                    groups["starters"].append(cid)
            placed.add(cid)
        else:
            unplaced_hitters.append(card)
    # First assign hitters filling unique starting positions 1..8
    still_unplaced = []
    for card in unplaced_hitters:
        cid = _gauntlet_card_id(card)
        pcode = _card_pos_code(card)
        if len(groups["lineup"]) < 8 and 1 <= pcode <= 8 and pcode not in used_pos:
            groups["lineup"].append(cid)
            used_pos.add(pcode)
            placed.add(cid)
        else:
            still_unplaced.append(card)
    # Then fill any remaining lineup slots up to 8, and overflow hitters to bench
    for card in still_unplaced:
        cid = _gauntlet_card_id(card)
        if len(groups["lineup"]) < 8:
            groups["lineup"].append(cid)
        else:
            groups["bench"].append(cid)
        placed.add(cid)


def _gauntlet_compute_stats(st):
    from dd import _clamp_stat, _is_pitcher_card

    groups = st.get("groups", {})
    by_id = {_gauntlet_card_id(c): c for c in st.get("squad", []) if _gauntlet_card_id(c)}
    hitter_weighted = []
    for group_name, weight in (("lineup", 2), ("bench", 1)):
        for cid in groups.get(group_name, []):
            card = by_id.get(int(cid))
            if card:
                hitter_weighted.append((card, weight))
    pitcher_cards = []
    for group_name in ("starters", "relief"):
        for cid in groups.get(group_name, []):
            card = by_id.get(int(cid))
            if card:
                pitcher_cards.append(card)
    if not hitter_weighted and not pitcher_cards:
        for card in st.get("squad", []):
            if _is_pitcher_card(card):
                pitcher_cards.append(card)
            else:
                hitter_weighted.append((card, 1))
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


def _gauntlet_lineup_xml(profile):
    from dd import (
        _POS_VAL_TO_NAME,
        _RELIEF_DISPLAY_ORDERS,
        _card_all_positions_str,
        _card_ui_attrs,
        _lineup_slot_pos_value,
        _player_xml,
    )

    st = _ensure_gauntlet_state(profile)
    _gauntlet_sync_groups(st)
    by_id = {_gauntlet_card_id(c): c for c in st.get("squad", []) if _gauntlet_card_id(c)}
    groups = st.get("groups", {})
    group_chunks = []
    used_lineup_pos = set()
    for group_name in ("lineup", "bench", "starters", "relief"):
        ids = groups.get(group_name, [])
        items_xml = []
        for idx, cid in enumerate(ids):
            card = by_id.get(int(cid))
            if not card:
                continue
            pos_val = _lineup_slot_pos_value(group_name, card, used_lineup_pos)
            rpid = _gauntlet_card_rpid(card) or int(cid)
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
                "id": int(cid),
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
        if group_name == "lineup" and 0 <= int(st.get("draft_state", -1)) < 25 and len(items_xml) < 8:
            # Placeholders (id="-2") tell func_001B12FC that starting lineup spots are still open
            # so hovering a hitter auto-selects LINEUP (tab 1) instead of BENCH (tab 2).
            open_positions = [p for p in range(1, 9) if p not in used_lineup_pos]
            for pos_val in open_positions:
                if len(items_xml) >= 8:
                    break
                slot_idx = len(items_xml)
                items_xml.append(elem("position", {
                    "slot": slot_idx,
                    "is_active": 0,
                    "id": -2,
                    "roster_id": -2,
                    "roster_player_id": -2,
                    "pos_value": pos_val,
                    "in_squad": 0,
                    "display_position": _POS_VAL_TO_NAME.get(pos_val, "1B"),
                    "display_order": str(slot_idx + 1),
                    "first_name": "",
                    "last_name": "",
                    "name": "",
                    "bat_hand": "",
                    "throw_hand": "",
                    "rank": "",
                    "ovr": "",
                    "team": 30,
                    "mlb_team_color": 30,
                    "rarity_id": 0,
                    "legend": 0,
                }))
        group_chunks.append(elem(group_name, {"count": len(items_xml)}, "".join(items_xml)))
    stats = _gauntlet_compute_stats(st)
    group_chunks.append(elem("stats", stats))
    wins = int(st.get("wins", 0))
    br_rank = min(6, max(0, wins // 3))
    return elem("arena_lineups", {
        "id": profile.player_id,
        "name": "Battle Royale",
        "squad_type": "gaunt",
        "draft_state": int(st.get("draft_state", -1)),
        "wins": wins,
        "losses": int(st.get("losses", 0)),
        "rank": br_rank,
    }, "".join(group_chunks))


def _gauntlet_pick_reward_card(pool, tier, idx):
    if not pool:
        return None
    if tier == "diamond":
        cand = [p for p in pool if int(p.get("ovr", 0)) >= 93 or int(p.get("rarity_id", 0)) >= 4]
    elif tier == "gold":
        cand = [p for p in pool if 85 <= int(p.get("ovr", 0)) <= 92]
    elif tier == "silver":
        cand = [p for p in pool if 78 <= int(p.get("ovr", 0)) <= 84]
    else:
        cand = [p for p in pool if 69 <= int(p.get("ovr", 0)) <= 77]
    src = cand if cand else pool
    return dict(src[idx % len(src)])


def _gauntlet_rewards_xml(st, roster_players=None):
    wins = int(st.get("wins", 0))
    losses = int(st.get("losses", 0))
    milestones = (
        (2, "bronze"),
        (6, "silver"),
        (12, "gold"),
        (20, "diamond"),
    )
    pool = sorted(list(roster_players or []), key=lambda p: (int(p.get("ovr", 0)), int(p.get("id", 0))))
    milestone_cards = [
        (req_w, tier, _gauntlet_pick_reward_card(pool, tier, idx))
        for idx, (req_w, tier) in enumerate(milestones)
    ]
    card_xmls = []
    for req_w, _tier, base in milestone_cards:
        if wins >= req_w and base is not None:
            card_xmls.append(_gauntlet_pick_xml(base, "card", {
                "wins": req_w,
                "unlocked": _bool_str(True),
            }))
    next_ms = next(((w, t, c) for w, t, c in milestone_cards if w > wins), milestone_cards[-1])
    next_w, _next_tier, up_card = next_ms
    if up_card is not None:
        upcoming_xml = _gauntlet_pick_xml(up_card, "upcoming", {
            "wins": next_w,
            "next_wins": next_w,
        })
    else:
        upcoming_xml = elem("upcoming", {"wins": next_w, "next_wins": next_w, "name": ""})
    is_over = 1 if (losses >= 2 or wins >= 20) else 0
    return (
        elem("rewards", {"wins": wins, "losses": losses, "count": len(card_xmls)}, "".join(card_xmls))
        + upcoming_xml
        + elem("over", {"over": is_over})
    )


def _handle_gauntlet_route(route, profile, params, roster_players=None):
    st = _ensure_gauntlet_state(profile)

    if route == "arena_gauntlet.get_gauntlet_price":
        return elem("gauntlet_price", {"price": GAUNTLET_PRICE, "gauntlet_price": GAUNTLET_PRICE})

    if route == "arena_gauntlet.pay_gauntlet":
        if int(profile.stubs) < GAUNTLET_PRICE:
            return elem("gauntlet", {"status": "insufficient_stubs", "success": "false", "stubs": int(profile.stubs), "gauntlet_price": GAUNTLET_PRICE})
        _add_stubs(profile, -GAUNTLET_PRICE)
        st.update({
            "active": True,
            "entry_paid": True,
            "wins": 0,
            "losses": 0,
            "draft_state": 0,
            "squad": [],
            "groups": {"lineup": [], "bench": [], "starters": [], "relief": []},
            "rewards_claimed": [],
            "pick_pool": _roll_gauntlet_picks(0, roster_players, squad=[], seed=_next_id(profile)),
        })
        profile.save()
        picks_xml = "".join(_gauntlet_pick_xml(c) for c in st["pick_pool"])
        return elem("gauntlet", {
            "status": "ok",
            "success": "true",
            "active": "true",
            "draft_state": 0,
            "wins": 0,
            "losses": 0,
            "stubs": int(profile.stubs),
            "gauntlet_price": GAUNTLET_PRICE,
        }, picks_xml)

    if route == "arena_squad.delete_gauntlet":
        profile.data["gauntlet"] = _default_gauntlet_state()
        profile.save()
        return elem("gauntlet", {"status": "deleted", "active": "false", "draft_state": -1, "wins": 0})

    if route == "arena_squad.view_picks":
        ds = int(st.get("draft_state", -1))
        if 0 <= ds < 25 and not st.get("pick_pool"):
            excl = [_gauntlet_card_rpid(c) for c in st.get("squad", [])]
            st["pick_pool"] = _roll_gauntlet_picks(ds, roster_players, exclude_ids=excl, squad=st.get("squad", []))
            profile.save()
        return _gauntlet_picks_response_xml(st)

    if route == "arena_squad.pick_card":
        picked_id = bounded_int(params.get("item_mlb_player_id", params.get("roster_id", params.get("id", 0))), 0)
        pool = st.get("pick_pool", [])
        chosen = next(
            (c for c in pool if picked_id in (_gauntlet_card_id(c), _gauntlet_card_rpid(c), int(c.get("item_mlb_player_id", 0) or 0))),
            None,
        )
        if chosen is None and pool:
            chosen = pool[0]
        if chosen is not None:
            st.setdefault("squad", []).append(dict(chosen))
            _gauntlet_sync_groups(st)
            st["draft_state"] = max(0, int(st.get("draft_state", 0))) + 1
            if st["draft_state"] >= 25:
                st["pick_pool"] = []
            else:
                excl = [_gauntlet_card_rpid(c) for c in st.get("squad", [])]
                st["pick_pool"] = _roll_gauntlet_picks(
                    st["draft_state"],
                    roster_players,
                    exclude_ids=excl,
                    squad=st.get("squad", []),
                    seed=st["draft_state"] * 31 + picked_id,
                )
            profile.save()
        return _gauntlet_picks_response_xml(st)

    if route == "arena_squad.view_rewards":
        return _gauntlet_rewards_xml(st, roster_players=roster_players)

    return None


# ---------------------------------------------------------------------------
# Unified Game Routes (mlb_game.*) & History
# ---------------------------------------------------------------------------
def _parse_int_csv(val):
    if val is None:
        return []
    if isinstance(val, list):
        return [bounded_int(x, 0, minimum=0) for x in val]
    text = str(val).strip()
    if not text:
        return []
    return [bounded_int(x, 0, minimum=0) for x in text.split(",") if x.strip() != ""]


def _parse_opt_int(val):
    if val is None or isinstance(val, bool):
        return None
    text = str(val).strip()
    if text == "":
        return None
    try:
        return int(text)
    except (TypeError, ValueError):
        return None


def _parse_mlb16_game_data(profile, params, files):
    raw_gd = (params or {}).get("game_data")
    if raw_gd is None and files and "game_data" in files:
        raw_gd = files["game_data"].get("data")
    if isinstance(raw_gd, (bytes, bytearray)):
        raw_gd = raw_gd.decode("utf-8", errors="ignore")

    gd = None
    if isinstance(raw_gd, dict):
        gd = raw_gd
    elif isinstance(raw_gd, str) and raw_gd.strip():
        try:
            parsed = json.loads(raw_gd)
            if isinstance(parsed, dict):
                gd = parsed
        except (TypeError, ValueError):
            gd = None

    raw_state = str((params or {}).get("game_state") or "").strip().upper()
    if gd is None and not raw_state:
        return None

    gd = gd or {}
    general = gd.get("general") if isinstance(gd.get("general"), dict) else {}
    game_stats = gd.get("game_stats") if isinstance(gd.get("game_stats"), dict) else {}
    box_score = gd.get("box_score") if isinstance(gd.get("box_score"), dict) else {}
    pitcher_hl = gd.get("pitcher_highlights") if isinstance(gd.get("pitcher_highlights"), dict) else {}
    game_log_obj = gd.get("game_log") if isinstance(gd.get("game_log"), dict) else {}

    box_home = box_score.get("home_team") if isinstance(box_score.get("home_team"), dict) else {}
    box_away = box_score.get("away_team") if isinstance(box_score.get("away_team"), dict) else {}
    gs_home = game_stats.get("home_team") if isinstance(game_stats.get("home_team"), dict) else {}
    gs_away = game_stats.get("away_team") if isinstance(game_stats.get("away_team"), dict) else {}

    game_state = raw_state or str(
        general.get("home_game_state") or general.get("away_game_state") or ""
    ).strip().upper()

    is_friendly_quit = game_state in ("FRIENDLY_QUIT", "FRIENDLY_QUIT_ON")
    is_local_quit = game_state in ("QUIT", "FORFEIT", "CONCEDE")
    is_opp_quit = game_state in ("QUIT_ON", "FORFEIT_ON", "CONCEDE_ON", "DISCONNECTED_ON")

    if "is_complete" in general:
        gen_is_complete = _truthy(general.get("is_complete"))
    elif gd:
        gen_is_complete = game_state == "FINISHED"
    else:
        gen_is_complete = not (is_local_quit or is_friendly_quit)

    if gd and ("is_complete" in general) and (not gen_is_complete) and (not is_friendly_quit) and (not is_opp_quit):
        is_local_quit = True

    home_team = _parse_opt_int(gd.get("home_team"))
    if home_team is None:
        home_team = _parse_opt_int(general.get("home_mlb_team_id"))
    if home_team is None:
        home_team = _parse_opt_int(box_home.get("team_id"))

    away_team = _parse_opt_int(gd.get("away_team"))
    if away_team is None:
        away_team = _parse_opt_int(general.get("away_mlb_team_id"))
    if away_team is None:
        away_team = _parse_opt_int(box_away.get("team_id"))

    home_player_id = _parse_opt_int(general.get("home_player_id"))
    away_player_id = _parse_opt_int(general.get("away_player_id"))
    cpu_team = _parse_opt_int(gd.get("cpu_team"))

    is_ai_game = _truthy((params or {}).get("game_is_ai", general.get("is_ai_game", False))) or (
        cpu_team is not None and cpu_team >= 0
    )

    if home_player_id == profile.player_id or home_team == profile.player_id:
        player_is_home = True
    elif away_player_id == profile.player_id or away_team == profile.player_id:
        player_is_home = False
    else:
        player_is_home = True

    if player_is_home:
        home_team = profile.player_id
        if away_team is None or away_team < 0:
            away_team = cpu_team if (is_ai_game and cpu_team is not None and cpu_team >= 0) else 20001
        elif is_ai_game and cpu_team is not None and cpu_team >= 0 and away_team == profile.player_id:
            away_team = cpu_team
    else:
        away_team = profile.player_id
        if home_team is None or home_team < 0:
            home_team = cpu_team if (is_ai_game and cpu_team is not None and cpu_team >= 0) else 20001
        elif is_ai_game and cpu_team is not None and cpu_team >= 0 and home_team == profile.player_id:
            home_team = cpu_team

    away_inning_runs = _parse_int_csv(box_away.get("r"))
    home_inning_runs = _parse_int_csv(box_home.get("r"))
    away_inning_hits = _parse_int_csv(box_away.get("h"))
    home_inning_hits = _parse_int_csv(box_home.get("h"))
    away_inning_err = _parse_int_csv(box_away.get("e"))
    home_inning_err = _parse_int_csv(box_home.get("e"))

    home_runs = _parse_opt_int(gs_home.get("b_runs"))
    if home_runs is None:
        home_runs = sum(home_inning_runs) if home_inning_runs else 0
    away_runs = _parse_opt_int(gs_away.get("b_runs"))
    if away_runs is None:
        away_runs = sum(away_inning_runs) if away_inning_runs else 0

    home_hits = _parse_opt_int(gs_home.get("b_hits"))
    if home_hits is None:
        home_hits = sum(home_inning_hits) if home_inning_hits else 0
    away_hits = _parse_opt_int(gs_away.get("b_hits"))
    if away_hits is None:
        away_hits = sum(away_inning_hits) if away_inning_hits else 0

    home_errors = _parse_opt_int(gs_home.get("f_errors"))
    if home_errors is None:
        home_errors = sum(home_inning_err) if home_inning_err else 0
    away_errors = _parse_opt_int(gs_away.get("f_errors"))
    if away_errors is None:
        away_errors = sum(away_inning_err) if away_inning_err else 0

    innings = _parse_opt_int(game_stats.get("innings"))
    if innings is None:
        last_h = _parse_opt_int(box_home.get("last_inning")) or 0
        last_a = _parse_opt_int(box_away.get("last_inning")) or 0
        innings = max(last_h, last_a, len(away_inning_runs), len(home_inning_runs))
    innings = max(0, innings)

    skill_level = _parse_opt_int(gd.get("skill_level"))
    game_uuid = str((params or {}).get("game_uuid") or general.get("game_uuid") or "").strip()
    game_type = str(general.get("game_mode") or "ARENA").strip().upper() or "ARENA"
    game_log_text = str(game_log_obj.get("data") or "")

    my_gs, opp_gs = (gs_home, gs_away) if player_is_home else (gs_away, gs_home)

    return {
        "game_state": game_state,
        "is_friendly_quit": is_friendly_quit,
        "is_local_quit": is_local_quit,
        "is_opp_quit": is_opp_quit,
        "gen_is_complete": gen_is_complete,
        "is_ai_game": is_ai_game,
        "cpu_team": "" if (cpu_team is None or cpu_team < 0) else cpu_team,
        "home_team": home_team,
        "away_team": away_team,
        "home_player_id": home_player_id if home_player_id is not None else (profile.player_id if player_is_home else 0),
        "away_player_id": away_player_id if away_player_id is not None else (0 if player_is_home else profile.player_id),
        "player_is_home": player_is_home,
        "my_runs": home_runs if player_is_home else away_runs,
        "opp_runs": away_runs if player_is_home else home_runs,
        "my_hits": home_hits if player_is_home else away_hits,
        "opp_hits": away_hits if player_is_home else home_hits,
        "my_errors": home_errors if player_is_home else away_errors,
        "opp_errors": away_errors if player_is_home else home_errors,
        "my_gs": my_gs,
        "opp_gs": opp_gs,
        "innings": innings,
        "away_inning_runs": away_inning_runs,
        "home_inning_runs": home_inning_runs,
        "win_p_name": str(pitcher_hl.get("win_p_name") or ""),
        "lose_p_name": str(pitcher_hl.get("lose_p_name") or ""),
        "save_p_name": str(pitcher_hl.get("save_p_name") or ""),
        "skill_level": skill_level,
        "game_uuid": game_uuid,
        "game_type": game_type,
        "game_log_text": game_log_text,
    }


def _mlb_game_list_xml(profile, params=None):
    from dd import _parse_saved_boxscore, _resolve_summary_team_ids, _resolve_team_summary_meta

    params = params or {}
    games = list(reversed(profile.data.get("games", []) or []))
    type_filter = str(params.get("type_filter") or params.get("game_mode") or "").strip().lower()
    if type_filter and type_filter not in ("all", "0"):
        games = [g for g in games if type_filter in str(g.get("game_type", "")).lower()]
    page = max(1, bounded_int(params.get("page", 1), 1, minimum=1))
    per_page = max(1, min(50, bounded_int(params.get("per_page", 20), 20, minimum=1)))
    start = (page - 1) * per_page
    slice_games = games[start:start + per_page]
    total_pages = max(1, (len(games) + per_page - 1) // per_page) if games else 1

    rows = []
    for g in slice_games:
        gid = int(g.get("id", 0))
        home_id, away_id = _resolve_summary_team_ids(profile, g)
        home_name, home_loc, home_owner, _hr, (hh, hs, hb) = _resolve_team_summary_meta(profile, home_id)
        away_name, away_loc, away_owner, _ar, (ah, asat, ab) = _resolve_team_summary_meta(profile, away_id)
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
        innings = max(0, int(g.get("innings", 9)))

        is_fq = bool(g.get("friendly_quit"))
        if "home_won" in g and str(g["home_won"]).strip() != "":
            home_won = str(g["home_won"]).strip().lower() in ("true", "1")
        else:
            home_won = bool(g.get("won", True)) == player_is_home

        saved_away_r = g.get("away_inning_runs")
        saved_home_r = g.get("home_inning_runs")
        if isinstance(saved_away_r, list) and isinstance(saved_home_r, list) and (saved_away_r or saved_home_r):
            box_away_r = [bounded_int(x, 0, minimum=0) for x in saved_away_r]
            box_home_r = [bounded_int(x, 0, minimum=0) for x in saved_home_r]
        else:
            parsed_box = _parse_saved_boxscore(profile, g)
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
            for r_idx in range(away_runs):
                raw_away_inn[r_idx % max(1, min(max(1, innings), num_innings))] += 1
            for r_idx in range(home_runs):
                raw_home_inn[r_idx % max(1, min(max(1, innings), num_innings))] += 1

        start_inn = max(0, num_innings - 9)
        inn_attrs = {}
        for i in range(9):
            src_idx = start_inn + i
            inn_attrs[f"inning_{i + 1}"] = src_idx + 1
            inn_attrs[f"away_runs_{i + 1}"] = raw_away_inn[src_idx]
            inn_attrs[f"home_runs_{i + 1}"] = raw_home_inn[src_idx]

        ts_str = str(g.get("timestamp", _now_iso()))
        display_date = ts_str[:10] if len(ts_str) >= 10 else ts_str
        home_full_name = f"{home_loc} {home_name}".strip() if home_loc and home_loc.lower() not in home_name.lower() else home_name
        away_full_name = f"{away_loc} {away_name}".strip() if away_loc and away_loc.lower() not in away_name.lower() else away_name

        if is_fq:
            home_disp_res, away_disp_res = "", ""
            winner_name = ""
            winning_tid = home_id
        elif home_won:
            home_disp_res, away_disp_res = "W", "L"
            winner_name = home_owner
            winning_tid = home_id
        else:
            home_disp_res, away_disp_res = "L", "W"
            winner_name = away_owner
            winning_tid = away_id

        game_mode = str(g.get("game_mode") or g.get("game_type") or "ARENA").strip().upper() or "ARENA"
        game_uuid = str(g.get("game_uuid") or f"game-{gid}")
        header_label = "DIAMOND DYNASTY" if game_mode == "ARENA" else game_mode.replace("_", " ")

        rows.append(elem("game", {
            "id": gid,
            "mlb_game_id": gid,
            "game_id": gid,
            "game_uuid": game_uuid,
            "game_mode": game_mode,
            "game_type": str(g.get("game_type", "ARENA")),
            "aaaaaaadyjjy": header_label,  # ui_hash == 0xf96a6a7c (ol_GameHistory scoreboard header)
            "date": ts_str,
            "display_date": display_date,
            "created_at": ts_str,
            "home_player_id": int(g.get("home_player_id", home_id)),
            "away_player_id": int(g.get("away_player_id", away_id)),
            "home_mlb_team_id": home_id,
            "away_mlb_team_id": away_id,
            "winning_mlb_team_id": winning_tid,
            "home_name": home_owner,
            "away_name": away_owner,
            "home_team_name": home_name,
            "away_team_name": away_name,
            "home_full_name": home_full_name,
            "away_full_name": away_full_name,
            "home_display_result": home_disp_res,
            "away_display_result": away_disp_res,
            "home_score": home_runs,
            "away_score": away_runs,
            "home_runs": home_runs,
            "away_runs": away_runs,
            "home_hits": home_hits,
            "away_hits": away_hits,
            "home_errors": home_err,
            "away_errors": away_err,
            "innings": innings,
            "home_color_h": hh,
            "home_color_s": hs,
            "home_color_b": hb,
            "away_color_h": ah,
            "away_color_s": asat,
            "away_color_b": ab,
            "winner": winner_name,
            "won": _bool_str(bool(g.get("won", False))),
            **inn_attrs,
        }))
    return elem(
        "games",
        {
            "count": len(slice_games),
            "total_pages": total_pages,
            "page": page,
            "dynamic_filters": "ALL,ARENA,LEAGUES",
            "dynamic_filters_default": "ALL",
        },
        "".join(rows),
    )


def _mlb_game_details_xml(profile, params=None):
    from dd import _resolve_summary_team_ids, _resolve_team_summary_meta

    gid = bounded_int((params or {}).get("mlb_game_id", (params or {}).get("game_id", (params or {}).get("id", 0))), 0)
    games = profile.data.get("games", []) or []
    g = next((x for x in games if int(x.get("id", 0)) == gid), games[-1] if games else {})
    actual_gid = int(g.get("id", gid))
    home_id, away_id = _resolve_summary_team_ids(profile, g)
    home_name, _hl, _ho, _hr, _hc = _resolve_team_summary_meta(profile, home_id)
    away_name, _al, _ao, _ar, _ac = _resolve_team_summary_meta(profile, away_id)
    player_is_home = (home_id == profile.player_id) or (away_id != profile.player_id)

    my_runs = int(g.get("my_runs", 0))
    opp_runs = int(g.get("opp_runs", 0))
    my_hits = int(g.get("my_hits", 0))
    opp_hits = int(g.get("opp_hits", 0))
    home_runs, away_runs = (my_runs, opp_runs) if player_is_home else (opp_runs, my_runs)
    home_hits, away_hits = (my_hits, opp_hits) if player_is_home else (opp_hits, my_hits)
    innings = max(0, int(g.get("innings", 9)))

    gl_entry = (profile.data.get("game_logs") or {}).get(str(actual_gid)) or {}
    log_text = str(gl_entry.get("game_log") or g.get("summary_text") or "").strip()
    if not log_text:
        log_text = f"{away_name} {away_runs}, {home_name} {home_runs} ({innings} innings)"

    def _team_box(tid, tname, runs, hits, opp_r, opp_h):
        return elem(
            "team",
            {"team_id": tid, "team_name": tname},
            elem("batting_stats", {"count": 0})
            + elem("batting_totals", {"p_inx": -1, "player_name": "TOTALS", "ab": 0, "r": runs, "h": hits, "rbi": runs, "bb": 0, "so": 0})
            + elem("pitching_stats", {"count": 0})
            + elem("pitching_totals", {"p_inx": -1, "player_name": "TOTALS", "ip": f"{innings}.0", "r": opp_r, "h": opp_h, "er": opp_r, "bb": 0, "so": 0})
            + elem("pinch_hitters", {"count": 0})
            + elem("pinch_runners", {"count": 0})
            + elem("highlights", {"count": 0}),
        )

    return elem(
        "game",
        {
            "id": actual_gid,
            "mlb_game_id": actual_gid,
            "game_id": actual_gid,
            "home_score": home_runs,
            "away_score": away_runs,
            "game_log": log_text,
        },
        elem("game_log", text=log_text)
        + elem(
            "box_score",
            {},
            _team_box(away_id, away_name, away_runs, away_hits, home_runs, home_hits)
            + _team_box(home_id, home_name, home_runs, home_hits, away_runs, away_hits),
        ),
    )


# ---------------------------------------------------------------------------
# Card Collection, Quick Sell & Player Card (MLB 16 ol_CardCollection)
# ---------------------------------------------------------------------------
_DEFAULT_BRAND_NAMES = {
    0: "Ritual",
    1: "Louisville Slugger^r^",
    2: "Marucci^r^",
    3: "Mizuno^r^",
    4: "Rawlings^r^",
    5: "Nike^r^",
    6: "Franklin^r^",
    7: "Under Armour^r^",
    8: "Wilson^r^",
    9: "Sam Bat^r^",
    10: "All-Star^r^",
    11: "EvoShield^r^",
    12: "Oakley^r^",
}

_DEFAULT_SLOT_TYPE_NAMES = {
    0: "Bat",
    1: "Batting Gloves",
    2: "Fielding Glove",
    3: "Cleats",
    4: "Catcher Masks",
    5: "Chest Protector",
    6: "Leg Guards",
    7: "Elbow Guard",
    8: "Shin Guard",
    9: "Wrist Brace",
    10: "Compression Sleeve",
    11: "Eyewear",
    12: "Ritual",
}

_DEFAULT_ATTR_SHORT_NAMES = {
    0: "OVR",
    1: "CON",
    3: "PWR",
    5: "BCLT",
    6: "BUNT",
    7: "DRAG",
    8: "PVIS",
    9: "DISC",
    10: "POT",
    11: "DUR",
    12: "SPD",
    13: "STL",
    14: "BRAG",
    15: "ARM",
    16: "ACC",
    17: "FLD",
    18: "REA",
    19: "BLK",
    20: "STA",
    21: "PCLT",
    22: "H/9",
    23: "HR/9",
    24: "K/9",
    25: "BB/9",
}

_DEFAULT_PARTNERSHIP_BONUSES = {
    10000: "40,000 Per Win",
}

_ITEM_META_MAPS_CACHE = {}

_RADAR_STAT_DEFAULTS = (
    ("contact_right", 50),
    ("contact_left", 50),
    ("power_right", 50),
    ("power_left", 50),
    ("plate_vision", 50),
    ("fielding_ability", 50),
    ("arm_strength", 50),
    ("reaction_time", 50),
    ("speed", 50),
    ("baserunning_ability", 50),
    ("hits_per_bf", 50),
    ("k_per_bf", 50),
    ("bb_per_bf", 50),
    ("hr_per_bf", 50),
    ("stamina", 50),
    ("bunting_ability", 35),
)


def _item_meta_maps(item_metadata_xml=""):
    cache_key = len(item_metadata_xml or ""), (item_metadata_xml or "")[:64]
    cached = _ITEM_META_MAPS_CACHE.get(cache_key)
    if cached is not None:
        return cached

    brands = dict(_DEFAULT_BRAND_NAMES)
    slot_types = dict(_DEFAULT_SLOT_TYPE_NAMES)
    attribute_types = dict(_DEFAULT_ATTR_SHORT_NAMES)
    partnership_bonuses = dict(_DEFAULT_PARTNERSHIP_BONUSES)

    if item_metadata_xml:
        try:
            root = ET.fromstring(f"<meta>{item_metadata_xml}</meta>")
        except ET.ParseError:
            root = None
        if root is not None:
            for el in root.findall(".//brands/brand"):
                bid = bounded_int(el.attrib.get("id", -1), -1, minimum=-1)
                if bid >= 0 and el.attrib.get("name"):
                    brands[bid] = el.attrib["name"]
            for el in root.findall(".//slot_types/slot_type"):
                sid = bounded_int(el.attrib.get("id", -1), -1, minimum=-1)
                if sid >= 0 and el.attrib.get("name"):
                    slot_types[sid] = el.attrib["name"]
            for el in root.findall(".//attribute_types/attribute_type"):
                aid = bounded_int(el.attrib.get("id", -1), -1, minimum=-1)
                if aid >= 0 and el.attrib.get("short_name"):
                    attribute_types[aid] = el.attrib["short_name"]
            for el in root.findall(".//partnership_bonuses/partnership_bonus"):
                pid = bounded_int(el.attrib.get("id", -1), -1, minimum=-1)
                if pid >= 0 and el.attrib.get("name"):
                    partnership_bonuses[pid] = el.attrib["name"]

    result = {
        "brands": brands,
        "slot_types": slot_types,
        "attribute_types": attribute_types,
        "partnership_bonuses": partnership_bonuses,
    }
    _ITEM_META_MAPS_CACHE[cache_key] = result
    return result


def _collection_dynamic_filter(tag, name, display_name, values, display_values, default_value, tool_tip):
    return elem(tag, {
        "opt_type": "enum",
        "name": name,
        "display_name": display_name,
        "values": ",".join(str(v) for v in values),
        "display_values": ",".join(str(dv) for dv in display_values),
        "tool_tip": tool_tip,
        "min_length": "0",
        "max_length": "0",
        "step": "1",
        "default_value": str(default_value),
        "read_only": "false",
    })


def _normalize_collection_type(params):
    raw_ft = str((params or {}).get("filter_type", "") or "").strip()
    raw_tid = str((params or {}).get("type_id", "") or "").strip()
    mapping = {
        "0": (0, "Mlb Player"),
        "mlb player": (0, "Mlb Player"),
        "mlb_player": (0, "Mlb Player"),
        "mlb players": (0, "Mlb Player"),
        "1": (1, "Stadium"),
        "stadium": (1, "Stadium"),
        "stadiums": (1, "Stadium"),
        "2": (2, "Equipment"),
        "equipment": (2, "Equipment"),
        "3": (3, "Sponsorship"),
        "sponsorship": (3, "Sponsorship"),
        "sponsorships": (3, "Sponsorship"),
        "partnerships": (3, "Sponsorship"),
        "partnership": (3, "Sponsorship"),
        "4": (4, "Item Pack"),
        "item pack": (4, "Item Pack"),
        "item packs": (4, "Item Pack"),
        "pack": (4, "Item Pack"),
        "packs": (4, "Item Pack"),
    }
    for cand in (raw_ft, raw_tid):
        if not cand or cand == "-1":
            continue
        hit = mapping.get(cand.lower())
        if hit is not None:
            return hit
    return (0, "Mlb Player")


def _collection_series_filter(raw_series):
    s = str(raw_series or "").strip()
    low = s.lower()
    if low in ("live series", "live", "1337"):
        return "Live Series"
    if low in ("legend series", "legend", "legends", "10003"):
        return "Legend Series"
    return "All"


def _card_matches_series(card, series_filter):
    ser = int(card.get("series_id", 10003 if card.get("i_am_legend") else 1337))
    if series_filter == "Live Series":
        return ser != 10003 and not bool(card.get("i_am_legend", False))
    if series_filter == "Legend Series":
        return ser == 10003 or bool(card.get("i_am_legend", False))
    return True


def _resolve_collection_special(raw_spec, spec_vals, spec_disp, default_val):
    s = str(raw_spec or "").strip()
    if not s:
        return default_val
    if s in spec_vals:
        return s
    low = s.lower()
    for v in spec_vals:
        if str(v).lower() == low:
            return v
    for v, dv in zip(spec_vals, spec_disp):
        if str(dv).strip().lower() == low:
            return v
    return default_val


_COLLECTION_RARITY_SERIES = (
    ("Diamond", "DIAMOND", 4),
    ("Gold", "GOLD", 3),
    ("Silver", "SILVER", 2),
    ("Bronze", "BRONZE", 1),
    ("Common", "COMMON", 0),
)
_COLLECTION_RARITY_ID_BY_KEY = {k: rid for k, _d, rid in _COLLECTION_RARITY_SERIES}


def _collection_rarity_series_options(items, raw_series):
    present = {int(it.get("rarity_id", -1)) for it in items}
    vals = ["Default Series"]
    disp = ["ALL RARITIES"]
    for key, label, rid in _COLLECTION_RARITY_SERIES:
        if rid in present:
            vals.append(key)
            disp.append(label)
    cur = _resolve_collection_special(raw_series, vals, disp, "Default Series")
    want_rarity = _COLLECTION_RARITY_ID_BY_KEY.get(cur)
    return vals, disp, cur, want_rarity


def _collection_player_item_xml(card, quantity, in_squad):
    from dd import _card_ui_attrs, _player_xml

    rpid = int(card.get("roster_player_id", card.get("id", 0)))
    cid = int(card.get("id", rpid))
    ovr = int(card.get("rank", card.get("ovr", 70)))
    ser = int(card.get("series_id", 10003 if card.get("i_am_legend") else 1337))
    tid = int(card.get("mlb_team_id", card.get("team_id", 0)))
    disp_pos = str(card.get("display_position", card.get("role") or card.get("position", "")) or "")
    is_pit = bool(card.get("is_pitcher")) or disp_pos.upper() in ("SP", "RP", "CP", "P")
    first_name = str(card.get("first_name", "") or "")
    last_name = str(card.get("last_name", "") or "")
    full_name = str(card.get("name") or f"{first_name} {last_name}").strip()
    if not first_name and not last_name and full_name:
        parts = full_name.split(None, 1)
        first_name = parts[0]
        last_name = parts[1] if len(parts) > 1 else ""

    extra = dict(_card_ui_attrs(card))
    handle = str(extra.get("actionshot_handle", "") or "")
    extra.update({
        "id": cid,
        "item_id": cid,
        "roster_player_id": rpid,
        "type_id": 0,
        "series_id": ser,
        "first_name": first_name,
        "last_name": last_name,
        "name": full_name,
        "display_position": disp_pos,
        "position": disp_pos,
        "rank": ovr,
        "ovr": ovr,
        "team_id": tid,
        "mlb_team_id": tid,
        "i_am_legend": _bool_str(bool(card.get("i_am_legend", False))),
        "quantity": int(quantity),
        "in_squad": 1 if in_squad else 0,
        "is_hitter": 0 if is_pit else 1,
        "pitch_velocity": int(card.get("velocity", 50)),
        "pitch_control": int(card.get("control", 50)),
        "pitch_movement": int(card.get("movement", 50)),
        "quick_sell_value": _quick_sell_value(card),
        "is_discovered": 0,
        "discovery_date": "",
        "discovery_username": "",
    })
    for stat_key, default_val in _RADAR_STAT_DEFAULTS:
        if stat_key not in card or card.get(stat_key) is None:
            extra[stat_key] = default_val
        else:
            extra[stat_key] = int(card.get(stat_key, default_val))
    if handle:
        extra["has_actionshot"] = "true"
    return _player_xml(card, "item", extra)


def _inventory_view_collection_xml(profile, params, catalog_items=None, roster_players=None, item_metadata_xml=""):
    from dd import MLB_TEAM_META, _catalog_item_xml_attrs, _in_squad_ids, _pack_item_attrs

    params = params or {}
    meta = _item_meta_maps(item_metadata_xml)
    brands = meta["brands"]
    slot_types = meta["slot_types"]
    attr_short_names = meta["attribute_types"]
    partnership_bonuses = meta["partnership_bonuses"]

    type_id, type_str = _normalize_collection_type(params)
    type_vals = ["Mlb Player", "Stadium", "Equipment", "Sponsorship", "Item Pack"]
    type_disp = ["MLB PLAYERS", "STADIUMS", "EQUIPMENT", "SPONSORSHIPS", "ITEM PACKS"]

    inv = profile.data.get("inventory", {}) or {}
    owned_items = profile.data.get("items", {}) or {}
    squad_ids = _in_squad_ids(profile)
    cat_list = [it for it in (catalog_items or []) if isinstance(it, dict)]

    rows = []
    if type_id == 0:
        series_vals = ["All", "Live Series", "Legend Series"]
        series_disp = ["ALL SERIES", "LIVE SERIES", "LEGEND SERIES"]
        cur_series = _collection_series_filter(params.get("filter_series", ""))

        spec_vals = ["Owned"] + (["All"] if cur_series == "Legend Series" else []) + [str(i) for i in range(30)] + ["30"]
        spec_disp = (
            ["MY CARDS"]
            + (["ALL LEGENDS"] if cur_series == "Legend Series" else [])
            + [f"{MLB_TEAM_META[i][0]} {MLB_TEAM_META[i][1]}".upper() for i in range(30)]
            + ["FREE AGENTS"]
        )
        raw_spec = str(params.get("filter_special", "") or "").strip()
        if not raw_spec:
            raw_team = str(params.get("team_id", "") or "").strip()
            if raw_team.isdigit() and 0 <= int(raw_team) <= 30:
                raw_spec = raw_team
        cur_special = _resolve_collection_special(raw_spec, spec_vals, spec_disp, "Owned")

        owned_by_rpid = {}
        owned_by_id = {}
        owned_cards = []
        for cid_s, card in inv.items():
            if not isinstance(card, dict):
                continue
            try:
                cid_i = int(card.get("id", cid_s))
            except (TypeError, ValueError):
                continue
            if cid_i == -1:
                continue
            rpid = int(card.get("roster_player_id", cid_i))
            qty = max(1, int(card.get("quantity", 1)))
            owned_by_rpid[rpid] = (cid_i, card, qty)
            owned_by_id[cid_i] = (cid_i, card, qty)
            owned_cards.append((cid_i, card, qty))

        entries = []
        if cur_special == "Owned":
            for cid_i, card, qty in owned_cards:
                if _card_matches_series(card, cur_series):
                    entries.append((card, qty, cid_i in squad_ids))
            entries.sort(key=lambda t: (-int(t[0].get("rank", t[0].get("ovr", 70))), str(t[0].get("name", "")).lower()))
        else:
            seen_rpid = set()
            want_team = int(cur_special) if cur_special.isdigit() else None
            # Merge roster_players first
            for rp in (roster_players or []):
                if not isinstance(rp, dict):
                    continue
                if not _card_matches_series(rp, cur_series):
                    continue
                raw_tid = int(rp.get("mlb_team_id", rp.get("team_id", 30)))
                norm_tid = raw_tid if 0 <= raw_tid < 30 else 30
                if want_team is not None and norm_tid != want_team:
                    continue
                rpid = int(rp.get("roster_player_id", rp.get("id", 0)))
                if rpid in seen_rpid:
                    continue
                seen_rpid.add(rpid)
                owned_hit = owned_by_rpid.get(rpid) or owned_by_id.get(rpid)
                if owned_hit is not None:
                    cid_i, ocard, qty = owned_hit
                    entries.append((ocard, qty, cid_i in squad_ids))
                else:
                    entries.append((rp, 0, False))
            # Also include any owned cards matching the filter not already in roster_players
            for cid_i, card, qty in owned_cards:
                if not _card_matches_series(card, cur_series):
                    continue
                raw_tid = int(card.get("mlb_team_id", card.get("team_id", 30)))
                norm_tid = raw_tid if 0 <= raw_tid < 30 else 30
                if want_team is not None and norm_tid != want_team:
                    continue
                rpid = int(card.get("roster_player_id", cid_i))
                if rpid in seen_rpid:
                    continue
                seen_rpid.add(rpid)
                entries.append((card, qty, cid_i in squad_ids))
            entries.sort(key=lambda t: (
                0 if t[1] > 0 else 1,
                -int(t[0].get("rank", t[0].get("ovr", 70))),
                str(t[0].get("name", "")).lower(),
            ))

        rows = [_collection_player_item_xml(card, qty, in_sq) for card, qty, in_sq in entries]

    elif type_id == 1:
        stadium_cat = [st for st in cat_list if int(st.get("type_id", -1)) == 1]
        series_vals, series_disp, cur_series, want_rarity = _collection_rarity_series_options(
            stadium_cat, params.get("filter_series", ""),
        )
        spec_vals = ["All", "Owned", "0", "5", "4"]
        spec_disp = ["ALL STADIUMS", "MY STADIUMS", "MAJOR LEAGUE", "MINOR LEAGUE", "CLASSIC"]
        raw_spec = str(params.get("filter_special", "") or "").strip()
        cur_special = _resolve_collection_special(raw_spec, spec_vals, spec_disp, "All")

        owned_stadium_set = {int(s) for s in (profile.data.get("stadiums") or []) if str(s).lstrip("-").isdigit()}
        owned_item_counts = {}
        for iid_s, it in owned_items.items():
            if isinstance(it, dict) and int(it.get("type_id", -1)) == 1:
                try:
                    owned_item_counts[int(it.get("id", iid_s))] = max(0, int(it.get("quantity", 1)))
                except (TypeError, ValueError):
                    pass

        stadium_entries = []
        seen_ids = set()
        for st in stadium_cat:
            iid = int(st.get("id", st.get("item_id", 0)))
            sid = int(st.get("stadium_id", -1))
            seen_ids.add(iid)
            qty = owned_item_counts.get(iid, 0)
            if qty == 0 and (sid in owned_stadium_set or iid in owned_stadium_set):
                qty = 1
            st_type = int(st.get("stadium_type_id", 0))
            if cur_special == "Owned" and qty <= 0:
                continue
            if cur_special in ("0", "4", "5") and st_type != int(cur_special):
                continue
            if want_rarity is not None and int(st.get("rarity_id", -1)) != want_rarity:
                continue
            attrs = _catalog_item_xml_attrs(st, qty)
            cap_val = int(st.get("capacity", 0) or 0)
            elev_val = int(st.get("elevation", 0) or 0)
            grass_id = int(st.get("grass_id", 1) if st.get("grass_id") is not None else 1)
            attrs.update({
                "stadium_id": sid,
                "stadium_type_id": st_type,
                "built": str(st.get("built", "") or ""),
                "display_capacity": f"{cap_val:,}",
                "display_elevation": f"{elev_val:,} ft",
                "display_grass": "GRASS" if grass_id == 1 else "TURF",
                "quick_sell_value": _quick_sell_value(st),
            })
            stadium_entries.append((qty, int(st.get("rarity_id", 1)), str(st.get("name", "")).lower(), attrs))
        stadium_entries.sort(key=lambda t: (0 if t[0] > 0 else 1, -t[1], t[2]))
        rows = [elem("item", attrs) for _q, _r, _n, attrs in stadium_entries]

    elif type_id == 2:
        spec_vals = ["Owned", "All"] + [str(i) for i in range(13)]
        spec_disp = ["MY EQUIPMENT", "ALL EQUIPMENT"] + [slot_types.get(i, f"Slot {i}").upper() for i in range(13)]

        merged = {}
        for it in cat_list:
            if int(it.get("type_id", -1)) == 2:
                iid = int(it.get("id", it.get("item_id", 0)))
                merged[iid] = (it, 0)
        has_owned_equip = False
        for iid_s, it in owned_items.items():
            if not isinstance(it, dict) or int(it.get("type_id", -1)) != 2:
                continue
            try:
                iid = int(it.get("id", iid_s))
            except (TypeError, ValueError):
                continue
            qty = max(0, int(it.get("quantity", 1)))
            if qty > 0:
                has_owned_equip = True
            base_it = merged[iid][0] if iid in merged else it
            merged[iid] = (base_it, qty)

        series_vals, series_disp, cur_series, want_rarity = _collection_rarity_series_options(
            [it for it, _q in merged.values()], params.get("filter_series", ""),
        )
        raw_spec = str(params.get("filter_special", "") or "").strip()
        default_spec = "Owned" if has_owned_equip else "All"
        cur_special = _resolve_collection_special(raw_spec, spec_vals, spec_disp, default_spec)

        eq_entries = []
        for iid, (it, qty) in merged.items():
            slot_id = int(it.get("slot_type_id", 0) or 0)
            if cur_special == "Owned" and qty <= 0:
                continue
            if cur_special.isdigit() and slot_id != int(cur_special):
                continue
            if want_rarity is not None and int(it.get("rarity_id", -1)) != want_rarity:
                continue
            attrs = _catalog_item_xml_attrs(it, qty)
            bid = int(attrs.get("brand_id", it.get("brand_id", 0)) or 0)
            total_attrs = 0
            for idx in range(5):
                aid = bounded_int(attrs.get(f"attribute_{idx}_id", -1), -1, minimum=-1)
                aval = bounded_int(attrs.get(f"attribute_{idx}_value", 0), 0, minimum=-999)
                attrs[f"attribute_{idx}_short_name"] = attr_short_names.get(aid, "---") if aid >= 0 else "---"
                if aid >= 0 and aval != 0:
                    total_attrs += 1
            attrs["brand_name"] = brands.get(bid, "")
            attrs["slot_type_name"] = slot_types.get(slot_id, "")
            attrs["total_attributes"] = total_attrs
            attrs["quick_sell_value"] = _quick_sell_value(it)
            eq_entries.append((qty, int(it.get("rarity_id", 1)), str(it.get("name", "")).lower(), attrs))
        eq_entries.sort(key=lambda t: (0 if t[0] > 0 else 1, -t[1], t[2]))
        rows = [elem("item", attrs) for _q, _r, _n, attrs in eq_entries]

    elif type_id == 3:
        merged = {}
        for it in cat_list:
            if int(it.get("type_id", -1)) == 3:
                iid = int(it.get("id", it.get("item_id", 0)))
                merged[iid] = (it, 0)
        has_owned_spons = False
        for iid_s, it in owned_items.items():
            if not isinstance(it, dict) or int(it.get("type_id", -1)) != 3:
                continue
            try:
                iid = int(it.get("id", iid_s))
            except (TypeError, ValueError):
                continue
            qty = max(0, int(it.get("quantity", 1)))
            if qty > 0:
                has_owned_spons = True
            base_it = merged[iid][0] if iid in merged else it
            merged[iid] = (base_it, qty)

        series_vals, series_disp, cur_series, want_rarity = _collection_rarity_series_options(
            [it for it, _q in merged.values()], params.get("filter_series", ""),
        )
        brand_ids_present = sorted({
            int(it.get("brand_id", -1))
            for it, _q in merged.values()
            if int(it.get("brand_id", -1)) >= 0
        })
        spec_vals = ["Owned", "All"] + [str(bid) for bid in brand_ids_present]
        spec_disp = (
            ["MY SPONSORSHIPS", "ALL SPONSORSHIPS"]
            + [brands.get(bid, f"Brand {bid}").replace("^r^", "").upper() for bid in brand_ids_present]
        )
        raw_spec = str(params.get("filter_special", "") or "").strip()
        default_spec = "Owned" if has_owned_spons else "All"
        cur_special = _resolve_collection_special(raw_spec, spec_vals, spec_disp, default_spec)

        sp_entries = []
        for iid, (it, qty) in merged.items():
            bid = int(it.get("brand_id", -1))
            if cur_special == "Owned" and qty <= 0:
                continue
            if cur_special.isdigit() and bid != int(cur_special):
                continue
            if want_rarity is not None and int(it.get("rarity_id", -1)) != want_rarity:
                continue
            attrs = _catalog_item_xml_attrs(it, qty)
            bonus_name = ""
            raw_b = str(attrs.get("bonus_ids", it.get("bonus_ids", "")) or "")
            for tok in raw_b.split(","):
                tok = tok.strip()
                if tok.lstrip("-").isdigit():
                    bonus_name = partnership_bonuses.get(int(tok), "")
                    if bonus_name:
                        break
            attrs["brand_name"] = brands.get(bid, "")
            attrs["bonus_0_name"] = bonus_name
            attrs["quick_sell_value"] = _quick_sell_value(it)
            sp_entries.append((qty, int(it.get("rarity_id", 1)), str(it.get("name", "")).lower(), attrs))
        sp_entries.sort(key=lambda t: (0 if t[0] > 0 else 1, -t[1], t[2]))
        rows = [elem("item", attrs) for _q, _r, _n, attrs in sp_entries]

    else:
        # type_id == 4: Item Packs
        series_vals = ["Default Series"]
        series_disp = ["DEFAULT SERIES"]
        cur_series = "Default Series"
        spec_vals = ["Owned"]
        spec_disp = ["MY PACKS"]
        cur_special = _resolve_collection_special(params.get("filter_special", ""), spec_vals, spec_disp, "Owned")
        for p in (profile.data.get("packs") or []):
            if isinstance(p, dict) and int(p.get("quantity", 0)) > 0:
                attrs = _pack_item_attrs(p)
                attrs.setdefault("quick_sell_value", 0)
                rows.append(elem("item", attrs))

    dynamic_filters_xml = elem(
        "dynamic_filters",
        {},
        _collection_dynamic_filter(
            "filter_special", "filter_special", "Filter",
            spec_vals, spec_disp, cur_special,
            "Change collection category",
        )
        + _collection_dynamic_filter(
            "filter_type", "filter_type", "Type",
            type_vals, type_disp, type_str,
            "Change item type",
        )
        + _collection_dynamic_filter(
            "filter_series", "filter_series", "Series",
            series_vals, series_disp, cur_series,
            "Change card series",
        ),
    )
    return elem("items", {"count": len(rows)}, "".join(rows)) + dynamic_filters_xml


def _inventory_quick_sell_xml(profile, params, catalog_items=None):
    from dd import _in_squad_ids

    params = params or {}
    is_preview = _truthy(params.get("is_preview", "0"))
    item_id = bounded_int(params.get("item_id", params.get("id", 0)), 0)
    type_id = bounded_int(params.get("type_id", -1), -1, minimum=-1)
    flt = str(params.get("filter", "") or "").strip().upper()
    req_qty = 1 if flt == "ONE" else max(1, bounded_int(params.get("quantity", 1), 1, minimum=1))

    if item_id == -1:
        return elem("sale", {
            "items_sold": 0,
            "stubs_earned": 0,
            "is_preview": _bool_str(is_preview),
            "stubs": int(profile.stubs),
        })

    # 1. Players (type_id in (-1, 0))
    if type_id in (-1, 0):
        inv = profile.data.get("inventory", {}) or {}
        card = inv.get(str(item_id))
        if isinstance(card, dict):
            owned_qty = max(1, int(card.get("quantity", 1)))
            squad_ids = _in_squad_ids(profile)
            if flt == "ALLDUPES":
                sell_qty = max(0, owned_qty - 1)
            else:
                max_sell = max(0, owned_qty - 1) if item_id in squad_ids else owned_qty
                sell_qty = min(req_qty, max_sell)
            earned = sell_qty * _quick_sell_value(card)
            if not is_preview and sell_qty > 0:
                if sell_qty >= owned_qty:
                    inv.pop(str(item_id), None)
                else:
                    card["quantity"] = owned_qty - sell_qty
                _add_stubs(profile, earned)
                profile.save()
            return elem("sale", {
                "items_sold": sell_qty,
                "stubs_earned": earned,
                "is_preview": _bool_str(is_preview),
                "stubs": int(profile.stubs),
            })

    # 2. Equipment / Sponsorships (type_id in (-1, 2, 3))
    if type_id in (-1, 2, 3):
        owned_items = profile.data.get("items", {}) or {}
        it = owned_items.get(str(item_id))
        if isinstance(it, dict) and int(it.get("type_id", 2)) in (2, 3):
            owned_qty = max(1, int(it.get("quantity", 1)))
            equipped_ids = set()
            dd_p = profile.data.get("dd_player") or {}
            for eq_map in (profile.data.get("equipped_items") or {}, dd_p.get("equipped_items") or {}):
                if isinstance(eq_map, dict):
                    for v in eq_map.values():
                        if str(v).lstrip("-").isdigit() and int(v) > 0:
                            equipped_ids.add(int(v))
                elif isinstance(eq_map, list):
                    for v in eq_map:
                        if str(v).lstrip("-").isdigit() and int(v) > 0:
                            equipped_ids.add(int(v))
            if flt == "ALLDUPES":
                sell_qty = max(0, owned_qty - 1)
            else:
                max_sell = max(0, owned_qty - 1) if item_id in equipped_ids else owned_qty
                sell_qty = min(req_qty, max_sell)
            earned = sell_qty * _quick_sell_value(it)
            if not is_preview and sell_qty > 0:
                if sell_qty >= owned_qty:
                    owned_items.pop(str(item_id), None)
                else:
                    it["quantity"] = owned_qty - sell_qty
                _add_stubs(profile, earned)
                profile.save()
            return elem("sale", {
                "items_sold": sell_qty,
                "stubs_earned": earned,
                "is_preview": _bool_str(is_preview),
                "stubs": int(profile.stubs),
            })

    # 3. Stadiums (type_id in (-1, 1))
    if type_id in (-1, 1):
        owned_items = profile.data.get("items", {}) or {}
        stadiums_list = list(profile.data.get("stadiums") or [])
        cat_st = next(
            (c for c in (catalog_items or []) if isinstance(c, dict) and int(c.get("type_id", -1)) == 1 and int(c.get("id", 0)) == item_id),
            None,
        )
        sid = int(cat_st.get("stadium_id", -1)) if cat_st else item_id
        it = owned_items.get(str(item_id))
        in_list = (sid in stadiums_list) or (item_id in stadiums_list)
        if (isinstance(it, dict) and int(it.get("type_id", -1)) == 1) or in_list:
            owned_qty = max(1, int(it.get("quantity", 1))) if isinstance(it, dict) else 1
            home_sid = int((profile.data.get("team") or {}).get("home_stadium_id", -1))
            total_unique = len(set(stadiums_list) | {
                int(v.get("id", k)) for k, v in owned_items.items()
                if isinstance(v, dict) and int(v.get("type_id", -1)) == 1
            })
            if flt == "ALLDUPES":
                sell_qty = max(0, owned_qty - 1)
            else:
                protected = (sid == home_sid or item_id == home_sid or total_unique <= 1)
                max_sell = max(0, owned_qty - 1) if protected else owned_qty
                sell_qty = min(req_qty, max_sell)
            src = it if isinstance(it, dict) else (cat_st or {"rarity_id": 1})
            earned = sell_qty * _quick_sell_value(src)
            if not is_preview and sell_qty > 0:
                if isinstance(it, dict):
                    if sell_qty >= owned_qty:
                        owned_items.pop(str(item_id), None)
                    else:
                        it["quantity"] = owned_qty - sell_qty
                if sell_qty >= owned_qty:
                    new_st = [s for s in stadiums_list if s != sid and s != item_id]
                    profile.data["stadiums"] = new_st
                _add_stubs(profile, earned)
                profile.save()
            return elem("sale", {
                "items_sold": sell_qty,
                "stubs_earned": earned,
                "is_preview": _bool_str(is_preview),
                "stubs": int(profile.stubs),
            })

    return elem("sale", {
        "items_sold": 0,
        "stubs_earned": 0,
        "is_preview": _bool_str(is_preview),
        "stubs": int(profile.stubs),
    })


def _item_view_player_xml(profile, params, roster_players=None):
    from dd import (
        ARENA_ATTRIBUTE_NAMES,
        DD_PLAYER_ID,
        DD_PLAYER_ROSTER_ID,
        _arena_player_attrs,
        _card_ui_attrs,
        _enrich_card_from_roster,
    )

    params = params or {}
    pid = bounded_int(params.get("item_player_id", params.get("roster_player_id", params.get("id", 0))), 0)
    inv = profile.data.get("inventory", {}) or {}
    card = inv.get(str(pid))
    if card is None:
        dd_plr = profile.data.get("dd_player")
        if isinstance(dd_plr, dict) and pid in (DD_PLAYER_ID, DD_PLAYER_ROSTER_ID):
            card = dd_plr
    if card is None:
        for entry in inv.values():
            if not isinstance(entry, dict):
                continue
            rpid_v = entry.get("roster_player_id")
            id_v = entry.get("id")
            iid_v = entry.get("item_id")
            if (
                (rpid_v is not None and int(rpid_v) == pid)
                or (id_v is not None and int(id_v) == pid)
                or (iid_v is not None and int(iid_v) == pid)
            ):
                card = entry
                break
    if card is None and roster_players:
        card = next(
            (
                p for p in roster_players
                if int(p.get("roster_player_id", p.get("id", 0))) == pid
                or int(p.get("id", 0)) == pid
            ),
            None,
        )
    if card is None:
        return elem("player", {
            "id": pid,
            "roster_player_id": pid,
            "attribute_names": "|".join(ARENA_ATTRIBUTE_NAMES),
        })

    card = _enrich_card_from_roster(card, roster_players)
    app_dict = card.get("appearance_dict")
    app_keys = [str(k) for k in app_dict.keys()] if isinstance(app_dict, dict) and app_dict else None

    p_attrs = dict(_card_ui_attrs(card))
    p_attrs.update(_arena_player_attrs(card, is_active=False, appearance_keys=app_keys))

    disp_pos = str(card.get("display_position", card.get("role") or card.get("position", "")) or "")
    is_pit = bool(card.get("is_pitcher")) or disp_pos.upper() in ("SP", "RP", "CP", "P")
    first_name = str(p_attrs.get("first_name", "") or "")
    last_name = str(p_attrs.get("last_name", "") or "")
    full_name = str(card.get("name") or f"{first_name} {last_name}").strip()

    p_attrs.update({
        "team_id": int(card.get("mlb_team_id", card.get("team_id", 0))),
        "years_pro": int(card.get("years_pro", card.get("service_years", 2))),
        "display_position": disp_pos,
        "name": full_name,
        "is_hitter": 0 if is_pit else 1,
        "pitch_velocity": int(card.get("velocity", 50)),
        "pitch_control": int(card.get("control", 50)),
        "pitch_movement": int(card.get("movement", 50)),
        "attribute_names": "|".join(ARENA_ATTRIBUTE_NAMES),
    })
    if app_keys:
        p_attrs["appearance_names"] = "|".join(app_keys)
    if p_attrs.get("actionshot_handle"):
        p_attrs["has_actionshot"] = "true"
    return elem("player", p_attrs)


def _ip_to_outs(ip_val):
    try:
        ip = float(ip_val or 0.0)
    except (TypeError, ValueError):
        return 0
    if ip <= 0.0:
        return 0
    whole = int(ip)
    frac = int(round((ip - whole) * 10.0))
    return max(0, whole * 3 + min(2, max(0, frac)))


def _outs_to_ip_str(outs):
    outs = max(0, int(outs or 0))
    return f"{outs // 3}.{outs % 3}"


def _fmt_rate_3(val):
    s = f"{float(val):.3f}"
    return s[1:] if s.startswith("0.") else s


def _arena_player_stats_xml(profile, params=None, roster_players=None):
    from dd import (
        _DD_BASE_ATTR_KEYS,
        _card_all_positions_str,
        _card_ui_attrs,
        _in_squad_ids,
        _is_pitcher_card,
        _player_xml,
        default_team,
    )

    params = params or {}
    pos_tab = str(params.get("position") or "PIT").strip().upper()
    is_pitchers = pos_tab in ("PIT", "P", "PITCHERS")
    page = max(1, bounded_int(params.get("page", 1), 1, minimum=1))
    per_page = 10
    sort_col = str(params.get("sort_column") or "").strip().lower()
    sort_order = str(params.get("sort_order") or "desc").strip().lower()

    inv = profile.data.get("inventory", {}) or {}
    squad_ids = _in_squad_ids(profile)
    team = profile.data.get("team", default_team()) or {}
    user_h = int(team.get("primary_hue", 149))
    user_s = int(team.get("primary_saturation", 204))
    user_b = int(team.get("primary_brightness", 166))

    # Build candidate card list from inventory (active squad + cards with stats + remaining owned cards)
    all_cards = []
    for key, card in inv.items():
        if not isinstance(card, dict):
            continue
        if bool(_is_pitcher_card(card)) != is_pitchers:
            continue
        cid = bounded_int(card.get("id", key), 0)
        if not cid:
            continue
        all_cards.append((cid, card))

    if is_pitchers:
        cols = (
            ("name", "PLAYER", "false"),
            ("era", "ERA", "true"),
            ("w", "W", "true"),
            ("l", "L", "true"),
            ("sv", "SV", "true"),
            ("ip", "IP", "true"),
            ("so", "SO", "true"),
            ("bb", "BB", "true"),
            ("whip", "WHIP", "true"),
            ("g", "G", "true"),
            ("hr", "HR", "true"),
        )
    else:
        cols = (
            ("name", "PLAYER", "false"),
            ("avg", "AVG", "true"),
            ("hr", "HR", "true"),
            ("rbi", "RBI", "true"),
            ("r", "R", "true"),
            ("h", "H", "true"),
            ("sb", "SB", "true"),
            ("ab", "AB", "true"),
            ("bb", "BB", "true"),
            ("so", "SO", "true"),
            ("ops", "OPS", "true"),
        )

    rows = []
    if is_pitchers:
        tot_g = tot_w = tot_l = tot_sv = tot_bb = tot_so = tot_hr = tot_er = tot_h = tot_outs = 0
        for cid, card in all_cards:
            s = card.get("season_2015") if isinstance(card.get("season_2015"), dict) else {}
            g = max(0, int(s.get("p_g", s.get("g", 0)) or 0))
            w = max(0, int(s.get("p_w", s.get("w", 0)) or 0))
            l = max(0, int(s.get("p_l", s.get("l", 0)) or 0))
            sv = max(0, int(s.get("p_sv", s.get("sv", 0)) or 0))
            bb = max(0, int(s.get("p_bb", s.get("bb", 0)) or 0))
            so = max(0, int(s.get("p_k", s.get("p_so", s.get("so", 0))) or 0))
            hr = max(0, int(s.get("p_hr", s.get("hr", 0)) or 0))
            er = max(0, int(s.get("p_er", s.get("er", 0)) or 0))
            h = max(0, int(s.get("p_h", s.get("h", 0)) or 0))
            outs = _ip_to_outs(s.get("ip", s.get("p_ip", 0)))
            ip_str = _outs_to_ip_str(outs)
            era_val = (er * 27.0 / outs) if outs > 0 else 0.0
            whip_val = ((bb + h) * 3.0 / outs) if outs > 0 else 0.0
            tot_g += g
            tot_w += w
            tot_l += l
            tot_sv += sv
            tot_bb += bb
            tot_so += so
            tot_hr += hr
            tot_er += er
            tot_h += h
            tot_outs += outs
            rows.append((cid, card, {
                "g": g, "w": w, "l": l, "sv": sv, "ip": ip_str,
                "so": so, "bb": bb, "hr": hr,
                "era": f"{era_val:.2f}", "whip": f"{whip_val:.2f}",
                "_sort_ip": outs, "_sort_era": era_val, "_sort_whip": whip_val,
                "_in_squad": 1 if cid in squad_ids else 0,
                "_has_stats": 1 if (g > 0 or outs > 0) else 0,
            }))
        totals = {
            "g": tot_g,
            "w": tot_w,
            "l": tot_l,
            "sv": tot_sv,
            "ip": _outs_to_ip_str(tot_outs),
            "so": tot_so,
            "bb": tot_bb,
            "hr": tot_hr,
            "era": f"{(tot_er * 27.0 / tot_outs):.2f}" if tot_outs > 0 else "0.00",
            "whip": f"{((tot_bb + tot_h) * 3.0 / tot_outs):.2f}" if tot_outs > 0 else "0.00",
        }
    else:
        tot_ab = tot_h = tot_r = tot_rbi = tot_hr = tot_sb = tot_bb = tot_so = tot_tb = 0
        for cid, card in all_cards:
            s = card.get("season_2015") if isinstance(card.get("season_2015"), dict) else {}
            ab = max(0, int(s.get("ab", s.get("b_ab", 0)) or 0))
            h = max(0, int(s.get("h", s.get("b_hits", 0)) or 0))
            r = max(0, int(s.get("r", s.get("b_runs", 0)) or 0))
            rbi = max(0, int(s.get("rbi", s.get("b_rbi", 0)) or 0))
            hr = max(0, int(s.get("hr", s.get("b_hr", 0)) or 0))
            sb = max(0, int(s.get("sb", s.get("b_sb", 0)) or 0))
            bb = max(0, int(s.get("bb", s.get("b_bb", 0)) or 0))
            so = max(0, int(s.get("so", s.get("b_so", 0)) or 0))
            d2 = max(0, int(s.get("doubles", s.get("2b", 0)) or 0))
            d3 = max(0, int(s.get("triples", s.get("3b", 0)) or 0))
            tb = h + d2 + (2 * d3) + (3 * hr)
            avg_val = (h / ab) if ab > 0 else 0.0
            obp_den = ab + bb
            obp_val = ((h + bb) / obp_den) if obp_den > 0 else 0.0
            slg_val = (tb / ab) if ab > 0 else 0.0
            ops_val = obp_val + slg_val
            tot_ab += ab
            tot_h += h
            tot_r += r
            tot_rbi += rbi
            tot_hr += hr
            tot_sb += sb
            tot_bb += bb
            tot_so += so
            tot_tb += tb
            rows.append((cid, card, {
                "ab": ab, "h": h, "r": r, "rbi": rbi, "hr": hr,
                "sb": sb, "bb": bb, "so": so,
                "avg": _fmt_rate_3(avg_val) if ab > 0 else ".000",
                "ops": _fmt_rate_3(ops_val) if (ab > 0 or bb > 0) else ".000",
                "_sort_avg": avg_val, "_sort_ops": ops_val,
                "_in_squad": 1 if cid in squad_ids else 0,
                "_has_stats": 1 if (ab > 0 or bb > 0 or r > 0) else 0,
            }))
        t_avg = (tot_h / tot_ab) if tot_ab > 0 else 0.0
        t_obp = ((tot_h + tot_bb) / (tot_ab + tot_bb)) if (tot_ab + tot_bb) > 0 else 0.0
        t_slg = (tot_tb / tot_ab) if tot_ab > 0 else 0.0
        totals = {
            "ab": tot_ab,
            "h": tot_h,
            "r": tot_r,
            "rbi": tot_rbi,
            "hr": tot_hr,
            "sb": tot_sb,
            "bb": tot_bb,
            "so": tot_so,
            "avg": _fmt_rate_3(t_avg) if tot_ab > 0 else ".000",
            "ops": _fmt_rate_3(t_obp + t_slg) if (tot_ab > 0 or tot_bb > 0) else ".000",
        }

    # Sort rows
    valid_cols = {c[0] for c in cols}
    if sort_col not in valid_cols:
        rows.sort(
            key=lambda item: (
                item[2]["_has_stats"],
                item[2]["_in_squad"],
                int(item[1].get("ovr", item[1].get("rank", 0)) or 0),
                -item[0],
            ),
            reverse=True,
        )
    else:
        reverse = (sort_order != "asc")
        if sort_col == "name":
            rows.sort(
                key=lambda item: str(item[1].get("name", f"{item[1].get('first_name', '')} {item[1].get('last_name', '')}")).strip().lower(),
                reverse=reverse,
            )
        else:
            sort_key_map = {"ip": "_sort_ip", "era": "_sort_era", "whip": "_sort_whip", "avg": "_sort_avg", "ops": "_sort_ops"}
            sk = sort_key_map.get(sort_col, sort_col)
            rows.sort(
                key=lambda item: (
                    float(item[2].get(sk, 0) or 0),
                    item[2]["_in_squad"],
                    int(item[1].get("ovr", item[1].get("rank", 0)) or 0),
                ),
                reverse=reverse,
            )

    total_pages = max(1, (len(rows) + per_page - 1) // per_page) if rows else 1
    page = min(page, total_pages)
    slice_rows = rows[(page - 1) * per_page : page * per_page]

    players_xml_parts = []
    for cid, card, st_attrs in slice_rows:
        rpid = int(card.get("roster_player_id", cid) or cid)
        ui_attrs = _card_ui_attrs(card)
        raw_mlb_tid = int(card.get("mlb_team_id", card.get("team_id", 30)))
        mlb_tid = raw_mlb_tid if 0 <= raw_mlb_tid < 30 else 30
        orig_tid = int(card.get("original_team_id", mlb_tid))
        disp_pos = str(card.get("display_position", card.get("role") or card.get("position", "SP" if is_pitchers else "1B"))).strip()
        full_name = str(card.get("name") or f"{card.get('first_name', '')} {card.get('last_name', '')}").strip()
        public_stats = {k: v for k, v in st_attrs.items() if not k.startswith("_")}
        extra = {
            **{k: card[k] for k in _DD_BASE_ATTR_KEYS if k in card},
            **ui_attrs,
            "id": cid,
            "item_player_id": cid,
            "item_mlb_player_id": cid,
            "arena_player_id": cid,
            "roster_id": cid,
            "roster_player_id": rpid,
            "user_id": int(profile.player_id),
            "name": full_name,
            "first_name": str(card.get("first_name", "")),
            "last_name": str(card.get("last_name", "")),
            "pos": disp_pos,
            "display_position": disp_pos,
            "team_id": mlb_tid,
            "mlb_team_id": mlb_tid,
            "original_team_id": orig_tid,
            "hue": user_h,
            "sat": user_s,
            "bright": user_b,
            "all_positions": _card_all_positions_str(card),
            **public_stats,
        }
        players_xml_parts.append(_player_xml(card, "player", extra))

    cols_xml = "".join(
        elem("column", {"name": cname, "display_name": label, "label": label, "sortable": sortable})
        for cname, label, sortable in cols
    )
    return (
        elem(
            "leaderboard",
            {
                "page": page,
                "total_pages": total_pages,
                "count": len(slice_rows),
                "aaaaayahw_i": len(slice_rows),  # ui_hash == 0x89774769 (dd_Statistics Table+0x28 dynamic row count)
            },
            "".join(players_xml_parts),
        )
        + elem("leaderboard_columns", {"count": len(cols)}, cols_xml)
        + elem("my_stats", totals)
    )


# ---------------------------------------------------------------------------
# Main MLB 16 Route Dispatcher Hook
# ---------------------------------------------------------------------------
def handle_mlb16_dd_route(route, profile, params, files, catalog_items=None, roster_players=None, item_metadata_xml=""):
    """Return inner XML string if handled as an MLB 16-specific route, else None."""
    # --- Show Shop ---
    if route == "show_shop_product.view":
        flt = str(params.get("filter", "") or "").strip().upper()
        if flt == "RTTS":
            items = SHOW_SHOP_RTTS_PRODUCTS
        elif flt == "FRANCHISE":
            items = SHOW_SHOP_FRAN_PRODUCTS
        else:
            items = SHOW_SHOP_PRODUCTS
        rows = "".join(_product_xml(p) for p in items)
        return elem("products", {"count": len(items), "stubs": int(profile.stubs)}, rows)

    if route == "show_shop_product.view_psn":
        return elem("products", {"count": 0, "stubs": int(profile.stubs)})

    if route == "show_shop_product.buy":
        pid = bounded_int(params.get("product_id", params.get("id", params.get("purchase_id", 10081))), 10081)
        prod = SHOW_SHOP_ALL_BY_ID.get(pid) or next(
            (p for p in SHOW_SHOP_PRODUCTS if int(p["product_enum_value"]) == pid),
            SHOW_SHOP_PRODUCTS[0],
        )
        quantity = max(1, bounded_int(params.get("quantity", 1), 1, minimum=1, maximum=99))
        total_cost = int(prod["cost"]) * quantity
        if int(profile.stubs) < total_cost:
            return elem("purchase_id", {
                "id": 0,
                "status": "insufficient_stubs",
                "success": "false",
                "stubs": int(profile.stubs),
                "cost": total_cost,
            })
        _add_stubs(profile, -total_cost)
        packs_granted = 0
        if int(prod["product_enum"]) == 400:
            packs_granted = int(prod.get("count", 1)) * quantity
            _add_pack_to_profile(profile, prod, qty=packs_granted)
        purchase_id = _next_id(profile)
        profile.save()
        return elem("purchase_id", {
            "id": purchase_id,
            "purchase_id": purchase_id,
            "status": "ok",
            "success": "true",
            "product_id": prod["id"],
            "cost": total_cost,
            "stubs": int(profile.stubs),
            "name": prod["name"],
            "packs_granted": packs_granted,
        })

    if route in ("show_shop_product.purchase_complete", "show_shop_product.redeem"):
        return elem("purchase", {"status": "ok", "success": "true", "stubs": int(profile.stubs)})

    # --- Card Collection & Quick Sell ---
    if route == "inventory.view_collection":
        return _inventory_view_collection_xml(
            profile,
            params,
            catalog_items=catalog_items,
            roster_players=roster_players,
            item_metadata_xml=item_metadata_xml,
        )

    if route == "inventory.quick_sell":
        return _inventory_quick_sell_xml(profile, params, catalog_items=catalog_items)

    if route == "item.view_player":
        return _item_view_player_xml(profile, params, roster_players=roster_players)

    # --- Unified MLB Game & Deserter ---
    if route == "mlb_game.create":
        parsed = _parse_mlb16_game_data(profile, params, files)
        norm_params = dict(params or {})
        if parsed is not None:
            my_gs = parsed["my_gs"]
            opp_gs = parsed["opp_gs"]
            norm_params["stats[b_runs]"] = parsed["my_runs"]
            norm_params["stats[opp_b_runs]"] = parsed["opp_runs"]
            norm_params["stats[b_hits]"] = parsed["my_hits"]
            norm_params["stats[opp_b_hits]"] = parsed["opp_hits"]
            norm_params["stats[f_errors]"] = parsed["my_errors"]
            norm_params["stats[opp_f_errors]"] = parsed["opp_errors"]
            norm_params["stats[innings_played]"] = parsed["innings"]
            norm_params["stats[is_complete]"] = "true" if (parsed["gen_is_complete"] and not parsed["is_local_quit"] and not parsed["is_friendly_quit"]) else "false"
            for k in ("b_at_bats", "b_hr", "b_stolen_bases", "p_earned_runs", "p_innings_pitched", "p_k", "p_runs_given_up"):
                if k in my_gs and my_gs[k] is not None:
                    norm_params[f"stats[{k}]"] = my_gs[k]
            if "opp_b_hr" not in norm_params and opp_gs.get("b_hr") is not None:
                norm_params["stats[opp_b_hr]"] = opp_gs["b_hr"]
            if parsed["is_opp_quit"]:
                norm_params["stats[is_complete]"] = "true"
                norm_params["win"] = "1"
            force_loss = parsed["is_local_quit"]
            friendly_quit = parsed["is_friendly_quit"]
            entry = profile.record_game(
                norm_params,
                files,
                settle=True,
                force_loss=force_loss,
                friendly_quit=friendly_quit,
            )
            if parsed["is_opp_quit"] and not friendly_quit and not force_loss and not entry.get("won"):
                # Opponent quit while leading/tied: award the win to the local player.
                old_reward = int(entry.get("reward_stubs", 100) or 0)
                new_reward = 250
                claimed_cols = len(profile.data.get("collections_claimed", []) or [])
                if claimed_cols > 0:
                    new_reward = int(round(new_reward * (1.0 + 0.05 * claimed_cols)))
                entry["won"] = True
                entry["reward_stubs"] = new_reward
                profile.data["losses"] = max(0, int(profile.data.get("losses", 1)) - 1)
                profile.data["wins"] = int(profile.data.get("wins", 0)) + 1
                profile.data.setdefault("wallet", {"stubs": 4000, "tickets": 0})
                profile.data["wallet"]["stubs"] = int(profile.data["wallet"].get("stubs", 0)) + (new_reward - old_reward)

            won_final = entry.get("won")
            player_is_home = parsed["player_is_home"]
            if friendly_quit or won_final is None:
                home_won_str = ""
            else:
                home_won_bool = bool(won_final) if player_is_home else (not bool(won_final))
                home_won_str = "true" if home_won_bool else "false"

            is_complete_final = bool(
                parsed["gen_is_complete"] and not parsed["is_local_quit"] and not parsed["is_friendly_quit"]
            )
            entry["game_uuid"] = parsed["game_uuid"]
            entry["game_type"] = parsed["game_type"]
            entry["game_state"] = parsed["game_state"]
            entry["is_complete"] = is_complete_final
            entry["did_quit"] = bool(parsed["is_local_quit"])
            entry["is_cpu_game"] = bool(parsed["is_ai_game"])
            entry["cpu_team"] = parsed["cpu_team"]
            entry["home_team"] = parsed["home_team"]
            entry["away_team"] = parsed["away_team"]
            entry["host_team_id"] = parsed["home_team"]
            entry["remote_team_id"] = parsed["away_team"]
            entry["home_player_id"] = parsed["home_player_id"]
            entry["away_player_id"] = parsed["away_player_id"]
            entry["innings"] = parsed["innings"]
            entry["away_inning_runs"] = parsed["away_inning_runs"]
            entry["home_inning_runs"] = parsed["home_inning_runs"]
            entry["win_p_name"] = parsed["win_p_name"]
            entry["lose_p_name"] = parsed["lose_p_name"]
            entry["save_p_name"] = parsed["save_p_name"]
            entry["home_won"] = home_won_str
            if parsed["skill_level"] is not None:
                entry["skill_level"] = int(parsed["skill_level"])
            if parsed["game_log_text"]:
                profile.data.setdefault("game_logs", {})[str(entry["id"])] = {
                    "game_id": int(entry["id"]),
                    "game_log": parsed["game_log_text"],
                    "away_inning_runs": parsed["away_inning_runs"],
                    "home_inning_runs": parsed["home_inning_runs"],
                    "timestamp": entry.get("timestamp", _now_iso()),
                }
            if not parsed["is_local_quit"] and not parsed["is_friendly_quit"]:
                _award_captain_xp(
                    profile,
                    xp_gain=300 if entry.get("won") else 150,
                    ticket_gain=30 if entry.get("won") else 15,
                )
            if is_complete_final:
                innings_played = max(
                    len(parsed["away_inning_runs"] or []),
                    len(parsed["home_inning_runs"] or []),
                )
                _advance_captain_mission(profile, innings=innings_played if innings_played > 0 else 9)
                _settle_conquest_fight(profile, bool(entry.get("won")), parsed["skill_level"])
            profile.save()
            is_complete = is_complete_final
        else:
            if "stats[b_runs]" not in norm_params:
                if "my_runs" in norm_params:
                    norm_params["stats[b_runs]"] = norm_params["my_runs"]
                elif "home_score" in norm_params:
                    norm_params["stats[b_runs]"] = norm_params["home_score"]
            if "stats[opp_b_runs]" not in norm_params:
                if "opp_runs" in norm_params:
                    norm_params["stats[opp_b_runs]"] = norm_params["opp_runs"]
                elif "away_score" in norm_params:
                    norm_params["stats[opp_b_runs]"] = norm_params["away_score"]
            if "stats[b_hits]" not in norm_params and "my_hits" in norm_params:
                norm_params["stats[b_hits]"] = norm_params["my_hits"]
            if "stats[opp_b_hits]" not in norm_params and "opp_hits" in norm_params:
                norm_params["stats[opp_b_hits]"] = norm_params["opp_hits"]
            is_complete = _truthy(norm_params.get("is_complete", "0")) or ("stats[b_runs]" in norm_params)
            entry = profile.record_game(norm_params, files, settle=is_complete)
            if is_complete:
                _award_captain_xp(profile, xp_gain=300 if entry.get("won") else 150, ticket_gain=30 if entry.get("won") else 15)
                _advance_captain_mission(profile, innings=9)
                profile.save()
        gid = int(entry["id"])
        return elem("mlb_game", {
            "id": gid,
            "mlb_game_id": gid,
            "game_id": gid,
            "status": "complete" if is_complete else "created",
            "reward_stubs": int(entry.get("reward_stubs", 0)),
            "stubs": int(profile.stubs),
            "tickets": int(profile.tickets),
            "rating": int(profile.data.get("rating", 1500)),
            "wins": int(profile.data.get("wins", 0)),
            "losses": int(profile.data.get("losses", 0)),
        })

    if route in ("mlb_game.view", "player_archive.history"):
        return _mlb_game_list_xml(profile, params)

    if route == "mlb_game.view_details":
        return _mlb_game_details_xml(profile, params)

    if route == "player_complaint.reasons":
        reasons = ("GRIEFING", "DISCONNECTING", "OFFENSIVE CONTENT", "OTHER")
        return elem(
            "player_complaint_reasons",
            {"count": len(reasons)},
            "".join(elem("player_complaint_reason", {"id": i + 1, "name": r}) for i, r in enumerate(reasons)),
        )

    if route == "player_complaint.create":
        return elem("player_complaint", {"status": "ok"})

    if route in ("player.deserter", "player.deserter_check"):
        return elem("player", {"is_deserter": 0, "penalty": 0})

    # --- Captains / Factions ---
    if route == "faction.view":
        return _faction_view_xml(profile, params)

    if route == "faction.view_store":
        return _faction_store_xml(profile, params, roster_players)

    if route == "faction.purchase_product":
        return _faction_purchase_xml(profile, params, roster_players)

    # --- Missions (mlb_quest.*) ---
    if route == "mlb_quest.view":
        return _missions_view_xml(profile, params, roster_players)

    if route == "mlb_quest.advance":
        return _mission_advance_xml(profile, params, roster_players)

    if route == "mlb_quest.complete":
        return _mission_complete_xml(profile, params, roster_players)

    # --- Conquest (arena_quests.*) ---
    if route.startswith("arena_quests."):
        return _handle_conquest_route(route, profile, params)

    # --- Battle Royale / Gauntlet ---
    if str((params or {}).get("squad_type", "")).strip().lower() == "gaunt" and route in (
        "arena_squad.view_lineup",
        "arena_squad.generate_lineup",
        "arena_squad.assign_player",
        "arena_squad.swap_player",
        "arena_squad.swap_position",
    ):
        st = _ensure_gauntlet_state(profile)
        _gauntlet_sync_groups(st)
        if route == "arena_squad.assign_player":
            group = str(params.get("type", params.get("group", "lineup"))).strip().lower()
            slot = bounded_int(params.get("slot", params.get("slot_to", 0)), 0)
            rid = bounded_int(params.get("roster_id", params.get("item_mlb_player_id", params.get("id", 0))), 0)
            groups = st.setdefault("groups", {"lineup": [], "bench": [], "starters": [], "relief": []})
            if group in groups and rid:
                for g in ("lineup", "bench", "starters", "relief"):
                    groups[g] = [x for x in groups[g] if int(x) != rid]
                target = groups[group]
                idx = max(0, min(len(target), slot))
                target.insert(idx, rid)
                profile.save()
        elif route in ("arena_squad.swap_player", "arena_squad.swap_position"):
            g1 = str(params.get("type1", params.get("group", "lineup"))).strip().lower()
            g2 = str(params.get("type2", g1)).strip().lower()
            s1 = bounded_int(params.get("slot_from", params.get("slot1", 0)), 0)
            s2 = bounded_int(params.get("slot_to", params.get("slot2", 0)), 0)
            groups = st.setdefault("groups", {"lineup": [], "bench": [], "starters": [], "relief": []})
            if g1 in groups and g2 in groups:
                l1, l2 = groups[g1], groups[g2]
                if 0 <= s1 < len(l1) and 0 <= s2 < len(l2):
                    l1[s1], l2[s2] = l2[s2], l1[s1]
                    profile.save()
        elif route == "arena_squad.generate_lineup":
            st["groups"] = {"lineup": [], "bench": [], "starters": [], "relief": []}
            _gauntlet_sync_groups(st)
            profile.save()
        return _gauntlet_lineup_xml(profile)

    if route.startswith("arena_gauntlet.") or route in (
        "arena_squad.delete_gauntlet", "arena_squad.view_picks", "arena_squad.pick_card", "arena_squad.view_rewards"
    ):
        return _handle_gauntlet_route(route, profile, params, roster_players)

    # --- Miscellaneous MLB 16 DD routes ---
    if route == "arena_player.update_active_roster":
        return elem("arena_players", {"status": "ok"})

    if route == "arena_player_stats.view":
        return _arena_player_stats_xml(profile, params, roster_players=roster_players)

    if route == "arena_matchups.list":
        return elem("list", {"count": 0, "page": 1, "total_pages": 1})

    if route == "arena_team.overview":
        return elem("arena_team", {
            "id": int(profile.player_id),
            "name": profile.data.get("team", {}).get("name", "Dynasty"),
            "wins": int(profile.data.get("wins", 0)),
            "losses": int(profile.data.get("losses", 0)),
            "rating": int(profile.data.get("rating", 1500)),
            "stubs": int(profile.stubs),
            "tickets": int(profile.tickets),
        })

    if route == "arena_team.destroy":
        profile.data.setdefault("team", {})["created"] = False
        profile.save()
        return elem("arena_team", {"status": "destroyed"})

    if route == "arena_team.view_friend_challenge":
        return elem("challenge", {"count": 0})

    if route in ("arena_team_season.view", "arena_team_season.last_season"):
        return elem("arena_team_season", {
            "wins": int(profile.data.get("wins", 0)),
            "losses": int(profile.data.get("losses", 0)),
            "rating": int(profile.data.get("rating", 1500)),
        })

    if route in ("arena_records.view", "arena_hall_of_fame.view", "arena_events.view"):
        return elem(route.split(".")[0], {"count": 0})

    if route == "leaderboard.view_arena_players":
        return _arena_player_stats_xml(profile, params, roster_players=roster_players)

    if route == "leaderboard.view_arena_teams":
        from dd import standings_xml
        return standings_xml(profile, params, roster_players=roster_players)

    if route == "live_games.arena_cpu_roster":
        return elem("roster", {"count": 0})

    if route in ("announcement.list_billboard_images", "announcement.list_main_menu_images"):
        return elem("images", {"total": 0})

    if route == "mlb_players.player_changes":
        return elem("player_changes", {"count": 0})

    if route == "server.select":
        return elem("server", {"status": "ok", "address": "127.0.0.1"})

    if route == "trophy.list":
        return elem("trophies", {"count": 0})

    if route == "twitter.player_feeds":
        rpid = bounded_int((params or {}).get("roster_player_id", 0), 0)
        return elem("player_feed", {"roster_player_id": rpid, "count": 0})

    if route == "twitter.team_feeds":
        tid = bounded_int((params or {}).get("team_id", 0), 0)
        return elem("team_feed", {"team_id": tid, "count": 0})

    return None
